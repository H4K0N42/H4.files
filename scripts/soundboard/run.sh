#!/usr/bin/env bash
# Virtual mic (SoundboardSource) that mixes the real mic with the soundboard.
# Safe to run again: it removes its own modules first and sets them up fresh.

MIC_SOURCE="easyeffects_source"

# Loading the loopback before the mic exists would connect the wrong source.
for _ in {1..60}; do
  pactl list short sources | cut -f2 | grep -qx "$MIC_SOURCE" && break
  sleep 0.5
done

# Remove leftovers from earlier runs, last loaded first.
pactl list short modules |
  grep -E "sink_name=SoundboardSink|sink=SoundboardSink|master=SoundboardSink\.monitor" |
  cut -f1 | sort -rn |
  while read -r id; do pactl unload-module "$id"; done

# Sink the soundboard plays into
pactl load-module module-null-sink sink_name=SoundboardSink sink_properties=device.description=SoundboardSink

# Mic -> sink
pactl load-module module-loopback source=$MIC_SOURCE sink=SoundboardSink sink_input_properties=node.name=soundboard_loopback

# Sink -> virtual mic for Discord and co.
pactl load-module module-remap-source master=SoundboardSink.monitor source_name=SoundboardSource
