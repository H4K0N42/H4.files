import json
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import numpy as np

RATE = 48000
ENV_RATE = 100
ENV_STEP = RATE // ENV_RATE
TRACK_NAMES = ["All", "Game", "Discord", "Mic"]
GAME, DISCORD, MICROPHONE = 1, 2, 3
# Decoded tracks can exceed full scale, so they are stored quieter.
HEADROOM = 0.5
FULL_SCALE = 32768 * HEADROOM
KEPT = "_behalten"
LOUDNESS = -16
LIMIT_DB = -1.5
LEAD = 0.06
SILENCE = 0.003


def ffmpeg(*args, data=None):
    return subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-y", *map(str, args)],
        input=data,
        stdin=subprocess.DEVNULL if data is None else None,
        capture_output=True,
        check=True,
    )


def raw(rate=RATE, channels=2):
    return ["-f", "f32le", "-ar", rate, "-ac", channels]


def decode(path):
    probe = ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0"]
    count = len(subprocess.run([*probe, path], capture_output=True, text=True, check=True).stdout.split())
    if not count:
        raise ValueError("no audio track")
    with tempfile.TemporaryDirectory(prefix="clipper-") as folder:
        files = [Path(folder) / str(i) for i in range(count)]
        outputs = []
        for i, file in enumerate(files):
            outputs += ["-map", f"0:a:{i}", "-af", f"volume={HEADROOM}", "-f", "s16le", "-ar", RATE, "-ac", 2, file]
        ffmpeg("-i", path, *outputs)
        tracks = [np.fromfile(file, np.int16).reshape(-1, 2) for file in files]
    length = max(map(len, tracks))
    tracks = [np.pad(track, ((0, length - len(track)), (0, 0))) for track in tracks]
    if count == len(TRACK_NAMES):
        tracks[1:] = [delay(track, find_delay(tracks[0], track)) for track in tracks[1:]]
    return [on_disk(track) for track in tracks]


def on_disk(track):
    """A clip takes 140 MB, too much to keep many of them in memory. The nameless file goes away with the array."""
    with tempfile.TemporaryFile(prefix="clipper-", dir="/var/tmp") as file:
        track.tofile(file)
        file.flush()
        return np.memmap(file, track.dtype, "r", shape=track.shape)


def find_delay(everything, track):
    """The recorder starts its tracks up to 0.2 s apart. "All" contains the others, so it shows by how much."""
    size, slack = 10 * RATE, RATE // 2
    frames = (len(track) - 2 * slack) // size
    if frames < 1:
        return 0
    region = track[slack : slack + frames * size].astype(np.float32).mean(axis=1).reshape(frames, size)
    energy = np.square(region).sum(axis=1)
    for frame in energy.argsort()[::-1][:3]:
        if energy[frame] < 100 * size:
            break
        needle, first = region[frame], frame * size
        hay = everything[first : first + size + 2 * slack].astype(np.float32).mean(axis=1)
        n = 1 << (len(hay) + size - 1).bit_length()
        score = np.fft.irfft(np.fft.rfft(hay, n) * np.conj(np.fft.rfft(needle, n)), n)[: 2 * slack + 1]
        if 0.8 < score.max() / energy[frame] < 1.25:
            return int(score.argmax()) - slack
    return 0


def delay(track, samples):
    if samples >= 0:
        return np.pad(track, ((samples, 0), (0, 0)))[: len(track)]
    return np.pad(track, ((0, -samples), (0, 0)))[-samples:]


def heard(tracks):
    """Without the tracks that are being subtracted, which are written as negative numbers."""
    return {track for track in tracks if track >= 0}


def audible(enabled, track, combined):
    return -track not in enabled if combined and track and 0 in enabled else track in enabled


def switched(enabled, track, on, combined):
    """`combined` tells that track 0 is "All", which already contains the others."""
    if combined and track == 0:
        return {0} if on else heard(enabled) - {0}
    if combined and 0 in enabled:
        return enabled - {-track} if on else enabled | {-track}
    return enabled | {track} if on else enabled - {track}


