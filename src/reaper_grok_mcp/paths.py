"""Locations for REAPER's resource directory, the bridge folder, and user config."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from reaper_grok_mcp.errors import UserError

SCRIPT_DIR_NAME = "reaper_grok_mcp"
BRIDGE_DIR_NAME = "reaper_grok_mcp"
BRIDGE_POINTER = "bridge_dir.txt"
TOKEN_FILENAME = "config.env"


def reaper_resource_dir(
    platform: str | None = None,
    environ: os._Environ[str] | dict[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Return REAPER's default resource directory for this operating system.

    Windows: ``%APPDATA%\\REAPER``
    macOS: ``~/Library/Application Support/REAPER``
    Linux: ``~/.config/REAPER``
    """
    system = platform if platform is not None else sys.platform
    env = os.environ if environ is None else environ
    root = Path.home() if home is None else home
    if system == "win32":
        appdata = env.get("APPDATA")
        if not appdata:
            raise UserError("APPDATA is not set, so the REAPER resource path cannot be found. Pass --reaper-path.")
        return Path(appdata) / "REAPER"
    if system == "darwin":
        return root / "Library" / "Application Support" / "REAPER"
    return root / ".config" / "REAPER"


def config_dir(
    platform: str | None = None,
    environ: os._Environ[str] | dict[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Return the per-user directory that stores the bearer token."""
    system = platform if platform is not None else sys.platform
    env = os.environ if environ is None else environ
    root = Path.home() if home is None else home
    if system == "win32":
        appdata = env.get("APPDATA")
        if not appdata:
            raise UserError("APPDATA is not set, so the token cannot be saved. Pass a config directory.")
        return Path(appdata) / "reaper-grok-mcp"
    if system == "darwin":
        return root / "Library" / "Application Support" / "reaper-grok-mcp"
    xdg = env.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else root / ".config"
    return base / "reaper-grok-mcp"


def token_file(
    platform: str | None = None,
    environ: os._Environ[str] | dict[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    return config_dir(platform, environ, home) / TOKEN_FILENAME


def script_install_path(reaper_path: Path) -> Path:
    return reaper_path / "Scripts" / SCRIPT_DIR_NAME / "reaper_bridge.lua"


def startup_path(reaper_path: Path) -> Path:
    return reaper_path / "Scripts" / "__startup.lua"


def bridge_pointer_path(reaper_path: Path) -> Path:
    return reaper_path / "Scripts" / SCRIPT_DIR_NAME / BRIDGE_POINTER


def default_bridge_dir(reaper_path: Path) -> Path:
    return reaper_path / BRIDGE_DIR_NAME


def read_bridge_pointer(reaper_path: Path) -> Path | None:
    pointer = bridge_pointer_path(reaper_path)
    if not pointer.is_file():
        return None
    text = pointer.read_text(encoding="utf-8").strip()
    if not text:
        return None
    return Path(text)


def resolve_reaper_path(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get("REAPER_RESOURCE_PATH")
    if env:
        return Path(env).expanduser()
    return reaper_resource_dir()


def resolve_bridge_dir(
    reaper_path: Path | None,
    explicit: str | None = None,
) -> Path:
    """Pick the IPC folder the server and ``reaper_bridge.lua`` both use."""
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get("REAPER_MCP_BRIDGE_DIR")
    if env:
        return Path(env).expanduser()
    if reaper_path is not None and reaper_path.is_dir():
        pointed = read_bridge_pointer(reaper_path)
        if pointed is not None:
            return pointed
        return default_bridge_dir(reaper_path)
    raise UserError(
        "No REAPER resource directory was found, so the bridge folder is unknown. "
        "Pass --bridge-dir or --reaper-path."
    )
