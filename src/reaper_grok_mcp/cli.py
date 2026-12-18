"""Command line: install the bridge, mint a token, serve, and diagnose."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from reaper_grok_mcp import __version__
from reaper_grok_mcp.auth import is_loopback, security_settings
from reaper_grok_mcp.catalog import FxCatalog
from reaper_grok_mcp.client import ReaperClient
from reaper_grok_mcp.doctor import collect_checks, exit_code, format_checks
from reaper_grok_mcp.errors import UserError
from reaper_grok_mcp.install_bridge import install_bridge
from reaper_grok_mcp.paths import resolve_bridge_dir, resolve_reaper_path, token_file
from reaper_grok_mcp.protocol import clear_eval_grant, write_eval_grant
from reaper_grok_mcp.server import build_http_app, build_mcp
from reaper_grok_mcp.tokens import header_line, init_token, load_token
from reaper_grok_mcp.tools import AppState

_EVAL_TRUE = {"1", "true", "yes", "on"}


def _allow_eval(flag: bool) -> bool:
    if flag:
        return True
    return os.environ.get("REAPER_MCP_ALLOW_EVAL", "").strip().lower() in _EVAL_TRUE


def _print(message: str) -> None:
    print(message, file=sys.stderr)


def _cmd_install(args: argparse.Namespace) -> int:
    reaper_path = resolve_reaper_path(args.reaper_path)
    bridge = Path(args.bridge_dir).expanduser() if args.bridge_dir else None
    result = install_bridge(reaper_path, autostart=args.autostart, bridge_dir=bridge)
    _print(f"Installed {result.script_path}")
    _print(f"Bridge folder {result.bridge_dir}")
    if args.autostart:
        if result.startup_changed:
            _print(f"Registered startup in {result.startup_path}")
        else:
            _print(f"Startup already registered in {result.startup_path}")
        _print("Restart REAPER so Scripts/__startup.lua runs. Already-open projects keep the old script until you do.")
    else:
        _print("In REAPER: Actions > Show action list > ReaScript: Load, pick the script, and Run.")
        _print("Pass --autostart next time to load it with REAPER.")
    return 0


def _cmd_init_token(args: argparse.Namespace) -> int:
    path = Path(args.path).expanduser() if args.path else token_file()
    token, saved, action = init_token(path, rotate=args.rotate, show=args.show)
    if action == "created":
        _print(f"Saved a new bearer token to {saved}")
    elif action == "rotated":
        _print(f"Rotated the bearer token in {saved}")
        _print("Update the Grok Bot connector header. The previous token no longer works.")
    else:
        _print(f"Existing token file: {saved}")
    # The header is the thing the user has to copy once. It goes to stdout so
    # it can be redirected, and it is not written to the server log.
    print()
    print("Grok Bot custom connector header:")
    print(header_line(token))
    print()
    print("Put that value in the connector's HTTP header field. Do not paste the token into chat.")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    reaper_path = resolve_reaper_path(args.reaper_path)
    try:
        bridge_dir = resolve_bridge_dir(reaper_path if reaper_path.is_dir() else None, args.bridge_dir)
    except UserError:
        bridge_dir = reaper_path / "reaper_grok_mcp"
    token_path = Path(args.token_path).expanduser() if args.token_path else token_file()
    checks = collect_checks(
        reaper_path=reaper_path,
        bridge_dir=bridge_dir,
        token_path=token_path,
        ping=not args.no_ping,
    )
    sys.stdout.write(format_checks(checks))
    code = exit_code(checks, strict=args.strict)
    if code == 0:
        sys.stdout.write("Ready.\n")
    else:
        sys.stdout.write("Something needs attention.\n")
    return code


def _build_state(args: argparse.Namespace, bridge_dir: Path) -> AppState:
    reaper_path = None
    try:
        candidate = resolve_reaper_path(getattr(args, "reaper_path", None))
    except UserError:
        candidate = None
    if candidate is not None and candidate.is_dir():
        reaper_path = candidate
    allow = _allow_eval(args.allow_eval)
    nonce = None
    clear_eval_grant(bridge_dir)
    if allow:
        import secrets

        nonce = secrets.token_urlsafe(32)
        write_eval_grant(bridge_dir, nonce)
        _print("WARNING: eval_lua is enabled. Anyone who can call this server can run Lua inside REAPER.")
        _print("Do not use --allow-eval while the port is exposed through a tunnel.")
    return AppState(
        client=ReaperClient(bridge_dir),
        allow_eval=allow,
        catalog=FxCatalog(reaper_path),
        eval_nonce=nonce,
    )


def _cmd_serve(args: argparse.Namespace) -> int:
    reaper_path = None
    try:
        reaper_path = resolve_reaper_path(args.reaper_path)
    except UserError as exc:
        if args.bridge_dir or os.environ.get("REAPER_MCP_BRIDGE_DIR"):
            reaper_path = None
        else:
            raise exc
    if args.bridge_dir or os.environ.get("REAPER_MCP_BRIDGE_DIR"):
        bridge_dir = resolve_bridge_dir(reaper_path if reaper_path and reaper_path.is_dir() else None, args.bridge_dir)
    else:
        bridge_dir = resolve_bridge_dir(reaper_path if reaper_path and reaper_path.is_dir() else None, None)
    transport = args.transport
    if transport == "stdio":
        state = _build_state(args, bridge_dir)
        _print(f"reaper-grok-mcp {__version__} on stdio")
        _print(f"Bridge folder: {bridge_dir}")
        try:
            build_mcp(state).run("stdio")
        finally:
            clear_eval_grant(bridge_dir)
        return 0

    token = load_token(args.token)
    if not token:
        raise UserError(
            "HTTP mode requires a bearer token. Run `reaper-grok-mcp init-token` "
            "or set REAPER_MCP_TOKEN."
        )
    host = args.host
    disable_host_check = bool(args.tunnel) or not is_loopback(host)
    if args.tunnel:
        _print("Tunnel mode: DNS-rebinding host checks are off so Tailscale and Cloudflare hostnames work.")
        _print("The bearer token is what keeps the public URL from being an open REAPER controller.")
    elif not is_loopback(host):
        _print(f"WARNING: binding to {host}, not loopback. The bearer token is required on every /mcp request.")
    allowed = [item.strip() for item in (args.allowed_hosts or "").split(",") if item.strip()]
    security = security_settings(disable_host_check=disable_host_check, allowed_hosts=allowed)
    state = _build_state(args, bridge_dir)
    app = build_http_app(state, token, security)
    _print(f"reaper-grok-mcp {__version__}")
    _print(f"MCP endpoint: http://{host}:{args.port}/mcp")
    _print(f"Health:       http://{host}:{args.port}/health")
    _print("Auth:         Bearer token required (health is open)")
    _print(f"Eval:         {'ENABLED' if state.allow_eval else 'disabled'}")
    _print(f"Bridge folder: {bridge_dir}")
    _print("Point Grok Bot at the tunnel URL ending in /mcp, with header Authorization: Bearer <token>.")
    try:
        import uvicorn

        uvicorn.run(app, host=host, port=args.port, log_level="info")
    finally:
        clear_eval_grant(bridge_dir)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reaper-grok-mcp",
        description="Control a local REAPER project from Grok Bot or any MCP client.",
    )
    parser.add_argument("--version", action="version", version=f"reaper-grok-mcp {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    install = sub.add_parser("install-bridge", help="Copy the Lua bridge into REAPER's Scripts folder")
    install.add_argument("--reaper-path", help="REAPER resource directory (default: the standard path for this OS)")
    install.add_argument("--bridge-dir", help="IPC folder. Default: <resource>/reaper_grok_mcp")
    install.add_argument(
        "--autostart",
        action="store_true",
        help="Register the bridge in Scripts/__startup.lua without removing your other startup code",
    )
    install.set_defaults(func=_cmd_install)

    token = sub.add_parser("init-token", help="Create the bearer token Grok Bot sends")
    token.add_argument("--rotate", action="store_true", help="Replace an existing token")
    token.add_argument("--show", action="store_true", help="Print the existing connector header")
    token.add_argument("--path", help="Token file to write (default: the per-user config file)")
    token.set_defaults(func=_cmd_init_token)

    serve = sub.add_parser("serve", help="Run the MCP server")
    serve.add_argument("--host", default=os.environ.get("REAPER_MCP_HOST", "127.0.0.1"))
    serve.add_argument("--port", type=int, default=int(os.environ.get("REAPER_MCP_PORT", "8765")))
    serve.add_argument("--transport", choices=("http", "stdio"), default="http")
    serve.add_argument("--token", help="Bearer token. Defaults to REAPER_MCP_TOKEN or the init-token file")
    serve.add_argument("--reaper-path", help="REAPER resource directory, used to find plugins and the bridge")
    serve.add_argument("--bridge-dir", help="IPC folder shared with reaper_bridge.lua")
    serve.add_argument(
        "--allow-eval",
        action="store_true",
        help="Enable the eval_lua tool. Also enabled by REAPER_MCP_ALLOW_EVAL=1. Off by default.",
    )
    serve.add_argument(
        "--tunnel",
        action="store_true",
        help="Accept tunnel hostnames (Tailscale Funnel, Cloudflare). Bearer auth stays required.",
    )
    serve.add_argument(
        "--allowed-hosts",
        default="",
        help="Extra Host header values allowed when DNS-rebinding protection is on, comma-separated",
    )
    serve.set_defaults(func=_cmd_serve)

    doctor = sub.add_parser("doctor", help="Check REAPER, the bridge, the heartbeat, and the token")
    doctor.add_argument("--reaper-path", help="REAPER resource directory")
    doctor.add_argument("--bridge-dir", help="IPC folder")
    doctor.add_argument("--token-path", help="Token file to check")
    doctor.add_argument("--strict", action="store_true", help="Treat warnings as failures")
    doctor.add_argument("--no-ping", action="store_true", help="Do not send a bridge request")
    doctor.set_defaults(func=_cmd_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except UserError as exc:
        _print(f"error: {exc}")
        return 1
    except KeyboardInterrupt:
        _print("stopped")
        return 130
