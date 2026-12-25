#!/bin/bash

cd /home/hagen/scripts/edgewarp

nix-shell --run '
  while niri msg version >/dev/null 2>&1; do
    python3 edgewarp.py
    sleep 5
  done
'
