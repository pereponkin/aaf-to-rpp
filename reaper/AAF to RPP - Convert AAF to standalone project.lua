--[[
  ReaScript Name: AAF to RPP - Convert AAF to standalone project
  Author: pereponkin and contributors
  Version: 0.7.0
  About:
    Converts a linked-audio AAF into a standalone REAPER RPP project using
    the bundled Python converter, then opens the generated project.
    An AAF holding several top-level compositions asks which one to take.
    Converting all compositions is available as an explicit choice.
]]

local SCRIPT_NAME = "AAF в RPP"
local IS_WINDOWS = package.config:sub(1, 1) == "\\"
local SUPPORTED_PYTHON_COMMANDS = IS_WINDOWS and {
    "py -3.12 -X utf8",
    "py -3.11 -X utf8",
    "py -3.10 -X utf8",
    "py -3.9 -X utf8",
    "py -3.8 -X utf8",
  } or {
    "python3.12 -X utf8",
    "python3.11 -X utf8",
    "python3.10 -X utf8",
    "python3.9 -X utf8",
    "python3.8 -X utf8",
    "python3 -X utf8",
  }
local COMPOSITION_TIMEOUT_MS = 120000
local CONVERSION_DEADLINE_SECONDS = 300
local POLL_INTERVAL_SECONDS = 0.1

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

local function read_file(path)
  local file = io.open(path, "rb")
  if not file then
    return nil
  end
  local content = file:read("*a")
  file:close()
  return content
end

local function quote_arg(value)
  local text = tostring(value)
  if IS_WINDOWS then
    return '"' .. text:gsub('"', '\\"') .. '"'
  end
  return "'" .. text:gsub("'", "'\"'\"'") .. "'"
end

local function parse_output_value(output, key)
  return output:match(key .. "=([^\r\n]+)")
end

