"""Symbols and footprints made for a project: a footprint from its numbers (a data sheet's land pattern), or both from the
part's own drawing at JLC / LCSC. What is drawn round the pads -- the body, the silkscreen kept off the pads, the pin-1
mark, the courtyard, the paste of a large pad in windows -- follows KiCad's library convention.

    footprint_text(name, pads, body, ...)        a .kicad_mod's text
    draw_footprint(project, name, pads, ...)     the same, saved in the project's own library -> "Lib:NAME"
    from_jlc(project, "C6186")                   {"symbol", "footprint", "fields", "pins", "notes"} from JLC's drawing

pads: [{n, x, y, w, h, shape?: rect | round | oval | circle, turn?, drill? (mm, or [w, h] for a slot), plated? (false for a
peg's hole), paste?: false}] in mm from the part's middle, y down, as KiCad has them. A row: {n: 1, to: 8, x, y, step: [dx,
dy], w, h} stands for pads 1 to 8, each `step` on from the last.
"""
import math, os, re

from . import geom, sexp
from .sexp import Q

SILK, FAB, YARD = 0.12, 0.10, 0.05       # line widths, as KiCad's libraries have them
OFF_PAD = 0.2                            # silkscreen from a pad's copper
UNIT = 0.254                             # EasyEDA's unit (10 mil) in mm


class NotDrawn(ValueError):
    """A part or footprint that cannot be drawn from what was given, with the reason."""


# ------------------------------------------------------------------- pads
def _pads(pads):
    out = []
    for p in pads or []:
        p = dict(p)
        if p.get("to") is not None:
            a, b = int(p["n"]), int(p["to"])
            dx, dy = p.get("step") or (0, 0)
            for k in range(abs(b - a) + 1):
                out.append({**p, "n": str(a + (k if b >= a else -k)), "x": float(p["x"]) + dx * k, "y": float(p["y"]) + dy * k})
        else:
            out.append(p)
    if not out:
        raise NotDrawn("no pads")
    for p in out:
        p["n"] = str(p.get("n") if p.get("n") is not None else "")
        for k in ("x", "y", "w", "h"):
            try:
                p[k] = float(p[k])
            except (KeyError, TypeError, ValueError):
                raise NotDrawn(f"pad {p['n'] or '?'} needs x, y, w and h in mm")
        if p["w"] <= 0 or p["h"] <= 0 or max(p["w"], p["h"]) > 60:
            raise NotDrawn(f"pad {p['n'] or '?'} is {p['w']:g} x {p['h']:g} mm: check the numbers (mm, not mil)")
        d = p.get("drill")
        p["drill"] = None if not d else (float(d[0]), float(d[1])) if isinstance(d, (list, tuple)) else (float(d), float(d))
        if p["drill"] and p.get("plated", True) and min(p["w"] - p["drill"][0], p["h"] - p["drill"][1]) < 0.2 - 1e-6:
            raise NotDrawn(f"pad {p['n'] or '?'}: a {p['drill'][0]:g} mm hole in {p['w']:g} x {p['h']:g} mm leaves too thin a ring")
        p["turn"] = float(p.get("turn") or 0.0)
    return out


def _outline(p):
    return p["poly"] if p.get("poly") else geom.rect_poly(p["x"], p["y"], p["w"], p["h"], p["turn"])


def overlaps(pads, names=None):
    """[(a, b, mm)] pads of different numbers closer than 0.1 mm: a wrong pitch or size. names: {number: pin name}; pads of
    one name may touch (a USB-C receptacle's A12 and B1)."""
    names = names or {}
    out = []
    ps = [(p, _outline(p)) for p in pads if p["n"] and p.get("plated", True)]
    for i, (p, a) in enumerate(ps):
        for q, b in ps[i + 1:]:
            if p["n"] == q["n"] or names.get(p["n"]) and names.get(p["n"]) == names.get(q["n"]) or math.hypot(p["x"] - q["x"], p["y"] - q["y"]) > (max(p["w"], p["h"]) + max(q["w"], q["h"])):
                continue
            if geom.inside((q["x"], q["y"]), a) or geom.inside((p["x"], p["y"]), b):
                d = 0.0
            else:
                d = min(geom.seg_seg_dist(s, t, u, v) for s, t in zip(a, a[1:] + a[:1]) for u, v in zip(b, b[1:] + b[:1]))
            if d < 0.1:
                out.append((p["n"], q["n"], round(d, 3)))
    return out


