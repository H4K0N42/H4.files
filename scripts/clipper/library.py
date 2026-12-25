import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path

import audio

ROOT = Path.home() / "Documents/Soundboard/Hagen"
INBOX = ROOT / "0cue"
TRIGGERS = Path.home() / "H4.files/scripts/autoclip/clips.json"
HIDDEN = {"0cue", "0not_active"}
MAX_NAME_BYTES = 200


def subfolders(folder):
    folders = [p for p in folder.iterdir() if p.is_dir() and not p.name.startswith(".") and p.name not in HIDDEN]
    return sorted(folders, key=lambda p: p.name.lower())


def new_folder(parent, name):
    name = file_name(name)
    if not name:
        raise ValueError("Der Ordner braucht einen Namen.")
    for folder in subfolders(parent):
        if folder.name.lower() == name.lower():
            return folder
    folder = parent / name
    try:
        folder.mkdir()
    except FileExistsError:
        raise ValueError(f"„{name}“ gibt es dort schon.") from None
    return folder


def spoken_name(words):
    text = unicodedata.normalize("NFC", " ".join(words)).lower()
    return " ".join(re.findall(r"[^\W_]+(?:['’-][^\W_]+)*", text))


def file_name(name):
    name = re.sub(r"[/\x00-\x1f]", " ", unicodedata.normalize("NFC", name))
    name = " ".join(name.split()).removesuffix(".mp3").strip(" .-")
    return name.encode()[:MAX_NAME_BYTES].decode(errors="ignore").strip()


def to_phrases(text):
    return [phrase for part in text.split(",") if (phrase := " ".join(part.split()))]


def key(phrase):
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFC", phrase).lower())


def check_triggers(phrases):
    if not phrases:
        return
    known = {tuple(key(phrase)): path for phrase, path in json.loads(TRIGGERS.read_text(encoding="utf-8")).items()}
    for phrase in phrases:
        words = tuple(key(phrase))
        if not words:
            raise ValueError(f"„{phrase}“ enthält kein Wort.")
        if words in known:
            raise ValueError(f"„{phrase}“ spielt schon „{known[words]}“ ab.")


def add_triggers(phrases, clip):
    if not phrases:
        return
    entries = json.loads(TRIGGERS.read_text(encoding="utf-8"))
    entries.update({phrase: str(clip.relative_to(ROOT)) for phrase in phrases})
    draft = TRIGGERS.with_name(".clips.json.new")
    draft.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(draft, TRIGGERS)


def save(sound, folder, name, phrases):
    name = file_name(name)
    if not name:
        raise ValueError("Der Clip braucht einen Namen.")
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