local function parse_output_values(output, key)
  local values = {}
  for line in (output or ""):gmatch("[^\r\n]+") do
    local value = line:match("^" .. key .. "=(.*)$")
    if value then
      values[#values + 1] = value
    end
  end
  return values
end

local function normalized_path(path)
  return (path or ""):gsub("\\", "/"):lower()
end

local function validate_opened_project(rpp_path, output)
  local expected_tracks = tonumber(parse_output_value(output, "rpp_tracks"))
    or tonumber(parse_output_value(output, "tracks"))
  local expected_items = tonumber(parse_output_value(output, "items"))
  reaper.defer(function()
    local _, current_path = reaper.EnumProjects(-1, "")
    local actual_tracks = reaper.CountTracks(0)
    local actual_items = reaper.CountMediaItems(0)
    local errors = {}

    if normalized_path(current_path) ~= normalized_path(rpp_path) then
      errors[#errors + 1] = "Открыт не тот файл проекта, который создал конвертор."
    end
    if expected_tracks and actual_tracks ~= expected_tracks then
      errors[#errors + 1] = string.format(
        "Не совпало число треков: ожидалось %d, открыто %d.", expected_tracks, actual_tracks
      )
    end
    if expected_items and actual_items ~= expected_items then
      errors[#errors + 1] = string.format(
        "Не совпало число айтемов: ожидалось %d, открыто %d.", expected_items, actual_items
      )
    end

    if #errors > 0 then
      show_error("RPP открылся, но проверка результата не прошла:\n\n" .. table.concat(errors, "\n"))
      return
    end
    reaper.ShowConsoleMsg(string.format(
      "%s: REAPER проверил открытый проект (%d треков, %d айтемов)\n",
      SCRIPT_NAME, actual_tracks, actual_items
    ))
  end)
end

local function find_converter()
  local script_dir = get_script_dir()
  local project_dir = script_dir:match("^(.*)[/\\]reaper$") or script_dir
  local converter = join_path(project_dir, "aaf_to_rpp.py")

  if not file_exists(converter) then
    return nil, "Не найден Python-конвертор:\n" .. converter
  end
  return converter, project_dir
end

local function process_succeeded(output)
  return output and tonumber(output:match("^%s*(-?%d+)")) == 0
end

local function find_python(project_dir)
  local installed_python = join_path(project_dir, ".venv")
  installed_python = join_path(
    installed_python,
    IS_WINDOWS and "Scripts" or "bin"
  )
  installed_python = join_path(
    installed_python,
    IS_WINDOWS and "python.exe" or "python3"
  )
  if file_exists(installed_python) then
    return quote_arg(installed_python) .. " -X utf8"
  end

  for _, command in ipairs(SUPPORTED_PYTHON_COMMANDS) do
    local probe = command .. " -c " .. quote_arg("import aaf2,aifc")
    if process_succeeded(reaper.ExecProcess(probe, 15000)) then
      return command
    end
  end

  return nil,
    "Не найдено настроенное окружение Python.\n\n"
      .. "Нужен Python 3.8-3.12 и pyaaf2 1.7.1. "
      .. "Запустите установщик AAF to RPP повторно: он сможет проверить "
      .. "компоненты и установить недостающие только после вашего подтверждения."
end

local function list_compositions(python_command, converter, aaf_path)
  local command = python_command .. " " .. quote_arg(converter)
    .. " --input " .. quote_arg(aaf_path) .. " --list-compositions"
  local output = reaper.ExecProcess(command, COMPOSITION_TIMEOUT_MS)
  if not output or output == "" then
    return nil, "Конвертор не вернул результат.\n\nКоманда:\n" .. command
  end

  local exit_code = tonumber(output:match("^%s*(-?%d+)"))
  if exit_code and exit_code ~= 0 then
    return nil, "Не удалось прочитать композиции из AAF.\n\n" .. output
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

local function ask_composition(names)
  if #names <= 1 then
    return "auto"
  end

  local listing = {}
  for index, name in ipairs(names) do
    listing[#listing + 1] = string.format("  %d = %s", index, name)
  end
  reaper.ShowConsoleMsg(SCRIPT_NAME .. ": в AAF найдено композиций: " .. #names .. "\n"
    .. table.concat(listing, "\n") .. "\n  0 = преобразовать все\n")

  local ok, value = reaper.GetUserInputs(
    SCRIPT_NAME, 1, "Композиция (0 = все),extrawidth=260", "1"
  )
  if not ok then
    return nil
  end

  local composition = trim(value)
  if composition == "" then
    composition = "1"
  elseif composition == "0" then
    composition = "all"
  end
  return composition
end

local function temporary_worker_paths()
  local temp_dir = os.getenv("TEMP") or os.getenv("TMPDIR")
    or os.getenv("TMP") or get_script_dir()
  local token = string.format(
    "%d_%d",
    math.floor(reaper.time_precise() * 1000000),
    math.random(100000, 999999)
  )
  return join_path(temp_dir, "aaf_to_rpp_" .. token .. ".status"),
    join_path(temp_dir, "aaf_to_rpp_" .. token .. ".log")
end

local function show_format_substitutions(output)
  local count = tonumber(parse_output_value(output, "media_format_substitutions")) or 0
  if count <= 0 then
    return
  end

  local replacements = parse_output_values(output, "media_format_substitution")
  local message = string.format(
    "Конвертор заменил контейнер или формат у %d исходников.\n"
      .. "Перед каждой заменой проверены длительность и каналы из AAF.",
    count
  )
  if #replacements > 0 then
    message = message .. "\n\n" .. table.concat(replacements, "\n")
  end
  reaper.ShowMessageBox(message, SCRIPT_NAME .. " - формат медиа заменён", 0)
end

local function finish_conversion(status_path, log_path, output)
  os.remove(status_path)
  local rpp_path = parse_output_value(output, "output_rpp")
  if not rpp_path or rpp_path == "" then
    show_error(
      "Конвертор завершился, но не сообщил путь к RPP.\n\nЖурнал:\n"
        .. log_path
    )
    return
  end
  if not file_exists(rpp_path) then
    show_error(
      "Конвертор сообщил путь к RPP, но файл не найден:\n"
        .. rpp_path .. "\n\nЖурнал:\n" .. log_path
    )
    return
  end

  reaper.ShowConsoleMsg(SCRIPT_NAME .. ": AAF преобразован\n")
  reaper.ShowConsoleMsg(output .. "\n")
  reaper.ShowConsoleMsg("log=" .. log_path .. "\n")
  show_format_substitutions(output)
  reaper.Main_openProject(rpp_path)
  validate_opened_project(rpp_path, output)
end

local function start_conversion(python_command, converter, aaf_path, composition)
  local status_path, log_path = temporary_worker_paths()
  os.remove(status_path)
  local command = python_command .. " " .. quote_arg(converter)
    .. " --input " .. quote_arg(aaf_path)
    .. " --composition " .. quote_arg(composition)
    .. " --status " .. quote_arg(status_path)
    .. " --log " .. quote_arg(log_path)

  local map = aaf_path:gsub("%.[Aa][Aa][Ff]$", "") .. ".channels.json"
  if file_exists(map) then
    command = command .. " --channel-map " .. quote_arg(map)
  end
  local media_map = aaf_path:gsub("%.[Aa][Aa][Ff]$", "") .. ".media.json"
  if file_exists(media_map) then
    command = command .. " --media-map " .. quote_arg(media_map)
  end

  reaper.ShowConsoleMsg(
    SCRIPT_NAME .. ": преобразование началось; REAPER остаётся доступен.\n"
      .. "журнал=" .. log_path .. "\n"
  )
  reaper.ExecProcess(command, -1)

  local started_at = reaper.time_precise()
  local last_poll_at = 0
  local function poll()
    local now = reaper.time_precise()
    if now - last_poll_at < POLL_INTERVAL_SECONDS then
      reaper.defer(poll)
      return
    end
    last_poll_at = now

    local status = read_file(status_path)
    if status then
      local state = parse_output_value(status, "state")
      if state == "success" then
        finish_conversion(status_path, log_path, status)
        return
      end
      if state == "error" then
        os.remove(status_path)
        show_error(
          "Не удалось преобразовать AAF.\n\n"
            .. (parse_output_value(status, "error") or "Неизвестная ошибка конвертора.")
            .. "\n\nЖурнал:\n" .. log_path
        )
        return
      end
    end

    if now - started_at >= CONVERSION_DEADLINE_SECONDS then
      show_error(
        "Конвертор не сообщил о завершении за 5 минут.\n"
          .. "REAPER оставался доступен, но действие прекратило следить за процессом."
          .. "\n\nКонвертор может всё ещё работать. Перед повторным запуском проверьте журнал:\n"
          .. log_path
      )
      return
    end
    reaper.defer(poll)
  end
  reaper.defer(poll)
end

local function main()
  if not reaper.ExecProcess then
    show_error("Эта версия REAPER не предоставляет функцию reaper.ExecProcess.")
    return
  end

  local ok, aaf_path = reaper.GetUserFileNameForRead("", "Выберите AAF", ".aaf")
  if not ok or not aaf_path or aaf_path == "" then
    return
  end

  local converter, project_dir_or_error = find_converter()
  if not converter then
    show_error(project_dir_or_error)
    return
  end

  local python_command, python_err = find_python(project_dir_or_error)
  if not python_command then
    show_error(python_err)
    return
  end

  local names, list_err = list_compositions(python_command, converter, aaf_path)
  if not names then
    show_error(list_err)
    return
  end

  local composition = ask_composition(names)
  if not composition then
    return
  end

  start_conversion(python_command, converter, aaf_path, composition)
end

main()
