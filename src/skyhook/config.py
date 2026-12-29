"""Settings (~/.config/skyhook/config.json), paths and history."""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, fields
from pathlib import Path

MODES = ("act", "ask", "show")
MODELS = ("sonnet", "opus", "haiku")
EFFORTS = ("low", "medium", "high")


def _base(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / default) / "skyhook"


def config_file() -> Path:
    return _base("XDG_CONFIG_HOME", ".config") / "config.json"


def data_dir() -> Path:
    return _base("XDG_DATA_HOME", ".local/share")


def state_dir() -> Path:
    return _base("XDG_STATE_HOME", ".local/state")


def socket_path() -> Path:
    if p := os.environ.get("SKYHOOK_SOCKET"):
        return Path(p)
    return Path(os.environ["XDG_RUNTIME_DIR"]) / "skyhook.sock"


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    tmp.replace(path)


@dataclass
class Config:
    mode: str = "act"  # act: do it, ask: approve every step, show: point only
    model: str = "sonnet"
    effort: str = "low"
    speech_model: str = "nemo-parakeet-tdt-0.6b-v2"
    silence_seconds: float = 1.6  # talking ends by itself after this much quiet
    screenshot_width: int = 1440
    task_minutes: int = 15
    context_minutes: int = 10  # follow-ups remember the last task this long
    keep_history: bool = True

    @classmethod
    def load(cls) -> Config:
        try:
            raw = json.loads(config_file().read_text())
        except FileNotFoundError:
            return cls()
        except (OSError, ValueError) as e:
            raise SystemExit(f"{config_file()} cannot be read: {e}") from e
        known = {f.name for f in fields(cls)}
        c = cls(**{k: v for k, v in raw.items() if k in known})
        c.check()
        return c

    def check(self) -> None:
        for value, allowed, what in (
            (self.mode, MODES, "mode"), (self.effort, EFFORTS, "effort"),
        ):  # fmt: skip
            if value not in allowed:
                raise SystemExit(f"{config_file()}: {what} must be one of {', '.join(allowed)}")

    def save(self) -> None:
        write_private(config_file(), json.dumps(asdict(self), indent=2) + "\n")


def add_history(entry: dict) -> None:
    path = data_dir() / "history.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), **entry}, ensure_ascii=False) + "\n")


def history(limit: int = 20) -> list[dict]:
    try:
        lines = (data_dir() / "history.jsonl").read_text().splitlines()[-limit:]
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out[::-1]
