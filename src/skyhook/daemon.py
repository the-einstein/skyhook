"""The background service: runs requests, asks for approval, feeds the overlay."""

from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import signal
import sys
import time
from importlib import resources
from typing import Any

from . import config, mcp, niri, voice
from .claude import ClaudeError, Session
from .tools import Desktop, Refused

log = logging.getLogger("skyhook")
CONFIRM_SECONDS = 120
ASK_SECONDS = 300


def shorten(text: str, head: int = 600, tail: int = 300) -> str:
    """Both ends of a long approval, and plainly that something is missing."""
    if len(text) <= head + tail + 40:
        return text
    return f"{text[:head]}\n[… {len(text) - head - tail} characters not shown …]\n{text[-tail:]}"


class Daemon:
    def __init__(self, cfg: config.Config, overlay: bool = True):
        self.cfg = cfg
        self.overlay = overlay
        self.loop: asyncio.AbstractEventLoop
        self.uis: set[asyncio.StreamWriter] = set()
        self.desktop = Desktop(self, cfg.screenshot_width)
        self.speech = voice.Speech(cfg.speech_model)
        self.session: Session | None = None
        self.last_used = 0.0
        self.session_lock = asyncio.Lock()
        self.warming: asyncio.Task | None = None
        self.task: asyncio.Task | None = None
        self.active = False  # tools work only while a request runs
        self.stopping = False
        self.steps = 0
        self.pending: tuple[str, asyncio.Future] | None = None  # ("confirm" | "ask", answer)
        self.pending_id = 0
        self.finish_talking: asyncio.Event | None = None
        self.talk: asyncio.Task | None = None
        self.state: dict[str, Any] = {"state": "idle", "text": "", "detail": ""}
        self.quit = asyncio.Event()
        self.hidden = asyncio.Event()
        self.unload: asyncio.TimerHandle | None = None

    # ------------------------------------------------------- overlay events

    def emit(self, event: dict) -> None:
        raw = json.dumps(event, ensure_ascii=False).encode() + b"\n"
        for w in list(self.uis):
            if w.is_closing() or w.transport.get_write_buffer_size() > 1 << 20:
                self.uis.discard(w)
            else:
                w.write(raw)

    def show(self, state: str, text: str = "", detail: str = "") -> None:
        self.state = {"state": state, "text": text, "detail": detail, "id": self.pending_id}
        self.emit({"type": "state", **self.state})

    def settings(self) -> dict:
        return {"type": "settings", "mode": self.cfg.mode, "model": self.cfg.model,
                "models": config.MODELS, "modes": config.MODES}  # fmt: skip

    # ------------------------------------------------------- Host, called from worker threads

    @property
    def mode(self) -> str:
        return self.cfg.mode

    def running(self) -> bool:
        return self.active and not self.stopping

    def step(self, text: str) -> None:
        self.steps += 1
        self.loop.call_soon_threadsafe(self.show, "working", text)

    def mark(self, fx: float, fy: float, label: str) -> None:
        output = self.desktop.shot.output if self.desktop.shot else ""
        event = {"type": "mark", "x": fx, "y": fy, "label": label, "output": output}
        self.loop.call_soon_threadsafe(self.emit, event)

    def clear_view(self, clear: bool) -> None:
        """Hide the overlay while a screenshot is taken; returns once it is gone."""
        if not clear:
            self.loop.call_soon_threadsafe(self.emit, {"type": "peek", "on": False})
            return

        async def hide() -> None:
            if not self.uis:
                return
            self.hidden.clear()
            self.emit({"type": "peek", "on": True})
            try:
                await asyncio.wait_for(self.hidden.wait(), 0.3)
            except TimeoutError:
                pass

        asyncio.run_coroutine_threadsafe(hide(), self.loop).result()

    def confirm(self, summary: str) -> bool:
        return self._wait("confirm", summary, CONFIRM_SECONDS) is True

    def ask(self, question: str) -> str | None:
        answer = self._wait("ask", question, ASK_SECONDS)
        return answer if isinstance(answer, str) else None

    def _wait(self, kind: str, text: str, seconds: float) -> Any:
        async def wait() -> Any:
            if not self.running():
                return None
            if not self.uis:
                log.warning("nobody can answer: no overlay is connected")
                return None
            fut: asyncio.Future = self.loop.create_future()
            self.pending = (kind, fut)
            self.pending_id += 1
            self.show(kind, shorten(text))
            try:
                return await asyncio.wait_for(fut, seconds)
            except TimeoutError:
                return None
            finally:
                self.pending = None
                if self.running():
                    self.show("working", "Working")

        return asyncio.run_coroutine_threadsafe(wait(), self.loop).result()

    # ------------------------------------------------------- requests

    def submit(self, text: str) -> str:
        """A typed or spoken request, or the answer to an open question."""
        text = text.strip()
        if not text:
            return "nothing to do"
        if self.pending and self.pending[0] == "ask":
            if not self.pending[1].done():
                self.pending[1].set_result(text)
            return "answered"
        if self.task and not self.task.done():
            return "still working; stop the current request first"
        self.task = self.loop.create_task(self.run(text))
        return "started"

    async def run(self, text: str) -> None:
        began, self.steps, self.stopping, self.active = time.monotonic(), 0, False, True
        status, reply = "error", ""
        self.show("working", "Thinking", text)
        try:
            async with asyncio.timeout(self.cfg.task_minutes * 60):
                content = await asyncio.to_thread(self.desktop.look)
                images = [c for c in content if c["type"] == "image"]
                notes = "\n".join(c["text"] for c in content if c["type"] == "text")
                blocks = [
                    {"type": "image", "source": {"type": "base64", "media_type": i["mimeType"], "data": i["data"]}}
                    for i in images
                ]
                blocks.append({"type": "text", "text": f"{notes}\n\nThe user's request: {text}"})
                session = await self.ready_session()
                if self.stopping:
                    raise ClaudeError("stopped")
                result = await session.ask(blocks, self.on_claude)
            reply = str(result.get("result") or "").strip()
            status = "error" if result.get("is_error") else "done"
            reply = reply or ("Done." if status == "done" else f"Claude Code failed: {result.get('subtype')}")
        except TimeoutError:
            reply = f"Stopped after {self.cfg.task_minutes} minutes."
            await self.end_session()
        except (ClaudeError, Refused, niri.NiriError, RuntimeError, OSError) as e:
            if not self.stopping:
                log.exception("request failed")
                reply = str(e)
            await self.end_session()
        finally:
            self.active = False
            if self.stopping:
                status, reply = "stopped", "Stopped."
            self.last_used = time.monotonic()
            self.show("error" if status == "error" else "done", reply, text)
            log.info("request %s in %.1fs, %d steps", status, time.monotonic() - began, self.steps)
            if self.cfg.keep_history:
                config.add_history({
                    "request": text, "status": status, "reply": reply, "steps": self.steps,
                    "seconds": round(time.monotonic() - began, 1), "model": self.cfg.model,
                })  # fmt: skip

    async def ready_session(self) -> Session:
        async with self.session_lock:
            return await self._ready_session()

    async def _ready_session(self) -> Session:
        s = self.session
        stale = time.monotonic() - self.last_used > self.cfg.context_minutes * 60
        if s and (stale or not s.alive or (s.model, s.effort) != (self.cfg.model, self.cfg.effort)):
            await self.end_session()
            s = None
        if s is None:
            s = Session(self.cfg.model, self.cfg.effort)
            await s.start()
            self.session, self.last_used = s, time.monotonic()
        return s

    def warm_up(self) -> None:
        """Start Claude Code while the user is still typing or talking."""

        async def warm() -> None:
            try:
                await self.ready_session()
            except (ClaudeError, OSError) as e:
                log.warning("could not start Claude Code early: %s", e)

        if not self.active:
            self.warming = self.loop.create_task(warm())

    async def end_session(self) -> None:
        if self.session:
            await self.session.kill()
        self.session = None

    async def on_claude(self, event: dict) -> None:
        if event.get("type") == "system" and event.get("subtype") == "init":
            bad = [s for s in event.get("mcp_servers", []) if s.get("status") == "failed"]
            if bad:
                raise ClaudeError("Claude Code could not reach Skyhook's desktop tools")
        if event.get("type") == "assistant":
            for block in event.get("message", {}).get("content", []):
                if block.get("type") == "text" and block["text"].strip() and not self.pending:
                    self.show("working", block["text"].strip()[:200])

    async def stop(self) -> None:
        """Stop everything now: no step after this one, keys and buttons let go."""
        if self.finish_talking and self.talk:
            self.talk.cancel()
        if not (self.task and not self.task.done()):
            if self.state["state"] not in ("listening", "hearing"):
                self.show("idle")
            return
        self.stopping = True
        if self.pending and not self.pending[1].done():
            self.pending[1].set_result(None)
        await self.end_session()
        await asyncio.to_thread(self.desktop.release)

    # ------------------------------------------------------- voice

    def toggle_talk(self) -> str:
        if self.talk and not self.talk.done():
            if self.finish_talking:
                self.finish_talking.set()
            return "finishing"
        busy = self.task and not self.task.done()
        if busy and not (self.pending and self.pending[0] == "ask"):
            return "still working; stop the current request first"
        self.talk = self.loop.create_task(self.listen())
        self.warm_up()
        return "listening"

    async def listen(self) -> None:
        before = dict(self.state)
        self.finish_talking = asyncio.Event()
        loading = asyncio.ensure_future(asyncio.to_thread(self.speech.load))  # while the user is still talking
        loading.add_done_callback(lambda f: f.cancelled() or f.exception())
        try:
            self.show("listening", "Listening", before["text"] if before["state"] == "ask" else "")
            pcm = await voice.record(
                self.cfg.silence_seconds,
                self.finish_talking,
                lambda v: self.emit({"type": "level", "value": round(v, 2)}),
            )
            text = ""
            if pcm:
                self.show("hearing", "Understanding")
                text = await asyncio.to_thread(self.speech.transcribe, pcm)
            if text:
                self.submit(text)
            elif before["state"] == "ask" and self.pending:
                self.show("ask", before["text"])
            else:
                self.show("error", "I did not hear anything.")
        except asyncio.CancelledError:
            if not self.active:
                self.show("idle")
        except Exception as e:
            log.exception("voice failed")
            self.show("error", f"Voice did not work: {e}")
        finally:
            self.finish_talking = None
            if self.unload:
                self.unload.cancel()
            self.unload = self.loop.call_later(300, self.loop.run_in_executor, None, self.speech.unload)

    # ------------------------------------------------------- socket

    async def client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            hello = json.loads(await reader.readline() or b"{}")
            role = hello.get("role")
            if role == "mcp":
                await self.serve_mcp(reader, writer)
            elif role == "ui":
                self.uis.add(writer)
                self.emit(self.settings())
                self.show(self.state["state"], self.state["text"], self.state["detail"])
                while line := await reader.readline():
                    await self.on_ui(json.loads(line), writer)
            elif role == "cli":
                reply = await self.on_cli(hello)
                writer.write(json.dumps(reply).encode() + b"\n")
                await writer.drain()
        except (ValueError, ConnectionError, asyncio.LimitOverrunError) as e:
            log.warning("client dropped: %s", e)
        finally:
            self.uis.discard(writer)
            writer.close()

    async def serve_mcp(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        running: set[asyncio.Task] = set()

        async def answer(msg: dict) -> None:
            try:
                reply = await asyncio.to_thread(mcp.handle, msg, self.desktop.call)
            except Exception as e:
                log.exception("tool failed")
                error = {"code": -32603, "message": f"internal error: {type(e).__name__}"}
                reply = {"jsonrpc": "2.0", "id": msg.get("id"), "error": error}
            if reply is not None and not writer.is_closing():
                writer.write(json.dumps(reply).encode() + b"\n")
                await writer.drain()

        while line := await reader.readline():
            t = self.loop.create_task(answer(json.loads(line)))
            running.add(t)
            t.add_done_callback(running.discard)

    async def on_ui(self, m: dict, writer: asyncio.StreamWriter) -> None:
        match m.get("do"):
            case "submit":
                self.submit(str(m.get("text", "")))
            case "answer":  # only for the question on screen, not one that just replaced it
                if self.pending and self.pending[0] == "confirm" and m.get("id") == self.pending_id:
                    if not self.pending[1].done():
                        self.pending[1].set_result(m.get("yes") is True)
            case "hidden":
                self.hidden.set()
            case "stop":
                await self.stop()
            case "talk":
                self.toggle_talk()
            case "dismiss":
                if not self.active and self.state["state"] in ("done", "error"):
                    self.show("idle")
            case "history":
                writer.write(json.dumps({"type": "history", "items": config.history()}).encode() + b"\n")
            case "set":
                self.set_option(str(m.get("key")), str(m.get("value")))

    def set_option(self, key: str, value: str) -> str:
        allowed = {"mode": config.MODES, "model": None, "effort": config.EFFORTS}
        if key not in allowed or (allowed[key] and value not in allowed[key]) or not value:
            return f"cannot set {key} to {value}"
        setattr(self.cfg, key, value)
        self.cfg.save()
        self.emit(self.settings())
        return f"{key} is now {value}"

    async def on_cli(self, m: dict) -> dict:
        match m.get("do"):
            case "ask":
                return {"ok": self.submit(str(m.get("text", "")))}
            case "talk":
                return {"ok": self.toggle_talk()}
            case "stop":
                await self.stop()
                return {"ok": "stopped"}
            case "box":
                self.emit({"type": "box"})
                self.warm_up()
                return {"ok": "opened" if self.uis else "the overlay is not running"}
            case "set":
                return {"ok": self.set_option(str(m.get("key")), str(m.get("value")))}
            case "status":
                return {"ok": "running", **self.state, "mode": self.cfg.mode, "model": self.cfg.model,
                        "overlay": len(self.uis)}  # fmt: skip
        return {"error": "unknown command"}

    # ------------------------------------------------------- lifetime

    async def keep_overlay(self) -> None:
        qml = resources.files("skyhook") / "ui" / "shell.qml"
        while not self.quit.is_set():
            began = time.monotonic()
            env = {**os.environ, "SKYHOOK_SOCKET": str(config.socket_path()), "QT_QPA_PLATFORM": "wayland"}
            try:
                with open(config.state_dir() / "overlay.log", "wb") as out:
                    p = await asyncio.create_subprocess_exec("qs", "-p", str(qml), stdout=out, stderr=out, env=env)
            except FileNotFoundError:
                log.error("quickshell (qs) is not installed: no overlay, so nothing can be approved")
                return
            try:
                await p.wait()
            except asyncio.CancelledError:
                p.terminate()
                await p.wait()
                raise
            log.warning("the overlay ended; restarting it")
            await asyncio.sleep(1 if time.monotonic() - began > 10 else 5)

    async def main(self) -> None:
        self.loop = asyncio.get_running_loop()
        path = config.socket_path()
        config.state_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        lock = open(path.with_suffix(".lock"), "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Skyhook is already running") from None
        path.unlink(missing_ok=True)
        old = os.umask(0o177)
        try:
            server = await asyncio.start_unix_server(self.client, path, limit=64 * 1024 * 1024)
        finally:
            os.umask(old)
        for sig in (signal.SIGINT, signal.SIGTERM):
            self.loop.add_signal_handler(sig, self.quit.set)
        overlay = self.loop.create_task(self.keep_overlay()) if self.overlay else None
        log.info("ready on %s", path)
        await self.quit.wait()
        await self.stop()
        await self.end_session()
        if overlay:
            overlay.cancel()
            await asyncio.gather(overlay, return_exceptions=True)
        server.close()
        path.unlink(missing_ok=True)


def main(overlay: bool = True) -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(Daemon(config.Config.load(), overlay).main())
