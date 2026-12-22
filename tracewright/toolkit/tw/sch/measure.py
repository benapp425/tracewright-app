"""A schematic sheet measured the way a reviewer reads it: which pins each wire joins, how long the wires run, where
labels stand in for wires, which way the supplies and grounds point, how the small parts sit. The same numbers for a
sheet a person drew and a sheet the engine drew are what tell the two apart.

    m = measure(path)          -> {"parts", "wires", "nets", ...}  (one .kicad_sch file, KiCad 6 or later)

Connectivity follows KiCad's rules as measured: a wire joins another wire at its ends or at a junction dot, a pin
joins a wire only at the wire's end, a label joins the wire it sits on, and labels and power symbols of one name are
one net on the sheet.
"""
import math, re, statistics

from ..schematic import SchFile, Hierarchy
from .readability import _crossings, PAPER

GROUND = re.compile(r"GND|VSS|^0V$|EARTH|CHASSIS|^COM$", re.I)
RAIL = re.compile(r"^\+|^-\d|VCC|VDD|VBUS|VBAT|VIN|VSYS|VREF|^V\d|\dV\d?$|^\d+V", re.I)
CONN = re.compile(r"^(J|P|CN|X|XS|XP|USB|CON)\d", re.I)
TWO = re.compile(r"^(R|C|L|FB|D|LED|F)\d", re.I)


def _k(p):
    return (round(p[0] * 100), round(p[1] * 100))


