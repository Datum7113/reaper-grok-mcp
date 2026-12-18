-- reaper-grok-mcp bridge for REAPER 7+ (embedded Lua 5.4).
-- No extensions, sockets, or external Lua libraries. The script polls a
-- folder of JSON files from a defer loop and writes one response per request.
--
-- IPC folder: <REAPER resource>/reaper_grok_mcp/
--   heartbeat.json          liveness, rewritten about once a second
--   requests/<id>.json      commands from the Python server
--   responses/<id>.json     results, correlated by id
--   eval_grant.json         present only while the server was started with --allow-eval
--
-- Run it from the Actions list, or let install-bridge --autostart call it
-- from Scripts/__startup.lua. Run the action again to stop the loop.

local PROTOCOL = 1
local CLEANUP_AGE = 120
local MAX_REQUESTS_PER_TICK = 8
local MAX_NOTES = 4096
local MAX_POINTS = 4000
local RENDER_ACTION = 42230 -- File: Render project, most recent settings, auto-close dialog
local VOLUME_ENVELOPE_ACTION = 40406 -- Track: Toggle track volume envelope visible
local PAN_ENVELOPE_ACTION = 40407 -- Track: Toggle track pan envelope visible

local NULL = setmetatable({}, { __json_type = "null" })
local ARRAY_MT = { __json_type = "array" }

local json = {}

function json.array(list)
  return setmetatable(list or {}, ARRAY_MT)
end

local function is_array(value)
  local mt = getmetatable(value)
  return type(value) == "table" and mt ~= nil and mt.__json_type == "array"
end

local function skip_ws(text, index)
  while true do
    local char = text:sub(index, index)
    if char ~= " " and char ~= "\t" and char ~= "\n" and char ~= "\r" then
      return index
    end
    index = index + 1
  end
end

local function encode_number(value)
  if value ~= value or value == math.huge or value == -math.huge then
    error("cannot encode a non-finite number")
  end
  if math.type and math.type(value) == "integer" then
    return string.format("%d", value)
  end
  if value == math.floor(value) and math.abs(value) < 2 ^ 53 then
    return string.format("%.0f", value)
  end
  return string.format("%.16g", value)
end

local function encode_string(value)
  local escaped = value:gsub('[%z\1-\31\\"]', function(char)
    if char == '"' then return '\\"' end
    if char == "\\" then return "\\\\" end
    if char == "\b" then return "\\b" end
    if char == "\f" then return "\\f" end
    if char == "\n" then return "\\n" end
    if char == "\r" then return "\\r" end
    if char == "\t" then return "\\t" end
    return string.format("\\u%04x", char:byte())
  end)
  return '"' .. escaped .. '"'
end