def spans(start, end, enabled, zones):
    """Splits a stretch of time wherever another set of tracks applies."""
    parts = []
    for first, last, tracks in [*sorted(zones, key=lambda zone: zone[0]), (end, end, enabled)]:
        first, last = max(first, start), min(last, end)
        if first > start:
            parts.append((start, first, set(enabled)))
        if last > first:
            parts.append((first, last, set(tracks)))
        start = max(start, last)
    return parts


def load(path):
    return np.frombuffer(ffmpeg("-i", path, "-vn", *raw(), "-").stdout, np.float32).reshape(-1, 2)


def end_time(path):
    try:
        return datetime.strptime(path.stem.removesuffix(KEPT), "Replay_%Y-%m-%d_%H-%M-%S").timestamp()
    except ValueError:
        return path.stat().st_mtime


def time_span(path):
    probe = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]
    try:
        duration = float(subprocess.run(probe, capture_output=True, text=True).stdout)
    except ValueError:
        duration = 0
    end = end_time(path)
    return end - duration, end


def time_spans(paths):
    with ThreadPoolExecutor(8) as pool:
        return dict(zip(paths, pool.map(time_span, paths)))


def next_to_load(spans):
    """The newest clip, or the first one of the overlapping clips that lead up to it."""
    chosen = max(spans, key=lambda path: spans[path][1])
    while earlier := [p for p in spans if spans[p][0] < spans[chosen][0] < spans[p][1]]:
        chosen = min(earlier, key=lambda path: spans[path][0])
    return chosen


