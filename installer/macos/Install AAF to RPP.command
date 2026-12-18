#!/bin/bash

set -u

APP_NAME="AAF to RPP"
VERSION="0.7.0"
PYAAF2_VERSION="1.7.1"
ACTION_ID="RS5734cc74400a75906e1398bdb0a5295e7fa842ae"
ACTION_FILE="AAF to RPP - Convert AAF to standalone project.lua"
REAPER_RESOURCE="$HOME/Library/Application Support/REAPER"
APP_DIR="$REAPER_RESOURCE/Scripts/AAF to RPP"
LOG_DIR="$HOME/Library/Logs/AAF to RPP"
LOG_PATH="$LOG_DIR/setup.log"
PYTHON_PAGE="https://www.python.org/downloads/release/python-3119/"
REAPER_PAGE="https://www.reaper.fm/download.php"

pause_terminal() {
  if [ -t 0 ]; then
    printf '\nНажмите Enter, чтобы закрыть окно...'
    read -r _unused
  fi
}

fail() {
  printf '\nОшибка: %s\n' "$1" >&2
  printf 'Журнал: %s\n' "$LOG_PATH" >&2
  pause_terminal
  exit 1
}

ask_yes_no() {
  local prompt="$1"
  local answer
  printf '%s [y/N]: ' "$prompt"
  read -r answer
  case "$answer" in
    y|Y|yes|YES|да|Да|ДА) return 0 ;;
    *) return 1 ;;
  esac
}

open_page() {
  if command -v open >/dev/null 2>&1; then
    open "$1" >/dev/null 2>&1 || true
  fi
}

find_payload() {
  local script_dir
  script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
  for candidate in "$script_dir/payload" "$script_dir/../.." "$script_dir"; do
    if [ -f "$candidate/aaf_to_rpp.py" ] && [ -f "$candidate/reaper/$ACTION_FILE" ]; then
      PAYLOAD_DIR=$(CDPATH= cd -- "$candidate" && pwd)
      return 0
    fi
  done
  return 1
}

compatible_python() {
  local candidate="$1"
  local version
  [ -x "$candidate" ] || return 1
  version=$("$candidate" -c 'import sys; print(".".join(map(str, sys.version_info[:3])))' 2>/dev/null) || return 1
  case "$version" in
    3.8.*|3.9.*|3.10.*|3.11.*|3.12.*)
      PYTHON_EXE="$candidate"
      PYTHON_VERSION="$version"
      return 0
      ;;
  esac
  return 1
}

find_python() {
  local command_path
  local candidate
  for candidate in \
    /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.10/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.9/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.8/bin/python3 \
    /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.11 \
    /opt/homebrew/bin/python3.10 /opt/homebrew/bin/python3.9 \
    /usr/local/bin/python3.12 /usr/local/bin/python3.11 \
    /usr/local/bin/python3.10 /usr/local/bin/python3.9; do
    if compatible_python "$candidate"; then
      return 0
    fi
  done
  for candidate in python3.12 python3.11 python3.10 python3.9 python3.8 python3; do
    command_path=$(command -v "$candidate" 2>/dev/null || true)
    if [ -n "$command_path" ] && compatible_python "$command_path"; then
      return 0
    fi
  done
  return 1
}

copy_payload() {
  [ -d "$PAYLOAD_DIR" ] || return 1
  mkdir -p "$APP_DIR" || return 1
  cp -R "$PAYLOAD_DIR/." "$APP_DIR/" || return 1
}

register_action() {
  local kb_path="$REAPER_RESOURCE/reaper-kb.ini"
  local backup="$kb_path.aaf-to-rpp.backup"
  local temporary
  local script_path="$APP_DIR/reaper/$ACTION_FILE"

  case "$script_path" in
    *'"'*|*$'\n'*) return 1 ;;
  esac
  if [ -f "$kb_path" ] && [ ! -f "$backup" ]; then
    cp -p "$kb_path" "$backup" || return 1
  fi
  temporary=$(mktemp "$REAPER_RESOURCE/.aaf-to-rpp-kb.XXXXXX") || return 1
  if [ -f "$kb_path" ]; then
    awk -v action_id="$ACTION_ID" 'index($0, action_id) == 0 { print }' \
      "$kb_path" > "$temporary" || return 1
  fi
  printf 'SCR 4 0 %s "Custom: %s" "%s"\n' \
    "$ACTION_ID" "$ACTION_FILE" "$script_path" >> "$temporary" || return 1
  mv -f "$temporary" "$kb_path" || return 1
}

