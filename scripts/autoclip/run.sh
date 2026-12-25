#!/usr/bin/env bash

cd /home/hagen/scripts/autoclip
nix-shell --run "python3 autoclip.py $*"
