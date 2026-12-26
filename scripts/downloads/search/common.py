import ctypes
import os
import re
import sqlite3
import struct
from pathlib import Path

import numpy as np

HOME = Path.home()
ROOTS = [HOME / "Downloads", HOME / "Downloads++"]
DATA = HOME / ".local/share/download-search"
CACHE = HOME / ".cache/download-search"
THUMBS = CACHE / "thumbs"
MODELS = DATA / "models"
DB_PATH = DATA / "index.db"
UNPACKING = ".entpackt-"
SOCKET = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "download-search.sock"

SCHEMA = """
CREATE TABLE IF NOT EXISTS contents(
  id INTEGER PRIMARY KEY, hash TEXT UNIQUE, kind TEXT,
  text TEXT DEFAULT '', caption TEXT DEFAULT '',
  extracted INTEGER DEFAULT 0, captioned INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY, path TEXT UNIQUE, name TEXT, kind TEXT,
  size INTEGER, mtime REAL, added REAL, inner INTEGER, full INTEGER, content_id INTEGER);
CREATE INDEX IF NOT EXISTS files_content ON files(content_id);
CREATE TABLE IF NOT EXISTS vectors(
  content_id INTEGER, space TEXT, page INTEGER, snippet TEXT, vec BLOB);
CREATE INDEX IF NOT EXISTS vectors_content ON vectors(content_id, space);
CREATE TABLE IF NOT EXISTS captions(image_hash TEXT PRIMARY KEY, caption TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
  text, caption, tokenize="trigram remove_diacritics 1");
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(
  text, caption, tokenize="unicode61 remove_diacritics 2");
"""


def connect():
    DATA.mkdir(parents=True, exist_ok=True)
    THUMBS.mkdir(parents=True, exist_ok=True)
    DATA.chmod(0o700)
    CACHE.chmod(0o700)
    db = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.executescript(SCHEMA)
    if "added" not in {r["name"] for r in db.execute("PRAGMA table_info(files)")}:
        db.execute("ALTER TABLE files ADD COLUMN added REAL")
    return db


def birth_time(path):
    """Wann die Datei auf dieser Platte ankam. Bleibt beim Verschieben gleich, anders als mtime beim Entpacken."""
    buf = ctypes.create_string_buffer(256)
    if ctypes.CDLL(None).statx(-100, os.fsencode(path), 0x100, 0x800, buf) != 0:
        return None
    if not struct.unpack_from("I", buf, 0)[0] & 0x800:
        return None
    seconds, nanos = struct.unpack_from("qI", buf, 80)
    return seconds + nanos / 1e9


def normalize(v):
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-9)


def _session(path, threads, arena=True):
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    # Spinning worker threads would burn CPU between keystrokes.
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    opts.enable_cpu_mem_arena = arena
    return ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])


class TextEncoder:
    def __init__(self, threads=4, arena=True):
        from tokenizers import Tokenizer

        self.tok = Tokenizer.from_file(str(MODELS / "e5/tokenizer.json"))
        self.tok.enable_truncation(512)
        self.tok.enable_padding(pad_id=1, pad_token="<pad>")
        self.sess = _session(MODELS / "e5/model_quantized.onnx", threads, arena)

    def encode(self, texts, prefix):
        out = []
        for i in range(0, len(texts), 8):
            enc = self.tok.encode_batch([f"{prefix}: {t}" for t in texts[i : i + 8]])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            hidden = self.sess.run(
                None, {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
            )[0]
            m = mask[..., None]
            out.append((hidden * m).sum(1) / m.sum(1))
        return normalize(np.concatenate(out)).astype(np.float32)


class ImageQueryEncoder:
    def __init__(self, threads=4):
        from tokenizers import Tokenizer

        self.tok = Tokenizer.from_file(str(MODELS / "siglip2/tokenizer.json"))
        self.tok.enable_truncation(64)
        self.tok.enable_padding(length=64, pad_id=0, pad_token="<pad>")
        self.sess = _session(MODELS / "siglip2/text_model_quantized.onnx", threads)

    def encode(self, text):
        # SigLIP2 was trained on lowercased text padded to exactly 64 tokens.
        ids = np.array([self.tok.encode(text.lower()).ids], dtype=np.int64)
        return normalize(self.sess.run(["pooler_output"], {"input_ids": ids})[0])[0].astype(np.float32)


class ImageEncoder:
    def __init__(self, threads=8):
        self.sess = _session(MODELS / "siglip2/vision_model.onnx", threads, arena=False)

    def encode(self, image):
        a = np.asarray(image.convert("RGB").resize((256, 256), 2), np.float32) / 127.5 - 1
        r = self.sess.run(["pooler_output"], {"pixel_values": a.transpose(2, 0, 1)[None]})[0]
        return normalize(r)[0].astype(np.float32)


STOPWORDS = set(
    "der die das ein eine einer eines einem einen und oder mit von vom zu zum zur im in am an auf für fuer "
    "ist war wo wie was mein meine meinen the a of and or for with in on to my datei dateien file".split()
)


def query_tokens(q):
    toks = [t for t in re.findall(r"\w+", q.lower())]
    return [t for t in toks if t not in STOPWORDS] or toks
