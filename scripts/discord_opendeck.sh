#!/usr/bin/env bash
# Start Discord, make sure it actually comes up, then start OpenDeck, and keep
# OpenDeck in sync with Discord restarts.
#
# OpenDeck is a flatpak: a discord-ipc-N socket is bind-mounted into its sandbox
# only if it already exists when OpenDeck starts (and only that inode — a
# Discord restart creates a new socket the sandbox never sees). Discord takes
# the first free N in 0..9, so pass whichever sockets exist explicitly, and
# restart OpenDeck whenever the set of sockets (by inode) changes.

socks() {
  compgen -G "$XDG_RUNTIME_DIR/discord-ipc-[0-9]"
}

# Identity of the current sockets; changes when Discord recreates them.
sock_sig() {
  local s
  for s in $(socks); do
    printf '%s:%s ' "${s##*/}" "$(stat -c %i "$s" 2>/dev/null)"
  done
}

wait_for_sock() {
  for _ in $(seq "$1"); do
    socks >/dev/null && return 0
    sleep 1
  done
  return 1
}

start_opendeck() {
  local args=() s
  for s in $(socks); do
    args+=("--filesystem=xdg-run/${s##*/}")
  done
  flatpak run "${args[@]}" me.amankhanna.opendeck --hide &
  deck_pid=$!
}

discord &

# Discord sometimes hangs at login without ever opening; kill and retry.
if ! wait_for_sock 45; then
  pkill -f Discord-wrapped
  sleep 2
  discord &
  wait_for_sock 60
fi

sig=$(sock_sig)
start_opendeck

while true; do
  sleep 2
  # OpenDeck quit on its own (not by us): stop managing it.
  kill -0 "$deck_pid" 2>/dev/null || exit 0

  new=$(sock_sig)
  [[ -z $new || $new == "$sig" ]] && continue

  # Discord (re)started; give it a moment to bring up its RPC server.
  sleep 3
  sig=$(sock_sig)
  flatpak kill me.amankhanna.opendeck
  wait "$deck_pid"
  start_opendeck
done