def _pad(p):
    at = ["at", round(p["x"], 4), round(p["y"], 4)] + ([round(p["turn"], 3)] if p["turn"] else [])
    size = ["size", round(p["w"], 4), round(p["h"], 4)]
    if p["drill"]:
        dx, dy = p["drill"]
        drill = ["drill", round(dx, 4)] if abs(dx - dy) < 1e-6 else ["drill", "oval", round(dx, 4), round(dy, 4)]
        if not p.get("plated", True):
            w, h = max(p["w"], dx), max(p["h"], dy)
            return [["pad", Q(""), "np_thru_hole", "circle" if abs(w - h) < 1e-6 else "oval", at, ["size", round(w, 4), round(h, 4)], drill,
                     ["layers", Q("*.Cu"), Q("*.Mask")]]]
        shape = "rect" if p.get("shape") == "rect" or p["n"] in ("1", "A1") and p.get("shape") is None else \
            "circle" if abs(p["w"] - p["h"]) < 1e-6 else "oval"
        return [["pad", Q(p["n"]), "thru_hole", shape, at, size, drill, ["layers", Q("*.Cu"), Q("*.Mask")], ["remove_unused_layers", "no"]]]
    big = p["w"] * p["h"] > 5.0 and min(p["w"], p["h"]) > 1.6
    paste = p.get("paste", True)
    layers = ["layers", Q("F.Cu"), Q("F.Mask")] + ([Q("F.Paste")] if paste and not big else [])
    if p.get("poly"):
        x, y = p["x"], p["y"]
        pts = ["pts"] + [["xy", round(a - x, 4), round(b - y, 4)] for a, b in p["poly"]]
        m = min(p["w"], p["h"], 0.4)
        out = [["pad", Q(p["n"]), "smd", "custom", ["at", round(x, 4), round(y, 4)], ["size", round(m / 2, 4), round(m / 2, 4)], layers,
                ["options", ["clearance", "outline"], ["anchor", "circle"]],
                ["primitives", ["gr_poly", pts, ["width", 0], ["fill", "yes"]]]]]
    else:
        shape = p.get("shape") or "round"
        kind = {"rect": "rect", "oval": "oval", "circle": "circle"}.get(shape, "roundrect")
        out = [["pad", Q(p["n"]), "smd", kind, at, size, layers]]
        if kind == "roundrect":
            out[0].append(["roundrect_rratio", round(min(0.25, 0.25 / min(p["w"], p["h"])), 4)])
    if big and paste:                                    # a large pad's paste in windows, about 60 % of it: it would float the part
        nx, ny = max(1, round(p["w"] / 1.5)), max(1, round(p["h"] / 1.5))
        sx, sy = p["w"] / nx, p["h"] / ny
        a = math.radians(-p["turn"])
        for i in range(nx):
            for j in range(ny):
                u, v = (i + 0.5) * sx - p["w"] / 2, (j + 0.5) * sy - p["h"] / 2
                out.append(["pad", Q(""), "smd", "roundrect", ["at", round(p["x"] + u * math.cos(a) - v * math.sin(a), 4), round(p["y"] + u * math.sin(a) + v * math.cos(a), 4)]
                            + ([round(p["turn"], 3)] if p["turn"] else []), ["size", round(sx * 0.78, 4), round(sy * 0.78, 4)], ["layers", Q("F.Paste")],
                            ["roundrect_rratio", 0.15]])
    return out


