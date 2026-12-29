"""A minimal MCP server: JSON-RPC messages in, JSON-RPC messages out."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .tools import TOOLS, Refused, Stopped


def handle(msg: dict, call: Callable[[str, dict], list[dict]]) -> dict | None:
    """Answer one message; None for notifications."""
    if "id" not in msg or "method" not in msg:
        return None
    params = msg.get("params") or {}
    result: Any
    match msg["method"]:
        case "initialize":
            result = {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "skyhook", "version": "0.1.0"},
            }
        case "tools/list":
            result = {"tools": TOOLS}
        case "tools/call":
            try:
                result = {"content": call(str(params.get("name")), params.get("arguments") or {})}
            except (Refused, Stopped) as e:
                result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
        case "ping":
            result = {}
        case other:
            return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": f"no method {other}"}}
    return {"jsonrpc": "2.0", "id": msg["id"], "result": result}
