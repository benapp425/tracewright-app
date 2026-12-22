"""Add a part (Parts > Add a part): JLC's parts by name or code, each with its pins and its footprint as they would be drawn,
then its symbol and footprint in the project's own library "parts" (tw/partmaker.py)."""
import re, time

from tw import partmaker, sexp
from tw.jlc import Parts, LookupFailed

CODE = re.compile(r"^C\d{2,}$", re.I)


def search(p, q, n=30):
    """[{lcsc, mpn, brand, package, stock, lib, price, describe}] in stock first; a code finds that part."""
    q = (q or "").strip()
    if not q:
        return []
    rows = Parts(p.root, deadline=time.time() + 25).search(q, n)["items"]
    out = [{"lcsc": r["lcsc"], "mpn": r["mpn"], "brand": r["brand"], "package": r["package"], "stock": r["jlc_stock"], "lib": r["lib"],
            "price": r["price_1"], "describe": r["describe"] or ""} for r in rows if r.get("lcsc")]
    if CODE.match(q):
        out = [r for r in out if r["lcsc"].upper() == q.upper()] or out
    return sorted(out, key=lambda r: not r["stock"])


def preview(p, code):
    """What adding the part would give, nothing written: {mpn, package, pins, board (the footprint's drawing), stock?, notes}."""
    from tw.board import Board, _footprint
    r = Parts(p.root, deadline=time.time() + 25).easyeda(code.upper()).get("result") or {}
    pads, body, title = partmaker.jlc_pads(r)
    if not pads:
        raise partmaker.NotDrawn("JLC has no drawing of this part. Claude can draw it from the data sheet.")
    para = ((r.get("dataStr") or {}).get("head") or {}).get("c_para") or {}
    pins = partmaker.jlc_pins(r)
    b = Board()
    b.copper = ["F.Cu", "B.Cu"]
    fp = _footprint(sexp.parse(partmaker.footprint_text("PREVIEW", pads, body)), {}, b)
    j = fp.to_json()
    names = {n: nm for n, nm, _ in pins}
    pre = re.sub(r"\W", "", para.get("pre") or "U") or "U"
    num = lambda n: [(0, int(x)) if x.isdigit() else (1, x) for x in re.split(r"(\d+)", n) if x]
    return {"lcsc": code.upper(), "mpn": para.get("Manufacturer Part") or r.get("title") or code, "package": title,
            "pins": [{"n": n, "name": nm} for n, nm, _ in sorted(pins, key=lambda x: num(x[0]))], "pads": len({x["n"] for x in partmaker._pads(pads) if x["n"]}),
            "board": {"pads": [x for x in j["pads"] if x["n"] or x["d"]], "g": j["g"], "cy": j["cy"]},
            "stock_parts": partmaker.stock_chip(pre, title, pads),
            "notes": [f"Pads {a} and {b} are {mm:g} mm apart" for a, b, mm in partmaker.overlaps(partmaker._pads(pads), names)[:3]]}


def add(p, code):
    """The part made in the project: from_jlc's answer."""
    try:
        return partmaker.from_jlc(p.tw, code)
    except LookupFailed as e:
        raise partmaker.NotDrawn(str(e))
