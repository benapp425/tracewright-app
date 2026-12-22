"""The project's data sheet library, docs/datasheets: each key part's data sheet as a PDF, and the pin tables
read from them (<name>.pins.json). A saved pin table is the part's pinout as its maker gives it, so the pinout
check (sch.pinout) trusts it over the parts library's data; the part card shows both.

  <name>.pdf        the data sheet (a part's MPN, or its LCSC code when it has no MPN)
  <name>.pins.json  {"mpn", "lcsc", "source": "table 3, page 4", "pins": {"1": "GND", "2": "VOUT", ...}, "saved"}
"""
import datetime, json, os, re, urllib.request

DIR = os.path.join("docs", "datasheets")
MAX_PDF = 40 * 1024 * 1024


def key_for(mpn="", lcsc="", value=""):
    """The file name a part's data sheet and pin table go under."""
    k = (mpn or lcsc or value or "").strip()
    return re.sub(r"[^A-Za-z0-9._+-]+", "_", k).strip("._")[:80]


def folder(project):
    return os.path.join(project.root, DIR)


def _pins_files(project):
    d = folder(project)
    try:
        return [os.path.join(d, f) for f in sorted(os.listdir(d)) if f.endswith(".pins.json")]
    except OSError:
        return []


def library(project):
    """Every data sheet and pin table in the project: [{name, pdf, pins, source, mpn, lcsc, size}]."""
    d = folder(project)
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return []
    out = {}
    for f in names:
        full = os.path.join(d, f)
        if f.lower().endswith(".pdf"):
            k = f[:-4]
            out.setdefault(k, {"name": k})["pdf"] = os.path.relpath(full, project.root)
            out[k]["size"] = os.path.getsize(full)
        elif f.endswith(".pins.json"):
            k = f[:-len(".pins.json")]
            try:
                with open(full) as fh:
                    t = json.load(fh)
            except (OSError, ValueError):
                continue
            out.setdefault(k, {"name": k}).update({"pins": len(t.get("pins") or {}), "source": t.get("source", ""),
                                                   "mpn": t.get("mpn", ""), "lcsc": t.get("lcsc", ""),
                                                   "pins_file": os.path.relpath(full, project.root)})
    return list(out.values())


def pdf_for(project, mpn="", lcsc="", value=""):
    """The saved data sheet for a part (relative path), or None."""
    for k in dict.fromkeys(k for k in (key_for(mpn=mpn), key_for(lcsc=lcsc), key_for(value=value)) if k):   # MPN, LCSC code, value
        f = os.path.join(folder(project), k + ".pdf")
        if os.path.exists(f):
            return os.path.relpath(f, project.root)
    return None


def pins_for(project, lcsc="", mpn="", value=""):
    """A saved pin table that is this part's: ({pin: name}, source, file) or (None, None, None). Matched by LCSC
    code first, then MPN, then the value."""
    wanted = [("lcsc", (lcsc or "").upper()), ("mpn", (mpn or "").upper()), ("mpn", (value or "").upper())]
    tables = []
    for f in _pins_files(project):
        try:
            with open(f) as fh:
                t = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(t.get("pins"), dict) and t["pins"]:
            tables.append((f, t))
    for field, v in wanted:
        if not v:
            continue
        for f, t in tables:
            if str(t.get(field) or "").upper() == v:
                return {str(k): str(n) for k, n in t["pins"].items()}, t.get("source", ""), os.path.relpath(f, project.root)
    return None, None, None


