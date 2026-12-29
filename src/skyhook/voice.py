"""Microphone to text, on this computer only."""

from __future__ import annotations

import asyncio
import gc
import threading
from collections.abc import Callable

import numpy as np

RATE = 16_000
CHUNK = RATE // 20 * 2  # 50 ms of 16-bit samples
MAX_SECONDS = 60


class Endpoint:
    """Decides when the speaker has finished. Learns the room's noise as it goes."""

    def __init__(self, silence: float, give_up: float = 6.0):
        self.silence, self.give_up = silence, give_up
        self.floor: float | None = None
        self.spoke = 0.0
        self.quiet = 0.0
        self.total = 0.0
        self.level = 0.0

    @property
    def heard(self) -> bool:
        return self.spoke >= 0.2

    def feed(self, pcm: bytes) -> bool:
        """Add audio; True when recording should end."""
        x = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768
        if not len(x):
            return False
        dt = len(x) / RATE
        rms = float(np.sqrt(np.mean((x - x.mean()) ** 2)))
        self.total += dt
        self.floor = rms if self.floor is None else min(rms, self.floor * 1.01 + 1e-6)
        self.level = min(1.0, rms * 12)
        if rms > max(0.006, self.floor * 3):
            self.spoke += dt
            self.quiet = 0.0
        else:
            self.quiet += dt
        if self.heard:
            return self.quiet >= self.silence or self.total >= MAX_SECONDS
        return self.total >= self.give_up


async def record(silence: float, finish: asyncio.Event, on_level: Callable[[float], None]) -> bytes | None:
    """Record until the speaker stops, or `finish` is set. None when nothing was said."""
    proc = await asyncio.create_subprocess_exec(
        "pw-record", "--rate", str(RATE), "--channels", "1", "--format", "s16", "--raw", "-",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    assert proc.stdout
    end, audio = Endpoint(silence), bytearray()
    try:
        while not finish.is_set():
            try:
                pcm = await asyncio.wait_for(proc.stdout.readexactly(CHUNK), 3)
            except (asyncio.IncompleteReadError, TimeoutError):
                if not audio:
                    raise RuntimeError("the microphone gave no sound; check the input device") from None
                break
            audio += pcm
            over = end.feed(pcm)
            on_level(end.level)
            if over:
                break
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
    return bytes(audio) if end.heard else None


class Speech:
    """The speech model. Loads in about half a second and holds 1 GB, so it is let go when idle."""

    def __init__(self, name: str):
        self.name = name
        self._model = None
        self._lock = threading.Lock()

    def load(self):
        with self._lock:
            if self._model is None:
                import onnx_asr
                import onnxruntime as ort

                opts = ort.SessionOptions()
                opts.intra_op_num_threads = 4
                self._model = onnx_asr.load_model(
                    self.name, quantization="int8", providers=["CPUExecutionProvider"], sess_options=opts
                )
            return self._model

    def unload(self) -> None:
        with self._lock:
            self._model = None
        gc.collect()

    def transcribe(self, pcm: bytes) -> str:
        wave = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768
        return str(self.load().recognize(wave, sample_rate=RATE)).strip()
