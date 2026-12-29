"""A small Wayland client: screenshots, a virtual pointer and a virtual keyboard.

Speaks the wire protocol directly, so there is no C binding to build. Uses
wlr-screencopy, wlr-virtual-pointer and virtual-keyboard, which niri offers.
Not thread safe: the caller serialises access.
"""

from __future__ import annotations

import mmap
import os
import select
import socket
import struct
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from PIL import Image

from . import keymap


class WaylandError(RuntimeError):
    pass


@dataclass
class Output:
    global_name: int
    obj: int
    name: str = ""
    width: int = 0
    height: int = 0
    transform: int = 0


def _string(s: str) -> bytes:
    raw = s.encode() + b"\0"
    return struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)


def to_framebuffer(x: float, y: float, transform: int) -> tuple[float, float]:
    """A position on the upright screen (0 to 1) as the compositor expects it, the inverse of UPRIGHT."""
    return {
        1: (y, 1 - x), 2: (1 - x, 1 - y), 3: (1 - y, x), 4: (1 - x, y),
        5: (y, x), 6: (x, 1 - y), 7: (1 - y, 1 - x),
    }.get(transform, (x, y))  # fmt: skip


def _shared_memory() -> int:
    """An unnamed file in memory to share with the compositor. Not memfd: some Python builds lack it."""
    return os.open(os.environ["XDG_RUNTIME_DIR"], os.O_TMPFILE | os.O_RDWR | os.O_CLOEXEC, 0o600)


def _read_string(p: bytes, at: int) -> str:
    (n,) = struct.unpack_from("=I", p, at)
    return p[at + 4 : at + 3 + n].decode(errors="replace")


# wl_shm format -> Pillow raw mode of the bytes in memory
FORMATS = {0: "BGRA", 1: "BGRX", 0x34324241: "RGBA", 0x34324258: "RGBX"}

BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112}
IDLE_TIMEOUT = 5.0

_T = Image.Transpose
# wl_output transform -> what turns the captured buffer upright again
UPRIGHT = {
    1: (_T.ROTATE_270,), 2: (_T.ROTATE_180,), 3: (_T.ROTATE_90,), 4: (_T.FLIP_LEFT_RIGHT,),
    5: (_T.ROTATE_270, _T.FLIP_LEFT_RIGHT), 6: (_T.FLIP_TOP_BOTTOM,), 7: (_T.ROTATE_90, _T.FLIP_LEFT_RIGHT),
}  # fmt: skip


@dataclass
class _Shot:
    buffer: tuple[int, int, int, int] | None = None
    y_invert: bool = False
    ready: bool = False
    failed: bool = False


