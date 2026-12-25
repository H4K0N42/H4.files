#!/usr/bin/env python3
"""
Sortiert innerhalb von Downloads++/Documents weiter, ohne rekursiv zu werden:

- .pdf                     -> Documents/PDF/
- .ppt, .pptx              -> Documents/Presentations/
- .xls, .xlsx, .csv        -> Documents/Spreadsheets/
- .doc, .docx, .odt, .rtf, .pages -> Documents/Word/
- .txt, .md                -> Documents/Text/
- .epub                    -> Documents/Ebooks/

Alles andere bleibt liegen. Schon einsortierte Dateien in den
Unterordnern werden bei erneutem Lauf nicht wieder angefasst.
"""

import argparse
import shutil
from pathlib import Path

DEFAULT_DIR = Path.home() / "Downloads++" / "Documents"

SUBCATEGORIES = {
    "PDF": [".pdf"],
    "Presentations": [".ppt", ".pptx"],
    "Spreadsheets": [".xls", ".xlsx", ".csv"],
    "Word": [".doc", ".docx", ".odt", ".rtf", ".pages"],
    "Text": [".txt", ".md"],
    "Ebooks": [".epub"],
}


def build_extension_map() -> dict:
    ext_map = {}
    for folder, extensions in SUBCATEGORIES.items():
        for ext in extensions:
            ext_map[ext] = folder
    return ext_map


def unique_target(dest_dir: Path, name: str) -> Path:
    target = dest_dir / name
    if not target.exists():
        return target
    stem, suffix = Path(name).stem, Path(name).suffix
    i = 2
    while True:
        candidate = dest_dir / f"{stem} ({i}){suffix}"
        if not candidate.exists():
            return candidate
        i += 1


def main():
    parser = argparse.ArgumentParser(description="Sortiert Documents nach Dateityp in Unterordner.")
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR, help="Documents-Ordner (Standard: ~/Downloads++/Documents)")
    parser.add_argument("--dry-run", action="store_true", help="Nur anzeigen, was passieren würde")
    args = parser.parse_args()

    base: Path = args.dir
    if not base.is_dir():
        raise SystemExit(f"Ordner existiert nicht: {base}")

    ext_map = build_extension_map()
    moved = 0

    for entry in sorted(base.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file():
            continue

        target_dir_name = ext_map.get(entry.suffix.lower())
        if target_dir_name is None:
            continue

        target_dir = base / target_dir_name
        target = unique_target(target_dir, entry.name)

        if args.dry_run:
            print(f"[dry-run] {entry.name} -> {target.relative_to(base)}")
        else:
            target_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(entry), str(target))
            print(f"{entry.name} -> {target.relative_to(base)}")
        moved += 1

    print(f"\n{moved} Einträge {'würden verschoben (dry-run)' if args.dry_run else 'verschoben'}.")


if __name__ == "__main__":
    main()
