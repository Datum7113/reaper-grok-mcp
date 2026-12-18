"""Bearer token storage. The token is a local secret; never log it."""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path

from reaper_grok_mcp.errors import UserError
from reaper_grok_mcp.paths import token_file

TOKEN_KEY = "REAPER_MCP_TOKEN"


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise UserError(f"Could not read {path}: {exc}") from exc
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        values[key] = value
    return values


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def write_token_file(path: Path, token: str) -> None:
    existing: dict[str, str] = {}
    lines: list[str] = []
    if path.is_file():
        existing = parse_env_file(path)
        raw = path.read_text(encoding="utf-8").splitlines()
        replaced = False
        for line in raw:
            if line.strip().startswith(f"{TOKEN_KEY}="):
                if not replaced:
                    lines.append(f"{TOKEN_KEY}={token}")
                    replaced = True
                continue
            lines.append(line)
        if not replaced:
            lines.append(f"{TOKEN_KEY}={token}")
    else:
        lines = [
            "# reaper-grok-mcp local secret. Do not commit or paste into chat.",
            f"{TOKEN_KEY}={token}",
        ]
    existing[TOKEN_KEY] = token
    _ = existing
    text = "\n".join(lines)
    if not text.endswith("\n"):
        text += "\n"
    _write_private(path, text)


def load_token(explicit: str | None = None, path: Path | None = None) -> str | None:
    if explicit and explicit.strip():
        return explicit.strip()
    env = os.environ.get(TOKEN_KEY, "").strip()
    if env:
        return env
    file_path = path if path is not None else token_file()
    if not file_path.is_file():
        return None
    value = parse_env_file(file_path).get(TOKEN_KEY, "").strip()
    return value or None


def init_token(path: Path | None = None, rotate: bool = False, show: bool = False) -> tuple[str, Path, str]:
    """Create, rotate, or reveal the token.

    Returns ``(token, path, action)`` where action is ``created``, ``rotated``,
    or ``existing``.
    """
    file_path = path if path is not None else token_file()
    current = None
    if file_path.is_file():
        current = parse_env_file(file_path).get(TOKEN_KEY, "").strip() or None
    if current and not rotate:
        if show:
            return current, file_path, "existing"
        raise UserError(
            f"A token already exists at {file_path}. "
            "Run `reaper-grok-mcp init-token --show` to print the connector header, "
            "or `--rotate` to replace the token."
        )
    token = secrets.token_urlsafe(32)
    write_token_file(file_path, token)
    return token, file_path, "rotated" if current else "created"


def token_file_mode(path: Path) -> int | None:
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return None


def header_line(token: str) -> str:
    return f"Authorization: Bearer {token}"
