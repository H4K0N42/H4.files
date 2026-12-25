import json
import os
from difflib import SequenceMatcher
from pathlib import Path

import library

FILE = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "clipper/corrections.json"
APPLY_FROM = 2
MAX_WORDS = 3
MIN_SIMILARITY = 0.5


def similarity(heard, meant):
    return SequenceMatcher(None, "".join(heard), "".join(meant), False).ratio()


def sounds_like_any(word, heard):
    return any(similarity((other,), (word,)) >= MIN_SIMILARITY for other in heard)


def spans(words):
    return [words[i : i + size] for size in range(1, MAX_WORDS + 1) for i in range(len(words) - size + 1)]


def pair_up(heard, meant):
    if len(heard) == len(meant):
        pairs = [((x,), (y,)) for x, y in zip(heard, meant)]
    else:
        # A neighbouring word may have been cut along with the correction, so only the closest part counts.
        pairs = [max(((x, y) for x in spans(heard) for y in spans(meant)), key=lambda pair: similarity(*pair))]
    return [pair for pair in pairs if similarity(*pair) >= MIN_SIMILARITY]


class Corrections:
    """Misheard words and what the user turned them into, with how often that was confirmed."""

    def __init__(self, file=FILE):
        self.file = file
        self.rules = {}
        if file.exists():
            entries = json.loads(file.read_text(encoding="utf-8"))
            self.rules = {tuple(e["heard"].split()): (tuple(e["meant"].split()), e["count"]) for e in entries}

    def apply(self, words):
        result, used, i = [], [], 0
        while i < len(words):
            for size in range(MAX_WORDS, 0, -1):
                heard = tuple(words[i : i + size])
                meant, count = self.rules.get(heard, ((), 0))
                if len(heard) == size and count >= APPLY_FROM:
                    result += meant
                    used.append((" ".join(heard), " ".join(meant), count))
                    i += size
                    break
            else:
                result.append(words[i])
                i += 1
        return " ".join(result), used

    def learn(self, words, name, people=frozenset()):
        """Compare what was heard with the saved name. Added or removed words say nothing about mishearing,
        and neither do the speakers that get noted between the words."""
        final = library.spoken_name([name]).split()
        for kind, a, b, c, d in SequenceMatcher(None, words, final, False).get_opcodes():
            heard = tuple(words[a:b])
            meant = tuple(w for w in final[c:d] if w not in people or sounds_like_any(w, heard))
            if kind == "equal":
                self._reject(heard)
            elif kind == "replace" and meant:
                pairs = pair_up(heard, meant)
                self._reject(heard, keep=dict(pairs))
                for pair in pairs:
                    self._confirm(*pair)

    def _reject(self, words, keep={}):
        for heard in spans(words):
            if heard in self.rules and keep.get(heard) != self.rules[heard][0]:
                del self.rules[heard]

    def _confirm(self, heard, meant):
        _, count = self.rules.get(heard, (meant, 0))
        self.rules[heard] = (meant, count + 1)

    def save(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        ordered = sorted(self.rules.items(), key=lambda rule: (-rule[1][1], rule[0]))
        entries = [{"heard": " ".join(h), "meant": " ".join(m), "count": n} for h, (m, n) in ordered]
        draft = self.file.with_suffix(".new")
        draft.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(draft, self.file)
