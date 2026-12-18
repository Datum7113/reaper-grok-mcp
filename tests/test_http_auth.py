"""Streamable HTTP: bearer auth, public health, and the tunnel host check."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from reaper_grok_mcp.auth import authorization_matches, security_settings
from reaper_grok_mcp.catalog import FxCatalog
from reaper_grok_mcp.server import build_http_app
from reaper_grok_mcp.tools import AppState

TOKEN = "test-token-not-a-secret"


class RecordingClient:
    def __init__(self, connected: bool = False) -> None:
        self._connected = connected
        self.calls: list[str] = []

    def connected(self) -> bool:
        return self._connected

    def call(self, method: str, params: dict | None = None, timeout: float | None = None) -> dict:
        self.calls.append(method)
        return {"bpm": 120, "method": method}


def _app(*, disable_host_check: bool = False, allowed_hosts: list[str] | None = None, allow_eval: bool = False):
    state = AppState(
        client=RecordingClient(False),
        allow_eval=allow_eval,
        catalog=FxCatalog(None),
        eval_nonce="nonce" if allow_eval else None,
    )
    security = security_settings(disable_host_check=disable_host_check, allowed_hosts=allowed_hosts or [])
    return build_http_app(state, TOKEN, security), state


def _mcp(client: TestClient, payload: dict, token: str | None):
    headers = {"Accept": "application/json, text/event-stream"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return client.post("/mcp", json=payload, headers=headers)


def test_authorization_compare() -> None:
    assert authorization_matches("Bearer secret", "secret")
    assert authorization_matches("bearer secret", "secret")
    assert not authorization_matches(None, "secret")
    assert not authorization_matches("Bearer wrong", "secret")
    assert not authorization_matches("Bearer wrong-but-much-longer-than-the-secret", "secret")
    assert not authorization_matches("Basic secret", "secret")
    assert not authorization_matches("Bearer", "secret")
    assert not authorization_matches("Bearer secret", "")


def test_security_settings_tunnel_and_localhost() -> None:
    opened = security_settings(disable_host_check=True, allowed_hosts=[])
    assert opened.enable_dns_rebinding_protection is False
    closed = security_settings(disable_host_check=False, allowed_hosts=["machine.tailnet.ts.net"])
    assert closed.enable_dns_rebinding_protection is True
    assert "127.0.0.1:*" in closed.allowed_hosts
    assert "localhost:*" in closed.allowed_hosts
    assert "machine.tailnet.ts.net" in closed.allowed_hosts
    assert "machine.tailnet.ts.net:*" in closed.allowed_hosts


def test_missing_and_wrong_token_are_401() -> None:
    app, _state = _app(allowed_hosts=["testserver"])
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    with TestClient(app) as client:
        missing = _mcp(client, payload, None)
        wrong = _mcp(client, payload, "not-the-token")
    assert missing.status_code == 401
    assert wrong.status_code == 401
    assert missing.json() == {"error": "unauthorized"}
    assert 'Bearer realm="reaper-grok-mcp"' in missing.headers["www-authenticate"]
    assert missing.headers["cache-control"] == "no-store"


def test_health_is_public_and_leaks_nothing() -> None:
    app, _state = _app()
    with TestClient(app) as client:
        response = client.get("/health")
    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "ok"
    assert body["server"] == "reaper-grok-mcp"
    assert body["reaper_connected"] is False
    assert body["eval_enabled"] is False
    text = response.text
    assert TOKEN not in text
    assert "reaper_grok_mcp" not in text
    assert "\\" not in text and "/" not in text.replace("http://testserver/health", "")


def test_valid_token_can_call_a_tool() -> None:
    app, state = _app(allowed_hosts=["testserver"])
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0"},
        },
    }
    call = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": "get_tempo", "arguments": {}},
    }
    listed = {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}}
    with TestClient(app) as client:
        started = _mcp(client, initialize, TOKEN)
        tools = _mcp(client, listed, TOKEN)
        tempo = _mcp(client, call, TOKEN)
    assert started.status_code == 200
    assert started.headers["content-type"].startswith("application/json")
    assert started.json()["result"]["protocolVersion"] == "2025-03-26"
    names = [item["name"] for item in tools.json()["result"]["tools"]]
    assert "get_tempo" in names
    assert "add_sidechain" in names
    assert "search_fx_params" in names
    assert "eval_lua" not in names
    assert tempo.status_code == 200
    assert "120" in tempo.text
    assert state.client.calls == ["project.get_tempo"]


def test_localhost_protection_rejects_foreign_host() -> None:
    app, _state = _app()
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    with TestClient(app) as client:
        response = _mcp(client, payload, TOKEN)
    assert response.status_code == 421


def test_eval_tool_is_advertised_only_when_opted_in() -> None:
    app, _state = _app(allowed_hosts=["testserver"], allow_eval=True)
    listed = {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}}
    with TestClient(app) as client:
        tools = _mcp(client, listed, TOKEN)
    names = [item["name"] for item in tools.json()["result"]["tools"]]
    assert "eval_lua" in names


def test_health_swallows_a_broken_bridge_probe() -> None:
    app, state = _app()

    def explode() -> bool:
        raise RuntimeError("disk gone")

    state.client.connected = explode  # type: ignore[method-assign]
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["reaper_connected"] is False