# ------------------------------------------------------------------- what goes round them
def _line(a, b, layer, w):
    r = lambda v: round(v, 3) + 0.0
    return ["fp_line", ["start", r(a[0]), r(a[1])], ["end", r(b[0]), r(b[1])], ["stroke", ["width", w], ["type", "solid"]], ["layer", Q(layer)]]


def _poly(pts, layer, w, fill):
    return ["fp_poly", ["pts"] + [["xy", round(x, 3) + 0.0, round(y, 3) + 0.0] for x, y in pts], ["stroke", ["width", w], ["type", "solid"]],
            ["fill", "yes" if fill else "no"], ["layer", Q(layer)]]


def _silk(a, b, boxes):
    """The parts of a straight silk line that stay off the pads."""
    L = geom.dist(a, b)
    ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
    cuts = []
    for x0, y0, x1, y1 in boxes:
        m = OFF_PAD + SILK / 2
        t = [0.0, L]
        for p, u, lo, hi in ((a[0], ux, x0 - m, x1 + m), (a[1], uy, y0 - m, y1 + m)):
            if abs(u) < 1e-9:
                if not lo < p < hi:
                    t = None
                    break
            else:
                s = sorted(((lo - p) / u, (hi - p) / u))
                t = [max(t[0], s[0]), min(t[1], s[1])]
        if t and t[0] < t[1]:
            cuts.append(t)
    out, at = [], 0.0
    for s, e in sorted(cuts) + [[L, L]]:
        if s - at > 0.15:
            out.append(((a[0] + ux * at, a[1] + uy * at), (a[0] + ux * s, a[1] + uy * s)))
        at = max(at, e)
    return out


def _mark(first, others, body):
    """Pin 1's mark: a small triangle beside its pad, pointing at it, on the first side that is free."""
    x0, y0, x1, y1 = geom.bbox(_outline(first))
    cx, cy, d, s = (x0 + x1) / 2, (y0 + y1) / 2, OFF_PAD + SILK / 2 + 0.03, 0.24
    out = 1 if cx > (body[0] + body[2]) / 2 else -1
    down = 1 if cy > (body[1] + body[3]) / 2 else -1
    ways = {"y": [(cx, cy + down * ((y1 - y0) / 2 + d)), 0, down], "x": [(cx + out * ((x1 - x0) / 2 + d), cy), out, 0]}
    side = abs(cx - (body[0] + body[2]) / 2) / max(body[2] - body[0], 0.1) > abs(cy - (body[1] + body[3]) / 2) / max(body[3] - body[1], 0.1)
    for k in (("y", "x") if side else ("x", "y")):
        (px, py), ux, uy = ways[k]
        tri = [(px, py), (px + ux * 0.33 - uy * s, py + uy * 0.33 - ux * s), (px + ux * 0.33 + uy * s, py + uy * 0.33 + ux * s)]
        bx = geom.bbox(tri)
        if not any(geom.bbox_overlap(bx, o, OFF_PAD + SILK / 2) for o in others) and (k == "x" or not geom.bbox_overlap(bx, body, 0.0) or True):
            return tri
    return None


