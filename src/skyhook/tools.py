"""The desktop tools Claude Code gets, and the checks around each step."""

from __future__ import annotations

import base64
import io
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from PIL import Image, ImageChops

from . import apps, keymap, niri, safety
from .wl import Wayland


class Stopped(Exception):
    """The user pressed stop, or the task is over."""


class Refused(Exception):
    """This step did not happen; the message goes back to Claude."""


class Host(Protocol):
    """What the daemon provides. Every call may come from a worker thread."""

    mode: str

    def running(self) -> bool: ...
    def confirm(self, summary: str) -> bool: ...
    def ask(self, question: str) -> str | None: ...
    def step(self, text: str) -> None: ...
    def mark(self, fx: float, fy: float, label: str) -> None: ...
    def clear_view(self, clear: bool) -> None: ...


_POINT = {"type": "integer", "description": "pixel in the latest screenshot"}
STEP = {
    "type": "object",
    "properties": {
        "do": {
            "type": "string",
            "enum": ["click", "double_click", "right_click", "middle_click", "move", "drag", "scroll", "type", "key", "wait"],
        },
        "x": _POINT,
        "y": _POINT,
        "to_x": _POINT,
        "to_y": _POINT,
        "target": {"type": "string", "description": "clicks and drags: the exact visible label, or what it is"},
        "text": {"type": "string", "description": "type: the text. A newline presses Enter."},
        "keys": {"type": "string", "description": "key: for example enter, ctrl+l, ctrl+shift+t, pagedown"},
        "amount": {"type": "integer", "description": "scroll: wheel notches, positive is down"},
        "sideways": {"type": "integer", "description": "scroll: horizontal notches, positive is right"},
        "seconds": {"type": "number", "description": "wait: up to 10"},
        "confirm": {
            "type": "string",
            "description": "Set when this step sends, posts, buys, deletes, submits, installs or changes an "
            "account or anything hard to undo: one sentence saying exactly what will happen. The user must approve it.",
        },
    },
    "required": ["do"],
}  # fmt: skip


def _tool(name: str, description: str, props: dict, required: list[str]) -> dict:
    schema = {"type": "object", "properties": props, "required": required}
    return {"name": name, "description": description, "inputSchema": schema}


TOOLS = [
    _tool("look", "Take a fresh screenshot and list the open windows.", {}, []),
    _tool(
        "zoom",
        "See one area of the screen at full resolution, for small text. Coordinates are latest-screenshot pixels; "
        "keep using the full screenshot's coordinates for clicks.",
        {"x": _POINT, "y": _POINT, "width": {"type": "integer"}, "height": {"type": "integer"}},
        ["x", "y", "width", "height"],
    ),
    _tool(
        "act",
        "Do one or more mouse and keyboard steps in order, then get a new screenshot. Group steps that do not need a "
        "look in between (click a field, type, press enter). Stops early if the focus moves unexpectedly. It already waits for the screen to settle, so add a wait step only for something known to be slow.",
        {"steps": {"type": "array", "items": STEP, "minItems": 1, "maxItems": 12}},
        ["steps"],
    ),
    _tool(
        "open_app",
        "Start an installed application, or switch to it if it is open. Then get a new screenshot.",
        {"name": {"type": "string"}, "new_window": {"type": "boolean"}},
        ["name"],
    ),
    _tool(
        "open_url",
        "Open a web address in the default browser. Then get a new screenshot.",
        {"url": {"type": "string"}},
        ["url"],
    ),
    _tool(
        "window",
        "Switch to a window, or ask it to close, by its id from the window list.",
        {"id": {"type": "integer"}, "do": {"type": "string", "enum": ["focus", "close"]}},
        ["id", "do"],
    ),
    _tool(
        "ask_user",
        "Ask the user a short question and wait for the answer. Only when you cannot continue without it.",
        {"question": {"type": "string"}},
        ["question"],
    ),
]

SETTLE_MAX = 1.6
SHOWN = [{"type": "text", "text": "Show mode: not done. Explain this step to the user in words."}]
CLICKS = {"click": ("left", 1), "double_click": ("left", 2), "right_click": ("right", 1), "middle_click": ("middle", 1)}


