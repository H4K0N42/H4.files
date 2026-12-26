import hashlib
import json
import urllib.error
import urllib.request
from dataclasses import dataclass

SERVER = "http://127.0.0.1:11434/api/chat"
MODEL = "qwen3.5:latest"
MOST = 5
MOST_AT_END = 2
MOST_BEFORE = 3
END_SECONDS = 20
LAST_SECONDS = 10
CLOSE = 4
MAX_SECONDS = 25
PAUSE = 0.7
MAX_LINE_WORDS = 15
TIMEOUT = 180
KEEP = "30m"
OPTIONS = {"num_ctx": 16384, "num_predict": 1500, "temperature": 0.3}

TRACKS = """The tracks: Game is the sound of the game, including friends in its voice chat. Discord is friends in a call. Mic is the user.
Speech recognition wrote the text, so words can be wrong. People talk over each other."""
RULES = """Rules:
- Start with the line that sets the joke up and end with the punchline or the reaction to it. Mostly that is 1 to 5 lines and 2 to 10 seconds.
- first_line and last_line are the numbers in front of the lines.
- The title is the funniest words of the passage, copied from it.
- The reason is one short English sentence."""
END_PROMPT = f"""You find the funny moment at the end of a recording of friends playing games, so that it can become a soundboard clip.
{TRACKS}

The user pressed the save button right after something funny, absurd or quotable was said. That moment is in the lines below, and it is nearly always in the last {LAST_SECONDS} seconds, so prefer the last lines.
Pick the one passage that made them press the button. Pick a second one only if it is just as good.

{RULES}"""
BEFORE_PROMPT = f"""You look for funny moments in a recording of friends playing games, so that they can become soundboard clips.
{TRACKS}

Most of a recording is ordinary talk. Pick only what is funny, absurd or quotable for somebody who hears nothing else of it: comebacks, absurd claims, misunderstandings, outbursts. Give at most {MOST_BEFORE} passages, the best one first. Give fewer, or none, if little stands out.

{RULES}"""
SCHEMA = {
    "type": "object",
    "properties": {
        "passages": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "first_line": {"type": "integer"},
                    "last_line": {"type": "integer"},
                    "title": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["first_line", "last_line", "title", "reason"],
            },
        }
    },
    "required": ["passages"],
}
VERSION = hashlib.sha256("\n".join((MODEL, str(OPTIONS), END_PROMPT, BEFORE_PROMPT)).encode()).hexdigest()[:12]


@dataclass
class Suggestion:
    start: float
    end: float
    title: str
    reason: str
    tracks: set

    def covers(self, moment):
        return self.start <= moment <= self.end


def to_lines(session):
    lines = []
    for track in session.spoken_tracks:
        line = []
        for word in session.words.get(track, []):
            if line:
                ended = line[-1][0][-1] in ".?!…" and len(line) > 1
                if ended or word[1] - line[-1][2] > PAUSE or len(line) >= MAX_LINE_WORDS:
                    lines.append((track, line))
                    line = []
            line.append(word)
        if line:
            lines.append((track, line))
    return sorted(lines, key=lambda line: line[1][0][1])


def describe(session, lines):
    text = []
    for track in session.spoken_tracks:
        if not any(line[0] == track for line in lines):
            text.append(f"{session.names[track]}: nobody speaks on this track")
    for number, (track, words) in enumerate(lines, 1):
        text.append(f"{number} [{words[0][1]:.1f} s] {session.names[track]}: {' '.join(word[0] for word in words)}")
    return "\n".join(text)


def request(timeout=TIMEOUT, **body):
    body = {"model": MODEL, "options": OPTIONS, "keep_alive": KEEP, "stream": False} | body
    call = urllib.request.Request(SERVER, json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(call, timeout=timeout) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"Ollama: {error.read().decode(errors='replace')[:200]}") from None
    except OSError as error:
        raise RuntimeError(f"Ollama does not answer ({error})") from None


def load():
    request(messages=[])


def unload():
    request(timeout=2, messages=[], keep_alive=0)


def ask(prompt, text):
    messages = [{"role": "system", "content": prompt}, {"role": "user", "content": text}]
    for _ in range(2):
        answer = request(messages=messages, format=SCHEMA, think=False)
        try:
            return json.loads(answer["message"]["content"])["passages"]
        except (ValueError, KeyError):
            # Now and then the model repeats itself until it hits the limit.
            continue
    raise RuntimeError(f"{MODEL} gave no usable answer")


def suggestion(lines, title, reason):
    end = max(words[-1][2] for _, words in lines)
    while len(lines) > 1 and end - lines[0][1][0][1] > MAX_SECONDS:
        lines = lines[1:]
    return Suggestion(lines[0][1][0][1], end, title, reason, {track for track, _ in lines})


def pick(session, prompt, lines, most):
    found = []
    for passage in ask(prompt, describe(session, lines))[:most]:
        if chosen := lines[max(1, passage["first_line"]) - 1 : passage["last_line"]]:
            found.append(suggestion(chosen, passage["title"], passage["reason"]))
    return found


def with_ending(lines, moment, found):
    """The last words before the user saved are the right ones more often than what the model picks."""
    last = [line for line in lines if line[1][-1][2] > moment - LAST_SECONDS]
    if not last:
        return found
    end = max(words[-1][2] for _, words in last)
    if close := [each for each in found if each.end >= end - CLOSE]:
        latest = max(close, key=lambda each: each.end)
        latest.tracks |= {track for track, words in last if words[-1][2] > latest.end}
        latest.end = end
        return found
    last = [line for line in last if all(line[1][0][1] >= each.end for each in found)] or last[-1:]
    title = " ".join(word[0] for _, words in last for word in words)
    return [suggestion(last, title, "The last words before you saved"), *found]


def find(session):
    lines = to_lines(session)
    found, rest, begin = [], list(lines), 0.0
    for _, moment in session.clips:
        begin = max(begin, moment - END_SECONDS)
        near = [line for line in rest if begin < line[1][-1][2] <= moment + 1]
        begin = moment
        if near:
            found = [*with_ending(near, moment, pick(session, END_PROMPT, near, MOST_AT_END)), *found]
            rest = [line for line in rest if line not in near]
    if len(rest) > 3:
        found += pick(session, BEFORE_PROMPT, rest, MOST_BEFORE)
    apart = []
    for each in found:
        if not any(each.start < other.end and each.end > other.start for other in apart):
            apart.append(each)
    return apart[:MOST]
