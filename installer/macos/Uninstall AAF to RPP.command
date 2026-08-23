#!/bin/bash

set -u

ACTION_ID="RS5734cc74400a75906e1398bdb0a5295e7fa842ae"
REAPER_RESOURCE="$HOME/Library/Application Support/REAPER"
APP_DIR="$REAPER_RESOURCE/Scripts/AAF to RPP"
KB_PATH="$REAPER_RESOURCE/reaper-kb.ini"

pause_terminal() {
  if [ -t 0 ]; then
    printf '\nНажмите Enter, чтобы закрыть окно...'
    read -r _unused
  fi
}

fail() {
  printf '\nОшибка: %s\n' "$1" >&2
  pause_terminal
  exit 1
}

[ "$(uname -s)" = "Darwin" ] || fail "Этот скрипт предназначен только для macOS."

if pgrep -x REAPER >/dev/null 2>&1; then
  fail "Закройте REAPER перед удалением action."
fi

printf 'Будут удалены:\n  %s\n' "$APP_DIR"
printf 'Запись AAF to RPP будет удалена из:\n  %s\n' "$KB_PATH"
printf 'Продолжить? [y/N]: '
read -r answer
case "$answer" in
  y|Y|yes|YES|да|Да|ДА) ;;
  *) printf 'Удаление отменено.\n'; pause_terminal; exit 0 ;;
esac

if [ -f "$KB_PATH" ]; then
  backup="$KB_PATH.aaf-to-rpp-uninstall.backup"
  [ -f "$backup" ] || cp -p "$KB_PATH" "$backup" || fail "Не удалось создать резервную копию reaper-kb.ini."
  temporary=$(mktemp "$REAPER_RESOURCE/.aaf-to-rpp-kb.XXXXXX") || fail "Не удалось создать временный файл."
  awk -v action_id="$ACTION_ID" 'index($0, action_id) == 0 { print }' \
    "$KB_PATH" > "$temporary" || fail "Не удалось обновить reaper-kb.ini."
  mv -f "$temporary" "$KB_PATH" || fail "Не удалось заменить reaper-kb.ini."
fi

expected="$HOME/Library/Application Support/REAPER/Scripts/AAF to RPP"
[ "$APP_DIR" = "$expected" ] || fail "Защитная проверка пути не пройдена: $APP_DIR"
if [ -d "$APP_DIR" ]; then
  rm -rf -- "$APP_DIR" || fail "Не удалось удалить файлы программы."
fi

printf '\nAAF to RPP удалён.\n'
pause_terminal
