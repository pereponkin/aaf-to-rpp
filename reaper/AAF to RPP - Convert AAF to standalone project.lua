--[[
  ReaScript Name: AAF to RPP - Convert AAF to standalone project
  Author: nepo4 + OpenAI Codex
  Version: 0.2.1
  About:
    Converts a linked-audio AAF into a standalone REAPER RPP project using
    the bundled Python converter, then opens the generated project.
    An AAF holding several top-level compositions asks which one to take;
    the default converts all of them into one project, grouped in folders.
]]

local SCRIPT_NAME = "AAF to RPP"
local PYTHON_COMMAND = "py -3.8 -X utf8"
local TIMEOUT_MS = 120000

local function show_error(message)
  reaper.ShowMessageBox(message, SCRIPT_NAME, 0)
end

local function get_script_dir()
  local info = debug.getinfo(1, "S")
  local source = info and info.source or ""
  local path = source:match("^@(.+)$") or source
  return path:match("^(.*)[/\\]") or "."
end

local function join_path(a, b)
  local sep = package.config:sub(1, 1)
  if a:sub(-1) == "/" or a:sub(-1) == "\\" then
    return a .. b
  end
  return a .. sep .. b
end

local function file_exists(path)
  local file = io.open(path, "rb")
  if file then
    file:close()
    return true
  end
  return false
end

local function quote_arg(value)
  local text = tostring(value)
  return '"' .. text:gsub('"', '\\"') .. '"'
end

local function parse_output_value(output, key)
  return output:match(key .. "=([^\r\n]+)")
end

local function find_converter()
  local script_dir = get_script_dir()
  local project_dir = script_dir:match("^(.*)[/\\]reaper$") or script_dir
  local converter = join_path(project_dir, "aaf_to_rpp.py")

  if not file_exists(converter) then
    return nil, "Converter was not found:\n" .. converter
  end
  return converter
end

local function list_compositions(converter, aaf_path)
  local command = PYTHON_COMMAND .. " " .. quote_arg(converter)
    .. " --input " .. quote_arg(aaf_path) .. " --list-compositions"
  local output = reaper.ExecProcess(command, TIMEOUT_MS)
  if not output or output == "" then
    return nil, "Converter produced no output.\n\nCommand:\n" .. command
  end

  local exit_code = tonumber(output:match("^%s*(-?%d+)"))
  if exit_code and exit_code ~= 0 then
    return nil, "Could not read the AAF's compositions.\n\n" .. output
  end

  local names = {}
  for index, name in output:gmatch("composition=(%d+)\t([^\r\n]+)") do
    names[tonumber(index)] = name
  end
  return names
end

local function trim(value)
  return (value or ""):match("^%s*(.-)%s*$")
end

-- Asks for the composition and the media folder in one prompt.
-- Returns composition, media_root - or nil when the user cancels.
local function ask_options(names, aaf_path)
  local ask_composition = #names > 1
  if ask_composition then
    local listing = {}
    for index, name in ipairs(names) do
      listing[#listing + 1] = string.format("  %d = %s", index, name)
    end
    reaper.ShowConsoleMsg(SCRIPT_NAME .. ": this AAF holds " .. #names .. " compositions\n"
      .. table.concat(listing, "\n") .. "\n  0 = all of them (default)\n")
  end

  local captions = {}
  local defaults = {}
  if ask_composition then
    captions[#captions + 1] = "Composition (0 = all)"
    defaults[#defaults + 1] = "0"
  end
  captions[#captions + 1] = "Media folder (blank = skip)"
  defaults[#defaults + 1] = aaf_path:match("^(.*)[/\\]") or ""

  local ok, csv = reaper.GetUserInputs(
    SCRIPT_NAME, #captions,
    table.concat(captions, ",") .. ",extrawidth=260",
    table.concat(defaults, ",")
  )
  if not ok then
    return nil
  end

  -- The media folder is the last field and may itself contain commas, so take
  -- the leading fields off one at a time and keep the remainder whole.
  local composition = "all"
  local rest = csv
  if ask_composition then
    local head, tail = csv:match("^([^,]*),(.*)$")
    composition = trim(head or csv)
    rest = tail or ""
    if composition == "" or composition == "0" then
      composition = "all"
    end
  end

  return composition, trim(rest)
end

local function convert(converter, aaf_path, composition, media_root)
  local command = PYTHON_COMMAND .. " " .. quote_arg(converter)
    .. " --input " .. quote_arg(aaf_path)
    .. " --composition " .. quote_arg(composition)
  if media_root and media_root ~= "" then
    command = command .. " --media-root " .. quote_arg(media_root)
  end

  local map = aaf_path:gsub("%.[Aa][Aa][Ff]$", "") .. ".channels.json"
  if file_exists(map) then
    command = command .. " --channel-map " .. quote_arg(map)
  end

  local output = reaper.ExecProcess(command, TIMEOUT_MS)
  if not output or output == "" then
    return nil, "Converter produced no output.\n\nCommand:\n" .. command
  end

  local exit_code = tonumber(output:match("^%s*(-?%d+)"))
  if exit_code and exit_code ~= 0 then
    return nil, "AAF conversion failed.\n\n" .. output
  end

  local rpp_path = parse_output_value(output, "output_rpp")
  if not rpp_path or rpp_path == "" then
    return nil, "Converter did not report an output RPP path.\n\n" .. output
  end
  if not file_exists(rpp_path) then
    return nil, "Converter reported an RPP path, but the file was not found:\n" .. rpp_path .. "\n\n" .. output
  end

  return rpp_path, nil, output
end

local function main()
  if not reaper.ExecProcess then
    show_error("This script needs reaper.ExecProcess, which is not available in this REAPER build.")
    return
  end

  local ok, aaf_path = reaper.GetUserFileNameForRead("", "Choose AAF to convert", ".aaf")
  if not ok or not aaf_path or aaf_path == "" then
    return
  end

  local converter, converter_err = find_converter()
  if not converter then
    show_error(converter_err)
    return
  end

  local names, list_err = list_compositions(converter, aaf_path)
  if not names then
    show_error(list_err)
    return
  end

  local composition, media_root = ask_options(names, aaf_path)
  if not composition then
    return
  end

  local rpp_path, err, output = convert(converter, aaf_path, composition, media_root)
  if not rpp_path then
    show_error(err)
    return
  end

  reaper.ShowConsoleMsg(SCRIPT_NAME .. ": converted AAF\n")
  reaper.ShowConsoleMsg(output .. "\n")
  reaper.Main_openProject(rpp_path)
end

main()
