#!/bin/bash

cd /home/hagen/scripts/edgewarp

while niri msg version >/dev/null 2>&1; do
  ../env.sh python3 edgewarp.py
  sleep 5
done