def footprint_text(name, pads, body=None, descr="", tags="", height=None, yard=None, mark=True):
    """The footprint as a .kicad_mod. body: [w, h] about the middle, or [x0, y0, x1, y1], in mm (default: inside the pads).
    yard: the courtyard's margin (0.25 mm; 0.5 round a part with plated holes)."""
    pads = _pads(pads)
    boxes = [geom.bbox(_outline(p)) for p in pads]
    allp = geom.bbox_union(boxes)
    if body is None:
        b = [allp[0], allp[1], allp[2], allp[3]]
    elif len(body) == 2:
        b = [-float(body[0]) / 2, -float(body[1]) / 2, float(body[0]) / 2, float(body[1]) / 2]
    else:
        b = [float(v) for v in body]
    if b[2] - b[0] <= 0.1 or b[3] - b[1] <= 0.1:
        raise NotDrawn("the body needs a width and a height in mm")
    holes = any(p["drill"] and p.get("plated", True) for p in pads)
    m = float(yard) if yard is not None else 0.5 if holes else 0.25
    yb = [math.floor((min(allp[0], b[0]) - m) * 100) / 100, math.floor((min(allp[1], b[1]) - m) * 100) / 100,
          math.ceil((max(allp[2], b[2]) + m) * 100) / 100, math.ceil((max(allp[3], b[3]) + m) * 100) / 100]
    text = lambda what, val, x, y, layer, size=1.0, thick=0.15: [
        "property", Q(what), Q(val), ["at", round(x, 3), round(y, 3), 0], ["layer", Q(layer)],
        ["effects", ["font", ["size", size, size], ["thickness", thick]]]]
    fp = ["footprint", Q(name), ["version", 20241229], ["generator", Q("tracewright")], ["generator_version", Q("9.0")], ["layer", Q("F.Cu")]]
    if descr:
        fp.append(["descr", Q(descr)])
    if tags:
        fp.append(["tags", Q(tags)])
    cx = (yb[0] + yb[2]) / 2
    fp += [text("Reference", "REF**", cx, yb[1] - 0.85, "F.SilkS"), text("Value", name, cx, yb[3] + 0.85, "F.Fab"),
           ["attr", "through_hole" if holes else "smd"]]
    # silkscreen: the body's outline a hair outside it, off the pads
    o = SILK / 2 + 0.05
    c = [(b[0] - o, b[1] - o), (b[2] + o, b[1] - o), (b[2] + o, b[3] + o), (b[0] - o, b[3] + o)]
    for p, q in zip(c, c[1:] + c[:1]):
        fp += [_line(s, e, "F.SilkS", SILK) for s, e in _silk(p, q, boxes)]
    first = next((p for p in pads if p["n"] in ("1", "A1", "K")), None)
    if mark and first is not None and len({p["n"] for p in pads if p["n"]}) > 2:
        tri = _mark(first, [bx for p, bx in zip(pads, boxes) if p is not first], b)
        if tri:
            fp.append(_poly(tri, "F.SilkS", SILK, True))
    # the body on the fab layer, its pin-1 corner cut
    w, h = b[2] - b[0], b[3] - b[1]
    k = min(1.0, 0.25 * min(w, h))
    if first is not None:
        nx, ny = min((b[0], b[2]), key=lambda v: abs(v - first["x"])), min((b[1], b[3]), key=lambda v: abs(v - first["y"]))
    else:
        nx, ny = b[0], b[1]
    pts = []
    for x, y in ((b[0], b[1]), (b[2], b[1]), (b[2], b[3]), (b[0], b[3])):
        if (x, y) == (nx, ny) and mark:
            ix, iy = (k if x == b[0] else -k), (k if y == b[1] else -k)
            two = [(x + ix, y), (x, y + iy)]
            pts += two if (x == b[2]) != (y == b[1]) else two[::-1]
        else:
            pts.append((x, y))
    pts = _around(pts)
    fp.append(_poly(pts, "F.Fab", FAB, False))
    y = [(yb[0], yb[1]), (yb[2], yb[1]), (yb[2], yb[3]), (yb[0], yb[3])]
    fp += [_line(p, q, "F.CrtYd", YARD) for p, q in zip(y, y[1:] + y[:1])]
    size = max(0.3, min(1.0, 0.22 * max(w, h), 0.5 * min(w, h)))
    fp.append(["fp_text", "user", Q("${REFERENCE}"), ["at", round((b[0] + b[2]) / 2, 3) + 0.0, round((b[1] + b[3]) / 2, 3) + 0.0, 0 if w >= h else 90], ["layer", Q("F.Fab")],
               ["effects", ["font", ["size", round(size, 2), round(size, 2)], ["thickness", round(size * 0.15, 3)]]]])
    for p in pads:
        fp += _pad(p)
    return sexp.dumps(fp) + "\n"


def _around(pts):
    """Points of a convex outline in order round its middle."""
    cx, cy = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
    return sorted(pts, key=lambda p: math.atan2(p[1] - cy, p[0] - cx))


