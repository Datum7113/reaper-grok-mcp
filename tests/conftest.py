"""Shared fixtures. Tests never touch a real REAPER install or the user's token file."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from reaper_grok_mcp.protocol import atomic_write_json


@pytest.fixture(autouse=True)
def _isolate_reaper_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "REAPER_MCP_TOKEN",
        "REAPER_RESOURCE_PATH",
        "REAPER_MCP_BRIDGE_DIR",
        "REAPER_MCP_ALLOW_EVAL",
        "REAPER_MCP_HOST",
        "REAPER_MCP_PORT",
    ):
        monkeypatch.delenv(name, raising=False)


class FakeBridge:
    """Background stand-in for ``reaper_bridge.lua`` using the same JSON files."""

    def __init__(self, directory: Path, mode: str = "echo") -> None:
        self.directory = Path(directory)
        self.mode = mode
        self.stop = threading.Event()
        self.seen: list[dict] = []
        self._thread = threading.Thread(target=self._run, name="fake-reaper-bridge", daemon=True)
        (self.directory / "requests").mkdir(parents=True, exist_ok=True)
        (self.directory / "responses").mkdir(parents=True, exist_ok=True)

    def __enter__(self) -> FakeBridge:
        self._beat()
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop.set()
        self._thread.join(timeout=2)

    def _beat(self) -> None:
        atomic_write_json(
            self.directory / "heartbeat.json",
            {
                "protocol": 1,
                "status": "running",
                "ts": time.time(),
                "reaper": "7.test",
                "project": "demo",
            },
        )

    def _answer(self, path: Path) -> None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(data, dict) or "id" not in data:
            return
        self.seen.append(data)
        request_id = str(data["id"])
        dest = self.directory / "responses" / f"{request_id}.json"
        if self.mode == "malformed":
            dest.write_text("{", encoding="utf-8")
        elif self.mode == "error":
            atomic_write_json(
                dest,
                {
                    "protocol": 1,
                    "id": request_id,
                    "ok": False,
                    "error": {"code": "nope", "message": "boom from reaper"},
                    "ts": time.time(),
                },
            )
        elif self.mode == "mismatch":
            atomic_write_json(
                dest,
                {"protocol": 1, "id": "someone-else", "ok": True, "result": {}, "ts": time.time()},
            )
        else:
            atomic_write_json(
                dest,
                {
                    "protocol": 1,
                    "id": request_id,
                    "ok": True,
                    "result": {"method": data.get("method"), "params": data.get("params")},
                    "ts": time.time(),
                },
            )
        path.unlink(missing_ok=True)

    def _run(self) -> None:
        while not self.stop.is_set():
            self._beat()
            for path in list((self.directory / "requests").glob("*.json")):
                self._answer(path)
            self.stop.wait(0.01)