@dataclass
class Wayland:
    path: str | None = None
    outputs: dict[int, Output] = field(default_factory=dict)

    def __post_init__(self) -> None:
        display = self.path or os.environ.get("WAYLAND_DISPLAY", "wayland-0")
        if not os.path.isabs(display):
            display = os.path.join(os.environ["XDG_RUNTIME_DIR"], display)
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        self._sock.connect(display)
        self._in = b""
        self._next = 2
        self._free: deque[int] = deque()
        self._on: dict[int, Callable[[int, bytes], None]] = {1: self._display_event}
        self._globals: dict[str, tuple[int, int]] = {}
        self._pointers: dict[int, int] = {}
        self._keymap_extra: tuple[str, ...] | None = None
        self._held: list[str] = []
        self._buttons: dict[int, int] = {}
        self._t0 = time.monotonic()

        self._registry = self._new(self._registry_event)
        self._send(1, 1, struct.pack("=I", self._registry))
        self.roundtrip()
        self._shm = self._bind("wl_shm", 1)
        self._seat = self._bind("wl_seat", 1)
        self._copy = self._bind("zwlr_screencopy_manager_v1", 3)
        self._vptr = self._bind("zwlr_virtual_pointer_manager_v1", 2)
        self._vkbd_manager = self._bind("zwp_virtual_keyboard_manager_v1", 1)
        self._kbd = self._new()
        self._send(self._vkbd_manager, 0, struct.pack("=II", self._seat, self._kbd))
        self._set_keymap(())
        self.roundtrip()

    # ------------------------------------------------------------- wire

    def close(self) -> None:
        self._sock.close()

    def _new(self, handler: Callable[[int, bytes], None] | None = None) -> int:
        if self._free:
            i = self._free.popleft()
        else:
            i = self._next
            self._next += 1
        self._on[i] = handler or (lambda _op, _p: None)
        return i

    def _send(self, obj: int, opcode: int, payload: bytes = b"", fds: tuple[int, ...] = ()) -> None:
        msg = struct.pack("=II", obj, ((8 + len(payload)) << 16) | opcode) + payload
        if fds:
            sent = socket.send_fds(self._sock, [msg], list(fds))
            msg = msg[sent:]
        if msg:
            self._sock.sendall(msg)

    def _pump(self, deadline: float) -> None:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([self._sock], [], [], left)[0]:
            raise WaylandError("the compositor did not answer in time")
        data = self._sock.recv(1 << 16)
        if not data:
            raise WaylandError("the compositor closed the connection")
        self._in += data
        while len(self._in) >= 8:
            obj, head = struct.unpack_from("=II", self._in)
            size = head >> 16
            if len(self._in) < size:
                break
            payload, self._in = self._in[8:size], self._in[size:]
            if handler := self._on.get(obj):
                handler(head & 0xFFFF, payload)

    def _drain(self) -> None:
        """Handle events already waiting, so the socket never fills up."""
        while select.select([self._sock], [], [], 0)[0]:
            self._pump(time.monotonic() + 1)

    def roundtrip(self) -> None:
        done: list[int] = []
        cb = self._new(lambda _op, _p: done.append(1))
        self._send(1, 0, struct.pack("=I", cb))
        deadline = time.monotonic() + IDLE_TIMEOUT
        while not done:
            self._pump(deadline)

    def _display_event(self, op: int, p: bytes) -> None:
        if op == 0:
            obj, code = struct.unpack_from("=II", p)
            raise WaylandError(f"protocol error on object {obj} ({code}): {_read_string(p, 8)}")
        if op == 1:
            (i,) = struct.unpack("=I", p)
            self._on.pop(i, None)
            self._free.append(i)

    def _registry_event(self, op: int, p: bytes) -> None:
        (name,) = struct.unpack_from("=I", p)
        if op == 0:
            iface = _read_string(p, 4)
            (version,) = struct.unpack("=I", p[-4:])
            if iface == "wl_output":
                self._add_output(name, version)
            else:
                self._globals.setdefault(iface, (name, version))
        elif op == 1 and name in self.outputs:
            obj = self.outputs.pop(name).obj
            self._pointers.pop(obj, None)

    def _bind_name(self, name: int, iface: str, version: int, handler=None) -> int:
        i = self._new(handler)
        self._send(self._registry, 0, struct.pack("=I", name) + _string(iface) + struct.pack("=II", version, i))
        return i

    def _bind(self, iface: str, version: int) -> int:
        if iface not in self._globals:
            raise WaylandError(f"this compositor does not offer {iface}; Skyhook needs niri 25.08 or newer")
        name, offered = self._globals[iface]
        return self._bind_name(name, iface, min(version, offered))

    def _add_output(self, name: int, version: int) -> None:
        out = Output(name, 0)

        def event(op: int, p: bytes) -> None:
            if op == 0:
                out.transform = struct.unpack("=i", p[-4:])[0]
            elif op == 1:
                flags, w, h, _hz = struct.unpack("=Iiii", p)
                if flags & 1:
                    out.width, out.height = w, h
            elif op == 4:
                out.name = _read_string(p, 0)

        out.obj = self._bind_name(name, "wl_output", min(version, 4), event)
        self.outputs[name] = out

    def output(self, name: str | None) -> Output:
        self._drain()
        self.roundtrip()
        found = list(self.outputs.values())
        if not found:
            raise WaylandError("no screen is connected")
        return next((o for o in found if o.name == name), found[0])

    # ------------------------------------------------------------- screen

    def screenshot(self, output: str | None = None, cursor: bool = True) -> Image.Image:
        out = self.output(output)
        shot = _Shot()
        done_v3: list[int] = []

        def event(op: int, p: bytes) -> None:
            if op == 0:
                offered = struct.unpack("=IIII", p)
                if shot.buffer is None and offered[0] in FORMATS:
                    shot.buffer = offered
            elif op == 1:
                shot.y_invert = bool(struct.unpack("=I", p)[0] & 1)
            elif op == 2:
                shot.ready = True
            elif op == 3:
                shot.failed = True
            elif op == 6:
                done_v3.append(1)

        frame = self._new(event)
        self._send(self._copy, 0, struct.pack("=IiI", frame, int(cursor), out.obj))
        deadline = time.monotonic() + IDLE_TIMEOUT
        while not done_v3 and not shot.failed:
            self._pump(deadline)
        if shot.failed or shot.buffer is None:
            self._send(frame, 1)
            raise WaylandError("the screen could not be captured")
        fmt, width, height, stride = shot.buffer
        size = stride * height
        fd = _shared_memory()
        try:
            os.ftruncate(fd, size)
            pool, buf = self._new(), self._new()
            self._send(self._shm, 0, struct.pack("=I", pool) + struct.pack("=i", size), (fd,))
            self._send(pool, 0, struct.pack("=IiiiiI", buf, 0, width, height, stride, fmt))
            self._send(frame, 0, struct.pack("=I", buf))
            while not shot.ready and not shot.failed:
                self._pump(deadline)
            self._send(frame, 1)
            self._send(buf, 0)
            self._send(pool, 1)
            if shot.failed:
                raise WaylandError("the screen could not be captured")
            with mmap.mmap(fd, size, prot=mmap.PROT_READ) as m:
                order = -1 if shot.y_invert else 1
                img = Image.frombuffer("RGB", (width, height), m.read(), "raw", FORMATS[fmt], stride, order).copy()
            for t in UPRIGHT.get(out.transform, ()):
                img = img.transpose(t)
            return img
        finally:
            os.close(fd)

    # ------------------------------------------------------------- pointer

    def _ms(self) -> int:
        return int((time.monotonic() - self._t0) * 1000) & 0xFFFFFFFF

    def _pointer(self, output: str | None) -> tuple[int, Output]:
        out = self.output(output)
        if out.obj not in self._pointers:
            p = self._new()
            self._send(self._vptr, 2, struct.pack("=III", self._seat, out.obj, p))
            self._pointers[out.obj] = p
        return self._pointers[out.obj], out

    def move(self, fx: float, fy: float, output: str | None = None) -> None:
        """Move to a position given as fractions (0 to 1) of the screen."""
        p, out = self._pointer(output)
        fx, fy = to_framebuffer(fx, fy, out.transform)
        extent = 100_000
        x, y = (min(extent - 1, max(0, round(f * extent))) for f in (fx, fy))
        self._send(p, 1, struct.pack("=IIIII", self._ms(), x, y, extent, extent))
        self._send(p, 4)
        self.roundtrip()

    def button(self, name: str, press: bool, output: str | None = None) -> None:
        p, _ = self._pointer(output)
        code = BUTTONS[name]
        self._send(p, 2, struct.pack("=III", self._ms(), code, int(press)))
        self._send(p, 4)
        if press:
            self._buttons[code] = p
        else:
            self._buttons.pop(code, None)
        self.roundtrip()

    def scroll(self, dx: int, dy: int, output: str | None = None) -> None:
        """Wheel clicks: positive is down and right."""
        p, _ = self._pointer(output)
        for axis, n in ((0, dy), (1, dx)):
            step = 1 if n > 0 else -1
            for _ in range(min(abs(n), 50)):
                self._send(p, 5, struct.pack("=I", 0))
                self._send(p, 7, struct.pack("=IIii", self._ms(), axis, step * 15 * 256, step))
                self._send(p, 4)
                self.roundtrip()
                time.sleep(0.012)

    # ------------------------------------------------------------- keyboard

    def _set_keymap(self, extra: tuple[str, ...]) -> None:
        if extra == self._keymap_extra:
            return
        raw = keymap.xkb(extra).encode() + b"\0"
        fd = _shared_memory()
        try:
            os.write(fd, raw)
            self._send(self._kbd, 0, struct.pack("=II", 1, len(raw)), (fd,))
        finally:
            os.close(fd)
        self._keymap_extra = extra
        self.roundtrip()

    def _key(self, code: int, press: bool) -> None:
        self._send(self._kbd, 1, struct.pack("=III", self._ms(), code, int(press)))

    def _mods(self, mask: int) -> None:
        self._send(self._kbd, 2, struct.pack("=IIII", mask, 0, 0, 0))

    def chord(self, combo: str) -> None:
        """Press a combination such as `ctrl+shift+t` once."""
        mods, code = keymap.parse_chord(combo)
        mask = 0
        try:
            for m in mods:
                mcode, bit = keymap.MODIFIERS[m]
                self._held.append(m)
                mask |= bit
                self._key(mcode, True)
                self._mods(mask)
            self._key(code, True)
            self.roundtrip()
            time.sleep(0.02)
            self._key(code, False)
        finally:
            self.release_keys()

    def type_text(self, text: str, keep_going: Callable[[], bool] = lambda: True) -> int:
        """Type text; returns how many characters went out."""
        sent = 0
        for part, extra in keymap.chunks(text):
            if extra:
                self._set_keymap(extra)
            for ch in part:
                if not keep_going():
                    return sent
                code, shift = keymap.key_for(ch, self._keymap_extra or ())
                if shift:
                    self._mods(1)
                self._key(code, True)
                self._key(code, False)
                if shift:
                    self._mods(0)
                sent += 1
                if sent % 8 == 0:
                    self.roundtrip()
                time.sleep(0.004)
            self.roundtrip()  # the next part may change the keymap
        return sent

    def release_keys(self) -> None:
        for m in reversed(self._held):
            self._key(keymap.MODIFIERS[m][0], False)
        self._held.clear()
        self._mods(0)
        self.roundtrip()

    def release_all(self) -> None:
        for code, p in list(self._buttons.items()):
            self._send(p, 2, struct.pack("=III", self._ms(), code, 0))
            self._send(p, 4)
        self._buttons.clear()
        self.release_keys()
