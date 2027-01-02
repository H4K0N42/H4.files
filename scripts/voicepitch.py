#!/usr/bin/env python3
import fcntl
import math
import os
import signal
import socket
import sys
import time
from pathlib import Path

DEEP = -0.5
HIGH = 0.0
FADE_SECONDS = 2.5
WAVE_SECONDS = 6.0
TICK = 0.04

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
SOCKET = RUNTIME / ".flatpak/com.github.wwmm.easyeffects/tmp/EasyEffectsServer"
LOCK = RUNTIME / "voicepitch.lock"


class Pitch:
    def __init__(self):
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.settimeout(2)
        self.socket.connect(str(SOCKET))
        self.replies = self.socket.makefile()

    def get(self, name):
        self.socket.sendall(f"get_property:input:pitch:0:{name}\n".encode())
        reply = self.replies.readline().strip()
        if reply.startswith("error"):
            sys.exit("Easy Effects has no pitch effect on the microphone: add it under Input.")
        return reply

    def set(self, name, value):
        self.socket.sendall(f"set_property:input:pitch:0:{name}:{value}\n".encode())

    def monitor(self, on):
        self.socket.sendall(f"microphone_monitoring:{int(on)}\n".encode())


def take_over(mode):
    lock = open(LOCK, "a+")
    running = ""
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            lock.seek(0)
            if entry := lock.read().split():
                pid, running = entry[0], entry[-1]
                try:
                    os.kill(int(pid), signal.SIGTERM)
                except ProcessLookupError:
                    pass
            time.sleep(0.01)
    if mode == running == "wave":
        mode = "normal"
    lock.truncate(0)
    lock.write(f"{os.getpid()} {mode}")
    lock.flush()
    return lock, mode


def ease(x):
    return (1 - math.cos(math.pi * min(x, 1.0))) / 2


def main():
    mode = sys.argv[1] if len(sys.argv) == 2 else ""
    if mode not in ("down", "normal", "wave"):
        sys.exit("usage: voicepitch.py down|normal|wave")

    lock, mode = take_over(mode)
    pitch = Pitch()
    if pitch.get("bypass") == "true":
        pitch.set("bypass", "false")

    # Easy Effects adds these up.
    first = float(pitch.get("octaves")) + float(pitch.get("semitones")) / 12 + float(pitch.get("cents")) / 1200
    pitch.set("semitones", 0)
    pitch.set("cents", 0)

    if mode != "normal":
        pitch.monitor(True)

    target = {"down": DEEP, "wave": DEEP, "normal": 0.0}[mode]
    fade = max(0.3, FADE_SECONDS * min(1.0, abs(target - first) / abs(DEEP)))
    start = time.monotonic()

    while True:
        elapsed = time.monotonic() - start
        if mode == "wave" and elapsed > fade:
            octaves = DEEP + (HIGH - DEEP) * (1 - math.cos(math.tau * (elapsed - fade) / WAVE_SECONDS)) / 2
        else:
            octaves = first + (target - first) * ease(elapsed / fade)
        pitch.set("octaves", f"{octaves:.4f}")
        if mode != "wave" and elapsed >= fade:
            if mode == "normal":
                pitch.monitor(False)
            pitch.get("octaves")
            return
        time.sleep(TICK)


if __name__ == "__main__":
    try:
        main()
    except OSError as error:
        sys.exit(f"Easy Effects is not reachable, start it first: {error}")
