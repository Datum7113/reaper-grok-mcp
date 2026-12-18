"""File IPC: atomic writes, cleanup, heartbeat, timeouts, and bad responses."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from reaper_grok_mcp.client import ReaperClient
from reaper_grok_mcp.errors import BridgeError, BridgeTimeoutError, MalformedResponseError
from reaper_grok_mcp.protocol import (
    STALE_SECONDS,
    atomic_write_json,
    cleanup_stale,
    read_heartbeat,
    reaper_connected,
)
from tests.conftest import FakeBridge


def test_atomic_write_roundtrip(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "note.json"
    atomic_write_json(target, {"name": "café", "n": 1, "ok": False})
    assert target.read_text(encoding="utf-8") == '{"name":"café","n":1,"ok":false}'
    leftovers = [path for path in target.parent.iterdir() if path.name.endswith(".tmp")]
    assert leftovers == []


def test_cleanup_keeps_fresh_and_drops_old(tmp_path: Path) -> None:
    requests = tmp_path / "requests"
    responses = tmp_path / "responses"
    requests.mkdir()
    responses.mkdir()
    fresh = requests / "fresh.json"
    old = requests / "old.json"
    bad = responses / "bad.json"
    stale_tmp = requests / "partial.tmp"
    now = time.time()
    atomic_write_json(fresh, {"ts": now, "id": "a"})
    atomic_write_json(old, {"ts": now - 500, "id": "b"})
    bad.write_text("{", encoding="utf-8")
    stale_tmp.write_text("partial", encoding="utf-8")
    os.utime(bad, (now - 500, now - 500))
    os.utime(stale_tmp, (now - 500, now - 500))

    removed = cleanup_stale(tmp_path, now=now)

    assert removed == 3
    assert fresh.is_file()
    assert not old.exists()
    assert not bad.exists()
    assert not stale_tmp.exists()


def test_heartbeat_states(tmp_path: Path) -> None:
    now = 1_000_000.0
    assert read_heartbeat(tmp_path, now=now) is None
    assert reaper_connected(tmp_path, now=now) is False

    atomic_write_json(
        tmp_path / "heartbeat.json",
        {"protocol": 1, "status": "running", "ts": now - 1, "reaper": "7.0", "project": "Song"},
    )
    beat = read_heartbeat(tmp_path, now=now)
    assert beat is not None and beat.alive
    assert beat.project == "Song"
    assert reaper_connected(tmp_path, now=now)

    atomic_write_json(
        tmp_path / "heartbeat.json",
        {"protocol": 1, "status": "running", "ts": now - (STALE_SECONDS + 1), "reaper": "7.0"},
    )
    stale = read_heartbeat(tmp_path, now=now)
    assert stale is not None and not stale.alive

    atomic_write_json(
        tmp_path / "heartbeat.json",
        {"protocol": 1, "status": "stopped", "ts": now, "reaper": "7.0"},
    )
    stopped = read_heartbeat(tmp_path, now=now)
    assert stopped is not None and not stopped.alive

    (tmp_path / "heartbeat.json").write_text("{", encoding="utf-8")
    assert read_heartbeat(tmp_path, now=now) is None


def test_client_roundtrip(tmp_path: Path) -> None:
    with FakeBridge(tmp_path) as bridge:
        client = ReaperClient(tmp_path, timeout=2)
        assert client.connected()
        result = client.call("bridge.ping", {"hello": 1})
    assert result["method"] == "bridge.ping"
    assert result["params"] == {"hello": 1}
    assert bridge.seen[0]["protocol"] == 1
    assert not (tmp_path / "requests" / f"{bridge.seen[0]['id']}.json").exists()


def test_timeout_when_bridge_is_down(tmp_path: Path) -> None:
    client = ReaperClient(tmp_path, timeout=0.25)
    with pytest.raises(BridgeTimeoutError, match="not running"):
        client.call("bridge.ping", {})
    assert list((tmp_path / "requests").glob("*.json")) == []


def test_timeout_when_bridge_is_busy(tmp_path: Path) -> None:
    now = time.time()
    atomic_write_json(
        tmp_path / "heartbeat.json",
        {"protocol": 1, "status": "running", "ts": now, "reaper": "7.test", "project": "demo"},
    )
    client = ReaperClient(tmp_path, timeout=0.25)
    with pytest.raises(BridgeTimeoutError, match="alive"):
        client.call("bridge.ping", {})


def test_malformed_response(tmp_path: Path) -> None:
    with FakeBridge(tmp_path, mode="malformed"):
        client = ReaperClient(tmp_path, timeout=2)
        with pytest.raises(MalformedResponseError):
            client.call("bridge.ping", {})


def test_error_and_id_mismatch(tmp_path: Path) -> None:
    with FakeBridge(tmp_path, mode="error"):
        client = ReaperClient(tmp_path, timeout=2)
        with pytest.raises(BridgeError, match="boom from reaper"):
            client.call("bridge.ping", {})

    with FakeBridge(tmp_path, mode="mismatch"):
        client = ReaperClient(tmp_path, timeout=2)
        with pytest.raises(BridgeError, match="different request"):
            client.call("bridge.ping", {})