# ------------------------------------------------------------------- into the project
def _name(s):
    return re.sub(r"[^\w.,+-]+", "_", (s or "").strip()).strip("_")[:80]


def _libs(project, stem="parts"):
    """The project's library of parts made for it, "parts": its symbols and its .pretty (made, and listed in the project's
    tables, when missing). A library of its own: a schematic drawn by script writes the project's other one afresh."""
    from .libtable import add_lib
    lib = os.path.join(project.hw, "lib")
    sym, fp = os.path.join(lib, f"{stem}.kicad_sym"), os.path.join(lib, f"{stem}.pretty")
    os.makedirs(fp, exist_ok=True)
    if not os.path.exists(sym):
        with open(sym, "w", encoding="utf-8") as f:
            f.write('(kicad_symbol_lib\n\t(version 20241209)\n\t(generator "tracewright")\n\t(generator_version "10.0")\n)\n')
    add_lib(project.hw, "sym", stem, f"${{KIPRJMOD}}/lib/{stem}.kicad_sym", "parts made for this project")
    add_lib(project.hw, "fp", stem, f"${{KIPRJMOD}}/lib/{stem}.pretty", "footprints made for this project")
    return stem, sym, fp


def draw_footprint(project, name, pads, body=None, descr="", tags="", yard=None, names=None):
    """The footprint saved in the project's library: {"footprint": "Lib:NAME", "path", "notes"}. One of that name is replaced."""
    name = _name(name)
    if not name:
        raise NotDrawn("the footprint needs a name")
    text = footprint_text(name, pads, body, descr, tags, yard=yard)
    stem, _, d = _libs(project)
    path = os.path.join(d, name + ".kicad_mod")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    near = overlaps(_pads(pads), names)
    notes = [f"pads {a} and {b} are {mm:g} mm apart: check the pitch and the sizes" for a, b, mm in near[:6]]
    return {"footprint": f"{stem}:{name}", "path": path, "notes": notes}


GND = re.compile(r"^(?:[ADPSC]?GND\w*|[ADP]?VSS\w*|VEE|EP|E?PAD|EXP|THERMAL|SHIELD|SH|EH|MP|GND.*)\d*$", re.I)
PWR = re.compile(r"^(?:[ADPV]?V(?:CC|DD|IN|BAT|BUS|M|S|IO|PP|DDA|DDIO|DRAIN|SYS|REF)?[\w.+]*|[ADP]VDD\w*|VDD\w*|VCC\w*|\+?\d+V\d*|\+?\d+\.\d+V|VBAT\w*|VBUS\w*|VIN\w*)$")
OUT = re.compile(r"(OUT|^SW\d*$|^LX|^PH\d*$|^PG\w*$|PGOOD|POWERGOOD|^N?INT\w*|FAULT|ALERT|IRQ|DOUT|SDO|^TX|^Q\d*|MISO|^GH|^GL)", re.I)
IN = re.compile(r"(^N?EN\w*|IN[+-]?\d*$|^IN|SHDN|RESET|RST|^SCL|^SCK|SCLK|^N?CS|^N?SS$|SDI|MOSI|^RX|^FB|^A\d$|ADDR|^D\d*$|CLK|^BOOT|^G$|^B$)", re.I)
NC = re.compile(r"^(?:NC|N/C|DNC|N\.C\.?|RESERVED|RSVD)\d*$", re.I)


