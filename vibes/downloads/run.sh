#!/usr/bin/env bash

data=/home/hagen/.local/share/download-search
mkdir -p "$data"

export PYTHONDONTWRITEBYTECODE=1
cd /home/hagen/H4.files/vibes/downloads
exec >"$data/server.log" 2>&1
../../scripts/env.sh python3 /home/hagen/H4.files/vibes/downloads/dl.py sort --days 7 --yes
while niri msg version >/dev/null 2>&1; do
  ../../scripts/env.sh python3 /home/hagen/H4.files/vibes/downloads/search/server.py
  sleep 5
done
