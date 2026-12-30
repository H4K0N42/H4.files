#!/usr/bin/env python3
"""
Räumt ~/Downloads auf, ohne die Struktur dort zu verändern:

- Nur die oberste Ebene von Downloads wird angeschaut, nichts wird
  rekursiv durchsucht oder umsortiert.
- Lose DATEIEN werden nach Dateityp in ~/Downloads++/<Kategorie>/ verschoben.
- ORDNER werden als Ganzes (unverändert, nicht reingeschaut) nach
  ~/Downloads++/Directories/ verschoben.
- Dateien/Ordner, deren Endung (z.B. .sparkprofile) oder Name (z.B. "test",
  "asd", "temp", "untitled", ...) nach Müll aussieht, landen stattdessen in
  ~/Downloads++/Trash/ - unabhängig von ihrer sonstigen Kategorie.
- Downloads++ wird nur beschrieben, nie erneut gescannt oder umsortiert.
  Was du dort später von Hand verschiebst, bleibt so, wie du es hingelegt hast.
- Nichts wird überschrieben oder gelöscht: bei Namenskollisionen wird
  " (2)", " (3)", ... angehängt.
"""

import argparse
import json
import re
import shutil
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = SCRIPT_DIR / "sort_config.json"
DEFAULT_SOURCE = Path.home() / "Downloads"
DEFAULT_DEST = Path.home() / "Downloads++"


def load_config(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def build_extension_map(categories: dict) -> dict:
    ext_map = {}
    for category, extensions in categories.items():
        for ext in extensions:
            ext_map[ext.lower()] = category
    return ext_map


def classify_file(name: str, ext_map: dict, fallback: str) -> str:
    ext = Path(name).suffix.lower()
    return ext_map.get(ext, fallback)


def name_tokens(name: str) -> list:
    stem = Path(name).stem
    return [t for t in re.split(r"[^a-zA-Z]+", stem.lower()) if t]


def is_trash(name: str, is_dir: bool, trash_extensions: set, trash_keywords: set) -> bool:
    if not is_dir and Path(name).suffix.lower() in trash_extensions:
        return True
    return any(tok in trash_keywords for tok in name_tokens(name))


def unique_target(dest_dir: Path, name: str, is_dir: bool) -> Path:
    target = dest_dir / name
    if not target.exists():
        return target

    if is_dir:
        stem, suffix = name, ""
    else:
        stem, suffix = Path(name).stem, Path(name).suffix

    i = 2
    while True:
        candidate = dest_dir / f"{stem} ({i}){suffix}"
        if not candidate.exists():
            return candidate
        i += 1


def is_incomplete(name: str, incomplete_suffixes: list) -> bool:
    lower = name.lower()
    return any(lower.endswith(suf.lower()) for suf in incomplete_suffixes)


def main():
    parser = argparse.ArgumentParser(description="Sortiert die oberste Ebene von Downloads nach Downloads++.")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="Quellordner (Standard: ~/Downloads)")
    parser.add_argument("--dest", type=Path, default=DEFAULT_DEST, help="Zielordner (Standard: ~/Downloads++)")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="Pfad zur sort_config.json")
    parser.add_argument("--dry-run", action="store_true", help="Nur anzeigen, was passieren würde, nichts verschieben")
    args = parser.parse_args()

    config = load_config(args.config)
    ext_map = build_extension_map(config["categories"])
    fallback = config["fallback_category"]
    folder_bucket = config["folder_bucket"]
    incomplete_suffixes = config.get("incomplete_suffixes", [])
    trash_category = config.get("trash_category", "Trash")
    trash_extensions = {e.lower() for e in config.get("trash_extensions", [])}
    trash_keywords = {k.lower() for k in config.get("trash_name_keywords", [])}

    source: Path = args.source
    dest: Path = args.dest

    if not source.is_dir():
        raise SystemExit(f"Quellordner existiert nicht: {source}")

    dest.mkdir(parents=True, exist_ok=True)

    moved = 0
    skipped_incomplete = 0

    for entry in sorted(source.iterdir(), key=lambda p: p.name.lower()):
        name = entry.name

        if name.startswith("."):
            continue

        if entry.is_symlink():
            continue

        if entry.is_file() and is_incomplete(name, incomplete_suffixes):
            skipped_incomplete += 1
            continue

        if is_trash(name, entry.is_dir(), trash_extensions, trash_keywords):
            target_dir = dest / trash_category
        elif entry.is_dir():
            target_dir = dest / folder_bucket
        else:
            category = classify_file(name, ext_map, fallback)
            target_dir = dest / category

        target = unique_target(target_dir, name, entry.is_dir())

        if args.dry_run:
            print(f"[dry-run] {entry} -> {target}")
        else:
            target_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(entry), str(target))
            print(f"{entry} -> {target}")

        moved += 1

    print(f"\n{moved} Einträge {'würden verschoben (dry-run)' if args.dry_run else 'verschoben'}.")
    if skipped_incomplete:
        print(f"{skipped_incomplete} unvollständige Downloads übersprungen (.part/.crdownload/...).")


if __name__ == "__main__":
    main()
