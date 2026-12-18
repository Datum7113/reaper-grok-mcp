"""Install ``reaper_bridge.lua`` into REAPER's Scripts folder."""

from __future__ import annotations

import re
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from reaper_grok_mcp.errors import UserError
from reaper_grok_mcp.paths import (
    bridge_pointer_path,
    default_bridge_dir,
    script_install_path,
    startup_path,
)

AUTOSTART_BEGIN = "-- BEGIN reaper-grok-mcp"
AUTOSTART_END = "-- END reaper-grok-mcp"

_BLOCK_RE = re.compile(
    r"-- BEGIN reaper-grok-mcp\r?\n.*?-- END reaper-grok-mcp\r?\n?",
    re.DOTALL,
)


def bridge_source_text() -> str:
    return files("reaper_grok_mcp").joinpath("lua/reaper_bridge.lua").read_text(encoding="utf-8")


def autostart_block() -> str:
    return (
        f"{AUTOSTART_BEGIN}\n"
        "-- Added by reaper-grok-mcp. Keep your own startup code outside this block.\n"
        "do\n"
        '  local bridge_script = reaper.GetResourcePath() .. "/Scripts/reaper_grok_mcp/reaper_bridge.lua"\n'
        "  if reaper.file_exists(bridge_script) then\n"
        "    dofile(bridge_script)\n"
        "  end\n"
        "end\n"
        f"{AUTOSTART_END}\n"
    )


def patch_startup(text: str) -> str:
    """Insert or replace the bridge startup block without touching other lines."""
    block = autostart_block()
    if AUTOSTART_BEGIN in text and _BLOCK_RE.search(text) is None:
        raise UserError(
            "Scripts/__startup.lua has a reaper-grok-mcp start marker without an end marker. "
            f"Close the block with `{AUTOSTART_END}`, or remove those lines, then run install-bridge again."
        )
    if _BLOCK_RE.search(text):
        return _BLOCK_RE.sub(block, text, count=1)
    if text and not text.endswith("\n"):
        text += "\n"
    if text and not text.endswith("\n\n"):
        text += "\n"
    return text + block


@dataclass(frozen=True)
class InstallResult:
    reaper_path: Path
    script_path: Path
    startup_path: Path
    bridge_dir: Path
    autostart: bool
    startup_changed: bool


def install_bridge(
    reaper_path: Path,
    *,
    autostart: bool = False,
    bridge_dir: Path | None = None,
) -> InstallResult:
    if not reaper_path.is_dir():
        raise UserError(
            f"REAPER resource directory does not exist: {reaper_path}. "
            "Open REAPER once so it creates the folder, or pass --reaper-path."
        )
    script_path = script_install_path(reaper_path)
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(bridge_source_text(), encoding="utf-8")

    pointer = bridge_pointer_path(reaper_path)
    if bridge_dir is None:
        resolved = default_bridge_dir(reaper_path)
        if pointer.is_file():
            pointer.unlink()
    else:
        resolved = Path(bridge_dir).expanduser()
        pointer.write_text(str(resolved) + "\n", encoding="utf-8")
    resolved.mkdir(parents=True, exist_ok=True)

    startup = startup_path(reaper_path)
    changed = False
    if autostart:
        original = startup.read_text(encoding="utf-8") if startup.is_file() else ""
        updated = patch_startup(original)
        if updated != original:
            startup.parent.mkdir(parents=True, exist_ok=True)
            startup.write_text(updated, encoding="utf-8")
            changed = True
    return InstallResult(
        reaper_path=reaper_path,
        script_path=script_path,
        startup_path=startup,
        bridge_dir=resolved,
        autostart=autostart,
        startup_changed=changed,
    )
