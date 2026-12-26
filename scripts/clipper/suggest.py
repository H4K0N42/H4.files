import hashlib
import json
import subprocess
from dataclasses import dataclass

MODEL = "claude-opus-5-6"
EFFORT = "low"
MOST = 5
PAUSE = 0.7
MAX_LINE_WORDS = 15
TIMEOUT = 180
SPEAKERS = {
    "Game": "the sound of the game, including friends who talk in its voice chat",
    "Discord": "friends in the Discord call",
    "Mic": "the user",
}
PROMPT = f"""You help somebody cut short clips for their soundboard out of recordings of an evening of gaming with friends.
You get the transcript of a recording as numbered lines, each with its time and the audio track it was heard on.
Speech recognition wrote it, so words can be wrong, and people often talk over each other.

Pick the passages they would most likely want to keep: funny, absurd or quotable lines, comebacks, misunderstandings,
outbursts, and short exchanges with a punchline. A good passage makes sense or is funny without the rest, and usually
lasts 2 to 12 seconds. Include the line that sets up a joke if it needs one, and leave out filler before and after.

They saved the recording right after something worth keeping happened, so the last 30 seconds nearly always contain it.
Work out what it was and include it, even if the words alone look plain. Then look at the rest too, but only pick
something from there if it is good on its own.

Give at most {MOST} passages, the best one first, and fewer or none if little stands out. Passages must not overlap.
The title is a few of the spoken words, in their language. The reason is one short English sentence."""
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
                "additionalProperties": False,
            },
        }
    },
    "required": ["passages"],
    "additionalProperties": False,
}

VERSION = hashlib.sha256("\n".join((MODEL, EFFORT, PROMPT)).encode()).hexdigest()[:12]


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
    text = ["Tracks:"]
    for track in session.spoken_tracks:
        name = session.names[track]
        count = sum(line[0] == track for line in lines)
        about = f" ({SPEAKERS[name]})" if name in SPEAKERS else ""
        text.append(f"- {name}{about}: {f'{count} lines' if count else 'nobody speaks here'}")
    text.append(f"\nThe recording lasts {session.duration:.0f} seconds.")
    for _, moment in session.clips[:-1]:
        text.append(f"It was also saved at {moment:.0f} s, so something may have happened right before that.")
    text.append("\nTranscript:")
    for number, (track, words) in enumerate(lines, 1):
        text.append(f"{number} [{words[0][1]:.1f} s] {session.names[track]}: {' '.join(word[0] for word in words)}")
    return "\n".join(text)


def ask(text):
    command = ["claude", "-p", "--model", MODEL, "--effort", EFFORT, "--system-prompt", PROMPT]
    command += ["--safe-mode", "--tools", "", "--strict-mcp-config", "--no-session-persistence"]
    command += ["--output-format", "json", "--json-schema", json.dumps(SCHEMA)]
    try:
        done = subprocess.run(command, input=text, capture_output=True, text=True, timeout=TIMEOUT, cwd="/")
    except FileNotFoundError:
        raise RuntimeError("Claude Code is not installed") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError("Claude took too long") from None
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        raise RuntimeError(done.stderr.strip()[-200:] or "Claude gave no answer") from None
    if answer.get("is_error") or "structured_output" not in answer:
        raise RuntimeError(str(answer.get("result") or "Claude gave no answer")[:200])
    return answer["structured_output"]["passages"]


def find(session):
    lines = to_lines(session)
    if not lines:
        return []
    found = []
    for passage in ask(describe(session, lines))[:MOST]:
        chosen = lines[max(1, passage["first_line"]) - 1 : passage["last_line"]]
        if not chosen:
            continue
        start = chosen[0][1][0][1]
        end = max(words[-1][2] for _, words in chosen)
        if any(start < other.end and end > other.start for other in found):
            continue
        found.append(Suggestion(start, end, passage["title"], passage["reason"], {track for track, _ in chosen}))
    return found
