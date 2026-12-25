#!/usr/bin/env bash

data=/home/hagen/.local/share/download-search
mkdir -p "$data"

cd /home/hagen/scripts/downloads
nix-shell --run '
  python3 /home/hagen/scripts/downloads/dl.py sort --days 7 --yes
  while niri msg version >/dev/null 2>&1; do
    python3 /home/hagen/scripts/downloads/search/server.py
    sleep 5
  done
' >"$data/server.log" 2>&1