def envelope(track):
    usable = track[: len(track) // ENV_STEP * ENV_STEP].astype(np.float32)
    if track.dtype == np.int16:
        usable /= FULL_SCALE
    return np.abs(usable).reshape(-1, ENV_STEP * 2).max(axis=1)


def kept(start, end, cuts):
    parts = []
    for a, b in sorted(cuts):
        if a > start:
            parts.append((start, min(a, end)))
        start = max(start, b)
    parts.append((start, end))
    return [(a, b) for a, b in parts if b - a > 0.001]


def without(cuts, regions):
    """The cuts minus the regions; slivers too small to grab disappear as well."""
    for low, high in regions:
        cuts = [part for a, b in cuts for part in ((a, min(b, low)), (max(a, high), b))]
        cuts = [(a, b) for a, b in cuts if b - a > 0.04]
    return sorted(set(cuts))


def after(parts, moment):
    return [(max(start, moment), end) for start, end in parts if end > moment]


def quiet_limit(env):
    return max(0.005, float(env.max()) * 0.05)


def quiet_edges(env):
    """Seconds of near silence before the first and after the last sound."""

    def lead(part):
        loud = part > quiet_limit(part[:ENV_RATE])
        return float(loud.argmax()) / ENV_RATE if loud.any() else 0.0

    return (lead(env), lead(env[::-1])) if len(env) else (0.0, 0.0)


def neighbour_tail(env, word):
    """Seconds at the start of `env` that still belong to the word before the one expected at `word` seconds."""
    word = round(word * ENV_RATE)
    if len(env) < word + 20 or env[:3].max() <= quiet_limit(env[word : word + ENV_RATE]):
        return 0.0
    env = np.max([env[i : len(env) - 2 + i] for i in range(3)], axis=0)
    rise = 0.3 * env[word + 5 : word + 60].max()
    top = 0
    # The previous word has to fade by then; a later dip is more likely a stop consonant inside the word itself.
    for i in range(word + 9):
        top = max(top, env[i])
        if env[i] > 0.6 * top:
            continue
        low = i
        for j in range(i, min(word + 35, len(env))):
            if env[j] < env[low]:
                low = j
            elif env[j] >= max(rise, 1.7 * env[low]):
                return (low + 1) / ENV_RATE
    return 0.0


class Session:
    """Clips that overlap in time, joined into one timeline. All times are seconds from its start."""

    def __init__(self, path, tracks, end):
        self.tracks = tracks
        self.start = end - len(tracks[0]) / RATE
        self.clips = [(path, self.duration)]
        self.names = TRACK_NAMES if len(tracks) == len(TRACK_NAMES) else [f"Track {i + 1}" for i in range(len(tracks))]
        self.words = {}
        self.envelopes = [envelope(track) for track in tracks]
        call = self.names is TRACK_NAMES and self.envelopes[DISCORD].max() > 0.02
        self.enabled = {DISCORD, MICROPHONE} if call else {0}
        self.passages = []
        self.suggestions = None
        self.suggested_for = 0
        self.suggestion_error = ""

    @property
    def spoken_tracks(self):
        """Without "All", which only repeats the others."""
        return [GAME, DISCORD, MICROPHONE] if self.names is TRACK_NAMES else list(range(len(self.tracks)))

    @property
    def duration(self):
        return len(self.tracks[0]) / RATE

    def covers(self, moment):
        return self.start <= moment < self.start + self.duration

    def overlaps(self, tracks, end):
        return len(tracks) == len(self.tracks) and self.covers(end - len(tracks[0]) / RATE)

    def extended(self, path, tracks, end):
        """The values that `vars(self)` needs to include another clip. Slow, so it changes nothing itself."""
        begin = self._align(tracks, round((end - self.start) * RATE) - len(tracks[0]))
        tail = len(self.tracks[0]) - begin
        clips = [*self.clips, (path, (begin + len(tracks[0])) / RATE)]
        tracks = [on_disk(np.concatenate([old, new[tail:]])) for old, new in zip(self.tracks, tracks)]
        return {"clips": clips, "tracks": tracks, "envelopes": [envelope(track) for track in tracks]}

    def _align(self, tracks, expected):
        # File names only have full seconds, so the shared audio decides the exact offset.
        size, slack = 5 * RATE, 4 * RATE
        overlap = len(self.tracks[0]) - expected
        expected = min(expected, len(self.tracks[0]))
        if overlap < size + 2 * slack:
            return expected
        frames = (overlap - 2 * slack) // size
        best = None
        for i, track in enumerate(tracks):
            region = track[slack : slack + frames * size].astype(np.float32).mean(axis=1).reshape(frames, size)
            energy = np.square(region).mean(axis=1)
            frame = int(energy.argmax())
            if best is None or energy[frame] > best[0]:
                best = energy[frame], i, slack + frame * size
        energy, i, position = best
        if energy < 100:
            return expected
        needle = tracks[i][position : position + size].astype(np.float32).mean(axis=1)
        first = max(0, expected + position - slack)
        hay = self.tracks[i][first : expected + position + size + slack].astype(np.float32).mean(axis=1)
        n = 1 << (len(hay) + size - 1).bit_length()
        score = np.fft.irfft(np.fft.rfft(hay, n) * np.conj(np.fft.rfft(needle, n)), n)[: len(hay) - size + 1]
        shift = int(score.argmax())
        match = hay[shift : shift + size]
        similarity = score[shift] / (np.linalg.norm(match) * np.linalg.norm(needle) + 1)
        return min(first + shift - position, len(self.tracks[0])) if similarity > 0.7 else expected

    def own_words(self):
        """What the user said themselves in "All". The louder one of microphone and Discord tells."""
        words = self.words.get(0, [])
        if self.names is not TRACK_NAMES:
            return set()

        own = []
        for word in words:
            microphone, discord = self._level(MICROPHONE, word), self._level(DISCORD, word)
            # The model often starts a sentence too early, where nobody is audible yet.
            unclear = microphone < 0.01 and discord < 0.01 and self.envelopes[DISCORD].max() > 0.02
            own.append(None if unclear else microphone > max(0.01, discord))
        for i in reversed(range(len(words) - 1)):
            if own[i] is None and words[i + 1][1] - words[i][2] < 0.7:
                own[i] = own[i + 1]
        for i in range(1, len(words) - 1):
            close = words[i + 1][1] - words[i][2] < 0.3 and words[i][1] - words[i - 1][2] < 0.3
            if close and own[i - 1] == own[i + 1]:
                own[i] = own[i - 1]
        return {word for word, mine in zip(words, own) if mine}

    def _level(self, track, word):
        first, last = round(word[1] * ENV_RATE), round(word[2] * ENV_RATE)
        part = self.envelopes[track][first : max(last, first + 8)]
        return float(np.sqrt(np.square(part).mean())) if len(part) else 0.0

    def sources(self, track):
        """The track each word comes from. For "All" the levels of the others tell."""
        words = self.words.get(track, [])
        if self.names is not TRACK_NAMES or track:
            return dict.fromkeys(words, track)
        own, source, found = self.own_words(), 0, {}
        for word in reversed(words):
            game, discord = self._level(GAME, word), self._level(DISCORD, word)
            # The game is hardly ever silent, so a voice in Discord counts even if it is quieter.
            if discord > max(0.01, 0.3 * game):
                source = DISCORD
            elif game > 0.01:
                source = GAME
            found[word] = MICROPHONE if word in own else source
        return found

    def muted_words(self, enabled):
        return self.own_words() if -MICROPHONE in enabled else set()

    def mix(self, start, end, enabled, cuts=(), zones=()):
        if not cuts:
            return self._mix_zones(start, end, enabled, zones)
        parts = [self._mix_zones(a, b, enabled, zones) for a, b in kept(start, end, cuts)]
        ramp = np.linspace(0, 1, RATE // 200, dtype=np.float32)[:, None]
        for before, after in zip(parts, parts[1:]):
            size = min(len(ramp), len(before), len(after))
            before[len(before) - size :] *= ramp[:size][::-1]
            after[:size] *= ramp[:size]
        return np.concatenate(parts) if parts else np.zeros((0, 2), np.float32)

    def _mix_zones(self, start, end, enabled, zones):
        parts = spans(start, end, enabled, zones)
        if len(parts) < 2:
            return self._mix(start, end, parts[0][2] if parts else enabled)
        mixed = self._mix(start, end, parts[0][2])
        ramp = RATE // 100
        for first, _, tracks in parts[1:]:
            offset = round(first * RATE) - round(start * RATE)
            rest = self._mix(first, end, tracks)[: len(mixed) - offset]
            size = min(ramp, len(rest))
            gain = np.linspace(0, 1, size, dtype=np.float32)[:, None]
            rest[:size] = rest[:size] * gain + mixed[offset : offset + size] * (1 - gain)
            mixed[offset : offset + len(rest)] = rest
        return mixed

    def _mix(self, start, end, enabled):
        first, last = max(0, round(start * RATE)), round(end * RATE)
        parts = [
            self.tracks[abs(i)][first:last].astype(np.float32) / (FULL_SCALE if i >= 0 else -FULL_SCALE)
            for i in sorted(enabled)
        ]
        return sum(parts) if parts else np.zeros((max(0, last - first), 2), np.float32)

    def snap(self, start, end, enabled, first, last):
        """The model's word times are often up to a second off, so move both edges to the actual sound."""

        def sound():
            if min(enabled) < 0:
                return envelope(self.mix(start, end, enabled))
            return np.max([self.envelopes[i][round(start * ENV_RATE) : round(end * ENV_RATE)] for i in enabled], axis=0)

        first_word_end, last_word_start = first[2], last[1]
        env = sound()
        start += neighbour_tail(env, max(0, first[1] - start))
        end -= neighbour_tail(env[::-1], max(0, end - last[2]))
        env = sound()
        before, after = quiet_edges(env)
        begin = min(start + max(0, before - LEAD), max(start, first_word_end - LEAD))
        finish = max(end - max(0, after - LEAD), min(end, last_word_start + LEAD))
        return (begin, finish) if finish - begin > 2 * LEAD else (start, end)

    def transcribe(self, track, since):
        """Transcribe from `since`, moved back to the last pause so that no word is cut in half."""
        if self.envelopes[track].max() < SILENCE:
            return []
        known = self.words.get(track, [])
        cut = 0.0
        for before, word in zip(known, known[1:]):
            if word[1] - before[2] > 0.5 and word[1] < since - 1:
                cut = word[1] - 0.2
        data = self.mix(cut, self.duration, {track}).tobytes()
        speech = ffmpeg(*raw(), "-i", "-", *raw(16000, 1), "-", data=data).stdout
        worker = ["nice", sys.executable, Path(__file__).with_name("transcribe.py")]
        output = subprocess.run(worker, input=speech, capture_output=True, check=True).stdout
        fresh = [(text, t0 + cut, t1 + cut) for text, t0, t1 in json.loads(output)]
        return [word for word in known if word[1] < cut] + fresh


def loudness(data):
    log = ffmpeg(*raw(), "-i", "-", "-af", "ebur128", "-f", "null", "-", data=data).stderr.decode()
    found = re.findall(r"^\s+I:\s+(-?[\d.]+) LUFS", log, re.MULTILINE)
    return float(found[-1]) if found else -70.0


def fades(audio, longest):
    """Seconds of fade in and out, short enough to stay off the first and last word after a pause."""
    longest = min(longest, len(audio) / RATE / 4)
    return [min(longest, quiet) if quiet >= 0.04 else longest for quiet in quiet_edges(envelope(audio))]


def limit(audio, ceiling):
    """Turns loud spots down slowly, since a fast limiter follows the single sound waves and distorts voices."""
    size, reach = RATE // 1000, 80
    count = -(-len(audio) // size)
    peaks = np.abs(np.pad(audio, ((0, count * size - len(audio)), (0, 0))).reshape(count, size * 2)).max(axis=1)
    if not count or peaks.max() <= ceiling:
        return audio
    needed = np.pad(np.minimum(1, ceiling / np.maximum(peaks, 1e-9)), 2 * reach + 1, mode="edge")
    lowest = np.lib.stride_tricks.sliding_window_view(needed, 2 * reach + 3).min(axis=1)
    window = np.hanning(2 * reach + 1)
    gain = np.convolve(lowest, window / window.sum(), "valid")
    audio = audio.copy()
    turned = np.flatnonzero(np.diff(np.pad(gain[:count] < 0.9999, 2).astype(int)))
    for first, last in zip(turned[::2], turned[1::2]):
        part = slice(max(0, first - 2) * size, min(last * size, len(audio)))
        places = (np.arange(part.start, part.stop) + 0.5) / size - 0.5
        audio[part] *= np.interp(places, np.arange(count), gain[:count]).astype(np.float32)[:, None]
    return audio


def render(audio, fade):
    """The Audacity macro Fclipedit, followed by fades."""
    if not len(audio) or np.abs(audio).max() < 0.001:
        raise ValueError("There is nothing to hear on the chosen tracks here.")
    audio = (audio - audio.mean(axis=0)).astype(np.float32)
    level = loudness(audio.tobytes())
    if level <= -69:
        level = 20 * np.log10(np.sqrt(np.square(audio).mean()))
    duration = len(audio) / RATE
    audio = limit(audio * 10 ** ((LOUDNESS - level) / 20), 10 ** (LIMIT_DB / 20))
    if fade > 0:
        fade_in, fade_out = fades(audio, fade)
        moments = np.arange(len(audio), dtype=np.float32) / RATE
        audio *= np.interp(moments, (0, fade_in, duration - fade_out, duration), (0, 1, 1, 0))[:, None]
    return audio.astype(np.float32)


def encode(audio, path):
    ffmpeg(*raw(), "-i", "-", "-c:a", "libmp3lame", "-b:a", "320k", path, data=audio.tobytes())
