"""The MCP side of a tool this service offers a model run: one endpoint, answered here.

The harness (Codex or Claude Code) is handed an endpoint of ours and a key, and speaks MCP to it
(Codex reads the entry through ``codexrun.servers``). Two things answer that
way: the page reader (``pagereader.py``), for a research run, and the assistant's tools
(``assistant.py``). Either is open to one run, for as long as that run lasts, by a key that travels
in the environment and never on a command line.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from . import __version__

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26")  # the MCP revisions this server speaks


def entry(endpoint: str, key_variable: str, seconds: float) -> dict[str, Any]:
    """The MCP server entry the harness is given: where the tools are, and where it finds the key."""
    return {
        "type": "http",
        "url": endpoint,
        "headers": {"Authorization": "Bearer ${" + key_variable + "}"},
        "timeout": int(seconds * 1000),
    }


def bearer(authorization: str) -> str:
    """The key a request's ``Authorization`` header carries; empty when it carries none."""
    scheme, _, key = authorization.partition(" ")
    return key.strip() if scheme.lower() == "bearer" else ""


async def respond(
    message: Any,
    *,
    server: str,
    tools: list[dict[str, Any]],
    call: Callable[[str, dict[str, Any]], Awaitable[tuple[str, bool]]],
) -> dict[str, Any] | None:
    """Answer one MCP message; ``None`` when none is due.

    ``tools`` are the tools on offer, as MCP describes them; ``call`` is given the name of one and
    what it was asked, and gives back its answer as text and whether that answer is a failure.
    """
    if not isinstance(message, dict) or "method" not in message or "id" not in message:
        return None  # a notification, or something that is not ours to answer
    method, arguments = message["method"], message.get("params") or {}
    if method == "initialize":
        asked = arguments.get("protocolVersion")
        result: dict[str, Any] = {
            "protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": server, "version": __version__},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": tools}
    elif method == "tools/call" and any(tool["name"] == arguments.get("name") for tool in tools):
        given = arguments.get("arguments")
        text, failed = await call(arguments["name"], given if isinstance(given, dict) else {})
        result = {"content": [{"type": "text", "text": text}], "isError": failed}
    else:  # including the discovery call of a newer revision: the client then falls back to ours
        error = {"code": -32601, "message": f"Method not found: {method}"}
        return {"jsonrpc": "2.0", "id": message["id"], "error": error}
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}
