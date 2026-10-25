"""How a schematic reads, sheet by sheet, as a number a person would agree with (0-100), and what costs it.

    score(project) -> {"total", "sheets": [{"file", "score", "parts": {name: 0-100}, "worst": [lines]}]}

  crossings     wires that cross with no junction: a reader has to check each one
  corners       corners per wire: a wire with several bends reads as a maze
  labels        labels crammed against each other (closer than 2.54 mm)
  fill          how much of the page is used: a quarter to three quarters reads well
  flow          input connectors (power, USB, battery, debug) on the left half, other connectors on the right
  critic        the notes, support-part and connector-pin findings (sch.notes, sch.support, sch.labels)
"""
import collections, math, os, re

from .. import sexp

PAPER = {"A4": (297, 210), "A3": (420, 297), "A2": (594, 420), "A1": (841, 594), "A": (279.4, 215.9),
         "B": (431.8, 279.4), "C": (558.8, 431.8)}
IN_WORDS = re.compile(r"USB|POWER|BATT|\bDC\b|JACK|VIN|INPUT|CHARG|SOLAR|DEBUG|SWD|JTAG|PROG|UART|CONSOLE", re.I)
CONN = re.compile(r"^(J|P|CN|X|XS|XP)\d", re.I)


def _xy(n):
    return (float(n[1]), float(n[2]))


def _sheet(path):
    root = sexp.parse(open(path, encoding="utf-8").read())
    paper = str(sexp.value(root, "paper", "A4"))
    wires, junctions, labels, symbols = [], set(), [], []
    for c in root:
        if not isinstance(c, list) or not c:
            continue
        if c[0] == "wire":
            pts = [_xy(q) for q in sexp.findall(sexp.find(c, "pts") or [], "xy")]
            wires.append(pts)
        elif c[0] == "junction":
            at = sexp.find(c, "at")
            if at:
                junctions.add((round(float(at[1]), 2), round(float(at[2]), 2)))
        elif c[0] in ("label", "global_label", "hierarchical_label"):
            at = sexp.find(c, "at")
            if at:
                labels.append((str(c[1]), (float(at[1]), float(at[2]))))
        elif c[0] == "symbol":
            at = sexp.find(c, "at")
            lib = str(sexp.value(c, "lib_id", ""))
            ref = next((str(p[2]) for p in sexp.findall(c, "property") if len(p) > 2 and p[1] == "Reference"), "")
            val = next((str(p[2]) for p in sexp.findall(c, "property") if len(p) > 2 and p[1] == "Value"), "")
            if at and not lib.startswith("power:"):
                symbols.append((ref, val, (float(at[1]), float(at[2]))))
    return paper, wires, junctions, labels, symbols


def _crossings(wires, junctions):
    segs = []
    for wi, pts in enumerate(wires):
        for a, b in zip(pts, pts[1:]):
            segs.append((wi, a, b))
    segs.sort(key=lambda s: min(s[1][0], s[2][0]))
    n = 0
    where = []
    for i, (wi, a, b) in enumerate(segs):
        ax0, ax1 = sorted((a[0], b[0]))
        ay0, ay1 = sorted((a[1], b[1]))
        for wj, c, d in segs[i + 1:]:
            if min(c[0], d[0]) > ax1 + 1e-6:
                break
            if wj == wi:
                continue
            cy0, cy1 = sorted((c[1], d[1]))
            if max(c[0], d[0]) < ax0 - 1e-6 or cy1 < ay0 - 1e-6 or cy0 > ay1 + 1e-6:
                continue
            p = _cross_point(a, b, c, d)
            if p is None:
                continue
            key = (round(p[0], 2), round(p[1], 2))
            ends = {(round(q[0], 2), round(q[1], 2)) for q in (a, b, c, d)}
            if key in junctions or key in ends:
                continue
            n += 1
            if len(where) < 5:
                where.append(key)
    return n, where