@dataclass
class Shot:
    size: tuple[int, int]  # what Claude saw
    output: str
    focus: int | None


@dataclass
class Desktop:
    host: Host
    width: int = 1440
    connect: Callable[[], Wayland] = Wayland
    wayland: Wayland | None = None
    shot: Shot | None = None
    typed: dict[int | None, str] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def wl(self) -> Wayland:
        if self.wayland is None:
            self.wayland = self.connect()
        return self.wayland

    def drop(self) -> None:
        """Forget a broken connection; the next call reconnects."""
        if self.wayland:
            self.wayland.close()
        self.wayland = None

    def release(self) -> None:
        with self.lock:
            if self.wayland:
                try:
                    self.wayland.release_all()
                except Exception:
                    self.drop()

    # -------------------------------------------------------------- calls

    def call(self, name: str, args: dict[str, Any]) -> list[dict]:
        """Run one tool; returns MCP content. One at a time, also while a confirmation is open."""
        handler = getattr(self, f"_do_{name}", None)
        if handler is None or name not in {t["name"] for t in TOOLS}:
            raise Refused(f"there is no tool called {name}")
        with self.lock:
            self._alive()
            try:
                return handler(args)
            except (OSError, RuntimeError) as e:
                if not isinstance(e, niri.NiriError):
                    self.drop()
                raise Refused(f"the desktop did not respond: {e}") from e
            finally:
                if self.wayland:
                    try:
                        self.wayland.release_all()
                    except (OSError, RuntimeError):
                        self.drop()

    def _alive(self) -> None:
        if not self.host.running():
            raise Stopped("The user stopped this task. Do nothing more.")

    def _pause(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            self._alive()
            time.sleep(min(left, 0.05))

    # -------------------------------------------------------------- seeing

    def look(self, note: str = "") -> list[dict]:
        with self.lock:
            return self._look(note)

    def _look(self, note: str = "") -> list[dict]:
        focused = niri.focused_window()
        if focused and safety.vault(focused.get("app_id") or ""):
            raise Refused("a password manager or password prompt is open; ask the user to finish there first")
        output = (niri.focused_output() or {}).get("name", "")
        img = self._capture(output)
        if img.width > self.width:
            img = img.resize((self.width, round(img.height * self.width / img.width)), Image.Resampling.LANCZOS)
        self.shot = Shot(img.size, output, focused["id"] if focused else None)
        text = f"Screenshot {img.width}x{img.height}.\n{self._windows()}"
        return [_image(img), {"type": "text", "text": f"{note}\n{text}" if note else text}]

    def _capture(self, output: str) -> Image.Image:
        """A screenshot without Skyhook's own display in it."""
        self.host.clear_view(True)
        try:
            return self.wl().screenshot(output)
        finally:
            self.host.clear_view(False)

    def _windows(self) -> str:
        spaces = {w["id"]: w for w in niri.workspaces()}
        lines = []
        for w in sorted(niri.windows(), key=lambda w: w["id"]):
            app = w.get("app_id") or "unknown"
            title = "(hidden)" if safety.vault(app) else (w.get("title") or "")[:90]
            space = spaces.get(w.get("workspace_id"), {})
            state = " FOCUSED" if w["is_focused"] else "" if space.get("is_active") else " (other workspace)"
            lines.append(f"- id {w['id']}: {app}: {title}{state}")
        return "Windows:\n" + ("\n".join(lines) or "- none")

    def _settled_look(self, note: str) -> list[dict]:
        """Wait until the screen stops changing, or SETTLE_MAX."""
        output = self.shot.output if self.shot else None
        self._pause(0.2)
        last, end = None, time.monotonic() + SETTLE_MAX
        while time.monotonic() < end:
            small = self.wl().screenshot(output, cursor=False).resize((160, 90)).convert("L")
            # A blinking caret or our own pulsing dot is a pixel or two; ignore those.
            if last is not None and sum(ImageChops.difference(small, last).histogram()[8:]) <= 6:
                break
            last = small
            self._pause(0.15)
        return self._look(note)

    def _do_look(self, _args: dict) -> list[dict]:
        self.host.step("Looking at the screen")
        return self._look()

    def _do_zoom(self, a: dict) -> list[dict]:
        shot = self._need_shot()
        if (f := niri.focused_window()) and safety.vault(f.get("app_id") or ""):
            raise Refused("a password manager is open")
        self.host.step("Reading the screen")
        img = self._capture(shot.output)
        sx, sy = img.width / shot.size[0], img.height / shot.size[1]
        x, y = max(0, _int(a, "x")), max(0, _int(a, "y"))
        w, h = max(8, _int(a, "width")), max(8, _int(a, "height"))
        box = (int(x * sx), int(y * sy), min(img.width, int((x + w) * sx)), min(img.height, int((y + h) * sy)))
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            raise Refused("that area is outside the screenshot")
        part = img.crop(box)
        factor = min(3.0, 1200 / max(part.size))
        if factor > 1:
            part = part.resize((round(part.width * factor), round(part.height * factor)), Image.Resampling.LANCZOS)
        return [_image(part), {"type": "text", "text": f"Area {x},{y} {w}x{h} of the screenshot, enlarged."}]

    # -------------------------------------------------------------- acting

    def _need_shot(self) -> Shot:
        if self.shot is None:
            raise Refused("take a screenshot with look first")
        return self.shot

    def _point(self, a: dict, kx: str = "x", ky: str = "y") -> tuple[float, float]:
        w, h = self._need_shot().size
        x, y = _int(a, kx), _int(a, ky)
        if not (0 <= x < w and 0 <= y < h):
            raise Refused(f"{x},{y} is outside the {w}x{h} screenshot")
        return (x + 0.5) / w, (y + 0.5) / h

    def _app(self) -> tuple[int | None, str, str]:
        f = niri.focused_window()
        if not f:
            return None, "", ""
        app = f.get("app_id") or ""
        if safety.vault(app):
            raise Refused("a password manager or password prompt has the focus; ask the user to finish there first")
        return f["id"], app, f.get("title") or ""

    def _approve(self, reason: str) -> None:
        """Ask, then make sure the same window still has the focus."""
        before = self._app()[0]
        if not self.host.confirm(reason):
            self._alive()
            raise Refused(f"the user said no to: {reason}. Do not try it another way; finish or ask what they want.")
        self._alive()
        if before is not None and self._app()[0] != before:
            niri.focus(before)
            self._pause(0.15)
            if self._app()[0] != before:
                raise Refused("the focused window changed while the user was deciding; look again")

    def _do_act(self, args: dict) -> list[dict]:
        shot = self._need_shot()
        steps = args.get("steps")
        if not isinstance(steps, list) or not steps or not all(isinstance(s, dict) for s in steps):
            raise Refused("steps must be a list of steps")
        for s in steps:
            self._validate(s)
        if self.host.mode == "show":
            return self._show(steps)
        if self.host.mode == "ask":
            self._approve("; ".join(describe(s) for s in steps))
        focus, done = shot.focus, []
        for i, s in enumerate(steps):
            self._alive()
            current, app, title = self._app()
            if s["do"] not in ("wait", "scroll") and current != focus:
                note = f"Stopped before step {i + 1}: another window took the focus. Done so far: {'; '.join(done) or 'nothing'}."
                return self._settled_look(note)
            try:
                if self.host.mode != "ask" and (reason := s.get("confirm") or self._reason(s, current, app, title)):
                    self._approve(str(reason))
                if s["do"] != "wait":
                    self.host.step(describe(s))
                self._perform(s, current)
            except Refused as e:
                return self._look(f"Step {i + 1} was not done: {e} Done before it: {'; '.join(done) or 'nothing'}.")
            done.append(describe(s))
            if s["do"] not in ("type", "wait", "move", "scroll"):
                self._pause(0.12)  # a click or shortcut may move the focus on purpose
            focus = self._app()[0]
        return self._settled_look("Done: " + "; ".join(done) + ".")

    def _validate(self, s: dict) -> None:
        do = s.get("do")
        if do in CLICKS or do in ("move", "drag"):
            self._point(s)
            if do != "move" and not str(s.get("target") or "").strip():
                raise Refused(f"{do} needs target: the visible label or what it is")
            if do == "drag":
                self._point(s, "to_x", "to_y")
        elif do == "type":
            if not isinstance(s.get("text"), str) or not s["text"]:
                raise Refused("type needs text")
            if len(s["text"]) > 5000:
                raise Refused("type at most 5000 characters at a time")
        elif do == "key":
            try:
                keymap.parse_chord(str(s.get("keys") or ""))
            except ValueError as e:
                raise Refused(str(e)) from e
        elif do == "scroll":
            if not _int(s, "amount", 0) and not _int(s, "sideways", 0):
                raise Refused("scroll needs amount or sideways")
        elif do != "wait":
            raise Refused(f"unknown step {do!r}")

    def _reason(self, s: dict, win: int | None, app: str, title: str) -> str | None:
        do = s["do"]
        if do in ("click", "double_click", "middle_click"):
            return safety.click_reason(str(s["target"]))
        if do == "type":
            return safety.type_reason(s["text"], app, title)
        if do == "key":
            return safety.key_reason(s["keys"], app, title, self.typed.get(win, ""))
        return None

    def _perform(self, s: dict, win: int | None) -> None:
        do, wl, out = s["do"], self.wl(), self._need_shot().output
        if do in CLICKS or do in ("move", "drag", "scroll") and "x" in s:
            fx, fy = self._point(s)
            if do != "scroll":
                self.host.mark(fx, fy, str(s.get("target") or ""))
                self._pause(0.22)
            wl.move(fx, fy, out)
            self._pause(0.05)
        if do in CLICKS:
            button, times = CLICKS[do]
            for _ in range(times):
                wl.button(button, True, out)
                time.sleep(0.03)
                wl.button(button, False, out)
                time.sleep(0.05)
        elif do == "drag":
            tx, ty = self._point(s, "to_x", "to_y")
            wl.button("left", True, out)
            for i in range(1, 21):
                self._pause(0.015)
                wl.move(fx + (tx - fx) * i / 20, fy + (ty - fy) * i / 20, out)
            self._pause(0.08)
            wl.button("left", False, out)
        elif do == "scroll":
            wl.scroll(_int(s, "sideways", 0), _int(s, "amount", 0), out)
        elif do == "type":
            wl.type_text(s["text"], self.host.running)
            self._alive()
            self.typed[win] = (self.typed.get(win, "") + s["text"]).rsplit("\n", 1)[-1]
        elif do == "key":
            wl.chord(s["keys"])
            if keymap.normalise(s["keys"])[1] == "enter":
                self.typed.pop(win, None)
            elif win in self.typed or safety.terminal(self._app()[1]):
                self.typed[win] = f"{self.typed.get(win, '')} [{s['keys']}] "  # may have edited the line
        elif do == "wait":
            self._pause(min(10.0, max(0.0, float(s.get("seconds") or 1))))

    def _show(self, steps: list[dict]) -> list[dict]:
        for s in steps:
            self.host.step(describe(s))
            if "x" in s and "y" in s:
                self.host.mark(*self._point(s), str(s.get("target") or describe(s)))
            self._pause(1.2)
        return [{"type": "text", "text": "Show mode: these steps were pointed out to the user, not done. The screen has "
                 "not changed. Explain any remaining steps in words and finish."}]  # fmt: skip

    def _gate(self, what: str, risky: bool = False) -> bool:
        """For tools without steps. False when show mode only explains."""
        if self.host.mode == "show":
            self.host.step(what)
            return False
        if risky or self.host.mode == "ask":
            self._approve(what)
        self.host.step(what)
        return True

    def _do_open_app(self, a: dict) -> list[dict]:
        name = str(a.get("name") or "").strip()
        app = apps.find(name, apps.installed()) if name else None
        if app is None:
            raise Refused(f"no installed application matches {name!r}")
        if safety.vault(f"{app.id} {app.name}"):
            raise Refused("password managers are off limits; ask the user to open it")
        if not self._gate(f"Open {app.name}"):
            return SHOWN
        before = {w["id"] for w in niri.windows()}
        ids = {app.id.lower(), app.id.split(".")[-1].lower()}
        for w in niri.windows():
            if not a.get("new_window") and (w.get("app_id") or "").lower() in ids:
                niri.focus(w["id"])
                return self._settled_look(f"{app.name} was already open; switched to it.")
        apps.launch(app)
        return self._wait_window(before, app.name)

    def _wait_window(self, before: set[int], name: str) -> list[dict]:
        end = time.monotonic() + 12
        while time.monotonic() < end:
            if new := [w["id"] for w in niri.windows() if w["id"] not in before]:
                niri.focus(new[-1])
                self._pause(0.5)
                return self._settled_look(f"{name} opened.")
            self._pause(0.15)
        return self._settled_look(f"{name} was started, but no new window appeared within 12 seconds.")

    def _do_open_url(self, a: dict) -> list[dict]:
        try:
            url = apps.web_url(str(a.get("url") or ""))
        except ValueError as e:
            raise Refused(str(e)) from e
        if not self._gate(f"Open {url}"):
            return SHOWN
        titles = {w["id"]: w.get("title") for w in niri.windows()}
        apps.open_url(url)
        end = time.monotonic() + 12
        while time.monotonic() < end:
            self._pause(0.2)
            for w in niri.windows():
                if w["id"] not in titles or (titles[w["id"]] != w.get("title") and _browser(w.get("app_id") or "")):
                    niri.focus(w["id"])
                    self._pause(0.8)
                    return self._settled_look(f"Opened {url}.")
        return self._settled_look(f"Asked the browser to open {url}; no window changed yet.")

    def _do_window(self, a: dict) -> list[dict]:
        wid = _int(a, "id")
        w = next((w for w in niri.windows() if w["id"] == wid), None)
        if w is None:
            raise Refused(f"there is no window {wid}")
        if safety.vault(w.get("app_id") or ""):
            raise Refused("that is a password manager; leave it to the user")
        name = w.get("title") or w.get("app_id") or "window"
        if a.get("do") == "close":
            if not self._gate(f"Close {name}", risky=True):
                return SHOWN
            niri.close(wid)
            return self._settled_look(f"Asked {name} to close.")
        if not self._gate(f"Switch to {name}"):
            return SHOWN
        niri.focus(wid)
        return self._settled_look(f"Switched to {name}.")

    def _do_ask_user(self, a: dict) -> list[dict]:
        question = str(a.get("question") or "").strip()
        if not question:
            raise Refused("question is empty")
        answer = self.host.ask(question)
        self._alive()
        return [{"type": "text", "text": f"The user answered: {answer}" if answer else "The user gave no answer."}]


def _browser(app: str) -> bool:
    return any(b in app.lower() for b in ("firefox", "chrom", "brave", "zen", "librewolf", "vivaldi", "edge", "opera"))


def _int(a: dict, key: str, default: int | None = None) -> int:
    v = a.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise Refused(f"{key} must be a number")
    return round(v)


def _image(img: Image.Image) -> dict:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=82)
    return {"type": "image", "data": base64.b64encode(buf.getvalue()).decode(), "mimeType": "image/jpeg"}


def describe(s: dict) -> str:
    do, target = s.get("do"), s.get("target")
    match do:
        case "click":
            return f"Click {target}"
        case "double_click":
            return f"Double-click {target}"
        case "right_click":
            return f"Right-click {target}"
        case "middle_click":
            return f"Middle-click {target}"
        case "drag":
            return f"Drag {target}"
        case "move":
            return f"Point at {target or 'the screen'}"
        case "type":
            text = str(s.get("text", "")).replace("\n", " ⏎ ")
            return f"Type “{text[:60]}{'…' if len(text) > 60 else ''}”"
        case "key":
            return f"Press {s.get('keys')}"
        case "scroll":
            return "Scroll " + ("down" if (s.get("amount") or 0) > 0 else "up" if s.get("amount") else "sideways")
        case _:
            return "Wait"
