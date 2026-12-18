"""MCP tools that map onto REAPER bridge commands.

Track arguments are strings: a 0-based index (``"0"``), ``"master"``, or a
track GUID from ``list_tracks``. Item arguments are a 0-based item index on
that track or an item GUID. MIDI times are in quarter-note beats unless
``unit`` is ``"seconds"``. Arrange times are in seconds unless a tool says
otherwise. Volume is decibels, with 0 at unity gain. Pan is -1 (left) through
1 (right).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, TypedDict

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from reaper_grok_mcp.catalog import FxCatalog
from reaper_grok_mcp.client import RENDER_TIMEOUT
from reaper_grok_mcp.errors import BridgeError

Handler = Callable[..., dict[str, Any]]

_UNITS = {"seconds", "beats"}
_SEND_MODES = {"post-fader", "pre-fx", "post-fx", "pre-receive"}
_BOUNDS = {"project", "time_selection", "custom"}
_FORMATS = {"wav", "aiff", "flac", "mp3", "keep"}
_DENOMINATORS = {1, 2, 4, 8, 16, 32, 64}
_MAX_NOTES = 4096


class MidiNote(TypedDict, total=False):
    pitch: int
    start: float
    end: float
    duration: float
    velocity: int
    channel: int
    muted: bool
    selected: bool


class EnvelopePoint(TypedDict, total=False):
    time: float
    value: float
    shape: int


@dataclass
class AppState:
    client: Any
    allow_eval: bool = False
    catalog: FxCatalog | None = None
    eval_nonce: str | None = None
    handlers: dict[str, Handler] = field(default_factory=dict)

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        try:
            result = self.client.call(method, params or {}, timeout=timeout)
        except BridgeError as exc:
            raise ToolError(str(exc)) from exc
        if result is None:
            return {"ok": True}
        if isinstance(result, dict):
            return result
        return {"result": result}


def _unit(unit: str) -> str:
    if unit not in _UNITS:
        raise ToolError("unit must be 'seconds' or 'beats'")
    return unit


def _mode(mode: str) -> str:
    if mode not in _SEND_MODES:
        raise ToolError("mode must be post-fader, pre-fx, post-fx, or pre-receive")
    return mode


def _bpm(bpm: float) -> float:
    if bpm <= 0 or bpm > 960:
        raise ToolError("bpm must be between 0 and 960")
    return float(bpm)


def _pan(pan: float) -> float:
    if pan < -1 or pan > 1:
        raise ToolError("pan must be between -1 and 1")
    return float(pan)


def _volume(volume_db: float) -> float:
    if volume_db < -150 or volume_db > 36:
        raise ToolError("volume_db must be between -150 and +36")
    return float(volume_db)


def _notes(notes: list[MidiNote]) -> list[dict[str, Any]]:
    if not notes:
        raise ToolError("notes must contain at least one note")
    if len(notes) > _MAX_NOTES:
        raise ToolError(f"too many notes (max {_MAX_NOTES})")
    cleaned: list[dict[str, Any]] = []
    for index, note in enumerate(notes):
        if "pitch" not in note or "start" not in note:
            raise ToolError(f"note {index} needs pitch and start")
        pitch = int(note["pitch"])
        if pitch < 0 or pitch > 127:
            raise ToolError(f"note {index} pitch must be 0..127")
        start = float(note["start"])
        if "end" in note and note["end"] is not None:
            end = float(note["end"])
        elif "duration" in note and note["duration"] is not None:
            end = start + float(note["duration"])
        else:
            raise ToolError(f"note {index} needs end or duration")
        if end <= start:
            raise ToolError(f"note {index} end must be after start")
        velocity = int(note.get("velocity", 100))
        channel = int(note.get("channel", 1))
        if velocity < 1 or velocity > 127:
            raise ToolError(f"note {index} velocity must be 1..127")
        if channel < 1 or channel > 16:
            raise ToolError(f"note {index} channel must be 1..16")
        cleaned.append(
            {
                "pitch": pitch,
                "start": start,
                "end": end,
                "velocity": velocity,
                "channel": channel,
                "muted": bool(note.get("muted", False)),
                "selected": bool(note.get("selected", False)),
            }
        )
    return cleaned


def _points(points: list[EnvelopePoint]) -> list[dict[str, Any]]:
    if not points:
        raise ToolError("points must contain at least one point")
    if len(points) > 4000:
        raise ToolError("too many envelope points (max 4000)")
    cleaned: list[dict[str, Any]] = []
    for index, point in enumerate(points):
        if "time" not in point or "value" not in point:
            raise ToolError(f"point {index} needs time and value")
        shape = int(point.get("shape", 0))
        if shape < 0 or shape > 5:
            raise ToolError("envelope shape must be 0..5 (0 linear, 1 square, 5 bezier)")
        cleaned.append({"time": float(point["time"]), "value": float(point["value"]), "shape": shape})
    return cleaned


def run_eval(state: AppState, code: str) -> dict[str, Any]:
    """Run Lua inside REAPER. Disabled unless the server was started with the opt-in flag."""
    if not state.allow_eval:
        raise ToolError(
            "eval_lua is disabled. Restart the server with --allow-eval or REAPER_MCP_ALLOW_EVAL=1. "
            "Do not enable this while the port is reachable beyond your own machine."
        )
    if not state.eval_nonce:
        raise ToolError("The eval grant nonce is missing. Restart the server with --allow-eval.")
    if not code.strip():
        raise ToolError("code is empty")
    if len(code) > 20000:
        raise ToolError("code is too long (max 20000 characters)")
    return state.call("lua.eval", {"code": code, "nonce": state.eval_nonce}, timeout=30)


def register_tools(mcp: MCPServer, state: AppState) -> None:
    """Register every production tool, plus ``eval_lua`` only when opted in."""

    def expose(fn: Handler) -> Handler:
        state.handlers[fn.__name__] = fn
        mcp.tool()(fn)
        return fn

    @expose
    def project_info() -> dict[str, Any]:
        """Summarize the open REAPER project.

        Includes the project name and file, length, tempo, time signature,
        sample rate, track count, transport state, edit cursor, play cursor,
        time selection, and loop range.
        """
        return state.call("project.info")

    @expose
    def get_tempo() -> dict[str, Any]:
        """Return the tempo in BPM at the start of the project."""
        return state.call("project.get_tempo")

    @expose
    def set_tempo(bpm: float) -> dict[str, Any]:
        """Set the project tempo in beats per minute."""
        return state.call("project.set_tempo", {"bpm": _bpm(bpm)})

    @expose
    def get_time_signature() -> dict[str, Any]:
        """Return the time signature (numerator and denominator) at the start of the project."""
        return state.call("project.get_time_signature")

    @expose
    def set_time_signature(numerator: int, denominator: int, bpm: float | None = None) -> dict[str, Any]:
        """Set the time signature at the start of the project.

        ``denominator`` is the beat unit: 1, 2, 4, 8, 16, 32, or 64. Omit ``bpm``
        to keep the current tempo.
        """
        if numerator < 1 or numerator > 32:
            raise ToolError("numerator must be 1..32")
        if denominator not in _DENOMINATORS:
            raise ToolError("denominator must be 1, 2, 4, 8, 16, 32, or 64")
        params: dict[str, Any] = {"numerator": numerator, "denominator": denominator}
        if bpm is not None:
            params["bpm"] = _bpm(bpm)
        return state.call("project.set_time_signature", params)

    @expose
    def list_markers() -> dict[str, Any]:
        """List project markers and regions with positions in seconds."""
        return state.call("project.list_markers")

    @expose
    def add_marker(
        position: float,
        name: str = "",
        unit: str = "seconds",
        color: str | None = None,
    ) -> dict[str, Any]:
        """Add a project marker. ``color`` is ``#RRGGBB`` or empty for the default color."""
        params: dict[str, Any] = {"position": position, "name": name, "unit": _unit(unit)}
        if color:
            params["color"] = color
        return state.call("project.add_marker", params)

    @expose
    def add_region(
        start: float,
        end: float,
        name: str = "",
        unit: str = "seconds",
        color: str | None = None,
    ) -> dict[str, Any]:
        """Add a project region from ``start`` to ``end``."""
        if end <= start:
            raise ToolError("region end must be after start")
        params: dict[str, Any] = {"start": start, "end": end, "name": name, "unit": _unit(unit)}
        if color:
            params["color"] = color
        return state.call("project.add_region", params)

    @expose
    def save_project() -> dict[str, Any]:
        """Save the current project to its existing path.

        Fails with a clear error if the project has never been saved, because
        REAPER would otherwise open a dialog this server cannot answer.
        """
        return state.call("project.save")

    @expose
    def play() -> dict[str, Any]:
        """Start playback."""
        return state.call("transport.play")

    @expose
    def stop() -> dict[str, Any]:
        """Stop playback and recording."""
        return state.call("transport.stop")

    @expose
    def pause() -> dict[str, Any]:
        """Pause playback."""
        return state.call("transport.pause")

    @expose
    def record() -> dict[str, Any]:
        """Start recording. Record-armed tracks capture input; others do not."""
        return state.call("transport.record")

    @expose
    def get_transport() -> dict[str, Any]:
        """Return whether REAPER is stopped, playing, paused, or recording."""
        return state.call("transport.get")

    @expose
    def get_cursor() -> dict[str, Any]:
        """Return the edit cursor in seconds and in quarter-note beats."""
        return state.call("transport.get_cursor")

    @expose
    def set_cursor(position: float, unit: str = "seconds", move_view: bool = True) -> dict[str, Any]:
        """Move the edit cursor. Does not move the playhead during playback."""
        return state.call(
            "transport.set_cursor",
            {"position": position, "unit": _unit(unit), "move_view": move_view},
        )

    @expose
    def get_play_position() -> dict[str, Any]:
        """Return the playback cursor in seconds and quarter-note beats."""
        return state.call("transport.get_play_position")

    @expose
    def set_play_position(position: float, unit: str = "seconds") -> dict[str, Any]:
        """Seek the playback cursor. During playback this moves what you hear."""
        return state.call("transport.set_play_position", {"position": position, "unit": _unit(unit)})

    @expose
    def get_loop() -> dict[str, Any]:
        """Return the time selection, the loop points, and whether repeat is on."""
        return state.call("transport.get_loop")

    @expose
    def set_loop(
        start: float,
        end: float,
        unit: str = "seconds",
        repeat: bool | None = None,
    ) -> dict[str, Any]:
        """Set both the time selection and the loop points.

        Pass ``repeat`` to turn transport repeat on or off in the same call.
        """
        if end <= start:
            raise ToolError("loop end must be after start")
        params: dict[str, Any] = {"start": start, "end": end, "unit": _unit(unit)}
        if repeat is not None:
            params["repeat"] = repeat
        return state.call("transport.set_loop", params)

    @expose
    def set_repeat(enabled: bool) -> dict[str, Any]:
        """Turn transport repeat on or off without moving the loop points."""
        return state.call("transport.set_repeat", {"enabled": enabled})

    @expose
    def list_tracks(include_master: bool = True) -> dict[str, Any]:
        """List tracks with index, GUID, name, mute, solo, record-arm, volume dB, pan, folder depth, color, and FX summary.

        The master track is index -1 and the string ``"master"``. FX entries
        are index, name, and enabled. Use ``search_fx_params`` for parameters.
        """
        return state.call("tracks.list", {"include_master": include_master})

    @expose
    def create_track(name: str = "", index: int | None = None) -> dict[str, Any]:
        """Create an empty track. Omit ``index`` to append it. Index 0 is the top track."""
        params: dict[str, Any] = {"name": name}
        if index is not None:
            if index < 0:
                raise ToolError("index must be >= 0")
            params["index"] = index
        return state.call("tracks.create", params)

    @expose
    def delete_track(track: str) -> dict[str, Any]:
        """Delete a track. The master track cannot be deleted. This can be undone in REAPER."""
        return state.call("tracks.delete", {"track": track})

    @expose
    def rename_track(track: str, name: str) -> dict[str, Any]:
        """Rename a track."""
        return state.call("tracks.rename", {"track": track, "name": name})

    @expose
    def set_track_volume(track: str, volume_db: float) -> dict[str, Any]:
        """Set track volume in dB. 0 is unity gain."""
        return state.call("tracks.set_volume", {"track": track, "volume_db": _volume(volume_db)})

    @expose
    def set_track_pan(track: str, pan: float) -> dict[str, Any]:
        """Set track pan from -1 (left) to 1 (right). 0 is center."""
        return state.call("tracks.set_pan", {"track": track, "pan": _pan(pan)})

    @expose
    def set_track_mute(track: str, mute: bool) -> dict[str, Any]:
        """Mute or unmute a track."""
        return state.call("tracks.set_mute", {"track": track, "mute": mute})

    @expose
    def set_track_solo(track: str, solo: bool) -> dict[str, Any]:
        """Solo or unsolo a track."""
        return state.call("tracks.set_solo", {"track": track, "solo": solo})

    @expose
    def set_track_recarm(track: str, armed: bool) -> dict[str, Any]:
        """Arm or disarm a track for recording."""
        return state.call("tracks.set_recarm", {"track": track, "armed": armed})

    @expose
    def set_track_color(track: str, color: str) -> dict[str, Any]:
        """Set a track's custom color from ``#RRGGBB``."""
        return state.call("tracks.set_color", {"track": track, "color": color})

    @expose
    def create_folder_track(
        name: str,
        index: int | None = None,
        child_count: int = 1,
        route_from: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create a folder (bus) track and the child tracks REAPER needs to hold it open.

        REAPER folders are a depth change, so this creates the parent plus
        ``child_count`` empty child tracks (at least 1) and closes the folder
        on the last child. ``route_from`` is a list of track refs that will
        send to the folder parent, which is the usual bus setup.
        """
        if child_count < 1 or child_count > 128:
            raise ToolError("child_count must be 1..128")
        params: dict[str, Any] = {"name": name, "child_count": child_count}
        if index is not None:
            if index < 0:
                raise ToolError("index must be >= 0")
            params["index"] = index
        if route_from:
            params["route_from"] = route_from
        return state.call("tracks.create_folder", params)

    @expose
    def list_routing(track: str) -> dict[str, Any]:
        """List a track's sends and receives, including channel pairs and send mode."""
        return state.call("routing.list", {"track": track})

    @expose
    def add_send(
        source: str,
        destination: str,
        volume_db: float = 0,
        pan: float = 0,
        mode: str = "post-fader",
    ) -> dict[str, Any]:
        """Add an audio send from ``source`` to ``destination``.

        ``mode`` is post-fader (default), pre-fx, post-fx (post-FX, pre-fader),
        or pre-receive.
        """
        return state.call(
            "routing.add_send",
            {
                "source": source,
                "destination": destination,
                "volume_db": _volume(volume_db),
                "pan": _pan(pan),
                "mode": _mode(mode),
            },
        )

    @expose
    def remove_send(track: str, send_index: int, direction: str = "send") -> dict[str, Any]:
        """Remove one send or receive by the index from ``list_routing``.

        ``direction`` is ``send`` or ``receive``. ``track`` is the track that
        owns that send or receive.
        """
        if direction not in {"send", "receive"}:
            raise ToolError("direction must be 'send' or 'receive'")
        if send_index < 0:
            raise ToolError("send_index must be >= 0")
        return state.call(
            "routing.remove",
            {"track": track, "send_index": send_index, "direction": direction},
        )

    @expose
    def add_sidechain(
        source: str,
        destination: str,
        source_channels: str = "1-2",
        destination_channels: str = "3-4",
        mode: str = "post-fx",
        volume_db: float = 0,
    ) -> dict[str, Any]:
        """Route audio for a sidechain, by default source channels 1-2 to destination channels 3-4.

        The destination track's channel count is raised (for example to 4) so
        the sidechain input exists. MIDI is not sent on this route. ``mode``
        defaults to post-fx (after the source FX, before its fader), which is
        the usual kick-to-bass sidechain. Channel strings look like ``1-2``,
        ``3-4``, or ``1`` for mono.
        """
        return state.call(
            "routing.add_sidechain",
            {
                "source": source,
                "destination": destination,
                "source_channels": source_channels,
                "destination_channels": destination_channels,
                "mode": _mode(mode),
                "volume_db": _volume(volume_db),
            },
        )

    @expose
    def create_midi_item(
        track: str,
        start: float,
        end: float,
        unit: str = "beats",
        name: str = "",
    ) -> dict[str, Any]:
        """Create an empty MIDI item. Times default to quarter-note beats (1 = one beat)."""
        if end <= start:
            raise ToolError("end must be after start")
        return state.call(
            "midi.create_item",
            {"track": track, "start": start, "end": end, "unit": _unit(unit), "name": name},
        )

    @expose
    def get_midi_notes(track: str, item: str) -> dict[str, Any]:
        """Read MIDI notes from an item. Channels are 1-16. Times are seconds and beats."""
        return state.call("midi.get_notes", {"track": track, "item": item})

    @expose
    def insert_midi_notes(
        track: str,
        item: str,
        notes: list[MidiNote],
        unit: str = "beats",
    ) -> dict[str, Any]:
        """Insert MIDI notes without removing existing ones.

        Each note needs ``pitch`` (0-127), ``start``, and ``end`` or
        ``duration``. Optional: ``velocity`` (default 100), ``channel``
        (default 1, range 1-16). A C major chord at beat 0 is pitches 60, 64,
        and 67, each with end 1.
        """
        return state.call(
            "midi.insert_notes",
            {"track": track, "item": item, "notes": _notes(notes), "unit": _unit(unit)},
            timeout=60,
        )

    @expose
    def replace_midi_notes(
        track: str,
        item: str,
        notes: list[MidiNote],
        unit: str = "beats",
    ) -> dict[str, Any]:
        """Replace every MIDI note in the item with ``notes``. CC and text events stay."""
        return state.call(
            "midi.replace_notes",
            {"track": track, "item": item, "notes": _notes(notes), "unit": _unit(unit)},
            timeout=60,
        )

    @expose
    def clear_midi_notes(track: str, item: str) -> dict[str, Any]:
        """Delete every MIDI note in the item. CC and text events stay."""
        return state.call("midi.clear_notes", {"track": track, "item": item})

    @expose
    def quantize_midi(
        track: str,
        item: str,
        grid: float = 0.25,
        strength: float = 1,
        quantize_ends: bool = False,
    ) -> dict[str, Any]:
        """Quantize note starts to a beat grid. 1 is a quarter note, 0.25 is a 16th note.

        ``strength`` is 0 (no change) to 1 (fully snapped). Note lengths stay
        put unless ``quantize_ends`` is true.
        """
        if grid <= 0 or grid > 16:
            raise ToolError("grid must be greater than 0 and at most 16 beats")
        if strength < 0 or strength > 1:
            raise ToolError("strength must be between 0 and 1")
        return state.call(
            "midi.quantize",
            {
                "track": track,
                "item": item,
                "grid": grid,
                "strength": strength,
                "quantize_ends": quantize_ends,
            },
            timeout=60,
        )

    @expose
    def list_fx(track: str) -> dict[str, Any]:
        """List FX on a track: index, name, enabled, and preset name when REAPER reports one."""
        return state.call("fx.list", {"track": track})

    @expose
    def search_installed_fx(query: str, limit: int = 20) -> dict[str, Any]:
        """Search REAPER's local plugin cache and built-in effects by substring.

        Use this before ``add_fx`` when you know the product (for example
        "Serum 2") but not the full name ``VST3i: Serum 2 (Xfer Records)``.
        This reads files on disk and does not load the plugin.
        """
        if limit < 1 or limit > 100:
            raise ToolError("limit must be 1..100")
        catalog = state.catalog or FxCatalog(None)
        matches = catalog.search(query, limit=limit)
        return {"query": query, "matches": matches}

    @expose
    def add_fx(track: str, name: str) -> dict[str, Any]:
        """Add an FX or instrument by name, for example ``VST3i: Serum 2 (Xfer Records)`` or ``ReaEQ``.

        A short name is resolved against the local plugin cache. If several
        plugins match, nothing is added and the result lists the candidates so
        you can call again with the full name. ``VST3i:`` is an instrument.
        ``VST3:`` is an audio effect.
        """
        cleaned = name.strip()
        if not cleaned:
            raise ToolError("name is empty")
        resolved = cleaned
        if ":" not in cleaned:
            catalog = state.catalog or FxCatalog(None)
            matches = catalog.search(cleaned, limit=15)
            exact = [item for item in matches if item["name"].lower() == cleaned.lower()]
            if len(exact) == 1:
                resolved = exact[0]["name"]
            elif len(matches) == 1:
                resolved = matches[0]["name"]
            elif len(matches) > 1:
                return {
                    "added": False,
                    "candidates": matches,
                    "message": "Multiple installed plugins match. Call add_fx again with the full name.",
                }
        result = state.call("fx.add", {"track": track, "name": resolved})
        if isinstance(result, dict):
            result.setdefault("resolved_name", resolved)
        return result

    @expose
    def remove_fx(track: str, fx: int) -> dict[str, Any]:
        """Remove the FX at ``fx`` (0-based index from ``list_fx``)."""
        if fx < 0:
            raise ToolError("fx must be >= 0")
        return state.call("fx.remove", {"track": track, "fx": fx})

    @expose
    def set_fx_enabled(track: str, fx: int, enabled: bool) -> dict[str, Any]:
        """Enable an FX, or bypass it when ``enabled`` is false."""
        if fx < 0:
            raise ToolError("fx must be >= 0")
        return state.call("fx.set_enabled", {"track": track, "fx": fx, "enabled": enabled})

    @expose
    def list_fx_params(track: str, fx: int, offset: int = 0, limit: int = 100) -> dict[str, Any]:
        """List parameters on one FX with normalized value, raw value, and the formatted display string.

        Synths such as Serum 2 have hundreds of parameters. Prefer
        ``search_fx_params`` unless you need a page of them. ``offset`` and
        ``limit`` page through the list.
        """
        if fx < 0 or offset < 0:
            raise ToolError("fx and offset must be >= 0")
        if limit < 1 or limit > 400:
            raise ToolError("limit must be 1..400")
        return state.call("fx.list_params", {"track": track, "fx": fx, "offset": offset, "limit": limit})

    @expose
    def search_fx_params(track: str, fx: int, query: str, limit: int = 50) -> dict[str, Any]:
        """Find FX parameters whose names contain ``query``. Case does not matter.

        This is the right tool for Serum 2 and other large instruments. Search
        for ``Filter 1`` or ``A Octave`` and then ``set_fx_param`` with the
        returned index. Matching is done inside REAPER so the full parameter
        list does not have to come back first.
        """
        if fx < 0:
            raise ToolError("fx must be >= 0")
        if not query.strip():
            raise ToolError("query is empty")
        if limit < 1 or limit > 200:
            raise ToolError("limit must be 1..200")
        return state.call(
            "fx.search_params",
            {"track": track, "fx": fx, "query": query, "limit": limit},
        )

    @expose
    def get_fx_param(track: str, fx: int, param: int) -> dict[str, Any]:
        """Read one FX parameter: name, normalized 0..1 value, raw value, and formatted display."""
        if fx < 0 or param < 0:
            raise ToolError("fx and param must be >= 0")
        return state.call("fx.get_param", {"track": track, "fx": fx, "param": param})

    @expose
    def set_fx_param(
        track: str,
        fx: int,
        param: int,
        normalized: float | None = None,
        raw: float | None = None,
    ) -> dict[str, Any]:
        """Set one FX parameter. Pass ``normalized`` (0..1) or ``raw`` (the plugin's own units), not both.

        Normalized is the right choice for Serum 2 macro and knob values.
        Read ``formatted`` back from the result to see what the plugin displayed.
        """
        if fx < 0 or param < 0:
            raise ToolError("fx and param must be >= 0")
        if (normalized is None) == (raw is None):
            raise ToolError("Pass exactly one of normalized (0..1) or raw.")
        params: dict[str, Any] = {"track": track, "fx": fx, "param": param}
        if normalized is not None:
            if normalized < 0 or normalized > 1:
                raise ToolError("normalized must be between 0 and 1")
            params["normalized"] = float(normalized)
        else:
            params["raw"] = float(raw if raw is not None else 0)
        return state.call("fx.set_param", params)

    @expose
    def get_fx_preset(track: str, fx: int) -> dict[str, Any]:
        """Return the current preset name and index, plus how many presets REAPER reports."""
        if fx < 0:
            raise ToolError("fx must be >= 0")
        return state.call("fx.get_preset", {"track": track, "fx": fx})

    @expose
    def set_fx_preset(
        track: str,
        fx: int,
        name: str | None = None,
        index: int | None = None,
    ) -> dict[str, Any]:
        """Load an FX preset by ``name`` or by ``index`` from ``get_fx_preset``."""
        if fx < 0:
            raise ToolError("fx must be >= 0")
        if (name is None) == (index is None):
            raise ToolError("Pass exactly one of name or index.")
        params: dict[str, Any] = {"track": track, "fx": fx}
        if name is not None:
            if not name.strip():
                raise ToolError("preset name is empty")
            params["name"] = name
        else:
            if index is None or index < 0:
                raise ToolError("index must be >= 0")
            params["index"] = index
        return state.call("fx.set_preset", params)

    @expose
    def get_envelope_points(
        track: str,
        target: str,
        fx: int | None = None,
        param: int | None = None,
        start: float | None = None,
        end: float | None = None,
        unit: str = "seconds",
    ) -> dict[str, Any]:
        """Read automation points for track volume, pan, or one FX parameter.

        ``target`` is ``volume``, ``pan``, or ``fx``. Volume values are dB.
        Pan is -1..1. FX values are normalized 0..1. For ``fx``, pass ``fx``
        and ``param`` indexes.
        """
        return state.call("envelope.get", _envelope_params(track, target, fx, param, start, end, unit))

    @expose
    def add_envelope_points(
        track: str,
        target: str,
        points: list[EnvelopePoint],
        fx: int | None = None,
        param: int | None = None,
        unit: str = "seconds",
    ) -> dict[str, Any]:
        """Add automation points. The envelope is created if it does not exist yet.

        Volume ``value`` is dB. Pan ``value`` is -1..1. FX ``value`` is
        normalized 0..1. ``shape`` defaults to 0 (linear).
        """
        params = _envelope_params(track, target, fx, param, None, None, unit)
        params["points"] = _points(points)
        return state.call("envelope.add", params)

    @expose
    def clear_envelope(
        track: str,
        target: str,
        fx: int | None = None,
        param: int | None = None,
        start: float | None = None,
        end: float | None = None,
        unit: str = "seconds",
    ) -> dict[str, Any]:
        """Delete automation points. Omit ``start`` and ``end`` to clear the whole envelope."""
        return state.call("envelope.clear", _envelope_params(track, target, fx, param, start, end, unit))

    @expose
    def configure_render(
        bounds: str = "project",
        start: float | None = None,
        end: float | None = None,
        directory: str | None = None,
        file_name: str | None = None,
        sample_rate: int = 0,
        channels: int = 2,
        file_format: str = "wav",
        tail_ms: int = 0,
        add_to_project: bool = False,
    ) -> dict[str, Any]:
        """Set the project render settings without starting a render.

        ``bounds`` is ``project`` (entire project), ``time_selection``, or
        ``custom`` (then pass ``start`` and ``end`` in seconds). ``file_format``
        is wav, aiff, flac, mp3, or keep (leave REAPER's current format).
        ``sample_rate`` 0 uses the project rate. WAV uses REAPER's default WAV
        settings via the documented ``evaw`` format code. This updates the same
        settings the Render dialog shows.
        """
        return state.call("render.apply", _render_params(
            bounds, start, end, directory, file_name, sample_rate, channels, file_format, tail_ms, add_to_project, False, False
        ))

    @expose
    def render_project(
        bounds: str = "project",
        start: float | None = None,
        end: float | None = None,
        directory: str | None = None,
        file_name: str | None = None,
        sample_rate: int = 0,
        channels: int = 2,
        file_format: str = "wav",
        tail_ms: int = 0,
        add_to_project: bool = False,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Configure the render and start it, closing REAPER's render window when it finishes.

        REAPER is busy until the render returns, so the bridge heartbeat pauses.
        Set ``directory`` the first time, or REAPER may have no output folder.
        ``overwrite`` deletes an existing file with the same simple name so
        REAPER does not ask a question this server cannot answer.
        """
        return state.call(
            "render.apply",
            _render_params(
                bounds, start, end, directory, file_name, sample_rate, channels, file_format, tail_ms, add_to_project, True, overwrite
            ),
            timeout=RENDER_TIMEOUT,
        )

    if state.allow_eval:

        @expose
        def eval_lua(code: str) -> dict[str, Any]:
            """Run a Lua snippet inside REAPER. Advanced and off unless the server was started with --allow-eval.

            The snippet can call the global ``reaper`` API. Return values that
            are JSON-friendly come back as ``values``. This can change or delete
            project data. Do not enable it on a tunnel.
            """
            return run_eval(state, code)


def _envelope_params(
    track: str,
    target: str,
    fx: int | None,
    param: int | None,
    start: float | None,
    end: float | None,
    unit: str,
) -> dict[str, Any]:
    if target not in {"volume", "pan", "fx"}:
        raise ToolError("target must be volume, pan, or fx")
    if target == "fx" and (fx is None or param is None):
        raise ToolError("fx target needs fx and param indexes")
    if target == "fx" and fx is not None and param is not None and (fx < 0 or param < 0):
        raise ToolError("fx and param must be >= 0")
    params: dict[str, Any] = {"track": track, "target": target, "unit": _unit(unit)}
    if fx is not None:
        params["fx"] = fx
    if param is not None:
        params["param"] = param
    if start is not None:
        params["start"] = start
    if end is not None:
        params["end"] = end
    return params


def _render_params(
    bounds: str,
    start: float | None,
    end: float | None,
    directory: str | None,
    file_name: str | None,
    sample_rate: int,
    channels: int,
    file_format: str,
    tail_ms: int,
    add_to_project: bool,
    trigger: bool,
    overwrite: bool,
) -> dict[str, Any]:
    if bounds not in _BOUNDS:
        raise ToolError("bounds must be project, time_selection, or custom")
    if bounds == "custom" and (start is None or end is None):
        raise ToolError("custom bounds need start and end in seconds")
    if start is not None and end is not None and end <= start:
        raise ToolError("render end must be after start")
    if file_format not in _FORMATS:
        raise ToolError("file_format must be wav, aiff, flac, mp3, or keep")
    if channels < 1 or channels > 64:
        raise ToolError("channels must be 1..64")
    if sample_rate != 0 and (sample_rate < 8000 or sample_rate > 384000):
        raise ToolError("sample_rate must be 0 (project rate) or 8000..384000")
    if tail_ms < 0 or tail_ms > 60000:
        raise ToolError("tail_ms must be 0..60000")
    params: dict[str, Any] = {
        "bounds": bounds,
        "sample_rate": sample_rate,
        "channels": channels,
        "file_format": file_format,
        "tail_ms": tail_ms,
        "add_to_project": add_to_project,
        "trigger": trigger,
        "overwrite": overwrite,
    }
    if start is not None:
        params["start"] = start
    if end is not None:
        params["end"] = end
    if directory:
        params["directory"] = directory
    if file_name:
        params["file_name"] = file_name
    return params
