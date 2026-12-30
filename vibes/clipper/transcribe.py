import json
import os
import sys
from functools import cache
from itertools import groupby
from pathlib import Path

import numpy as np
import transcribe_cpp

DATA = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
MODEL = DATA / "clipper/cohere-transcribe-2.0.gguf"
FALLBACK = Path.home() / ".t3/userdata/speech/models/parakeet-ultra-Q8_0.gguf"
RATE = 16000
FRAME = RATE // 5
SILENCE = 0.003
MAX_REPEATS = 12


def chunks(audio):
    start = 0
    while len(audio) - start > 30 * RATE:
        window = audio[start + 20 * RATE : start + 30 * RATE]
        loudness = np.square(window[: len(window) // FRAME * FRAME].reshape(-1, FRAME)).mean(axis=1)
        cut = start + 20 * RATE + int(loudness.argmin()) * FRAME + FRAME // 2
        yield start, audio[start:cut]
        start = cut
    yield start, audio[start:]


@cache
def session(model):
    return transcribe_cpp.Model(model).session(n_threads=4)


def run(model, chunk):
    return session(model).run(chunk.tobytes(), timestamps="word").words


def stuck(words):
    return any(len(list(same)) > MAX_REPEATS for _, same in groupby(word.text.strip(" .,!?").lower() for word in words))


def listen(chunk):
    if not MODEL.exists():
        return run(FALLBACK, chunk)
    try:
        words = run(MODEL, chunk)
        failed = stuck(words)
    except transcribe_cpp.OutputTruncated as error:
        words, failed = error.partial_result.words if error.partial_result else [], True
    # The model sometimes repeats one word until it hits its limit.
    return run(FALLBACK, chunk) if failed and FALLBACK.exists() else words


def main():
    audio = np.frombuffer(sys.stdin.buffer.read(), np.float32)
    words = []
    for start, chunk in chunks(audio):
        if len(chunk) < RATE // 2 or np.abs(chunk).max() < SILENCE:
            continue
        offset = start / RATE
        for word in listen(chunk):
            if text := word.text.strip():
                words.append([text, offset + word.t0_ms / 1000, offset + word.t1_ms / 1000])
    json.dump(words, sys.stdout)


if __name__ == "__main__":
    main()
