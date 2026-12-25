import json
import sys
from pathlib import Path

import numpy as np
import transcribe_cpp

MODEL = Path.home() / ".t3/userdata/speech/models/parakeet-ultra-Q8_0.gguf"
RATE = 16000
FRAME = RATE // 5
SILENCE = 0.003


def chunks(audio):
    start = 0
    while len(audio) - start > 30 * RATE:
        window = audio[start + 20 * RATE : start + 30 * RATE]
        loudness = np.square(window[: len(window) // FRAME * FRAME].reshape(-1, FRAME)).mean(axis=1)
        cut = start + 20 * RATE + int(loudness.argmin()) * FRAME + FRAME // 2
        yield start, audio[start:cut]
        start = cut
    yield start, audio[start:]


def main():
    audio = np.frombuffer(sys.stdin.buffer.read(), np.float32)
    session = transcribe_cpp.Model(MODEL).session(n_threads=4)
    words = []
    for start, chunk in chunks(audio):
        if len(chunk) < RATE // 2 or np.abs(chunk).max() < SILENCE:
            continue
        offset = start / RATE
        for word in session.run(chunk.tobytes(), timestamps="word").words:
            if text := word.text.strip():
                words.append([text, offset + word.t0_ms / 1000, offset + word.t1_ms / 1000])
    json.dump(words, sys.stdout)


if __name__ == "__main__":
    main()
