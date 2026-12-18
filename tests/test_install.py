"""Cross-platform REAPER paths and idempotent startup registration."""

from __future__ import annotations

from pathlib import Path

import pytest

from reaper_grok_mcp.errors import UserError
from reaper_grok_mcp.install_bridge import AUTOSTART_BEGIN, AUTOSTART_END, install_bridge, patch_startup
from reaper_grok_mcp.paths import bridge_pointer_path, reaper_resource_dir, script_install_path


def test_resource_paths() -> None:
    home = Path("/home/demo")
    windows = reaper_resource_dir("win32", {"APPDATA": r"C:\Users\demo\AppData\Roaming"}, home)
    assert windows == Path(r"C:\Users\demo\AppData\Roaming") / "REAPER"
    mac = reaper_resource_dir("darwin", {}, home)
    assert mac == home / "Library" / "Application Support" / "REAPER"
    linux = reaper_resource_dir("linux", {}, home)
    assert linux == home / ".config" / "REAPER"
    with pytest.raises(UserError, match="APPDATA"):
        reaper_resource_dir("win32", {}, home)


def test_install_copies_script_and_autostart_is_idempotent(tmp_path: Path) -> None:
    reaper = tmp_path / "REAPER"
    reaper.mkdir()
    startup = reaper / "Scripts" / "__startup.lua"
    startup.parent.mkdir(parents=True)
    startup.write_text("-- my mixer startup\nreaper.ClearConsole()\n", encoding="utf-8")

    first = install_bridge(reaper, autostart=True)
    assert first.script_path == script_install_path(reaper)
    assert first.script_path.is_file()
    assert first.startup_changed is True
    text = startup.read_text(encoding="utf-8")
    assert text.count(AUTOSTART_BEGIN) == 1
    assert AUTOSTART_END in text
    assert text.startswith("-- my mixer startup")
    assert "reaper.ClearConsole()" in text

    startup.write_text(text + "-- after the bridge\n", encoding="utf-8")
    second = install_bridge(reaper, autostart=True)
    assert second.startup_changed is False
    again = startup.read_text(encoding="utf-8")
    assert again.count(AUTOSTART_BEGIN) == 1
    assert again.startswith("-- my mixer startup")
    assert "-- after the bridge" in again


def test_bridge_pointer_is_replaced_when_the_default_returns(tmp_path: Path) -> None:
    reaper = tmp_path / "REAPER"
    reaper.mkdir()
    custom = tmp_path / "ipc"
    install_bridge(reaper, bridge_dir=custom)
    pointer = bridge_pointer_path(reaper)
    assert pointer.is_file()
    assert pointer.read_text(encoding="utf-8").strip() == str(custom)
    assert custom.is_dir()

    install_bridge(reaper)
    assert not pointer.exists()
    assert (reaper / "reaper_grok_mcp").is_dir()


def test_broken_startup_marker_is_not_rewritten() -> None:
    with pytest.raises(UserError, match="end marker"):
        patch_startup("-- BEGIN reaper-grok-mcp\nreaper.ShowConsoleMsg('hi')\n")


def test_missing_resource_directory(tmp_path: Path) -> None:
    with pytest.raises(UserError, match="does not exist"):
        install_bridge(tmp_path / "missing")
