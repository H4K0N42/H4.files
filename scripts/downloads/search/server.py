"""Suchdienst: hält Index und Modelle im Speicher und antwortet über einen Unix-Socket."""

import json
import math
import os
import re
import shutil
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import zipfile
from collections import OrderedDict, defaultdict
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np

import common
from extract import kind_of
from load import STATE
from common import CACHE, ROOTS, SOCKET, THUMBS, UNPACKING, connect, query_tokens

MAX_LISTING = 1000
UNPACK_LOCK = threading.Lock()

TYPE_WORDS = {
    "pdf": {"pdf"}, "pdfs": {"pdf"}, "video": {"video"}, "videos": {"video"}, "clip": {"video"},
    "bild": {"image"}, "bilder": {"image"}, "foto": {"image"}, "fotos": {"image"}, "screenshot": {"image"},
    "image": {"image"}, "notiz": {"note"}, "notizen": {"note"}, "supernote": {"note"},
    "musik": {"audio"}, "song": {"audio"}, "lied": {"audio"}, "ordner": {"folder"}, "folder": {"folder"},
    "archiv": {"archive"}, "zip": {"archive"}, "dokument": {"pdf", "document"},
    "präsentation": {"document", "pdf"}, "tabelle": {"document"},
}
FILTERS = {
    "image": {"image"}, "video": {"video"}, "audio": {"audio"}, "docs": {"pdf", "document"}, "note": {"note"},
    "folder": {"folder"}, "archive": {"archive"}, "other": {"other", "code"},
}


def fold(s):
    s = unicodedata.normalize("NFKD", s.lower().replace("ß", "ss"))
    return "".join(c for c in s if not unicodedata.combining(c))


class Snapshot:
    def __init__(self, db):
        self.files = [dict(r) for r in db.execute("SELECT * FROM files ORDER BY added DESC")]
        for f in self.files:
            f["fold"] = fold(f["name"])
            root = next((r for r in ROOTS if f["path"].startswith(str(r) + "/")), None)
            f["foldpath"] = fold(str(Path(f["path"]).parent.relative_to(root))) if root else ""
        self.by_path = {f["path"]: f for f in self.files}
        self.names = [f["fold"] for f in self.files]
        self.paths = [f["foldpath"] for f in self.files]
        self.by_content = defaultdict(list)
        for i, f in enumerate(self.files):
            if f["content_id"]:
                self.by_content[f["content_id"]].append(i)
        self.contents = {
            r["id"]: dict(r)
            for r in db.execute("SELECT id, hash, caption, captioned, extracted, length(text) chars FROM contents")
        }
        self.spaces = {}
        for name, spaces, dim in (("text", ("text", "caption"), 384), ("image", ("image",), 768)):
            marks = ",".join("?" * len(spaces))
            rows = db.execute(
                f"SELECT content_id, page, snippet, vec FROM vectors WHERE space IN ({marks})", spaces
            ).fetchall()
            mat = np.frombuffer(b"".join(r["vec"] for r in rows), np.float32).reshape(-1, dim)
            self.spaces[name] = (
                np.array([r["content_id"] for r in rows], np.int64), mat, [(r["page"], r["snippet"]) for r in rows]
            )


