import json
import os
import re
from pathlib import Path

FILE = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "clipper/spelling.json"
WORD = re.compile(r"[^\W\d_]+")


def load(file=FILE):
    try:
        entries = json.loads(file.read_text(encoding="utf-8"))
        return {heard.lower(): meant for meant, variants in entries.items() for heard in variants}
    except (OSError, ValueError, AttributeError):
        return {}


def respell(text, rules):
    def meant(match):
        word = rules.get(match[0].lower(), match[0])
        return word[0].upper() + word[1:] if match[0][0].isupper() else word

    return WORD.sub(meant, text)


def write(text, file=FILE):
    file.parent.mkdir(parents=True, exist_ok=True)
    draft = file.with_suffix(".new")
    draft.write_text(text, encoding="utf-8")
    os.replace(draft, file)


def add(heard, meant, file=FILE):
    """Returns the old content of the file, for undo."""
    before = file.read_text(encoding="utf-8") if file.exists() else "{}\n"
    entries = json.loads(before)
    heard, variants = heard.lower(), {}
    for right, known in entries.items():
        variants[right] = [each for each in known if each.lower() != heard]
    # The word in the transcript may itself come from a rule. Then that rule was wrong and has to lead to the new word.
    wrong = [right for right in variants if right.lower() == heard and right != meant]
    inherited = [each for right in wrong for each in variants[right]]
    if meant.lower() in map(str.lower, inherited):
        for right in wrong:
            variants[right] = [each for each in variants[right] if each.lower() != meant.lower()]
    else:
        for right in wrong:
            del variants[right]
        variants[meant] = [*dict.fromkeys([*variants.get(meant, []), *inherited, heard])]
    lines = [f"  {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)}" for k, v in variants.items() if v]
    write("{\n" + ",\n".join(lines) + "\n}\n", file)
    return before
