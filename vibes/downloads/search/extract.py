"""Liefert zu einer Datei Text (seitenweise), Vorschaubilder und Einzelbilder für die Bildmodelle."""

import io
import re
import subprocess
import tarfile
import zipfile
from html import unescape
from pathlib import Path

from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 300_000_000

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
except ImportError:
    pass

KINDS = {
    "image": "jpg jpeg png gif bmp webp tiff tif heic ico svg avif",
    "video": "mp4 mkv webm mov avi flv wmv m4v",
    "audio": "mp3 wav flac ogg m4a aac opus mid midi",
    "pdf": "pdf",
    "note": "note",
    "document": "doc docx odt txt pages xls xlsx csv ppt pptx epub rtf md odp ods tex",
    "archive": "zip rar 7z tar gz bz2 xz tgz tbz2 jar",
    "code": "py js ts json yaml yml xml html css sh lua nix toml conf rules ics java kt c cpp h rs go sql",
}
EXT_KIND = {e: k for k, exts in KINDS.items() for e in exts.split()}
PLAIN = set("txt md csv tex".split()) | set(KINDS["code"].split())
MAX_CHARS = 120_000
MAX_PAGES = 40


def kind_of(name):
    return EXT_KIND.get(Path(name).suffix.lower().lstrip("."), "other")


def flatten(im):
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        bg.alpha_composite(im)
        im = bg
    return im.convert("RGB")


class Extracted:
    def __init__(self):
        self.pages = []  # [(page, text)]
        self.images = []  # [(page, PIL)]
        self.ocr = []  # [(page, PIL)]


def _strip_xml(data):
    s = data.decode("utf-8", "ignore")
    s = re.sub(r"<(script|style)\b.*?</\1>", " ", s, flags=re.S | re.I)
    s = re.sub(r"</(w:p|a:p|text:p|text:h|p|div|h\d|li|tr|row)>", "\n", s)
    return unescape(re.sub(r"<[^>]+>", " ", s))


def _zip_text(path, pattern):
    out, total = [], 0
    with zipfile.ZipFile(path) as z:
        names = sorted(
            (n for n in z.namelist() if re.search(pattern, n)),
            key=lambda n: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", n)],
        )
        for n in names:
            if z.getinfo(n).file_size > 30_000_000:
                continue
            t = _strip_xml(z.read(n))
            out.append(t)
            total += len(t)
            if total > MAX_CHARS:
                break
    return out


def _pdf(path, ex):
    import pymupdf

    pymupdf.TOOLS.mupdf_display_errors(False)
    with pymupdf.open(path) as doc:
        if doc.needs_pass:
            return
        total = 0
        for i, page in enumerate(doc):
            if i >= 200 or total > MAX_CHARS:
                break
            t = page.get_text()
            total += len(t)
            ex.pages.append((i + 1, t))
            scanned = len(t.strip()) < 40 and len(ex.ocr) < 12
            if i == 0 or scanned:
                pix = page.get_pixmap(dpi=min(150, int(72 * 2200 / max(page.rect.width, page.rect.height, 1))))
                im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                if i == 0 or len(ex.images) < 8:
                    ex.images.append((i + 1, im))
                if scanned:
                    ex.ocr.append((i + 1, im))


def note_pages(path, limit=MAX_PAGES):
    import supernotelib as sn
    from supernotelib.converter import ImageConverter, VisibilityOverlay, build_visibility_overlay

    nb = sn.load_notebook(str(path), policy="loose")
    conv = ImageConverter(nb)
    vis = build_visibility_overlay(background=VisibilityOverlay.INVISIBLE)
    for i in range(min(nb.get_total_pages(), limit)):
        yield i + 1, flatten(conv.convert(i, vis))


