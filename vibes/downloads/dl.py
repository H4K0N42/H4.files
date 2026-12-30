#!/usr/bin/env python3
"""
Downloads sortieren und durchsuchen.

  dl sort            Vorschau, dann Rückfrage, dann verschieben
  dl sort --dry-run  nur Vorschau
  dl sort --yes      ohne Rückfrage
  dl sort --days 7   nur, was seit 7 Tagen unverändert dort liegt (bei Ordnern zählt die neueste Datei)
  dl undo            letzten Sortierlauf rückgängig machen
  dl search WORTE    Suche im Terminal
  dl status          Stand des Suchindex

Regeln und Endungen kommen aus sort_config.json. Ordner werden nur als Ganzes verschoben.
"""

import argparse
import http.client
import json
import os
import socket
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.dont_write_bytecode = True

import organize_documents
import organize_images
import organize_music
import organize_programs
import sort_downloads as sd

LOG_DIR = Path.home() / ".local/share/download-search/sort-log"


def subfolder(entry, category):
    """Dieselben Unterordner, die auch die organize_*-Skripte anlegen."""
    ext = entry.suffix.lower()
    try:
        if category == "Documents":
            return organize_documents.build_extension_map().get(ext)
        if category == "Images" and ext == ".png" and organize_images.is_minecraft_skin(entry):
            return "Minecraft-Skins"
        if category == "Programs":
            if ext == ".appimage":
                return "AppImages"
            if ext == ".jar" and organize_programs.is_minecraft_mod(entry):
                return "Minecraft-Mods"
        if category == "Music":
            seconds = organize_music.get_duration_seconds(entry)
            if seconds is not None and seconds < organize_music.DEFAULT_THRESHOLD_SECONDS:
                return "Soundeffekte"
    except OSError:
        pass
    return None


def last_touched(entry):
    """ctime statt mtime: springt auch beim Hineinverschieben, und entpackte Dateien bringen keine alte Zeit mit."""
    newest = entry.lstat().st_ctime
    if entry.is_dir():
        def fail(error):
            raise error

        for folder, dirs, files in os.walk(entry, onerror=fail):
            for name in dirs + files:
                newest = max(newest, os.lstat(os.path.join(folder, name)).st_ctime)
    return newest


def plan(source, dest, config, days):
    ext_map = sd.build_extension_map(config["categories"])
    trash_ext = {e.lower() for e in config.get("trash_extensions", [])}
    trash_words = {k.lower() for k in config.get("trash_name_keywords", [])}
    names = set(os.listdir(source))
    taken, moves = set(), []
    for entry in sorted(source.iterdir(), key=lambda p: p.name.lower()):
        name = entry.name
        if name.startswith(".") or entry.is_symlink():
            continue
        is_dir = entry.is_dir()
        # Firefox legt neben "x.part" schon eine leere Datei "x" an.
        if not is_dir and (sd.is_incomplete(name, config.get("incomplete_suffixes", [])) or f"{name}.part" in names):
            continue
        if days:
            try:
                if time.time() - last_touched(entry) < days * 86400:
                    continue
            except OSError as e:
                print(f"! {name} bleibt liegen: {e}", file=sys.stderr)
                continue
        if is_dir:
            target_dir = dest / config["folder_bucket"]
        elif sd.is_trash(name, False, trash_ext, trash_words):
            target_dir = dest / config.get("trash_category", "Trash")
        else:
            category = sd.classify_file(name, ext_map, config["fallback_category"])
            sub = subfolder(entry, category)
            target_dir = dest / category / sub if sub else dest / category
        target = sd.unique_target(target_dir, name, is_dir)
        i = 2
        while target in taken or target.exists():
            stem, suffix = (name, "") if is_dir else (entry.stem, entry.suffix)
            target = target_dir / f"{stem} ({i}){suffix}"
            i += 1
        taken.add(target)
        moves.append((entry, target))
    return moves