def save_pins(project, pins, source, mpn="", lcsc=""):
    """Record a part's pin table from its data sheet. pins: {number: name} (or [{n, name}])."""
    if isinstance(pins, list):
        pins = {str(p.get("n") or p.get("pin")): str(p.get("name") or "") for p in pins if isinstance(p, dict)}
    pins = {str(k).strip(): str(v).strip() for k, v in (pins or {}).items() if str(k).strip() and str(v).strip()}
    if len(pins) < 2:
        raise ValueError("a pin table needs at least two pins, each {number: name}")
    if not (source or "").strip():
        raise ValueError("say where the table comes from (the data sheet's table and page)")
    k = key_for(mpn=mpn, lcsc=lcsc)
    if not k:
        raise ValueError("an MPN or an LCSC code names the pin table")
    os.makedirs(folder(project), exist_ok=True)
    f = os.path.join(folder(project), k + ".pins.json")
    with open(f, "w") as fh:
        json.dump({"mpn": mpn, "lcsc": (lcsc or "").upper(), "source": source.strip(), "pins": pins,
                   "saved": datetime.datetime.now().isoformat(timespec="seconds")}, fh, indent=1)
    return os.path.relpath(f, project.root)


def fetch(project, url, mpn="", lcsc="", _depth=0):
    """Download a data sheet into the library (a PDF, at most 40 MB); returns its relative path."""
    if url.startswith("//"):
        url = "https:" + url
    if not re.match(r"^https?://", url or ""):
        raise ValueError("no link to the data sheet")
    k = key_for(mpn=mpn, lcsc=lcsc)
    if not k:
        raise ValueError("an MPN or an LCSC code names the data sheet")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Tracewright)", "Accept": "application/pdf,*/*"})
    with urllib.request.urlopen(req, timeout=40) as r:
        data = r.read(MAX_PDF + 1)
    if len(data) > MAX_PDF:
        raise ValueError("the data sheet is larger than 40 MB")
    if not data.startswith(b"%PDF"):
        # LCSC's links sometimes open a viewer page: find the PDF it points at
        m = re.search(rb'(https?://[^"\'\s>]+\.pdf)', data)
        if not m or _depth >= 2:
            raise ValueError("the link did not give a PDF")
        return fetch(project, m.group(1).decode(), mpn=mpn, lcsc=lcsc, _depth=_depth + 1)
    os.makedirs(folder(project), exist_ok=True)
    f = os.path.join(folder(project), k + ".pdf")
    with open(f + ".tmp", "wb") as fh:
        fh.write(data)
    os.replace(f + ".tmp", f)
    return os.path.relpath(f, project.root)


# the sections a person reads before drawing a part's circuit and laying it out
SECTIONS = {
    "application": re.compile(r"typical\s+application|application\s+(circuit|schematic|diagram|information)|"
                              r"reference\s+(design|schematic)|simplified\s+schematic", re.I),
    "layout": re.compile(r"layout\s+(example|guidelines?|recommendations?|considerations?)|pcb\s+layout|board\s+layout", re.I),
}


def find_text(path, words, limit=40, before=1, after=2):
    """["p5: the line, with the ones round it"] where a data sheet says any of the words (upper and lower case alike,
    spaces however the PDF has them)."""
    import logging
    from pypdf import PdfReader
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    squeeze = lambda s: re.sub(r"\s+", "", s).lower()
    want = [squeeze(w) for w in words if squeeze(w)]
    out = []
    try:
        pages = PdfReader(path).pages
    except Exception:
        return out
    for i, pg in enumerate(pages):
        try:
            lines = [re.sub(r"\s+", " ", l).strip() for l in (pg.extract_text() or "").splitlines()]
        except Exception:
            continue
        lines, last = [l for l in lines if l], -1
        for k, l in enumerate(lines):
            if k > last and any(w in squeeze(l) for w in want):
                last = min(len(lines) - 1, k + after)
                out.append(f"p{i + 1}: " + " / ".join(x[:160] for x in lines[max(0, k - before):last + 1]))
                if len(out) >= limit:
                    return out
    return out


def find_pages(path, kinds=("application", "layout"), limit=8):
    """[{page (1-based), kind, line}] where a data sheet's typical application circuit and layout example are, from its
    text (headings on a page's first lines first). The pages to read before drawing the part's circuit."""
    import logging
    from pypdf import PdfReader
    logging.getLogger("pypdf").setLevel(logging.ERROR)    # font-encoding notes on stderr say nothing about the text
    out = []
    try:
        r = PdfReader(path)
    except Exception:
        return out
    for i, pg in enumerate(r.pages):
        try:
            text = pg.extract_text() or ""
        except Exception:
            continue
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        for kind in kinds:
            rx = SECTIONS[kind]
            hit = next((l for l in lines if rx.search(l) and len(l) < 90 and not re.search(r"\.{4,}", l)
                        and not re.search(r"\bBOM\b|curves|please refer|refer to|continued", l, re.I)), None)
            if hit:
                out.append({"page": i + 1, "kind": kind, "line": hit[:90]})
    out.sort(key=lambda x: (x["kind"] != "application", x["page"]))
    seen, res, per = set(), [], {}
    for x in out:
        if (x["kind"], x["page"]) in seen or per.get(x["kind"], 0) >= limit // 2:
            continue
        seen.add((x["kind"], x["page"]))
        per[x["kind"]] = per.get(x["kind"], 0) + 1
        res.append(x)
    return res


def page_numbers(what, last):
    """[1, 2, 5] from "1-2, 5", a number or a list of either; only pages the file has."""
    out = []
    for w in (what if isinstance(what, (list, tuple)) else str(what).split(",")):
        m = re.match(r"^\s*p?\.?\s*(\d+)\s*(?:(?:-|–|to)\s*(\d+))?\s*$", str(w))
        if m:
            a, b = int(m.group(1)), int(m.group(2) or m.group(1))
            out += [n for n in range(a, min(b, last) + 1) if 1 <= n <= last and n not in out]
    return out


def page_count(path):
    from pypdf import PdfReader
    return len(PdfReader(path).pages)


def page_text(path, pages, limit=48000):
    """The pages' text with its columns kept (a pin table stays a table), each headed with its number. Cut at `limit`."""
    import logging
    from pypdf import PdfReader
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    r, out, n = PdfReader(path), [], 0
    for k in pages:
        pg = r.pages[k - 1]
        try:
            t = pg.extract_text(extraction_mode="layout", layout_mode_space_vertically=False) or ""
        except Exception:
            t = ""
        if len(t.strip()) < 40:
            try:
                t = pg.extract_text() or ""
            except Exception:
                t = ""
        lines = [re.sub(r" {4,}", "    ", l.rstrip()) for l in t.splitlines()]
        t = f"== page {k} ==\n" + "\n".join(l for l in lines if l.strip())
        if n + len(t) > limit:
            out.append(t[:max(0, limit - n)] + f"\n[cut here: ask for the pages from {k} on]")
            break
        out.append(t)
        n += len(t)
    return "\n".join(out)


def page_png(path, page, dpi=110, box=None):
    """One page (from 1) as a PNG, drawn by what this computer has: macOS itself, else pypdfium2, PyMuPDF or poppler.
    box: [left, top, right, bottom] as fractions of the page, for a closer look. None when nothing here can draw it."""
    import io, shutil, subprocess, sys
    from PIL import Image
    im = None
    for way in (_quartz if sys.platform == "darwin" else None, _pdfium, _mupdf):
        if way is None:
            continue
        try:
            im = way(path, page, dpi)
        except Exception:
            im = None
        if im is not None:
            break
    if im is None and shutil.which("pdftoppm"):
        r = subprocess.run(["pdftoppm", "-r", str(int(dpi)), "-f", str(page), "-l", str(page), "-png", path], capture_output=True, timeout=60)
        if r.returncode == 0 and r.stdout:
            im = Image.open(io.BytesIO(r.stdout)).convert("RGB")
    if im is None:
        return None
    if box:
        x0, y0, x1, y1 = (min(max(float(v), 0.0), 1.0) for v in box)
        if x1 - x0 > 0.02 and y1 - y0 > 0.02:
            im = im.crop((int(x0 * im.width), int(y0 * im.height), int(x1 * im.width), int(y1 * im.height)))
    f = io.BytesIO()
    im.save(f, "PNG", optimize=True)
    return f.getvalue()


def _pdfium(path, page, dpi):
    import pypdfium2
    return pypdfium2.PdfDocument(path)[page - 1].render(scale=dpi / 72).to_pil().convert("RGB")


def _mupdf(path, page, dpi):
    import fitz
    from PIL import Image
    x = fitz.open(path)[page - 1].get_pixmap(dpi=int(dpi), alpha=False)
    return Image.frombytes("RGB", (x.width, x.height), x.samples)


def _quartz(path, page, dpi):
    """CoreGraphics, which every Mac has, called directly."""
    import ctypes as c
    from PIL import Image

    class Rect(c.Structure):
        _fields_ = [(k, c.c_double) for k in ("x", "y", "w", "h")]

    class Affine(c.Structure):
        _fields_ = [(k, c.c_double) for k in ("a", "b", "c", "d", "tx", "ty")]

    lib = "/System/Library/Frameworks/{0}.framework/{0}"
    cf, cg = c.CDLL(lib.format("CoreFoundation")), c.CDLL(lib.format("CoreGraphics"))
    P, D = c.c_void_p, c.c_double

    def fn(l, name, res, *args):
        f = getattr(l, name)
        f.restype, f.argtypes = res, list(args)
        return f

    b = os.fsencode(os.path.abspath(path))
    url = fn(cf, "CFURLCreateFromFileSystemRepresentation", P, P, c.c_char_p, c.c_long, c.c_bool)(None, b, len(b), False)
    drop, held = fn(cf, "CFRelease", None, P), [url]
    try:
        doc = fn(cg, "CGPDFDocumentCreateWithURL", P, P)(url)
        if not doc:
            return None
        held.append(doc)
        pg = fn(cg, "CGPDFDocumentGetPage", P, P, c.c_size_t)(doc, page)       # belongs to the document
        if not pg:
            return None
        box = fn(cg, "CGPDFPageGetBoxRect", Rect, P, c.c_int32)(pg, 1)          # the crop box
        turn = fn(cg, "CGPDFPageGetRotationAngle", c.c_int32, P)(pg) % 180
        k = dpi / 72
        w, h = (box.h, box.w) if turn else (box.w, box.h)
        W, H = max(1, round(w * k)), max(1, round(h * k))
        rgb = fn(cg, "CGColorSpaceCreateDeviceRGB", P)()
        held.append(rgb)
        ctx = fn(cg, "CGBitmapContextCreate", P, P, c.c_size_t, c.c_size_t, c.c_size_t, c.c_size_t, P, c.c_uint32)(None, W, H, 8, W * 4, rgb, 5)
        if not ctx:
            return None
        held.append(ctx)
        fn(cg, "CGContextSetRGBFillColor", None, P, D, D, D, D)(ctx, 1, 1, 1, 1)
        fn(cg, "CGContextFillRect", None, P, Rect)(ctx, Rect(0, 0, W, H))
        fn(cg, "CGContextScaleCTM", None, P, D, D)(ctx, k, k)
        m = fn(cg, "CGPDFPageGetDrawingTransform", Affine, P, c.c_int32, Rect, c.c_int32, c.c_bool)(pg, 1, Rect(0, 0, w, h), 0, True)
        fn(cg, "CGContextConcatCTM", None, P, Affine)(ctx, m)
        fn(cg, "CGContextDrawPDFPage", None, P, P)(ctx, pg)
        data = c.string_at(fn(cg, "CGBitmapContextGetData", P, P)(ctx), W * H * 4)
        return Image.frombytes("RGBX", (W, H), data).convert("RGB")
    finally:
        for x in reversed(held):
            if x:
                drop(x)
