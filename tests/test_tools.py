"""Tool handlers against a fake bridge client. No REAPER process required."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from reaper_grok_mcp.catalog import FxCatalog
from reaper_grok_mcp.client import RENDER_TIMEOUT
from reaper_grok_mcp.server import build_mcp
from reaper_grok_mcp.tools import AppState, run_eval


class RecordingClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], float | None]] = []

    def connected(self) -> bool:
        return True

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        self.calls.append((method, params or {}, timeout))
        return {"method": method, "accepted": True}


def _state(tmp_path: Path, *, allow_eval: bool = False) -> tuple[AppState, RecordingClient]:
    client = RecordingClient()
    ini = tmp_path / "reaper-vstplugins64.ini"
    ini.write_text(
        "\n".join(
            [
                "file=serum2.vst3,VST3i: Serum 2 (Xfer Records)!!!VSTi",
                "file=serum.vst3,VST3i: Serum (Xfer Records)!!!VSTi",
            ]
        ),
        encoding="utf-8",
    )
    state = AppState(
        client=client,
        allow_eval=allow_eval,
        catalog=FxCatalog(tmp_path),
        eval_nonce="nonce-1" if allow_eval else None,
    )
    build_mcp(state)
    return state, client


def test_core_commands_forward_validated_params(tmp_path: Path) -> None:
    state, client = _state(tmp_path)
    state.handlers["set_tempo"](128)
    state.handlers["add_sidechain"]("0", "1")
    state.handlers["quantize_midi"]("0", "3")
    state.handlers["search_fx_params"]("0", 0, "Filter 1")
    state.handlers["render_project"](bounds="time_selection", directory="/tmp/renders", file_name="mix")

    methods = [call[0] for call in client.calls]
    assert methods == [
        "project.set_tempo",
        "routing.add_sidechain",
        "midi.quantize",
        "fx.search_params",
        "render.apply",
    ]
    assert client.calls[0][1] == {"bpm": 128.0}
    sidechain = client.calls[1][1]
    assert sidechain["source_channels"] == "1-2"
    assert sidechain["destination_channels"] == "3-4"
    assert sidechain["mode"] == "post-fx"
    quantize = client.calls[2]
    assert quantize[1]["grid"] == 0.25
    assert quantize[1]["strength"] == 1
    assert quantize[2] == 60
    assert client.calls[3][1]["query"] == "Filter 1"
    render = client.calls[4]
    assert render[1]["trigger"] is True
    assert render[1]["bounds"] == "time_selection"
    assert render[2] == RENDER_TIMEOUT


def test_add_fx_resolves_one_match_and_refuses_two(tmp_path: Path) -> None:
    state, client = _state(tmp_path)
    added = state.handlers["add_fx"]("0", "serum 2")
    assert client.calls[-1][0] == "fx.add"
    assert client.calls[-1][1]["name"] == "VST3i: Serum 2 (Xfer Records)"
    assert added["resolved_name"] == "VST3i: Serum 2 (Xfer Records)"

    before = len(client.calls)
    ambiguous = state.handlers["add_fx"]("0", "serum")
    assert ambiguous["added"] is False
    assert len(ambiguous["candidates"]) >= 2
    assert len(client.calls) == before


def test_note_validation_and_eval_guard(tmp_path: Path) -> None:
    state, client = _state(tmp_path)
    with pytest.raises(ToolError, match="end or duration"):
        state.handlers["insert_midi_notes"]("0", "0", [{"pitch": 60, "start": 0}])
    with pytest.raises(ToolError, match="0..127"):
        state.handlers["insert_midi_notes"]("0", "0", [{"pitch": 200, "start": 0, "end": 1}])
    assert client.calls == []

    assert "eval_lua" not in state.handlers
    with pytest.raises(ToolError, match="disabled"):
        run_eval(state, "return 1")

    opted, opted_client = _state(tmp_path, allow_eval=True)
    assert "eval_lua" in opted.handlers
    opted.handlers["eval_lua"]("return reaper.GetAppVersion()")
    method, params, timeout = opted_client.calls[-1]
    assert method == "lua.eval"
    assert params["nonce"] == "nonce-1"
    assert timeout == 30


def test_bridge_errors_become_tool_errors(tmp_path: Path) -> None:
    state, client = _state(tmp_path)

    def explode(method: str, params: dict | None = None, timeout: float | None = None) -> Any:
        from reaper_grok_mcp.errors import BridgeError

        raise BridgeError("track 9 was not found")

    client.call = explode  # type: ignore[method-assign]
    with pytest.raises(ToolError, match="track 9 was not found"):
        state.handlers["list_tracks"]()
