#!/usr/bin/env python3
"""
Sortiert innerhalb von Downloads++/Programs weiter, ohne rekursiv zu werden:

- *.AppImage -> Programs/AppImages/
- *.jar, die als Minecraft-Mod erkannt werden (Marker-Datei im Archiv:
  fabric.mod.json / quilt.mod.json / META-INF/mods.toml /
  META-INF/neoforge.mods.toml / mcmod.info) -> Programs/Minecraft-Mods/

Alles andere (andere .jar, .apk, .flatpak, ...) bleibt unangetastet liegen.
Schon einsortierte Dateien in AppImages/ bzw. Minecraft-Mods/ werden bei
erneutem Lauf nicht wieder angefasst.
"""

import argparse
import shutil
import zipfile
from pathlib import Path

DEFAULT_DIR = Path.home() / "Downloads++" / "Programs"

MC_MOD_MARKERS = (
    "fabric.mod.json",
    "quilt.mod.json",
    "META-INF/mods.toml",
    "META-INF/neoforge.mods.toml",
    "mcmod.info",
)


def is_minecraft_mod(jar_path: Path) -> bool:
    try:
        with zipfile.ZipFile(jar_path) as zf:
            names = set(zf.namelist())
    except zipfile.BadZipFile:
        return False
    return any(marker in names for marker in MC_MOD_MARKERS)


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
    parser = argparse.ArgumentParser(description="Sortiert AppImages und Minecraft-Mod-Jars innerhalb von Programs.")
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR, help="Programs-Ordner (Standard: ~/Downloads++/Programs)")
    parser.add_argument("--dry-run", action="store_true", help="Nur anzeigen, was passieren würde")
    args = parser.parse_args()

    base: Path = args.dir
    if not base.is_dir():
        raise SystemExit(f"Ordner existiert nicht: {base}")

    appimages_dir = base / "AppImages"
    mods_dir = base / "Minecraft-Mods"

    moved = 0
    checked_jars = 0

    for entry in sorted(base.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file():
            continue

        ext = entry.suffix.lower()
        target_dir = None

        if ext == ".appimage":
            target_dir = appimages_dir
        elif ext == ".jar":
            checked_jars += 1
            if is_minecraft_mod(entry):
                target_dir = mods_dir

        if target_dir is None:
            continue

        target = unique_target(target_dir, entry.name)
        if args.dry_run:
            print(f"[dry-run] {entry.name} -> {target.relative_to(base)}")
        else:
            target_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(entry), str(target))
            print(f"{entry.name} -> {target.relative_to(base)}")
        moved += 1

    print(f"\n{moved} Einträge {'würden verschoben (dry-run)' if args.dry_run else 'verschoben'} "
          f"({checked_jars} .jar-Dateien auf Mod-Marker geprüft).")


if __name__ == "__main__":
    main()