def symbol_for(name, pins, footprint="", datasheet="", descr="", prefix="U", value=None):
    """A box symbol from [(number, name, type or None)]: supplies on top, grounds below, inputs left, outputs right, the rest
    where there is room, pins of one name stacked."""
    from .sch import kisch
    num = lambda n: [(0, int(x)) if x.isdigit() else (1, x) for x in re.split(r"(\d+)", str(n)) if x]
    plain = lambda nm: re.sub(r"[(/].*$", "", nm) if len(nm) > 14 and re.match(r"^\w+[(/]", nm) else nm       # PB5(PCINT5/RESET/...): PB5
    pins = sorted([(str(n), plain((nm or "").strip()) or str(n), ty) for n, nm, ty in pins], key=lambda p: num(p[0]))
    sides = {"left": [], "right": [], "top": [], "bottom": []}
    rest = []
    for n, nm, ty in pins:
        if NC.match(nm):
            sides["right"].append((n, nm, "no_connect"))
        elif GND.match(nm):
            sides["bottom"].append((n, nm, "power_in" if not re.match(r"^(SH|EH|MP|SHIELD)", nm, re.I) else "passive"))
        elif re.search(r"OUT", nm, re.I) and PWR.match(nm):
            sides["right"].append((n, nm, "power_out"))
        elif PWR.match(nm) and ty not in ("input", "output"):
            sides["top"].append((n, nm, "power_in"))
        elif ty == "output" or OUT.search(nm):
            sides["right"].append((n, nm, ty or "output"))
        elif ty == "input" or IN.search(nm):
            sides["left"].append((n, nm, ty or "input"))
        else:
            rest.append((n, nm, ty or ("bidirectional" if len(pins) > 6 else "passive")))
    family = lambda nm: re.sub(r"\d+.*$", "", nm)
    fams = {}
    for p in rest:
        fams.setdefault(family(p[1]), []).append(p)
    for f in sorted(fams.values(), key=lambda v: num(v[0][0])):          # a port stays together
        s = min(("left", "right"), key=lambda k: len(sides[k]))
        other = "right" if s == "left" else "left"
        if len(f) > 24 or len(fams) == 1 and len(f) > 3 and not sides[other]:
            sides["left"] += f[:(len(f) + 1) // 2]
            sides["right"] += f[(len(f) + 1) // 2:]
        else:
            sides[s] += f
    unit = {"width": 10.16}
    for k, ps in sides.items():
        out, seen, last = [], {}, None
        for n, nm, ty in ps:
            if nm in seen and ty in ("power_in", "passive"):              # the pins of one supply: one place, the rest hidden under it
                out.insert(seen[nm] + 1, (n, nm, "passive", "hide"))
                continue
            if k in ("left", "right") and last is not None and family(nm) != last and len(ps) > 8 and out and out[-1] is not None:
                out.append(None)
            seen[nm] = len(out)
            out.append((n, nm, ty))
            last = family(nm)
        unit[k] = out
    return kisch.make_ic(_name(name), [unit], ref=prefix, value=value or name, footprint=footprint, datasheet=datasheet, description=descr)


def _save_symbol(project, sym):
    stem, path, _ = _libs(project)
    cur = open(path, encoding="utf-8").read()
    t = sexp.parse(cur, spans=True)
    body = sexp.dumps(sym.tree, 1).strip("\n")
    old = next((n for n in sexp.findall(t, "symbol") if str(n[1]) == sym.name), None)
    if old is not None:
        cur = cur[:old.span[0]] + body.lstrip() + cur[old.span[1]:]
    else:
        end = cur.rstrip().rfind(")")
        cur = cur[:end].rstrip("\n") + "\n\t" + body.lstrip() + "\n" + cur[end:]
    with open(path, "w", encoding="utf-8") as f:
        f.write(cur)
    return f"{stem}:{sym.name}"


# ------------------------------------------------------------------- JLC's own drawing of a part
TYPES = {"1": "input", "2": "output", "3": "bidirectional", "4": "power_in"}


def jlc_pins(r):
    """[(number, name, type or None)] from the part's symbol at JLC."""
    out = []
    for s in (r.get("dataStr") or {}).get("shape") or []:
        if not s.startswith("P~"):
            continue
        parts = [x.split("~") for x in s.split("^^")]
        try:
            num = parts[4][4] if len(parts) > 4 and len(parts[4]) > 4 and parts[4][4] else parts[0][3]
            name = parts[3][4] if len(parts) > 3 and len(parts[3]) > 4 else ""
            out.append((num, re.sub(r"\s+", "", name), TYPES.get(parts[0][2])))
        except IndexError:
            continue
    return out


def _numbers(s):
    return [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?(?:e-?\d+)?", s or "")]


def jlc_pads(r):
    """(pads in this module's form, body box or None, footprint title) from the part's footprint at JLC."""
    pk = r.get("packageDetail") or {}
    ds = pk.get("dataStr") or {}
    head = ds.get("head") or {}
    ox, oy = float(head.get("x", 0) or 0), float(head.get("y", 0) or 0)
    X, Y = lambda v: (float(v) - ox) * UNIT, lambda v: (float(v) - oy) * UNIT
    pads, body, silk = [], [], []
    for s in ds.get("shape") or []:
        f = s.split("~")
        try:
            if f[0] == "PAD":
                kind, w, h, layer, turn = f[1], float(f[4]) * UNIT, float(f[5]) * UNIT, f[6], float(f[11] or 0) % 180
                hole, slot = float(f[9] or 0) * 2 * UNIT, float(f[13] or 0) * UNIT if len(f) > 13 else 0.0
                p = {"n": f[8], "x": X(f[2]), "y": Y(f[3]), "w": w, "h": h, "turn": turn}
                p["shape"] = {"ELLIPSE": "circle" if abs(w - h) < 1e-3 else "oval", "OVAL": "oval", "RECT": "round"}.get(kind, "round")
                if kind == "POLYGON" and f[10]:
                    q = _numbers(f[10])
                    pts = [(X(a), Y(b)) for a, b in zip(q[::2], q[1::2])]
                    x0, y0, x1, y1 = geom.bbox(pts)
                    p.update(x=(x0 + x1) / 2, y=(y0 + y1) / 2, w=x1 - x0, h=y1 - y0, turn=0.0)
                    if abs(abs(geom.area(pts)) - (x1 - x0) * (y1 - y0)) > 0.02 * (x1 - x0) * (y1 - y0):
                        p["poly"] = [(round(a, 4), round(b, 4)) for a, b in pts]
                if hole:
                    p["drill"] = hole if slot <= hole else ([slot, hole] if w >= h else [hole, slot])
                    p["plated"] = not (len(f) > 15 and f[15] == "N")
                    p["shape"] = "rect" if kind == "RECT" else None
                elif layer == "2":
                    continue                                         # copper on the far side: not a part this can draw
                pads.append(p)
            elif f[0] == "HOLE":
                d = float(f[3]) * 2 * UNIT
                pads.append({"n": "", "x": X(f[1]), "y": Y(f[2]), "w": d, "h": d, "drill": d, "plated": False})
            elif f[0] == "SOLIDREGION" and f[1] == "99":
                q = _numbers(re.sub(r"A[^ML]*?(?=[MLZA]|$)", " ", f[3]))
                body += [(X(a), Y(b)) for a, b in zip(q[::2], q[1::2])]
            elif f[0] == "TRACK" and f[2] in ("3", "13"):
                q = _numbers(f[4])
                silk += [(X(a), Y(b)) for a, b in zip(q[::2], q[1::2])]
        except (IndexError, ValueError):
            continue
    box = geom.bbox(body) if len(body) > 2 else None
    title = pk.get("title") or ""
    if box is None:                                                 # from the name JLC gives it (L6.5-W3.4), else the silkscreen
        m, k = re.search(r"[_-]L([\d.]+)", title), re.search(r"[_-]W([\d.]+)", title)
        if m and k and pads:
            a, b = float(m.group(1).rstrip(".")), float(k.group(1).rstrip("."))
            if silk:
                x0, y0, x1, y1 = geom.bbox(silk)
                if (x1 - x0 > y1 - y0) != (a > b):
                    a, b = b, a
            box = (-a / 2, -b / 2, a / 2, b / 2)
        elif silk:
            box = geom.bbox(silk)
    return pads, box, title


CHIP = {"0201": "0603", "0402": "1005", "0603": "1608", "0805": "2012", "1206": "3216", "1210": "3225", "2010": "5025", "2512": "6332"}
CHIPS = {"R": ("Resistor_SMD:R", "Device:R"), "C": ("Capacitor_SMD:C", "Device:C"), "L": ("Inductor_SMD:L", "Device:L"),
         "FB": ("Inductor_SMD:L", "Device:FerriteBead"), "LED": ("LED_SMD:LED", "Device:LED"), "F": ("Fuse:Fuse", "Device:Fuse")}


def stock_chip(pre, title, pads):
    """KiCad's own (symbol, footprint) for a two-pad chip part of a standard size, or None."""
    m = re.match(r"^(?:LED|FB|[RCLF])-?_?(\d{4})(?!\d)", title or "")
    if len([p for p in pads if p["n"]]) != 2 or not m or m.group(1) not in CHIP or pre not in CHIPS:
        return None
    fp, sym = CHIPS[pre]
    return sym, f"{fp}_{m.group(1)}_{CHIP[m.group(1)]}Metric"


def from_jlc(project, code, name=None, symbol=True):
    """The part's symbol and footprint in the project's own library, from its drawing at JLC. Raises NotDrawn when JLC has none."""
    from .jlc import Parts
    P = Parts(project.root)
    r = P.easyeda(code.strip().upper()).get("result") or {}
    pads, body, title = jlc_pads(r)
    if not pads:
        raise NotDrawn(f"JLC has no drawing of {code}: draw the footprint from the data sheet's land pattern")
    para = ((r.get("dataStr") or {}).get("head") or {}).get("c_para") or {}
    mpn = para.get("Manufacturer Part") or r.get("title") or code
    nm = _name(name or title or mpn)
    ds = {}
    try:
        ds = P.detail(code.strip().upper()) or {}
    except Exception:                                               # its data sheet link is a nicety
        pass
    pins = jlc_pins(r)
    maker = re.sub(r"\([^)]*[^\x00-\x7f][^)]*\)", "", para.get("Manufacturer") or "").strip()       # TI(德州仪器)
    fields = {"MPN": mpn, "Manufacturer": ds.get("brand") or maker, "LCSC": code.strip().upper(), "Datasheet": ds.get("datasheet") or "",
              "Description": (ds.get("description") or r.get("description") or "")[:160]}
    fields = {k: v for k, v in fields.items() if v}
    pre = re.sub(r"\W", "", para.get("pre") or "U") or "U"
    stock = None if name else stock_chip(pre, title, pads)
    if stock:
        return {"symbol": stock[0], "footprint": stock[1], "fields": fields, "pins": pins, "notes": ["a standard chip part: KiCad's own symbol and footprint"]}
    fp = draw_footprint(project, nm, pads, body, descr=f"{mpn}, {title} (JLC / LCSC {code})", tags=f"{mpn} {code}",
                        names={n: nm2 for n, nm2, _ in pins})
    out = {"footprint": fp["footprint"], "fields": fields, "pins": pins, "notes": list(fp["notes"])}
    numbers = {p["n"] for p in _pads(pads) if p["n"]}
    named = {n for n, _, _ in pins}
    if named != numbers and pins:
        extra, short = sorted(named - numbers), sorted(numbers - named)
        out["notes"].append("the symbol's pins and the footprint's pads differ" + (f"; pins without a pad: {', '.join(extra[:8])}" if extra else "") +
                            (f"; pads without a pin: {', '.join(short[:8])}" if short else ""))
        pins += [(n, "MP" if re.match(r"^\D*$|^0$", n) else n, "passive") for n in short]
    if symbol and pins and not (len(numbers) == 2 and pre in ("R", "C", "L", "D", "LED", "F", "FB")):
        s = symbol_for(mpn, pins, footprint=out["footprint"], datasheet=fields.get("Datasheet", ""), descr=fields.get("Description", ""), prefix=pre)
        out["symbol"] = _save_symbol(project, s)
    elif symbol and pins:
        out["symbol"] = CHIPS.get(pre, ("", "Device:D"))[1]
        out["notes"].append(f"KiCad's own {out['symbol']} for the symbol" + (": check which pad is the cathode" if pre in ("D", "LED") else ""))
    return out