def _cross_point(a, b, c, d):
    """Where two segments cross in the middle of both (not at an end), or None."""
    r = (b[0] - a[0], b[1] - a[1])
    s = (d[0] - c[0], d[1] - c[1])
    den = r[0] * s[1] - r[1] * s[0]
    if abs(den) < 1e-9:
        return None
    t = ((c[0] - a[0]) * s[1] - (c[1] - a[1]) * s[0]) / den
    u = ((c[0] - a[0]) * r[1] - (c[1] - a[1]) * r[0]) / den
    if 1e-6 < t < 1 - 1e-6 and 1e-6 < u < 1 - 1e-6:
        return (a[0] + t * r[0], a[1] + t * r[1])
    return None


def sheet_score(path, critic_hits=0):
    paper, wires, junctions, labels, symbols = _sheet(path)
    W, H = PAPER.get(paper, PAPER["A4"])
    parts, worst = {}, []
    cross, where = _crossings(wires, junctions)
    parts["crossings"] = max(0, 100 - 12 * cross)
    if cross:
        worst.append(f"{cross} wire crossing{'s' if cross > 1 else ''} without a junction, e.g. at "
                     + ", ".join(f"({x:.1f}, {y:.1f})" for x, y in where[:3]))
    bends = [max(0, len(w) - 2) for w in wires]
    many = sum(1 for b in bends if b >= 3)
    parts["corners"] = max(0, 100 - 10 * many)
    if many:
        worst.append(f"{many} wire{'s' if many > 1 else ''} with three or more corners")
    close = 0
    pts = sorted(p for _, p in labels)
    for i, p in enumerate(pts):
        for q in pts[i + 1:i + 8]:
            if abs(q[0] - p[0]) < 2.54 and abs(q[1] - p[1]) < 1.2 and p != q:
                close += 1
    parts["labels"] = max(0, 100 - 8 * close)
    if close:
        worst.append(f"{close} label{'s' if close > 1 else ''} crammed against another")
    xs = [p[0] for _, _, p in symbols] + [p[0] for _, p in labels] + [q[0] for w in wires for q in w]
    ys = [p[1] for _, _, p in symbols] + [p[1] for _, p in labels] + [q[1] for w in wires for q in w]
    if xs:
        used = (max(xs) - min(xs) + 20) * (max(ys) - min(ys) + 20) / (W * H)
        parts["fill"] = 100 if 0.25 <= used <= 0.8 else max(0, int(100 - 250 * (0.25 - used))) if used < 0.25 else \
            max(0, int(100 - 250 * (used - 0.8)))
        if used < 0.2:
            worst.append(f"the drawing fills {100 * used:.0f} % of the {paper} page: a smaller page reads better")
    conns = [(r, v, p) for r, v, p in symbols if CONN.match(r)]
    if len(conns) >= 2 and xs:
        mid = (min(xs) + max(xs)) / 2
        good = sum(1 for r, v, p in conns if (p[0] <= mid) == bool(IN_WORDS.search(v)))
        parts["flow"] = round(100 * good / len(conns))
    parts["critic"] = max(0, 100 - 10 * critic_hits)
    weights = {"crossings": 3, "corners": 1, "labels": 2, "fill": 1, "flow": 1, "critic": 2}
    score = round(sum(parts[k] * weights[k] for k in parts) / sum(weights[k] for k in parts))
    return {"file": os.path.basename(path), "score": score, "parts": parts, "worst": worst}


def score(project):
    from . import critic as _critic
    files = sorted(f for f in os.listdir(project.hw) if f.endswith(".kicad_sch")) if project.hw else []
    crit = _critic(project)
    hits = collections.Counter()
    for line in crit.get("items") or []:
        m = re.search(r"([\w\-]+\.kicad_sch)", line)
        hits[m.group(1) if m else ""] += 1
    sheets = []
    for f in files:
        try:
            sheets.append(sheet_score(os.path.join(project.hw, f), hits.get(f, 0) + (hits.get("", 0) if len(files) == 1 else 0)))
        except Exception as e:
            sheets.append({"file": f, "score": None, "error": f"{type(e).__name__}: {e}"[:160]})
    scored = [s["score"] for s in sheets if s.get("score") is not None]
    return {"total": round(sum(scored) / len(scored)) if scored else None, "sheets": sheets}
