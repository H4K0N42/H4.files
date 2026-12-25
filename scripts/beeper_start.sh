#!/usr/bin/env bash
# Start Beeper and retry until it is really up: at login it often exits right
# away. Once running, it registers a systemd scope named app-Beeper-<pid>.scope.

LOG="${XDG_CACHE_HOME:-$HOME/.cache}/beeper_start.log" # why an attempt failed
TRIES=10

is_up() {
  systemctl --user list-units --state=active --plain --no-legend 'app-Beeper-*.scope' | grep -q .
}

is_up && exit 0
: >"$LOG"

for try in $(seq "$TRIES"); do
  echo "=== try $try, $(date '+%F %T')" >>"$LOG"
  ELECTRON_ENABLE_LOGGING=1 beeper >/dev/null 2> >(head -n 100 >>"$LOG"; cat >/dev/null) &
  pid=$!

  for _ in {1..30}; do
    sleep 0.5
    is_up && exit 0
    kill -0 "$pid" 2>/dev/null || break
  done

  kill "$pid" 2>/dev/null
  wait "$pid"
  echo "=== not up, exit code $?" >>"$LOG"
  sleep 2
done

notify-send "Beeper" "Did not start after $TRIES tries, see $LOG"
exit 1
