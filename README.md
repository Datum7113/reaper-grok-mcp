# reaper-grok-mcp

Control [REAPER](https://www.reaper.fm/) from [Grok Bot](https://docs.grok.com/grok-bot/mcp) (or any MCP client) on the same machine. The server is a local program. Audio never leaves REAPER. There is no paid host and no account to create for the server itself.

REAPER 7 runs a small Lua script, `reaper_bridge.lua`, with the interpreter that ships inside REAPER. The script does not need SWS, LuaSocket, or Python inside REAPER. It trades JSON files with a Python MCP server. You publish that server to Grok Bot through a free HTTPS tunnel such as [Tailscale Funnel](https://tailscale.com/kb/1223/tailscale-funnel) or [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/).

This repository is a CLI, an MCP server, and a ReaScript. It is not a web app.

## Architecture

```mermaid
flowchart LR
  Grok["Grok Bot"]
  Tunnel["Tailscale Funnel or Cloudflare Tunnel"]
  Server["reaper-grok-mcp\n127.0.0.1:8765"]
  Files["JSON files\nreaper_grok_mcp/"]
  Lua["reaper_bridge.lua\nreaper.defer loop"]
  Daw["REAPER 7"]

  Grok -->|"HTTPS + Authorization: Bearer\nPOST /mcp"| Tunnel
  Tunnel -->|"http://127.0.0.1:8765"| Server
  Server <-->|"requests/ and responses/"| Files
  Lua <-->|"poll and reply"| Files
  Lua -->|"built-in ReaScript API"| Daw
```

Grok Bot runs in the cloud, so it cannot open `localhost` on your computer. The tunnel is the only public piece. It forwards HTTPS to the server, which stays bound to `127.0.0.1`. Every `/mcp` request must send `Authorization: Bearer <token>`. `GET /health` is the only open route, and it reports liveness only.

The server answers Streamable HTTP with a single JSON body (`stateless_http` + `json_response`). That matters for Cloudflare's free quick tunnels, which do not carry Server-Sent Events. Local clients can use `--transport stdio` instead.

## What you need

- REAPER 7 or newer on Windows, macOS, or Linux
- Python 3.10 or newer (`python` or `py -3` on Windows)
- A free tunnel if you want Grok Bot: [Tailscale](https://tailscale.com/download) (recommended) or [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/)

The package is set up for `pip` and for [`uv`](https://docs.astral.sh/uv/). It is not published on PyPI yet, so install it from a clone rather than `uvx reaper-grok-mcp`.

## Install

```bash
git clone https://github.com/Datum7113/reaper-grok-mcp.git
cd reaper-grok-mcp
python -m pip install -e .
```

With uv:

```bash
uv pip install -e .
```

Create the token once. The command prints the exact header Grok Bot needs. The token is stored in a user config file (mode `0600` on macOS and Linux) and is not printed by `serve`.

| OS | Token file |
| --- | --- |
| Windows | `%APPDATA%\reaper-grok-mcp\config.env` |
| macOS | `~/Library/Application Support/reaper-grok-mcp/config.env` |
| Linux | `$XDG_CONFIG_HOME/reaper-grok-mcp/config.env` or `~/.config/reaper-grok-mcp/config.env` |

```bash
reaper-grok-mcp init-token
```

Copy the `Authorization: Bearer ...` line into the connector header later. Do not paste the token into a chat.

Install the Lua script into REAPER's resource folder and register it to start with REAPER:

```bash
reaper-grok-mcp install-bridge --autostart
```

| OS | REAPER resource path (auto-detected) |
| --- | --- |
| Windows | `%APPDATA%\REAPER` |
| macOS | `~/Library/Application Support/REAPER` |
| Linux | `~/.config/REAPER` |

`--autostart` inserts one marked block into `Scripts/__startup.lua`. Your other startup code is left in place. Running it again replaces that block only. Restart REAPER so the startup script loads. You can also run it once from **Actions → Show action list → ReaScript: Load…** and pick `Scripts/reaper_grok_mcp/reaper_bridge.lua`. Running that action a second time stops the loop.

If REAPER's resource path is not in the default place (portable installs often are not), pass it:

```bash
reaper-grok-mcp install-bridge --reaper-path "D:\REAPER" --autostart
```

The path is the folder **Options → Show REAPER resource path in explorer/finder** opens.

Check the install:

```bash
reaper-grok-mcp doctor
```

`doctor` looks for the resource directory, a bridge script that matches this package, the startup registration, a heartbeat younger than about four seconds, a request round-trip, and a token. It exits `1` when something is actually broken.

## Run the server

```bash
reaper-grok-mcp serve --tunnel
```

`--tunnel` is what you want behind Tailscale or Cloudflare. It keeps the bind address on `127.0.0.1` and turns off the DNS-rebinding host check so a public hostname is accepted. The bearer token is still required. Without `--tunnel`, a request whose `Host` is not localhost gets HTTP 421, which looks like a broken connector.

Useful flags:

```text
reaper-grok-mcp serve --host 127.0.0.1 --port 8765 --transport http --tunnel
reaper-grok-mcp serve --transport stdio          # local MCP clients, no token
reaper-grok-mcp init-token --show                # print the header again
reaper-grok-mcp init-token --rotate              # replace the token
```

`GET http://127.0.0.1:8765/health` returns JSON like:

```json
{"status":"ok","server":"reaper-grok-mcp","version":"0.1.0","reaper_connected":true,"eval_enabled":false}
```

It does not include the token, the project name, or any file path.

## Connect Grok Bot with Tailscale Funnel

Tailscale Funnel is the setup to use if you want a stable `https://….ts.net` URL. TLS ends on your machine. A personal Tailscale account is free.

1. Install Tailscale and sign in on the computer that runs REAPER: <https://tailscale.com/download>
2. In the Tailscale admin console, turn on Funnel for the tailnet: <https://login.tailscale.com/admin/dns> (HTTPS Certificates) and enable Funnel under **Access controls** if it is not already allowed. Tailscale's own guide is <https://tailscale.com/kb/1223/tailscale-funnel>.
3. Start REAPER, then the server:

   ```bash
   reaper-grok-mcp serve --tunnel
   ```

4. In a second terminal, publish port 8765. Funnel only accepts public ports 443, 8443, and 10000; `tailscale funnel` maps 443 for you:

   ```bash
   tailscale funnel 8765
   ```

5. Tailscale prints a URL like `https://machine.tailnet-name.ts.net/`. The MCP endpoint is that URL plus `mcp`:

   ```text
   https://machine.tailnet-name.ts.net/mcp
   ```

6. Add the connector in Grok Bot (steps below). Leave both processes running while you use the bot.

`tailscale funnel --bg 8765` keeps the funnel up after the terminal closes. The MCP server still has to be running.

## Connect Grok Bot with Cloudflare Tunnel

Cloudflare Tunnel is also free. Two flavors:

**Quick tunnel** (no Cloudflare account, no domain). The URL changes every time you start it, and the free quick tunnel does not support Server-Sent Events. This server answers `/mcp` with one JSON response for that reason.

```bash
reaper-grok-mcp serve --tunnel
cloudflared tunnel --url http://127.0.0.1:8765
```

`cloudflared` prints a `https://….trycloudflare.com` URL. The connector URL is `https://….trycloudflare.com/mcp`. When you restart `cloudflared`, update the connector URL.

**Named tunnel** (free Cloudflare account, and a domain already on Cloudflare) if you want a URL that stays put:

```bash
cloudflared tunnel login
cloudflared tunnel create reaper
```

`~/.cloudflared/config.yml`:

```yaml
tunnel: reaper
credentials-file: /home/you/.cloudflared/<tunnel-id>.json
ingress:
  - hostname: reaper.example.com
    service: http://127.0.0.1:8765
  - service: http_status:404
```

```bash
cloudflared tunnel route dns reaper reaper.example.com
cloudflared tunnel run reaper
```

Connector URL: `https://reaper.example.com/mcp`.

Cloudflare terminates TLS at its edge, so request headers (including the bearer token) are visible to Cloudflare. Prefer Tailscale Funnel when that distinction matters.

## Add the custom connector in Grok Bot

1. Open the Grok desktop app.
2. Go to **Connect apps**.
3. Scroll to the bottom and choose **Add a custom connector**.
4. Name it `REAPER`.
5. Type: **Remote HTTPS** (not Command).
6. Server URL: the tunnel URL ending in `/mcp`, for example `https://machine.tailnet-name.ts.net/mcp`.
7. Add an HTTP header. Name: `Authorization`. Value: `Bearer <token>` — the full line from `reaper-grok-mcp init-token`, including the word `Bearer`.
8. Save the connector.

If Grok warns that the server is on a private network or uses a private certificate, approve it. A missing or wrong token returns `401`. Forgetting `--tunnel` while the hostname is public returns `421`.

stdio clients (Claude Desktop local, Cursor local MCP, and so on) do not need a tunnel or a token:

```json
{
  "mcpServers": {
    "reaper": {
      "command": "reaper-grok-mcp",
      "args": ["serve", "--transport", "stdio"]
    }
  }
}
```

## Security

- The server binds to `127.0.0.1` unless you pass another `--host`. Leave it there and let the tunnel be the only public door.
- HTTP MCP requests require a bearer token. The check hashes both sides and compares them with `hmac.compare_digest`.
- The Funnel or quick-tunnel URL is reachable by anyone who has it. The token is the lock. Treat the token like a password. Rotate it with `reaper-grok-mcp init-token --rotate` and update the connector.
- `serve` writes its banner to stderr and does not print the token. `doctor` does not print it either.
- Do not commit `config.env`. It is listed in `.gitignore`.
- Tool results (track names, MIDI notes, parameter values, the project name) are sent to the model. Rendered audio stays in the folder you choose on disk.
- `--allow-eval` (or `REAPER_MCP_ALLOW_EVAL=1`) adds an `eval_lua` tool that runs Lua inside REAPER. It is off by default. The server writes a one-time nonce the script checks, and deletes that grant on shutdown. Do not enable it on a tunnel. A crashed process can leave the grant file; the next `serve` without the flag removes it, and `doctor` warns while it exists.
- A modal dialog or a render blocks REAPER's Lua loop. The heartbeat goes stale until REAPER is idle again.

## What the tools can do

Tracks are `"0"`, `"1"`, … or `"master"`, or a GUID from `list_tracks`. Items are an index on that track or an item GUID. MIDI times are quarter-note beats (`1` is one beat, `0.25` is a 16th) unless you set `unit` to `seconds`. Cursor, loop, and marker times are seconds. Volume is dB (`0` is unity). Pan is `-1` left through `1` right. MIDI channels are `1`–`16`.

| Area | Tools |
| --- | --- |
| Project | `project_info`, `get_tempo`, `set_tempo`, `get_time_signature`, `set_time_signature`, `list_markers`, `add_marker`, `add_region`, `save_project` |
| Transport | `play`, `stop`, `pause`, `record`, `get_transport`, `get_cursor`, `set_cursor`, `get_play_position`, `set_play_position`, `get_loop`, `set_loop`, `set_repeat` |
| Tracks | `list_tracks`, `create_track`, `delete_track`, `rename_track`, `set_track_volume`, `set_track_pan`, `set_track_mute`, `set_track_solo`, `set_track_recarm`, `set_track_color`, `create_folder_track` |
| Routing | `list_routing`, `add_send`, `remove_send`, `add_sidechain` |
| MIDI | `create_midi_item`, `get_midi_notes`, `insert_midi_notes`, `replace_midi_notes`, `clear_midi_notes`, `quantize_midi` |
| FX | `search_installed_fx`, `list_fx`, `add_fx`, `remove_fx`, `set_fx_enabled`, `list_fx_params`, `search_fx_params`, `get_fx_param`, `set_fx_param`, `get_fx_preset`, `set_fx_preset` |
| Automation | `get_envelope_points`, `add_envelope_points`, `clear_envelope` |
| Render | `configure_render`, `render_project` |
| Advanced | `eval_lua` only when the server was started with `--allow-eval` |

`search_installed_fx` reads REAPER's plugin cache on disk (`reaper-*plugin*.ini` and `Effects/**/*.js`) plus the built-in effects (ReaEQ, ReaComp, and the rest). It does not load the plugin. `add_fx` uses a unique cache hit; if several plugins match a short name, it returns the candidates and does not insert anything.

`add_sidechain` routes source channels `1-2` to destination channels `3-4`, raises the destination's channel count so those inputs exist, and uses a post-FX send with MIDI disabled. That is the usual kick-into-compressor sidechain.

`render_project` sets REAPER's render settings (WAV uses the documented `evaw` format code) and runs action 42230, which renders and closes the dialog. REAPER is busy until it finishes. The bridge heartbeat pauses during that time.

## Example prompts

Load Serum 2 and turn a filter:

> On a new track named Bass, add the instrument Serum 2. Search its parameters for "Filter 1" and set the cutoff to about 0.35 normalized. Tell me the formatted value REAPER shows.

Write a chord:

> Create a MIDI item on track 0 from beat 0 to beat 4. Insert a C major chord: pitches 60, 64, and 67, channel 1, velocity 100, each lasting one beat, starting at beat 0. Then quantize the item to 16th notes.

Sidechain a kick to a bass:

> Add a sidechain send from the Kick track to the Bass track, source channels 1-2 into destination channels 3-4. Then add ReaComp on the bass after Serum 2 so I can use channels 3-4 as the detector.

A small mix:

> Set the project tempo to 124 and the time signature to 4/4. Name track 0 Drums and set it to -3 dB, pan slightly left (-0.15). Name track 1 Bass, volume -6 dB, centered. Add ReaEQ to the drums. Loop from 0 to 8 seconds and turn repeat on.

Render the loop:

> Render the time selection to WAV in my Renders folder, file name chorus, 2 channels, and do not add it back onto the project.

## Development

```bash
python -m pip install -e ".[dev]"
pytest
lua src/reaper_grok_mcp/lua/reaper_bridge.lua --self-test
```

`pytest` covers the file protocol (timeouts, malformed JSON, stale cleanup, heartbeat), the tool handlers, bearer auth on `/mcp`, the public `/health` route, the eval opt-in, install paths on Windows/macOS/Linux, idempotent `__startup.lua` edits, the token file, and `doctor`. If `lua` or `luac` is on `PATH`, the suite also syntax-checks the ReaScript and runs its self-test. The self-test does not need REAPER; it checks the JSON codec, dB conversion, sidechain channel bits, colors, the eval-grant compare, multi-segment path joins, and a request/response file round-trip.

The bridge folder is `<resource>/reaper_grok_mcp/` unless `install-bridge --bridge-dir` wrote `Scripts/reaper_grok_mcp/bridge_dir.txt`. Both sides read that pointer. Request files are `requests/<id>.json`. Response files use the same id. `heartbeat.json` is rewritten about once a second with `os.time()` (REAPER's `time_precise` is not wall-clock time). Files older than two minutes are deleted.

## Support

If reaper-grok-mcp is useful to you, Cavin accepts tips on [PayPal](https://paypal.me/Datum7113).

## License

MIT. See [LICENSE](LICENSE).
