#!/usr/bin/env bash
cd ~/Documents/Soundboard/Hagen
~/scripts/soundboard/soundboard.sh "$(fzf -i --bind 'change:top' --no-mouse)"
