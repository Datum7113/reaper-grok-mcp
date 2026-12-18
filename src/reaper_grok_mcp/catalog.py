"""Find installed REAPER plugins by reading the local plugin cache.

This does not instantiate a plugin. Adding one still goes through the Lua
bridge, which calls ``TrackFX_AddByName``.
"""

from __future__ import annotations

from pathlib import Path

_PREFIXES = (
    "VST3i:",
    "VST3:",
    "VSTi:",
    "VST2:",
    "VST:",
    "AUi:",
    "AU:",
    "CLAPi:",
    "CLAP:",
    "JS:",
    "LV2:",
    "DX:",
)

BUILTIN_FX: tuple[str, ...] = (
    "ReaEQ",
    "ReaComp",
    "ReaXcomp",
    "ReaFir",
    "ReaGate",
    "ReaLimit",
    "ReaDelay",
    "ReaVerbate",
    "ReaVerb",
    "ReaTune",
    "ReaVoice",
    "ReaSynth",
    "ReaSamplOmatic5000",
    "ReaControlMIDI",
    "ReaInsert",
    "ReaPitch",
    "ReaNINJAM",
    "ReaStream",
)


def names_in_cache_line(line: str) -> list[str]:
    """Pull a display name like ``VST3i: Serum 2 (Xfer Records)`` out of one cache line."""
    stripped = line.strip()
    if not stripped or stripped.startswith("[") or stripped.startswith(";") or "=" not in stripped:
        return []
    _, _, rest = stripped.partition("=")
    for prefix in _PREFIXES:
        index = rest.find(prefix)
        if index < 0:
            continue
        name = rest[index:]
        name = name.split("!!!", 1)[0].strip().strip(",").strip()
        if name:
            return [name]
        return []
    return []


def _scan_ini(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    found: list[str] = []
    for line in text.splitlines():
        found.extend(names_in_cache_line(line))
    return found


def _scan_js(effects_dir: Path, limit: int = 2000) -> list[str]:
    if not effects_dir.is_dir():
        return []
    names: list[str] = []
    try:
        paths = effects_dir.rglob("*.js")
    except OSError:
        return []
    for path in paths:
        try:
            relative = path.relative_to(effects_dir).with_suffix("").as_posix()
        except ValueError:
            continue
        names.append(f"JS: {relative}")
        if len(names) >= limit:
            break
    return names


class FxCatalog:
    """In-memory plugin list for one REAPER resource directory."""

    def __init__(self, reaper_path: Path | None) -> None:
        self.reaper_path = reaper_path
        self.entries: list[dict[str, str]] = []
        seen: set[str] = set()

        def add(name: str, kind: str) -> None:
            key = name.lower()
            if key in seen:
                return
            seen.add(key)
            self.entries.append({"name": name, "kind": kind})

        for name in BUILTIN_FX:
            add(name, "builtin")
        if reaper_path is not None and reaper_path.is_dir():
            for path in sorted(reaper_path.glob("reaper-*plugin*.ini")):
                for name in _scan_ini(path):
                    add(name, "cache")
            for name in _scan_js(reaper_path / "Effects"):
                add(name, "js")

    def search(self, query: str, limit: int = 20) -> list[dict[str, str]]:
        needle = query.strip().lower()
        if not needle:
            return []
        if limit < 1:
            return []
        ranked: list[tuple[int, int, dict[str, str]]] = []
        for entry in self.entries:
            name = entry["name"]
            lowered = name.lower()
            if lowered == needle:
                rank = 0
            elif lowered.split(":", 1)[-1].strip() == needle:
                rank = 1
            elif lowered.startswith(needle):
                rank = 2
            elif needle in lowered:
                rank = 3
            else:
                continue
            ranked.append((rank, len(name), entry))
        ranked.sort(key=lambda item: (item[0], item[1], item[2]["name"].lower()))
        return [entry for _, _, entry in ranked[:limit]]
