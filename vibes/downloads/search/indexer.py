"""Gleicht den Index mit den Download-Ordnern ab. Läuft einmal durch und beendet sich dann."""

import argparse
import base64
import hashlib
import io
import json
import multiprocessing
import os
import re
import sys
import threading
import time
import traceback
import unicodedata
import urllib.request
from pathlib import Path

import common
from common import ROOTS, THUMBS, UNPACKING, connect
from extract import extract, kind_of
from load import Governor, die_with_parent, yield_to_everyone

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "site-packages", ".gradle", ".paper-remapped"}
INCOMPLETE = (".part", ".crdownload", ".download", ".tmp")
OLLAMA = os.environ.get("OLLAMA_HOST_URL", "http://127.0.0.1:11434")
VISION_MODEL = os.environ.get("DL_VISION_MODEL", "qwen3.5")
CAPTION_KINDS = ("image", "note", "video", "pdf", "document")
PROMPT = (
    "Beschreibe dieses Bild auf Deutsch in höchstens 2 Sätzen, damit man es per Suche wiederfindet: was ist zu "
    "sehen, um welches Thema geht es (bei Schulnotizen: Fach und Thema), welche Programme, Spiele, Figuren oder "
    'Orte erkennst du sicher. Danach eine Zeile "Schlagwörter:" mit 8 kurzen Suchbegriffen. Verwende keine Gedankenstriche.'
)


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def quick_hash(path, size):
    h = hashlib.sha1(str(size).encode())
    with open(path, "rb") as f:
        for pos in {0, max(0, size // 2 - 32768), max(0, size - 65536)}:
            f.seek(pos)
            h.update(f.read(65536))
    return h.hexdigest()


def category_depth(root, parts):
    """Ordnerebenen, die nur zur Sortierung gehören und nicht zu einem heruntergeladenen Ordner."""
    if root.name == "Downloads++" and parts:
        return 1 if parts[0] == "Directories" else min(2, len(parts))
    return 0


def walk():
    for root in ROOTS:
        for d, dirs, names in os.walk(root):
            parts = Path(d).relative_to(root).parts
            base = category_depth(root, parts)
            inner = max(0, len(parts) - base)
            dirs[:] = [
                x for x in dirs
                if x not in SKIP_DIRS and not x.startswith(UNPACKING) and not (x.startswith(".") and not parts)
            ]
            if inner == 1:
                yield Path(d), "folder", 0, True
            images = sum(kind_of(n) == "image" for n in names)
            for n in names:
                if n.startswith(".") or n.lower().endswith(INCOMPLETE) or n + ".part" in names:
                    continue
                k = kind_of(n)
                # Folders with masses of images are texture packs etc.: findable by name only.
                full = inner == 0 or (
                    inner <= 4 and k in ("image", "video", "audio", "pdf", "note", "document")
                    and not (k == "image" and images > 80)
                )
                yield Path(d) / n, k, inner, full


def scan(db):
    known = {r["path"]: r for r in db.execute("SELECT * FROM files")}
    seen = set()
    added = 0
    changed = set()
    for path, kind, inner, full in walk():
        p = str(path)
        try:
            p.encode()
            st = path.stat()
        except (OSError, UnicodeEncodeError):
            continue
        seen.add(p)
        old = known.get(p)
        size = 0 if kind == "folder" else st.st_size
        if old and old["size"] == size and old["mtime"] == st.st_mtime and old["full"] == full and old["inner"] == inner and old["added"]:
            continue
        cid = None
        if full:
            try:
                h = "dir:" + hashlib.sha1(p.encode()).hexdigest() if kind == "folder" else quick_hash(p, st.st_size)
            except OSError:
                continue
            db.execute("INSERT OR IGNORE INTO contents(hash, kind) VALUES(?,?)", (h, kind))
            cid = db.execute("SELECT id FROM contents WHERE hash=?", (h,)).fetchone()[0]
            changed.add(cid)
            if kind == "folder" and old:
                db.execute("UPDATE contents SET extracted=0 WHERE id=?", (cid,))
        db.execute(
            "INSERT INTO files(path,name,kind,size,mtime,added,inner,full,content_id) VALUES(?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET kind=excluded.kind,size=excluded.size,mtime=excluded.mtime,added=excluded.added,"
            "inner=excluded.inner,full=excluded.full,content_id=excluded.content_id",
            (p, path.name, kind, size, st.st_mtime, common.birth_time(p) or st.st_mtime, inner, int(full), cid),
        )
        added += 1
        if added % 2000 == 0:
            db.commit()
    gone = [p for p in known if p not in seen]
    db.executemany("DELETE FROM files WHERE path=?", [(p,) for p in gone])
    db.commit()
    return added, len(gone), changed


def prune(db):
    orphans = db.execute(
        "SELECT id, hash FROM contents WHERE id NOT IN (SELECT content_id FROM files WHERE content_id IS NOT NULL)"
    ).fetchall()
    for r in orphans:
        db.execute("DELETE FROM vectors WHERE content_id=?", (r["id"],))
        db.execute("DELETE FROM fts WHERE rowid=?", (r["id"],))
        db.execute("DELETE FROM words WHERE rowid=?", (r["id"],))
        db.execute("DELETE FROM contents WHERE id=?", (r["id"],))
        for name in (f"{r['hash']}.jpg", f"{r['hash']}-klein.jpg"):
            (THUMBS / name).unlink(missing_ok=True)
    db.commit()


def clean(t):
    t = unicodedata.normalize("NFKC", t).replace("Ɵ", "ti")
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\s*\n\s*", "\n", t.replace("\0", ""))).strip()


def chunks(pages, size=900, limit=60):
    out = []
    for page, text in pages:
        t = clean(text)
        while t and len(out) < limit:
            cut = len(t) if len(t) <= size else max(t.rfind("\n", size // 2, size), t.rfind(". ", size // 2, size) + 1, 0) or size
            if len(t[:cut].strip()) > 15:
                out.append((page, t[:cut].strip()))
            t = t[cut:].strip()
    return out


class Models:
    def __init__(self, threads=8):
        self._cache = {}
        self.threads = threads

    def _get(self, name, make):
        if name not in self._cache:
            self._cache[name] = make()
        return self._cache[name]

    @property
    def text(self):
        return self._get("text", lambda: common.TextEncoder(threads=self.threads, arena=False))

    @property
    def image(self):
        return self._get("image", lambda: common.ImageEncoder(threads=self.threads))

    def ocr(self, im):
        def make():
            (common.MODELS / "rapidocr").mkdir(parents=True, exist_ok=True)
            from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

            return RapidOCR(params={
                "Rec.lang_type": LangRec.LATIN, "Rec.ocr_version": OCRVersion.PPOCRV5,
                "Rec.model_type": ModelType.MOBILE, "Det.ocr_version": OCRVersion.PPOCRV5, "Det.model_type": ModelType.MOBILE,
                "Det.limit_type": "max", "Det.limit_side_len": 1280, "Global.log_level": "critical",
                "Global.model_root_dir": str(common.MODELS / "rapidocr"),
                "EngineConfig.onnxruntime.intra_op_num_threads": 1 if self.threads < 8 else 4,
            })

        import numpy as np

        im = im.copy()
        im.thumbnail((1800, 1800))
        res = self._get("ocr", make)(np.asarray(im)[:, :, ::-1])
        if not res.txts:
            return ""
        return "\n".join(t for t, s in zip(res.txts, res.scores) if s > 0.6 and len(t.strip()) > 1)


def set_fts(db, cid):
    r = db.execute("SELECT text, caption FROM contents WHERE id=?", (cid,)).fetchone()
    for table in ("fts", "words"):
        db.execute(f"DELETE FROM {table} WHERE rowid=?", (cid,))
        db.execute(f"INSERT INTO {table}(rowid, text, caption) VALUES(?,?,?)", (cid, r["text"], r["caption"]))


def text_vectors(models, space, parts):
    if not parts:
        return []
    vecs = models.text.encode([t for _, t in parts], "passage")
    return [(space, p, t[:300], v.tobytes()) for (p, t), v in zip(parts, vecs)]


def store_vectors(db, cid, space, rows):
    db.execute("DELETE FROM vectors WHERE content_id=? AND space=?", (cid, space))
    db.executemany("INSERT INTO vectors VALUES(?,?,?,?,?)", [(cid, *r) for r in rows])


def save_preview(thumb, digest):
    """Vicinae streckt große Bilder auf fast die ganze Höhe, dann ist kein Platz mehr für den Text."""
    small = thumb.copy()
    small.thumbnail((440, 180))
    small.save(THUMBS / f"{digest}-klein.jpg", quality=88)


def add_missing_previews():
    from PIL import Image

    names = {p.name for p in THUMBS.glob("*.jpg")}
    for name in names:
        if not name.endswith("-klein.jpg") and f"{name[:-4]}-klein.jpg" not in names:
            with Image.open(THUMBS / name) as im:
                save_preview(im, name[:-4])


def compute(models, path, kind, digest):
    if kind == "folder":
        names = []
        for d, dirs, fs in os.walk(path):
            dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
            names += fs + dirs
            if len(names) > 400:
                break
        text = "\n".join(names[:400])
        return text, text_vectors(models, "text", chunks([(0, f"{Path(path).name}\n{text}")], limit=4)), []

    ex = extract(path, kind)
    pages = list(ex.pages)
    for page, im in ex.ocr:
        if t := models.ocr(im):
            pages.append((page, t))
    text = clean("\n".join(t for _, t in pages))[:200_000]
    title = Path(path).stem
    tv = text_vectors(models, "text", [(p, f"{title}\n{t}") for p, t in chunks(pages)])
    iv = [("image", p, "", models.image.encode(im).tobytes()) for p, im in ex.images]
    if ex.images:
        thumb = ex.images[len(ex.images) // 2 if kind == "video" else 0][1].copy()
        thumb.thumbnail((640, 640))
        thumb.save(THUMBS / f"{digest}.jpg", quality=82)
        save_preview(thumb, digest)
    return text, tv, iv


_models = None


def job(args):
    global _models
    cid, path, kind, digest, threads = args
    if _models is None:
        _models = Models(threads)
    try:
        return cid, path, compute(_models, path, kind, digest), None
    except Exception as e:
        if os.environ.get("DL_DEBUG"):
            traceback.print_exc()
        return cid, path, None, f"{type(e).__name__}: {e}"


def pending(db, column, extra=""):
    return db.execute(
        f"SELECT c.id, c.hash, c.kind, min(f.path) path, max(f.added) added, length(c.text) chars FROM contents c "
        f"JOIN files f ON f.content_id=c.id WHERE c.{column}=0 {extra} GROUP BY c.id "
        f"ORDER BY min(f.inner)>0, c.kind='note', c.kind='pdf', max(f.added) DESC"
    ).fetchall()


def exists(db, cid, digest):
    """Ein paralleler Lauf kann den Inhalt inzwischen entfernt und die ID neu vergeben haben."""
    return db.execute("SELECT 1 FROM contents WHERE id=? AND hash=?", (cid, digest)).fetchone()


def save(db, digest, cid, path, result, error):
    if not exists(db, cid, digest) or (error and not os.path.exists(path)):
        return
    if error:
        log(f"! {path}: {error}")
    else:
        text, tv, iv = result
        db.execute("UPDATE contents SET text=? WHERE id=?", (text, cid))
        store_vectors(db, cid, "text", tv)
        store_vectors(db, cid, "image", iv)
        set_fts(db, cid)
    db.execute("UPDATE contents SET extracted=? WHERE id=?", (2 if error else 1, cid))
    db.commit()


def worker_init():
    die_with_parent()


def extract_all(db, governor):
    skipped = set()
    while todo := [r for r in pending(db, "extracted") if r["id"] not in skipped]:
        governor.free.wait()
        hashes = {r["id"]: r["hash"] for r in todo}
        workers = max(1, min(6, len(todo), (free_mb() - 2500) // 1700))
        jobs = [(r["id"], r["path"], r["kind"], r["hash"], 2) for r in todo]
        t0, done = time.time(), 0
        pool = multiprocessing.get_context("spawn").Pool(workers, worker_init)
        governor.workers = [p.pid for p in pool._pool]
        results = pool.imap_unordered(job, jobs)
        try:
            while True:
                try:
                    cid, path, result, error = results.next(timeout=2)
                except multiprocessing.TimeoutError:
                    if governor.paused_for() > 60:
                        log("Pause dauert länger, Arbeitsspeicher wird freigegeben")
                        break
                    continue
                except StopIteration:
                    break
                save(db, hashes[cid], cid, path, result, error)
                skipped.add(cid)
                done += 1
                if done % 50 == 0:
                    log(f"Inhalte {done}/{len(todo)} ({time.time() - t0:.0f}s)")
        finally:
            governor.workers = []
            for p in pool._pool:
                p.kill()
            pool.terminate()


def free_mb():
    return next(int(x.split()[1]) // 1024 for x in open("/proc/meminfo") if x.startswith("MemAvailable"))


def gpu_busy():
    """Mittlere GPU-Last, gemessen während unser eigenes Modell nichts tut."""
    files = list(Path("/sys/class/drm").glob("card*/device/gpu_busy_percent"))
    if not files:
        return 0
    vals = []
    for _ in range(8):
        try:
            vals.append(max(int(f.read_text()) for f in files))
        except (OSError, ValueError):
            pass
        time.sleep(0.15)
    return sum(vals) / max(len(vals), 1)


def ollama(body):
    req = urllib.request.Request(
        OLLAMA + "/api/generate", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    return urllib.request.urlopen(req, timeout=300)


def unload_model():
    try:
        ollama({"model": VISION_MODEL, "keep_alive": 0}).close()
    except OSError:
        pass


def without_dashes(t):
    """Das Modell hält sich nicht zuverlässig an die Vorgabe im Prompt."""
    t = re.sub(r"^\s*[–—]\s*", "- ", t, flags=re.M)
    t = re.sub(r"\s+[–—]\s+(?=\d)", " - ", t)
    t = re.sub(r"\s+[–—]\s+|[–—]\s+|\s+[–—]", ", ", t)
    return re.sub(r"[–—]", "-", t)


def caption_image(db, im, governor):
    im = im.copy()
    im.thumbnail((1024, 1024))
    if min(im.size) < 32:
        return ""
    key = hashlib.sha1(im.tobytes()).hexdigest()
    hit = db.execute("SELECT caption FROM captions WHERE image_hash=?", (key,)).fetchone()
    if hit:
        return hit[0]
    if im.convert("L").getextrema()[0] == im.convert("L").getextrema()[1]:
        return ""
    buf = io.BytesIO()
    im.save(buf, "PNG")
    body = {
        "model": VISION_MODEL, "prompt": PROMPT, "images": [base64.b64encode(buf.getvalue()).decode()],
        "think": False, "stream": True, "keep_alive": "2m",
        "options": {"num_predict": 220, "temperature": 0, "num_ctx": 4096},
    }
    while True:
        governor.wait_for_captions(unload_model)
        cap, finished = "", False
        with ollama(body) as r:
            for line in r:
                part = json.loads(line)
                cap += part.get("response", "")
                finished = part.get("done", False)
                if not governor.captions.is_set() and not finished:
                    # Closing the connection makes Ollama abort the generation.
                    break
        if finished:
            break
    cap = without_dashes(cap.strip())
    db.execute("INSERT OR REPLACE INTO captions VALUES(?,?)", (key, cap))
    db.commit()
    return cap


def caption_all(db, models, governor, only=None):
    """Beschreibt alles bereits Extrahierte. False, wenn Ollama nicht erreichbar ist."""
    kinds = ",".join(f"'{k}'" for k in CAPTION_KINDS)
    todo = pending(db, "captioned", f"AND c.extracted=1 AND c.kind IN ({kinds})")
    if only is not None:
        todo = [r for r in todo if r["id"] in only]
    t0 = time.time()
    last_check = time.time() if only is not None else 0
    for i, row in enumerate(todo):
        governor.wait_for_captions(unload_model)
        images = []
        if row["kind"] in ("image", "note", "video") or row["chars"] < 500:
            try:
                images = extract(row["path"], row["kind"]).images
            except Exception as e:
                log(f"! {row['path']}: {type(e).__name__}: {e}")
        if row["kind"] == "image" and images and max(images[0][1].size) < 100:
            images = []
        if row["kind"] == "video":
            images = images[1:2] or images[:1]
        if images and time.time() - last_check > 20:
            while (busy := gpu_busy()) > 50:
                log(f"GPU zu {busy:.0f}% belegt, Bildbeschreibungen warten")
                unload_model()
                time.sleep(20)
            last_check = time.time()
        try:
            caps = [(p, c) for p, im in images if (c := caption_image(db, im, governor))]
        except (OSError, KeyError, ValueError) as e:
            log(f"Ollama nicht verfügbar ({e}), Bildbeschreibungen werden beim nächsten Lauf nachgeholt")
            return False
        vecs = text_vectors(models, "caption", caps)
        if not exists(db, row["id"], row["hash"]):
            continue
        db.execute("UPDATE contents SET caption=?, captioned=1 WHERE id=?", ("\n\n".join(c for _, c in caps), row["id"]))
        store_vectors(db, row["id"], "caption", vecs)
        set_fts(db, row["id"])
        db.commit()
        if i % 25 == 24:
            log(f"Beschreibungen {i + 1}/{len(todo)} ({time.time() - t0:.0f}s)")
    return True


def caption_worker(extracted, governor):
    db = connect()
    models = Models(threads=2)
    while caption_all(db, models, governor) and not extracted.wait(timeout=10):
        pass
    if extracted.is_set():
        caption_all(db, models, governor)


def quick(db, governor):
    """Schnellspur für gerade angekommene Dateien, läuft auch neben einem großen Lauf."""
    added, gone, changed = scan(db)
    log(f"schnell: {added} neu/geändert, {gone} entfernt")
    prune(db)
    rows = [r for r in pending(db, "extracted") if r["id"] in changed][:20]
    models = Models(threads=4)
    for r in rows:
        cid, path, result, error = job((r["id"], r["path"], r["kind"], r["hash"], 4))
        save(db, r["hash"], cid, path, result, error)
    governor.measured.wait()
    if rows and governor.captions.is_set():
        caption_all(db, models, governor, {r["id"] for r in rows})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--no-captions", action="store_true")
    ap.add_argument("--retry-failed", action="store_true")
    args = ap.parse_args()
    die_with_parent()
    yield_to_everyone()
    db = connect()
    governor = Governor(publish=not args.quick)
    governor.start()
    if args.quick:
        quick(db, governor)
        return
    if args.retry_failed:
        db.execute("UPDATE contents SET extracted=0 WHERE extracted=2")
        db.commit()
    added, gone, _ = scan(db)
    log(f"{added} neu/geändert, {gone} entfernt")
    prune(db)
    add_missing_previews()
    extracted = threading.Event()
    captions = threading.Thread(target=caption_worker, args=(extracted, governor), daemon=True)
    if not args.no_captions:
        captions.start()
    extract_all(db, governor)
    extracted.set()
    if not args.no_captions:
        captions.join()
    log("fertig")


if __name__ == "__main__":
    main()
