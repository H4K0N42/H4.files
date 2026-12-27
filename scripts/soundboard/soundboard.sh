#!/bin/sh

# Usage: ./play_sound.sh 63GB.mp3

if [ -z "$1" ]; then
  echo "Usage: $0 <filename>"
  exit 1
fi

FILE=~/Documents/Soundboard/Hagen/"$1"

VOLUME_PERCENT=80
VOLUME=$((65536 * VOLUME_PERCENT / 100))

trap '' HUP

paplay --volume="$VOLUME" --device=SoundboardSink "$FILE" &
paplay --volume="$VOLUME" --device=@DEFAULT_SINK@ "$FILE" &

# Inode and mtime survive renaming and moving, so stats.sh can still find the clip.
if [ "${1#/}" != sfx/video_speichern.mp3 ] && ID=$(stat -c '%i:%Y' "$FILE"); then
  mkdir -p ~/.local/state/soundboard
  printf '%s\t%s\t%s\n' "$(date +%Y-%m-%dT%H:%M:%S%z)" "$ID" "${1#/}" >>~/.local/state/soundboard/plays.tsv
fi
