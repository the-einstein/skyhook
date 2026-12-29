"""The `skyhook` command."""

from __future__ import annotations

import argparse
import json
import shutil
import socket
import subprocess
import sys
import threading

from . import config


def send(msg: dict) -> dict:
    with socket.socket(socket.AF_UNIX) as s:
        try:
            s.connect(str(config.socket_path()))
        except OSError:
            raise SystemExit("Skyhook is not running. Start it with: skyhook daemon") from None
        s.sendall(json.dumps({"role": "cli", **msg}).encode() + b"\n")
        with s.makefile("rb") as f:
            return json.loads(f.readline() or b"{}")


def mcp_bridge() -> None:
    """Connect Claude Code's stdio to the running daemon."""
    s = socket.socket(socket.AF_UNIX)
    s.connect(str(config.socket_path()))
    s.sendall(b'{"role": "mcp"}\n')

    def up() -> None:
        while line := sys.stdin.buffer.readline():
            s.sendall(line)
        s.shutdown(socket.SHUT_WR)

    threading.Thread(target=up, daemon=True).start()
    with s.makefile("rb") as f:
        while line := f.readline():
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()


def doctor() -> int:
    from . import niri
    from .wl import Wayland

    bad = 0

    def check(name: str, test) -> None:
        nonlocal bad
        try:
            print(f"ok    {name}: {test()}")
        except (Exception, SystemExit) as e:
            bad += 1
            print(f"FAIL  {name}: {e}")

    def need(cmd: str) -> str:
        if not (p := shutil.which(cmd)):
            raise RuntimeError(f"`{cmd}` is not installed")
        return p

    def signed_in() -> str:
        r = subprocess.run([need("claude"), "auth", "status"], capture_output=True, text=True, timeout=20)
        if r.returncode:
            raise RuntimeError("not signed in; run: claude auth login")
        return "signed in"

    def screen() -> str:
        w = Wayland()
        size = w.screenshot((niri.focused_output() or {}).get("name")).size
        w.close()
        return f"captured {size[0]}x{size[1]}; pointer and keyboard available"

    check("niri", lambda: niri.request("Version"))
    check("screen and input", screen)
    check("Claude Code", signed_in)
    check("overlay", lambda: need("qs"))
    check("microphone tool", lambda: need("pw-record"))
    check("app launcher", lambda: need("gtk-launch"))
    check("daemon", lambda: send({"do": "status"})["ok"])
    return 1 if bad else 0


def main() -> None:
    p = argparse.ArgumentParser(prog="skyhook", description="Talk or type, and Claude Code operates your desktop.")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("daemon", help="run the background service")
    d.add_argument("--no-overlay", action="store_true", help="do not start the on-screen display")
    sub.add_parser("ask", help="give it a request").add_argument("text", nargs="+")
    sub.add_parser("talk", help="start or finish talking")
    sub.add_parser("box", help="open the command box")
    sub.add_parser("stop", help="stop everything now")
    sub.add_parser("status", help="show what it is doing")
    sub.add_parser("history", help="show recent requests")
    sub.add_parser("doctor", help="check that everything it needs is there")
    sub.add_parser("speech-model", help="download and load the speech model now")
    s = sub.add_parser("set", help="change a setting: mode act|ask|show, model NAME, effort low|medium|high")
    s.add_argument("key", choices=["mode", "model", "effort"])
    s.add_argument("value")
    sub.add_parser("mcp", help="(used by Claude Code) the desktop tools")
    a = p.parse_args()
    match a.cmd:
        case "daemon":
            from .daemon import main as run

            run(not a.no_overlay)
        case "mcp":
            mcp_bridge()
        case "doctor":
            raise SystemExit(doctor())
        case "history":
            for h in config.history()[::-1]:
                print(
                    f"{h['at']}  [{h['status']}, {h['seconds']}s, {h['steps']} steps] {h['request']}\n    {h['reply']}"
                )
        case "speech-model":
            from .voice import Speech

            print("Loading (the first time downloads about 650 MB)…")
            Speech(config.Config.load().speech_model).load()
            print("ready")
        case "ask":
            print(send({"do": "ask", "text": " ".join(a.text)}).get("ok"))
        case "set":
            print(send({"do": "set", "key": a.key, "value": a.value}).get("ok"))
        case "status":
            print(json.dumps(send({"do": "status"}), indent=2, ensure_ascii=False))
        case _:
            print(send({"do": a.cmd}).get("ok"))


if __name__ == "__main__":
    main()
