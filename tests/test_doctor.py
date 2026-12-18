"""doctor reports the resource path, the script, the heartbeat, and the token."""

from __future__ import annotations

import time
from pathlib import Path

from reaper_grok_mcp.doctor import collect_checks, exit_code, format_checks
from reaper_grok_mcp.install_bridge import install_bridge
from reaper_grok_mcp.paths import script_install_path
from reaper_grok_mcp.protocol import atomic_write_json
from reaper_grok_mcp.tokens import init_token
from tests.conftest import FakeBridge


def test_missing_install_fails_with_hints(tmp_path: Path) -> None:
    reaper = tmp_path / "nope"
    checks = collect_checks(
        reaper_path=reaper,
        bridge_dir=tmp_path / "bridge",
        token_path=tmp_path / "missing.env",
        ping=True,
    )
    text = format_checks(checks)
    assert exit_code(checks) == 1
    assert "FAIL  reaper-resource" in text
    assert "FAIL  bridge-script" in text
    assert "FAIL  heartbeat" in text
    assert "FAIL  token" in text
    assert "install-bridge" in text
    assert "init-token" in text


def test_installed_live_bridge_passes(tmp_path: Path) -> None:
    reaper = tmp_path / "REAPER"
    reaper.mkdir()
    installed = install_bridge(reaper, autostart=True)
    token, _path, _action = init_token(tmp_path / "config.env")
    with FakeBridge(installed.bridge_dir):
        checks = collect_checks(
            reaper_path=reaper,
            bridge_dir=installed.bridge_dir,
            token_path=tmp_path / "config.env",
            ping=True,
        )
        text = format_checks(checks)
    assert exit_code(checks) == 0
    assert "PASS  bridge-script" in text
    assert "PASS  heartbeat" in text
    assert "PASS  roundtrip" in text
    assert "Project: demo" in text
    assert token not in text


def test_mismatched_script_fails(tmp_path: Path) -> None:
    reaper = tmp_path / "REAPER"
    reaper.mkdir()
    install_bridge(reaper)
    script = script_install_path(reaper)
    script.write_text(script.read_text(encoding="utf-8") + "\n-- local edit\n", encoding="utf-8")
    checks = collect_checks(
        reaper_path=reaper,
        bridge_dir=reaper / "reaper_grok_mcp",
        token_path=tmp_path / "missing.env",
        ping=False,
    )
    names = {check.name: check.status for check in checks}
    assert names["bridge-script"] == "fail"


def test_stale_heartbeat_fails_and_strict_promotes_warnings(tmp_path: Path) -> None:
    reaper = tmp_path / "REAPER"
    reaper.mkdir()
    installed = install_bridge(reaper, autostart=False)
    init_token(tmp_path / "config.env")
    atomic_write_json(
        installed.bridge_dir / "heartbeat.json",
        {"protocol": 1, "status": "running", "ts": time.time() - 30, "reaper": "7.test", "project": "old"},
    )
    checks = collect_checks(
        reaper_path=reaper,
        bridge_dir=installed.bridge_dir,
        token_path=tmp_path / "config.env",
        ping=True,
    )
    names = {check.name: check.status for check in checks}
    assert names["heartbeat"] == "fail"
    assert names["autostart"] == "warn"
    assert exit_code(checks) == 1

    # A live heartbeat with no autostart is only a warning, unless --strict.
    atomic_write_json(
        installed.bridge_dir / "heartbeat.json",
        {"protocol": 1, "status": "running", "ts": time.time(), "reaper": "7.test", "project": "demo"},
    )
    with FakeBridge(installed.bridge_dir):
        live = collect_checks(
            reaper_path=reaper,
            bridge_dir=installed.bridge_dir,
            token_path=tmp_path / "config.env",
            ping=True,
        )
    assert exit_code(live) == 0
    assert exit_code(live, strict=True) == 1