class Engine:
    def __init__(self):
        self.db = connect()
        self.lock = threading.Lock()
        self.refreshing = threading.Lock()
        self.cache = OrderedDict()
        self.snap = Snapshot(self.db)
        self.version = self._data_version()
        self.text = common.TextEncoder()
        self.image = common.ImageQueryEncoder()
        self.text.encode(["warm"], "query")
        self.image.encode("warm")

    def _data_version(self):
        with self.lock:
            return self.db.execute("PRAGMA data_version").fetchone()[0]

    def refresh(self):
        with self.refreshing:
            self._refresh()

    def _refresh(self):
        v = self._data_version()
        if v == self.version:
            return
        db = connect()
        snap = Snapshot(db)
        db.close()
        self.snap, self.version = snap, v

    def vectors(self, q):
        if q not in self.cache:
            self.cache[q] = (self.text.encode([q], "query")[0], self.image.encode(q))
            if len(self.cache) > 300:
                self.cache.popitem(last=False)
        return self.cache[q]

    def lookup(self, snap, token):
        """Gewicht je Inhalt: ganzes Wort vor Wortanfang vor Wortteil, Beschreibung vor langem Fließtext."""
        found = {}
        queries = [("words", f'caption:"{token}"', 1.0), ("words", f'text:"{token}"', 0.8)]
        if len(token) >= 3:
            queries += [("words", f'caption:"{token}"*', 0.8), ("words", f'text:"{token}"*', 0.4),
                        ("fts", f'caption:"{token}"', 0.6), ("fts", f'text:"{token}"', 0.25)]
        for table, match, weight in queries:
            with self.lock:
                rows = self.db.execute(f"SELECT rowid FROM {table} WHERE {table} MATCH ?", (match,)).fetchall()
            for (cid,) in rows:
                w = weight
                if match.startswith("text"):
                    w /= 1 + 0.35 * max(0, math.log(max(snap.contents.get(cid, {}).get("chars", 0), 1) / 4000))
                if w > found.get(cid, 0):
                    found[cid] = w
        return found

    @staticmethod
    def best_per_content(ids, scores, low, high):
        """z-Werte statt roher Kosinuswerte, weil Text- und Bildmodell völlig andere Skalen haben."""
        if len(scores) < 5:
            return {}
        z = (scores - scores.mean()) / (scores.std() + 1e-6)
        out = {}
        for i in np.argsort(-z)[:400]:
            if z[i] <= low:
                break
            out.setdefault(int(ids[i]), (min(1.0, float((z[i] - low) / (high - low))), int(i)))
        return out

    def search(self, q, kind="", limit=60):
        snap = self.snap
        allowed = FILTERS.get(kind)
        q = q.strip()
        if not q:
            hits = [(f["added"] or f["mtime"], i, None) for i, f in enumerate(snap.files)
                    if f["inner"] == 0 and (not allowed or f["kind"] in allowed)
                    or (kind == "folder" and f["kind"] == "folder")]
            return self.render(snap, hits[:600], 200)

        tokens = query_tokens(q)
        wanted = set().union(*(TYPE_WORDS.get(t, set()) for t in tokens))
        lexical = [fold(t) for t in tokens if t not in TYPE_WORDS] or [fold(t) for t in tokens]

        n = max(len(snap.contents), 1)
        idf, body, name = {}, defaultdict(float), defaultdict(float)
        for t in lexical:
            found = self.lookup(snap, t)
            in_name = [i for i, s in enumerate(snap.names) if t in s]
            idf[t] = math.log(1 + n / (1 + sum(found.values()) + min(len(in_name), n)))
            for c, w in found.items():
                body[c] += idf[t] * w
            for i in in_name:
                name[i] += idf[t]
            for i, s in enumerate(snap.paths):
                if t in s and t not in snap.names[i]:
                    name[i] += 0.35 * idf[t]
        total = sum(idf.values()) or 1

        tv, iv = self.vectors(q)
        tids, tmat, tmeta = snap.spaces["text"]
        iids, imat, _ = snap.spaces["image"]
        sem = self.best_per_content(tids, tmat @ tv, 1.3, 5.0)
        img = self.best_per_content(iids, imat @ iv, 1.5, 5.0)

        candidates = set(name)
        for c in {*body, *sem, *img}:
            candidates.update(snap.by_content.get(c, ()))
        hits = []
        for i in candidates:
            f = snap.files[i]
            if allowed and f["kind"] not in allowed:
                continue
            c = f["content_id"]
            s, si = sem.get(c, (0, None))
            im = img.get(c, (0, None))[0]
            score = (name.get(i, 0) / total) ** 1.5 + 0.9 * (body.get(c, 0) / total) ** 1.5 + 0.75 * s + 0.55 * im
            if f["kind"] in wanted:
                score += 0.25
            score -= 0.12 * min(f["inner"], 3) + (0.1 if not f["full"] else 0)
            hits.append((score, i, tmeta[si] if si is not None else None))
        hits.sort(key=lambda h: -h[0])
        hits = self.spread_versions(snap, hits[:300])
        if hits:
            cut = max(0.12, hits[0][0] * 0.22)
            hits = [h for h in hits if h[0] >= cut]
        return self.render(snap, hits, limit)

    @staticmethod
    def spread_versions(snap, hits):
        """Weitere Fassungen derselben Datei ("Plan-2", "Plan (3)") rutschen nach hinten."""
        count, out, contents = defaultdict(int), [], set()
        for score, i, meta in hits:
            f = snap.files[i]
            if f["content_id"] is None or f["content_id"] not in contents:
                contents.add(f["content_id"])
                base = re.sub(r"(\s*\(\d+\)|[-_ ]v?\d{1,2})+$", "", Path(f["fold"]).stem) + Path(f["fold"]).suffix
                score *= 0.8 ** min(count[base], 5)
                count[base] += 1
            out.append((score, i, meta))
        return sorted(out, key=lambda h: -h[0])

    def similar(self, path, limit=40):
        snap = self.snap
        f = next((f for f in snap.files if f["path"] == path), None)
        if not f or not f["content_id"]:
            return []
        best = defaultdict(float)
        for space in ("image", "text"):
            ids, mat, _ = snap.spaces[space]
            own = mat[ids == f["content_id"]]
            if not len(own):
                continue
            s = mat @ common.normalize(own.mean(0))
            for c, (v, _) in self.best_per_content(ids, s, 1.0, 5.0).items():
                best[c] += v
        hits = [(v, snap.by_content[c][0], None) for c, v in best.items()
                if c != f["content_id"] and snap.by_content.get(c)]
        hits.sort(key=lambda h: -h[0])
        return self.render(snap, hits, limit)

    @staticmethod
    def item(snap, f, meta=None, score=0):
        c = f["content_id"]
        content = snap.contents.get(c, {})
        thumb = THUMBS / f"{content['hash']}.jpg" if content else None
        caption, snippet = content.get("caption", ""), meta[1] if meta else ""
        # Stored snippets are cut at 300 characters; show the whole page description instead.
        if snippet and (at := caption.find(snippet)) >= 0:
            end = caption.find("\n", caption.find("Schlagwörter", at))
            snippet = caption[at : end if end > at else None]
        return {
            "path": f["path"], "name": f["name"], "kind": f["kind"], "size": f["size"], "mtime": f["mtime"], "added": f["added"] or f["mtime"],
            "score": round(score, 3), "caption": caption[:1500],
            "thumb": str(thumb) if thumb and thumb.exists() else None,
            "preview": str(thumb.with_stem(f"{thumb.stem}-klein")) if thumb and thumb.exists() else None,
            "page": meta[0] if meta and meta[0] else None, "snippet": snippet,
            "copies": [snap.files[j]["path"] for j in snap.by_content[c] if snap.files[j]["path"] != f["path"]] if c else [],
        }

    def listing(self, path):
        folder = inside_downloads(path)
        entries = [e for e in os.scandir(folder) if not e.name.startswith(".")]
        entries.sort(key=lambda e: (not e.is_dir(), [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", fold(e.name))]))
        items = []
        for e in entries[:MAX_LISTING]:
            known = self.snap.by_path.get(e.path)
            if not known:
                try:
                    st = e.stat()
                except OSError:
                    continue
                known = {
                    "path": e.path, "name": e.name, "kind": "folder" if e.is_dir() else kind_of(e.name),
                    "size": st.st_size, "mtime": st.st_mtime, "added": common.birth_time(e.path), "content_id": None,
                }
            items.append(self.item(self.snap, known))
        return {"items": items, "total": len(entries)}

    def render(self, snap, hits, limit):
        out, seen = [], {}
        for score, i, meta in hits:
            f = snap.files[i]
            c = f["content_id"]
            if c and c in seen:
                continue
            if not os.path.exists(f["path"]):
                continue
            item = self.item(snap, f, meta, score)
            if c:
                seen[c] = item
            out.append(item)
            if len(out) >= limit:
                break
        return out

    def status(self):
        kinds = ("image", "note", "video", "pdf", "document")
        cs = self.snap.contents.values()
        live = {c: self.snap.files[ix[0]]["kind"] for c, ix in self.snap.by_content.items()}
        paused = None
        try:
            state = json.loads(STATE.read_text())
            if os.path.exists(f"/proc/{state['pid']}"):
                paused = state["paused"]
        except (OSError, ValueError):
            pass
        return {
            "paused": paused,
            "files": len(self.snap.files), "contents": len(live),
            "waiting": sum(c["id"] in live and not c["extracted"] for c in cs),
            "uncaptioned": sum(live.get(c["id"]) in kinds and not c["captioned"] and c["extracted"] != 2 for c in cs),
        }


def inside_downloads(path):
    real = Path(path).resolve()
    if not any(real.is_relative_to(r.resolve()) for r in ROOTS):
        raise ValueError("liegt nicht in den Downloads")
    return real


def unpack(path):
    """Entpackt neben das Archiv in einen Ordner gleichen Namens. Gibt es den schon, wird nichts überschrieben."""
    archive = inside_downloads(path)
    name = re.sub(r"(\.tar)?\.[^.]+$", "", archive.name)
    target = archive.with_name(name)
    fresh = not (target.is_dir() and any(target.iterdir()))
    if fresh:
        if target.exists() and not target.is_dir():
            raise ValueError(f"{name} gibt es schon als Datei")
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as z:
                need = sum(i.file_size for i in z.infolist())
            if need > shutil.disk_usage(archive.parent).free - 2**31:
                raise ValueError(f"zu wenig Speicherplatz, entpackt {need / 2**30:.1f} GB")
        # Unpack hidden and rename at the end, so that a failure never leaves a half-filled folder.
        tmp = Path(tempfile.mkdtemp(prefix=UNPACKING, dir=archive.parent))
        try:
            run = subprocess.run(
                ["bsdtar", "-xf", str(archive), "-C", str(tmp)], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                env={**os.environ, "LC_ALL": "C.UTF-8"}, start_new_session=True,
            )
            if run.returncode:
                raise ValueError((run.stderr.strip().splitlines() or ["Entpacken fehlgeschlagen"])[0])
            tmp.chmod(0o755)
            tmp.rename(target)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
    while len(inner := list(target.iterdir())) == 1 and inner[0].is_dir() and not inner[0].is_symlink():
        target = inner[0]
    return {"path": str(target), "fresh": fresh}


def note_to_pdf(path):
    """Supernote-Dateien kann unter Linux nichts öffnen, daher als PDF im Cache ablegen."""
    st = os.stat(path)
    out = CACHE / "notes" / f"{Path(path).stem}-{int(st.st_mtime)}.pdf"
    if not out.exists():
        from extract import note_pages

        out.parent.mkdir(parents=True, exist_ok=True)
        pages = [im.convert("L") for _, im in note_pages(path, limit=500)]
        tmp = out.with_suffix(".tmp")
        pages[0].save(tmp, "PDF", save_all=True, append_images=pages[1:], resolution=226)
        tmp.rename(out)
    return str(out)


class Handler(BaseHTTPRequestHandler):
    engine = None

    def do_GET(self):
        u = urlparse(self.path)
        a = {k: v[0] for k, v in parse_qs(u.query).items()}
        t = time.perf_counter()
        code = 200
        try:
            if u.path == "/search":
                body = {"items": self.engine.search(a.get("q", ""), a.get("kind", ""))}
            elif u.path == "/similar":
                body = {"items": self.engine.similar(a["path"])}
            elif u.path == "/list":
                body = self.engine.listing(a["path"])
            elif u.path == "/unpack":
                with UNPACK_LOCK:
                    body = unpack(a["path"])
            elif u.path == "/status":
                body = self.engine.status()
            elif u.path == "/note-pdf":
                if a["path"] not in {f["path"] for f in self.engine.snap.files if f["kind"] == "note"}:
                    raise ValueError("keine bekannte Notiz")
                body = {"path": note_to_pdf(a["path"])}
            else:
                code, body = 404, {"error": "unbekannt"}
        except Exception as e:
            code, body = 500, {"error": f"{type(e).__name__}: {e}"}
        body["ms"] = round((time.perf_counter() - t) * 1000, 1)
        data = json.dumps(body).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def address_string(self):
        return "local"

    def log_message(self, *a):
        pass


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def index_loop(engine):
    from watchfiles import DefaultFilter, watch

    indexer = [sys.executable, str(Path(__file__).parent / "indexer.py")]
    arrived, backlog = threading.Event(), threading.Event()

    def watcher():
        flt = DefaultFilter(ignore_entity_patterns=[r"\.part$", r"\.crdownload$", r"\.tmp$"])
        roots = [r for r in ROOTS if r.is_dir()]
        for _ in watch(*roots, watch_filter=flt, debounce=1000, step=100, ignore_permission_denied=True):
            arrived.set()

    def fast_lane():
        while True:
            arrived.wait()
            arrived.clear()
            run = subprocess.Popen([*indexer, "--quick"])
            while run.poll() is None:
                time.sleep(0.2)
                engine.refresh()
            engine.refresh()
            backlog.set()

    def refresher():
        while True:
            time.sleep(10)
            try:
                engine.refresh()
            except Exception as e:
                print("refresh:", e, file=sys.stderr)

    for target in (watcher, fast_lane, refresher):
        threading.Thread(target=target, daemon=True).start()
    while True:
        subprocess.run(indexer)
        # Hourly runs also pick up captions that were postponed because Ollama was unavailable.
        backlog.wait(timeout=3600)
        backlog.clear()


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    Handler.engine = Engine()
    SOCKET.unlink(missing_ok=True)
    server = Server(str(SOCKET), Handler)
    SOCKET.chmod(0o600)
    if "--no-index" not in sys.argv:
        threading.Thread(target=index_loop, args=(Handler.engine,), daemon=True).start()
    print(f"bereit: {SOCKET}", file=sys.stderr, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
