#!/usr/bin/env bash

# niri hands these to everything started by a keybind, and they would pull the focus to the new window.
unset XDG_ACTIVATION_TOKEN DESKTOP_STARTUP_ID

cd /home/hagen/H4.files/vibes/clipper
exec flock -n "$XDG_RUNTIME_DIR/clipper.lock" ../../scripts/env.sh python3 -B clipper.py
