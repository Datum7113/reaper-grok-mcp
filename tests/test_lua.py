"""The packaged ReaScript parses, and its pure helpers pass under Lua 5.4."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from importlib.resources import files


def _source() -> tuple[Path, str]:
    resource = files("reaper_grok_mcp").joinpath("lua/reaper_bridge.lua")
    path = Path(str(resource))
    return path, path.read_text(encoding="utf-8")


def test_bridge_has_no_external_runtime() -> None:
    _path, source = _source()
    assert "reaper.defer" in source
    assert "heartbeat.json" in source
    assert "EnumerateFiles" in source
    assert "eval_grant.json" in source
    # The script REAPER loads must not shell out or import anything.
    # os.execute appears only inside self_test(), which creates temp
    # directories and runs only when `reaper` is absent and `--self-test`
    # is passed. The entry point below that function must not shell out.
    runtime, marker, after_self_test = source.partition("local function self_test()")
    assert marker and after_self_test
    entry_at = after_self_test.rfind("if reaper then")
    assert entry_at != -1
    entry = after_self_test[entry_at:]
    assert "os.execute" not in runtime
    assert "os.execute" not in entry
    assert "start_bridge()" in entry
    assert "self_test()" in entry
    assert "io.popen" not in source
    assert "require(" not in source
    assert "luasocket" not in source.lower()
    assert "socket.core" not in source.lower()


def test_lua_syntax_and_self_test() -> None:
    path, _source_text = _source()
    lua = shutil.which("lua") or shutil.which("lua5.4")
    luac = shutil.which("luac") or shutil.which("luac5.4")
    if not lua and not luac:
        pytest.skip("lua and luac are not installed")
    if luac:
        subprocess.run([luac, "-p", str(path)], check=True)
    if lua:
        completed = subprocess.run([lua, str(path), "--self-test"], capture_output=True, text=True, check=False)
        assert completed.returncode == 0, completed.stderr
        assert "self-test ok" in completed.stdout
        refused = subprocess.run([lua, str(path)], capture_output=True, text=True, check=False)
        assert refused.returncode == 1
