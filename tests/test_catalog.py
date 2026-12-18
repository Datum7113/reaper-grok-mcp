"""Plugin-cache search, including the Serum 2 name people actually type."""

from __future__ import annotations

from pathlib import Path

from reaper_grok_mcp.catalog import FxCatalog


def test_search_ranks_serum_and_builtins(tmp_path: Path) -> None:
    (tmp_path / "reaper-vstplugins64.ini").write_text(
        "\n".join(
            [
                "[vstcache]",
                "file=serum2.vst3,VST3i: Serum 2 (Xfer Records)!!!VSTi",
                "file=serum.vst3,VST3i: Serum (Xfer Records)!!!VSTi",
                "; ignored comment",
            ]
        ),
        encoding="utf-8",
    )
    effects = tmp_path / "Effects" / "utility"
    effects.mkdir(parents=True)
    (effects / "gain.js").write_text("desc:Gain\n", encoding="utf-8")
    catalog = FxCatalog(tmp_path)

    serum2 = catalog.search("serum 2")
    assert [item["name"] for item in serum2] == ["VST3i: Serum 2 (Xfer Records)"]
    assert serum2[0]["kind"] == "cache"

    serum = catalog.search("serum")
    assert len(serum) == 2

    eq = catalog.search("eq")
    assert any(item["name"] == "ReaEQ" and item["kind"] == "builtin" for item in eq)

    js = catalog.search("utility/gain")
    assert js[0]["name"] == "JS: utility/gain"
    assert js[0]["kind"] == "js"
