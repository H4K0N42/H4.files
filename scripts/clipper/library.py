import json
import os
import re
import tempfile
import unicodedata
from difflib import SequenceMatcher
from functools import cache
from pathlib import Path

import audio

ROOT = Path.home() / "Documents/Soundboard/Hagen"
INBOX = ROOT / "0cue"
TRIGGERS = Path.home() / "H4.files/scripts/autoclip/clips.json"
HIDDEN = {"0cue", "0not_active"}
MAX_NAME_BYTES = 200
SOUNDS = {".mp3", ".wav", ".m4a", ".ogg", ".opus", ".flac"}
MIN_SIMILARITY = 0.6
APOSTROPHES = re.compile("['’‘`´]")


def subfolders(folder):
    folders = [p for p in folder.iterdir() if p.is_dir() and not p.name.startswith(".") and p.name not in HIDDEN]
    return sorted(folders, key=lambda p: (-count_sounds(p), p.name.lower()))


def count_sounds(folder):
    return sum(Path(name).suffix.lower() in SOUNDS for _, _, names in os.walk(folder) for name in names)


def new_folder(parent, name):
    name = file_name(name)
    if not name:
        raise ValueError("The folder needs a name.")
    for folder in subfolders(parent):
        if folder.name.lower() == name.lower():
            return folder
    folder = parent / name
    try:
        folder.mkdir()
    except FileExistsError:
        raise ValueError(f"“{name}” already exists there.") from None
    return folder


def spoken_name(words):
    text = APOSTROPHES.sub("", unicodedata.normalize("NFC", " ".join(words)).lower())
    return " ".join(re.findall(r"[^\W_]+", text))


def people():
    return {"hagen", *(name.lower() for _, names, _ in os.walk(ROOT / "freunde") for name in names)}


def recent_folders(limit):
    clips = sorted(((path.stat().st_mtime, path.parent) for path, _ in names()), reverse=True)
    folders = dict.fromkeys(folder for _, folder in clips if not HIDDEN & set(folder.parts) and folder != ROOT)
    return list(folders)[:limit]


@cache
def name_words(stem):
    return spoken_name([stem]).split()


def names():
    for folder, _, files in os.walk(ROOT):
        for path in map(Path(folder).joinpath, files):
            if path.suffix.lower() in SOUNDS:
                yield path, name_words(path.stem)


def similar(words, limit=3):
    """The clips whose names come closest to the words, ignoring speakers that only the file name mentions."""
    if not words:
        return []
    speakers = people() - set(words)
    matcher = SequenceMatcher(None, autojunk=False)
    matcher.set_seq2(" ".join(words))
    found = []
    for path, name in names():
        matcher.set_seq1(" ".join(w for w in name if w not in speakers))
        if matcher.real_quick_ratio() >= MIN_SIMILARITY and matcher.quick_ratio() >= MIN_SIMILARITY:
            if (ratio := matcher.ratio()) >= MIN_SIMILARITY:
                found.append((ratio, path))
    return sorted(found, key=lambda match: -match[0])[:limit]


def search(text, limit=5):
    """Clips that contain every typed word, or its beginning, then those with a similar name."""
    words = spoken_name([text]).split()
    if not words:
        return []
    found = [(len(name), path) for path, name in names() if all(any(n.startswith(w) for n in name) for w in words)]
    exact = [path for _, path in sorted(found)[:limit]]
    if len(exact) == limit:
        return exact
    return [*exact, *(path for _, path in similar(words, limit) if path not in exact)][:limit]


def file_name(name):
    name = APOSTROPHES.sub("", unicodedata.normalize("NFC", name).strip().removesuffix(".mp3"))
    name = " ".join(re.sub(r"[^\w ]", " ", name).split())
    return name.encode()[:MAX_NAME_BYTES].decode(errors="ignore").strip()


def to_phrases(text):
    return [phrase for part in text.split(",") if (phrase := " ".join(part.split()))]


def key(phrase):
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFC", phrase).lower())


def check_triggers(phrases):
    if not phrases:
        return
    known = {}
    for level, value in json.loads(TRIGGERS.read_text(encoding="utf-8")).items():
        entries = value if isinstance(value, dict) else {level: value}
        known.update({tuple(key(phrase)): path for phrase, path in entries.items()})
    for phrase in phrases:
        words = tuple(key(phrase))
        if not words:
            raise ValueError(f"“{phrase}” contains no word.")
        if words in known:
            raise ValueError(f"“{phrase}” already plays “{known[words]}”.")


def add_triggers(phrases, clip):
    if not phrases:
        return
    entries = json.loads(TRIGGERS.read_text(encoding="utf-8"))
    for phrase in phrases:
        # Single words sound like too many others.
        level = "genau" if len(key(phrase)) == 1 else "normal"
        entries.setdefault(level, {})[phrase] = str(clip.relative_to(ROOT))
    draft = TRIGGERS.with_name(".clips.json.new")
    draft.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(draft, TRIGGERS)


def save(sound, folder, name, phrases):
    name = file_name(name)
    if not name:
        raise ValueError("The clip needs a name.")
    check_triggers(phrases)
    with tempfile.TemporaryDirectory(prefix="clipper-") as temporary:
        encoded = Path(temporary) / "clip.mp3"
        audio.encode(sound, encoded)
        number = 1
        while True:
            target = folder / (f"{name}.mp3" if number == 1 else f"{name} {number}.mp3")
            try:
                with open(target, "xb") as file:
                    file.write(encoded.read_bytes())
                break
            except FileExistsError:
                number += 1
    add_triggers(phrases, target)
    return target
