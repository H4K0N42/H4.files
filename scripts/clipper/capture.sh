#!/usr/bin/env bash

clips=~/Videos/Clips
queue=~/Videos/Clips_Queue
pressed=$(date +%Y-%m-%d_%H-%M-%S)

killall -SIGUSR1 gpu-screen-recorder || exit 1
notify-send 'Clip Captured'
mkdir -p "$queue"

move_when_saved() {
  # Presses in quick succession must not grab each other's file.
  flock 9
  for _ in {1..240}; do
    for file in "$clips"/Replay_*.mp4; do
      stamp=${file##*/Replay_}
      [[ ${stamp%.mp4} < $pressed ]] && continue
      size=$(stat -c %s "$file")
      sleep 0.5
      [[ $size == "$(stat -c %s "$file")" ]] && ffprobe -v quiet "$file" || continue
      mv -n "$file" "$queue/"
      exec ~/H4.files/scripts/clipper/run.sh 9>&-
    done
    sleep 0.25
  done
  notify-send 'Clipper' 'Kein neuer Clip gefunden'
}

move_when_saved 9>"$XDG_RUNTIME_DIR/clipper-capture.lock" </dev/null &>/dev/null &
