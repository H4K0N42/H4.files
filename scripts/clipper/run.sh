#!/usr/bin/env bash

# niri hands these to everything started by a keybind, and they would pull the focus to the new window.
unset XDG_ACTIVATION_TOKEN DESKTOP_STARTUP_ID

cd /home/hagen/H4.files/scripts/clipper
exec flock -n "$XDG_RUNTIME_DIR/clipper.lock" nix-shell --run "python3 -B clipper.py"