class _UF:
    def __init__(self):
        self.p = {}

    def find(self, a):
        p = self.p
        p.setdefault(a, a)
        while p[a] != a:
            p[a] = p[p[a]]
            a = p[a]
        return a

    def union(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.p[b] = a


def _on_seg(p, a, b, tol=0.01):
    if abs(a[0] - b[0]) < tol:
        return abs(p[0] - a[0]) < tol and min(a[1], b[1]) - tol <= p[1] <= max(a[1], b[1]) + tol
    if abs(a[1] - b[1]) < tol:
        return abs(p[1] - a[1]) < tol and min(a[0], b[0]) - tol <= p[0] <= max(a[0], b[0]) + tol
    cross = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
    if abs(cross) > tol * math.hypot(b[0] - a[0], b[1] - a[1]):
        return False
    return min(a[0], b[0]) - tol <= p[0] <= max(a[0], b[0]) + tol and min(a[1], b[1]) - tol <= p[1] <= max(a[1], b[1]) + tol


def _q(xs, q):
    if not xs:
        return None
    xs = sorted(xs)
    i = (len(xs) - 1) * q
    lo, hi = int(math.floor(i)), int(math.ceil(i))
    return round(xs[lo] + (xs[hi] - xs[lo]) * (i - lo), 2)


def _gap(a, b):
    dx = max(0.0, max(a[0], b[0]) - min(a[2], b[2]))
    dy = max(0.0, max(a[1], b[1]) - min(a[3], b[3]))
    return math.hypot(dx, dy)


def wired(sf, syms):
    """What the drawn wires alone join, names aside: ({(reference, pin): line}, {line: {(reference, pin)}}). Power symbols
    are parts here too (their references start with #)."""
    segs = [(a, b) for w in sf.wires for a, b in zip(w, w[1:]) if _k(a) != _k(b)]
    uf = _UF()
    for a, b in segs:
        uf.union(_k(a), _k(b))
    for j in sf.junctions:
        for a, b in segs:
            if _on_seg(j, a, b):
                uf.union(_k(j), _k(a))
    line = {(s.ref, str(num)): uf.find(_k((x, y))) for s in syms for num, _, _, x, y in s.pins}
    joined = {}
    for pin, k in line.items():
        line[pin] = k = uf.find(k)
        joined.setdefault(k, set()).add(pin)
    return line, joined


def load(path):
    """(SchFile, symbols) for one file read on its own (references as stored in the file)."""
    sf = SchFile(path)
    syms = [Hierarchy._symbol(None, n, sf, "") for n in sf.symbol_nodes]
    return sf, syms


def measure(path):
    sf, syms = load(path)
    parts = [s for s in syms if not s.is_power]
    power = [s for s in syms if s.is_power]
    segs = [(a, b) for w in sf.wires for a, b in zip(w, w[1:]) if _k(a) != _k(b)]
    uf = _UF()
    ends = {}
    for a, b in segs:
        uf.union(_k(a), _k(b))
        for p in (a, b):
            ends.setdefault(_k(p), []).append((a, b))
    for j in sf.junctions:
        for a, b in segs:
            if _on_seg(j, a, b):
                uf.union(_k(j), _k(a))
    pin_at = {}                                                     # point -> [(symbol, pin number)]
    for s in syms:
        for num, name, typ, x, y in s.pins:
            pin_at.setdefault(_k((x, y)), []).append((s, num))
    for k, pins in pin_at.items():                                  # pins meet each other and wire ends there
        uf.find(k)
    label_seg = []
    for lab in sf.labels:
        p = (lab["x"], lab["y"])
        kp = _k(p)
        uf.find(kp)
        if kp not in ends and kp not in pin_at:
            for a, b in segs:
                if _on_seg(p, a, b):
                    uf.union(kp, _k(a))
                    label_seg.append(lab)
                    break
    trees = {}                                                      # geometric component -> what it joins
    def tree(k):
        r = uf.find(k)
        return trees.setdefault(r, {"pins": [], "power": [], "labels": [], "len": 0.0, "corners": 0, "segs": 0})
    for a, b in segs:
        t = tree(_k(a))
        t["len"] += math.hypot(b[0] - a[0], b[1] - a[1])
        t["segs"] += 1
    for k, pins in pin_at.items():
        t = tree(k)
        for s, num in pins:
            (t["power"] if s.is_power else t["pins"]).append((s, num))
    for lab in sf.labels:
        tree(_k((lab["x"], lab["y"])))["labels"].append(lab)
    marked = set(pin_at) | {_k((l["x"], l["y"])) for l in sf.labels} | {_k(j) for j in sf.junctions}
    for k, es in ends.items():                                     # a corner: two wires meeting square, nothing else there
        if len(es) == 2 and k not in marked:
            (a1, b1), (a2, b2) = es
            v1 = (b1[0] - a1[0], b1[1] - a1[1])
            v2 = (b2[0] - a2[0], b2[1] - a2[1])
            if abs(v1[0] * v2[0] + v1[1] * v2[1]) < 1e-6 * (math.hypot(*v1) * math.hypot(*v2) + 1e-9):
                tree(k)["corners"] += 1
    # nets: geometric trees joined by names (labels, power symbols)
    nuf = _UF()
    names = {}
    for r, t in trees.items():
        nuf.find(r)
        nm = [("L", l["text"]) if l["kind"] == "label" else ("G", l["text"]) for l in t["labels"] if l["text"]]
        nm += [("G", s.value) for s, _ in t["power"]]
        for n in nm:
            if n in names:
                nuf.union(names[n], r)
            else:
                names[n] = r
    nets = {}
    for r, t in trees.items():
        n = nets.setdefault(nuf.find(r), {"trees": [], "names": set()})
        n["trees"].append(t)
        n["names"] |= {l["text"] for l in t["labels"]} | {s.value for s, _ in t["power"]}
    net_of_pin = {}
    for n in nets.values():
        for t in n["trees"]:
            for s, num in t["pins"]:
                net_of_pin[(id(s), num)] = n

    def kind(n):
        if any(GROUND.search(x or "") for x in n["names"]):
            return "ground"
        if any(RAIL.search(x or "") for x in n["names"]) or any(t["power"] for t in n["trees"]):
            return "rail"
        return "signal"

    out = {"file": path, "paper": sf.paper, "parts": len(parts), "power_symbols": len(power),
           "labels": {k: sum(1 for l in sf.labels if l["kind"] == k) for k in ("label", "global_label", "hierarchical_label")},
           "wires": len(segs), "texts": len(sf.texts), "boxes": len(sf.rects), "sheets": len(sf.sheet_nodes)}
    out["wire_mm"] = round(sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in segs), 1)
    # wires that join two or more part pins: how long, how many corners
    joined = [t for t in trees.values() if len(t["pins"]) + len(t["power"]) >= 2 and t["segs"]]
    out["joined_len"] = {"p50": _q([t["len"] for t in joined], .5), "p90": _q([t["len"] for t in joined], .9),
                         "max": _q([t["len"] for t in joined], 1)}
    out["corners_per_wire"] = round(sum(t["corners"] for t in joined) / len(joined), 2) if joined else None
    out["wires_3plus_corners"] = sum(1 for t in joined if t["corners"] >= 3)
    stubs = [t["len"] for t in trees.values() if len(t["pins"]) == 1 and not t["power"] and t["labels"]]
    out["label_stub"] = {"n": len(stubs), "p50": _q(stubs, .5), "p90": _q(stubs, .9)}
    out["pin_on_label"] = sum(1 for t in trees.values() if t["pins"] and t["labels"] and not t["segs"])
    # signal nets with 2+ pins on the sheet: drawn as one wire, or split by labels
    sig = [n for n in nets.values() if kind(n) == "signal" and sum(len(t["pins"]) for t in n["trees"]) >= 2]
    split = [n for n in sig if sum(1 for t in n["trees"] if t["pins"]) >= 2]
    out["signal_nets"] = len(sig)
    out["signal_split_by_labels"] = round(len(split) / len(sig), 2) if sig else None
    # crossings and 4-way joins
    cross, _ = _crossings(sf.wires, {(round(x, 2), round(y, 2)) for x, y in sf.junctions})
    out["crossings"] = cross
    four = 0
    for j in sf.junctions:
        dirs = set()
        for a, b in segs:
            if not _on_seg(j, a, b):
                continue
            for p, q in ((a, b), (b, a)):
                if _k(p) == _k(j):
                    dirs.add((round(math.copysign(1, q[0] - p[0])) if abs(q[0] - p[0]) > .01 else 0,
                              round(math.copysign(1, q[1] - p[1])) if abs(q[1] - p[1]) > .01 else 0))
            if _k(a) != _k(j) and _k(b) != _k(j):
                dx, dy = b[0] - a[0], b[1] - a[1]
                u = (1 if dx > .01 else -1 if dx < -.01 else 0, 1 if dy > .01 else -1 if dy < -.01 else 0)
                dirs |= {u, (-u[0], -u[1])}
        if len(dirs) >= 4:
            four += 1
    out["four_way"] = four
    # power symbols: supplies up, grounds down
    good = side = n_g = n_s = 0
    for s in power:
        if not s.pins:
            continue
        px, py = s.pins[0][3], s.pins[0][4]
        cx, cy = (s.bbox[0] + s.bbox[2]) / 2, (s.bbox[1] + s.bbox[3]) / 2
        g = bool(GROUND.search(s.value) or GROUND.search(s.lib_id))
        n_g += g
        n_s += not g
        if abs(cx - px) > abs(cy - py):
            side += 1
        elif (cy > py) == g:
            good += 1
    out["power_dir"] = {"grounds": n_g, "supplies": n_s, "right_way": round(good / len(power), 2) if power else None,
                        "sideways": side}
    # two-pin parts: upright or lying; decoupling caps: upright, ground below, how far from the chip they serve
    two = [s for s in parts if TWO.match(s.ref) and len(s.pins) == 2]
    up = [s for s in two if abs(s.pins[0][3] - s.pins[1][3]) < .01]
    out["two_pin"] = {"n": len(two), "upright": round(len(up) / len(two), 2) if two else None}
    chips = [s for s in parts if len(s.pins) >= 6 and not CONN.match(s.ref)]
    dec, dec_up, dec_gnd_below, dec_dist = 0, 0, 0, []
    for s in two:
        if not s.ref.upper().startswith("C"):
            continue
        n0, n1 = net_of_pin.get((id(s), s.pins[0][0])), net_of_pin.get((id(s), s.pins[1][0]))
        if not n0 or not n1:
            continue
        k0, k1 = kind(n0), kind(n1)
        if {k0, k1} != {"ground", "rail"}:
            continue
        dec += 1
        if abs(s.pins[0][3] - s.pins[1][3]) < .01:
            dec_up += 1
            gy = s.pins[0][4] if k0 == "ground" else s.pins[1][4]
            ry = s.pins[1][4] if k0 == "ground" else s.pins[0][4]
            dec_gnd_below += gy > ry
        rail = n1 if k0 == "ground" else n0
        cx, cy = (s.bbox[0] + s.bbox[2]) / 2, (s.bbox[1] + s.bbox[3]) / 2
        best = None
        for c in chips:
            for num, _, _, x, y in c.pins:
                if net_of_pin.get((id(c), num)) is rail:
                    d = math.hypot(x - cx, y - cy)
                    best = d if best is None or d < best else best
        if best is not None:
            dec_dist.append(best)
    out["decoupling"] = {"n": dec, "upright": round(dec_up / dec, 2) if dec else None,
                         "ground_below": round(dec_gnd_below / dec_up, 2) if dec_up else None,
                         "to_chip_p50": _q(dec_dist, .5), "to_chip_p90": _q(dec_dist, .9)}
    # how parts sit: the gap to the nearest other part, how much of the page is used, connectors at the edges
    gaps = []
    for i, s in enumerate(parts):
        g = [_gap(s.bbox, o.bbox) for j, o in enumerate(parts) if j != i]
        if g:
            gaps.append(min(g))
    out["part_gap"] = {"p10": _q(gaps, .1), "p50": _q(gaps, .5)}
    pts = [(s.bbox[0], s.bbox[1]) for s in syms] + [(s.bbox[2], s.bbox[3]) for s in syms] + \
          [p for w in sf.wires for p in w] + [(l["x"], l["y"]) for l in sf.labels]
    W, H = PAPER.get(sf.paper, PAPER["A4"])
    if sf.portrait:
        W, H = H, W
    if pts:
        x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
        y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
        out["fill"] = round((x1 - x0) * (y1 - y0) / (W * H), 2)
        out["density"] = round(len(parts) / max(1.0, (x1 - x0) * (y1 - y0) / 1e4), 1)  # parts per 100 x 100 mm
        conns = [s for s in parts if CONN.match(s.ref)]
        if conns and x1 - x0 > 20:
            edge = sum(1 for s in conns if ((s.x - x0) / (x1 - x0)) < .25 or ((s.x - x0) / (x1 - x0)) > .75)
            out["connectors_at_edge"] = round(edge / len(conns), 2)
    big = [s for s in parts if s.lib and len(s.lib.pins) >= 40]
    out["big_chips"] = len(big)
    out["big_chips_split"] = sum(1 for s in big if len(s.lib.units) > 1)
    # chips: how their pins leave -- straight to a label, a wire to another part, or nothing
    leave = {"label": 0, "wire": 0, "power": 0, "open": 0}
    for c in chips:
        for num, _, _, x, y in c.pins:
            t = trees.get(uf.find(_k((x, y))))
            if not t:
                leave["open"] += 1
            elif t["power"]:
                leave["power"] += 1
            elif len(t["pins"]) >= 2:
                leave["wire"] += 1
            elif t["labels"]:
                leave["label"] += 1
            else:
                leave["open"] += 1
    tot = sum(leave.values())
    out["chip_pins"] = {k: round(v / tot, 2) for k, v in leave.items()} if tot else None
    return out


