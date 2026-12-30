#!/usr/bin/env python3
"""
Sortiert innerhalb von Downloads++/Images weiter, ohne rekursiv zu werden:

- *.png mit den Standard-Minecraft-Skin-Maßen (64x64 oder das alte
  64x32-Format) -> Images/Minecraft-Skins/

Alle anderen Bilder bleiben unangetastet liegen. Schon einsortierte
Skins in Minecraft-Skins/ werden bei erneutem Lauf nicht wieder angefasst.
"""

import argparse
import shutil
import struct
from pathlib import Path

DEFAULT_DIR = Path.home() / "Downloads++" / "Images"

MINECRAFT_SKIN_SIZES = {(64, 64), (64, 32)}


def png_dimensions(path: Path):
    with open(path, "rb") as f:
        header = f.read(24)
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", header[16:24])
    return width, height


def is_minecraft_skin(path: Path) -> bool:
    dims = png_dimensions(path)
    return dims in MINECRAFT_SKIN_SIZES if dims else False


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
    parser = argparse.ArgumentParser(description="Sortiert Minecraft-Skin-PNGs innerhalb von Images.")
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR, help="Images-Ordner (Standard: ~/Downloads++/Images)")
    parser.add_argument("--dry-run", action="store_true", help="Nur anzeigen, was passieren würde")
    args = parser.parse_args()

    base: Path = args.dir
    if not base.is_dir():
        raise SystemExit(f"Ordner existiert nicht: {base}")

    skins_dir = base / "Minecraft-Skins"

    moved = 0
    checked_png = 0

    for entry in sorted(base.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file() or entry.suffix.lower() != ".png":
            continue

        checked_png += 1
        if not is_minecraft_skin(entry):
            continue

        target = unique_target(skins_dir, entry.name)
        if args.dry_run:
            print(f"[dry-run] {entry.name} -> {target.relative_to(base)}")
        else:
            skins_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(entry), str(target))
            print(f"{entry.name} -> {target.relative_to(base)}")
        moved += 1

    print(f"\n{moved} Einträge {'würden verschoben (dry-run)' if args.dry_run else 'verschoben'} "
          f"({checked_png} .png-Dateien geprüft).")


if __name__ == "__main__":
    main()
