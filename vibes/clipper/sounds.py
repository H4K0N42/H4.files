import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

import audio
import library

RATE = 4000
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "clipper/sounds.npz"
NEEDLE = RATE
NEEDLES = 8
BLOCK = 1 << 16
MIN_MATCH = 0.75
QUIET = 50
LOCK = threading.Lock()


def load(path):
    try:
        return np.frombuffer(audio.ffmpeg("-i", path, "-vn", "-f", "s16le", "-ar", RATE, "-ac", 1, "-").stdout, np.int16)
    except subprocess.CalledProcessError:
        return np.zeros(0, np.int16)


def read_cache():
    try:
        with np.load(CACHE) as stored:
            sizes = stored["sizes"]
            parts = np.split(stored["samples"], np.cumsum(sizes)[:-1])
            return dict(zip(stored["keys"].tolist(), parts))
    except (OSError, ValueError, KeyError):
        return {}


def soundboard():
    """All clips of the soundboard; only new or changed ones have to be decoded."""
    keys = {f"{path}\n{path.stat().st_mtime_ns}": path for path, _ in library.names()}
    with LOCK:
        known = read_cache()
        missing = [key for key in keys if key not in known]
        if missing:
            with ThreadPoolExecutor(os.cpu_count()) as pool:
                known.update(zip(missing, pool.map(lambda key: load(keys[key]), missing)))
        sounds = [known[key] for key in keys]
        if missing:
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            draft = CACHE.with_name("new.npz")
            sizes = np.array([len(sound) for sound in sounds])
            np.savez(draft, keys=np.array(list(keys)), sizes=sizes, samples=np.concatenate(sounds))
            os.replace(draft, CACHE)
    return list(keys.values()), sounds


def brighten(sound):
    """Without this, low hums that sound alike in any recording would match each other."""
    sound = sound.astype(np.float32)
    return np.append(0, sound[1:] - 0.95 * sound[:-1]).astype(np.float32)


def needles(sound):
    """The loudest seconds of the passage, without their mean and with a length of one."""
    count = max(1, len(sound) // NEEDLE)
    cut = np.pad(brighten(sound), (0, max(0, NEEDLE - len(sound))))[: count * NEEDLE].reshape(count, NEEDLE)
    cut = cut - cut.mean(axis=1, keepdims=True)
    size = np.linalg.norm(cut, axis=1)
    chosen = [i for i in size.argsort()[::-1][:NEEDLES] if size[i] > QUIET * NEEDLE**0.5]
    return cut[chosen] / size[chosen, None]


def same(sound, limit=3):
    """Clips that contain the same recording, best match first. `sound` is stereo at the full rate."""
    speech = audio.ffmpeg(*audio.raw(), "-i", "-", "-f", "s16le", "-ar", RATE, "-ac", 1, "-", data=sound.tobytes())
    wanted = needles(np.frombuffer(speech.stdout, np.int16))
    paths, sounds = soundboard()
    if not len(wanted) or not paths:
        return []
    everything = np.pad(np.concatenate(sounds), (0, NEEDLE))
    ends = np.cumsum([len(part) for part in sounds])
    spectra = np.conj(np.fft.rfft(wanted, BLOCK))
    step = BLOCK - NEEDLE + 1
    best = np.zeros(len(paths))

    def compare(first):
        part = brighten(everything[first : first + BLOCK])
        energy = np.cumsum(np.pad(np.square(part, dtype=np.float64), (1, 0)))
        energy = np.sqrt(np.maximum(energy[NEEDLE:] - energy[:-NEEDLE], QUIET**2 * NEEDLE))
        score = np.abs(np.fft.irfft(np.fft.rfft(part, BLOCK) * spectra, BLOCK)[:, : len(energy)]).max(axis=0) / energy
        return first, score

    with ThreadPoolExecutor(4) as pool:
        for first, score in pool.map(compare, range(0, len(everything) - NEEDLE, step)):
            low, high = np.searchsorted(ends, [first, first + len(score) - 1], side="right")
            for i in range(low, min(high + 1, len(paths))):
                begin = max(0, ends[i] - len(sounds[i]) - first)
                here = score[begin : max(begin, ends[i] - first)]
                if len(here):
                    best[i] = max(best[i], here.max())
    order = best.argsort()[::-1][:limit]
    return [paths[i] for i in order if best[i] >= MIN_MATCH]
