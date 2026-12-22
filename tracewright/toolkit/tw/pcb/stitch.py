"""Pour island repair: after a fill, a pour can split into islands that only reach the rest of their
net through nothing (tracks cut them off). Each island that is not part of the net's main copper
gets a via at its roomiest point that also lands in the main pour on another layer; refill; repeat.
"""
import math
from .. import geom
from ..board import Board


def _dist_to_edges(p, poly):
    n = len(poly)
    return min(geom.seg_point_dist(p, poly[i], poly[(i + 1) % n]) for i in range(n))


def _best_point(poly, need, step=0.2):
    """A point inside `poly` at least `need` from its boundary (the roomiest on a grid), or None."""
    x0, y0, x1, y1 = geom.bbox(poly)
    best = None
    y = y0 + step / 2
    while y < y1:
        x = x0 + step / 2
        while x < x1:
            if geom.inside((x, y), poly):
                d = _dist_to_edges((x, y), poly)
                if d >= need and (best is None or d > best[0]):
                    best = (d, (x, y))
            x += step
        y += step
    return best[1] if best else None


def islands(b, net):
    """[(layer, polygon)] fill islands of the net and a component id per island (its vias, pads and tracks join
    them, also one through another); returns (islands, comp, main_component_id)."""
    return parts(b, net)[:3]


