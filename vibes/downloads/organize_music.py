#!/usr/bin/env python3
"""
Sortiert innerhalb von Downloads++/Music weiter, ohne rekursiv zu werden:

- Dateien, die kürzer als ein Schwellenwert sind (Standard: 20 Sekunden),
  werden als Soundeffekt eingestuft und nach Music/Soundeffekte/ verschoben.
  Die Dauer wird mit ffprobe (Teil von ffmpeg) ausgelesen, funktioniert
  für .mp3/.wav/.flac/.ogg/.m4a/.mid/... gleichermaßen.

Alles andere bleibt liegen. Dateien, deren Dauer sich nicht bestimmen
lässt, werden übersprungen (mit Warnung), statt geraten zu werden.
"""

import argparse
import shutil
import subprocess
from pathlib import Path

DEFAULT_DIR = Path.home() / "Downloads++" / "Music"
DEFAULT_THRESHOLD_SECONDS = 20.0


def get_duration_seconds(path: Path) -> float | None:
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None

    output = result.stdout.strip()
    if not output:
        return None
    try:
        return float(output)
    except ValueError:
        return None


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
    parser = argparse.ArgumentParser(description="Sortiert kurze Soundeffekte innerhalb von Music aus.")
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR, help="Music-Ordner (Standard: ~/Downloads++/Music)")
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD_SECONDS,
                         help=f"Schwellenwert in Sekunden (Standard: {DEFAULT_THRESHOLD_SECONDS})")
    parser.add_argument("--dry-run", action="store_true", help="Nur anzeigen, was passieren würde")
    args = parser.parse_args()

    if shutil.which("ffprobe") is None:
        raise SystemExit("ffprobe wurde nicht gefunden (Teil von ffmpeg). Bitte installieren.")

    base: Path = args.dir
    if not base.is_dir():
        raise SystemExit(f"Ordner existiert nicht: {base}")

    fx_dir = base / "Soundeffekte"

    moved = 0
    checked = 0
    unknown = 0

    for entry in sorted(base.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file():
            continue

        checked += 1
        duration = get_duration_seconds(entry)
        if duration is None:
            unknown += 1
            print(f"[?] Dauer nicht bestimmbar, übersprungen: {entry.name}")
            continue

        if duration > args.threshold:
            continue

        target = unique_target(fx_dir, entry.name)
        if args.dry_run:
            print(f"[dry-run] {entry.name} ({duration:.0f}s) -> {target.relative_to(base)}")
        else:
            fx_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(entry), str(target))
            print(f"{entry.name} ({duration:.0f}s) -> {target.relative_to(base)}")
        moved += 1

    print(f"\n{moved} Einträge {'würden verschoben (dry-run)' if args.dry_run else 'verschoben'} "
          f"({checked} Dateien geprüft, {unknown} ohne bestimmbare Dauer, Schwelle: {args.threshold:.0f}s).")


if __name__ == "__main__":
    main()
