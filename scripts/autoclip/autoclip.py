import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import transcribe_cpp

HOME = Path.home()
MODELS = HOME / ".t3/userdata/speech/models"
CLIP_ROOT = HOME / "Documents/Soundboard/Hagen"
PLAYER = HOME / "scripts/soundboard/soundboard.sh"
CONFIG = HOME / "H4.files/scripts/autoclip/clips.json"
DRY_RUN = "--dry-run" in sys.argv

# Discord only has these audio nodes while it is in a call.
DISCORD = "WEBRTC VoiceEngine"
SOURCES = [
    ("ich", "autoclip-mic", "easyeffects_source"),
    ("discord", "autoclip-discord", DISCORD),
]

RATE = 16000
SAMPLE_BYTES = 4
VAD_FRAME = 512
SPEECH_THRESHOLD = 0.5
DECODE_EVERY = int(0.16 * RATE)
CONFIRM_AFTER = int(0.08 * RATE)
PREROLL = int(0.4 * RATE)
END_SILENCE = int(0.6 * RATE)
MAX_WINDOW = 5 * RATE
STALL_SECONDS = 0.7
COOLDOWN_SECONDS = 1.5
LOG_DIR = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local/state") / "autoclip"
LOG_EVERY = 4 * RATE
ANY_WORD = "*"
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def log(message):
    print(f"{datetime.now():%H:%M:%S} {message}", flush=True)


def to_words(text):
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFC", text).lower())


def to_pattern(phrase):
    return [word for part in phrase.split() for word in ([ANY_WORD] if part == ANY_WORD else to_words(part))]


def allowed_typos(word):
    return 2 if len(word) >= 11 else 1 if len(word) >= 7 else 0


def edit_distance(a, b):
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        previous, row = row, [i]
        for j, y in enumerate(b, 1):
            row.append(min(previous[j] + 1, row[j - 1] + 1, previous[j - 1] + (x != y)))
    return row[-1]


def matches(heard, wanted):
    typos = allowed_typos(wanted)
    return wanted in (heard, ANY_WORD) or (typos > 0 and edit_distance(heard, wanted) <= typos)


