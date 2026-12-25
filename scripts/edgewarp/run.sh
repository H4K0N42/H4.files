#!/bin/bash

cd /home/hagen/scripts/edgewarp

# It exits when a monitor is disconnected; keep trying until both are back.
# Ends together with niri.
nix-shell --run '
  while niri msg version >/dev/null 2>&1; do
    python3 edgewarp.py
    sleep 5
  done
'