def summarize(rows):
    """Medians and quartiles of the measures over many sheets: the house style of a set of drawings."""
    def col(get):
        xs = []
        for r in rows:
            try:
                v = get(r)
            except (KeyError, TypeError):
                v = None
            if v is not None:
                xs.append(v)
        return {"n": len(xs), "p25": _q(xs, .25), "p50": _q(xs, .5), "p75": _q(xs, .75)} if xs else None
    per = lambda r, k: r[k] / max(1, r["parts"])
    return {
        "parts_per_sheet": col(lambda r: r["parts"]),
        "fill": col(lambda r: r.get("fill")),
        "density_per_dm2": col(lambda r: r.get("density")),
        "part_gap_p50": col(lambda r: r["part_gap"]["p50"]),
        "joined_len_p50": col(lambda r: r["joined_len"]["p50"]),
        "joined_len_p90": col(lambda r: r["joined_len"]["p90"]),
        "corners_per_wire": col(lambda r: r["corners_per_wire"]),
        "wires_3plus_corners_per_part": col(lambda r: per(r, "wires_3plus_corners")),
        "crossings_per_part": col(lambda r: per(r, "crossings")),
        "four_way_per_part": col(lambda r: per(r, "four_way")),
        "labels_per_part": col(lambda r: sum(r["labels"].values()) / max(1, r["parts"])),
        "label_stub_p50": col(lambda r: r["label_stub"]["p50"]),
        "signal_split_by_labels": col(lambda r: r["signal_split_by_labels"]),
        "power_right_way": col(lambda r: r["power_dir"]["right_way"]),
        "power_sideways_share": col(lambda r: r["power_dir"]["sideways"] / max(1, r["power_symbols"]) if r["power_symbols"] else None),
        "two_pin_upright": col(lambda r: r["two_pin"]["upright"]),
        "decoupling_upright": col(lambda r: r["decoupling"]["upright"]),
        "decoupling_ground_below": col(lambda r: r["decoupling"]["ground_below"]),
        "decoupling_to_chip_p50": col(lambda r: r["decoupling"]["to_chip_p50"]),
        "connectors_at_edge": col(lambda r: r.get("connectors_at_edge")),
        "chip_pins_label": col(lambda r: r["chip_pins"]["label"] if r["chip_pins"] else None),
        "chip_pins_wire": col(lambda r: r["chip_pins"]["wire"] if r["chip_pins"] else None),
        "chip_pins_power": col(lambda r: r["chip_pins"]["power"] if r["chip_pins"] else None),
        "texts_per_sheet": col(lambda r: r["texts"]),
        "boxes_per_sheet": col(lambda r: r["boxes"]),
        "big_chips_split": col(lambda r: r["big_chips_split"] / r["big_chips"] if r["big_chips"] else None),
    }