def save_transcript(**entry):
    now = datetime.now(timezone.utc)
    line = json.dumps({"time": now.isoformat(timespec="milliseconds"), **entry}, ensure_ascii=False)
    try:
        fd = os.open(LOG_DIR / f"{now:%Y-%m-%d}.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with open(fd, "w", encoding="utf-8") as file:
            file.write(line + "\n")
    except OSError as error:
        log(f"⚠ Transkript nicht gespeichert: {error}")


@dataclass
class Clip:
    phrase: str
    words: list[str]
    path: str


class Config:
    def __init__(self):
        self.clips = []
        self.mtime = None

    def refresh(self):
        try:
            mtime = CONFIG.stat().st_mtime_ns
            if mtime == self.mtime:
                return
            self.mtime = mtime
            entries = json.loads(CONFIG.read_text(encoding="utf-8")).items()
        except (OSError, ValueError, AttributeError) as error:
            log(f"⚠ clips.json nicht lesbar, alte Einträge bleiben aktiv: {error}")
            return
        clips = []
        for phrase, path in entries:
            words = to_pattern(phrase)
            if not set(words) - {ANY_WORD} or not isinstance(path, str):
                log(f'⚠ ungültiger Eintrag: "{phrase}"')
            elif not (CLIP_ROOT / path).is_file():
                log(f'⚠ Clip für "{phrase}" fehlt: {path}')
            else:
                clips.append(Clip(phrase, words, path))
        self.clips = sorted(clips, key=lambda clip: -len(clip.words))
        names = ", ".join(f'"{clip.phrase}"' for clip in self.clips)
        log(f"{len(self.clips)} Auslöser: {names}")


class Player:
    def __init__(self):
        self.playing = False
        self.muted_until = 0.0

    @property
    def muted(self):
        return self.playing or time.monotonic() < self.muted_until

    def play(self, clip):
        if DRY_RUN:
            self.muted_until = time.monotonic() + COOLDOWN_SECONDS
            return
        self.playing = True
        threading.Thread(target=self._run, args=(clip,), daemon=True).start()

    def _run(self, clip):
        try:
            # soundboard.sh exits at once, but its paplay jobs hold stdout open, so EOF marks the clip's end.
            subprocess.run([PLAYER, clip.path], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        except OSError as error:
            log(f"⚠ Abspielen fehlgeschlagen: {error}")
        finally:
            self.muted_until = time.monotonic() + COOLDOWN_SECONDS
            self.playing = False


class Listener:
    def __init__(self, label, node, source, vad, config, player):
        self.label = label
        self.node = node
        self.source = source
        self.vad = vad
        self.config = config
        self.player = player
        self.chunks = queue.SimpleQueue()
        self.last_data = 0.0
        self.linked = set()
        self.recorder = None
        self.pending = b""
        self.audio = b""
        self.end = 0
        self.ignore_before = 0
        self.speaking = False
        self.silence = 0
        self.undecoded = 0
        self.unsaved = 0
        self.fired = []
        self.previous = set()
        self.text = ""
        threading.Thread(target=self._record, daemon=True).start()

    def _record(self):
        # Autoconnect stays off: PipeWire would fall back to SoundboardSource and the clips would trigger themselves.
        properties = json.dumps({"node.name": self.node, "node.autoconnect": False})
        command = ["pw-record", "--rate", str(RATE), "--channels", "1", "--format", "f32", "--latency", "40ms"]
        command += ["--raw", "-P", properties, "--target", "0", "-"]
        while True:
            self.linked = set()
            try:
                self.recorder = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
                while data := self.recorder.stdout.read1(65536):
                    self.last_data = time.monotonic()
                    self.chunks.put(data)
                self.recorder.wait()
            except OSError as error:
                log(f"⚠ pw-record: {error}")
            time.sleep(1)

    def link(self, ports, in_call):
        available = {
            port_id
            for port_id, node, port in ports
            if node == self.source and re.fullmatch(r"(output|capture)_(FL|MONO)", port)
        }
        wanted = available if in_call else set()
        target = f"{self.node}:input_MONO"
        self.linked &= available
        for port_id in self.linked - wanted:
            if subprocess.run(["pw-link", "-d", port_id, target], capture_output=True).returncode == 0:
                self.linked.discard(port_id)
        for port_id in wanted - self.linked:
            if subprocess.run(["pw-link", port_id, target], capture_output=True).returncode == 0:
                self.linked.add(port_id)
                log(f"[{self.label}] verbunden mit {self.source}")

    def step(self, asr):
        while not self.chunks.empty():
            self.pending += self.chunks.get()
        self._detect_speech()
        if self.player.muted:
            self.ignore_before = self.end
        if not self.speaking:
            return
        if time.monotonic() - self.last_data > STALL_SECONDS:
            self.silence = END_SILENCE

        final = self.silence >= END_SILENCE
        if final or self.undecoded >= (CONFIRM_AFTER if self.previous else DECODE_EVERY):
            self._decode(asr, final)
        if self.text and (final or self.unsaved >= LOG_EVERY):
            save_transcript(source=self.label, text=self.text, fired=self.fired)
            self.unsaved = 0
            self.fired = []
        if final:
            if self.text:
                log(f"[{self.label}] {self.text}")
            self.speaking = False
            self.silence = 0
            self.text = ""
            self.previous = set()

    def _detect_speech(self):
        samples = len(self.pending) // SAMPLE_BYTES // VAD_FRAME * VAD_FRAME
        if not samples:
            return
        pcm, self.pending = self.pending[: samples * SAMPLE_BYTES], self.pending[samples * SAMPLE_BYTES :]
        for probability in self.vad.stream_feed(pcm).probs:
            if probability >= SPEECH_THRESHOLD:
                self.speaking = True
                self.silence = 0
            elif self.speaking:
                self.silence += VAD_FRAME
        self.end += samples
        self.undecoded += samples
        self.unsaved = self.unsaved + samples if self.speaking else 0
        keep = MAX_WINDOW if self.speaking else PREROLL
        self.audio = (self.audio + pcm)[-keep * SAMPLE_BYTES :]

    def _decode(self, asr, final):
        self.undecoded = 0
        start = self.end - len(self.audio) // SAMPLE_BYTES
        result = asr.run(self.audio, timestamps="word")
        self.text = result.text.strip()
        spoken = [(word, start + w.t0_ms * RATE // 1000) for w in result.words for word in to_words(w.text)]

        current = set()
        for clip in self.config.clips:
            size = len(clip.words)
            for i in range(len(spoken) - size + 1):
                heard = [word for word, _ in spoken[i : i + size]]
                if spoken[i][1] < self.ignore_before or not all(map(matches, heard, clip.words)):
                    continue
                current.add(clip.phrase)
                # The newest word is often a wrong guess while it is still being spoken, so it has to show up twice.
                settled = final or i + size < len(spoken) or clip.phrase in self.previous
                if not settled or self.player.muted:
                    continue
                said = " ".join(heard)
                log(f'[{self.label}] ▶ "{clip.phrase}" (gehört: "{said}") → {clip.path}')
                self.fired.append({"phrase": clip.phrase, "heard": said})
                self.player.play(clip)
                self.ignore_before = self.end
        self.previous = current


def housekeeping(config, listeners):
    was_in_call = None
    while True:
        config.refresh()
        try:
            output = subprocess.run(["pw-link", "-o", "-i", "-I"], capture_output=True, text=True, check=True).stdout
            ports = re.findall(r"^\s*(\d+)\s+(.+):([^:\n]+)$", output, re.MULTILINE)
            in_call = any(node == DISCORD for _, node, _ in ports)
            if in_call != was_in_call:
                log("Discord-Call erkannt, höre zu" if in_call else "Kein Discord-Call, höre nicht zu")
                was_in_call = in_call
            for listener in listeners:
                listener.link(ports, in_call)
        except (OSError, subprocess.CalledProcessError) as error:
            log(f"⚠ pw-link: {error}")
        time.sleep(1)


def load_model(name, **options):
    path = MODELS / name
    if not path.exists():
        sys.exit(f'Modell fehlt: {path}\nIn T3 Code unter Spracheingabe "Parakeet Ultra" herunterladen.')
    return transcribe_cpp.Model(path, **options)


def stop(*_):
    # A second Ctrl+C would interrupt the cleanup.
    for number in STOP_SIGNALS:
        signal.signal(number, signal.SIG_IGN)
    sys.exit(0)


def main():
    for number in STOP_SIGNALS:
        signal.signal(number, stop)

    transcribe_cpp.set_log_callback(None)
    speech = load_model("parakeet-ultra-Q8_0.gguf")
    vad = load_model("silero-vad-v6.2-F32.gguf", backend="cpu")
    asr = speech.session(n_threads=4)
    asr.run(bytes(MAX_WINDOW * SAMPLE_BYTES))
    log(f"Modell läuft auf {speech.backend}{' (Testmodus, spielt nichts ab)' if DRY_RUN else ''}")

    LOG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    config = Config()
    config.refresh()
    player = Player()
    listeners = [Listener(*source, vad.vad_session(n_threads=1), config, player) for source in SOURCES]
    threading.Thread(target=housekeeping, args=(config, listeners), daemon=True).start()
    try:
        while True:
            for listener in listeners:
                listener.step(asr)
            time.sleep(0.02)
    finally:
        for listener in listeners:
            if listener.recorder:
                listener.recorder.terminate()


if __name__ == "__main__":
    main()
