import json
import os
from dataclasses import asdict
from pathlib import Path

import spelling
import suggest

# Raise this when the speech model changes, so that older texts are written again.
SPEECH = 2
FOLDER = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "clipper/clips"


def stamp(path):
    info = path.stat()
    return [path.name, info.st_size, info.st_mtime_ns]


def file_for(clip):
    return FOLDER / f"{clip.stem}.json"


def later_clips(clip):
    """The names of the clips that were joined with this one, first of its timeline, when it was stored."""
    try:
        stored = json.loads(file_for(clip).read_text(encoding="utf-8"))
        return [name for name, _, _ in stored["clips"][1:]] if stored["clips"][0] == stamp(clip) else []
    except (OSError, ValueError, KeyError, IndexError):
        return []


def restore(session):
    clips = [path for path, _ in session.clips]
    try:
        stored = json.loads(file_for(clips[0]).read_text(encoding="utf-8"))
        if stored["clips"] != [stamp(clip) for clip in clips]:
            return
        if stored.get("speech") != SPEECH:
            session.saved = stored["saved"]
            return
        rules = spelling.load()
        words = {
            int(track): [(spelling.respell(text, rules), start, end) for text, start, end in words]
            for track, words in stored["words"].items()
        }
        found = [suggest.Suggestion(**{**each, "tracks": set(each["tracks"])}) for each in stored["suggestions"] or []]
        session.words, session.saved = words, stored["saved"]
        if stored["asked"] == suggest.VERSION:
            session.suggestions, session.suggested_for = found, len(clips)
    except (OSError, ValueError, KeyError, TypeError):
        return


def store(session, unfinished):
    """`unfinished` are the tracks whose text does not cover the whole timeline yet."""
    asked = session.suggested_for == len(session.clips) and session.suggestions is not None
    asked = asked and not session.suggestion_error
    suggestions = [{**asdict(each), "tracks": sorted(each.tracks)} for each in session.suggestions or []]
    try:
        stored = {
            "clips": [stamp(path) for path, _ in session.clips],
            "speech": SPEECH,
            "words": {track: words for track, words in session.words.items() if track not in unfinished},
            "saved": session.saved,
            "asked": suggest.VERSION if asked else None,
            "suggestions": suggestions if asked else [],
        }
        FOLDER.mkdir(parents=True, exist_ok=True)
        draft = FOLDER / "draft"
        draft.write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")
        os.replace(draft, file_for(session.clips[0][0]))
    except OSError:
        return


def forget(session):
    file_for(session.clips[0][0]).unlink(missing_ok=True)


def prune(queue):
    present = {clip.stem for clip in queue}
    for file in FOLDER.glob("*.json"):
        if file.stem not in present:
            file.unlink(missing_ok=True)