def _video(path, ex):
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:format_tags=title,artist,comment",
         "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True, timeout=30).stdout.split("\n")
    try:
        dur = float(probe[0])
    except ValueError:
        dur = 0
    ex.pages.append((0, "\n".join(probe[1:])))
    for i, f in enumerate((0.15, 0.5, 0.85) if dur > 1 else (0,)):
        r = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", str(dur * f), "-i", str(path), "-frames:v", "1",
             "-vf", "scale='min(1280,iw)':-2", "-f", "image2pipe", "-c:v", "png", "-"],
            capture_output=True, timeout=60)
        if r.stdout:
            ex.images.append((0, Image.open(io.BytesIO(r.stdout)).convert("RGB")))


def _svg(path):
    import pymupdf

    with pymupdf.open(path) as d:
        pix = d[0].get_pixmap(dpi=96, alpha=False)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def extract(path, kind):
    ex = Extracted()
    ext = Path(path).suffix.lower().lstrip(".")
    if kind == "image":
        im = _svg(path) if ext == "svg" else flatten(Image.open(path))
        ex.images.append((0, im))
        if max(im.size) >= 200:
            ex.ocr.append((0, im))
    elif kind == "pdf":
        _pdf(path, ex)
    elif kind == "note":
        ex.images.extend(note_pages(path))
    elif kind == "video":
        _video(path, ex)
    elif kind == "audio":
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "default=nw=1:nk=1",
                            str(path)], capture_output=True, text=True, timeout=30)
        ex.pages.append((0, r.stdout))
    elif kind == "archive":
        names = []
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
        elif ".tar" in str(path).lower() or ext in ("tgz", "tbz2"):
            with tarfile.open(path) as t:
                names = t.getnames()
        ex.pages.append((0, "\n".join(names[:2000])))
    elif ext in PLAIN:
        with open(path, "rb") as f:
            raw = f.read(MAX_CHARS)
        if b"\0" not in raw[:4000]:
            text = raw.decode("utf-8", "replace")
            ex.pages.append((0, _strip_xml(raw) if ext in ("html", "xml") else text))
    elif ext == "docx":
        ex.pages.append((0, "\n".join(_zip_text(path, r"^word/(document|header\d*|footnotes)\.xml$"))))
    elif ext == "pptx":
        ex.pages.extend((i + 1, t) for i, t in enumerate(_zip_text(path, r"^ppt/slides/slide\d+\.xml$")))
    elif ext == "xlsx":
        ex.pages.append((0, "\n".join(_zip_text(path, r"^xl/(sharedStrings|workbook)\.xml$"))))
    elif ext in ("odt", "odp", "ods"):
        ex.pages.append((0, "\n".join(_zip_text(path, r"^content\.xml$"))))
    elif ext == "epub":
        ex.pages.append((0, "\n".join(_zip_text(path, r"\.x?html?$"))))
    elif ext == "pages":
        with zipfile.ZipFile(path) as z:
            for n in z.namelist():
                if re.search(r"(^|/)preview\.jpg$", n, re.I):
                    im = Image.open(io.BytesIO(z.read(n))).convert("RGB")
                    ex.images.append((1, im))
                    ex.ocr.append((1, im))
    elif ext == "rtf":
        raw = Path(path).read_bytes()[: MAX_CHARS * 4].decode("latin-1")
        raw = re.sub(r"\\'([0-9a-f]{2})", lambda m: bytes.fromhex(m[1]).decode("cp1252", "ignore"), raw)
        ex.pages.append((0, re.sub(r"\\[a-z]+-?\d* ?|[{}]", " ", raw)))
    elif ext in ("doc", "xls", "ppt"):
        # Legacy OLE formats: pick out readable runs instead of requiring LibreOffice.
        raw = Path(path).read_bytes()[:20_000_000]
        runs = [r.decode("cp1252", "ignore") for r in re.findall(rb"[\x20-\x7e\xa0-\xff\r\n\t]{12,}", raw)]
        runs += [r.decode("utf-16le", "ignore") for r in re.findall(rb"(?:[\x20-\x7e\xa0-\xff\r\n\t]\x00){8,}", raw)]
        ex.pages.append((0, "\n".join(runs)[:MAX_CHARS]))
    return ex
