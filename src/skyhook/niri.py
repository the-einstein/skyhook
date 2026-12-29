"""niri's IPC socket: windows, screens and focus."""

from __future__ import annotations

import json
import os
import socket
from typing import Any


class NiriError(RuntimeError):
    pass


def request(msg: Any) -> Any:
    path = os.environ.get("NIRI_SOCKET")
    if not path:
        raise NiriError("niri is not running here (NIRI_SOCKET is not set)")
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(3)
            s.connect(path)
            s.sendall(json.dumps(msg).encode() + b"\n")
            with s.makefile("rb") as f:
                reply = json.loads(f.readline())
    except (OSError, ValueError) as e:
        raise NiriError(f"niri did not answer: {e}") from e
    if "Err" in reply:
        raise NiriError(str(reply["Err"]))
    ok = reply["Ok"]
    return next(iter(ok.values())) if isinstance(ok, dict) else ok


def action(name: str, **args: Any) -> None:
    request({"Action": {name: args}})


def windows() -> list[dict]:
    return request("Windows")


def workspaces() -> list[dict]:
    return request("Workspaces")


def focused_window() -> dict | None:
    return request("FocusedWindow")


def focused_output() -> dict | None:
    return request("FocusedOutput")


def focus(window_id: int) -> None:
    action("FocusWindow", id=window_id)


def close(window_id: int) -> None:
    action("CloseWindow", id=window_id)
