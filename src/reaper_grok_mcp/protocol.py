"""Atomic JSON files shared with the REAPER Lua bridge."""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = 1
HEARTBEAT_NAME = "heartbeat.json"
EVAL_GRANT_NAME = "eval_grant.json"
REQUESTS_DIR = "requests"
RESPONSES_DIR = "responses"
STALE_SECONDS = 4.0
CLEANUP_AGE_SECONDS = 120.0


def atomic_write_json(path: Path, payload: Any) -> None:
    """Write JSON so readers never observe a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Heartbeat:
    ts: float
    status: str
    age: float
    project: str | None
    reaper_version: str | None
    raw: dict[str, Any]

    @property
    def alive(self) -> bool:
        return self.status == "running" and self.age <= STALE_SECONDS


def read_heartbeat(bridge_dir: Path, now: float | None = None) -> Heartbeat | None:
    path = bridge_dir / HEARTBEAT_NAME
    if not path.is_file():
        return None
    try:
        data = read_json(path)
    except (OSError, json.JSONDecodeError, UnicodeError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        ts = float(data.get("ts"))
    except (TypeError, ValueError):
        return None
    moment = time.time() if now is None else now
    project = data.get("project")
    version = data.get("reaper")
    return Heartbeat(
        ts=ts,
        status=str(data.get("status") or ""),
        age=moment - ts,
        project=project if isinstance(project, str) else None,
        reaper_version=version if isinstance(version, str) else None,
        raw=data,
    )


def reaper_connected(bridge_dir: Path, now: float | None = None) -> bool:
    beat = read_heartbeat(bridge_dir, now=now)
    return beat is not None and beat.alive


def _timestamp_of(path: Path) -> float | None:
    try:
        data = read_json(path)
    except (OSError, json.JSONDecodeError, UnicodeError):
        try:
            return path.stat().st_mtime
        except OSError:
            return None
    if isinstance(data, dict):
        try:
            return float(data["ts"])
        except (KeyError, TypeError, ValueError):
            pass
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def cleanup_stale(bridge_dir: Path, max_age: float = CLEANUP_AGE_SECONDS, now: float | None = None) -> int:
    """Delete request, response, and temp files older than ``max_age`` seconds."""
    moment = time.time() if now is None else now
    removed = 0
    targets: list[Path] = []
    for folder in (REQUESTS_DIR, RESPONSES_DIR):
        directory = bridge_dir / folder
        if directory.is_dir():
            targets.extend(path for path in directory.iterdir() if path.is_file())
    if bridge_dir.is_dir():
        targets.extend(
            path
            for path in bridge_dir.iterdir()
            if path.is_file() and (path.name.endswith(".tmp") or ".tmp" in path.name)
        )
    for path in targets:
        stamp = _timestamp_of(path)
        if stamp is None:
            continue
        if moment - stamp > max_age:
            try:
                path.unlink()
            except OSError:
                continue
            removed += 1
    return removed


def write_eval_grant(bridge_dir: Path, nonce: str) -> None:
    bridge_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(
        bridge_dir / EVAL_GRANT_NAME,
        {"nonce": nonce, "created": time.time()},
    )
    try:
        os.chmod(bridge_dir / EVAL_GRANT_NAME, 0o600)
    except OSError:
        pass


def clear_eval_grant(bridge_dir: Path) -> None:
    path = bridge_dir / EVAL_GRANT_NAME
    try:
        path.unlink()
    except OSError:
        pass
