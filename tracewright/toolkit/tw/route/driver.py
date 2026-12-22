"""Route a board with the grid router: net classes -> profiles, pads -> islands, rip-up and reroute.

    ./tw route                      every unrouted connection
    ./tw route --nets SDA SCL       just these nets
    ./tw route --clear              tear up the selected nets' copper first

Order, the way a person routes: escape vias from pads to the planes (nets with a pour on another
layer), then supplies (wide classes), then signals short-first. Multi-pin nets grow as a tree from
the island with the most pads, joining the nearest island each time. When a connection fails, the
nets in the way are found (route over them at a penalty), ripped up, and routed again after it.

The routing layers are F.Cu and B.Cu (inner layers taken to be planes), or the signal layers of the project's
stack-up plan (tracewright.json "stackup", see tw/stackup.py), each in its direction. `on_progress` is called after
every net so the caller can show routing as it happens.
"""
import copy
import json, math, random, re, time, collections
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from .. import env, geom
from ..board import Board
from ..pro import ProjectSettings
from . import router as R
from . import drurules

VIA_COST = 1000.0          # a via costs as much as 10 mm of track: change layer to reach a pin or cross a bus
CHEAP_VIA = 500.0
SIDE_BY_SIDE = ThreadPoolExecutor(4, "route")      # searches that do not touch run at once (the C core lets go of Python's lock)
PF_PRES = 4.0              # negotiation: a cell another net holds, at first (a free cell costs 10 a step)
PF_GROW = 1.2              # ... and each round dearer by this
PF_HIST = 100.0            # a cell contested in a round, dearer from then on: whoever has another way takes it
PF_MULT = 0.0              # ... and sharing such a cell again dearer still: this much of the price for each unit of it
PF_MAX = 1e5               # the price of a held cell stops rising here
PF_STALL = 24              # this many rounds without a better one: what is left is settled one net at a time
V2_FCU_CROSS = 1.10        # F.Cu along y (B.Cu along x already); off by default: longer routes on SMD boards
PAIR_K = 25.0              # v2: cost a cell for a pair's second half away from its partner's side
REFINE_MIN_S = 20.0        # v2: the second look's time budget is the routing time, at least this
HIST_AMOUNT = 40.0         # PathFinder history added to contested cells at each rip-up
SKETCH_K = 30.0            # cost a cell away from the user's sketch of where a track should run (route ... along)
SKETCH_W = 0.8             # mm either side of the sketch that is free
PLAN_GROW = 5.0            # mm: a planned net's corridor: its plan's tiles and this far round them, on every layer
PLAN_WIDE = 12.0           # ... and when it finds no way there, this far; then anywhere
BUS_MIN = 3                # a bus: at least this many two-ended nets between the same two parts
BUS_MIN_MM = 4.0           # ... whose ends are this far apart at least
HURRY_EXPAND = 1_500_000   # once the time budget is spent, a search gives up after this many states
REPLAN_EVERY = 6           # a planned negotiation: every this many rounds, the plan moves the nets still colliding
TIDY_K = 6.0               # the tidy-up pass: corners this much dearer than when routing
TIDY_BAND = 1.0            # ... the net redrawn within this many mm of where it runs
TIDY_MIN_S = 15.0          # ... and given at least this long
LIMIT_MIN_S = 300.0        # a route's time limit (unless tracewright.json route.minutes): 5 min, 5 s more a net,
LIMIT_PER_NET_S = 5.0      # 30 min at most; it ends by then with what it has and what is left open named
LIMIT_MAX_S = 1800.0
ROUTING_SHARE = 0.85       # ... routing stops at this share of it: the rest is the second look and the tidy pass
FULL = 0.06                # a board is short of room when its nets' shortest trees cover this share of the routing layers
COUPLED = 0.8              # a pair is laid again when less of it than this runs side by side (recouple)
CUT_MM = 4.0               # a millimetre of track through another net's small pour, as millimetres of track (spare_pours)
APART_MM = 5.0             # ... or when more than this of it runs apart and the board has a rule for the pair's widest gap
CLEAR_SHARE = 0.35         # ... the nets still open then get this share of it at most, a try at a time (clear_ways)
CLEAR_TRIES = 8            # tries a net, each over a wider area
CLEAR_TRY_S = 12.0         # ... and a try's time (counted as work)
SOFT_SHARE = 0.4           # ... and past this share, no more rip-up (the rest routed where it fits)
WORK_RATE = 2.5e7            # search cells a second on a 2021 laptop: the time budgets above, counted as work done instead, so
                           # a board routes the same way each time and on any computer (the time limit still ends it)


def time_limit(project, n_nets, minutes=None):
    """The most one route may take, in seconds: `minutes`, else tracewright.json route.minutes, else by the board's size."""
    m = minutes or ((getattr(project, "cfg", None) or {}).get("route") or {}).get("minutes")
    try:
        if m and float(m) > 0:
            return float(m) * 60.0
    except (TypeError, ValueError):
        pass
    return min(LIMIT_MAX_S, LIMIT_MIN_S + LIMIT_PER_NET_S * n_nets)


def _longest_rising(vals):
    """Indices of the longest strictly rising subsequence of vals."""
    import bisect
    tails, tail_i, prev = [], [], [-1] * len(vals)
    for i, v in enumerate(vals):
        k = bisect.bisect_left(tails, v)
        if k == len(tails):
            tails.append(v)
            tail_i.append(i)
        else:
            tails[k] = v
            tail_i[k] = i
        prev[i] = tail_i[k - 1] if k else -1
    out, i = [], tail_i[-1] if tail_i else -1
    while i >= 0:
        out.append(i)
        i = prev[i]
    return out[::-1]


def _bends(recs):
    """Corners in a net's routed tracks: points where two of its segments on a layer meet at an angle."""
    ends = collections.defaultdict(list)
    for r in recs:
        for lname, a, b, w in r["segments"]:
            d = (b[0] - a[0], b[1] - a[1])
            L = math.hypot(*d) or 1.0
            u = (d[0] / L, d[1] / L)
            ends[(lname, round(a[0], 3), round(a[1], 3))].append(u)
            ends[(lname, round(b[0], 3), round(b[1], 3))].append((-u[0], -u[1]))
    n = 0
    for us in ends.values():
        if len(us) == 2 and abs(us[0][0] * us[1][1] - us[0][1] * us[1][0]) > 0.02:
            n += 1
    return n


