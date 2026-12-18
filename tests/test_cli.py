"""CLI entry points that must not bind a port or start stdio."""

from __future__ import annotations

from pathlib import Path

import pytest

from reaper_grok_mcp.cli import main


def test_doctor_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    reaper = tmp_path / "REAPER"
    code = main(
        [
            "doctor",
            "--reaper-path",
            str(reaper),
            "--bridge-dir",
            str(tmp_path / "bridge"),
            "--token-path",
            str(tmp_path / "missing.env"),
            "--no-ping",
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "FAIL  reaper-resource" in captured.out
    assert "Something needs attention." in captured.out


def test_serve_http_refuses_to_start_without_a_token(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import types

    def explode(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("uvicorn should not start without a token")

    fake_uvicorn = types.ModuleType("uvicorn")
    fake_uvicorn.run = explode  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setattr("reaper_grok_mcp.tokens.token_file", lambda: tmp_path / "missing.env")
    code = main(
        [
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            "9",
            "--bridge-dir",
            str(tmp_path / "bridge"),
            "--reaper-path",
            str(tmp_path / "REAPER"),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "bearer token" in captured.err