local function encode(value, depth)
  if depth > 40 then error("json nesting is too deep") end
  if value == nil or value == NULL then return "null" end
  local kind = type(value)
  if kind == "boolean" then return value and "true" or "false" end
  if kind == "number" then return encode_number(value) end
  if kind == "string" then return encode_string(value) end
  if kind ~= "table" then error("cannot encode " .. kind) end
  if is_array(value) then
    local parts = {}
    for index = 1, #value do
      parts[index] = encode(value[index], depth + 1)
    end
    return "[" .. table.concat(parts, ",") .. "]"
  end
  local parts = {}
  for key, item in pairs(value) do
    if type(key) ~= "string" then error("json object keys must be strings") end
    if item ~= nil then
      parts[#parts + 1] = encode_string(key) .. ":" .. encode(item, depth + 1)
    end
  end
  table.sort(parts)
  return "{" .. table.concat(parts, ",") .. "}"
end

function json.encode(value)
  return encode(value, 0)
end

local parse_at

local function parse_string(text, index)
  index = index + 1
  local parts = {}
  while index <= #text do
    local char = text:sub(index, index)
    if char == '"' then
      return table.concat(parts), index + 1
    end
    if char == "\\" then
      local escaped = text:sub(index + 1, index + 1)
      local simple = {
        ['"'] = '"',
        ["\\"] = "\\",
        ["/"] = "/",
        b = "\b",
        f = "\f",
        n = "\n",
        r = "\r",
        t = "\t",
      }
      if simple[escaped] then
        parts[#parts + 1] = simple[escaped]
        index = index + 2
      elseif escaped == "u" then
        local hex = text:sub(index + 2, index + 5)
        if not hex:match("^%x%x%x%x$") then error("bad unicode escape") end
        local codepoint = tonumber(hex, 16)
        index = index + 6
        if codepoint >= 0xD800 and codepoint <= 0xDBFF and text:sub(index, index + 1) == "\\u" then
          local low_hex = text:sub(index + 2, index + 5)
          if low_hex:match("^%x%x%x%x$") then
            local low = tonumber(low_hex, 16)
            if low >= 0xDC00 and low <= 0xDFFF then
              codepoint = 0x10000 + ((codepoint - 0xD800) * 0x400) + (low - 0xDC00)
              index = index + 6
            end
          end
        end
        parts[#parts + 1] = utf8.char(codepoint)
      else
        error("bad escape")
      end
    else
      local finish = index
      while finish <= #text do
        local next_char = text:sub(finish, finish)
        if next_char == '"' or next_char == "\\" then break end
        finish = finish + 1
      end
      parts[#parts + 1] = text:sub(index, finish - 1)
      index = finish
    end
  end
  error("unterminated string")
end

local function parse_number(text, index)
  local rest = text:sub(index)
  local token = rest:match("^%-?%d+%.?%d*[eE][%+%-]?%d+") or rest:match("^%-?%d+%.?%d*")
  if not token then error("bad number") end
  local value = tonumber(token)
  if not value then error("bad number") end
  return value, index + #token
end

local function parse_object(text, index, depth)
  index = index + 1
  local object = {}
  index = skip_ws(text, index)
  if text:sub(index, index) == "}" then return object, index + 1 end
  while true do
    index = skip_ws(text, index)
    if text:sub(index, index) ~= '"' then error("expected string key") end
    local key
    key, index = parse_string(text, index)
    index = skip_ws(text, index)
    if text:sub(index, index) ~= ":" then error("expected colon") end
    local value
    value, index = parse_at(text, index + 1, depth + 1)
    if value ~= NULL then object[key] = value end
    index = skip_ws(text, index)
    local mark = text:sub(index, index)
    if mark == "}" then return object, index + 1 end
    if mark ~= "," then error("expected comma in object") end
    index = index + 1
  end
end

local function parse_array(text, index, depth)
  index = index + 1
  local array = json.array({})
  index = skip_ws(text, index)
  if text:sub(index, index) == "]" then return array, index + 1 end
  while true do
    local value
    value, index = parse_at(text, index, depth + 1)
    array[#array + 1] = value
    index = skip_ws(text, index)
    local mark = text:sub(index, index)
    if mark == "]" then return array, index + 1 end
    if mark ~= "," then error("expected comma in array") end
    index = index + 1
  end
end

function parse_at(text, index, depth)
  if depth > 32 then error("json nesting is too deep") end
  index = skip_ws(text, index)
  local char = text:sub(index, index)
  if char == '"' then return parse_string(text, index) end
  if char == "{" then return parse_object(text, index, depth) end
  if char == "[" then return parse_array(text, index, depth) end
  if text:sub(index, index + 3) == "true" then return true, index + 4 end
  if text:sub(index, index + 4) == "false" then return false, index + 5 end
  if text:sub(index, index + 3) == "null" then return NULL, index + 4 end
  if char == "-" or (char >= "0" and char <= "9") then return parse_number(text, index) end
  error("unexpected json at position " .. tostring(index))
end

function json.decode(text)
  if type(text) ~= "string" then error("json value must be a string") end
  local value, index = parse_at(text, 1, 0)
  index = skip_ws(text, index)
  if index <= #text then error("trailing data after json") end
  return value
end

local function fail(message, code)
  error({ message = message, code = code or "error" }, 0)
end

local function db_to_linear(db)
  return 10 ^ (db / 20)
end

local function linear_to_db(linear)
  if type(linear) ~= "number" or linear <= 1e-12 then return -150 end
  return 20 * (math.log(linear) / math.log(10))
end

local function parse_color(text)
  if type(text) ~= "string" then return nil, "color must be #RRGGBB" end
  local hex = text:match("^#?(%x%x%x%x%x%x)$")
  if not hex then return nil, "color must be #RRGGBB" end
  return tonumber(hex:sub(1, 2), 16), tonumber(hex:sub(3, 4), 16), tonumber(hex:sub(5, 6), 16)
end

local function parse_channel_spec(spec)
  if type(spec) ~= "string" then return nil, "channel spec must be a string like 1-2" end
  local cleaned = spec:gsub("%s", "")
  local first, last = cleaned:match("^(%d+)%-(%d+)$")
  if first then
    first, last = tonumber(first), tonumber(last)
    if first < 1 or last < first or last > 128 then return nil, "channel range is invalid" end
    return first, last - first + 1
  end
  local only = cleaned:match("^(%d+)$")
  if only then
    only = tonumber(only)
    if only < 1 or only > 128 then return nil, "channel is invalid" end
    return only, 1
  end
  return nil, "channel spec must look like 1-2 or 1"
end

local function src_channel_code(count)
  if count == 2 then return 0 end
  if count == 1 then return 1 end
  return math.floor(count / 2)
end

local function encode_srcchan(first, count)
  return (first - 1) + (src_channel_code(count) * 1024)
end

local function encode_dstchan(first, count)
  local value = first - 1
  if count == 1 then value = value + 1024 end
  return value
end

local function decode_srcchan(value)
  value = math.floor(value)
  if value < 0 then return { audio = false } end
  local offset = value & 1023
  local code = value >> 10
  local count
  if code == 0 then count = 2
  elseif code == 1 then count = 1
  else count = code * 2 end
  return { audio = true, start = offset + 1, count = count, last = offset + count }
end

local function decode_dstchan(value)
  value = math.floor(value)
  local mono = (value & 1024) ~= 0
  local offset = value & 1023
  return { start = offset + 1, mono = mono }
end

local SEND_MODE_TO_NAME = {
  [0] = "post-fader",
  [1] = "pre-fx",
  [2] = "post-fx",
  [3] = "post-fx",
  [8] = "pre-receive",
}
local SEND_NAME_TO_MODE = {
  ["post-fader"] = 0,
  ["pre-fx"] = 1,
  ["post-fx"] = 3,
  ["pre-receive"] = 8,
}

local function strings_equal(left, right)
  if type(left) ~= "string" or type(right) ~= "string" or #left ~= #right then
    return false
  end
  local bits = 0
  for index = 1, #left do
    bits = bits | (left:byte(index) ~ right:byte(index))
  end
  return bits == 0
end

local function grant_accepts(grant, nonce)
  if type(grant) ~= "table" or type(grant.nonce) ~= "string" or grant.nonce == "" then
    return false
  end
  if type(nonce) ~= "string" or nonce == "" then return false end
  return strings_equal(grant.nonce, nonce)
end

local SEP = package.config:sub(1, 1)

local function is_sep(char)
  return char == "/" or char == "\\"
end

-- Join any number of path segments. A two-parameter join silently dropped
-- the filename in join(bridge_dir, "requests", name) and the pointer in
-- join(resource, "Scripts", "reaper_grok_mcp", "bridge_dir.txt"), so the
-- poll loop never opened a request. Empty and nil segments are skipped.
-- A separator already on either side is not doubled. The inserted separator
-- is the host one; a / or \ already in a segment is left as written.
local function join(...)
  local built = ""
  for index = 1, select("#", ...) do
    local part = select(index, ...)
    if type(part) == "number" then part = tostring(part) end
    if type(part) == "string" and part ~= "" then
      if built == "" then
        built = part
      else
        local left_sep = is_sep(built:sub(-1))
        local right_sep = is_sep(part:sub(1, 1))
        if left_sep and right_sep then
          built = built .. part:sub(2)
        elseif left_sep or right_sep then
          built = built .. part
        else
          built = built .. SEP .. part
        end
      end
    end
  end
  return built
end

local function trim(text)
  return (text:gsub("^%s+", ""):gsub("%s+$", ""))
end

local function read_file(path)
  local handle, err = io.open(path, "rb")
  if not handle then return nil, err end
  local text = handle:read("*a")
  handle:close()
  return text
end

local function atomic_write(path, text)
  local temporary = path .. ".tmp"
  local handle, err = io.open(temporary, "wb")
  if not handle then return false, err end
  handle:write(text)
  handle:flush()
  handle:close()
  os.remove(path)
  local ok, rename_err = os.rename(temporary, path)
  if not ok then
    os.remove(path)
    ok, rename_err = os.rename(temporary, path)
  end
  return ok, rename_err
end

local bridge_dir
local handlers = {}

local function require_color(text)
  local red, green, blue = parse_color(text)
  if not red then fail(green, "invalid_argument") end
  return red, green, blue
end

local function native_color(text)
  if text == nil or text == "" or text == NULL then return 0 end
  local red, green, blue = require_color(text)
  return reaper.ColorToNative(red, green, blue) | 0x1000000
end

local function color_string(color)
  if type(color) ~= "number" then return nil end
  local rounded = math.floor(color)
  if rounded == 0 then return nil end
  if (rounded & 0x1000000) == 0 then return nil end
  local red, green, blue = reaper.ColorFromNative(rounded & 0xFFFFFF)
  if not red then return nil end
  return string.format("#%02X%02X%02X", red, green, blue)
end

local function to_seconds(value, unit)
  local number = tonumber(value)
  if not number then fail("time must be a number", "invalid_argument") end
  if unit == nil or unit == "seconds" or unit == NULL then return number end
  if unit == "beats" then return reaper.TimeMap2_QNToTime(0, number) end
  fail("unit must be seconds or beats", "invalid_argument")
end

local function track_index_of(track)
  local number = reaper.GetMediaTrackInfo_Value(track, "IP_TRACKNUMBER")
  if number == -1 then return -1 end
  return math.floor(number) - 1
end

local function track_name_of(track)
  local ok, name = reaper.GetSetMediaTrackInfo_String(track, "P_NAME", "", false)
  if ok and name and name ~= "" then return name end
  local fallback_ok, fallback = reaper.GetTrackName(track)
  if fallback_ok and fallback then return fallback end
  return name or ""
end

local function fx_summary(track)
  local list = json.array({})
  local count = reaper.TrackFX_GetCount(track)
  for index = 0, count - 1 do
    local _, name = reaper.TrackFX_GetFXName(track, index)
    list[#list + 1] = {
      index = index,
      name = name or "",
      enabled = reaper.TrackFX_GetEnabled(track, index) and true or false,
    }
  end
  return list
end

local function track_summary(track)
  local volume = reaper.GetMediaTrackInfo_Value(track, "D_VOL")
  local custom = math.floor(reaper.GetMediaTrackInfo_Value(track, "I_CUSTOMCOLOR"))
  return {
    index = track_index_of(track),
    guid = reaper.GetTrackGUID(track),
    name = track_name_of(track),
    mute = reaper.GetMediaTrackInfo_Value(track, "B_MUTE") ~= 0,
    solo = math.floor(reaper.GetMediaTrackInfo_Value(track, "I_SOLO")),
    recarm = reaper.GetMediaTrackInfo_Value(track, "I_RECARM") ~= 0,
    volume_db = linear_to_db(volume),
    pan = reaper.GetMediaTrackInfo_Value(track, "D_PAN"),
    folder_depth = math.floor(reaper.GetMediaTrackInfo_Value(track, "I_FOLDERDEPTH")),
    color = color_string(custom),
    fx = fx_summary(track),
  }
end

local function resolve_track(ref)
  if ref == nil or ref == NULL then fail("track is required", "invalid_argument") end
  if ref == "master" or ref == "-1" then return reaper.GetMasterTrack(0) end
  local numeric = tonumber(ref)
  if type(ref) == "number" or (numeric and type(ref) ~= "string") or (type(ref) == "string" and numeric and not ref:find("{", 1, true)) then
    local index = math.floor(numeric or ref)
    if index == -1 then return reaper.GetMasterTrack(0) end
    local track = reaper.GetTrack(0, index)
    if not track then fail("track " .. tostring(index) .. " was not found", "not_found") end
    return track
  end
  local wanted = tostring(ref)
  local count = reaper.CountTracks(0)
  for index = 0, count - 1 do
    local track = reaper.GetTrack(0, index)
    if reaper.GetTrackGUID(track) == wanted then return track end
  end
  local master = reaper.GetMasterTrack(0)
  if master and reaper.GetTrackGUID(master) == wanted then return master end
  fail("track " .. wanted .. " was not found", "not_found")
end

local function is_master(track)
  return reaper.GetMediaTrackInfo_Value(track, "IP_TRACKNUMBER") == -1
end

local function item_guid(item)
  local _, guid = reaper.GetSetMediaItemInfo_String(item, "GUID", "", false)
  return guid or ""
end

local function item_index_on(track, item)
  local count = reaper.CountTrackMediaItems(track)
  for index = 0, count - 1 do
    if reaper.GetTrackMediaItem(track, index) == item then return index end
  end
  return -1
end

local function resolve_item(track, ref)
  if ref == nil or ref == NULL then fail("item is required", "invalid_argument") end
  local numeric = tonumber(ref)
  if type(ref) == "number" or (type(ref) == "string" and numeric and not tostring(ref):find("{", 1, true)) then
    local index = math.floor(numeric or ref)
    local item = reaper.GetTrackMediaItem(track, index)
    if not item then fail("item " .. tostring(index) .. " was not found on that track", "not_found") end
    return item, index
  end
  local wanted = tostring(ref)
  local count = reaper.CountTrackMediaItems(track)
  for index = 0, count - 1 do
    local item = reaper.GetTrackMediaItem(track, index)
    if item_guid(item) == wanted then return item, index end
  end
  fail("item " .. wanted .. " was not found on that track", "not_found")
end

local function midi_take(item)
  local take = reaper.GetActiveTake(item)
  if not take then fail("item has no active take", "not_found") end
  local source = reaper.GetMediaItemTake_Source(take)
  if not source then fail("take has no source", "invalid_argument") end
  local kind = reaper.GetMediaSourceType(source)
  if kind ~= "MIDI" then
    fail("active take is not MIDI (" .. tostring(kind) .. ")", "invalid_argument")
  end
  return take
end

local function to_ppq(take, value, unit)
  local number = tonumber(value)
  if not number then fail("note time must be a number", "invalid_argument") end
  if unit == "seconds" then return reaper.MIDI_GetPPQPosFromProjTime(take, number) end
  if unit == nil or unit == "beats" then return reaper.MIDI_GetPPQPosFromProjQN(take, number) end
  fail("unit must be beats or seconds", "invalid_argument")
end

local function note_table(take, index)
  local ok, selected, muted, start_ppq, end_ppq, channel, pitch, velocity = reaper.MIDI_GetNote(take, index)
  if not ok then return nil end
  local start_qn = reaper.MIDI_GetProjQNFromPPQPos(take, start_ppq)
  local end_qn = reaper.MIDI_GetProjQNFromPPQPos(take, end_ppq)
  return {
    index = index,
    pitch = pitch,
    velocity = velocity,
    channel = channel + 1,
    muted = muted and true or false,
    selected = selected and true or false,
    start_beats = start_qn,
    end_beats = end_qn,
    start_seconds = reaper.MIDI_GetProjTimeFromPPQPos(take, start_ppq),
    end_seconds = reaper.MIDI_GetProjTimeFromPPQPos(take, end_ppq),
  }
end

local function clean_notes(take, notes, unit)
  if type(notes) ~= "table" then fail("notes must be a list", "invalid_argument") end
  if #notes == 0 then fail("notes must contain at least one note", "invalid_argument") end
  if #notes > MAX_NOTES then fail("too many notes", "invalid_argument") end
  local cleaned = {}
  for index = 1, #notes do
    local note = notes[index]
    if type(note) ~= "table" then fail("note " .. index .. " is not an object", "invalid_argument") end
    local pitch = tonumber(note.pitch)
    local start_value = tonumber(note.start)
    local end_value = tonumber(note["end"])
    if end_value == nil and note.duration ~= nil then
      end_value = start_value + tonumber(note.duration)
    end
    local velocity = tonumber(note.velocity) or 100
    local channel = tonumber(note.channel) or 1
    if not pitch or pitch < 0 or pitch > 127 then fail("note pitch must be 0..127", "invalid_argument") end
    if not start_value or not end_value or end_value <= start_value then
      fail("note end must be after start", "invalid_argument")
    end
    if velocity < 1 or velocity > 127 then fail("velocity must be 1..127", "invalid_argument") end
    if channel < 1 or channel > 16 then fail("channel must be 1..16", "invalid_argument") end
    cleaned[#cleaned + 1] = {
      start_ppq = to_ppq(take, start_value, unit),
      end_ppq = to_ppq(take, end_value, unit),
      channel = math.floor(channel) - 1,
      pitch = math.floor(pitch),
      velocity = math.floor(velocity),
      muted = note.muted and true or false,
      selected = note.selected and true or false,
    }
  end
  return cleaned
end

local function insert_cleaned(take, cleaned)
  reaper.MIDI_DisableSort(take)
  for index = 1, #cleaned do
    local note = cleaned[index]
    local ok = reaper.MIDI_InsertNote(
      take,
      note.selected,
      note.muted,
      note.start_ppq,
      note.end_ppq,
      note.channel,
      note.pitch,
      note.velocity,
      true
    )
    if not ok then
      reaper.MIDI_Sort(take)
      fail("REAPER rejected a MIDI note", "invalid_argument")
    end
  end
  reaper.MIDI_Sort(take)
end

local function delete_all_notes(take)
  local _, count = reaper.MIDI_CountEvts(take)
  for index = count - 1, 0, -1 do
    reaper.MIDI_DeleteNote(take, index)
  end
end

local function snap_qn(qn, grid)
  return math.floor(qn / grid + 0.5) * grid
end

local function play_state()
  local raw = reaper.GetPlayState()
  return {
    raw = raw,
    stopped = raw == 0,
    playing = (raw & 1) ~= 0,
    paused = (raw & 2) ~= 0,
    recording = (raw & 4) ~= 0,
  }
end

local function cursor_info(seconds)
  return {
    seconds = seconds,
    beats = reaper.TimeMap2_timeToQN(0, seconds),
  }
end

local function time_signature()
  local numerator, denominator, tempo = reaper.TimeMap_GetTimeSigAtTime(0, 0)
  return {
    numerator = numerator,
    denominator = denominator,
    bpm = tempo or reaper.Master_GetTempo(),
  }
end

local function mutate(description, fn)
  reaper.Undo_BeginBlock2(0)
  reaper.PreventUIRefresh(1)
  local ok, result = pcall(fn)
  reaper.PreventUIRefresh(-1)
  reaper.Undo_EndBlock2(0, "reaper-grok-mcp: " .. description, -1)
  reaper.TrackList_AdjustWindows(false)
  reaper.UpdateArrange()
  if not ok then error(result, 0) end
  return result
end

local function with_track_selected(track, fn)
  local count = reaper.CountTracks(0)
  local selected = {}
  for index = 0, count - 1 do
    local track_at = reaper.GetTrack(0, index)
    if reaper.GetMediaTrackInfo_Value(track_at, "I_SELECTED") > 0 then
      selected[#selected + 1] = track_at
    end
  end
  reaper.SetOnlyTrackSelected(track)
  local ok, result = pcall(fn)
  for index = 0, count - 1 do
    reaper.SetTrackSelected(reaper.GetTrack(0, index), false)
  end
  for index = 1, #selected do
    reaper.SetTrackSelected(selected[index], true)
  end
  if not ok then error(result, 0) end
  return result
end

local function param_info(track, fx, index)
  local value, minimum, maximum = reaper.TrackFX_GetParam(track, fx, index)
  local _, name = reaper.TrackFX_GetParamName(track, fx, index)
  local _, formatted = reaper.TrackFX_GetFormattedParamValue(track, fx, index)
  return {
    index = index,
    name = name or "",
    normalized = reaper.TrackFX_GetParamNormalized(track, fx, index),
    raw = value,
    min = minimum,
    max = maximum,
    formatted = formatted or "",
  }
end

local function require_fx(track, fx)
  local index = tonumber(fx)
  if not index or index < 0 then fail("fx index is required", "invalid_argument") end
  index = math.floor(index)
  if index >= reaper.TrackFX_GetCount(track) then
    fail("fx " .. index .. " was not found", "not_found")
  end
  return index
end

local function other_track_ref(pointer)
  if not pointer then return nil end
  local ok, summary = pcall(track_summary, pointer)
  if not ok then return nil end
  return { index = summary.index, guid = summary.guid, name = summary.name }
end

local function send_entry(track, category, index)
  local other_key = category == 0 and "P_DESTTRACK" or "P_SRCTRACK"
  local other = reaper.GetTrackSendInfo_Value(track, category, index, other_key)
  local volume = reaper.GetTrackSendInfo_Value(track, category, index, "D_VOL")
  local pan = reaper.GetTrackSendInfo_Value(track, category, index, "D_PAN")
  local muted = reaper.GetTrackSendInfo_Value(track, category, index, "B_MUTE")
  local mode = math.floor(reaper.GetTrackSendInfo_Value(track, category, index, "I_SENDMODE"))
  local source_channels = decode_srcchan(reaper.GetTrackSendInfo_Value(track, category, index, "I_SRCCHAN"))
  local destination_channels = decode_dstchan(reaper.GetTrackSendInfo_Value(track, category, index, "I_DSTCHAN"))
  return {
    index = index,
    other = other_track_ref(other),
    volume_db = linear_to_db(volume),
    pan = pan,
    mute = muted ~= 0,
    mode = SEND_MODE_TO_NAME[mode] or tostring(mode),
    source_channels = source_channels,
    destination_channels = destination_channels,
  }
end

local function list_direction(track, category)
  local list = json.array({})
  local count = reaper.GetTrackNumSends(track, category)
  for index = 0, count - 1 do
    list[#list + 1] = send_entry(track, category, index)
  end
  return list
end

local function apply_send_options(source, send_index, params)
  if params.volume_db ~= nil then
    reaper.SetTrackSendInfo_Value(source, 0, send_index, "D_VOL", db_to_linear(tonumber(params.volume_db) or 0))
  end
  if params.pan ~= nil then
    reaper.SetTrackSendInfo_Value(source, 0, send_index, "D_PAN", tonumber(params.pan) or 0)
  end
  if params.mode ~= nil then
    local mode = SEND_NAME_TO_MODE[params.mode]
    if not mode then fail("unknown send mode", "invalid_argument") end
    reaper.SetTrackSendInfo_Value(source, 0, send_index, "I_SENDMODE", mode)
  end
end

local function ensure_channel_count(track, last_channel)
  if last_channel % 2 == 1 then last_channel = last_channel + 1 end
  if last_channel < 2 then last_channel = 2 end
  if last_channel > 128 then fail("destination channel count is above 128", "invalid_argument") end
  local current = math.floor(reaper.GetMediaTrackInfo_Value(track, "I_NCHAN"))
  if current < last_channel then
    reaper.SetMediaTrackInfo_Value(track, "I_NCHAN", last_channel)
  end
end

local function envelope_for(track, params, create)
  local target = params.target
  if target == "volume" or target == "pan" then
    local name = target == "volume" and "Volume" or "Pan"
    local envelope = reaper.GetTrackEnvelopeByName(track, name)
    if envelope or not create then return envelope, target end
    local action = target == "volume" and VOLUME_ENVELOPE_ACTION or PAN_ENVELOPE_ACTION
    with_track_selected(track, function()
      reaper.Main_OnCommand(action, 0)
    end)
    envelope = reaper.GetTrackEnvelopeByName(track, name)
    if not envelope then fail("could not create the " .. name .. " envelope", "error") end
    return envelope, target
  end
  if target == "fx" then
    local fx = require_fx(track, params.fx)
    local param = tonumber(params.param)
    if not param or param < 0 then fail("param index is required", "invalid_argument") end
    param = math.floor(param)
    local envelope = reaper.GetFXEnvelope(track, fx, param, create and true or false)
    if not envelope then fail("could not read that FX envelope", "not_found") end
    return envelope, target, fx, param
  end
  fail("target must be volume, pan, or fx", "invalid_argument")
end

local function point_from_stored(track, target, fx, param, stored)
  if target == "volume" then
    local envelope_mode = reaper.GetEnvelopeScalingMode(reaper.GetTrackEnvelopeByName(track, "Volume"))
    local linear = reaper.ScaleFromEnvelopeMode(envelope_mode or 0, stored)
    return linear_to_db(linear)
  end
  if target == "fx" then
    local _, minimum, maximum = reaper.TrackFX_GetParam(track, fx, param)
    if maximum == minimum then return stored end
    return (stored - minimum) / (maximum - minimum)
  end
  return stored
end

local function point_to_stored(track, target, fx, param, value, envelope)
  if target == "volume" then
    local linear = db_to_linear(value)
    local mode = reaper.GetEnvelopeScalingMode(envelope)
    return reaper.ScaleToEnvelopeMode(mode or 0, linear)
  end
  if target == "fx" then
    local _, minimum, maximum = reaper.TrackFX_GetParam(track, fx, param)
    return minimum + value * (maximum - minimum)
  end
  return value
end

local function project_info()
  local _, project_file = reaper.EnumProjects(-1)
  local signature = time_signature()
  local loop_start, loop_end = reaper.GetSet_LoopTimeRange2(0, false, true, 0, 0, false)
  local selection_start, selection_end = reaper.GetSet_LoopTimeRange2(0, false, false, 0, 0, false)
  local edit = reaper.GetCursorPosition()
  local play = reaper.GetPlayPosition()
  return {
    name = reaper.GetProjectName(0) or "",
    path = reaper.GetProjectPathEx(0) or "",
    file = project_file or "",
    length_seconds = reaper.GetProjectLength(0),
    bpm = signature.bpm,
    time_signature = { numerator = signature.numerator, denominator = signature.denominator },
    sample_rate = reaper.GetSetProjectInfo(0, "PROJECT_SRATE", 0, false),
    sample_rate_enforced = reaper.GetSetProjectInfo(0, "PROJECT_SRATE_USE", 0, false) ~= 0,
    track_count = reaper.CountTracks(0),
    dirty = reaper.GetSetProjectInfo(0, "DIRTY", 0, false) ~= 0,
    transport = play_state(),
    edit_cursor = cursor_info(edit),
    play_cursor = cursor_info(play),
    time_selection = { start = selection_start, ["end"] = selection_end },
    loop = { start = loop_start, ["end"] = loop_end },
    ["repeat"] = reaper.GetSetRepeat(-1) == 1,
  }
end

handlers["bridge.ping"] = function()
  return {
    protocol = PROTOCOL,
    reaper = reaper.GetAppVersion(),
    project = reaper.GetProjectName(0) or "",
  }
end

handlers["project.info"] = project_info

handlers["project.get_tempo"] = function()
  return { bpm = reaper.Master_GetTempo() }
end

handlers["project.set_tempo"] = function(params)
  local bpm = tonumber(params.bpm)
  if not bpm or bpm <= 0 or bpm > 960 then fail("bpm must be between 0 and 960", "invalid_argument") end
  return mutate("set tempo", function()
    reaper.SetCurrentBPM(0, bpm, false)
    reaper.UpdateTimeline()
    return { bpm = reaper.Master_GetTempo() }
  end)
end

handlers["project.get_time_signature"] = function()
  return time_signature()
end

handlers["project.set_time_signature"] = function(params)
  local numerator = tonumber(params.numerator)
  local denominator = tonumber(params.denominator)
  if not numerator or numerator < 1 or numerator > 32 then fail("numerator must be 1..32", "invalid_argument") end
  local allowed = { [1] = true, [2] = true, [4] = true, [8] = true, [16] = true, [32] = true, [64] = true }
  if not denominator or not allowed[math.floor(denominator)] then
    fail("denominator must be 1, 2, 4, 8, 16, 32, or 64", "invalid_argument")
  end
  local bpm = tonumber(params.bpm) or reaper.Master_GetTempo()
  return mutate("set time signature", function()
    local count = reaper.CountTempoTimeSigMarkers(0)
    local updated = false
    for index = 0, count - 1 do
      local ok, _, measure, beat = reaper.GetTempoTimeSigMarker(0, index)
      if ok and measure == 0 and beat == 0 then
        reaper.SetTempoTimeSigMarker(0, index, -1, 0, 0, bpm, math.floor(numerator), math.floor(denominator), false)
        updated = true
        break
      end
    end
    if not updated then
      reaper.SetTempoTimeSigMarker(0, -1, -1, 0, 0, bpm, math.floor(numerator), math.floor(denominator), false)
    end
    reaper.UpdateTimeline()
    return time_signature()
  end)
end

handlers["project.list_markers"] = function()
  local markers = json.array({})
  local index = 0
  while index < 10000 do
    local retval, is_region, position, region_end, name, marker_id, color = reaper.EnumProjectMarkers3(0, index)
    if not retval or retval == 0 then break end
    markers[#markers + 1] = {
      index = index,
      is_region = is_region and true or false,
      position = position,
      ["end"] = region_end,
      name = name or "",
      id = marker_id,
      color = color_string(color),
    }
    index = index + 1
  end
  return { markers = markers }
end

handlers["project.add_marker"] = function(params)
  local position = to_seconds(params.position, params.unit)
  return mutate("add marker", function()
    local id = reaper.AddProjectMarker2(0, false, position, 0, params.name or "", -1, native_color(params.color))
    if id < 0 then fail("could not add marker", "error") end
    return { id = id, position = position }
  end)
end

handlers["project.add_region"] = function(params)
  local start_pos = to_seconds(params.start, params.unit)
  local end_pos = to_seconds(params["end"], params.unit)
  if end_pos <= start_pos then fail("region end must be after start", "invalid_argument") end
  return mutate("add region", function()
    local id = reaper.AddProjectMarker2(0, true, start_pos, end_pos, params.name or "", -1, native_color(params.color))
    if id < 0 then fail("could not add region", "error") end
    return { id = id, start = start_pos, ["end"] = end_pos }
  end)
end

handlers["project.save"] = function()
  local _, project_file = reaper.EnumProjects(-1)
  if not project_file or project_file == "" then
    fail("This project has never been saved. Save it once in REAPER so it has a path.", "not_saved")
  end
  reaper.Main_SaveProject(0, false)
  return { saved = true, file = project_file }
end

local function transport_result()
  return { transport = play_state() }
end

handlers["transport.play"] = function()
  reaper.CSurf_OnPlay()
  return transport_result()
end

handlers["transport.stop"] = function()
  reaper.CSurf_OnStop()
  return transport_result()
end

handlers["transport.pause"] = function()
  reaper.CSurf_OnPause()
  return transport_result()
end

handlers["transport.record"] = function()
  reaper.CSurf_OnRecord()
  return transport_result()
end

handlers["transport.get"] = transport_result

handlers["transport.get_cursor"] = function()
  return cursor_info(reaper.GetCursorPosition())
end

handlers["transport.set_cursor"] = function(params)
  local seconds = to_seconds(params.position, params.unit)
  local move_view = params.move_view ~= false
  reaper.SetEditCurPos2(0, seconds, move_view, false)
  return cursor_info(reaper.GetCursorPosition())
end

handlers["transport.get_play_position"] = function()
  return cursor_info(reaper.GetPlayPosition())
end

handlers["transport.set_play_position"] = function(params)
  local seconds = to_seconds(params.position, params.unit)
  reaper.SetEditCurPos2(0, seconds, true, true)
  return cursor_info(reaper.GetPlayPosition())
end

handlers["transport.get_loop"] = function()
  local loop_start, loop_end = reaper.GetSet_LoopTimeRange2(0, false, true, 0, 0, false)
  local selection_start, selection_end = reaper.GetSet_LoopTimeRange2(0, false, false, 0, 0, false)
  return {
    time_selection = { start = selection_start, ["end"] = selection_end },
    loop = { start = loop_start, ["end"] = loop_end },
    ["repeat"] = reaper.GetSetRepeat(-1) == 1,
  }
end

handlers["transport.set_loop"] = function(params)
  local start_pos = to_seconds(params.start, params.unit)
  local end_pos = to_seconds(params["end"], params.unit)
  if end_pos <= start_pos then fail("loop end must be after start", "invalid_argument") end
  return mutate("set loop", function()
    reaper.GetSet_LoopTimeRange2(0, true, false, start_pos, end_pos, false)
    reaper.GetSet_LoopTimeRange2(0, true, true, start_pos, end_pos, false)
    if params["repeat"] ~= nil then
      reaper.GetSetRepeat(params["repeat"] and 1 or 0)
    end
    return handlers["transport.get_loop"]()
  end)
end

handlers["transport.set_repeat"] = function(params)
  reaper.GetSetRepeat(params.enabled and 1 or 0)
  return { ["repeat"] = reaper.GetSetRepeat(-1) == 1 }
end

handlers["tracks.list"] = function(params)
  local tracks = json.array({})
  if params.include_master ~= false then
    tracks[#tracks + 1] = track_summary(reaper.GetMasterTrack(0))
  end
  local count = reaper.CountTracks(0)
  for index = 0, count - 1 do
    tracks[#tracks + 1] = track_summary(reaper.GetTrack(0, index))
  end
  return { tracks = tracks }
end

handlers["tracks.create"] = function(params)
  return mutate("create track", function()
    local count = reaper.CountTracks(0)
    local index = params.index
    if index == nil then index = count else index = math.floor(tonumber(index) or -1) end
    if index < 0 or index > count then fail("track index is out of range", "invalid_argument") end
    reaper.InsertTrackAtIndex(index, true)
    reaper.TrackList_AdjustWindows(false)
    local track = reaper.GetTrack(0, index)
    if params.name and params.name ~= "" then
      reaper.GetSetMediaTrackInfo_String(track, "P_NAME", params.name, true)
    end
    return { track = track_summary(track) }
  end)
end

handlers["tracks.delete"] = function(params)
  local track = resolve_track(params.track)
  if is_master(track) then fail("the master track cannot be deleted", "invalid_argument") end
  return mutate("delete track", function()
    local summary = track_summary(track)
    reaper.DeleteTrack(track)
    return { deleted = summary }
  end)
end

handlers["tracks.rename"] = function(params)
  local track = resolve_track(params.track)
  return mutate("rename track", function()
    reaper.GetSetMediaTrackInfo_String(track, "P_NAME", params.name or "", true)
    return { track = track_summary(track) }
  end)
end

handlers["tracks.set_volume"] = function(params)
  local db = tonumber(params.volume_db)
  if not db then fail("volume_db is required", "invalid_argument") end
  local track = resolve_track(params.track)
  return mutate("set volume", function()
    reaper.SetMediaTrackInfo_Value(track, "D_VOL", db_to_linear(db))
    return { track = track_summary(track) }
  end)
end

handlers["tracks.set_pan"] = function(params)
  local pan = tonumber(params.pan)
  if not pan or pan < -1 or pan > 1 then fail("pan must be between -1 and 1", "invalid_argument") end
  local track = resolve_track(params.track)
  return mutate("set pan", function()
    reaper.SetMediaTrackInfo_Value(track, "D_PAN", pan)
    return { track = track_summary(track) }
  end)
end

local function set_flag(param_name, description, field_name)
  return function(params)
    local track = resolve_track(params.track)
    local enabled = params[field_name] and true or false
    return mutate(description, function()
      reaper.SetMediaTrackInfo_Value(track, param_name, enabled and 1 or 0)
      return { track = track_summary(track) }
    end)
  end
end

handlers["tracks.set_mute"] = set_flag("B_MUTE", "set mute", "mute")
handlers["tracks.set_solo"] = set_flag("I_SOLO", "set solo", "solo")
handlers["tracks.set_recarm"] = set_flag("I_RECARM", "set record arm", "armed")

handlers["tracks.set_color"] = function(params)
  local track = resolve_track(params.track)
  local color = native_color(params.color)
  if color == 0 then fail("color must be #RRGGBB", "invalid_argument") end
  return mutate("set track color", function()
    reaper.SetTrackColor(track, color)
    return { track = track_summary(track) }
  end)
end

handlers["tracks.create_folder"] = function(params)
  local child_count = math.floor(tonumber(params.child_count) or 1)
  if child_count < 1 or child_count > 128 then fail("child_count must be 1..128", "invalid_argument") end
  local sources = {}
  if type(params.route_from) == "table" then
    for index = 1, #params.route_from do
      sources[#sources + 1] = resolve_track(params.route_from[index])
    end
  end
  return mutate("create folder track", function()
    local count = reaper.CountTracks(0)
    local index = params.index
    if index == nil then index = count else index = math.floor(tonumber(index) or -1) end
    if index < 0 or index > count then fail("track index is out of range", "invalid_argument") end
    reaper.InsertTrackAtIndex(index, true)
    for child = 1, child_count do
      reaper.InsertTrackAtIndex(index + child, true)
    end
    reaper.TrackList_AdjustWindows(false)
    local parent = reaper.GetTrack(0, index)
    if params.name and params.name ~= "" then
      reaper.GetSetMediaTrackInfo_String(parent, "P_NAME", params.name, true)
    end
    reaper.SetMediaTrackInfo_Value(parent, "I_FOLDERDEPTH", 1)
    local last = reaper.GetTrack(0, index + child_count)
    reaper.SetMediaTrackInfo_Value(last, "I_FOLDERDEPTH", -1)
    local children = json.array({})
    for child = 1, child_count do
      children[#children + 1] = track_summary(reaper.GetTrack(0, index + child))
    end
    local sends = json.array({})
    for _, source in ipairs(sources) do
      if source ~= parent then
        local send_index = reaper.CreateTrackSend(source, parent)
        if send_index >= 0 then
          sends[#sends + 1] = send_entry(source, 0, send_index)
        end
      end
    end
    return { track = track_summary(parent), children = children, sends = sends }
  end)
end

handlers["routing.list"] = function(params)
  local track = resolve_track(params.track)
  return { sends = list_direction(track, 0), receives = list_direction(track, -1) }
end

handlers["routing.add_send"] = function(params)
  local source = resolve_track(params.source)
  local destination = resolve_track(params.destination)
  if source == destination then fail("source and destination are the same track", "invalid_argument") end
  return mutate("add send", function()
    local send_index = reaper.CreateTrackSend(source, destination)
    if send_index < 0 then fail("could not create the send", "error") end
    apply_send_options(source, send_index, params)
    return { send = send_entry(source, 0, send_index) }
  end)
end

handlers["routing.remove"] = function(params)
  local track = resolve_track(params.track)
  local direction = params.direction or "send"
  local category = direction == "receive" and -1 or 0
  if direction ~= "send" and direction ~= "receive" then
    fail("direction must be send or receive", "invalid_argument")
  end
  local send_index = math.floor(tonumber(params.send_index) or -1)
  if send_index < 0 then fail("send_index must be >= 0", "invalid_argument") end
  return mutate("remove send", function()
    local ok = reaper.RemoveTrackSend(track, category, send_index)
    if not ok then fail("that send or receive was not found", "not_found") end
    return { removed = true, direction = direction, send_index = send_index }
  end)
end

handlers["routing.add_sidechain"] = function(params)
  local source = resolve_track(params.source)
  local destination = resolve_track(params.destination)
  if source == destination then fail("source and destination are the same track", "invalid_argument") end
  local src_first, src_count = parse_channel_spec(params.source_channels or "1-2")
  if not src_first then fail(src_count, "invalid_argument") end
  local dst_first, dst_count = parse_channel_spec(params.destination_channels or "3-4")
  if not dst_first then fail(dst_count, "invalid_argument") end
  local mode = SEND_NAME_TO_MODE[params.mode or "post-fx"]
  if not mode then fail("unknown send mode", "invalid_argument") end
  return mutate("add sidechain", function()
    ensure_channel_count(destination, dst_first + dst_count - 1)
    local send_index = reaper.CreateTrackSend(source, destination)
    if send_index < 0 then fail("could not create the sidechain send", "error") end
    reaper.SetTrackSendInfo_Value(source, 0, send_index, "I_SRCCHAN", encode_srcchan(src_first, src_count))
    reaper.SetTrackSendInfo_Value(source, 0, send_index, "I_DSTCHAN", encode_dstchan(dst_first, dst_count))
    reaper.SetTrackSendInfo_Value(source, 0, send_index, "I_SENDMODE", mode)
    reaper.SetTrackSendInfo_Value(source, 0, send_index, "I_MIDIFLAGS", 31)
    reaper.SetTrackSendInfo_Value(source, 0, send_index, "D_VOL", db_to_linear(tonumber(params.volume_db) or 0))
    return { send = send_entry(source, 0, send_index), destination_channels = math.floor(reaper.GetMediaTrackInfo_Value(destination, "I_NCHAN")) }
  end)
end

local function item_summary(track, item)
  local position = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
  local length = reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
  local take = reaper.GetActiveTake(item)
  local name = ""
  if take then
    local _, take_name = reaper.GetSetMediaItemTakeInfo_String(take, "P_NAME", "", false)
    name = take_name or ""
  end
  return {
    track = track_index_of(track),
    index = item_index_on(track, item),
    guid = item_guid(item),
    name = name,
    position_seconds = position,
    length_seconds = length,
    start_beats = reaper.TimeMap2_timeToQN(0, position),
    end_beats = reaper.TimeMap2_timeToQN(0, position + length),
  }
end

handlers["midi.create_item"] = function(params)
  local track = resolve_track(params.track)
  if is_master(track) then fail("MIDI items cannot be created on the master track", "invalid_argument") end
  local unit = params.unit or "beats"
  local start_seconds, end_seconds
  if unit == "beats" then
    start_seconds = reaper.TimeMap2_QNToTime(0, tonumber(params.start) or 0)
    end_seconds = reaper.TimeMap2_QNToTime(0, tonumber(params["end"]) or 0)
  else
    start_seconds = tonumber(params.start)
    end_seconds = tonumber(params["end"])
  end
  if not start_seconds or not end_seconds or end_seconds <= start_seconds then
    fail("end must be after start", "invalid_argument")
  end
  return mutate("create MIDI item", function()
    local item = reaper.CreateNewMIDIItemInProj(track, start_seconds, end_seconds, false)
    if not item then fail("could not create a MIDI item", "error") end
    local take = reaper.GetActiveTake(item)
    if take and params.name and params.name ~= "" then
      reaper.GetSetMediaItemTakeInfo_String(take, "P_NAME", params.name, true)
    end
    reaper.UpdateItemInProject(item)
    return { item = item_summary(track, item) }
  end)
end

handlers["midi.get_notes"] = function(params)
  local track = resolve_track(params.track)
  local item = resolve_item(track, params.item)
  local take = midi_take(item)
  local _, count = reaper.MIDI_CountEvts(take)
  local notes = json.array({})
  local truncated = false
  local limit = math.min(count, 8000)
  for index = 0, limit - 1 do
    notes[#notes + 1] = note_table(take, index)
  end
  if count > limit then truncated = true end
  return { item = item_summary(track, item), notes = notes, note_count = count, truncated = truncated }
end

handlers["midi.insert_notes"] = function(params)
  local track = resolve_track(params.track)
  local item = resolve_item(track, params.item)
  local take = midi_take(item)
  local cleaned = clean_notes(take, params.notes, params.unit or "beats")
  return mutate("insert MIDI notes", function()
    insert_cleaned(take, cleaned)
    reaper.MarkTrackItemsDirty(track, item)
    reaper.UpdateItemInProject(item)
    local _, count = reaper.MIDI_CountEvts(take)
    return { inserted = #cleaned, note_count = count, item = item_summary(track, item) }
  end)
end

handlers["midi.replace_notes"] = function(params)
  local track = resolve_track(params.track)
  local item = resolve_item(track, params.item)
  local take = midi_take(item)
  local cleaned = clean_notes(take, params.notes, params.unit or "beats")
  return mutate("replace MIDI notes", function()
    delete_all_notes(take)
    insert_cleaned(take, cleaned)
    reaper.MarkTrackItemsDirty(track, item)
    reaper.UpdateItemInProject(item)
    return { note_count = #cleaned, item = item_summary(track, item) }
  end)
end

handlers["midi.clear_notes"] = function(params)
  local track = resolve_track(params.track)
  local item = resolve_item(track, params.item)
  local take = midi_take(item)
  return mutate("clear MIDI notes", function()
    local _, before = reaper.MIDI_CountEvts(take)
    delete_all_notes(take)
    reaper.MIDI_Sort(take)
    reaper.MarkTrackItemsDirty(track, item)
    reaper.UpdateItemInProject(item)
    return { removed = before, item = item_summary(track, item) }
  end)
end

handlers["midi.quantize"] = function(params)
  local track = resolve_track(params.track)
  local item = resolve_item(track, params.item)
  local take = midi_take(item)
  local grid = tonumber(params.grid) or 0.25
  local strength = tonumber(params.strength)
  if strength == nil then strength = 1 end
  if grid <= 0 then fail("grid must be greater than 0", "invalid_argument") end
  if strength < 0 or strength > 1 then fail("strength must be between 0 and 1", "invalid_argument") end
  return mutate("quantize MIDI", function()
    local _, count = reaper.MIDI_CountEvts(take)
    reaper.MIDI_DisableSort(take)
    for index = 0, count - 1 do
      local ok, selected, muted, start_ppq, end_ppq, channel, pitch, velocity = reaper.MIDI_GetNote(take, index)
      if ok then
        local start_qn = reaper.MIDI_GetProjQNFromPPQPos(take, start_ppq)
        local snapped = start_qn + (snap_qn(start_qn, grid) - start_qn) * strength
        local new_start = reaper.MIDI_GetPPQPosFromProjQN(take, snapped)
        local new_end = new_start + (end_ppq - start_ppq)
        if params.quantize_ends then
          local end_qn = reaper.MIDI_GetProjQNFromPPQPos(take, end_ppq)
          local snapped_end = end_qn + (snap_qn(end_qn, grid) - end_qn) * strength
          new_end = reaper.MIDI_GetPPQPosFromProjQN(take, snapped_end)
          if new_end <= new_start then new_end = new_start + 1 end
        end
        reaper.MIDI_SetNote(take, index, selected, muted, new_start, new_end, channel, pitch, velocity, true)
      end
    end
    reaper.MIDI_Sort(take)
    reaper.MarkTrackItemsDirty(track, item)
    reaper.UpdateItemInProject(item)
    return { quantized = count, grid = grid, strength = strength }
  end)
end

local function add_fx_by_name(track, name)
  local index = reaper.TrackFX_AddByName(track, name, false, -1)
  if index >= 0 then return index end
  if not tostring(name):find(":", 1, true) then
    local prefixes = { "VST3i: ", "VST3: ", "VSTi: ", "VST: ", "AU: ", "CLAP: ", "JS: ", "DX: " }
    for _, prefix in ipairs(prefixes) do
      index = reaper.TrackFX_AddByName(track, prefix .. name, false, -1)
      if index >= 0 then return index end
    end
  end
  return -1
end

local function fx_entry(track, index)
  local _, name = reaper.TrackFX_GetFXName(track, index)
  local _, preset = reaper.TrackFX_GetPreset(track, index)
  local preset_index, preset_count = reaper.TrackFX_GetPresetIndex(track, index)
  return {
    index = index,
    name = name or "",
    enabled = reaper.TrackFX_GetEnabled(track, index) and true or false,
    preset = preset or "",
    preset_index = preset_index,
    preset_count = preset_count,
  }
end

handlers["fx.list"] = function(params)
  local track = resolve_track(params.track)
  local effects = json.array({})
  local count = reaper.TrackFX_GetCount(track)
  for index = 0, count - 1 do
    effects[#effects + 1] = fx_entry(track, index)
  end
  return { fx = effects }
end

handlers["fx.add"] = function(params)
  local track = resolve_track(params.track)
  local name = params.name
  if type(name) ~= "string" or name == "" then fail("fx name is required", "invalid_argument") end
  return mutate("add fx", function()
    local index = add_fx_by_name(track, name)
    if index < 0 then
      fail("REAPER could not find an FX named '" .. name .. "'. Call search_installed_fx and pass the full name.", "not_found")
    end
    local entry = fx_entry(track, index)
    entry.added = true
    return entry
  end)
end

handlers["fx.remove"] = function(params)
  local track = resolve_track(params.track)
  local fx = require_fx(track, params.fx)
  return mutate("remove fx", function()
    local entry = fx_entry(track, fx)
    if not reaper.TrackFX_Delete(track, fx) then fail("could not remove that FX", "error") end
    entry.removed = true
    return entry
  end)
end

handlers["fx.set_enabled"] = function(params)
  local track = resolve_track(params.track)
  local fx = require_fx(track, params.fx)
  return mutate("set fx bypass", function()
    reaper.TrackFX_SetEnabled(track, fx, params.enabled and true or false)
    return fx_entry(track, fx)
  end)
end

handlers["fx.list_params"] = function(params)
  local track = resolve_track(params.track)
  local fx = require_fx(track, params.fx)
  local total = reaper.TrackFX_GetNumParams(track, fx)
  local offset = math.floor(tonumber(params.offset) or 0)
  local limit = math.floor(tonumber(params.limit) or 100)
  if offset < 0 then offset = 0 end
  if limit < 1 then limit = 1 end
  if limit > 400 then limit = 400 end
  local list = json.array({})
  local last = math.min(total, offset + limit) - 1
  for index = offset, last do
    list[#list + 1] = param_info(track, fx, index)
  end
  return { fx = fx, count = total, offset = offset, params = list }
end

handlers["fx.search_params"] = function(params)
  local track = resolve_track(params.track)
  local fx = require_fx(track, params.fx)
  local query = params.query
  if type(query) ~= "string" or query == "" then fail("query is required", "invalid_argument") end
  local needle = query:lower()
  local limit = math.floor(tonumber(params.limit) or 50)
  if limit < 1 then limit = 1 end
  if limit > 200 then limit = 200 end
  local total = reaper.TrackFX_GetNumParams(track, fx)
  local matches = json.array({})
  for index = 0, total - 1 do
    local _, name = reaper.TrackFX_GetParamName(track, fx, index)
    if name and name:lower():find(needle, 1, true) then
      matches[#matches + 1] = param_info(track, fx, index)
      if #matches >= limit then break end
    end
  end
  return { fx = fx, query = query, count = total, matches = matches }
end

handlers["fx.get_param"] = function(params)
  local track = resolve_track(params.track)
  local fx = require_fx(track, params.fx)
  local param = math.floor(tonumber(params.param) or -1)
  if param < 0 or param >= reaper.TrackFX_GetNumParams(track, fx) then
    fail("param was not found", "not_found")
  end
  return param_info(track, fx, param)
end

handlers["fx.set_param"] = function(params)
  local track = resolve_track(params.track)
  local fx = require_fx(track, params.fx)
  local param = math.floor(tonumber(params.param) or -1)
  if param < 0 or param >= reaper.TrackFX_GetNumParams(track, fx) then
    fail("param was not found", "not_found")
  end
  return mutate("set fx parameter", function()
    local ok
    if params.normalized ~= nil then
      local normalized = tonumber(params.normalized)
      if not normalized or normalized < 0 or normalized > 1 then
        fail("normalized must be between 0 and 1", "invalid_argument")
      end
      ok = reaper.TrackFX_SetParamNormalized(track, fx, param, normalized)
    elseif params.raw ~= nil then
      ok = reaper.TrackFX_SetParam(track, fx, param, tonumber(params.raw) or 0)
    else
      fail("pass normalized or raw", "invalid_argument")
    end
    if not ok then fail("REAPER rejected that parameter value", "error") end
    return param_info(track, fx, param)
  end)
end

handlers["fx.get_preset"] = function(params)
  local track = resolve_track(params.track)
  local fx = require_fx(track, params.fx)
  local _, name = reaper.TrackFX_GetPreset(track, fx)
  local index, count = reaper.TrackFX_GetPresetIndex(track, fx)
  return { name = name or "", index = index, count = count }
end

handlers["fx.set_preset"] = function(params)
  local track = resolve_track(params.track)
  local fx = require_fx(track, params.fx)
  return mutate("set fx preset", function()
    local ok
    if params.name ~= nil then
      ok = reaper.TrackFX_SetPreset(track, fx, params.name)
    elseif params.index ~= nil then
      ok = reaper.TrackFX_SetPresetByIndex(track, fx, math.floor(tonumber(params.index) or -1))
    else
      fail("pass a preset name or index", "invalid_argument")
    end
    if not ok then fail("REAPER could not load that preset", "not_found") end
    return handlers["fx.get_preset"]({ track = params.track, fx = fx })
  end)
end

local function points_in_range(envelope, track, target, fx, param, start_seconds, end_seconds)
  local points = json.array({})
  local count = reaper.CountEnvelopePoints(envelope)
  local limited = math.min(count, MAX_POINTS)
  for index = 0, limited - 1 do
    local ok, time, value, shape, tension, selected = reaper.GetEnvelopePoint(envelope, index)
    if ok and (not start_seconds or time >= start_seconds) and (not end_seconds or time <= end_seconds) then
      points[#points + 1] = {
        index = index,
        time = time,
        value = point_from_stored(track, target, fx, param, value),
        shape = shape,
        tension = tension,
        selected = selected and true or false,
      }
    end
  end
  return points, count
end

handlers["envelope.get"] = function(params)
  local track = resolve_track(params.track)
  local envelope, target, fx, param = envelope_for(track, params, false)
  if not envelope then return { points = json.array({}), count = 0, exists = false } end
  local start_seconds = params.start ~= nil and to_seconds(params.start, params.unit) or nil
  local end_seconds = params["end"] ~= nil and to_seconds(params["end"], params.unit) or nil
  local points, count = points_in_range(envelope, track, target, fx, param, start_seconds, end_seconds)
  return { exists = true, target = target, count = count, points = points }
end

handlers["envelope.add"] = function(params)
  local track = resolve_track(params.track)
  if type(params.points) ~= "table" or #params.points == 0 then
    fail("points must contain at least one point", "invalid_argument")
  end
  if #params.points > MAX_POINTS then fail("too many envelope points", "invalid_argument") end
  return mutate("add envelope points", function()
    local envelope, target, fx, param = envelope_for(track, params, true)
    for index = 1, #params.points do
      local point = params.points[index]
      local time = to_seconds(point.time, params.unit)
      local value = tonumber(point.value)
      if not value then fail("envelope point value is required", "invalid_argument") end
      local shape = math.floor(tonumber(point.shape) or 0)
      local stored = point_to_stored(track, target, fx, param, value, envelope)
      reaper.InsertEnvelopePoint(envelope, time, stored, shape, 0, false, true)
    end
    reaper.Envelope_SortPoints(envelope)
    local points, count = points_in_range(envelope, track, target, fx, param, nil, nil)
    return { added = #params.points, count = count, points = points }
  end)
end

handlers["envelope.clear"] = function(params)
  local track = resolve_track(params.track)
  local envelope, target = envelope_for(track, params, false)
  if not envelope then return { cleared = false, exists = false, target = target } end
  local start_seconds = params.start ~= nil and to_seconds(params.start, params.unit) or -math.huge
  local end_seconds = params["end"] ~= nil and to_seconds(params["end"], params.unit) or math.huge
  return mutate("clear envelope", function()
    reaper.DeleteEnvelopePointRange(envelope, start_seconds, end_seconds)
    reaper.Envelope_SortPoints(envelope)
    return { cleared = true, target = target, remaining = reaper.CountEnvelopePoints(envelope) }
  end)
end

local RENDER_FORMATS = { wav = "evaw", aiff = "ffia", flac = "calf", mp3 = "l3pm" }
local RENDER_EXTENSIONS = { wav = "wav", aiff = "aiff", flac = "flac", mp3 = "mp3" }
local RENDER_BOUNDS = { project = 1, time_selection = 2, custom = 0 }

handlers["render.apply"] = function(params)
  local bounds = params.bounds or "project"
  local flag = RENDER_BOUNDS[bounds]
  if flag == nil then fail("bounds must be project, time_selection, or custom", "invalid_argument") end
  local fmt = params.file_format or "wav"
  if fmt ~= "keep" and not RENDER_FORMATS[fmt] then
    fail("file_format must be wav, aiff, flac, mp3, or keep", "invalid_argument")
  end
  if bounds == "time_selection" and params.start ~= nil and params["end"] ~= nil then
    reaper.GetSet_LoopTimeRange2(0, true, false, tonumber(params.start), tonumber(params["end"]), false)
  end
  if bounds == "custom" then
    if params.start == nil or params["end"] == nil then
      fail("custom bounds need start and end", "invalid_argument")
    end
    reaper.GetSetProjectInfo(0, "RENDER_STARTPOS", tonumber(params.start), true)
    reaper.GetSetProjectInfo(0, "RENDER_ENDPOS", tonumber(params["end"]), true)
  end
  reaper.GetSetProjectInfo(0, "RENDER_SETTINGS", 0, true)
  reaper.GetSetProjectInfo(0, "RENDER_BOUNDSFLAG", flag, true)
  reaper.GetSetProjectInfo(0, "RENDER_CHANNELS", math.floor(tonumber(params.channels) or 2), true)
  reaper.GetSetProjectInfo(0, "RENDER_SRATE", math.floor(tonumber(params.sample_rate) or 0), true)
  local tail = math.floor(tonumber(params.tail_ms) or 0)
  local tail_flag = 0
  if tail > 0 then
    if flag == 0 then tail_flag = 1
    elseif flag == 1 then tail_flag = 2
    elseif flag == 2 then tail_flag = 4
    end
  end
  reaper.GetSetProjectInfo(0, "RENDER_TAILMS", tail, true)
  reaper.GetSetProjectInfo(0, "RENDER_TAILFLAG", tail_flag, true)
  reaper.GetSetProjectInfo(0, "RENDER_ADDTOPROJ", params.add_to_project and 1 or 0, true)
  if fmt ~= "keep" then
    reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT", RENDER_FORMATS[fmt], true)
    reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT2", "", true)
  end
  if type(params.directory) == "string" and params.directory ~= "" then
    reaper.GetSetProjectInfo_String(0, "RENDER_FILE", params.directory, true)
  end
  if type(params.file_name) == "string" and params.file_name ~= "" then
    reaper.GetSetProjectInfo_String(0, "RENDER_PATTERN", params.file_name, true)
  end
  if params.overwrite and RENDER_EXTENSIONS[fmt] and type(params.directory) == "string" and type(params.file_name) == "string" then
    if not params.file_name:find("[%[%]%*%?%$]") then
      local directory = params.directory
      local last = directory:sub(-1)
      if last ~= "/" and last ~= "\\" then directory = directory .. SEP end
      os.remove(directory .. params.file_name .. "." .. RENDER_EXTENSIONS[fmt])
    end
  end
  if params.trigger then
    reaper.Main_OnCommand(RENDER_ACTION, 0)
  end
  local _, targets = reaper.GetSetProjectInfo_String(0, "RENDER_TARGETS", "", false)
  local _, stats = reaper.GetSetProjectInfo_String(0, "RENDER_STATS", "", false)
  return {
    triggered = params.trigger and true or false,
    bounds = bounds,
    file_format = fmt,
    targets = targets or "",
    stats = stats or "",
  }
end

handlers["lua.eval"] = function(params)
  local grant_text = read_file(join(bridge_dir, "eval_grant.json"))
  local grant
  if grant_text then
    local ok, decoded = pcall(json.decode, grant_text)
    if ok then grant = decoded end
  end
  if not grant_accepts(grant, params.nonce) then
    fail("eval is disabled", "eval_disabled")
  end
  local code = params.code
  if type(code) ~= "string" or code == "" then fail("code is empty", "invalid_argument") end
  if #code > 100000 then fail("code is too long", "invalid_argument") end
  local chunk, load_err = load(code, "reaper-grok-mcp", "t")
  if not chunk then fail(tostring(load_err), "syntax_error") end
  local packed = { pcall(chunk) }
  if not packed[1] then fail(tostring(packed[2]), "runtime_error") end
  local values = json.array({})
  for index = 2, #packed do
    local value = packed[index]
    local kind = type(value)
    if kind == "table" or kind == "string" or kind == "number" or kind == "boolean" or value == nil then
      values[#values + 1] = value == nil and NULL or value
    else
      values[#values + 1] = tostring(value)
    end
  end
  return { values = values }
end

local function list_filenames(directory)
  reaper.EnumerateFiles(directory, -1)
  local names = {}
  local index = 0
  while index < 5000 do
    local name = reaper.EnumerateFiles(directory, index)
    if not name or name == "" then break end
    names[#names + 1] = name
    index = index + 1
  end
  table.sort(names)
  return names
end

local function reply(id, request_path, body)
  body.protocol = PROTOCOL
  body.id = id
  body.ts = os.time()
  local ok, encoded = pcall(json.encode, body)
  if not ok then
    encoded = json.encode({
      protocol = PROTOCOL,
      id = id,
      ts = os.time(),
      ok = false,
      error = { code = "encode", message = "could not encode the response" },
    })
  end
  atomic_write(join(bridge_dir, "responses", id .. ".json"), encoded)
  os.remove(request_path)
end

local function handle_file(id, path)
  local text = read_file(path)
  if not text then return end
  local decoded_ok, request = pcall(json.decode, text)
  if not decoded_ok or type(request) ~= "table" then
    reply(id, path, { ok = false, error = { code = "bad_request", message = "request is not valid JSON" } })
    return
  end
  if request.protocol ~= nil and request.protocol ~= PROTOCOL then
    reply(id, path, { ok = false, error = { code = "bad_protocol", message = "unsupported protocol" } })
    return
  end
  local handler = handlers[request.method]
  if not handler then
    reply(id, path, {
      ok = false,
      error = { code = "unknown_method", message = "Unknown method: " .. tostring(request.method) },
    })
    return
  end
  local params = type(request.params) == "table" and request.params or {}
  local ran, result = pcall(handler, params)
  if not ran then
    local message, code
    if type(result) == "table" and result.message then
      message = tostring(result.message)
      code = result.code or "error"
    else
      message = tostring(result)
      code = "internal"
    end
    reply(id, path, { ok = false, error = { code = code, message = message } })
    return
  end
  reply(id, path, { ok = true, result = result })
end

local function cleanup(now)
  for _, folder in ipairs({ "requests", "responses" }) do
    local directory = join(bridge_dir, folder)
    for _, name in ipairs(list_filenames(directory)) do
      local path = join(directory, name)
      if name:sub(-4) == ".tmp" then
        os.remove(path)
      else
        local text = read_file(path)
        if not text then
          -- already gone
        else
          local ok, data = pcall(json.decode, text)
          local stamp = ok and type(data) == "table" and tonumber(data.ts) or nil
          if not ok or (stamp and now - stamp > CLEANUP_AGE) then
            os.remove(path)
          end
        end
      end
    end
  end
end

local last_heartbeat = 0

local function tick()
  local now = os.time()
  if now ~= last_heartbeat then
    last_heartbeat = now
    local payload = {
      protocol = PROTOCOL,
      status = "running",
      ts = now,
      reaper = reaper.GetAppVersion(),
      project = reaper.GetProjectName(0) or "",
    }
    atomic_write(join(bridge_dir, "heartbeat.json"), json.encode(payload))
    cleanup(now)
  end
  local handled = 0
  for _, name in ipairs(list_filenames(join(bridge_dir, "requests"))) do
    if handled >= MAX_REQUESTS_PER_TICK then break end
    local id = name:match("^(%x+)%.json$")
    if id then
      handle_file(id, join(bridge_dir, "requests", name))
      handled = handled + 1
    end
  end
end

local function resolve_bridge_directory()
  local pointer = join(reaper.GetResourcePath(), "Scripts", "reaper_grok_mcp", "bridge_dir.txt")
  if reaper.file_exists(pointer) then
    local text = read_file(pointer)
    if text then
      text = trim(text)
      if text ~= "" then return text end
    end
  end
  return join(reaper.GetResourcePath(), "reaper_grok_mcp")
end

local function shutdown()
  if _G.REAPER_GROK_MCP_STOPPED_WRITE then return end
  _G.REAPER_GROK_MCP_STOPPED_WRITE = true
  _G.REAPER_GROK_MCP_RUNNING = false
  pcall(function()
    atomic_write(join(bridge_dir, "heartbeat.json"), json.encode({
      protocol = PROTOCOL,
      status = "stopped",
      ts = os.time(),
      reaper = reaper.GetAppVersion(),
    }))
  end)
end

local function loop()
  if (not _G.REAPER_GROK_MCP_RUNNING) or _G.REAPER_GROK_MCP_STOP then
    shutdown()
    return
  end
  local ok, err = pcall(tick)
  if not ok then
    local message = type(err) == "table" and err.message or tostring(err)
    reaper.ShowConsoleMsg("reaper-grok-mcp bridge error: " .. tostring(message) .. "\n")
  end
  reaper.defer(loop)
end

local function start_bridge()
  if _G.REAPER_GROK_MCP_RUNNING then
    _G.REAPER_GROK_MCP_STOP = true
    reaper.ShowConsoleMsg("reaper-grok-mcp bridge: stopping\n")
    return
  end
  _G.REAPER_GROK_MCP_RUNNING = true
  _G.REAPER_GROK_MCP_STOP = false
  _G.REAPER_GROK_MCP_STOPPED_WRITE = false
  bridge_dir = resolve_bridge_directory()
  reaper.RecursiveCreateDirectory(bridge_dir, 0)
  reaper.RecursiveCreateDirectory(join(bridge_dir, "requests"), 0)
  reaper.RecursiveCreateDirectory(join(bridge_dir, "responses"), 0)
  reaper.atexit(shutdown)
  reaper.ShowConsoleMsg("reaper-grok-mcp bridge running\n")
  reaper.defer(loop)
end

local function self_test()
  local failed = 0
  local function check(name, condition)
    if condition then return end
    failed = failed + 1
    io.stderr:write("FAIL " .. name .. "\n")
  end

  local sample = {
    name = "café",
    count = 2,
    gain = 0.5,
    on = true,
    off = false,
    child = { a = 1 },
    items = json.array({ 1, "x", false, json.array({}) }),
  }
  local encoded = json.encode(sample)
  local decoded = json.decode(encoded)
  check("roundtrip name", decoded.name == "café")
  check("roundtrip int", decoded.count == 2)
  check("roundtrip float", math.abs(decoded.gain - 0.5) < 1e-9)
  check("roundtrip true", decoded.on == true)
  check("roundtrip false", decoded.off == false)
  check("roundtrip nested", decoded.child.a == 1)
  check("roundtrip array", is_array(decoded.items) and decoded.items[2] == "x" and decoded.items[3] == false)
  check("empty array", json.encode(json.array({})) == "[]")
  check("empty object", json.encode({}) == "{}")
  check("unicode escape", json.decode('"caf\\u00e9"') == "café")
  check("quote escape", json.decode('"a\\"b"') == 'a"b')
  check("newline escape", json.decode('"a\\nb"') == "a\nb")
  check("null object", json.decode('{"a":null,"b":1}').b == 1 and json.decode('{"a":null,"b":1}').a == nil)
  check("null literal", json.decode("null") == NULL)
  check("malformed", not pcall(json.decode, "{"))
  check("trailing", not pcall(json.decode, '{"a":1} trailing'))
  check("zero db", math.abs(db_to_linear(0) - 1) < 1e-12)
  check("minus six db", math.abs(linear_to_db(0.5) + 6.020599913279624) < 1e-6)
  check("src stereo", encode_srcchan(1, 2) == 0)
  check("dst 3-4", encode_dstchan(3, 2) == 2)
  check("src mono", encode_srcchan(1, 1) == 1024)
  local first, count = parse_channel_spec("3-4")
  check("parse channels", first == 3 and count == 2)
  local decoded_src = decode_srcchan(0)
  check("decode src", decoded_src.start == 1 and decoded_src.count == 2)
  local red, green, blue = parse_color("#FF8000")
  check("color", red == 255 and green == 128 and blue == 0)
  check("bad color", parse_color("nope") == nil)
  check("grant missing", not grant_accepts(nil, "x"))
  check("grant mismatch", not grant_accepts({ nonce = "a" }, "b"))
  check("grant match", grant_accepts({ nonce = "secret" }, "secret"))
  check("bool encode", json.encode({ ok = false }):find("false", 1, true) ~= nil)
  check("join four", join("a", "b", "c", "d") == ("a" .. SEP .. "b" .. SEP .. "c" .. SEP .. "d"))
  check("join two", join("a", "b") == ("a" .. SEP .. "b"))
  check("join one", join("only") == "only")
  check("join skip empty", join("a", "", nil, "b", "c") == ("a" .. SEP .. "b" .. SEP .. "c"))
  check("join keep slash", join("a/", "b", "c") == ("a/b" .. SEP .. "c"))
  check("join no double sep", join("a/", "/b", "c") == ("a/b" .. SEP .. "c"))
  check(
    "join windows tail",
    join("C:\\REAPER\\", "Scripts", "reaper_grok_mcp", "bridge_dir.txt")
      == ("C:\\REAPER\\Scripts" .. SEP .. "reaper_grok_mcp" .. SEP .. "bridge_dir.txt")
  )

  -- Same path shape tick() and reply() use. A 2-arg join drops the filename,
  -- read_file returns nil, and handle_file returns without a response.
  local scratch = os.tmpname()
  os.remove(scratch)
  local function make_dir(path)
    return os.execute('mkdir "' .. path .. '"') == true
  end
  local requests_dir = join(scratch, "requests")
  local responses_dir = join(scratch, "responses")
  local dirs_ok = make_dir(scratch) and make_dir(requests_dir) and make_dir(responses_dir)
  check("ipc temp dirs", dirs_ok)
  if dirs_ok then
    local previous_handler = handlers["test.echo"]
    handlers["test.echo"] = function(params)
      return { echoed = params.value }
    end
    local request_id = "ab12cd34"
    local filename = request_id .. ".json"
    local request_path = join(scratch, "requests", filename)
    local response_path = join(scratch, "responses", filename)
    check("request path keeps filename", request_path:sub(-#filename) == filename)
    check("response path keeps filename", response_path:sub(-#filename) == filename)
    local previous_dir = bridge_dir
    bridge_dir = scratch
    atomic_write(request_path, json.encode({
      protocol = PROTOCOL,
      id = request_id,
      method = "test.echo",
      params = { value = "join-ok" },
      ts = os.time(),
    }))
    handle_file(request_id, request_path)
    bridge_dir = previous_dir
    handlers["test.echo"] = previous_handler
    local response_text = read_file(response_path)
    check("handle_file wrote the response", response_text ~= nil)
    if response_text then
      local decoded_ok, response = pcall(json.decode, response_text)
      check("response json", decoded_ok and type(response) == "table")
      if decoded_ok and type(response) == "table" then
        check("response ok", response.ok == true and response.id == request_id)
        check("response echo", type(response.result) == "table" and response.result.echoed == "join-ok")
      end
    end
    check("request consumed", read_file(request_path) == nil)
    os.remove(request_path)
    os.remove(response_path)
    os.remove(request_path .. ".tmp")
    os.remove(response_path .. ".tmp")
    os.execute('rmdir "' .. requests_dir .. '"')
    os.execute('rmdir "' .. responses_dir .. '"')
    os.execute('rmdir "' .. scratch .. '"')
  end

  if failed > 0 then
    io.stderr:write(failed .. " lua self-test(s) failed\n")
    os.exit(1)
  end
  io.stdout:write("reaper-grok-mcp lua self-test ok\n")
  os.exit(0)
end

if reaper then
  start_bridge()
elseif arg and arg[1] == "--self-test" then
  self_test()
else
  io.stderr:write("reaper_bridge.lua runs inside REAPER. Pass --self-test to check the JSON codec.\n")
  os.exit(1)
end
