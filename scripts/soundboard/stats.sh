#!/usr/bin/env bash

LOG=~/.local/state/soundboard/plays.tsv
[ -s "$LOG" ] || { echo "Noch nichts abgespielt."; exit; }

find -L ~/Documents/Soundboard/Hagen -type f -printf '%i:%T@\t%P\n' |
  awk -F'\t' '
    NR == FNR { sub(/\..*/, "", $1); exists[$2]; renamed[$1] = $2; total++; next }
    {
      clip = $3
      if (!(clip in exists) && $2 in renamed) clip = renamed[$2]
      if (!(clip in count) && clip in exists) used++
      count[clip]++
      last[clip] = substr($1, 1, 10)
    }
    END {
      for (clip in count) printf "%5d  %s  %s\n", count[clip], last[clip], clip | "sort -k1,1nr -k2,2r"
      close("sort -k1,1nr -k2,2r")
      printf "\n%d von %d Clips abgespielt\n", used, total
    }' - "$LOG"
