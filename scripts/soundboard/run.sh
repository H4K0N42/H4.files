#!/usr/bin/env bash

MIC_SOURCE="easyeffects_source"

# Loading the loopback before the mic exists would connect the wrong source.
for _ in {1..60}; do
  pactl list short sources | cut -f2 | grep -qx "$MIC_SOURCE" && break
  sleep 0.5
done

pactl list short modules |
  grep -E "sink_name=SoundboardSink|sink=SoundboardSink|master=SoundboardSink\.monitor" |
  cut -f1 | sort -rn |
  while read -r id; do pactl unload-module "$id"; done

pactl load-module module-null-sink sink_name=SoundboardSink sink_properties=device.description=SoundboardSink

pactl load-module module-loopback source=$MIC_SOURCE sink=SoundboardSink sink_input_properties=node.name=soundboard_loopback

pactl load-module module-remap-source master=SoundboardSink.monitor source_name=SoundboardSource
