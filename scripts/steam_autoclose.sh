#!/usr/bin/env bash
# Close the main Steam window to the tray while a game is focused.
#
# niri only sends hidden windows about one frame per second. A hidden Steam
# window drags the in-game overlay down to that rate too, because
# steamwebhelper renders both.
#
# A "game" is any non-Steam window on the "gaming" workspace (see windows.kdl).
# Only the window titled exactly "Steam" is closed, and only while its workspace
# is not visible. Big Picture, friends list and chats are left alone.

set -uo pipefail

# Events that can focus a game or hide the Steam window.
events='
  if .WindowFocusChanged then "check"
  elif .WindowOpenedOrChanged.window.is_focused then "check"
  elif .WorkspaceActivated then "check"
  else empty end'

# Prints the ids of the Steam windows to close, or nothing.
targets='
  ($ws | map({key: (.id | tostring), value: .}) | from_entries) as $by_id
  | def workspace: $by_id[.workspace_id | tostring];
  if any(.[]; .is_focused and .app_id != "steam" and workspace.name == "gaming")
  then .[]
    | select(.app_id == "steam" and .title == "Steam")
    | select(workspace.is_active == false)
    | .id
  else empty end'

niri msg --json event-stream | jq --unbuffered -r "$events" | while read -r _; do
    workspaces=$(niri msg --json workspaces) || continue
    niri msg --json windows | jq -r --argjson ws "$workspaces" "$targets" |
        while read -r id; do
            niri msg action close-window --id "$id"
        done
done
