"""Streamable HTTP and stdio MCP server."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from reaper_grok_mcp import __version__
from reaper_grok_mcp.auth import authorization_matches
from reaper_grok_mcp.tools import AppState, register_tools

INSTRUCTIONS = """
You control a REAPER project on the user's machine through reaper-grok-mcp.
Audio never leaves the machine; only tool arguments and results do.

Track refs are a 0-based index as a string ("0"), "master", or a GUID from list_tracks.
Item refs are a 0-based index on that track or an item GUID.
MIDI times are quarter-note beats unless unit is "seconds" (1 beat = a quarter note, 0.25 = a 16th).
Arrange cursor, loop, and marker times are seconds unless the tool says otherwise.
Volume is dB (0 = unity). Pan is -1 left, 0 center, 1 right.
FX channels are 1-16 for MIDI.

Before adding a plugin by a product name, call search_installed_fx.
Before changing a synth such as Serum 2, call search_fx_params and use the returned index.
Add instruments with the VST3i: prefix (or the full name from the search).
Prefer add_sidechain for kick-to-bass sidechain routing (source 1-2 into destination 3-4).
Do not delete tracks, clear notes, or render unless the user asked.
eval_lua does not exist unless the user started the server with --allow-eval.
""".strip()


def build_mcp(state: AppState) -> MCPServer:
    mcp = MCPServer(
        "reaper-grok-mcp",
        instructions=INSTRUCTIONS,
        version=__version__,
    )
    register_tools(mcp, state)
    return mcp


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return value.decode("latin-1")
    return None


class BearerAuthMiddleware:
    """Require ``Authorization: Bearer <token>`` on every route except ``/health``.

    Implemented as raw ASGI middleware so it does not wrap the receive/send
    channels the way Starlette's ``BaseHTTPMiddleware`` does.
    """

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or ""
        if path.rstrip("/") == "/health":
            await self.app(scope, receive, send)
            return
        if not authorization_matches(_header(scope, b"authorization"), self.token):
            body = b'{"error":"unauthorized"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"www-authenticate", b'Bearer realm="reaper-grok-mcp"'),
                        (b"content-length", str(len(body)).encode("ascii")),
                        (b"cache-control", b"no-store"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def build_http_app(
    state: AppState,
    token: str,
    transport_security: TransportSecuritySettings,
) -> ASGIApp:
    """ASGI app with ``/mcp`` (Streamable HTTP, JSON responses) and ``/health``."""
    mcp = build_mcp(state)

    @mcp.custom_route("/health", methods=["GET"], include_in_schema=False)
    async def health(_: Request) -> JSONResponse:
        connected = False
        try:
            connected = bool(state.client.connected())
        except Exception:
            connected = False
        payload: dict[str, Any] = {
            "status": "ok",
            "server": "reaper-grok-mcp",
            "version": __version__,
            "reaper_connected": connected,
            "eval_enabled": bool(state.allow_eval),
        }
        return JSONResponse(payload)

    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        transport_security=transport_security,
        host="127.0.0.1",
    )
    return BearerAuthMiddleware(app, token)