def parts(b, net):
    """islands(), and what else is in each component: (islands, comp, main, {component: {"islands", "vias", "pads",
    "tracks"}}). A net without a fill has main None."""
    isl = []
    for z in b.zones:
        if z.is_rule_area or z.net != net:
            continue
        for layer, polys in z.fills.items():
            for pl in polys:
                if len(pl) >= 3:
                    isl.append((layer, pl, geom.bbox(pl)))
    vias = [v for v in b.vias if v.net == net]
    pads = [p for p in b.pads() if p.net == net]
    tracks = [t for t in b.tracks if t.net == net]
    nv, np_ = len(isl), len(isl) + len(vias)              # nodes: the islands, then vias, pads and tracks
    nt = np_ + len(pads)
    parent = list(range(nt + len(tracks)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[ri] = rj

    def containing(layer, p):
        return [k for k, (l, pl, bx) in enumerate(isl) if l == layer and bx[0] <= p[0] <= bx[2] and bx[1] <= p[1] <= bx[3]
                and geom.inside(p, pl)]
    copper = lambda p: [l for l in (b.copper if "*.Cu" in p.layers else p.layers) if l.endswith(".Cu")]
    for i, v in enumerate(vias):
        for l in b.copper:
            for k in containing(l, (v.x, v.y)):
                union(k, nv + i)
    corners = {}                                          # the pours' outline points by square millimetre: a thermal
    for k, (l, pl, _) in enumerate(isl):                  # relief's spokes end inside the pad, whose middle the pour spares
        for q in pl:
            corners.setdefault((l, int(q[0]), int(q[1])), []).append((k, q))
    for i, p in enumerate(pads):                          # a pad joins what touches it on its layers (across a split too)
        shapes = p.polys or [p.poly]
        x0, y0, x1, y1 = geom.bbox([q for pl in shapes for q in pl])
        for l in copper(p):
            for k in containing(l, (p.x, p.y)):
                union(k, np_ + i)
            for cx in range(int(x0), int(x1) + 1):
                for cy in range(int(y0), int(y1) + 1):
                    for k, q in corners.get((l, cx, cy), ()):
                        if find(k) != find(np_ + i) and x0 <= q[0] <= x1 and y0 <= q[1] <= y1 and any(geom.inside(q, pl) for pl in shapes):
                            union(k, np_ + i)
    ends = {}
    tiles = {}                                            # which tracks run through each 4 mm square
    for j, u in enumerate(tracks):
        for cx in range(int((min(u.a[0], u.b[0]) - u.w) // 4), int((max(u.a[0], u.b[0]) + u.w) // 4) + 1):
            for cy in range(int((min(u.a[1], u.b[1]) - u.w) // 4), int((max(u.a[1], u.b[1]) + u.w) // 4) + 1):
                tiles.setdefault((u.layer, cx, cy), []).append(j)
    for i, t in enumerate(tracks):                        # a track joins what its ends lie on: pours, pads, vias, other tracks
        for q in (t.a, t.b):
            for k in containing(t.layer, q):
                union(k, nt + i)
            for j, v in enumerate(vias):
                if abs(v.x - q[0]) <= v.d / 2 and abs(v.y - q[1]) <= v.d / 2:
                    union(nv + j, nt + i)
            for j, p in enumerate(pads):
                if abs(p.x - q[0]) < 6 and abs(p.y - q[1]) < 6 and t.layer in copper(p) and any(geom.inside(q, pl) for pl in (p.polys or [p.poly])):
                    union(np_ + j, nt + i)
            key = (t.layer, round(q[0], 3), round(q[1], 3))
            union(ends.setdefault(key, nt + i), nt + i)
            for j in tiles.get((t.layer, int(q[0] // 4), int(q[1] // 4)), ()):      # or on another track's side
                u = tracks[j]
                if j != i and geom.seg_point_dist(q, u.a, u.b) <= u.w / 2:
                    union(nt + j, nt + i)
    at = {}                                               # two pours of the net drawn against each other fill up to one line
    for k, (l, pl, _) in enumerate(isl):
        for q in pl:
            at.setdefault((l, int(q[0] // 1), int(q[1] // 1)), []).append((k, q))
    for k, (l, pl, bx) in enumerate(isl):
        for cx in range(int(bx[0] // 1), int(bx[2] // 1) + 1):
            for cy in range(int(bx[1] // 1), int(bx[3] // 1) + 1):
                for m, q in at.get((l, cx, cy), ()):
                    if m != k and find(m) != find(k) and bx[0] - 0.02 <= q[0] <= bx[2] + 0.02 and bx[1] - 0.02 <= q[1] <= bx[3] + 0.02 \
                            and geom.poly_dist(q, pl) < 0.02:
                        union(m, k)
    comp = [find(k) for k in range(len(isl))]
    area = {}
    for k, (l, pl, bx) in enumerate(isl):
        area[comp[k]] = area.get(comp[k], 0.0) + abs(geom.area(pl))
    held = {}
    for i in range(len(pads)):                            # the main piece: the most copper, a pad worth 4 mm2 of it
        held[find(np_ + i)] = held.get(find(np_ + i), 0) + 4.0
    main = max(area, key=lambda c: area[c] + held.get(c, 0.0)) if area else None
    every = {}
    for kind, items, first in (("islands", isl, 0), ("vias", vias, nv), ("pads", pads, np_), ("tracks", tracks, nt)):
        for i, x in enumerate(items):
            every.setdefault(find(first + i), {"islands": [], "vias": [], "pads": [], "tracks": []})[kind].append(x)
    return isl, comp, main, every


def _others(b, net):
    """Every other net's copper a via passes through on its way down: tracks on any layer, vias, pads (and holes)."""
    segs = []
    for t in b.tracks:
        if t.net != net:
            pts = geom.arc_points(t.a, t.mid, t.b) if t.mid else [t.a, t.b]
            segs += [(a, c, t.w / 2) for a, c in zip(pts, pts[1:])]
    vias = [((v.x, v.y), v.d / 2, v.drill / 2) for v in b.vias if v.net != net]
    pads = [(pl, geom.bbox(pl)) for p in b.pads() if p.net != net or not p.net for pl in p.polys]
    holes = [((p.x, p.y), max(p.drill_w, p.drill_h) / 2) for p in b.pads() if p.drill]
    holes += [((v.x, v.y), v.drill / 2) for v in b.vias if v.net == net]          # its own vias' holes too
    pads += [(pl, geom.bbox(pl)) for z in b.zones if z.is_rule_area and (z.keepout or {}).get("vias") for pl in z.outline]
    return segs, vias, pads, holes                         # (an area that allows no vias counts as a pad)


def _clear(q, r, hole_r, others, clearance, h2h=0.25):
    """A via of radius r at q keeps `clearance` from every other net's copper on every layer, and its hole `h2h` from
    every other hole."""
    segs, vias, pads, holes = others
    reach = r + clearance
    for a, c, hw in segs:
        if min(a[0], c[0]) - hw - reach <= q[0] <= max(a[0], c[0]) + hw + reach and \
                min(a[1], c[1]) - hw - reach <= q[1] <= max(a[1], c[1]) + hw + reach and \
                geom.seg_point_dist(q, a, c) < hw + reach:
            return False
    for pos, vr, dr in vias:
        if geom.dist(q, pos) < vr + reach or geom.dist(q, pos) < dr + hole_r + h2h:
            return False
    for pl, (x0, y0, x1, y1) in pads:
        if x0 - reach <= q[0] <= x1 + reach and y0 - reach <= q[1] <= y1 + reach and \
                (geom.inside(q, pl) or _dist_to_edges(q, pl) < reach):
            return False
    return all(geom.dist(q, pos) >= hr + hole_r + h2h for pos, hr in holes)


def plan(b, net, via_d=0.6, via_drill=0.3, clearance=0.25):
    """Vias that join every stray island to the main copper: [{'net', 'x', 'y', 'd', 'drill'}]. Each keeps clear of
    every other net's copper on every layer it passes (a pour island on one layer can sit over a track on another)."""
    isl, comp, main = islands(b, net)
    if main is None:
        return []
    need = via_d / 2 + clearance
    others = _others(b, net)
    mains = [(l, pl) for k, (l, pl, bx) in enumerate(isl) if comp[k] == main]
    out, done = [], set()
    for k, (l, pl, bx) in enumerate(isl):
        if comp[k] == main or comp[k] in done:
            continue
        if abs(geom.area(pl)) < 1.0:                # a scrap too small to matter (island removal takes it)
            continue
        # candidate points in the island, roomiest first, that also sit well inside main copper elsewhere
        pt = None
        x0, y0, x1, y1 = bx
        cands = []
        step = 0.25
        y = y0 + step / 2
        while y < y1:
            x = x0 + step / 2
            while x < x1:
                if geom.inside((x, y), pl):
                    d = _dist_to_edges((x, y), pl)
                    if d >= need:
                        cands.append((-d, (x, y)))
                x += step
            y += step
        cands.sort()
        for _, q in cands[:200]:
            for ml, mpl in mains:
                if ml != l and geom.inside(q, mpl) and _dist_to_edges(q, mpl) >= need and \
                        _clear(q, via_d / 2, via_drill / 2, others, clearance):
                    pt = q
                    break
            if pt:
                break
        if pt:
            out.append({"net": net, "x": round(pt[0], 3), "y": round(pt[1], 3), "d": via_d, "drill": via_drill})
            others[1].append((pt, via_d / 2, via_drill / 2))             # the next one keeps its hole off this one
            done.add(comp[k])
    return out


def loose(b, net):
    """The pieces of a net that has pours which hold a pad and reach the main one through no copper: [{"islands", "vias",
    "pads", "tracks"}] (see parts)."""
    _, _, main, every = parts(b, net)
    return [c for k, c in every.items() if k != main and c["pads"]] if main is not None else []


def stray(b, net):
    """The net's pour islands that hold one of its pads and reach its main copper through nothing (what repair
    could not join: no spot in the island over main copper on another layer): [(layer, (x, y))], a point in each."""
    isl, comp, main = islands(b, net)
    if main is None:
        return []
    pads = [(p, [l for l in p.layers if l.endswith(".Cu")]) for p in b.pads() if p.net == net]
    out, seen = [], set()
    for k, (l, pl, bx) in enumerate(isl):
        if comp[k] == main or comp[k] in seen:
            continue
        if not any(l in ls and bx[0] <= p.x <= bx[2] and bx[1] <= p.y <= bx[3] and geom.inside((p.x, p.y), pl) for p, ls in pads):
            continue
        seen.add(comp[k])
        c = _best_point(pl, 0.0) or ((bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2)
        out.append((l, (round(c[0], 2), round(c[1], 2))))
    return out


def repair(project, net="GND", via_d=0.6, via_drill=0.3, passes=3, live="auto"):
    """Fill, then stitch stray islands and refill, up to `passes` times. Returns the vias added."""
    from . import client
    added = []
    client.apply(project, [{"op": "fill"}], live=live)
    for _ in range(passes):
        b = Board.load(project.pcb)
        if net not in b.nets:
            full = [n for n in b.nets if n.rsplit("/", 1)[-1] == net]
            if not full:
                break
            net = full[0]
        vias = plan(b, net, via_d, via_drill)
        if not vias:
            break
        client.apply(project, [{"op": "vias", "items": vias}, {"op": "fill"}], live=live)
        added += vias
    return added
