"""Token file creation, rotation, and the connector header."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from reaper_grok_mcp.cli import main
from reaper_grok_mcp.errors import UserError
from reaper_grok_mcp.tokens import header_line, init_token, load_token


def test_init_show_and_rotate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "config.env"
    token, saved, action = init_token(path)
    assert action == "created"
    assert saved == path
    assert len(token) >= 32
    mode = stat.S_IMODE(path.stat().st_mode)
    assert mode & 0o077 == 0
    assert header_line(token) == f"Authorization: Bearer {token}"

    with pytest.raises(UserError, match="already exists"):
        init_token(path)

    shown, _, show_action = init_token(path, show=True)
    assert show_action == "existing"
    assert shown == token

    rotated, _, rotate_action = init_token(path, rotate=True)
    assert rotate_action == "rotated"
    assert rotated != token
    assert load_token(path=path) == rotated

    code = main(["init-token", "--show", "--path", str(path)])
    captured = capsys.readouterr()
    assert code == 0
    assert f"Authorization: Bearer {rotated}" in captured.out
    assert "Do not paste the token into chat." in captured.out


def test_environment_overrides_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.env"
    init_token(path)
    monkeypatch.setenv("REAPER_MCP_TOKEN", "from-the-environment-value")
    assert load_token(path=path) == "from-the-environment-value"
    assert os.environ["REAPER_MCP_TOKEN"] not in path.read_text(encoding="utf-8")
