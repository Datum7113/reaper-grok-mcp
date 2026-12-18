"""Local checks for the REAPER bridge, the installed script, and the token."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from reaper_grok_mcp.client import ReaperClient
from reaper_grok_mcp.errors import BridgeError
from reaper_grok_mcp.install_bridge import AUTOSTART_BEGIN, AUTOSTART_END, bridge_source_text
from reaper_grok_mcp.paths import script_install_path, startup_path
from reaper_grok_mcp.protocol import EVAL_GRANT_NAME, read_heartbeat
from reaper_grok_mcp.tokens import TOKEN_KEY, load_token, token_file_mode

PASS = "pass"
WARN = "warn"
FAIL = "fail"


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    detail: str
    hint: str = ""


def _norm(text: str) -> str:
    return text.replace("\r\n", "\n")


def collect_checks(
    *,
    reaper_path: Path,
    bridge_dir: Path,
    token_path: Path | None = None,
    ping: bool = True,
) -> list[Check]:
    checks: list[Check] = []
    if reaper_path.is_dir():
        checks.append(Check("reaper-resource", PASS, f"Found REAPER resource directory {reaper_path}"))
    else:
        checks.append(
            Check(
                "reaper-resource",
                FAIL,
                f"REAPER resource directory does not exist: {reaper_path}",
                "Open REAPER once, or pass --reaper-path to the folder from "
                "Options > Show REAPER resource path.",
            )
        )

    script = script_install_path(reaper_path)
    packaged = _norm(bridge_source_text())
    if script.is_file():
        installed = _norm(script.read_text(encoding="utf-8"))
        if installed == packaged:
            checks.append(Check("bridge-script", PASS, f"Bridge script matches this package ({script.name})"))
        else:
            checks.append(
                Check(
                    "bridge-script",
                    FAIL,
                    "The installed bridge script differs from this package.",
                    "Run: reaper-grok-mcp install-bridge --autostart",
                )
            )
    else:
        checks.append(
            Check(
                "bridge-script",
                FAIL,
                f"Bridge script is not installed at {script}",
                "Run: reaper-grok-mcp install-bridge --autostart",
            )
        )

    startup = startup_path(reaper_path)
    if startup.is_file():
        text = startup.read_text(encoding="utf-8")
        if AUTOSTART_BEGIN in text and AUTOSTART_END in text:
            checks.append(Check("autostart", PASS, "Scripts/__startup.lua loads the bridge when REAPER starts"))
        else:
            checks.append(
                Check(
                    "autostart",
                    WARN,
                    "Scripts/__startup.lua exists but does not load the bridge.",
                    "Run install-bridge --autostart, or run the script from the Actions list.",
                )
            )
    else:
        checks.append(
            Check(
                "autostart",
                WARN,
                "The bridge is not registered to start with REAPER.",
                "Run: reaper-grok-mcp install-bridge --autostart   "
                "or load Scripts/reaper_grok_mcp/reaper_bridge.lua from the Actions list.",
            )
        )

    if bridge_dir.is_dir() and os.access(bridge_dir, os.W_OK):
        checks.append(Check("bridge-dir", PASS, f"Bridge folder is writable ({bridge_dir.name})"))
    elif bridge_dir.is_dir():
        checks.append(
            Check(
                "bridge-dir",
                FAIL,
                "The bridge folder exists but is not writable.",
                "Fix the folder permissions, or pass --bridge-dir to a folder your user can write.",
            )
        )
    elif bridge_dir.parent.is_dir() and os.access(bridge_dir.parent, os.W_OK):
        checks.append(
            Check(
                "bridge-dir",
                WARN,
                "The bridge folder does not exist yet. The script creates it on startup.",
                "Start REAPER after installing the bridge.",
            )
        )
    else:
        checks.append(
            Check(
                "bridge-dir",
                FAIL,
                f"Cannot create the bridge folder at {bridge_dir}",
                "Pass --reaper-path and, if needed, --bridge-dir.",
            )
        )

    beat = read_heartbeat(bridge_dir)
    if beat is not None and beat.alive:
        project = beat.project or "(unsaved or empty project name)"
        version = beat.reaper_version or "unknown"
        checks.append(
            Check(
                "heartbeat",
                PASS,
                f"REAPER {version} is live. Project: {project}",
            )
        )
    elif beat is not None and beat.status == "stopped":
        checks.append(
            Check(
                "heartbeat",
                FAIL,
                "The bridge stopped. Run the script again, or restart REAPER.",
                "In REAPER: Actions > run Scripts/reaper_grok_mcp/reaper_bridge.lua",
            )
        )
    elif beat is not None:
        checks.append(
            Check(
                "heartbeat",
                FAIL,
                f"Heartbeat is stale ({beat.age:.0f}s old). REAPER may be closed, blocked by a dialog, or rendering.",
                "Focus REAPER, close modal dialogs, and confirm the bridge script is running.",
            )
        )
    else:
        checks.append(
            Check(
                "heartbeat",
                FAIL,
                "No live heartbeat. REAPER is not running the bridge.",
                "Restart REAPER (if you used --autostart) or run the bridge script from the Actions list.",
            )
        )

    if ping:
        if beat is not None and beat.alive:
            client = ReaperClient(bridge_dir, timeout=3.0)
            try:
                client.call("bridge.ping", {}, timeout=3.0)
            except BridgeError as exc:
                checks.append(
                    Check(
                        "roundtrip",
                        FAIL,
                        f"Heartbeat is live but a request failed: {exc}",
                        "Toggle the bridge script off and on from the Actions list.",
                    )
                )
            else:
                checks.append(Check("roundtrip", PASS, "Request/response round-trip succeeded."))
        else:
            checks.append(
                Check(
                    "roundtrip",
                    WARN,
                    "Skipped the request round-trip because the heartbeat is not live.",
                    "Start the bridge, then run doctor again.",
                )
            )

    file_token = load_token(path=token_path) if token_path is not None else load_token()
    env_set = bool(os.environ.get(TOKEN_KEY, "").strip())
    # load_token prefers the environment. Distinguish the two for the hint.
    file_only = None
    candidate = token_path
    if candidate is None:
        from reaper_grok_mcp.paths import token_file

        candidate = token_file()
    if candidate.is_file():
        from reaper_grok_mcp.tokens import parse_env_file

        file_only = parse_env_file(candidate).get(TOKEN_KEY, "").strip() or None
    if env_set or file_only:
        where = "the environment" if env_set else f"the token file ({candidate.name})"
        secret = file_token or file_only or ""
        if len(secret) < 16:
            checks.append(
                Check(
                    "token",
                    FAIL,
                    f"A token is configured via {where}, but it is too short to be useful.",
                    "Run: reaper-grok-mcp init-token --rotate",
                )
            )
        else:
            checks.append(Check("token", PASS, f"Bearer token is configured via {where}."))
        if file_only and candidate.is_file() and sys.platform != "win32":
            mode = token_file_mode(candidate)
            if mode is not None and mode & 0o077:
                checks.append(
                    Check(
                        "token-permissions",
                        WARN,
                        f"Token file mode is {mode:o}; other users on this machine may be able to read it.",
                        "Restrict the file to your user (chmod 600).",
                    )
                )
            elif mode is not None:
                checks.append(Check("token-permissions", PASS, "Token file is not readable by group or others."))
    else:
        checks.append(
            Check(
                "token",
                FAIL,
                "No bearer token is configured.",
                "Run: reaper-grok-mcp init-token",
            )
        )

    grant = bridge_dir / EVAL_GRANT_NAME
    if grant.is_file():
        checks.append(
            Check(
                "eval-grant",
                WARN,
                "An eval grant file is present, so the Lua escape hatch can run if a client sends the nonce.",
                "This is armed only after serve --allow-eval. Restart serve without that flag to delete the grant, "
                "or delete the grant file if a previous server crashed.",
            )
        )
    else:
        checks.append(Check("eval-grant", PASS, "Custom Lua eval is not armed."))
    return checks


def exit_code(checks: list[Check], *, strict: bool = False) -> int:
    for check in checks:
        if check.status == FAIL or (strict and check.status == WARN):
            return 1
    return 0


def format_checks(checks: list[Check]) -> str:
    lines: list[str] = []
    for check in checks:
        label = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}[check.status]
        lines.append(f"{label}  {check.name:<18} {check.detail}")
        if check.hint and check.status != PASS:
            lines.append(f"      hint: {check.hint}")
    return "\n".join(lines) + "\n"