def dump_for_router(b, routing=R.LAYERS):
    """The router's input (board mm) from a parsed board; routing: the layers tracks may go on."""
    d = {"outline": [], "pads": [], "rules": [], "tracks": [], "vias": [], "footprints": []}
    if b.outline:
        d["outline"] = [{"outline": b.outline[0], "holes": []}]
        d["cutouts"] = b.outline[1:]
    for p in b.pads():
        layers = [l for l in p.layers if l.endswith(".Cu")]
        shp = {l: [{"outline": pl} for pl in p.polys] for l in layers if l in routing}
        mask = p.mask if getattr(p, "mask", None) is not None else getattr(b, "mask_margin", 0.0)
        npth = p.kind == "np_thru_hole"
        d["pads"].append({"ref": p.ref, "num": p.num, "net": p.net, "pos": (p.x, p.y), "layers": layers, "shape": shp,
                          # an unplated hole as its largest extent (an oval's length): nothing may come nearer
                          "drill": (max(p.drill_w, p.drill_h) if npth else min(p.drill_w, p.drill_h)) if p.drill else 0.0,
                          "size": (p.w, p.h), "orient": p.angle, "npth": npth, "mask": mask or 0.0,
                          "clearance": getattr(p, "clearance", None) or 0.0})
    # copper that is no pad, track or pour: a footprint's drawings (a solder jumper's bridge, a logo, a net tie) and
    # text, and the board's own copper drawings and text. Nothing may touch them.
    d["copper"] = []
    def shape_items(sh):
        if sh.layer not in routing:
            return []
        w = max(sh.width, 0.0)
        if sh.kind == "circle" and sh.fill:
            c = sh.pts[0]
            return [{"layer": sh.layer, "kind": "circle", "geom": (c[0], c[1], sh.r + w / 2)}]
        if sh.kind in ("rect", "poly") and sh.fill and len(sh.pts) >= 3:
            return [{"layer": sh.layer, "kind": "poly", "geom": list(sh.pts), "extra": w / 2}]
        pts = sh.polyline()
        return [{"layer": sh.layer, "kind": "seg", "geom": (a[0], a[1], c[0], c[1], max(w / 2, 0.01))}
                for a, c in zip(pts, pts[1:])]
    def pads_touched(fp, sh):
        """The footprint's own pads on the drawing's layer that it touches: [(net, pad outline)]."""
        pts = list(sh.pts or []) + (sh.polyline() if sh.kind not in ("rect", "poly") else [])
        return [(p.net or f"__nc_{p.ref}_{p.num}", poly) for p in fp.pads if sh.layer in p.layers for poly in p.polys
                if any(geom.inside(q, poly) or geom.poly_dist(q, poly) < 0.05 for q in pts)]

    def off_pads(it, touched, gap=0.25):
        """A segment of a net tie with the ends over its pads cut back `gap` past the pads' edges (or None)."""
        ax, ay, bx, by, h = it["geom"]
        n = max(2, int(math.hypot(bx - ax, by - ay) / 0.02))
        ok = [all(geom.poly_dist(q, pl) > gap + h for _, pl in touched)
              for q in ((ax + (bx - ax) * k / n, ay + (by - ay) * k / n) for k in range(n + 1))]
        best, run = (0, -1), None
        for k, good in enumerate(ok + [False]):
            if good and run is None:
                run = k
            elif not good and run is not None:
                best = max(best, (run, k - 1), key=lambda r: r[1] - r[0])
                run = None
        if best[1] <= best[0]:
            return None
        k0, k1 = best
        return dict(it, geom=(ax + (bx - ax) * k0 / n, ay + (by - ay) * k0 / n, ax + (bx - ax) * k1 / n,
                              ay + (by - ay) * k1 / n, h))
    for fp in b.fp_list:
        for sh in fp.shapes:
            items = shape_items(sh)
            touched = pads_touched(fp, sh) if items else []
            nets = {n for n, _ in touched}
            if len(nets) == 1:               # a pad's own extension: that net's copper
                items = [dict(it, net=next(iter(nets))) for it in items]
            elif nets:                       # a net tie or shorting jumper: kept clear of, but its pads stay reachable
                items = [x for x in (off_pads(it, touched) for it in items if it["kind"] == "seg") if x]
            d["copper"] += items
    # KiCad's Margin layer: lines that copper keeps the board-edge clearance from, as from Edge.Cuts. A closed Margin
    # outline with pads on both sides is a drawing, not a setback (honoured, it would cut the board in two): skipped.
    margin = [(sh.polyline(), sh.width) for sh in list(b.shapes) + [s for fp in b.fp_list for s in fp.shapes]
              if sh.layer == "Margin"]
    loops, _ = geom.chain_loops([p for p, _ in margin])
    pads_at = [(p.x, p.y) for p in b.pads() if p.kind != "np_thru_hole"]
    cuts = [lp for lp in loops if len(lp) >= 3 and 0 < sum(geom.inside(q, lp) for q in pads_at) < len(pads_at)]
    d["margin_skipped"] = len(cuts)
    for pts, w in margin:
        if any(all(min(geom.dist(q, r) for r in lp) < 0.05 for q in pts[::max(1, len(pts) // 8)]) for lp in cuts):
            continue
        for layer in routing:
            d["copper"] += [{"layer": layer, "kind": "seg", "geom": (a[0], a[1], c[0], c[1], max(w / 2, 0.01)),
                             "extra": max(0.0, EDGE_CL - 0.2)} for a, c in zip(pts, pts[1:])]
    for sh in b.shapes:
        if not getattr(sh, "owner", None):
            d["copper"] += shape_items(sh)
    texts = [t for t in b.texts] + [t for fp in b.fp_list for t in fp.texts]
    for t in texts:
        if t.layer not in routing or t.hidden or not (t.text or "").strip():
            continue
        lines = t.text.split("\n")
        L = max(1, max(len(x) for x in lines)) * (t.w or t.h) * 1.05 + t.thickness
        h = (t.h or 1.0) + t.thickness
        # several lines: the block reaches the line pitch (1.62 x the size) past the anchor each way, which covers the
        # block centred on its anchor and the block hung from its first line alike
        H = h + 2 * (len(lines) - 1) * 1.62 * (t.h or 1.0)
        jx = 0.0 if "left" not in (t.justify or "") else L / 2
        jx = -L / 2 if "right" in (t.justify or "") else jx
        box = [(-L / 2 + jx, -H / 2), (L / 2 + jx, -H / 2), (L / 2 + jx, H / 2), (-L / 2 + jx, H / 2)]
        a = math.radians(-(t.angle or 0.0))
        poly = [(t.x + x * math.cos(a) - y * math.sin(a), t.y + x * math.sin(a) + y * math.cos(a)) for x, y in box]
        d["copper"].append({"layer": t.layer, "kind": "poly", "geom": poly, "extra": 0.0})
    for z in b.zones:
        if not z.is_rule_area:
            continue
        ko = z.keepout or {}
        layers = []
        for l in z.layers:
            layers += list(routing) if l == "*.Cu" else ["F.Cu", "B.Cu"] if l == "F&B.Cu" else [l]
        d["rules"].append({"owner": z.owner or "", "name": z.name, "rule": True, "layers": layers,
                           "no_tracks": bool(ko.get("tracks")), "no_vias": bool(ko.get("vias")),
                           "no_pour": bool(ko.get("copperpour")), "poly": [{"outline": pl} for pl in z.outline]})
    for t in b.tracks:
        pts = geom.arc_points(t.a, t.mid, t.b) if t.mid else [t.a, t.b]
        for a, c in zip(pts, pts[1:]):
            d["tracks"].append({"a": a, "b": c, "w": t.w, "layer": t.layer, "net": t.net})
    for v in b.vias:
        d["vias"].append({"pos": (v.x, v.y), "d": v.d, "drill": v.drill, "net": v.net,
                          "layers": v.span(b.copper), "kind": v.kind or "through"})
    return d


NECK_W, NECK_CL = 0.15, 0.15      # escapes from fine-pitch pads (JLC: 0.1 / 0.1 minimum)
EDGE_CL = 0.3                     # copper from the board's edge (and from Margin-layer lines)


def neck_values(b):
    """(width, clearance) of tracks between fine-pitch pads: 0.1 mm under a ball grid of 0.8 mm or finer on four or more
    layers (one track between the balls; the fabs make 0.09 mm there), else 0.15 mm."""
    from .. import escape
    if len(b.copper) >= 4 and any((g := escape.grid(fp)) and g["pitch"] <= 0.8 for fp in b.fp_list):
        return 0.1, 0.1
    return NECK_W, NECK_CL


def neck_board_rules(project, neck_w, neck_cl, via=None):
    """The board's minimum track and clearance no higher than the neck-down (else KiCad's DRC flags every escape), and
    its minimum via no larger than the fan-out via used in the neck areas (via: (d, drill), the fab's smallest)."""
    if not project.pro:
        return {}
    from ..pro import set_board_rules
    vals = {"min_track_width": neck_w, "min_clearance": neck_cl} if neck_w < 0.127 else {}
    if via:
        vals.update(min_via_diameter=via[0], min_through_hole_diameter=via[1])
    return set_board_rules(project.pro, vals, lower_only=True) if vals else {}


TAP_STEPS = (0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0, 1.5, 2.0)


def tap_widths(pro, net_class, pads):
    """{class: [narrower widths, ascending]} for the wide classes: a track is no wider than the pad it ends on, as a
    person draws it (a 3 mm battery class at the divider that senses it). At most two a class: the finest its pads
    ask for, and one between."""
    need = collections.defaultdict(set)
    for p in pads:
        c = net_class.get(p["net"]) if p["net"] else None
        if c is None or p["npth"]:
            continue
        w = float(pro.cls(c)["track_width"])
        m = min(p.get("size") or (w, w))
        if w >= 0.3 and m < 0.85 * w:
            need[c].add(m)
    base = float(pro.cls("Default")["track_width"])
    out = {}
    for c, ms in need.items():
        w = float(pro.cls(c)["track_width"])
        q = sorted({max([base] + [t for t in TAP_STEPS if t <= m + 1e-6]) for m in ms})
        q = [t for t in q if t <= 0.85 * w]
        if q:
            out[c] = [q[0]] + ([q[-1]] if q[-1] >= 1.5 * q[0] else [])
    return out


def profiles_for(pro, net_class, nets, necks=False, neck_w=NECK_W, neck_cl=NECK_CL, neck_via=None, taps=None):
    """Routing profiles per net class; with neck areas, each class's neck-down profile too (neck_via: (d, drill), the
    fan-out via used under fine-pitch parts, when smaller than the class's)."""
    used = {net_class.get(n, "Default") for n in nets} | {"Default"}
    profs, clear = {}, {}

    def rule(k):
        try:
            return float(pro.rule(k, 0) or 0)
        except (TypeError, ValueError, AttributeError):
            return 0.0
    # the board's own minimums: no track thinner, no via hole smaller, no via ring thinner or via smaller than they allow
    # (the neck-down tracks and fan-out vias excepted: the route lowers the board's minimums to those where it uses them)
    ann, hole, via_min, w_min = (rule("min_via_annular_width"), rule("min_through_hole_diameter"),
                                 rule("min_via_diameter"), rule("min_track_width"))

    def via(vd, vh):
        vh = max(vh, hole)
        return round(max(vd, vh + 2 * ann, via_min), 4), round(vh, 4)
    for name in sorted(used):
        c = pro.cls(name)
        w, cl = max(float(c["track_width"]), w_min), float(c["clearance"])
        cvd, cvh = via(float(c["via_diameter"]), float(c["via_drill"]))
        neck = None
        if necks:                     # every class, its own values the neck's already or not: inside a neck area DRC
            neck = name + "~neck"     # holds everything to the neck clearance, whatever the other net's class says
            vd, vh = cvd, cvh
            if neck_via:                       # the fan-out via as it is: the route lowers the board's minimums to it
                vd, vh = (neck_via[0], neck_via[1]) if neck_via[0] < vd else (vd, vh)
            profs[neck] = R.Profile(neck, min(w, neck_w), min(cl, neck_cl), vd, vh, fixed_cl=True)
        profs[name] = R.Profile(name, w, cl, cvd, cvh, neck=neck)
        for t in (taps or {}).get(name, ()):
            t = max(t, w_min)
            if t < w:
                profs[f"{name}~{t:g}"] = R.Profile(f"{name}~{t:g}", t, cl, cvd, cvh, neck=neck)
        clear[name] = cl
    return profs, clear


def fine_pitch_areas(b, pitch=0.8, margin=1.5, routing=R.LAYERS):
    """[(ref, (x0, y0, x1, y1))] around footprints whose pads of different nets sit closer than `pitch`."""
    out = []
    for fp in b.fp_list:
        pads = [p for p in fp.pads if p.net and any(l in routing for l in p.layers)]
        if len(pads) < 3:
            continue
        close = False
        for i, a in enumerate(pads):
            for c in pads[i + 1:]:
                if a.net != c.net and geom.dist((a.x, a.y), (c.x, c.y)) < pitch:
                    close = True
                    break
            if close:
                break
        if close:
            pts = [q for p in pads for q in p.poly]
            x0, y0, x1, y1 = geom.bbox(pts)
            out.append((fp.ref, (x0 - margin, y0 - margin, x1 + margin, y1 + margin)))
    return out


def plane_nets(b):
    """{net: set(layers)} for nets poured over a real share (>= 20 %) of the board."""
    if not b.outline:
        return {}
    area = abs(geom.area(b.outline[0])) or 1.0
    out = collections.defaultdict(set)
    for z in b.zones:
        if z.is_rule_area or not z.net or not z.outline:
            continue
        if abs(geom.area(z.outline[0])) >= 0.2 * area:
            for l in z.layers:
                out[z.net].add(l)
    return dict(out)


def local_pours(b, planes, routing):
    """The small pours: each net's copper areas that are no plane (a battery input's, a regulator's tab), on the routing
    layers: [{"net", "layer", "outline", "holes": [areas no pour fills]}]. A pad inside one is joined to it by the
    fill; the net's other pads are routed to it."""
    out = []
    keep = [(z.layers, pl) for z in b.zones if z.is_rule_area and (z.keepout or {}).get("copperpour") for pl in z.outline]
    for z in b.zones:
        if z.is_rule_area or not z.net or not z.outline or z.net in planes:
            continue
        for l in z.layers:
            if l not in routing:
                continue
            for pl in z.outline:
                bb = geom.bbox(pl)
                holes = [q for ls, q in keep if (l in ls or "*.Cu" in ls or "F&B.Cu" in ls and l in ("F.Cu", "B.Cu"))
                         and geom.bbox(q)[0] < bb[2] and geom.bbox(q)[2] > bb[0] and geom.bbox(q)[1] < bb[3] and geom.bbox(q)[3] > bb[1]]
                out.append({"net": z.net, "layer": l, "outline": [tuple(q) for q in pl], "holes": holes})
    return out


def filled_pieces(b, planes, routing):
    """The small pours as they are filled now, a piece each (tracks of other nets can have cut one into several)."""
    return [{"net": z.net, "layer": l, "outline": [tuple(q) for q in pl], "holes": [], "piece": True}
            for z in b.zones if not z.is_rule_area and z.net and z.net not in planes
            for l, pls in z.fills.items() if l in routing for pl in pls if len(pl) >= 3]


def _pad_in(p, pour):
    """Whether a pour reaches a pad: its centre inside the outline; for a filled piece, any contact (thermal spokes)."""
    if not pour.get("piece"):
        return in_pour(tuple(p["pos"]), pour)
    if geom.inside(tuple(p["pos"]), pour["outline"]):
        return True
    x0, y0, x1, y1 = geom.bbox([q for pl in p["shape"].get(pour["layer"], []) for q in pl["outline"]] or [tuple(p["pos"])])
    for pl in p["shape"].get(pour["layer"], []):
        o = pl["outline"]
        if any(geom.inside(q, pour["outline"]) for q in o) or \
                any(x0 <= q[0] <= x1 and y0 <= q[1] <= y1 and geom.inside(q, o) for q in pour["outline"]):
            return True
        if any(geom.inside(((a[0] + c[0]) / 2, (a[1] + c[1]) / 2), pour["outline"]) for a, c in zip(o, o[1:] + o[:1])):
            return True
    return False


def in_pour(pt, pour):
    return geom.inside(pt, pour["outline"]) and not any(geom.inside(pt, q) for q in pour["holes"])


def _inside_and_edge(px, py, pts, reach):
    """For the points of a grid (px, py: its columns' x and rows' y): inside the polygon or not, and how far its edge is, to
    `reach` (farther counts as endless). Each edge touches only the rows it crosses and the points near it, so a ground pour of
    thousands of corners takes a moment, not minutes."""
    d = np.full((len(py), len(px)), np.inf)
    flips = np.zeros((len(py), len(px) + 1), dtype=np.uint8)
    for (ax, ay), (bx, by) in zip(pts, list(pts[1:]) + [pts[0]]):
        j0, j1 = np.searchsorted(py, [min(ay, by) - reach, max(ay, by) + reach])
        i0, i1 = np.searchsorted(px, [min(ax, bx) - reach, max(ax, bx) + reach])
        if j1 > j0 and i1 > i0:
            X, Y = np.meshgrid(px[i0:i1], py[j0:j1])
            d[j0:j1, i0:i1] = np.minimum(d[j0:j1, i0:i1], R._seg_dist(X, Y, ax, ay, bx, by))
        rows = np.nonzero((ay > py) != (by > py))[0]
        if len(rows):
            x = (bx - ax) * (py[rows] - ay) / (by - ay) + ax
            np.bitwise_xor.at(flips, (rows, np.searchsorted(px, x)), 1)            # every point left of it changes sides
    inside = np.bitwise_xor.accumulate(flips[:, ::-1], axis=1)[:, ::-1][:, 1:].astype(bool)
    return inside, d


def pour_cells(B, pour, inset=0.35):
    """Where a track or via may join a small pour: the ring of cells `inset` inside its edge, and a coarse grid across it
    (for a via coming down into it). Cached on the board."""
    cache = B.__dict__.setdefault("_pour_cells", {})
    key = (pour["net"], pour["layer"], len(pour["outline"]), hash(tuple(tuple(q) for q in pour["outline"])), len(pour["holes"]))
    got = cache.get(key)                                 # (by what it is: a pour made up on the spot has no lasting id)
    if got is None:
        x0, y0, x1, y1 = geom.bbox(pour["outline"])
        j0, j1, i0, i1 = B._window(x0, y0, x1, y1)
        PX, PY = B.GX[j0:j1, i0:i1], B.GY[j0:j1, i0:i1]
        inside, d = _inside_and_edge(PX[0], PY[:, 0], [tuple(q) for q in pour["outline"]], inset + 0.1)
        for ins in (inset, 0.15, 0.05):                 # a narrow piece: as far in as it goes
            m = inside & (d >= ins)
            for q in pour["holes"]:
                m &= R._poly_dist(PX, PY, q) >= ins
            if m.any():
                break
        core = m.copy()
        core[1:, :] &= m[:-1, :]
        core[:-1, :] &= m[1:, :]
        core[:, 1:] &= m[:, :-1]
        core[:, :-1] &= m[:, 1:]
        grid = np.zeros_like(m)
        grid[::6, ::6] = True
        jj, ii = np.nonzero(m & (~core | grid))
        li = B.layers.index(pour["layer"])
        got = cache[key] = [(li, int(v)) for v in (jj + j0) * B.nx + (ii + i0)]
    return got


def stackup_dirs(plan):
    """The router's layer directions from a stack-up plan (None: F.Cu and B.Cu as they always were)."""
    if not plan:
        return None
    from .. import stackup
    return stackup.directions(plan)


class Job:
    def __init__(self, net, prof, pads, key):
        self.net, self.prof, self.pads, self.key = net, prof, pads, key
        self.fcu = 1.0


def islands(B, Rt, net, pads, existing, ports=None, prof=None, whole=False):
    """Groups of pads already joined by copper of the net: [(cells, points, n_pads, width)]; width: the widest track its
    copper is worth (its largest pad's narrow side, its tracks', no limit for a pour); whole: every cell of a pad, not only where a track would end on it. ports: the net's breakout escapes
    ([{"ref", "pad", "layer", "at"}], tw.breakout): an island holding a broken-out pad is taken up at the end of its
    escape only (the escape was laid for it; starting from its via on another layer would leave it hanging)."""
    out = []
    for members in connected(net, pads, existing):
        pads_in = [x for k, x in members if k == "pad"]
        if not pads_in:
            continue
        cells, pts, cap = [], [], 0.0
        for p in pads_in:
            pf = prof or Rt._prof_of.get(net, "Default")
            cells += R.pad_cells(B, p, pf) if whole else R.pad_ports(B, p, pf, net)
            pts.append(tuple(p["pos"]))
            cap = max(cap, min(p.get("size") or (9.0, 9.0)))
        for k, x in members:                          # a small pour of the net: anywhere along its inside edge
            if k == "pour":
                pc = pour_cells(B, x)
                cells += pc
                pts += [B.xy(*divmod(idx, B.nx)) for _, idx in pc[::25]]
                cap = 99.0
        segs_in = [(x["layer"], x["a"], x["b"], x["w"]) for k, x in members if k == "seg" and x["layer"] in B.layers]
        if segs_in:
            cells += Rt.cells_of(segs_in)
            pts += [s[1] for s in segs_in]
            cap = max(cap, max(s[3] for s in segs_in))
        for k, v in members:                          # a via's landing on each routing layer it reaches (fan-outs)
            if k != "via":
                continue
            j, i = B.cell(*v["pos"])
            cells += [(li, j * B.nx + i) for li, l in enumerate(B.layers) if v.get("layers") is None or l in v["layers"]]
            pts.append(tuple(v["pos"]))
        mine = [e for e in (ports or ()) if e.get("layer") in B.layers and e.get("segments")
                and any(p["ref"] == e["ref"] and p["num"] == e["pad"] for p in pads_in)]
        if mine and len(pads_in) == 1:                # the ball alone: its way out is the escape's end
            cells, pts = [], []
            for e in mine:
                li = B.layers.index(e["layer"])
                j0, i0 = B.cell(*e["at"])
                cells.append((li, j0 * B.nx + i0))
                pts.append(tuple(e["at"]))
        out.append((cells, pts, len(pads_in), cap))
    return out


def connected(net, pads, existing):
    """The net's pads, track pieces and vias in groups joined by copper: [[("pad" | "seg" | "via" |
    "pour", item), ...]]."""
    segs = [t for t in existing["tracks"] if t["net"] == net]
    vias = [v for v in existing["vias"] if v["net"] == net]
    pours = [z for z in existing.get("pours") or () if z["net"] == net]
    # a union-find over pads, track pieces and vias that touch
    nodes = [("pad", p) for p in pads] + [("seg", s) for s in segs] + [("via", v) for v in vias] + [("pour", z) for z in pours]
    parent = list(range(len(nodes)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def touch(a, b):
        ka, x = a
        kb, y = b
        if kb == "pour":
            ka, x, kb, y = kb, y, ka, x
        if ka == "pour":
            if kb == "pad":
                return x["layer"] in y["layers"] and _pad_in(y, x)
            if kb == "seg":
                return y["layer"] == x["layer"] and (in_pour(y["a"], x) or in_pour(y["b"], x))
            if kb == "via":
                return (y.get("layers") is None or x["layer"] in y["layers"]) and in_pour(tuple(y["pos"]), x)
            return x["layer"] == y["layer"] and not x.get("piece") and (any(in_pour(q, y) for q in x["outline"]) or any(in_pour(q, x) for q in y["outline"]))
        if ka == "pad" and kb == "seg":
            return y["layer"] in x["layers"] and any(geom.inside(e, pl["outline"]) for pl in x["shape"].get(y["layer"], [])
                                                     for e in (y["a"], y["b"]))
        if ka == "seg" and kb == "pad":
            return touch(b, a)
        if ka == "seg" and kb == "seg":
            return x["layer"] == y["layer"] and min(geom.dist(p, q) for p in (x["a"], x["b"]) for q in (y["a"], y["b"])) < 0.02 or \
                (x["layer"] == y["layer"] and (geom.seg_point_dist(y["a"], x["a"], x["b"]) < 0.02 or
                                               geom.seg_point_dist(y["b"], x["a"], x["b"]) < 0.02))
        if "via" in (ka, kb):
            v = x if ka == "via" else y
            o, ko = (y, kb) if ka == "via" else (x, ka)
            span = v.get("layers")                     # None: a through via (every layer)
            if ko == "seg":
                return (span is None or o["layer"] in span) and any(geom.dist(e, v["pos"]) <= v["d"] / 2 for e in (o["a"], o["b"]))
            if ko == "pad":
                return any(geom.inside(v["pos"], pl["outline"]) for l in o["shape"] if span is None or l in span for pl in o["shape"][l])
            other = o.get("layers")
            return geom.dist(o["pos"], v["pos"]) < 0.01 and (span is None or other is None or bool(set(span) & set(other)))
        return False
    n = len(nodes)
    if segs or vias or pours:
        for i in range(n):
            for j in range(i + 1, n):
                if touch(nodes[i], nodes[j]):
                    ri, rj = find(i), find(j)
                    if ri != rj:
                        parent[ri] = rj
    groups = collections.defaultdict(list)
    for i in range(n):
        groups[find(i)].append(nodes[i])
    return list(groups.values())


class GridRoute:
    def __init__(self, project=None, nets=None, clear=False, on_progress=None, via_cost=VIA_COST, log=print, v2=None,
                 layer_dirs=None, cleanup=None, sketch=None):
        self.p = project or env.project()
        self.v2 = bool(v2)
        self.layer_dirs = False if layer_dirs is None else layer_dirs      # measured: longer routes on SMD boards
        self.do_cleanup = self.v2 if cleanup is None else cleanup
        self.couple = self.v2
        self.b = Board.load(self.p.pcb)
        self.pro = ProjectSettings.load(self.p.pro) if self.p.pro else ProjectSettings({})
        self.only = set(nets) if nets else None
        at = collections.defaultdict(set)             # one pin on several pads, connected to nothing (a USB-C's unused supply):
        for q in self.b.pads():                       # KiCad still wants those pads joined to each other
            if q.net.startswith("unconnected-"):
                at[q.net].add((round(q.x, 2), round(q.y, 2)))
        self.stacked = {n for n, s in at.items() if len(s) > 1}
        self.clear = clear
        self.on_progress = on_progress or (lambda ev: None)
        self.log = log
        self.via_cost = via_cost
        self.failed = {}
        self.hist_amount = HIST_AMOUNT
        self.sketch = sketch or None                  # [{"p": [[x, y], ...], "layer"?}]: route the nets along it
        from .. import stackup
        self.plan = stackup.get(getattr(self.p, "cfg", None))
        if self.plan and len(self.b.copper) != self.plan["layers"]:
            self.plan = None                          # not applied to the board yet: as without one
        self.routing = tuple(stackup.routing_layers(self.plan, self.b.copper))
        from .. import routeplan                       # the routing plan: presets, and which nets are left for a person
        self.preset = routeplan.preset(self.p)
        pre = routeplan.PRESETS[self.preset]
        if via_cost == VIA_COST:
            self.via_cost = pre["via"]
        self.bends = (pre["bend45"], pre["bend90"])
        try:
            self.modes = routeplan.classify(self.p)
        except Exception:
            self.modes = {}
        self.left_for_hand = []
        self.off_plan = []
        self.as_one = {}                              # net -> the net whose copper is its own too (a pair being tuned)

    def _plan_layers(self, net, pads):
        """(layers, escapes) from the layer plan: the routing layers the net keeps to, and round each of its pads on
        another layer a 1.5 mm patch of that layer (the pad's way to its via). (None, None) without a plan."""
        m = self.modes.get(net) or self.modes.get(net.rsplit("/", 1)[-1]) or {}
        want = [l for l in (m.get("layers") or []) if l in self.routing]
        if not want or len(want) == len(self.routing):
            return None, None
        B = self.B
        esc, r = [], int(round(1.5 / R.RES))
        for p in pads:
            for l in p["layers"]:
                if l not in B.layers or l in want:
                    continue
                j0, i0 = B.cell(*p["pos"])
                jj, ii = np.mgrid[max(0, j0 - r):min(B.ny, j0 + r + 1), max(0, i0 - r):min(B.nx, i0 + r + 1)]
                inside = (jj - j0) ** 2 + (ii - i0) ** 2 <= r * r
                esc.append((B.layers.index(l), (jj[inside] * B.nx + ii[inside]).ravel()))
        return want, esc

    def _mode(self, net):
        m = self.modes.get(net) or self.modes.get(net.rsplit("/", 1)[-1]) or {}
        return m.get("mode", "auto"), m.get("order", 3)

    def _net_ok(self, n):
        if not n or n.startswith("unconnected-") and n not in self.stacked:
            return False
        if self.only is None:
            return True
        return n in self.only or n.rsplit("/", 1)[-1] in self.only

    def setup(self):
        b = self.b
        if not b.outline:
            pts = [q for l in b.outline_open for q in l]
            if len(pts) < 3:
                raise ValueError("the board has no closed outline; draw Edge.Cuts first")
            b.outline = [geom.convex_hull(pts)]        # its lines do not meet: the router keeps inside their hull
            self.log("  the board's outline does not close (Edge.Cuts lines that do not meet): routed inside their hull")
            self.outline_note = "the board outline does not close; routed inside the hull of its Edge.Cuts lines"
        dump = dump_for_router(b, self.routing)
        if self.clear:                   # what ops() takes off the board is no obstacle (junk copper included)
            gone = lambda n: self._net_ok(n) or (self.only is None and (not n or n.startswith("unconnected-")))
            dump["tracks"] = [t for t in dump["tracks"] if not gone(t["net"])]
            dump["vias"] = [v for v in dump["vias"] if not gone(v["net"])]
        self.dump = dump
        nl_class = {}
        try:
            from ..netlist import Netlist
            import os
            f = os.path.join(self.p.build, f"{self.p.stem}.net")
            if os.path.exists(f):
                nl_class = Netlist.load(f).net_class
        except Exception:
            pass
        nets = sorted(b.nets)
        self.net_class = {n: self.pro.class_of(n, nl_class.get(n)) for n in nets}
        # the board's own rules the router can keep
        try:
            self.dru = drurules.load(self.p)
            self.dru_bans = drurules.apply_bans(dump, drurules.area_bans(self.dru), nets, self.net_class)
            self.least_w = drurules.min_widths(self.dru, nets, self.net_class)       # a tap may be no narrower than this
        except Exception as e:
            self.dru, self.dru_bans, self.least_w = [], 0, {}
            self.log(f"  the board's rules file was not read: {type(e).__name__}: {e}")
        self.necks = fine_pitch_areas(b, routing=self.routing)
        self.neck_w, self.neck_cl = neck_values(b)
        from .. import regions as regmod                 # the user's regions: finer tracks, more spacing
        try:
            self.regions = regmod.for_router(self.p, b)
        except Exception:
            self.regions = []
        fine = [box for _, box, kind, _, _ in self.regions if kind == "neck"]
        for _, _, kind, tw_, cl_ in self.regions:
            if kind == "neck":
                self.neck_w, self.neck_cl = min(self.neck_w, tw_), min(self.neck_cl, cl_)
        try:                                             # under fine-pitch parts: the fab's smallest via, as the fan-out uses
            from .. import escape as _esc
            _r = _esc._rules(self.p, b)
            neck_via = (_r["via_d"], _r["via_drill"])
        except Exception:
            neck_via = None
        self.neck_via = neck_via
        dump["pours"] = (filled_pieces if getattr(self, "as_filled", False) else local_pours)(b, plane_nets(b), self.routing)
        taps = tap_widths(self.pro, self.net_class, [p for p in dump["pads"] if self._net_ok(p["net"])])
        profs, clear = profiles_for(self.pro, self.net_class, nets, necks=bool(self.necks or fine), neck_w=self.neck_w,
                                    neck_cl=self.neck_cl, neck_via=neck_via, taps=taps)
        self.taps = {c: sorted((q.w, n) for n, q in profs.items() if n.split("~")[0] == c and n != c and not n.endswith("~neck"))
                     for c in taps}
        cl_other = {c: v for c, v in drurules.class_clearances(self.dru).items() if v > clear.get(c, 0.0)}
        for cls, cl in cl_other.items():                  # a class the rules keep further from the rest (its pairs keep
            self.log(f"  {cls}: {cl:g} mm from other nets (the board's rules)")      # their gap)
        # the clearance the fine-pitch areas' DRC rule may ask: no more than any class there was routed at
        self.neck_rule_cl = min([self.neck_cl] + [float(v) for v in clear.values() if v])
        try:                                             # copper to the board's edge: the board's own rule (KiCad's default is 0.5)
            dump["edge_cl"] = max(0.2, float(self.pro.rule("min_copper_edge_clearance", 0.3) or 0.3))
        except Exception:
            dump["edge_cl"] = 0.3
        B = R.Board(dump, profs, clear, self.net_class, necks=[r for _, r in self.necks] + fine, layers=self.routing,
                    class_cl_other=cl_other)
        for n, m in self.as_one.items():
            B.netcode[n] = B.code(m)
        try:                                             # the board's hole-to-hole and hole clearance minimums (before any
            _r = ((json.load(open(self.p.pro)).get("board") or {}).get("design_settings") or {}).get("rules", {}) \
                if self.p.pro else {}                     # copper is stamped: a via's hole keeps them from all of it)
        except Exception:
            _r = {}
        B.h2h = float(_r.get("min_hole_to_hole", 0.25))
        B.hole_cl = float(_r.get("min_hole_clearance", 0.25))
        B.stamp_pads()
        for _, box, kind, _, cl_ in self.regions:     # more spacing: pads inside keep the region's clearance round them
            if kind != "spacing":
                continue
            for p in dump["pads"]:
                if not (box[0] <= p["pos"][0] <= box[2] and box[1] <= p["pos"][1] <= box[3]):
                    continue
                cls = self.net_class.get(p["net"], "Default")
                extra = cl_ - clear.get(cls, 0.2)
                if extra > 0:
                    for lname, pl in p["shape"].items():
                        for poly in pl:
                            B.stamp(p["net"] or f"__nc_{p['ref']}_{p['num']}", cls, [lname], "poly", poly["outline"], extra=extra)
        B.stamp_rules()
        for hole in dump.get("cutouts", []):
            B.stamp("", "Default", list(B.layers), "poly", hole, extra=0.3, block_all_vias=True)
        for p in dump["pads"]:
            if p["npth"] and p["drill"] > 0:          # nothing crosses a non-plated hole: the board's hole clearance or
                cl0 = clear.get("Default", 0.2)       # the pad's own, whichever is larger, and 0.2 mm at least
                ex = max(0.2, B.hole_cl - cl0, float(p.get("clearance") or 0.0) - cl0)
                B.stamp("", "Default", list(B.layers), "circle", (p["pos"][0], p["pos"][1], p["drill"] / 2), extra=ex,
                        block_all_vias=True)
        for c in dump.get("copper", []):              # copper drawings and text: no net may touch them (but the
            if c["layer"] in B.layers:                # net of the pad a drawing extends)
                B.stamp(c.get("net") or "", "Default", [c["layer"]], c["kind"], c["geom"], extra=c.get("extra", 0.0))
        for t in dump["tracks"]:
            if t["layer"] in B.layers:
                B.stamp_track(t["net"], t["layer"], t["a"], t["b"], t["w"])
        for v in dump["vias"]:
            B.stamp_via(v["net"], v["pos"], v["d"], v.get("layers") if v.get("kind", "through") != "through" else None,
                        drill=v.get("drill"))
        B.snapshot()
        Rt = R.Router(B, bend45=self.bends[0], bend90=self.bends[1], via=self.via_cost, directions=stackup_dirs(self.plan))
        if self.layer_dirs:                           # layer directions: F.Cu runs along y, B.Cu along x
            Rt.fcu_cross = V2_FCU_CROSS
        if dump["pours"]:                              # the small pours: other nets go round them when they can
            av = np.full((len(B.layers), B.ny, B.nx), -1, dtype=np.int32)
            for z in dump["pours"]:
                x0, y0, x1, y1 = geom.bbox(z["outline"])
                j0, j1, i0, i1 = B._window(x0, y0, x1, y1)
                m = R._poly_dist(B.GX[j0:j1, i0:i1], B.GY[j0:j1, i0:i1], z["outline"]) == 0
                av[B.layers.index(z["layer"]), j0:j1, i0:i1][m] = B.code(z["net"])
            Rt.avoid = av.ravel()
        Rt._prof_of = {n: self.net_class.get(n, "Default") for n in nets}
        self.max_expand0 = Rt.max_expand
        self.B, self.Rt = B, Rt
        self.planes = plane_nets(b)
        full = self.fullness(b)
        if Rt.avoid is not None and full > FULL:
            Rt.avoid_k = R.AVOID_FULL
            self.log(f"  a full board ({100 * full:.0f}% of its routing layers): tracks may cut small pours, joined up again after")
        from .. import breakout                         # the dense parts' escapes: nets are taken up at their ports
        self.ports = breakout.ports(self.p) if not self.clear else {}
        self.fields = [box for _, box in breakout.fields(self.p)] if self.ports else []
        return self

    # ------------------------------------------------------------------ jobs
    def fullness(self, b):
        """The share of the routing layers the nets' shortest trees would cover, each at its class's width and clearance."""
        by = collections.defaultdict(list)
        for p in self.dump["pads"]:
            if p["net"] and p["net"] not in self.planes:
                by[p["net"]].append(p["pos"])
        need = 0.0
        for n, pts in by.items():
            pr = self.B.profiles[self.net_class.get(n, "Default")]
            d = [geom.dist(q, pts[0]) for q in pts[1:]]
            rest = list(pts[1:])
            while rest:
                k = min(range(len(rest)), key=d.__getitem__)
                need += d.pop(k) * (min(pr.w, 0.5) + pr.cl)
                q = rest.pop(k)
                d = [min(x, geom.dist(q, r)) for x, r in zip(d, rest)]
        x0, y0, x1, y1 = b.bbox() if callable(getattr(b, "bbox", None)) else (0, 0, self.B.nx * R.RES, self.B.ny * R.RES)
        return need / max((x1 - x0) * (y1 - y0) * len(self.B.layers), 1.0)

    def jobs(self):
        self.left_for_hand = []                            # as of this pass
        pads_by = collections.defaultdict(list)
        for p in self.dump["pads"]:
            if p["net"] and self._net_ok(p["net"]):
                pads_by[p["net"]].append(p)
        out = []
        for net, pads in pads_by.items():
            if len(pads) < 2 or net in self.planes:
                continue
            mode, order = self._mode(net)
            named = self.only is not None and (net in self.only or net.rsplit("/", 1)[-1] in self.only)
            if mode == "hand" and not named:               # left for a person (or Claude in the editor): named, it routes
                if len(islands(self.B, self.Rt, net, pads, self.dump)) > 1:
                    self.left_for_hand.append(net)         # still open (one already routed by hand is not news)
                continue
            prof = self.net_class.get(net, "Default")
            xs = [q["pos"][0] for q in pads]
            ys = [q["pos"][1] for q in pads]
            span = math.hypot(max(xs) - min(xs), max(ys) - min(ys))
            w = self.B.profiles[prof].w
            power = w >= 0.39 or any(k in prof.upper() for k in ("PWR", "POWER", "SUPPLY"))
            job = Job(net, prof, pads, (0 if mode == "guided" else 1, order, 2 if net in self.stacked else 0 if power else 1, span))
            job.layers, job.escape = self._plan_layers(net, pads)
            out.append(job)
        out.sort(key=lambda j: j.key)
        return out

    # ------------------------------------------------------------------ plane escapes
    def escapes(self, radius=1.6):
        """SMD pads of plane nets on a layer without that pour: a short stub to a via."""
        B, Rt = self.B, self.Rt
        made = 0
        down = set()                                  # pads whose copper already reaches a via of their net (a fan-out)
        for net in self.planes:
            pads = [p for p in self.dump["pads"] if p["net"] == net]
            for g in connected(net, pads, self.dump) if pads else ():
                if any(k == "via" for k, _ in g):
                    down |= {(x["ref"], x["num"]) for k, x in g if k == "pad"}
        for p in self.dump["pads"]:
            net = p["net"]
            if net not in self.planes or not self._net_ok(net) or p["drill"] > 0:
                continue
            if (p["ref"], p["num"]) in down:
                continue
            pour_layers = self.planes[net]
            layer = next((l for l in p["layers"] if l in B.layers), None)
            if layer is None or layer in pour_layers and len(pour_layers) == 1:
                continue
            shut = layer in pour_layers and self._shut_out(p, layer)
            if layer in pour_layers and not shut:
                continue                              # the pour on this layer reaches the pad
            if self._escape(p, layer, radius, self._inward(p) if shut else None):
                made += 1
        return made

    def _shut_out(self, p, layer):
        """Will the pour not get to a pad on its own layer? Between a fine-pitch pad's neighbours, once a track leaves each of
        them, there is no room for the pour with its clearance on both sides: such a pad takes its via before the signals
        are routed, as a person fans a connector's ground pins out first."""
        zs = [z for z in self.b.zones if z.net == p["net"] and not z.is_rule_area and layer in z.layers]
        if not zs:
            return False
        need = 2 * min(max(z.clearance, 0.1) for z in zs) + min(max(z.min_thickness, 0.1) for z in zs)
        box = lambda q: geom.bbox([c for pl in q["shape"].get(layer, []) for c in pl["outline"]] or [tuple(q["pos"])])
        x0, y0, x1, y1 = box(p)
        side = {}                                     # the nearest other net's pad on each side
        for q in self.dump["pads"]:
            if q is p or q["net"] == p["net"] or geom.dist(q["pos"], p["pos"]) > 4 or layer not in q["shape"]:
                continue
            a0, b0, a1, b1 = box(q)
            if min(y1, b1) - max(y0, b0) > 0.5 * min(y1 - y0, b1 - b0):
                k, d = ("right", a0 - x1) if a0 >= x1 else ("left", x0 - a1)
            elif min(x1, a1) - max(x0, a0) > 0.5 * min(x1 - x0, a1 - a0):
                k, d = ("below", b0 - y1) if b0 >= y1 else ("above", y0 - b1)
            else:
                continue
            side[k] = min(d, side.get(k, 9.0))
        across = [side[a] + side[b] + w for a, b, w in (("left", "right", x1 - x0), ("above", "below", y1 - y0)) if a in side and b in side]
        return bool(across) and min(across) < need

    def _inward(self, p):
        """Which way is under the part from a pad: (x, y) of length 1. Toward the row of pads opposite, else its middle."""
        near = [q["pos"] for q in self.dump["pads"] if q["ref"] == p["ref"] and 1.5 < geom.dist(q["pos"], p["pos"]) < 6
                and min(abs(q["pos"][0] - p["pos"][0]), abs(q["pos"][1] - p["pos"][1])) < 0.1]
        x0, y0, x1, y1 = geom.bbox([c for pl in p["shape"].values() for s in pl for c in s["outline"]] or [tuple(p["pos"])])
        wide = x1 - x0 > y1 - y0                      # the pad lies along x: out or in is along x
        near = [q for q in near if abs(q[1 if wide else 0] - p["pos"][1 if wide else 0]) < 0.1]
        to = min(near, key=lambda q: geom.dist(q, p["pos"])) if near else None
        if to is None:
            every = [q["pos"] for q in self.dump["pads"] if q["ref"] == p["ref"]]
            to = (sum(q[0] for q in every) / len(every), sum(q[1] for q in every) / len(every))
        d = to[0] - p["pos"][0] if wide else to[1] - p["pos"][1]
        return ((d > 0) - (d < 0), 0) if wide else (0, (d > 0) - (d < 0))

    def _escape(self, p, layer, radius, inward=None):
        """inward: the way under the part, taken before the way out where both have room: out is where the signals leave."""
        B, Rt = self.B, self.Rt
        net = p["net"]
        prof = self.net_class.get(net, "Default")
        pr = B.profiles[prof]
        lt, lv = B.legal(net, prof)
        li = B.layers.index(layer)
        j0, i0 = B.cell(*p["pos"])
        r = int(radius / R.RES)
        below = [m for l, m in self.pour_mask(net).items() if l != layer] or [np.ones((B.ny, B.nx), dtype=bool)]
        cand = []
        for dj in range(-r, r + 1):
            for di in range(-r, r + 1):
                j, i = j0 + dj, i0 + di
                if 0 <= j < B.ny and 0 <= i < B.nx and lv[j * B.nx + i] and any(m[j, i] for m in below):
                    out = inward and di * inward[0] + dj * inward[1] < 0
                    cand.append((math.hypot(dj, di) + (r if out else 0), j, i))
        src = [c for c in R.pad_ports(B, p, prof, net) if c[0] == li]
        w_ = B.profiles[pr.neck].w if pr.neck and B.neck_mask[j0, i0] else pr.w     # in a neck area: the width it was checked at
        tp = self._tap(prof, min(p.get("size") or (9.0, 9.0)), net)
        if tp != prof and w_ == pr.w:                      # a small pad on a wide class: a stub no wider than the pad
            w_ = B.profiles[tp].w
            lt = B.legal(net, tp)[0]
        near = sorted((geom.dist(v["pos"], p["pos"]), v["pos"]) for v in self._with_routes(net)["vias"]
                      if v["net"] == net and v.get("kind", "through") == "through" and geom.dist(v["pos"], p["pos"]) <= radius)
        for _, pos in near:                           # a via of its own net already there (a BGA's, under a capacitor)
            jv, iv = B.cell(*pos)
            for l, idx in src[:40]:
                dg = Rt._dogleg(lt[li], divmod(idx, B.nx), (jv, iv))
                if dg:
                    pts = [B.xy(*c) for c in dg]
                    segs = [(layer, pa, pb, w_) for pa, pb in zip(pts, pts[1:]) if pa != pb]
                    rec = Rt.add(net, prof, segs, [])
                    self._emit("escape", net, rec)
                    return True
        for d, j, i in sorted(cand)[:400]:
            for l, idx in src[:40]:
                a = divmod(idx, B.nx)
                dg = Rt._dogleg(lt[li], a, (j, i))
                if dg:
                    pts = [B.xy(*c) for c in dg]
                    segs = [(layer, pa, pb, w_) for pa, pb in zip(pts, pts[1:]) if pa != pb]
                    vp = B.profiles[pr.neck] if pr.neck and B.neck_mask[j, i] else pr      # a neck area's via there
                    rec = Rt.add(net, prof, segs, [(pts[-1], vp.via_d, vp.via_drill)])
                    self._emit("escape", net, rec)
                    return True
        return False

    def stitch(self, pitch=None, reach=1.2):
        """Vias joining a net's pours on two layers, on a `pitch` grid (each where it is legal)."""
        B, Rt, b = self.B, self.Rt, self.b
        if pitch is None:                              # ~ 5 x 4 vias on a small board, 8 mm pitch on big ones
            w, h = b.size()
            pitch = max(5.0, min(8.0, min(w, h) / 4.0))
        made = 0
        for net, layers in self.planes.items():
            if not self._net_ok(net):
                continue
            cu = [l for l in layers if l.endswith(".Cu")]
            if len(cu) < 2:                            # poured on one layer: nothing to join
                continue
            polys = [pl for z in b.zones if z.net == net and not z.is_rule_area for pl in z.outline]
            if not polys:
                continue
            both = sum(m.astype(np.int8) for m in self.pour_mask(net).values()) >= 2      # two of its pours, one over the other
            prof = self.net_class.get(net, "Default")
            pr = B.profiles[prof]
            lt, lv = B.legal(net, prof)
            x0, y0, x1, y1 = b.bbox()
            r = int(reach / R.RES)
            # already stitched there (a second run adds nothing); the router's own copy, so vias being cleared do not count
            have = [tuple(v["pos"]) for v in self._with_routes(net)["vias"]]
            gy = y0 + pitch / 2
            while gy < y1:
                gx = x0 + pitch / 2
                while gx < x1:
                    if any(geom.dist((gx, gy), q) < pitch / 2 for q in have):
                        gx += pitch
                        continue
                    if any(geom.inside((gx, gy), pl) for pl in polys):
                        j0, i0 = B.cell(gx, gy)
                        best = None
                        for dj in range(-r, r + 1):
                            for di in range(-r, r + 1):
                                j, i = j0 + dj, i0 + di
                                if 0 <= j < B.ny and 0 <= i < B.nx and lv[j * B.nx + i] and both[j, i] and \
                                        all(lt[k][j * B.nx + i] for k in range(len(B.layers))):
                                    d = dj * dj + di * di
                                    if best is None or d < best[0]:
                                        best = (d, j, i)
                        if best:
                            pos = B.xy(best[1], best[2])
                            if any(geom.inside(pos, pl) for pl in polys):
                                vp = B.profiles[pr.neck] if pr.neck and B.neck_mask[best[1], best[2]] else pr
                                rec = Rt.add(net, prof, [], [(pos, vp.via_d, vp.via_drill)])
                                self._emit("stitch", net, rec)
                                made += 1
                                lt, lv = B.legal(net, prof)
                    gx += pitch
                gy += pitch
        return made

    # ------------------------------------------------------------------ routing
    def route_job(self, job, keep_going=False, allow_vias=True, cell_cost=None, layers=None, keep_to=None, within=None):
        B, Rt = self.B, self.Rt
        escape = None
        if layers is None and getattr(job, "layers", None):     # the layer plan, with its pads' escapes
            layers, escape = job.layers, job.escape
        known = Rt.pf.get("islands") if Rt._light() else None      # a negotiation: the copper there before it does not change
        isl = known.get((job.net, job.prof)) if known is not None else None
        if isl is None:
            isl = islands(B, Rt, job.net, job.pads, self.dump, ports=self.ports.get(job.net), prof=job.prof)
            if known is not None:
                known[(job.net, job.prof)] = isl
        if len(isl) < 2:
            return None
        full = B.profiles[job.prof].w
        wide = lambda g: min(g[3], full)                    # the track a group's copper is worth
        order = sorted(isl, key=lambda g: (wide(g), g[2], len(g[0])), reverse=True)
        tree, pts, cap = list(order[0][0]), list(order[0][1]), wide(order[0])
        rest = order[1:]
        first_fail = None
        while rest:                                         # the wide path first, then what taps off it
            nxt = min(rest, key=lambda g: (wide(g) < 0.85 * full, min(geom.dist(a, q) for a in g[1] for q in pts)))
            rest.remove(nxt)
            prof = self._tap(job.prof, min(cap, wide(nxt)), job.net)
            rec = Rt.connect(job.net, prof, tree, nxt[0], fcu_factor=job.fcu, allow_vias=allow_vias, cell_cost=cell_cost,
                             layers=layers, keep_to=keep_to, escape=escape, within=within)
            if rec is None and getattr(job, "narrow", False):      # the last try: narrower rather than open
                for _, p2 in reversed([t for t in self._steps(job.prof, job.net) if t[0] < B.profiles[prof].w - 1e-6]):
                    rec = Rt.connect(job.net, p2, tree, nxt[0], fcu_factor=job.fcu, allow_vias=allow_vias, cell_cost=cell_cost,
                                     layers=layers, keep_to=keep_to, escape=escape, within=within)
                    if rec is not None:
                        break
            if rec is None:
                job.last_prof = prof
                fail = (list(tree), nxt[0], f"({nxt[1][0][0]:.1f}, {nxt[1][0][1]:.1f})")
                if not keep_going:
                    return fail
                first_fail = first_fail or fail
                continue
            tree += Rt.cells_of(rec["segments"]) + nxt[0]
            pts += [a for _, a, _, _ in rec["segments"]] + nxt[1]
            cap = max(cap, wide(nxt))
        return first_fail

    def _steps(self, prof, net):
        """The class's narrower profiles that the board's own rules allow this net."""
        least = getattr(self, "least_w", {}).get(net, 0.0)
        return [t for t in self.taps.get(prof) or () if t[0] >= least - 1e-6]

    def _tap(self, prof, width, net=None):
        """The class's profile no wider than `width` (its own when nothing narrower is called for, or allowed)."""
        full = self.B.profiles[prof].w
        steps = self._steps(prof, net)
        if width >= 0.85 * full or not steps:
            return prof
        return max([t for t in steps if t[0] <= width + 0.02] or [steps[0]])[1]

    def _emit(self, status, net, rec=None, **kw):
        ev = {"status": status, "net": net}
        if rec:
            ev["tracks"] = [{"net": net, "layer": l, "a": list(a), "b": list(b), "w": w} for l, a, b, w in rec["segments"]]
            ev["vias"] = [{"net": net, "x": p[0], "y": p[1], "d": d, "drill": dr} for p, d, dr in rec["vias"]]
        ev.update(kw)
        try:
            self.on_progress(ev)
        except Exception:
            pass

    def run(self, max_rips=6):
        t0 = self.t_start = time.time()
        self.work0 = self.work_t0 = getattr(self.Rt, "work", 0)
        if getattr(self, "budget_s", None) is None:
            self.budget_s = float(((getattr(self.p, "cfg", None) or {}).get("route") or {}).get("budget_s") or 0) or None
        B, Rt = self.B, self.Rt
        n_esc = self.n_esc = self.escapes()
        if n_esc:
            self.log(f"  {n_esc} escape vias to the planes")
        for x0, y0, x1, y1 in getattr(self, "fields", ()):      # no via of the router's in a broken-out ball field
            B.via_ok &= ~B._rect(x0, y0, x1, y1)
        jobs = self.jobs()
        if not getattr(self, "deadline", None):         # the route's time limit: it ends by then, whatever is left open
            self.limit_s = time_limit(self.p, len(jobs), getattr(self, "minutes", None))
            self.deadline = t0 + self.limit_s
        self.end = self.deadline
        Rt.deadline = t0 + ROUTING_SHARE * (self.deadline - t0)
        Rt.stop = getattr(self, "stop", None)
        if not getattr(self, "budget_s", None):         # past this, no more rip-up: the rest routed where it fits
            self.budget_s = SOFT_SHARE * (self.deadline - t0)
        self.work_budget = WORK_RATE * self.budget_s      # ... counted in work, not seconds
        by_net = {j.net: j for j in jobs}
        self.by_pads = {j.net: j.pads for j in jobs}
        pairs = self.pairs(jobs) if self.couple else {}
        self.pair_jobs = (by_net, pairs)
        queue = [j.net for j in jobs]
        if pairs:                                       # a pair routes together, as soon as its first half is due
            q2, seen = [], set()
            for n in queue:
                if n in seen:
                    continue
                q2.append(n)
                seen.add(n)
                m = pairs.get(n)
                if m in by_net and m not in seen:
                    q2.append(m)
                    seen.add(m)
            queue = q2
        self.coupled = {}
        rips, failed = {}, {}
        total = len(jobs)
        planning = self._use_plan(jobs)
        done = 0
        rcfg = ((getattr(self.p, "cfg", None) or {}).get("route") or {})
        self.escapes_first = not planning or rcfg.get("escapes_first", True)
        if self.escapes_first:                          # the breakout's nets along their escapes' layers first; a plan
            done, queue = self._on_their_layers(queue, by_net, pairs, total)       # then takes the rest round them
        if planning:                                    # the route planned first, each net drawn in its corridor
            done = self._planned(queue, by_net, pairs, rips, failed, done, total, max_rips)
        elif self.ports and self.v2 and not self.sketch:   # a dense board: pairs and guided nets first, the rest negotiated
            first = [n for n in queue if n in pairs or self._mode(n)[0] == "guided"]
            done = self._negotiate(first, by_net, pairs, rips, failed, done, total, max_rips)
            done = self._pathfinder([n for n in queue if n not in first], by_net, failed, done, total)
        else:                                           # pairs and guided nets, then the buses, then the rest
            first = [n for n in queue if n in pairs or self._mode(n)[0] == "guided"]
            done = self._negotiate(first, by_net, pairs, rips, failed, done, total, max_rips)
            rest = [n for n in queue if n not in first]
            done, rest = self._buses_first(rest, by_net, done, total)
            done = self._negotiate(rest, by_net, pairs, rips, failed, done, total, max_rips)
        if failed and self.v2:
            if getattr(self, "budget_s", None):           # the second chance gets a time of its own: half the budget
                self.t_start, self.budget_s, self.said_budget = time.time(), self.budget_s / 2, False
                self.work0, self.work_budget = getattr(self.Rt, "work", 0), (getattr(self, "work_budget", 0) or 0) / 2
                self.Rt.hurry, self.Rt.max_expand = False, getattr(self, "max_expand0", self.Rt.max_expand)
            done = self.second_chance(by_net, pairs, failed, done, total, max_rips)
            if failed and not self.sketch:
                done = self.clear_ways(by_net, pairs, failed, done, total)
        self._finish_run(t0, failed, total)
        self.audit(failed)
        return self._result(t0, failed, total)

    def _buses_first(self, queue, by_net, done, total, within_of=None):
        """Route the buses among the queue (tracewright.json route.buses, on by default), each from its middle out with
        its tracks side by side. Returns (routed count, the queue left)."""
        if self.sketch or not ((getattr(self.p, "cfg", None) or {}).get("route") or {}).get("buses", True):
            return done, queue
        taken = set()
        self.bus_report = []
        for bus in self.buses(by_net, queue):
            routed = self.route_bus(bus, by_net, within_of)
            taken |= set(routed)
            self.bus_report.append({"nets": bus, "together": len(routed)})
            self.bus_nets = getattr(self, "bus_nets", set()) | set(routed)
            for n in routed:
                done += 1
                recs = [r for r in self.Rt.routes if r["net"] == n and not r.get("fixed")]
                self._emit("routed", n, {"segments": [s for r in recs for s in r["segments"]],
                                         "vias": [v for r in recs for v in r["vias"]]}, done=done, total=total,
                           note="beside the rest of its bus")
        if taken:
            self.log(f"  {len(taken)} nets routed as {len(self.bus_report)} buses, side by side")
        return done, [q for q in queue if q not in taken]

    def _use_plan(self, jobs):
        """Plan the route first? tracewright.json route.plan: true, false, or "auto" (the default): on boards with four
        or more routing layers or more than 60 nets to route -- where nets compete for the channels -- but not first on
        a board with a breakout (the fallback tries it there when nets stay open)."""
        if self.sketch:
            return False
        if getattr(self, "plan_override", None) is not None:      # the fallback's other way
            return self.plan_override
        v = ((getattr(self.p, "cfg", None) or {}).get("route") or {}).get("plan", "auto")
        if v in (True, False):
            return v
        # measured (tw.route.bench): a board with a breakout routes further negotiating on the fine grid from its
        # escapes (the route falls back to the plan when nets stay open); other large boards plan first
        if self.ports:
            return False
        return len(self.B.layers) >= 4 or len(jobs) > 60

    def _planned(self, queue, by_net, pairs, rips, failed, done, total, max_rips):
        """Pairs and guided nets first, as always (each pair's second half beside its first). Then the route plan for
        the rest (tw/route/plan.py) and each net drawn inside its corridor, shortest plan first; a net that does not
        fit there tries a wider corridor on every layer, and what still fails goes to the rip-up negotiation."""
        from . import plan as planmod
        B, Rt = self.B, self.Rt
        first = [n for n in queue if n in pairs or self._mode(n)[0] == "guided"]
        rest = [n for n in queue if n not in first]
        # the plan takes every net, the pairs and guided ones too, so the room they need is counted
        P = planmod.Plan(self)
        budget = getattr(self, "budget_s", None)
        P.run({n: by_net[n] for n in queue}, budget_s=max(5.0, min(120.0, (budget or 600.0) / 4,
                                                                    0.25 * (self.deadline - time.time()))), log=self.log)
        self.route_plan = P
        self.log(f"  route plan: {len(P.paths)} nets on {P.nx} x {P.ny} tiles of {P.tile:.1f} mm, "
                 f"{P.excess:.0f} tracks over the room ({P.seconds:.0f} s)")
        if first:
            done = self._negotiate(first, by_net, pairs, rips, failed, done, total, max_rips)
        done, rest = self._buses_first(rest, by_net, done, total, within_of=lambda n: P.corridor(n, P.tiles(PLAN_GROW), True))
        if not rest:
            return done
        planned = sorted((n for n in rest if n in P.paths), key=lambda n: P.length(n))
        unplanned = [n for n in rest if n not in P.paths]
        # every planned net drawn in its corridor, nets sharing copper at a rising price until none do (the same
        # negotiation as the plan's, on the fine raster, but each search inside a corridor a few tiles wide)
        bus_nets = [n for n in getattr(self, "bus_nets", ()) if n in P.paths]
        rounds = int(((getattr(self.p, "cfg", None) or {}).get("route") or {}).get("rounds") or 120)
        done = self._pathfinder(planned, by_net, failed, done, total, rounds=rounds,
                                within_of=lambda n: P.corridor(n, P.tiles(PLAN_GROW), True) if n in P.paths else None,
                                # nets routed along their escapes take part too: kept, unless another needs their room
                                include_routed=bool(getattr(self, "escapes_first", False) and self.ports),
                                cost_of=lambda n: P.guide(n) if n in P.paths else None,
                                replan=lambda conf: P.replan(conf, by_net), keep=bus_nets,
                                wide_of=lambda n: P.corridor(n, P.tiles(PLAN_WIDE), True), box_of=lambda n: P.box(n, P.tiles(PLAN_GROW)), pairs=pairs)
        self.log(f"  {len(planned) - len([n for n in planned if n in failed])} of {len(planned)} planned nets routed")
        left = unplanned + [n for n in planned if n in failed]
        if left:
            for n in left:
                failed.pop(n, None)
            done = self._negotiate(left, by_net, pairs, rips, failed, done, total, max_rips)
        return done

    def _on_their_layers(self, queue, by_net, pairs, total):
        """A first pass for nets a breakout took out of a dense part (tw.breakout): each from the end of its escape on
        that escape's layer only, no vias, shortest first -- the far end is a fine-pitch part's via (every layer) or a
        pad on that layer. On each layer this is nearly planar once the pin plan has ordered the pins, and it needs
        no rip-up; the nets that do not go this way are left to the negotiation. Returns (routed, the queue left)."""
        Rt, B = self.Rt, self.B
        cand = []
        for net in queue:
            es = [e for e in self.ports.get(net, []) if e.get("layer") in B.layers and e.get("segments")]
            if len(es) != 1 or net in pairs or self._mode(net)[0] == "guided":
                continue
            far = [p["pos"] for p in by_net[net].pads if (p["ref"], p["num"]) != (es[0]["ref"], es[0]["pad"])]
            if not far:
                continue
            cand.append((min(geom.dist(es[0]["at"], q) for q in far), net, es[0]["layer"]))
        done, left = 0, []
        routed = set()
        for _, net, layer in sorted(cand):
            n0 = len(Rt.routes)
            fail = self.route_job(by_net[net], allow_vias=False, layers=[layer])
            if fail is None:
                done += 1
                routed.add(net)
                recs = [r for r in Rt.routes[n0:] if r["net"] == net]
                self._emit("routed", net, {"segments": [sg for r in recs for sg in r["segments"]],
                                           "vias": [v for r in recs for v in r["vias"]]}, done=done, total=total,
                           note="on its escape's layer")
            else:
                Rt.rip([net])
                Rt.rebuild()
        if cand:
            self.log(f"  {len(routed)} of {len(cand)} broken-out nets routed on their escapes' layers")
        return done, [q for q in queue if q not in routed]

    def _negotiate(self, queue, by_net, pairs, rips, failed, done, total, max_rips):
        """Route the queue, ripping up whatever stands in a net's way and routing that again after it
        (PathFinder history makes contested copper dearer each time); a net that has ripped others
        max_rips times gets cheaper vias, then is left failed. Returns the routed count."""
        B, Rt = self.B, self.Rt
        while queue:
            net = queue.pop(0)
            job = by_net[net]
            if any(r["net"] == net and not r.get("fixed") for r in Rt.routes):      # laid with its partner already: once
                Rt.rip([net])
                Rt.rebuild()
            before = len(Rt.routes)
            cc = None
            mate = pairs.get(net)
            if mate and any(r["net"] == mate for r in Rt.routes):
                cc = self.corridor(net, mate, job.prof)
            elif self.sketch:
                cc = self.sketch_cost()
            keep = (cc == 0).reshape(len(B.layers), B.N) if (cc is not None and self.sketch and not mate) else None
            fail = self.route_job(job, cell_cost=cc, layers=self.layers_of(mate) if cc is not None and mate else None, keep_to=keep)
            if fail is not None and cc is not None:      # no room beside its partner: route it on its own
                Rt.rip([net])
                Rt.rebuild()
                fail = self.route_job(job)
                cc = None
            if fail is not None and getattr(job, "layers", None):    # no way on its planned layers: any, and say so
                Rt.rip([net])
                Rt.rebuild()
                job.layers = None
                fail = self.route_job(job)
                if fail is None:
                    self.off_plan.append(net)
            if fail is not None and mate in by_net and any(r["net"] == mate for r in Rt.routes) and not job.__dict__.get("swapped"):
                # the partner walled it in (a USB-C receptacle's D- pads sit between the D+ pads): route this
                # half first, then the partner beside it, the way the breakout is drawn by hand
                Rt.rip([net, mate])
                Rt.rebuild()
                job.swapped = by_net[mate].swapped = True
                if self.route_job(job) is None:
                    cc2 = self.corridor(mate, net, by_net[mate].prof)
                    if self.route_job(by_net[mate], cell_cost=cc2, layers=self.layers_of(net) if cc2 is not None else None) is None:
                        self.coupled[mate] = net
                        queue = [q for q in queue if q != mate]
                        fail = None
                        recs = [r for r in Rt.routes[before:] if r["net"] in (net, mate)]
                        done += 1
                        self._emit("routed", mate, {"segments": [sg for r in recs if r["net"] == mate for sg in r["segments"]],
                                                    "vias": [v for r in recs if r["net"] == mate for v in r["vias"]]},
                                   done=done, total=total, note="pair routed together")
                    else:
                        Rt.rip([mate])
                        Rt.rebuild()
                        if self.route_job(by_net[mate]) is None:
                            fail = None
                        else:
                            Rt.rip([net, mate])
                            Rt.rebuild()
                            fail = self.route_job(job)
                            queue.insert(0, mate)
                else:
                    Rt.rip([net])
                    Rt.rebuild()
                    queue.insert(0, mate)
                    fail = self.route_job(job)
            if fail is None and cc is not None:
                self.coupled[net] = mate
            elif fail is None and net in self.coupled and not job.__dict__.get("swapped"):
                self.coupled.pop(net, None)
            if fail is None:
                failed.pop(net, None)
                done += 1
                recs = [r for r in Rt.routes[before:] if r["net"] == net]
                merged = {"segments": [s for r in recs for s in r["segments"]], "vias": [v for r in recs for v in r["vias"]]}
                self._emit("routed", net, merged, done=done, total=total)
                continue
            tree, tgt, where = fail
            if rips.get(net, 0) >= max_rips or self._over_budget():      # out of rips, or of time: no more rip-up
                Rt.rip([net])
                Rt.rebuild()
                vc = Rt.via_cost
                Rt.via_cost = min(vc, CHEAP_VIA)
                job.narrow = True
                ok = self.route_job(job) is None
                if not ok:
                    Rt.rip([net])
                    Rt.rebuild()
                    self.route_job(job, keep_going=True)
                Rt.via_cost = vc
                recs = [r for r in Rt.routes if r["net"] == net and not r.get("fixed")]
                merged = {"segments": [s for r in recs for s in r["segments"]], "vias": [v for r in recs for v in r["vias"]]}
                if ok:
                    failed.pop(net, None)
                    done += 1
                    self._emit("routed", net, merged, done=done, total=total, note="cheaper vias")
                else:
                    failed[net] = where
                    self._emit("failed", net, merged, where=where, done=done, total=total)
                continue
            who = Rt.blockers(net, getattr(job, "last_prof", job.prof), tree, tgt, fcu_factor=job.fcu)
            Rt.rip([net])
            if who is None:                                 # one of its pads is walled in: the rest of the net is joined
                Rt.rebuild()
                job.narrow = True
                rest_ok = self.route_job(job, keep_going=True) is None
                recs = [r for r in Rt.routes if r["net"] == net and not r.get("fixed")]
                merged = {"segments": [s for r in recs for s in r["segments"]], "vias": [v for r in recs for v in r["vias"]]}
                if rest_ok:                                 # narrower, it went through
                    failed.pop(net, None)
                    done += 1
                    self._emit("routed", net, merged, done=done, total=total)
                    continue
                failed[net] = f"{where} (no path even on the fixed copper)"
                self._emit("failed", net, merged, where=failed[net], done=done, total=total)
                continue
            rips[net] = rips.get(net, 0) + 1
            if Rt.avoid is not None and Rt.avoid_k and sum(rips.values()) > max(12, 0.6 * total):
                Rt.avoid_k = R.AVOID_FULL                   # this many turns taken: room is what is missing
            if not who:
                Rt.rebuild()
                queue.insert(0, net)
                continue
            who = sorted(w for w in who if w in by_net)
            Rt.add_history(Rt.last_taken, amount=self.hist_amount)
            Rt.rip(who)
            Rt.rebuild()
            for w in who:
                self._emit("ripped", w, by=net)
                done = max(0, done - 1)
            queue = [net] + who + [q for q in queue if q not in who and q != net]
        return done

    def _pathfinder(self, queue, by_net, failed, done, total, rounds=120, within_of=None, include_routed=True, cost_of=None,
                    replan=None, keep=(), wide_of=None, box_of=None, pairs=None):
        """Negotiated congestion (PathFinder, McMurchie and Ebeling), for boards too full for rip-up one net at a time.
        Every net is routed on the fixed copper alone: a cell another net's track holds is not a wall but costs more,
        the price rising each round, and cells contested in earlier rounds stay dearer for good. Round after round the
        nets that still share copper are routed again, until none do or the time budget is spent; then the nets
        still sharing are ripped (the most contested first, until the rest are clear) and routed on what is free.
        The nets already routed (pairs, the escapes' first pass) take part: one in another's way moves too.
        box_of(net): the cells (j0, j1, i0, i1) its corridor covers: nets far enough apart are routed at the same time.
        pairs: {net: its partner}, laid already: they take part as pairs, both halves moved together when others need
        their room (as walls they lock in the lines between them on a dense connector).
        Returns the routed count; failed gets the nets that found no way."""
        B, Rt = self.B, self.Rt
        # within_of(net): the cells a net may use (a route plan's corridor), or None; include_routed: the nets routed
        # before (not pairs) take part too, else they stay where they are
        pairs = {n: m for n, m in (pairs or {}).items() if n in by_net and m in by_net
                 and any(r["net"] == n for r in Rt.routes) and any(r["net"] == m for r in Rt.routes)}
        mine = set(queue) | set(keep) | set(pairs)      # keep: routed already (a bus); they move only when in conflict
        if include_routed:
            mine |= {n for n in by_net if n not in self.coupled and n not in self.coupled.values()
                     and any(r["net"] == n and not r.get("fixed") for r in Rt.routes)}
        win = (lambda n: within_of(n)) if within_of else (lambda n: None)
        guide = (lambda n: cost_of(n)) if cost_of else (lambda n: None)
        # what does not take part (pairs, the planes' escape vias) is fixed copper for the negotiation: a wall, not a price
        saved_fixed = B.fixed()
        theirs = [r for r in Rt.routes if r["net"] in mine and not r.get("fixed")]
        Rt.rip(mine)
        Rt.rebuild()
        B.snapshot()
        # the nets taking part are counted, not stamped: ripping one subtracts it (nothing to redraw); the raster is
        # stamped again once, when the rounds end
        Rt.pf = {"hist": np.zeros(len(B.layers) * B.N, dtype=np.float32), "pres": PF_PRES, "light": True, "mult": PF_MULT, "islands": {}}
        Rt.occ_start()
        Rt.routes += theirs
        Rt.rebuild()
        todo = list(queue)
        t_round = time.time()
        best = None                                     # the round with the fewest contested cells: the one legalised
        try:
            for rnd in range(rounds):
                for net in [n for n in todo if n in pairs]:
                    if net in todo:                      # both halves at once, in one go
                        todo = [n for n in todo if n not in (net, pairs[net])]
                        self._pair_again(net, pairs[net], by_net, win, guide, failed)
                for batch in self._apart(todo, box_of):
                    Rt.rip(batch)
                    Rt.rebuild()
                    args = [(net, by_net[net], win(net), guide(net), wide_of) for net in batch]
                    for net, (fail, side) in zip(batch, SIDE_BY_SIDE.map(self._aside, args) if len(batch) > 1 else map(self._aside, args)):
                        Rt.routes += [r for r in side.routes if not r.get("fixed")]
                        Rt.work = getattr(Rt, "work", 0) + side.work
                        Rt.halted = Rt.halted or side.halted
                        if fail is not None:
                            failed[net] = fail[2]
                        else:
                            failed.pop(net, None)
                    Rt.rebuild()
                conf = self._conflicts(mine)
                n_cells = sum(len(c) for c in conf.values())
                self.log(f"  round {rnd + 1}: {len(conf)} nets share copper, {n_cells} cells ({time.time() - t_round:.0f} s)")
                t_round = time.time()
                if best is None or n_cells < best[0]:
                    best = (n_cells, list(Rt.routes), dict(failed), rnd)
                if not conf or self._over_budget() or rnd - best[3] >= PF_STALL:
                    break
                for cells in conf.values():
                    Rt.pf["hist"][np.fromiter((l * B.N + i for l, i in cells), dtype=np.int64)] += PF_HIST
                Rt.pf["pres"] = min(Rt.pf["pres"] * PF_GROW, PF_MAX)
                # the most contested last: the others settle first, it then finds what they left
                todo = sorted(conf, key=lambda n: len(conf[n]))
                if replan and rnd % REPLAN_EVERY == REPLAN_EVERY - 1:   # the plan hears where nets still collide
                    moved = replan(conf)
                    if moved:
                        self.log(f"  {len(moved)} nets planned again round where they collide")
        finally:
            Rt.pf = None
            B.set_fixed(saved_fixed)
            if best is not None:                        # later rounds can undo what earlier ones settled
                Rt.routes = best[1]
                failed.clear()
                failed.update(best[2])
            Rt.rebuild(full=True)
        conf = self._conflicts(mine)
        self.settled = not conf                         # every net that found a way has it to itself
        self.contested = self._contested(conf)
        if self.contested:
            self.log("  contested: " + "; ".join(f"{c['nets']} nets at ({c['at'][0]:.1f}, {c['at'][1]:.1f}) on {c['layer']}"
                                                 for c in self.contested[:6]))
        again = []
        for net in sorted(conf, key=lambda n: -len(conf[n])):    # clear the board: the most contested go first
            if self._conflicts([net]):
                Rt.rip([net])
                Rt.rebuild()
                again.append(net)
        if again:
            self.log(f"  {len(again)} nets still sharing copper: ripped and routed again on what is free")
        for net in [n for n in again if n in pairs]:             # a pair's halves together, while there is room for two: one laid,
            mate = pairs[net]                                    # the other beside it, whichever way round that works
            if net not in again or mate not in by_net:
                continue
            for a, b in ((net, mate), (mate, net)):
                Rt.rip([a, b])
                Rt.rebuild()
                if self.route_job(by_net[a]) is None and self._beside(b, a, by_net) is None:
                    again = [n for n in again if n not in (net, mate)]
                    failed.pop(net, None)
                    failed.pop(mate, None)
                    break
            else:
                again = [n for n in again if n not in (net, mate)] + [net, mate]
                Rt.rip([net, mate])
                Rt.rebuild()
        for net in sorted(again, key=lambda n: len(conf.get(n, ()))):
            fail = None
            if net in pairs and self._beside(net, pairs[net], by_net) is None:
                failed.pop(net, None)
                continue
            wide = getattr(self, "route_plan", None)
            if within_of and wide is not None and net in wide.paths:     # a wider corridor first, on every layer
                fail = self.route_job(by_net[net], within=wide.corridor(net, 4, True))
                if fail is not None:
                    Rt.rip([net])
                    Rt.rebuild()
            if fail is not None or not within_of or wide is None or net not in wide.paths:
                fail = self.route_job(by_net[net])
            if fail is not None:
                Rt.rip([net])
                Rt.rebuild()
                self.route_job(by_net[net], keep_going=True)
                failed[net] = fail[2]
            else:
                failed.pop(net, None)
        done = 0
        for net in by_net:
            recs = [r for r in Rt.routes if r["net"] == net and not r.get("fixed")]
            if net not in failed:
                done += 1
            if net in failed:
                self._emit("failed", net, {"segments": [s for r in recs for s in r["segments"]],
                                           "vias": [v for r in recs for v in r["vias"]]}, where=failed[net], done=done,
                           total=total)
            elif recs and net in mine:
                self._emit("routed", net, {"segments": [s for r in recs for s in r["segments"]],
                                           "vias": [v for r in recs for v in r["vias"]]}, done=done, total=total,
                           note="negotiated")
        return done

    def _beside(self, net, mate, by_net):
        """A pair's half laid beside the other as it stands (None), or how that failed (nothing of it left)."""
        cc = self.corridor(net, mate, by_net[net].prof) if any(r["net"] == mate for r in self.Rt.routes) else None
        if cc is not None:
            fail = self.route_job(by_net[net], cell_cost=cc, layers=self.layers_of(mate))
            if fail is None:
                self.coupled[net] = mate
                self.coupled.pop(mate, None)
                return None
            self.Rt.rip([net])
            self.Rt.rebuild()
            return fail
        return (None, None, "")

    def _pair_again(self, net, mate, by_net, win, guide, failed):
        """A pair of a negotiation routed again: one half by the prices, the other beside it (or on its own where there is
        no room beside it)."""
        Rt = self.Rt
        a, b = (mate, net) if self.coupled.get(net) == mate else (net, mate)      # a first, b beside it, as before
        Rt.rip([a, b])
        Rt.rebuild()
        for n in (a, b):
            fail = self._beside(n, a, by_net) if n == b else (None, None, "")
            for within in (win(n), None):
                if fail is None:
                    break
                fail = self.route_job(by_net[n], keep_going=within is None, within=within, cell_cost=guide(n))
                if n == b:
                    self.coupled.pop(b, None)
                if fail is not None and within is not None:
                    Rt.rip([n])
                    Rt.rebuild()
            if fail is None:
                failed.pop(n, None)
            else:
                failed[n] = fail[2]

    def _aside(self, arg):
        """One net of a negotiation's round on a router of its own that only reads the claims (several run at once): (how it
        failed or None, that router with the net's new routes)."""
        net, job, within, guide, wide_of = arg
        g, work = copy.copy(self), 0
        for go in range(3 if wide_of is not None else 1):     # no way in its corridor: a wider one at once, then anywhere
            g.Rt = self.Rt.fork(net)
            fail = g.route_job(job, keep_going=True, within=[lambda: within, lambda: wide_of(net), lambda: None][go](), cell_cost=guide)
            work += g.Rt.work
            if fail is None:
                break
        g.Rt.work = work
        return fail, g.Rt

    @staticmethod
    def _apart(nets, box_of, most=4, ahead=16):
        """The nets of a round in groups that can be routed at the same time: no two of a group have corridors that touch, so
        it comes out as if they had been routed one after the other. The same groups on any computer."""
        left = list(nets)
        while left:
            group, boxes = [left.pop(0)], []
            if box_of:
                boxes.append(box_of(group[0]))
                k = 0
                while boxes[0] and k < min(ahead, len(left)) and len(group) < most:
                    b = box_of(left[k])
                    if b and all(b[0] >= q[1] or q[0] >= b[1] or b[2] >= q[3] or q[2] >= b[3] for q in boxes):
                        group.append(left.pop(k))
                        boxes.append(b)
                    else:
                        k += 1
            yield group

    def _contested(self, conf, cell=1.0):
        """Where nets still share copper after a negotiation, the busiest places first: [{at, layer, nets, names}] on a
        1 mm grid -- the board's real bottlenecks (more room, a layer, or another pin there)."""
        B = self.B
        spots = collections.defaultdict(set)
        for net, cells in conf.items():
            for l, idx in cells:
                x, y = B.xy(idx // B.nx, idx % B.nx)
                spots[(l, round(x / cell), round(y / cell))].add(net)
        out = [{"at": [k[1] * cell, k[2] * cell], "layer": B.layers[k[0]], "nets": len(v), "names": sorted(v)}
               for k, v in spots.items() if len(v) >= 2]
        return sorted(out, key=lambda c: -c["nets"])[:40]

    def _conflicts(self, nets):
        """{net: [(layer index, cell)]} for the nets whose copper another net's comes too near: the cells under its
        tracks and inside its vias where the grid (its own profile, the neck's in a neck area) says another net's
        copper is within clearance."""
        B, Rt = self.B, self.Rt
        by = collections.defaultdict(list)
        for r in Rt.routes:
            if r["net"] in nets and not r.get("fixed"):
                by[r["net"]].append(r)
        out = {}
        light = Rt._light()
        for net, recs in by.items():
            prof = recs[0]["profile"]
            if light:                                    # a negotiation's counts: the cells other nets claim
                held = Rt.occ_held(net)[0].reshape(len(B.layers), -1)
            cells = Rt.cells_of([s for r in recs for s in r["segments"]])
            for r in recs:
                for pos, d, _ in r["vias"]:
                    j0, i0 = B.cell(*pos)
                    pr = B.profiles[prof]
                    hw = B.profiles[pr.neck].hw if pr.neck and B.neck_mask[j0, i0] else pr.hw
                    k = max(0, int((d / 2 - hw) / R.RES))
                    for dj in range(-k, k + 1):
                        for di in range(-k, k + 1):
                            if dj * dj + di * di <= k * k and 0 <= j0 + dj < B.ny and 0 <= i0 + di < B.nx:
                                idx = (j0 + dj) * B.nx + i0 + di
                                cells += [(l, idx) for l in range(len(B.layers))]
            if not cells:
                continue
            at = np.array(cells, dtype=np.int64)
            free = np.zeros(len(at), dtype=bool)
            for l in range(len(B.layers)):
                on = at[:, 0] == l
                if on.any():
                    free[on] = B.ok_at(net, prof, l, at[on, 1], static=light)
            if light:
                free &= ~held[at[:, 0], at[:, 1]]
            bad = [cells[k] for k in np.nonzero(~free)[0]]
            if bad:
                out[net] = bad
        return out

    def _over_budget(self):
        """Past the route's time budget (tracewright.json route.budget_s, or the route's own): the nets left are routed
        where they fit, nothing more is ripped up, and the route ends with what failed named."""
        b = getattr(self, "budget_s", None)
        if not b:
            return False
        wb = getattr(self, "work_budget", None)
        if wb:                                          # work done, not seconds: the same board stops at the same net
            over = getattr(self.Rt, "work", 0) - getattr(self, "work0", 0) > wb
        else:
            over = time.time() - getattr(self, "t_start", time.time()) > b
        if over and not getattr(self, "said_budget", False):
            self.said_budget = True
            self.Rt.hurry = True                        # searches from here on: no second, larger try
            self.Rt.max_expand = min(self.Rt.max_expand, HURRY_EXPAND)
            self.log(f"  {b:g} s spent: no more rip-up, the rest routed where it fits")
        return over

    def _finish_run(self, t0, failed, total):
        self.failed = failed
        self.Rt.deadline = getattr(self, "end", None)    # the second look and the tidy pass: up to the limit itself
        left = lambda: max(0.0, self.end - time.time()) if getattr(self, "end", None) else float("inf")
        if self.do_cleanup and not self.sketch:       # a sketch is the user's way: not straightened into a shorter one
            self._pair_mates = set(self.coupled.values())
            # the second look takes at most as long again as the routing did (20 s at least)
            spent = getattr(self.Rt, "work", 0) - getattr(self, "work_t0", 0)          # the routing's own work
            n_better = self.refine(budget=left(), work=max(REFINE_MIN_S * WORK_RATE, spent)) if self.v2 else self.cleanup()
            for _ in range(2 if self.v2 else 0):          # a net moved makes room for another: again while it helps
                if self.refine_left or not n_better or left() < 5:
                    break
                more = self.refine(budget=left(), work=max(REFINE_MIN_S * WORK_RATE, spent))
                n_better += more
                if not more:
                    break
            self.straightened = n_better
            if n_better:
                self.log(f"  {n_better} nets straightened on a second pass")
            if getattr(self, "refine_left", 0):
                self.log(f"  {self.refine_left} nets left as routed (time)")
            if self.v2 and left() > 5:
                self.swapped = self.swap(budget=0.6 * left(), work=max(REFINE_MIN_S * WORK_RATE, spent))
                if self.swapped:
                    self.log(f"  {self.swapped} nets given a straighter way by moving others")
            if ((getattr(self.p, "cfg", None) or {}).get("route") or {}).get("tidy", True):
                n_tidy = self.tidy(budget=left(), work=max(TIDY_MIN_S * WORK_RATE, 0.5 * spent))
                self.tidied = n_tidy
                if n_tidy:
                    self.log(f"  {n_tidy} nets drawn with fewer corners")
        n_pairs = self.recouple(failed, budget=0.5 * left()) if self.v2 and not self.sketch and left() > 3 else 0
        if n_pairs:
            self.log(f"  {n_pairs} pair{'s' if n_pairs != 1 else ''} brought back side by side")
        n_spared = self.spare_pours(budget=0.5 * left()) if self.v2 and not self.sketch and left() > 3 else 0
        if n_spared:
            self.log(f"  {n_spared} net{'s' if n_spared != 1 else ''} moved off other nets' pours")
        self.pulled = self.pull_pairs(failed) if self.v2 else {}
        if self.pulled:
            self.log(f"  {len(self.pulled)} pair{'s' if len(self.pulled) != 1 else ''} drawn at the class's own gap")
        self.widened = self.widen() if self.v2 else 0
        self.n_ground = self.plane_vias() if self.planes and self.v2 else 0
        if self.n_ground:
            self.log(f"  {self.n_ground} vias from pads down to their plane")
        self.power_vias()
        self.n_stitch = self.stitch() if self.planes else 0
        if self.n_stitch:
            self.log(f"  {self.n_stitch} stitching vias")
        self.slim()

    def _with_routes(self, net):
        """The net's copper as it stands: the board's own and what this route has laid, for connected()."""
        recs = [r for r in self.Rt.routes if r["net"] == net and not r.get("fixed")]
        return {"tracks": [t for t in self.dump["tracks"] if t["net"] == net] +
                          [{"net": net, "layer": l, "a": a, "b": b, "w": w} for r in recs for l, a, b, w in r["segments"]],
                "vias": [v for v in self.dump["vias"] if v["net"] == net] +
                        [{"net": net, "pos": q, "d": d, "drill": dr, "layers": None, "kind": "through"} for r in recs for q, d, dr in r["vias"]],
                "pours": self.dump.get("pours")}

    def widen(self, least=0.8):
        """The narrow width only where it is needed: each track drawn narrow in a fine-pitch area is given its full width
        wherever that fits (at least `least` mm of it together), and its small vias the class's -- as a person necks down
        for the last bit into the pad. Pairs keep the width they were laid at. Returns how many nets changed."""
        B, Rt = self.B, self.Rt
        pairs = set(getattr(self, "coupled", {})) | set(getattr(self, "coupled", {}).values())
        by = collections.defaultdict(list)
        for r in Rt.routes:
            pr = B.profiles.get(r["profile"])
            nk = B.profiles.get(pr.neck) if pr is not None and pr.neck else None
            if r.get("fixed") or nk is None or r["net"] in pairs or r["net"] in self.ports:
                continue
            if any(w < pr.w - 1e-6 for _, _, _, w in r["segments"]) or any(d < pr.via_d - 1e-6 for _, d, _ in r["vias"]):
                by[r["net"]].append(r)
        need, n = int(round(least / R.RES)), 0
        for net, recs in by.items():
            if Rt._halt():
                break
            keep = [r for r in Rt.routes if r["net"] == net and not r.get("fixed") and r not in recs]
            Rt.rip([net])
            Rt.routes += keep
            Rt.rebuild()
            c, changed = B.code(net), False
            for r in recs:
                pr = B.profiles[r["profile"]]
                nw = B.profiles[pr.neck].w
                i = B.pidx[r["profile"]]
                ok = (B.TA[i] == -1) | (B.TA[i] == c)
                segs = self._widened(r["segments"], ok, pr.w, nw, need)
                vok = ((B.VA[i] == -1) | (B.VA[i] == c)).all(axis=0) & B.via_ok
                vias = []
                for q, d, dr in r["vias"]:
                    j, ii = B.cell(*q)
                    up = d < pr.via_d - 1e-6 and vok[j, ii]
                    vias.append((q, pr.via_d, pr.via_drill) if up else (q, d, dr))
                changed = changed or segs != r["segments"] or vias != r["vias"]
                Rt.add(net, r["profile"], segs, vias)
            n += changed
        return n

    def _widened(self, segments, ok, w, nw, need):
        """The segments of one route with their widths chosen again: w where `ok` allows it for `need` cells together."""
        B, out, k = self.B, [], 0
        near = lambda p, q: abs(p[0] - q[0]) < 1e-3 and abs(p[1] - q[1]) < 1e-3
        while k < len(segments):
            layer, pts = segments[k][0], [segments[k][1], segments[k][2]]        # a run of segments, one after the other
            k += 1
            while k < len(segments) and segments[k][0] == layer and near(segments[k][1], pts[-1]):
                a, b, q = pts[-2], pts[-1], segments[k][2]
                if abs((b[0] - a[0]) * (q[1] - b[1]) - (b[1] - a[1]) * (q[0] - b[0])) < 1e-6 and \
                        (b[0] - a[0]) * (q[0] - b[0]) + (b[1] - a[1]) * (q[1] - b[1]) >= 0:
                    pts[-1] = q                                                   # the same line, split at an area's edge
                else:
                    pts.append(q)
                k += 1
            lay, cells, seg_of = ok[B.layers.index(layer)], [], []
            for s, (a, b) in enumerate(zip(pts, pts[1:])):
                (j0, i0), (j1, i1) = B.cell(*a), B.cell(*b)
                m = max(abs(j1 - j0), abs(i1 - i0), 1)
                for t in range(0 if not s else 1, m + 1):
                    j, i = j0 + round((j1 - j0) * t / m), i0 + round((i1 - i0) * t / m)
                    good = bool(lay[j, i])
                    if good and j1 != j0 and i1 != i0 and t < m:
                        j2, i2 = j0 + round((j1 - j0) * (t + 1) / m), i0 + round((i1 - i0) * (t + 1) / m)
                        good = bool(lay[j, i2] and lay[j2, i])
                    cells.append(good)
                    seg_of.append((s, t, m))
            t = 0
            while t < len(cells):                                                 # short wide bits between narrow ones: narrow
                u = t
                while u < len(cells) and cells[u] == cells[t]:
                    u += 1
                inside = t > 0 and u < len(cells)                                 # narrow on both sides of it
                if cells[t] and u - t < (4 * need if inside else need) and not (t == 0 and u == len(cells)):
                    cells[t:u] = [False] * (u - t)
                t = u
            for s, (a, b) in enumerate(zip(pts, pts[1:])):
                here = [(t / m, cells[x]) for x, (s2, t, m) in enumerate(seg_of) if s2 == s]
                if here[0][0] > 0:                                                # its first cell is the corner before it
                    here.insert(0, (0.0, cells[next(x for x, z in enumerate(seg_of) if z[0] == s) - 1]))
                at = lambda f: a if f <= 0 else b if f >= 1 else (round(a[0] + (b[0] - a[0]) * f, 4), round(a[1] + (b[1] - a[1]) * f, 4))
                f0, state = 0.0, here[0][1] and (len(here) < 2 or here[1][1])
                for (f, g), nxt in zip(here[1:], here[2:] + [None]):
                    g2 = g and (nxt is None or nxt[1])
                    if g2 != state and f < 1:
                        if at(f0) != at(f):
                            out.append((layer, at(f0), at(f), w if state else nw))
                        f0, state = f, g2
                out.append((layer, at(f0), b, w if state else nw))
        return out

    def pour_mask(self, net):
        """{layer: [ny, nx] bool}: where the net's planes can fill on each layer they are drawn on (their outlines, less
        the areas that allow no pour)."""
        cache = self.__dict__.setdefault("_pour_masks", {})
        if net in cache:
            return cache[net]
        B, out = self.B, {}

        def paint(m, pl, val, grow=0.0):
            x0, y0, x1, y1 = geom.bbox(pl)
            j0, j1, i0, i1 = B._window(x0 - grow, y0 - grow, x1 + grow, y1 + grow)
            m[j0:j1, i0:i1][R._poly_dist(B.GX[j0:j1, i0:i1], B.GY[j0:j1, i0:i1], pl) <= grow] = val
        for z in self.b.zones:
            if z.is_rule_area or z.net != net:
                continue
            for l in z.layers:
                m = out.setdefault(l, np.zeros((B.ny, B.nx), dtype=bool))
                for pl in z.outline:
                    paint(m, pl, True)
        for z in self.b.zones:                          # areas no pour fills, and the smaller pours of other nets on top
            no = z.is_rule_area and (z.keepout or {}).get("copperpour")
            other = not z.is_rule_area and z.net and z.net != net and z.net not in self.planes
            for l, m in out.items():
                if (no or other) and (l in z.layers or "*.Cu" in z.layers or "F&B.Cu" in z.layers and l in ("F.Cu", "B.Cu")):
                    for pl in z.outline:
                        paint(m, pl, False, 0.3)
        cache[net] = out
        return out

    def _join(self, p, layer, reach=12.0):
        """A plane net's pad with no room for a via beside it: a track to the nearest copper that is on the plane -- a
        through pad or via of the net, or (through a via of its own) the pour on another layer."""
        B, Rt, net = self.B, self.Rt, p["net"]
        x0, y0 = p["pos"]
        tgt = []
        on = lambda j, i: 0 <= j < B.ny and 0 <= i < B.nx and any(m[j, i] for m in self.pour_mask(net).values())
        for q in self.dump["pads"]:
            if q["net"] == net and q["drill"] > 0 and not q["npth"] and geom.dist(q["pos"], p["pos"]) <= reach:
                j, i = B.cell(*q["pos"])
                if not on(j, i):
                    continue
                tgt += [(li, j * B.nx + i) for li in range(len(B.layers))]
        for v in self._with_routes(net)["vias"]:
            if geom.dist(v["pos"], p["pos"]) <= reach:
                j, i = B.cell(*v["pos"])
                if not on(j, i):
                    continue
                tgt += [(li, j * B.nx + i) for li in range(len(B.layers))]
        j0, j1, i0, i1 = B._window(x0 - reach, y0 - reach, x0 + reach, y0 + reach)
        for l, m in self.pour_mask(net).items():
            j, i = B.cell(x0, y0)
            if l not in B.layers or l == layer and m[j, i]:       # its own layer's fill is what did not reach it
                continue
            li = B.layers.index(l)
            if l == layer:                                        # only the fill that will hang on to something
                m = m & self._live_pour(net, li, (x0, y0))
            jj, ii = np.nonzero(m[j0:j1:4, i0:i1:4])
            tgt += [(li, int(v)) for v in (jj * 4 + j0) * B.nx + (ii * 4 + i0)]
        if not tgt:
            return False
        prof = self._tap(self.net_class.get(net, "Default"), min(p.get("size") or (9.0, 9.0)), net)
        src = R.pad_ports(B, p, prof, net)
        rec = Rt.connect(net, prof, src, tgt)
        if rec is None and not self._make_way(net, prof, src, tgt):
            return False
        self._emit("escape", net, rec or next(r for r in reversed(Rt.routes) if r["net"] == net))
        return True

    def _live_pour(self, net, li, at, reach=8.0):
        """[ny, nx] bool: the cells near `at` where the net's pour on a layer will be there once KiCad fills it: wide enough
        for a track of the class, and one piece with a via or a plated hole of the net. A corner of fill between tracks
        that has neither is taken away as an island, and what was tied to it is open."""
        B = self.B
        live = np.zeros((B.ny, B.nx), dtype=bool)
        lt, _ = B.legal(net, self.net_class.get(net, "Default"))
        name = B.layers[li]
        free = lt[li].reshape(B.ny, B.nx).astype(bool) & self.pour_mask(net).get(name, live)
        w0, w1, h0, h1 = B._window(at[0] - reach, at[1] - reach, at[0] + reach, at[1] + reach)
        todo = [B.cell(*v["pos"]) for v in self._with_routes(net)["vias"]] + \
            [B.cell(*q["pos"]) for q in self.dump["pads"] if q["net"] == net and q["drill"] > 0 and not q["npth"]]
        todo = [(j, i) for j, i in todo if w0 <= j < w1 and h0 <= i < h1 and free[j, i]]
        for c in todo:
            live[c] = True
        while todo:
            j, i = todo.pop()
            for c in ((j + 1, i), (j - 1, i), (j, i + 1), (j, i - 1)):
                if w0 <= c[0] < w1 and h0 <= c[1] < h1 and free[c] and not live[c]:
                    live[c] = True
                    todo.append(c)
        return live

    def _make_way(self, net, prof, src, tgt):
        """Lay a connection that other nets' tracks wall in: they are taken up, it goes in, and each is laid again round it.
        All or nothing."""
        Rt = self.Rt
        by_net = self.__dict__.setdefault("_jobs_by_net", None) or {j.net: j for j in self.jobs()}
        self._jobs_by_net = by_net
        who = Rt.blockers(net, prof, src, tgt)
        if not who or len(who) > 4 or any(w not in by_net or w in getattr(self, "coupled", {}) for w in who):
            return False
        saved = list(Rt.routes)
        Rt.rip(who)
        Rt.rebuild()
        ok = Rt.connect(net, prof, src, tgt) is not None and all(self.route_job(by_net[w]) is None for w in sorted(who))
        if not ok:
            Rt.routes = saved
            Rt.rebuild()
        return ok

    def swap(self, budget=None, work=None):
        """Nets that change layer several times, or go a long way round, taken up together with the nets they went round and
        laid again first, those after them: kept when the lot costs less (track, vias and corners). One net at a time, a
        router can only see its own way; a person moves the other track. Returns how many times it helped."""
        Rt = self.Rt
        t_end = time.time() + budget if budget else None
        w_end = getattr(Rt, "work", 0) + work if work else None
        by_net = {j.net: j for j in self.jobs()}
        fixed = set(self.failed) | set(getattr(self, "coupled", {})) | set(getattr(self, "coupled", {}).values()) \
            | getattr(self, "bus_nets", set()) | set(self.ports)
        of = lambda n: [r for r in Rt.routes if r["net"] == n and not r.get("fixed")]
        price = lambda n: self._cost(of(n)) + 0.4 * _bends(of(n))
        helped = 0
        todo = sorted((n for n in by_net if n not in fixed and sum(len(r["vias"]) for r in of(n)) >= 2),
                      key=lambda n: -sum(len(r["vias"]) for r in of(n)))
        for net in todo:
            if (t_end and time.time() > t_end) or (w_end and getattr(Rt, "work", 0) > w_end) or Rt._halt():
                break
            job = by_net[net]
            saved, before = list(Rt.routes), price(net)
            Rt.rip([net])
            Rt.rebuild()
            isl = sorted(islands(self.B, Rt, net, job.pads, self.dump, ports=self.ports.get(net), prof=job.prof),
                         key=lambda g: g[2], reverse=True)
            who = set()
            tree = list(isl[0][0])
            for g in isl[1:]:                                # who is in the way of its shortest ways
                who |= Rt.blockers(net, job.prof, tree, g[0], penalty=30.0) or set()
                tree += g[0]
            who = sorted(who)
            if not who or len(who) > 4 or any(w not in by_net or w in fixed for w in who):
                Rt.routes = saved
                Rt.rebuild()
                continue
            Rt.routes = saved
            c0 = before + sum(price(w) for w in who)
            Rt.rip([net] + who)
            Rt.rebuild()
            order = [net] + sorted(who, key=lambda w: by_net[w].key)
            if all(self.route_job(by_net[w]) is None for w in order) and sum(price(w) for w in order) < c0 - 1.0:
                helped += 1
                continue
            Rt.routes = saved
            Rt.rebuild()
        return helped

    def plane_vias(self, radius=1.6):
        """A via of its own beside each pad of a plane's net that stands only in a pour among the tracks (an outer layer's
        ground fill), down to the net's other layers: a decoupling capacitor's ground does not hang on what is left of
        the fill. Laid last, so no track goes round them. Returns how many."""
        B, made = self.B, 0
        for net, layers in self.planes.items():
            if not self._net_ok(net) or len([l for l in layers if l.endswith(".Cu")]) < 2:
                continue
            pads = [p for p in self.dump["pads"] if p["net"] == net]
            down = {(x["ref"], x["num"], tuple(x["pos"])) for g in connected(net, pads, self._with_routes(net))
                    if any(k == "via" or k == "pad" and x["drill"] > 0 for k, x in g) for k, x in g if k == "pad"}
            seen = []
            for p in pads:
                if p["drill"] > 0 or p["npth"] or (p["ref"], p["num"], tuple(p["pos"])) in down or self.Rt._halt():
                    continue
                if any(geom.dist(q, p["pos"]) < 0.3 for q in seen):         # two pads on one spot (a USB-C's A1 and B12)
                    continue
                layer = next((l for l in p["layers"] if l in B.layers), None)
                if layer and (self._escape(p, layer, radius) or self._join(p, layer)):
                    made += 1
                    seen.append(tuple(p["pos"]))
        return made

    def power_vias(self, least=1.4):
        """Where a wide track changes layer, more vias beside the first one inside the track's own copper (a 3 mm battery
        track does not go through one hole)."""
        B, Rt = self.B, self.Rt
        for r in [x for x in Rt.routes if not x.get("fixed") and x["vias"]]:
            extra = []
            _, lv = B.legal(r["net"], r["profile"])
            for q, d, dr in r["vias"]:
                w = min([max([s[3] for s in r["segments"] if s[0] == l and (geom.dist(s[1], q) < 0.02 or geom.dist(s[2], q) < 0.02)] or [99.0])
                         for l in {s[0] for s in r["segments"]}] or [0.0])
                if w < least or w > 50:
                    continue
                step = max(d + 0.1, dr + 0.3)
                if step + d / 2 > w / 2 + 0.05:
                    continue
                for k in range(8):
                    a = math.radians(45 * k)
                    j, i = B.cell(q[0] + step * math.cos(a), q[1] + step * math.sin(a))
                    pos = B.xy(j, i)
                    if len(extra) < 4 and 0 <= j < B.ny and 0 <= i < B.nx and lv[j * B.nx + i] and \
                            all(geom.dist(pos, e[0]) >= step - 0.05 for e in extra):
                        extra.append((pos, d, dr))
            if extra:
                Rt.add(r["net"], r["profile"], [], extra)

    def audit(self, failed, share=0.5):
        """The route's own copper checked against every other net's copper and pads before anything is written: a net
        whose copper touches another net's, or comes within `share` of the clearance (a slip of the grid), is taken out
        and named open with why. A short never reaches the board. Returns the nets taken out."""
        Rt, CELL = self.Rt, 1.0
        cl_of = lambda n: self.B.class_cl.get(self.net_class.get(n, "Default"), 0.15)
        boxes = [bx for _, bx in self.necks] + [bx for _, bx, kind, _, _ in getattr(self, "regions", []) if kind == "neck"]
        in_neck = lambda q: any(x0 - 0.5 <= q[0] <= x1 + 0.5 and y0 - 0.5 <= q[1] <= y1 + 0.5 for x0, y0, x1, y1 in boxes)
        items = []                       # (net, layer or None for every layer, kind, geometry, half width, route index)
        for ri, r in enumerate(Rt.routes):
            if r.get("fixed"):
                continue
            items += [(r["net"], l, "seg", (a, b_), w / 2, ri) for l, a, b_, w in r["segments"]]
            items += [(r["net"], None, "pt", tuple(p_), d / 2, ri) for p_, d, dr in r["vias"] if dr > 0.15]   # (a laser
            # microvia spans two layers only: left to KiCad's check)
        mine = len(items)
        items += [(t["net"], t["layer"], "seg", (tuple(t["a"]), tuple(t["b"])), t["w"] / 2, None) for t in self.dump["tracks"]]
        items += [(v["net"], None, "pt", tuple(v["pos"]), v["d"] / 2, None) for v in self.dump["vias"]
                  if v.get("kind", "through") == "through"]
        items += [(p["net"] or f"__nc_{p['ref']}_{p['num']}", l, "poly", poly["outline"], 0.0, None)
                  for p in self.dump["pads"] for l, pl in p["shape"].items() for poly in pl]
        for c in self.dump.get("copper", []):                       # copper drawings and text
            n_ = c.get("net") or "__copper"
            if c["kind"] == "seg":
                ax, ay, bx, by, h_ = c["geom"]
                items.append((n_, c["layer"], "seg", ((ax, ay), (bx, by)), h_, None))
            elif c["kind"] == "poly":
                items.append((n_, c["layer"], "poly", list(c["geom"]), 0.0, None))
            elif c["kind"] == "circle":
                cx, cy, r_ = c["geom"]
                items.append((n_, c["layer"], "pt", (cx, cy), r_, None))
        grid = collections.defaultdict(list)

        def box(it):
            g, h = it[3], it[4] + 0.5
            pts = g if it[2] in ("seg", "poly") else [g]
            xs, ys = [q[0] for q in pts], [q[1] for q in pts]
            return (int((min(xs) - h) // CELL), int((min(ys) - h) // CELL), int((max(xs) + h) // CELL), int((max(ys) + h) // CELL))
        for k, it in enumerate(items):
            x0, y0, x1, y1 = box(it)
            for gx in range(x0, x1 + 1):
                for gy in range(y0, y1 + 1):
                    grid[(gx, gy)].append(k)

        def gap(a, b):
            ka, kb = a[2], b[2]
            if ka == "poly":
                a, b, ka, kb = b, a, kb, ka
            if kb == "poly":
                pl = b[3]
                if ka == "pt":
                    if geom.inside(a[3], pl):
                        return -1.0
                    return min(geom.seg_point_dist(a[3], pl[i], pl[(i + 1) % len(pl)]) for i in range(len(pl))) - a[4]
                if geom.inside(a[3][0], pl) or geom.inside(a[3][1], pl):
                    return -1.0
                return min(geom.seg_seg_dist(a[3][0], a[3][1], pl[i], pl[(i + 1) % len(pl)]) for i in range(len(pl))) - a[4]
            if ka == "pt" and kb == "pt":
                return geom.dist(a[3], b[3]) - a[4] - b[4]
            if ka == "pt" or kb == "pt":
                p_, s_ = (a, b) if ka == "pt" else (b, a)
                return geom.seg_point_dist(p_[3], s_[3][0], s_[3][1]) - p_[4] - s_[4]
            return geom.seg_seg_dist(a[3][0], a[3][1], b[3][0], b[3][1]) - a[4] - b[4]
        out, why = set(), {}
        # first the route's copper against pads and the copper already there (the route is the one at fault), then the
        # routes left against one another (the later of the two goes)
        for against_routes in (False, True):
            for k in range(mine):
                a = items[k]
                if a[0] in out:
                    continue
                x0, y0, x1, y1 = box(a)
                seen = set()
                for gx in range(x0, x1 + 1):
                    for gy in range(y0, y1 + 1):
                        for j in grid.get((gx, gy), ()):
                            if j == k or j in seen:
                                continue
                            seen.add(j)
                            b = items[j]
                            if (b[5] is not None) != against_routes or b[0] == a[0] or (a[1] and b[1] and a[1] != b[1]) \
                                    or b[0] in out:
                                continue
                            ends = [a[3]] if a[2] == "pt" else list(a[3])
                            need = share * min(cl_of(a[0]), cl_of(b[0]),
                                               self.neck_cl if any(in_neck(q) for q in ends) else 9.0)
                            if gap(a, b) < need:
                                loser = a[0] if b[5] is None or b[5] < a[5] else b[0]
                                other = b[0] if loser == a[0] else a[0]
                                at = a[3] if a[2] == "pt" else a[3][0]
                                out.add(loser)
                                name = ("copper text or a copper drawing" if other == "__copper" else
                                        "pad " + " ".join(other[5:].rsplit("_", 1)) if other.startswith("__nc_") else
                                        other.rsplit("/", 1)[-1])
                                why.setdefault(loser, f"({at[0]:.1f}, {at[1]:.1f}) (taken out: too close to {name})")
                                if loser == a[0]:
                                    break
                        if a[0] in out:
                            break
                    if a[0] in out:
                        break
        if out:
            Rt.routes = [r for r in Rt.routes if r.get("fixed") or r["net"] not in out]
            for n in sorted(out):
                failed[n] = why[n]
                self._emit("ripped", n, by="the final check")
            self.log(f"  {len(out)} net{'s' if len(out) > 1 else ''} taken out by the final check (too close to another net): "
                     + ", ".join(n.rsplit('/', 1)[-1] for n in sorted(out)))
        self.audited = sorted(out)
        return out

    def _result(self, t0, failed, total):
        Rt, n_esc, n_stitch = self.Rt, self.n_esc, self.n_stitch
        segs = [(r["net"], s) for r in Rt.routes if not r.get("fixed") for s in r["segments"]]
        vias = [(r["net"], v) for r in Rt.routes if not r.get("fixed") for v in r["vias"]]
        length = sum(geom.dist(a, b) for _, (l, a, b, w) in segs)
        per = {}
        for r in Rt.routes:
            if r.get("fixed"):
                continue
            e = per.setdefault(r["net"], {"length_mm": 0.0, "vias": 0, "layers": set()})
            e["length_mm"] += sum(geom.dist(a, b) for l, a, b, w in r["segments"])
            e["vias"] += len(r["vias"])
            e["layers"] |= {l for l, a, b, w in r["segments"]}
        self.per_net = {n: {"length_mm": round(v["length_mm"], 1), "vias": v["vias"], "layers": sorted(v["layers"])} for n, v in per.items()}
        summary = {"nets": total, "routed": total - len(failed), "failed": failed, "tracks": len(segs), "vias": len(vias),
                   "preset": self.preset, "left_for_hand": sorted(self.left_for_hand), "off_layer_plan": sorted(self.off_plan),
                   "length_mm": round(length, 1), "seconds": round(time.time() - t0, 1), "escapes": n_esc,
                   "stitching_vias": n_stitch, "neck_areas": [ref for ref, _ in self.necks],
                   "coupled_pairs": self._coupled_pairs(),
                   "straightened": getattr(self, "straightened", 0), "left_as_routed": getattr(self, "refine_left", 0),
                   "tidied": getattr(self, "tidied", 0)}
        if Rt.halted:                                   # out of time, or stopped: the nets it never finished say so
            summary["halted"] = Rt.halted
            summary["limit_min"] = round(getattr(self, "limit_s", 0) / 60, 1)
            why = "the time limit came first" if Rt.halted == "time" else "the route was stopped"
            for n in failed:
                if n in Rt.halted_nets:
                    failed[n] = f"{str(failed[n]).split(' (')[0]} ({why})"
        if getattr(self, "contested", None):            # a negotiation's bottlenecks (dense boards)
            summary["contested"] = self.contested
        P = getattr(self, "route_plan", None)
        if P is not None:                               # the route plan: its tiles, and where it asked more than fits
            summary["plan"] = {"nets": len(P.paths), "tiles": [P.nx, P.ny], "tile_mm": round(P.tile, 2),
                               "over_room": round(P.excess, 1), "seconds": P.seconds, "hotspots": P.over[:8]}
        if getattr(self, "bus_report", None):
            summary["buses"] = self.bus_report
        if getattr(self, "outline_note", None):
            summary["outline"] = self.outline_note
        return summary, segs, vias

    def _coupled_pairs(self):
        """[(a, b, coupling)] once per pair: the coupling of the half routed beside the other."""
        out, seen = [], set()
        for a, b in sorted(getattr(self, "coupled", {}).items()):
            k = frozenset((a, b))
            if k in seen or not any(r["net"] == a for r in self.Rt.routes) or not any(r["net"] == b for r in self.Rt.routes):
                continue
            seen.add(k)
            out.append((a, b, round(self.coupling(a, b), 2)))
        return out

    def second_chance(self, by_net, pairs, failed, done, total, max_rips):
        """Nets that lost the negotiation (two nets taking turns to rip each other up until one ran out of
        tries) get one more round on the board as it stands: a renewed rip budget, and contested copper
        weighed three times as much, so the loser's rivals look for another way. Kept only if more nets
        end up routed; otherwise the board goes back to how it was."""
        Rt = self.Rt
        lost = sorted(n for n in failed if "no path even on the fixed copper" not in str(failed[n]))
        if not lost:                                    # walled in by pads and keepouts: rip-up cannot help
            return done
        saved = (list(Rt.routes), dict(failed), dict(self.coupled), Rt.hist.copy(), Rt.use_hist, done)
        Rt.rip(lost)                                    # their partial copper
        Rt.rebuild()
        for n in lost:
            failed.pop(n, None)
        self.hist_amount = 3 * HIST_AMOUNT
        try:
            done = self._negotiate(list(lost), by_net, pairs, {}, failed, done, total, max_rips)
        finally:
            self.hist_amount = HIST_AMOUNT
        if len(failed) < len(saved[1]):
            self.log(f"  second chance: {len(saved[1]) - len(failed)} of {len(saved[1])} failed nets routed")
            return done
        Rt.routes, Rt.hist, Rt.use_hist = saved[0], saved[3], saved[4]
        Rt.rebuild()
        failed.clear()
        failed.update(saved[1])
        self.coupled = saved[2]
        for n in lost:                                  # the live view shows the board as it was
            recs = [r for r in Rt.routes if r["net"] == n and not r.get("fixed")]
            self._emit("failed", n, {"segments": [sg for r in recs for sg in r["segments"]],
                                     "vias": [v for r in recs for v in r["vias"]]}, where=failed[n], done=saved[5], total=total)
        return saved[5]

    def clear_ways(self, by_net, pairs, failed, done, total):
        """Nets still open: the copper round the pad where one of them is stuck is taken up (its neighbours' tracks, the
        plane pads' stubs) and laid again with that net first and the others in another order each time, a wider area
        with each try. Kept when fewer nets are left open, or as many with less copper; else put back as it was."""
        Rt = self.Rt
        rnd, avoid_k = random.Random(1), Rt.avoid_k
        t_end = min(Rt.deadline or float("inf"), time.time() + CLEAR_SHARE * getattr(self, "limit_s", 600.0))
        at = lambda n: tuple(float(v) for v in re.findall(r"-?[\d.]+", str(failed[n]))[:2])
        tries, first = {}, len(failed)
        said, self.log, self.on_progress, show = self.log, (lambda *a, **k: None), (lambda ev: None), self.on_progress
        try:
            while failed and time.time() < t_end:
                open_ = [n for n in failed if tries.get(n, 0) < CLEAR_TRIES and n in by_net and len(at(n)) == 2]
                if not open_:
                    break
                net = min(open_, key=lambda n: (tries.get(n, 0), n))
                k = tries[net] = tries.get(net, 0) + 1
                c, r = at(net), 2.5 + 1.0 * k
                near, stubs = {}, []
                for rec in Rt.routes:
                    if rec.get("fixed"):
                        continue
                    d = min([geom.seg_point_dist(c, a, b) - w / 2 for _, a, b, w in rec["segments"]]
                            + [geom.dist(v[0], c) for v in rec["vias"]] or [1e9])
                    if d > r:
                        continue
                    if rec["net"] in by_net:
                        near[rec["net"]] = min(d, near.get(rec["net"], 1e9))
                    elif rec["net"] in self.planes:
                        stubs.append(rec)
                area = sorted(near, key=near.get)[:4 + 3 * k]
                area += [pairs[n] for n in area if pairs.get(n) in by_net and pairs[n] not in area]
                area += [n for n in failed if n not in area and n in by_net and len(at(n)) == 2 and geom.dist(at(n), c) <= 2 * r]
                area = [n for n in area if n != net]
                hist, use = Rt.hist.copy(), Rt.use_hist
                saved = (list(Rt.routes), dict(failed), dict(self.coupled), done, {n: getattr(j, "narrow", False) for n, j in by_net.items()})
                cost0 = self._cost([x for x in Rt.routes if not x.get("fixed")])
                Rt.rip([net] + area)
                gone = {id(x) for x in stubs}
                Rt.routes = [x for x in Rt.routes if id(x) not in gone]
                Rt.rebuild()
                done -= sum(n not in failed for n in area)
                for n in [net] + area:
                    failed.pop(n, None)
                    by_net[n].narrow = False
                if k % 2:                                    # the short ones first, then any order
                    area.sort(key=lambda n: (n not in saved[1], len(by_net[n].pads), near.get(n, 0.0)))
                else:
                    rnd.shuffle(area)
                self.t_start, self.budget_s, self.said_budget = time.time(), CLEAR_TRY_S, False
                self.work0, self.work_budget = getattr(Rt, "work", 0), CLEAR_TRY_S * WORK_RATE
                Rt.hurry, Rt.max_expand = False, getattr(self, "max_expand0", Rt.max_expand)
                self.B.loose, Rt.avoid_k = k > 2, R.AVOID_FULL if k > 1 else Rt.avoid_k
                done = self._negotiate([net], by_net, pairs, {}, failed, done, total, 1)      # first: it takes the way it wants
                lost = self._stubs_again(stubs)
                done = self._negotiate(area, by_net, pairs, {}, failed, done, total, 2)
                cost = self._cost([x for x in Rt.routes if not x.get("fixed")])
                if len(failed) + lost < len(saved[1]) or (len(failed) + lost == len(saved[1]) and cost < cost0 - 1):
                    was = {id(x) for x in saved[0]}
                    new = [x for x in Rt.routes if id(x) not in was]
                    self.on_progress = show
                    for n in sorted({x["net"] for x in saved[0] if not x.get("fixed")} & ({x["net"] for x in new} | set(failed))):
                        self._emit("ripped", n, by=net)
                    for n in sorted({x["net"] for x in new}):
                        recs = [x for x in Rt.routes if x["net"] == n and not x.get("fixed")]
                        self._emit("failed" if n in failed else "routed", n, {"segments": [sg for x in recs for sg in x["segments"]],
                                   "vias": [v for x in recs for v in x["vias"]]}, done=done, total=total, **({"where": failed[n]} if n in failed else {}))
                    self.on_progress = lambda ev: None
                    continue
                Rt.routes, Rt.hist, Rt.use_hist = saved[0], hist, use
                Rt.rebuild()
                failed.clear()
                failed.update(saved[1])
                self.coupled, done = saved[2], saved[3]
                for n, v in saved[4].items():
                    by_net[n].narrow = v
        finally:
            self.log, self.on_progress = said, show
            self.B.loose, Rt.avoid_k = False, avoid_k
        if len(failed) < first:
            self.log(f"  {first - len(failed)} of {first} open nets routed by laying the tracks round them again")
        return done

    def _stubs_again(self, recs):
        """Plane pads whose stub was taken up: another one, now that the net it was in the way of is laid. How many got none."""
        lost = 0
        for rec in recs:
            ends = [q for _, a, b, _ in rec["segments"] for q in (a, b)]
            p = next((p for p in self.dump["pads"] if p["net"] == rec["net"] and p["drill"] == 0
                      and any(geom.dist(p["pos"], q) <= max(p.get("size") or (0.5, 0.5)) for q in ends)), None)
            if p is None:
                continue
            layer = next((l for l in p["layers"] if l in self.B.layers), None)
            if layer and not self._escape(p, layer, 1.6):
                lost += 1
        return lost

    # ------------------------------------------------------------------ v2: a second look
    def _cost(self, recs):
        length = sum(geom.dist(a, b) for r in recs for (_, a, b, _) in r["segments"])
        return length + sum(len(r["vias"]) for r in recs) * self.Rt.via_cost / 100.0      # a via as its mm of track

    def pairs(self, jobs):
        """{net: partner} for interface pairs (USB, MIPI, HDMI, Ethernet ...) among the jobs."""
        from ..checks.signal import find_pairs, pair_kind
        out = {}
        for a, b in find_pairs([j.net for j in jobs]):
            if pair_kind(a):
                out[a], out[b] = b, a
        return out

    def sketch_cost(self):
        """A cost field keeping a route to the user's sketch: free within SKETCH_W of it (on its layer, if it names
        one), SKETCH_K a cell elsewhere -- the search still goes round what is in the way."""
        if getattr(self, "_sketch_cc", None) is not None:
            return self._sketch_cc
        B = self.B
        cc = np.full(len(B.layers) * B.N, SKETCH_K, dtype=np.float32)
        for line in self.sketch:
            pts = line.get("p") or []
            ls = [B.layers.index(line["layer"])] if line.get("layer") in B.layers else list(range(len(B.layers)))
            for a, b in zip(pts, pts[1:]):
                j0, i0 = B.cell(min(a[0], b[0]) - SKETCH_W, min(a[1], b[1]) - SKETCH_W)
                j1, i1 = B.cell(max(a[0], b[0]) + SKETCH_W, max(a[1], b[1]) + SKETCH_W)
                j0, i0, j1, i1 = max(0, j0), max(0, i0), min(B.ny - 1, j1), min(B.nx - 1, i1)
                if j1 < j0 or i1 < i0:
                    continue
                X, Y = B.GX[j0:j1 + 1, i0:i1 + 1], B.GY[j0:j1 + 1, i0:i1 + 1]
                jj, ii = np.nonzero(R._seg_dist(X, Y, a[0], a[1], b[0], b[1]) <= SKETCH_W)
                for l in ls:
                    cc[l * B.N + (jj + j0) * B.nx + (ii + i0)] = 0.0
        self._sketch_cc = cc
        return cc

    def layers_of(self, net):
        """On a board with more than two routing layers, the layers a routed net's tracks are on (a pair's second
        half keeps to them: one reference plane, one impedance), else None (any layer)."""
        if len(self.B.layers) <= 2:
            return None
        ls = {sg[0] for r in self.Rt.routes if r["net"] == net for sg in r["segments"]}
        return ls or None

    def corridor(self, net, mate, prof, pitch=None):
        """A cost field for the second half of a pair: free in a band at the pair's pitch beside the first
        half's route, PAIR_K a cell everywhere else, so the two run side by side. pitch: (centre to centre, the band's
        width beyond it) for a bus's next track beside the last, instead of the pair's."""
        B, Rt = self.B, self.Rt
        recs = [[sg for sg in r["segments"] if sg[0] in B.layers] for r in Rt.routes if r["net"] == mate]
        recs = [r for r in recs if r]
        if not recs:
            return None
        pitch, tol = pitch or self.pair_pitch(net, mate, prof)
        cc = np.full(len(B.layers) * B.N, PAIR_K, dtype=np.float32)
        mine = [tuple(p["pos"]) for p in self.by_pads.get(net, [])]
        cross = lambda a, b, x, y: (b[0] - a[0]) * (y - a[1]) - (b[1] - a[1]) * (x - a[0])
        for segs in recs:
            # one side of the partner for the whole of its route: the side this half's pads are on, each
            # judged against the partner's track nearest to it (both sides when the ends disagree: the
            # pair has to cross once)
            vote = 0.0
            for q in mine:
                _, a, b, _ = min(segs, key=lambda sg: geom.seg_point_dist(q, sg[1], sg[2]))
                if geom.dist(a, b) > 1e-6:
                    vote += np.sign(cross(a, b, *q)) / (1.0 + geom.seg_point_dist(q, a, b))
            s0 = float(np.sign(vote)) if abs(vote) > 0.05 else 0.0
            for lname, a, b, _ in segs:
                l = B.layers.index(lname)
                pad = pitch + tol + 0.3
                j0, i0 = B.cell(min(a[0], b[0]) - pad, min(a[1], b[1]) - pad)
                j1, i1 = B.cell(max(a[0], b[0]) + pad, max(a[1], b[1]) + pad)
                j0, i0, j1, i1 = max(0, j0), max(0, i0), min(B.ny - 1, j1), min(B.nx - 1, i1)
                X, Y = B.GX[j0:j1 + 1, i0:i1 + 1], B.GY[j0:j1 + 1, i0:i1 + 1]
                d = R._seg_dist(X, Y, a[0], a[1], b[0], b[1])
                band = (d >= pitch - R.RES * 0.5) & (d <= pitch + tol)
                if s0 and geom.dist(a, b) > 1.0:
                    band &= np.sign(cross(a, b, X, Y)) == s0
                jj, ii = np.nonzero(band)
                cc[l * B.N + (jj + j0) * B.nx + (ii + i0)] = 0.0
        return cc

    # ------------------------------------------------------------------ buses: tracks side by side, as drawn by hand
    def buses(self, by_net, nets):
        """[[net, ...]]: three or more two-ended nets of one class between the same two parts, in their order across the
        bus (a broken-out ball counts at its escape's end). Where the order at one end does not match the other's, the
        longest run that does is the bus; the rest route on their own."""
        groups = collections.defaultdict(list)
        for n in nets:
            job = by_net.get(n)
            if job is None or len(job.pads) != 2:
                continue
            a, b = job.pads
            if a["ref"] == b["ref"]:
                continue
            groups[(tuple(sorted((a["ref"], b["ref"]))), job.prof)].append(n)
        out = []
        for (refs, prof), ns in groups.items():
            if len(ns) < BUS_MIN:
                continue
            ends = {}
            for n in ns:
                pa = next(p for p in by_net[n].pads if p["ref"] == refs[0])
                pb = next(p for p in by_net[n].pads if p["ref"] == refs[1])
                ea = next((tuple(e["at"]) for e in self.ports.get(n, []) if e.get("pad") == pa["num"] and e.get("at")),
                          tuple(pa["pos"]))
                eb = next((tuple(e["at"]) for e in self.ports.get(n, []) if e.get("pad") == pb["num"] and e.get("at")),
                          tuple(pb["pos"]))
                ends[n] = (ea, eb)
            ca = [sum(ends[n][0][k] for n in ns) / len(ns) for k in (0, 1)]
            cb = [sum(ends[n][1][k] for n in ns) / len(ns) for k in (0, 1)]
            dx, dy = cb[0] - ca[0], cb[1] - ca[1]
            L = math.hypot(dx, dy)
            if L < BUS_MIN_MM:                          # the two parts side by side: nothing to run together
                continue
            px, py = -dy / L, dx / L
            at_a = sorted(ns, key=lambda n: (ends[n][0][0] - ca[0]) * px + (ends[n][0][1] - ca[1]) * py)
            pos_b = {n: (ends[n][1][0] - cb[0]) * px + (ends[n][1][1] - cb[1]) * py for n in ns}
            run = _longest_rising([pos_b[n] for n in at_a])          # the same order at both ends
            bus = [at_a[i] for i in run]
            if len(bus) >= BUS_MIN:
                out.append(bus)
        return out

    def route_bus(self, bus, by_net, within_of=None):
        """Route a bus from its middle outwards, each track in a band at the class's pitch beside the one routed before it
        on the same side (the side its pads are on); a track that does not fit there routes on its own. Returns the
        nets routed."""
        Rt = self.Rt
        mid = len(bus) // 2
        order = [bus[mid]]
        for k in range(1, len(bus)):
            for i in (mid - k, mid + k):
                if 0 <= i < len(bus):
                    order.append(bus[i])
        routed = []
        for n in order:
            i = bus.index(n)
            nb = bus[i + 1] if i < mid else bus[i - 1] if i > mid else None
            job = by_net[n]
            win = within_of(n) if within_of else None
            cc = None
            if nb in routed:
                cc = self.corridor(n, nb, job.prof, pitch=self.bus_pitch(n, nb, job.prof))
            fail = self.route_job(job, cell_cost=cc, layers=self.layers_of(nb) if cc is not None else None, within=win)
            if fail is not None and cc is not None:     # no room beside it: on its own
                Rt.rip([n])
                Rt.rebuild()
                fail = self.route_job(job, within=win)
            if fail is not None and win is not None:
                Rt.rip([n])
                Rt.rebuild()
                fail = self.route_job(job)
            if fail is None:
                routed.append(n)
            else:
                Rt.rip([n])
                Rt.rebuild()
        return routed

    def bus_pitch(self, net, nb, prof):
        """A bus's tracks: centre to centre, the two half widths and the clearance (plus a cell), and the band beyond."""
        B = self.B
        w = B.profiles[prof].w
        wn = B.profiles[self.net_class.get(nb, "Default")].w if self.net_class.get(nb) in B.profiles else w
        return w / 2 + wn / 2 + B.clearance(self.net_class.get(net, "Default"), prof) + R.RES, 2 * R.RES

    def pair_pitch(self, net, mate, prof):
        """Centre-to-centre distance of the pair's two tracks: the class's pair gap, or the closest the
        clearance allows when that is wider (the router keeps every net at its clearance); and the band's
        width beyond it (three grid cells)."""
        B = self.B
        c = self.pro.cls(self.net_class.get(net, "Default"))
        w = B.profiles[prof].w
        wm = B.profiles[self.net_class.get(mate, "Default")].w if self.net_class.get(mate) in B.profiles else w
        gap = max(float(c.get("diff_pair_gap") or 0.0), B.profiles[prof].cl)
        return w / 2 + wm / 2 + gap + R.RES, 3 * R.RES

    def coupling(self, net, mate):
        """How much of `net`'s track runs beside its partner at the pair's pitch (0..1)."""
        Rt = self.Rt
        mine = [sg for r in Rt.routes if r["net"] == net for sg in r["segments"]]
        theirs = [sg for r in Rt.routes if r["net"] == mate for sg in r["segments"]]
        if not mine or not theirs:
            return 0.0
        pitch, tol = self.pair_pitch(net, mate, self.net_class.get(net, "Default"))
        tol += R.RES
        near = total = 0.0
        for l, a, b, _ in mine:
            L = geom.dist(a, b)
            n = max(1, int(L / 0.2))
            for k in range(n):
                t = (k + 0.5) / n
                q = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
                dmin = min((geom.seg_point_dist(q, x, y) for l2, x, y, _ in theirs if l2 == l), default=9e9)
                total += L / n
                if abs(dmin - pitch) <= tol:
                    near += L / n
        return near / total if total else 0.0

    def recouple(self, failed, budget=30.0):
        """Pairs whose halves ended up apart (one was moved for another net, or found no room beside its partner at the
        time): each half laid again beside the other, then both from scratch, with everything else in place. Kept when
        more of the pair runs side by side and it takes no more vias than before (one more for a pair that was far apart)."""
        by_net, pairs = getattr(self, "pair_jobs", ({}, {}))
        Rt, t_end, seen, n = self.Rt, time.time() + budget, set(), 0
        nv = lambda a, b: sum(len(r["vias"]) for r in Rt.routes if r["net"] in (a, b) and not r.get("fixed"))
        for a, b in sorted(pairs.items()):
            k = frozenset((a, b))
            if k in seen or a not in by_net or b not in by_net or a in failed or b in failed or time.time() > t_end:
                continue
            seen.add(k)
            c0, want = min(self.coupling(a, b), self.coupling(b, a)), COUPLED
            if drurules.has_widest_gap(self.dru, self.net_class.get(a, "Default")):      # the board's own rule: apart only at its ends
                L = sum(geom.dist(s[1], s[2]) for r in Rt.routes if r["net"] == a for s in r["segments"])
                want = max(COUPLED, 1 - APART_MM / max(L, 1e-6))
            if c0 >= want:
                continue
            start, v0, best = list(Rt.routes), nv(a, b), None
            for first, second, both in ((a, b, False), (b, a, False), (a, b, True), (b, a, True)):
                Rt.routes = list(start)
                Rt.rip([first, second] if both else [second])
                Rt.rebuild()
                if both and self.route_job(by_net[first]) is not None:
                    continue
                cc = self.corridor(second, first, by_net[second].prof)
                if cc is None or self.route_job(by_net[second], cell_cost=cc, layers=self.layers_of(first)) is not None:
                    continue
                c = min(self.coupling(a, b), self.coupling(b, a))
                if c > (best[0] if best else c0 + min(0.05, (1 - c0) / 3)) and nv(a, b) <= v0 + (1 if c0 < 0.4 else 0):
                    best = (c, list(Rt.routes), first, second)
            if (best[0] if best else c0) < want:             # no room for the two side by side: the tracks in the way move over
                for first, second in ((a, b), (b, a)):
                    Rt.routes = list(start)
                    Rt.rebuild()
                    if self._room_for_pair(first, second, by_net, pairs):
                        c = min(self.coupling(a, b), self.coupling(b, a))
                        if c > max(COUPLED - 0.1, best[0] if best else c0 + min(0.05, (1 - c0) / 3)) and nv(a, b) <= v0 + 2:
                            best = (c, list(Rt.routes), first, second)
                            break
            Rt.routes = best[1] if best else start
            Rt.rebuild()
            if best:
                n += 1
                self.coupled.pop(best[2], None)
                self.coupled[best[3]] = best[2]
                for net in (a, b):
                    recs = [r for r in Rt.routes if r["net"] == net and not r.get("fixed")]
                    self._emit("straightened", net, {"segments": [s for r in recs for s in r["segments"]], "vias": [v for r in recs for v in r["vias"]]})
        return n

    def spare_pours(self, budget=30.0):
        """Tracks that cut another net's small pour (a supply's copper round its capacitors) laid again round it, now that
        everything has its place: on a full board they go straight on while room is what is missing. The longest cuts first;
        kept when the way round costs less than the cut (CUT_MM of track for each mm inside)."""
        Rt, by_net = self.Rt, {j.net: j for j in self.jobs()}
        if Rt.avoid is None:
            return 0
        N, t_end, moved, k0 = self.B.N, time.time() + budget, 0, Rt.avoid_k
        fixed = set(self.failed) | set(getattr(self, "coupled", {})) | set(getattr(self, "coupled", {}).values()) \
            | getattr(self, "bus_nets", set()) | set(self.ports)
        fixed |= {n for pair in getattr(self, "pair_jobs", ({}, {}))[1].items() for n in pair}

        def inside(net, recs):
            code = self.B.code(net)
            cells = set(Rt.cells_of([sg for r in recs for sg in r["segments"]]))
            return R.RES * sum(1 for l, c in cells if Rt.avoid[l * N + c] not in (-1, code))
        mine = collections.defaultdict(list)
        for r in Rt.routes:
            if not r.get("fixed") and r["net"] in by_net and r["net"] not in fixed:
                mine[r["net"]].append(r)
        cut = {n: inside(n, recs) for n, recs in mine.items()}
        try:
            for net in sorted((n for n in cut if cut[n] > 0.5), key=lambda n: (-cut[n], n)):
                if time.time() > t_end or Rt._halt():
                    break
                old, best = mine[net], None
                c0 = self._cost(old) + CUT_MM * cut[net]
                for Rt.avoid_k in (R.AVOID_K, 4 * R.AVOID_K):
                    Rt.rip([net])
                    Rt.rebuild()
                    n0 = len(Rt.routes)
                    fail = self.route_job(by_net[net])
                    new = [r for r in Rt.routes[n0:] if r["net"] == net]
                    c = self._cost(new) + CUT_MM * inside(net, new)
                    if fail is None and new and c < (best[0] if best else c0) - 0.5:
                        best = (c, new)
                Rt.rip([net])
                Rt.routes += best[1] if best else old
                Rt.rebuild()
                moved += bool(best)
        finally:
            Rt.avoid_k = k0
        return moved

    def _room_for_pair(self, first, second, by_net, pairs):
        """Both halves of a pair laid again, `second` beside `first`, and the nets that stand where it wants to go moved out of
        its way and laid again round it: all of it or nothing (the caller puts the routes back). One at a time those nets
        were there first; a person gives the pair its channel and moves them."""
        Rt = self.Rt
        Rt.rip([first, second])
        Rt.rebuild()
        if self.route_job(by_net[first]) is not None:
            return False
        job = by_net[second]
        cc = self.corridor(second, first, job.prof)
        isl = islands(self.B, Rt, second, job.pads, self.dump, ports=self.ports.get(second), prof=job.prof)
        if cc is None or len(isl) < 2:
            return False
        who, tree = set(), list(isl[0][0])
        for g in isl[1:]:
            who |= Rt.blockers(second, job.prof, tree, g[0], penalty=15.0, cell_cost=cc, layers=self.layers_of(first)) or set()
            tree += g[0]
        who -= {second}
        fixed = set(pairs) | getattr(self, "bus_nets", set()) | set(self.ports)
        if not who or len(who) > 6 or any(w not in by_net or w in fixed for w in who):
            return False
        Rt.rip(sorted(who))
        Rt.rebuild()
        if self.route_job(job, cell_cost=cc, layers=self.layers_of(first)) is not None:
            return False
        return all(self.route_job(by_net[w]) is None for w in sorted(who, key=lambda w: by_net[w].key))

    def _cl_of(self, net):
        """The clearance the net's copper keeps from other nets' (its class's, and the board's rule for the class)."""
        c = self.net_class.get(net, "Default")
        return max(self.B.class_cl.get(c, 0.15), (getattr(self.B, "class_cl_other", None) or {}).get(c, 0.0))

    def copper(self):
        """All the copper there is now -- the board's and what this route has laid -- to measure against exactly
        (pairs.Copper), where the raster is right to a tenth of a millimetre."""
        from . import pairs as pairlib
        B, C, ccl = self.B, pairlib.Copper(), self._cl_of
        for t in self.dump["tracks"]:
            C.add(t["layer"], "seg", (tuple(t["a"]), tuple(t["b"])), t["w"] / 2, t["net"], ccl(t["net"]))
        for v in self.dump["vias"]:
            for l in v.get("layers") or B.layers:
                C.add(l, "dot", tuple(v["pos"]), v["d"] / 2, v["net"], ccl(v["net"]))
        for p in self.dump["pads"]:
            for l, pl in p["shape"].items():
                for poly in pl:
                    C.add(l, "poly", [tuple(q) for q in poly["outline"]], 0.0, p["net"] or f"__nc_{p['ref']}_{p['num']}",
                          max(ccl(p["net"]), float(p.get("clearance") or 0.0)))
        for r in self.Rt.routes:
            if r.get("fixed"):
                continue
            for l, a, b, w in r["segments"]:
                C.add(l, "seg", (tuple(a), tuple(b)), w / 2, r["net"], ccl(r["net"]))
            for q, d, _ in r["vias"]:
                for l in B.layers:
                    C.add(l, "dot", tuple(q), d / 2, r["net"], ccl(r["net"]))
        return C

    def slim(self):
        """A last look at the wide tracks with a ruler: where one comes nearer to something than its clearance -- its round end
        beside a fine-pitch pad, mostly -- that bit keeps the narrow width. Returns how many nets it changed."""
        B, Rt, C = self.B, self.Rt, None
        pairs = set(getattr(self, "coupled", {})) | set(getattr(self, "coupled", {}).values()) | set(getattr(self, "pair_jobs", ({}, {}))[1] or {})
        nets = set()
        for r in Rt.routes:
            pr = B.profiles.get(r["profile"])
            nw = B.profiles[pr.neck].w if pr is not None and pr.neck in B.profiles else None
            if r.get("fixed") or nw is None or r["net"] in pairs or not any(w > nw + 1e-6 for *_, w in r["segments"]):
                continue
            C = C or self.copper()
            cl, out = self._cl_of(r["net"]), []
            for l, a, b, w in r["segments"]:
                if w <= nw + 1e-6 or C.clear(l, a, b, w / 2, r["net"], cl):
                    out.append((l, a, b, w))
                    continue
                n = max(1, math.ceil(geom.dist(a, b) / 0.1 - 1e-9))
                at = lambda k: a if k <= 0 else b if k >= n else (round(a[0] + (b[0] - a[0]) * k / n, 4), round(a[1] + (b[1] - a[1]) * k / n, 4))
                good = [C.clear(l, at(k), at(k + 1), w / 2, r["net"], cl) for k in range(n)]
                k = 0
                while k < n:
                    m = k
                    while m < n and good[m] == good[k]:
                        m += 1
                    out.append((l, at(k), at(m), w if good[k] else nw))
                    k = m
                nets.add(r["net"])
            r["segments"] = out
        if nets:
            Rt.rebuild()
        return len(nets)

    def pull_pairs(self, failed):
        """Each pair at the gap its class asks for: the grid leaves the halves a clearance and up to a few cells apart, which
        is not the impedance the class was worked out for (route/pairs.py). Returns {(net moved, its partner): mm}."""
        from . import drurules, pairs as pairlib
        B, Rt, out = self.B, self.Rt, {}
        _, pairs = getattr(self, "pair_jobs", ({}, {}))
        todo = {frozenset((a, b)) for a, b in pairs.items() if a not in failed and b not in failed}
        if not todo:
            return out
        try:
            least = float(self.pro.rule("min_clearance", 0.0) or 0.0)
        except Exception:
            least = 0.0
        cls, ccl, copper = lambda n: self.net_class.get(n, "Default"), self._cl_of, self.copper

        C = copper()
        for k in sorted(todo, key=sorted):
            a, b = sorted(k, key=lambda n: (n not in self.coupled, n))         # the half laid beside the other moves first
            gap = drurules.pair_gap(self.dru, cls(a), self.pro.cls(cls(a)).get("diff_pair_gap"))
            if not gap:
                continue
            gap = max(gap, least)
            worth = pairlib.STRICT if drurules.has_widest_gap(self.dru, cls(a)) else pairlib.WORTH
            total = 0.0
            for net, mate in ((a, b), (b, a)):
                mine = [r for r in Rt.routes if r["net"] == net and not r.get("fixed")]
                theirs = [tuple(sg) for r in Rt.routes if r["net"] == mate for sg in r["segments"]]
                if len(mine) == 0 or not theirs:
                    continue
                points = [(None, tuple(q), 0.0) for r in Rt.routes if r["net"] == net for q, _, _ in r["vias"]]
                points += [(l, tuple(p["pos"]), 0.5 * max(max(q[i] for q in o) - min(q[i] for q in o) for i in (0, 1)))
                           for p in self.by_pads.get(net, []) for l, pl in p["shape"].items() for poly in pl for o in [poly["outline"]]]
                segs = [tuple(sg) for r in mine for sg in r["segments"]]
                new, mm = pairlib.pull_together(segs, theirs, gap, C, net, mate, ccl(net), points, worth)
                if not mm:
                    continue
                one = {**mine[0], "segments": new, "vias": [v for r in mine for v in r["vias"]]}       # its copper as one record
                Rt.routes = [r for r in Rt.routes if not any(r is m for m in mine)] + [one]
                total += mm
                C = copper()
                self._emit("straightened", net, {"segments": one["segments"], "vias": one["vias"]})
            if total:
                out[(a, b)] = round(total, 1)
        if out:
            Rt.rebuild()
        return out

    def refine(self, budget=None, work=None):
        """A second look at the nets a reviewer would query, each rerouted with everything else in place
        and kept only when it costs less (length, and a via as 10 mm of track): a net with vias is tried
        on one layer first, then as before; a net that wanders (over 1.4x its shortest length) again.
        The worst go first; work (search cells) stops the pass, leaving the rest as they were, and budget (seconds) at the
        latest."""
        Rt = self.Rt
        t_end = time.time() + budget if budget else None
        w_end = getattr(Rt, "work", 0) + work if work else None
        by_net = {j.net: j for j in self.jobs()}
        pads = collections.defaultdict(list)
        for p in self.dump["pads"]:
            if p["net"]:
                pads[p["net"]].append(tuple(p["pos"]))
        from ..checks.layout_quality import _mst
        cur = {}
        for r in Rt.routes:
            if not r.get("fixed") and r["net"] in by_net:
                cur.setdefault(r["net"], []).append(r)
        todo = []
        mates = getattr(self, "_pair_mates", set())
        for n, recs in cur.items():
            # the half a partner was routed beside may move only along its partner; the partner stays; a bus stays
            if n in self.failed or (n in mates and n not in self.coupled) or n in getattr(self, "bus_nets", ()):
                continue
            vias = sum(len(r["vias"]) for r in recs)
            length = sum(geom.dist(a, b) for r in recs for (_, a, b, _) in r["segments"])
            m = _mst(pads[n]) or 1.0
            if vias or length / m > 1.4:
                todo.append((-(vias * 10 + length / m), n))
        better = 0
        self.refine_left = 0
        for i, (_, net) in enumerate(sorted(todo)):
            if (t_end and time.time() > t_end) or (w_end and getattr(Rt, "work", 0) > w_end):
                self.refine_left = len(todo) - i
                break
            old = [r for r in Rt.routes if r["net"] == net and not r.get("fixed")]
            c0 = self._cost(old)
            mate = self.coupled.get(net)
            cc = self.corridor(net, mate, by_net[net].prof) if mate else None
            k0 = self.coupling(net, mate) if mate else None
            best = None
            for vias_ok in ((False, True) if any(r["vias"] for r in old) else (True,)):
                Rt.rip([net])
                Rt.rebuild()
                n0 = len(Rt.routes)
                fail = self.route_job(by_net[net], allow_vias=vias_ok, cell_cost=cc,
                                      layers=self.layers_of(mate) if cc is not None else None)
                new = [r for r in Rt.routes[n0:] if r["net"] == net]
                ok = fail is None and new and self._cost(new) < (best[0] if best else c0) - 0.5
                if ok and mate:                         # still beside its partner
                    ok = self.coupling(net, mate) >= k0 - 0.05
                if ok:
                    best = (self._cost(new), new)
                Rt.rip([net])
            Rt.routes += best[1] if best else old
            Rt.rebuild()
            if best:
                better += 1
        return better

    def tidy(self, budget=None, work=None):
        """A person's last pass over a routed board: each net drawn again inside a band round where it runs now, with
        corners priced TIDY_K times higher, and kept when it has fewer corners, no more vias and is no longer (3 % and
        0.2 mm of slack). Doglegs and sidesteps the grid left go; a corner that is needed stays. Pairs are left as they
        are (each half runs beside the other). Returns how many nets got straighter."""
        Rt, B = self.Rt, self.B
        t_end = time.time() + budget if budget else None
        w_end = getattr(Rt, "work", 0) + work if work else None
        by_net = {j.net: j for j in self.jobs()}
        cur = collections.defaultdict(list)
        for r in Rt.routes:
            if not r.get("fixed") and r["net"] in by_net:
                cur[r["net"]].append(r)
        mates = set(getattr(self, "coupled", {})) | set(getattr(self, "coupled", {}).values())
        mates |= getattr(self, "bus_nets", set())        # a bus stays side by side
        todo = [n for n, recs in cur.items() if n not in self.failed and n not in mates and _bends(recs) > 0]
        todo.sort(key=lambda n: -_bends(cur[n]))
        better, b45, b90 = 0, Rt.bend45, Rt.bend90
        self.tidy_left = 0
        for k, net in enumerate(todo):
            if (t_end and time.time() > t_end) or (w_end and getattr(Rt, "work", 0) > w_end):
                self.tidy_left = len(todo) - k
                break
            old = [r for r in Rt.routes if r["net"] == net and not r.get("fixed")]
            band = self._band(net, old, by_net[net])
            Rt.rip([net])
            Rt.rebuild()
            n0 = len(Rt.routes)
            Rt.bend45, Rt.bend90 = b45 * TIDY_K, b90 * TIDY_K
            try:
                fail = self.route_job(by_net[net], within=band)
            finally:
                Rt.bend45, Rt.bend90 = b45, b90
            new = [r for r in Rt.routes[n0:] if r["net"] == net]
            L0 = sum(geom.dist(a, b) for r in old for (_, a, b, _) in r["segments"])
            L1 = sum(geom.dist(a, b) for r in new for (_, a, b, _) in r["segments"])
            if fail is None and new and _bends(new) < _bends(old) and sum(len(r["vias"]) for r in new) <= \
                    sum(len(r["vias"]) for r in old) and L1 <= 1.03 * L0 + 0.2:
                better += 1
                continue
            Rt.rip([net])
            Rt.routes += old
            Rt.rebuild()
        return better

    def _band(self, net, recs, job):
        """[layers, N] uint8: the cells within TIDY_BAND of a net's tracks on their layers, round its vias on every layer,
        and its pads' cells."""
        B = self.B
        m = np.zeros((len(B.layers), B.ny, B.nx), dtype=bool)
        r = TIDY_BAND
        for rec in recs:
            for lname, a, b, w in rec["segments"]:
                if lname not in B.layers:
                    continue
                li = B.layers.index(lname)
                j0, i0 = B.cell(min(a[0], b[0]) - r, min(a[1], b[1]) - r)
                j1, i1 = B.cell(max(a[0], b[0]) + r, max(a[1], b[1]) + r)
                j0, i0, j1, i1 = max(0, j0), max(0, i0), min(B.ny - 1, j1), min(B.nx - 1, i1)
                if j1 < j0 or i1 < i0:
                    continue
                d = R._seg_dist(B.GX[j0:j1 + 1, i0:i1 + 1], B.GY[j0:j1 + 1, i0:i1 + 1], a[0], a[1], b[0], b[1])
                m[li, j0:j1 + 1, i0:i1 + 1] |= d <= r
            for pos, dv, dr in rec["vias"]:
                j0, i0 = B.cell(pos[0] - r, pos[1] - r)
                j1, i1 = B.cell(pos[0] + r, pos[1] + r)
                j0, i0, j1, i1 = max(0, j0), max(0, i0), min(B.ny - 1, j1), min(B.nx - 1, i1)
                m[:, j0:j1 + 1, i0:i1 + 1] = True
        out = m.reshape(len(B.layers), B.N)
        for p in job.pads:
            for li, idx in R.pad_cells(B, p, job.prof):
                out[li, idx] = True
        for e in self.ports.get(net, []):
            if e.get("layer") in B.layers and e.get("at"):
                j, i = B.cell(*e["at"])
                out[B.layers.index(e["layer"]), j * B.nx + i] = True
        return out.astype(np.uint8)

    def cleanup(self, rounds=2):
        """Each routed net ripped and routed again with everything else in place, worst detour first; the
        new route is kept when it costs less (length, and a via as 10 mm). Nets routed early did not know
        the later ones, later ones went round the earlier: a second look straightens both."""
        Rt = self.Rt
        by_net = {j.net: j for j in self.jobs()}
        pads = collections.defaultdict(list)
        for p in self.dump["pads"]:
            if p["net"]:
                pads[p["net"]].append(tuple(p["pos"]))
        from ..checks.layout_quality import _mst
        mst = {n: _mst(pads[n]) or 1.0 for n in by_net}
        better = 0
        for _ in range(rounds):
            cur = {}
            for r in Rt.routes:
                if not r.get("fixed") and r["net"] in by_net:
                    cur.setdefault(r["net"], []).append(r)
            order = sorted(cur, key=lambda n: -self._cost(cur[n]) / mst[n])
            # only what could improve: a detour, or a layer change a straight run might not need
            order = [n for n in order if self._cost(cur[n]) / mst[n] > 1.25 or any(r["vias"] for r in cur[n])]
            changed = 0
            for net in order:
                if net in self.failed:
                    continue
                old = [r for r in Rt.routes if r["net"] == net and not r.get("fixed")]
                if not old:
                    continue
                c0 = self._cost(old)
                Rt.rip([net])
                Rt.rebuild()
                n0 = len(Rt.routes)
                fail = self.route_job(by_net[net])
                new = [r for r in Rt.routes[n0:] if r["net"] == net]
                if fail is None and new and self._cost(new) < c0 - 0.5:
                    changed += 1
                    continue
                Rt.rip([net])
                Rt.routes += old
                Rt.rebuild()
            better += changed
            if not changed:
                break
        return better

    def ops(self, segs, vias):
        ops = []
        # the neck areas as the router used them: a missing one is added, one drawn for an older layout (the part
        # moved, a different margin, another stack-up) is redrawn, or DRC would hold the necked tracks to the full clearance.
        # On every copper layer: the planes' fills under the part keep the neck clearance too (a rule matches a zone's
        # fill only on a layer the area is on; at the class clearance the via field walls its own net's vias in)
        have = {z.name: (geom.bbox([q for pl in z.outline for q in pl]), set(z.layers)) for z in self.b.zones
                if z.is_rule_area and z.outline}
        for ref, (x0, y0, x1, y1) in self.necks:
            name = f"TW neck {ref}"
            if name not in have or max(abs(a - b) for a, b in zip(have[name][0], (x0, y0, x1, y1))) > 0.05 \
                    or have[name][1] != set(self.b.copper):
                ops.append({"op": "rule_area", "name": name, "layers": list(self.b.copper),
                            "polygon": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]], "no_tracks": False, "no_vias": False,
                            "no_pour": False, "no_footprints": False})
        if self.clear:
            nets = sorted({n for n in self.b.nets if self._net_ok(n)})
            if self.only is None:        # all of it again: copper left on no net, or on a pad's unconnected-(...) net
                nets += sorted({n for n in self.b.nets if n.startswith("unconnected-")}) + [""]   # (a part moved onto it) goes too
            ops.append({"op": "delete", "nets": nets, "kinds": ["track", "via"]})
        ops.append({"op": "tracks", "items": [{"net": n, "layer": l, "a": [round(a[0], 4), round(a[1], 4)],
                                               "b": [round(b[0], 4), round(b[1], 4)], "w": w} for n, (l, a, b, w) in segs]})
        ops.append({"op": "vias", "items": [{"net": n, "x": round(p[0], 4), "y": round(p[1], 4), "d": d, "drill": dr}
                                            for n, (p, d, dr) in vias]})
        if any(not z.is_rule_area for z in self.b.zones):
            ops.append({"op": "fill"})
        return ops


def route(project=None, nets=None, engine="grid", clear=False, apply=True, on_progress=None, live="auto", log=print, v2=None,
          sketch=None, tune_after=True, budget_s=None, minutes=None, stop=None):
    """Route and (by default) write the copper to the board. Returns {'summary', 'apply'}. v2: pairs routed
    together (the enclosed half first, the other beside it) and a second look at nets with vias or
    detours; the default follows tracewright.json route.v2 (on unless set false). sketch: [{"p": [[x, y], ...],
    "layer"?}], the user's line of where the nets should run (a review flag's route sketch). minutes: the time limit
    (else route.minutes, else by the board's size): the route ends by then with what it has, the nets left open named
    and what would help in summary["advice"]. stop: a threading.Event; once set, the route ends and writes nothing."""
    project = project or env.project()
    if engine == "freerouting":
        from . import freerouting
        return freerouting.route(project, on_progress=on_progress, log=log,
                                 **({"timeout": int(float(minutes) * 60)} if minutes else {}))
    if v2 is None:
        v2 = ((getattr(project, "cfg", None) or {}).get("route") or {}).get("v2", True)
    g = GridRoute(project, nets=nets, clear=clear, on_progress=on_progress, log=log, v2=v2, sketch=sketch).setup()
    g.budget_s, g.minutes, g.stop = budget_s, minutes, stop
    summary, segs, vias = g.run()
    fallback = ((getattr(project, "cfg", None) or {}).get("route") or {}).get("fallback", True)
    left = g.deadline - time.time()
    # settled but for a net or two that have no way at all: the other way has none for them either
    walled = getattr(g, "settled", False) and len(summary["failed"]) <= max(2, 0.03 * summary["nets"])
    if summary.get("failed") and fallback and not sketch and nets is None and not summary.get("halted") and not walled \
            and left >= max(60.0, 0.25 * g.limit_s):
        # nets left open: the same board routed the other way (with the plan, or without it) from the same start, and
        # the better kept -- one way stalls where the other does not
        planned = g._use_plan(g.jobs())
        log(f"  {len(summary['failed'])} nets open: routing again {'without' if planned else 'with'} the route plan")
        alt = GridRoute(project, nets=nets, clear=clear, on_progress=lambda ev: None, log=log, v2=v2, sketch=sketch)
        alt.plan_override = not planned
        alt.setup()
        alt.deadline, alt.limit_s, alt.stop = g.deadline, g.limit_s, stop      # the time left, not a limit of its own
        alt.budget_s = SOFT_SHARE * left
        try:
            s2, segs2, vias2 = alt.run()
        except Exception as e:                           # the other way failing leaves the first as it was
            log(f"  the other way stopped: {type(e).__name__}: {e}")
            s2 = None
        if s2 is not None and (len(s2["failed"]), s2["vias"]) < (len(summary["failed"]), summary["vias"]):
            log(f"  kept the other way: {len(s2['failed'])} nets open instead of {len(summary['failed'])}")
            g, summary, segs, vias = alt, s2, segs2, vias2
            summary["fallback"] = "without the plan" if planned else "with the plan"
            for r in g.Rt.routes:                        # the live view shows the copper kept
                if not r.get("fixed"):
                    g._emit("routed", r["net"], r)
    summary["advice"] = advice(project, g, summary)
    out = {"summary": summary}
    _report(project, g, summary)
    if summary.get("halted") == "stopped":            # stopped by the user: nothing written
        log("  stopped: nothing written to the board")
        return out
    try:                                              # every try counted: the board's, and each net's
        from .. import redesign
        redesign.record(project, summary, nets=nets)
    except Exception:
        pass
    if apply and (segs or vias or clear or summary.get("failed") and v2 and not sketch):      # (nothing laid: room may still be made)
        from ..pcb import client, rules
        if g.necks:
            ncl = getattr(g, 'neck_rule_cl', g.neck_cl)
            from . import drurules
            keep = drurules.lower_areas(getattr(g, "dru", None) or [], ncl)      # the board's own tighter areas win
            rules.ensure_rules(project, dict([rules.neck_rule(ncl, keep)]), replace=True)
            used = {(round(d_, 3), round(dr_, 3)) for _, (p_, d_, dr_) in vias}
            nvia = getattr(g, "neck_via", None)
            neck_board_rules(project, g.neck_w, g.neck_cl,
                             via=nvia if nvia and (round(nvia[0], 3), round(nvia[1], 3)) in used else None)
        out["apply"] = client.apply(project, g.ops(segs, vias), live=live)
        if out["apply"].get("ok") and g.ports:          # escapes laid for nets that were joined another way: off again
            from .. import breakout
            out["summary"]["unused_escapes"] = breakout.prune(project, keep_failed=list(summary.get("failed") or []))
        finish = ((getattr(project, "cfg", None) or {}).get("route") or {}).get("finish", "none")
        if out["apply"].get("ok") and summary.get("failed") and finish == "freerouting":
            # what the grid router left open on a dense board, finished by Freerouting (push and shove, negotiated
            # congestion) with every track and via already there held fixed
            from . import freerouting
            if freerouting.find_jar() and freerouting.java()[0]:
                log(f"  {len(summary['failed'])} nets left: Freerouting finishes them, the rest held fixed")
                fr = freerouting.route(project, keep_routed=True, log=log, on_progress=on_progress)
                out["summary"]["finished_by"] = "freerouting" if fr["summary"].get("ok") else None
                if not fr["summary"].get("ok"):
                    out["summary"]["finish_error"] = fr["summary"].get("error")
                else:
                    from .. import ratsnest
                    open_ = sorted({l[4] for l in ratsnest.ratsnest(Board.load(project.pcb))})
                    out["summary"]["still_open"] = open_
                    log(f"  after Freerouting: {len(open_)} net{'s' if len(open_) != 1 else ''} still open"
                        + (": " + ", ".join(n.rsplit("/", 1)[-1] for n in open_[:12]) if open_ else ""))
        spare = g.deadline - time.time() - 10            # nets left open: the few tracks in their way moved over
        if out["apply"].get("ok") and summary.get("failed") and v2 and not sketch and not summary.get("halted") and spare > 20 \
                and len(summary["failed"]) <= 12:
            from . import room
            try:
                r = room.open_up(project, list(summary["failed"]), minutes=spare / 60.0, live=live, log=log, stop=stop)
                for n in r["done"]:
                    summary["failed"].pop(n, None)
                    summary["routed"] = summary.get("routed", 0) + 1
                for n, why in r["left"].items():
                    summary["failed"][n] = f"{str(summary['failed'][n])}; {why}"
                if r["done"]:
                    summary["moved_for"] = {n: r["moved"][n] for n in r["done"]}
                summary["advice"] = advice(project, g, summary)
                _report(project, g, summary)
            except Exception as e:                       # what the route laid stands without it
                log(f"  room for the open nets not made: {type(e).__name__}: {e}")
        spare = g.deadline - time.time() - 10
        if out["apply"].get("ok") and v2 and not sketch and not summary.get("halted") and spare > 20:
            from . import room                           # pairs split by another net's via: that net moved, the pair laid as one
            try:
                split = room.apart(g, getattr(g, "pair_jobs", ({}, {}))[1])
                if split:
                    summary["rejoined"] = room.bring_together(project, split, minutes=min(4.0, spare / 60.0), live=live, log=log, stop=stop)
            except Exception as e:
                log(f"  room for the split pairs not made: {type(e).__name__}: {e}")
        if out["apply"].get("ok") and tune_after:        # pairs within their skew budget, length groups within theirs
            from . import tune as tunemod
            try:
                t = tunemod.tune(project, log=log)
                out["summary"]["tuned"] = [n for x in t["tuned"] for n in x["nets"]]
                if t["left"]:
                    out["summary"]["not_tuned"] = t["left"]
            except Exception as e:                       # tuning is a finish: the route stands without it
                log(f"tuning skipped: {e}")
        if out["apply"].get("ok") and g.planes:
            from ..pcb import stitch
            added = []
            for net in g.planes:
                if g._net_ok(net):
                    pr = g.B.profiles[g.net_class.get(net, "Default")]
                    added += stitch.repair(project, net, pr.via_d, pr.via_drill, live=live)
            out["summary"]["island_vias"] = len(added)
            tied = [x for net in g.planes if g._net_ok(net) for x in tie_to_plane(project, net, live)]
            drop_dead_vias(project, g, live)
            if tied:
                out["summary"]["tied_to_plane"] = tied
                log(f"  {len(tied)} pad{'s' if len(tied) != 1 else ''} the planes do not reach joined to them by a track: "
                    + ", ".join(tied[:12]))
            left = islands_left(project, [n for n in g.planes if g._net_ok(n)])
            if left:
                out["summary"]["islands"] = left
        if out["apply"].get("ok") and g.dump.get("pours") and not summary.get("halted") == "stopped":
            _join_pieces(project, g, out["summary"], live, log, stop)
            from ..pcb import stitch
            b = Board.load(project.pcb)
            for net in sorted({z["net"] for z in g.dump["pours"] if g._net_ok(z["net"])}):     # what that left, one by one
                if stitch.loose(b, net):
                    out["summary"].setdefault("tied_to_plane", []).extend(tie_to_plane(project, net, live))
        if out["apply"].get("ok") and v2 and not sketch and not summary.get("halted"):
            from . import room                           # pieces of a pour that still hang free: the tracks round them moved
            from ..pcb import stitch
            try:
                b = Board.load(project.pcb)
                poured = sorted({z.net for z in b.zones if z.net and not z.is_rule_area and g._net_ok(z.net)})
                hanging = [n for n in poured if stitch.loose(b, n)]
                spare = g.deadline - time.time() - 5
                if hanging and spare > 15:
                    out["summary"].setdefault("tied_to_plane", []).extend(room.tie_in(project, hanging, minutes=min(4.0, spare / 60.0), live=live, log=log, stop=stop))
            except Exception as e:
                log(f"  room for the pour's loose pieces not made: {type(e).__name__}: {e}")
    return out


def drop_dead_vias(project, g, live="auto"):
    """The vias this route laid for a plane's net that stand in no pour on any layer and touch nothing else of the net (the
    fill they were laid for is not there): off the board again. Returns how many."""
    from ..pcb import client, stitch
    b = Board.load(project.pcb)
    was = {(v.net, round(v.x, 2), round(v.y, 2)) for v in g.b.vias} if not g.clear else set()
    dead = []
    for net in g.planes:
        if g._net_ok(net):
            _, _, main, every = stitch.parts(b, net)
            dead += [v.uuid for k, c in every.items() if k != main and not (c["islands"] or c["pads"] or c["tracks"]) for v in c["vias"]
                     if (net, round(v.x, 2), round(v.y, 2)) not in was]
    if dead:
        client.apply(project, [{"op": "delete", "uuids": dead, "kinds": ["via"]}, {"op": "fill"}], live=live)
    return len(dead)


def tie_pieces(g, net, pieces):
    """Tracks from a net's loose pieces to its main one, laid in the router `g` as it stands. pieces: stitch.parts(). Returns
    the pads joined."""
    _, _, main, every = pieces
    loose = [c for k, c in every.items() if k != main and c["pads"]] if main is not None else []
    B, Rt, dump = g.B, g.Rt, {}
    for p in g.dump["pads"]:
        if p["net"] == net:
            dump.setdefault((p["ref"], str(p["num"])), []).append(p)
    prof = g.net_class.get(net, "Default")

    def cells(c, ports=None):
        out = []
        for p in c["pads"]:
            for q in dump.get((p.ref, str(p.num)), []):
                if geom.dist(q["pos"], (p.x, p.y)) < 0.01:
                    out += R.pad_ports(B, q, ports or prof, net)
        for v in c["vias"]:
            j, i = B.cell(v.x, v.y)
            out += [(li, j * B.nx + i) for li, l in enumerate(B.layers) if l in v.span(g.b.copper)]
        out += Rt.cells_of([(t.layer, t.a, t.b, t.w) for t in c["tracks"] if t.layer in B.layers])
        for l, pl, _ in c["islands"]:
            if l in B.layers:
                out += pour_cells(B, {"net": net, "layer": l, "outline": [tuple(q) for q in pl], "holes": []})
        return out
    if not loose:
        return []
    goal, made = cells(every[main]), []
    for c in sorted(loose, key=lambda c: len(c["pads"])):
        small = min(min(p.w, p.h) for p in c["pads"])
        tp = g._tap(prof, small, net)
        src = cells(c, tp)
        rec = next((r for r in (Rt.connect(net, q, src, goal) for q in dict.fromkeys((prof, tp))) if r), None)
        if rec:
            made += [f"{p.ref}.{p.num}" for p in c["pads"]]
            goal = goal + src
    return made


def tie_to_plane(project, net, live="auto", passes=2):
    """The pads of a plane's net that its fill does not reach once KiCad has filled it -- a connector's ground pin with
    every plane cut away round it, a pocket of pour with no room for a via -- joined to the rest by a short track each.
    Returns the pads joined."""
    from ..pcb import client, stitch
    done = []
    for _ in range(passes):
        pieces = stitch.parts(Board.load(project.pcb), net)
        if pieces[2] is None or not any(k != pieces[2] and c["pads"] for k, c in pieces[3].items()):
            break
        g = GridRoute(project, nets=[net], log=lambda *a: None, v2=False).setup()
        made = tie_pieces(g, net, pieces)
        if not made:
            break
        new = [r for r in g.Rt.routes if not r.get("fixed")]
        client.apply(project, g.ops([(net, x) for r in new for x in r["segments"]], [(net, v) for r in new for v in r["vias"]]), live=live)
        done += made
    return done


def _join_pieces(project, g, summary, live, log, stop=None):
    """The small pours looked at as they are filled: a pour other nets' tracks have cut in pieces is joined up again by
    tracks between the pieces (and the pads left outside them)."""
    from ..pcb import client
    b = Board.load(project.pcb)
    planes = plane_nets(b)
    dump = dump_for_router(b, g.routing)
    dump["pours"] = filled_pieces(b, planes, g.routing)
    loose = []
    for net in sorted({z["net"] for z in g.dump["pours"] if g._net_ok(z["net"])}):
        pads = [p for p in dump["pads"] if p["net"] == net]
        if sum(any(k == "pad" for k, _ in grp) for grp in connected(net, pads, dump)) > 1:
            loose.append(net)
    if not loose:
        return
    h = GridRoute(project, nets=loose, log=lambda *a: None, v2=False)
    h.as_filled = True
    h.setup()
    h.minutes, h.stop = 3, stop
    s2, segs, vias = h.run()
    if segs or vias:
        client.apply(project, h.ops(segs, vias), live=live)
    short = lambda n: n.rsplit("/", 1)[-1]
    done = [n for n in loose if n not in s2["failed"]]
    if done:
        log(f"  {', '.join(map(short, done))}: pours cut by other tracks joined up again")
    summary["pours_joined"] = done
    for n, where in s2["failed"].items():
        summary.setdefault("failed", {}).setdefault(n, f"{where} (its pour is in pieces)")


def advice(project, g, summary):
    """What would get the nets left open routed, from how this route ended: [line, ...] (none when all routed)."""
    import re
    failed = summary.get("failed") or {}
    if not failed:
        return []
    short = lambda n: n.rsplit("/", 1)[-1]
    out = []
    if summary.get("halted") == "time":
        out.append(f"It stopped at its time limit ({summary.get('limit_min', 0):g} min) with {len(failed)} "
                   f"net{'s' if len(failed) > 1 else ''} open: give it longer (Board > Routing > Time limit, or minutes "
                   "when routing), or route the open nets on their own.")
    walled = [(n, w) for n, w in failed.items() if "no path even on the fixed copper" in str(w) or "close every way" in str(w)]
    for n, w in walled[:4]:
        m = re.match(r"\(([-\d.]+), ([-\d.]+)\)", str(w))
        at = f" at ({float(m.group(1)):.1f}, {float(m.group(2)):.1f}) mm" if m else ""
        out.append(f"{short(n)} has no way out{at} even with every other route gone: a keepout, a copper drawing or "
                   "a part's pads close it in at its net class's clearance. Move the part or change the rule there.")
    plan = summary.get("plan") or {}
    spots = [h for h in plan.get("hotspots") or [] if h.get("parts")] if plan.get("over_room") else []
    seen = []
    for h in spots:
        if len(seen) == 3 or any(set(h["parts"][:4]) <= set(x) for x in seen):
            continue
        seen.append(h["parts"][:4])
        out.append(f"Too little room at ({h['at'][0]:.0f}, {h['at'][1]:.0f}) mm on {h['layer']}, by "
                   f"{', '.join(h['parts'][:4])}: move them apart, or turn them so their pins face where the nets go.")
    if not spots:
        for c in (summary.get("contested") or [])[:3]:
            out.append(f"{c['nets']} nets compete for the room at ({c['at'][0]:.0f}, {c['at'][1]:.0f}) mm on {c['layer']}: "
                       "space the parts there further apart, or give the area another layer.")
    nl = len(getattr(g.B, "layers", ()) or ())
    if nl == 2 and len(failed) >= max(3, 0.05 * (summary.get("nets") or 0)) and summary.get("halted") != "time":
        out.append("Two layers are short of room here: four (ground and power inside) frees both outer layers for "
                   "signals. The routability check estimates the room each layer count gives.")
    if getattr(g, "ports", None) and not hdimod_on(project):
        out.append("Under the ball grid, vias in the pads (HDI) would free room; it costs more at the fab, so only "
                   "with the user's OK.")
    return out


def hdimod_on(project):
    try:
        from .. import hdi
        return hdi.on(getattr(project, "cfg", None) or {})
    except Exception:
        return False


def _report(project, g, summary):
    """build/route-report.json: per net, how it went -- routed (length, vias, layers), failed (where it got stuck),
    left for hand routing -- with its mode and the rules it was to keep."""
    import json, os
    nets = {}
    short = lambda n: str(n).rsplit("/", 1)[-1]
    hand = {short(n) for n in g.left_for_hand}
    failed = {short(n): v for n, v in (summary.get("failed") or {}).items()}
    per = {short(n): v for n, v in g.per_net.items()}
    for net, m in g.modes.items():                 # the netlist's names; the board's may differ by the sheet path
        e = {"mode": m["mode"], "why": m["why"], "rules": m["rules"]}
        k = short(net)
        if k in hand:
            e["status"] = "hand"
        elif k in failed:
            f = failed[k]
            e["status"] = "failed"
            e["detail"] = f if isinstance(f, str) else f"no path to the pad near {f[2]}" if isinstance(f, (list, tuple)) and len(f) > 2 else str(f)
        elif k in per:
            e.update(status="routed", **per[k])
            if "no vias" in m["rules"] and per[k]["vias"]:
                e["note"] = f"{per[k]['vias']} via{'s' if per[k]['vias'] > 1 else ''} on a line meant to have none"
            if k in {short(n) for n in getattr(g, "off_plan", [])}:
                e["note"] = (e.get("note", "") + "; " if e.get("note") else "") + "no room on its planned layers: routed on others"
        else:
            e["status"] = "untouched"
        nets[net] = e
    os.makedirs(project.build, exist_ok=True)
    with open(os.path.join(project.build, "route-report.json"), "w") as f:
        json.dump({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "preset": g.preset, "summary": {k: v for k, v in summary.items()
                   if k in ("nets", "routed", "vias", "length_mm", "seconds", "plan", "buses", "tidied", "halted", "limit_min",
                            "fallback", "advice", "failed", "contested")}, "nets": nets},
                  f, indent=1, default=str)


def islands_left(project, nets):
    """{net: ["F.Cu at (x, y)", ...]}: pour islands holding a pad that no via could join to the net's main copper."""
    from ..pcb import stitch
    from ..board import Board
    b = Board.load(project.pcb)
    out = {}
    for net in nets:
        s = stitch.stray(b, net)
        if s:
            out[net] = [f"{l} at ({x}, {y})" for l, (x, y) in s]
    return out