mkdir -p "$LOG_DIR" || {
  printf 'Не удалось создать каталог журнала: %s\n' "$LOG_DIR" >&2
  exit 1
}
exec > >(tee -a "$LOG_PATH") 2>&1

printf '%s %s — установка для macOS\n' "$APP_NAME" "$VERSION"
printf 'Файлы программы: %s\n' "$APP_DIR"
printf 'Ресурсы REAPER: %s\n\n' "$REAPER_RESOURCE"

[ "$(uname -s)" = "Darwin" ] || fail "Этот установщик предназначен только для macOS."
find_payload || fail "Рядом с установщиком не найдены файлы AAF to RPP. Распакуйте ZIP полностью."

if [ ! -f "$REAPER_RESOURCE/reaper.ini" ]; then
  printf 'Обычная установка REAPER ещё не создала папку ресурсов.\n'
  if ask_yes_no "Открыть официальный сайт REAPER?"; then
    open_page "$REAPER_PAGE"
  fi
  fail "Установите и один раз запустите REAPER, затем повторите установку."
fi

if pgrep -x REAPER >/dev/null 2>&1; then
  fail "Закройте REAPER перед регистрацией action и повторите установку."
fi

printf 'Будут скопированы конвертор, Lua action, лицензия и документация.\n'
ask_yes_no "Продолжить установку файлов?" || fail "Установка отменена пользователем."
copy_payload || fail "Не удалось скопировать файлы программы."

PYTHON_EXE=""
PYTHON_VERSION=""
VENV_PYTHON="$APP_DIR/.venv/bin/python3"
RUNTIME_READY=0
if [ -x "$VENV_PYTHON" ]; then
  installed=$("$VENV_PYTHON" -c 'import aaf2; print(aaf2.__version__)' 2>/dev/null || true)
  if [ "$installed" = "$PYAAF2_VERSION" ]; then
    RUNTIME_READY=1
    printf 'Найдено готовое изолированное окружение pyaaf2 %s.\n' "$installed"
  fi
fi

if [ "$RUNTIME_READY" -eq 0 ]; then
  if ! find_python; then
    printf '\nНе найден совместимый Python 3.8–3.12.\n'
    printf 'Рекомендуется официальный Python 3.11.9 universal2 для Intel и Apple Silicon.\n'
    if ask_yes_no "Открыть страницу официального установщика Python?"; then
      open_page "$PYTHON_PAGE"
    fi
    fail "После установки Python запустите этот installer ещё раз. Файлы программы уже скопированы."
  fi

  printf '\nНайден Python %s: %s\n' "$PYTHON_VERSION" "$PYTHON_EXE"
  printf 'Следующий шаг создаст .venv внутри AAF to RPP и загрузит только pyaaf2==%s с PyPI.\n' "$PYAAF2_VERSION"
  ask_yes_no "Разрешить создание окружения и сетевую установку pyaaf2?" || \
    fail "Без pyaaf2 конвертация невозможна. Файлы программы установлены, окружение не изменено."

  "$PYTHON_EXE" -m venv --clear "$APP_DIR/.venv" || fail "Не удалось создать .venv."
  "$VENV_PYTHON" -m pip install --disable-pip-version-check \
    "pyaaf2==$PYAAF2_VERSION" || fail "Не удалось установить pyaaf2 с PyPI."
fi

"$VENV_PYTHON" -W ignore::DeprecationWarning -c \
  'import aaf2,aifc; assert aaf2.__version__ == "1.7.1"' || \
  fail "Проверка pyaaf2 завершилась ошибкой."
"$VENV_PYTHON" -m py_compile \
  "$APP_DIR/aaf_reader.py" "$APP_DIR/aaf_to_rpp.py" \
  "$APP_DIR/aaf_to_rpp_lib.py" "$APP_DIR/media_resolver.py" \
  "$APP_DIR/rpp_writer.py" "$APP_DIR/timeline_normalizer.py" || \
  fail "Проверка Python-конвертора завершилась ошибкой."

cat > "$APP_DIR/runtime.ini" <<EOF
[python]
executable=$VENV_PYTHON
version=$("$VENV_PYTHON" -c 'import platform; print(platform.python_version())')
pyaaf2=$PYAAF2_VERSION
EOF

register_action || fail "Не удалось безопасно обновить reaper-kb.ini."

printf '\nУстановка завершена.\n'
printf 'Action в REAPER: Custom: %s\n' "$ACTION_FILE"
printf 'Чтобы REAPER увидел action, запустите его заново.\n'
pause_terminal