def cmd_sort(args):
    config = sd.load_config(args.config)
    if not args.source.is_dir():
        raise SystemExit(f"Quellordner existiert nicht: {args.source}")
    moves = plan(args.source, args.dest, config, args.days)
    groups = defaultdict(list)
    for src, dst in moves:
        groups[str(dst.parent.relative_to(args.dest))].append(src.name + ("/" if src.is_dir() else ""))
    for g, names in sorted(groups.items()):
        print(f"\n\033[1m{g}\033[0m ({len(names)})")
        for n in names if args.verbose else names[:6]:
            print(f"  {n}")
        if not args.verbose and len(names) > 6:
            print(f"  … und {len(names) - 6} weitere (-v zeigt alle)")
    print(f"\n{len(moves)} Einträge → {args.dest}")
    if args.dry_run or not moves:
        return
    if not args.yes and input("Verschieben? [j/N] ").strip().lower() not in ("j", "ja", "y"):
        return

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = LOG_DIR / f"{time.strftime('%Y-%m-%d_%H-%M-%S')}.jsonl"
    failed = 0
    with open(log, "w") as f:
        for src, dst in moves:
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                f.write(json.dumps([str(src), str(dst)]) + "\n")
                f.flush()
                # rename is atomic; shutil.move would fall back to copying and could leave half a folder.
                os.rename(src, dst)
            except OSError as e:
                failed += 1
                print(f"! {src.name}: {e}", file=sys.stderr)
    print(f"{len(moves) - failed} verschoben. Rückgängig mit: dl undo")


def cmd_undo(args):
    logs = sorted(LOG_DIR.glob("*.jsonl")) if LOG_DIR.is_dir() else []
    if not logs:
        raise SystemExit("Kein Sortierlauf zum Rückgängigmachen.")
    log = logs[-1]
    moves = [json.loads(line) for line in log.read_text().splitlines()]
    if not args.yes and input(f"{len(moves)} Einträge vom {log.stem} zurückschieben? [j/N] ").strip().lower() not in ("j", "ja", "y"):
        return
    done = 0
    for src, dst in reversed(moves):
        if os.path.exists(dst) and not os.path.exists(src):
            Path(src).parent.mkdir(parents=True, exist_ok=True)
            os.rename(dst, src)
            done += 1
        elif os.path.exists(dst):
            print(f"! {src} gibt es schon wieder, {dst} bleibt liegen", file=sys.stderr)
    log.rename(log.with_suffix(".undone"))
    print(f"{done} von {len(moves)} zurückgeschoben.")


def ask(route, **params):
    from urllib.parse import urlencode

    conn = http.client.HTTPConnection("localhost")
    conn.sock = socket.socket(socket.AF_UNIX)
    try:
        conn.sock.connect(os.path.join(os.environ["XDG_RUNTIME_DIR"], "download-search.sock"))
    except OSError:
        raise SystemExit("Suchdienst läuft nicht. Starten: bash ~/H4.files/vibes/downloads/run.sh")
    conn.request("GET", f"{route}?{urlencode(params)}")
    return json.load(conn.getresponse())


def cmd_search(args):
    r = ask("/search", q=" ".join(args.words))
    for h in r["items"][: args.n]:
        page = f" (S. {h['page']})" if h["page"] else ""
        print(f"{h['score']:.2f}  {h['path'].replace(str(Path.home()), '~')}{page}")
        if h["caption"]:
            print(f"      \033[2m{h['caption'].splitlines()[0][:140]}\033[0m")
    print(f"{r['ms']} ms")


def cmd_status(args):
    s = ask("/status")
    print(f"{s['files']} Dateien, {s['contents']} mit Inhalt. Offen: {s['waiting']} Inhalte, {s['uncaptioned']} Bildbeschreibungen.")
    if s["paused"]:
        print(f"Index pausiert: {s['paused']}")


def main():
    ap = argparse.ArgumentParser(prog="dl", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(required=True)
    p = sub.add_parser("sort")
    p.add_argument("--source", type=Path, default=sd.DEFAULT_SOURCE)
    p.add_argument("--dest", type=Path, default=sd.DEFAULT_DEST)
    p.add_argument("--config", type=Path, default=sd.DEFAULT_CONFIG)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--yes", "-y", action="store_true")
    p.add_argument("--days", type=float, default=0)
    p.add_argument("--verbose", "-v", action="store_true")
    p.set_defaults(run=cmd_sort)
    p = sub.add_parser("undo")
    p.add_argument("--yes", "-y", action="store_true")
    p.set_defaults(run=cmd_undo)
    p = sub.add_parser("search")
    p.add_argument("words", nargs="+")
    p.add_argument("-n", type=int, default=10)
    p.set_defaults(run=cmd_search)
    sub.add_parser("status").set_defaults(run=cmd_status)
    args = ap.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
