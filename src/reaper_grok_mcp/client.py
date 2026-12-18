"""Request/response client for the file bridge inside REAPER."""

from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path
from typing import Any

from reaper_grok_mcp.errors import BridgeError, BridgeTimeoutError, MalformedResponseError
from reaper_grok_mcp.protocol import (
    PROTOCOL_VERSION,
    REQUESTS_DIR,
    RESPONSES_DIR,
    atomic_write_json,
    cleanup_stale,
    read_json,
    reaper_connected,
)

DEFAULT_TIMEOUT = 20.0
RENDER_TIMEOUT = 600.0
_POLL_SECONDS = 0.02
_MALFORMED_TRIES = 5


class ReaperClient:
    """Send one JSON command at a time and wait for the matching response file."""

    def __init__(self, bridge_dir: Path, timeout: float = DEFAULT_TIMEOUT) -> None:
        self.bridge_dir = Path(bridge_dir)
        self.timeout = timeout
        self._lock = threading.Lock()

    @property
    def requests_dir(self) -> Path:
        return self.bridge_dir / REQUESTS_DIR

    @property
    def responses_dir(self) -> Path:
        return self.bridge_dir / RESPONSES_DIR

    def connected(self, now: float | None = None) -> bool:
        return reaper_connected(self.bridge_dir, now=now)

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        with self._lock:
            return self._call_locked(method, params or {}, self.timeout if timeout is None else timeout)

    def _call_locked(self, method: str, params: dict[str, Any], timeout: float) -> Any:
        cleanup_stale(self.bridge_dir)
        request_id = uuid.uuid4().hex
        payload = {
            "protocol": PROTOCOL_VERSION,
            "id": request_id,
            "method": method,
            "params": params,
            "ts": time.time(),
        }
        request_path = self.requests_dir / f"{request_id}.json"
        response_path = self.responses_dir / f"{request_id}.json"
        atomic_write_json(request_path, payload)
        deadline = time.time() + timeout
        malformed = 0
        try:
            while time.time() < deadline:
                if not response_path.exists():
                    time.sleep(_POLL_SECONDS)
                    continue
                try:
                    data = read_json(response_path)
                except (OSError, ValueError, UnicodeError) as exc:
                    malformed += 1
                    if malformed >= _MALFORMED_TRIES:
                        self._discard(response_path)
                        raise MalformedResponseError(
                            "REAPER wrote a response that is not valid JSON. "
                            "Restart the bridge script in REAPER."
                        ) from exc
                    time.sleep(_POLL_SECONDS)
                    continue
                self._discard(response_path)
                self._discard(request_path)
                return self._interpret(data, request_id)
        finally:
            # Drop an unanswered request so a late poll does not run it after
            # the caller has already given up. A response that won the race
            # is read below.
            if not response_path.exists():
                self._discard(request_path)
        if response_path.exists():
            try:
                data = read_json(response_path)
            except (OSError, ValueError, UnicodeError) as exc:
                self._discard(response_path)
                raise MalformedResponseError("REAPER wrote a response that is not valid JSON.") from exc
            self._discard(response_path)
            return self._interpret(data, request_id)
        if not self.connected():
            raise BridgeTimeoutError(
                "REAPER bridge is not running. Open REAPER and run "
                "Scripts/reaper_grok_mcp/reaper_bridge.lua, or restart REAPER after "
                "install-bridge --autostart. Check with: reaper-grok-mcp doctor"
            )
        raise BridgeTimeoutError(
            "REAPER bridge is alive but did not answer in time. It may be inside a "
            "render, a modal dialog, or a long script. Try again when REAPER is idle."
        )

    @staticmethod
    def _interpret(data: Any, request_id: str) -> Any:
        if not isinstance(data, dict) or data.get("id") != request_id:
            raise BridgeError("REAPER returned a response for a different request.")
        if not data.get("ok"):
            error = data.get("error")
            message = "REAPER bridge returned an error."
            if isinstance(error, dict) and error.get("message"):
                message = str(error["message"])
            elif isinstance(error, str) and error:
                message = error
            raise BridgeError(message)
        return data.get("result")

    @staticmethod
    def _discard(path: Path) -> None:
        try:
            path.unlink()
        except OSError:
            pass
