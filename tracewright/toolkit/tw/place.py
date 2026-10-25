"""Placement by a solver, the way a person lays a board out. Claude decides the groups and the rules (what stays near which
pin, at which edge, on which side: hardware/<board>/placement-plan.json); the solver puts the parts down.

  1. The fixed parts stay: locked ones, connectors and holes, the parts the placement plan's "fixed" stage placed, and
     any named in `keep`.
  2. The main parts (chips, modules, regulators, large passives) go where their connections pull them -- each to the
     weighted centre of the pins it is wired to, again and again until they settle -- inside their floorplan block when
     they have one.
  3. Their support parts go to the pins they serve, by recipe: a decoupling capacitor at its supply pin with its other
     pad turned away from the chip, a pull-up or series resistor at its pin, a crystal's load capacitors at the crystal;
     several on one side of a chip stand in a row, in the order of their pins.
  4. Nothing overlaps: each part, largest first, goes to the nearest free spot (courtyards SPACING apart, on the board,
     out of keep-outs).
  5. Moves, quarter turns and swaps of like parts that shorten the connections are kept (annealing); then each row of
     support parts is lined up, and every part snapped to a 0.05 mm grid.

    arrange(project, refs=None, keep=(), scramble=False) -> {"moves": [{op, ref, x, y, rot, why}], "cost_before",
                                                            "cost_after", "parts"}
    ./tw place [--apply] [--refs C1,C2,...] [--scramble]
"""
import collections, math, random, re

from . import geom

SPACING = 0.2           # mm between courtyards
EDGE = 0.5              # mm from the board's edge to a courtyard
GRID = 0.05             # mm: positions snapped to it
SAT_GAP = 0.25          # mm between a support part's courtyard and its chip's
CONN = re.compile(r"^(J|P|CN|X|XS|USB|CONN|SW|BT|H|MH|TP|FID)\d", re.I)
PASSIVE = re.compile(r"^(R|C|L|FB|D|LED|Y|RN|CN|F)\d", re.I)
GROUND = re.compile(r"^(/)?(GND|AGND|DGND|PGND|SGND|VSS|0V)\b", re.I)
BIG_NET = 24            # nets with more pins than this (supplies) do not pull parts together
SUP_MM = 1.5            # a support part's pad may sit this far from the pin it serves at no cost ...
SUP_K = 15.0            # ... and costs this much a millimetre beyond
DEC_MM = 2.5            # a chip's supply pin wants a capacitor of its net this near (pad to pad) ...
DEC_K = 25.0            # ... and costs this much a millimetre beyond
HALO_BASE = 0.4         # mm kept clear round a chip's courtyard for its tracks to get out ...
HALO_PER_PIN = 0.02     # ... and this much more for each of its pins
HALO_MAX = 2.5          # ... up to this
LOCAL_STEP = 2.0        # mm: the longest move tried when improving a board that is already placed


class Part:
    __slots__ = ("ref", "fp", "fixed", "side", "x", "y", "rot", "pads", "box", "kind", "anchor", "why", "region", "tht",
                 "x0", "y0", "rot0", "pin_side", "grow", "fixed_pull")

    def pad_xy(self, k, x=None, y=None, rot=None):
        x = self.x if x is None else x
        y = self.y if y is None else y
        d = (self.rot if rot is None else rot) - self.rot0
        lx, ly = self.pads[k][0], self.pads[k][1]
        rx, ry = geom.rot(lx, ly, d)
        return (x + rx, y + ry)

    def bbox(self, x=None, y=None, rot=None):
        b = self._bbox(x, y, rot)
        g = getattr(self, "grow", 0.0)
        return (b[0] - g, b[1] - g, b[2] + g, b[3] + g) if g else b

    def _bbox(self, x=None, y=None, rot=None):
        x = self.x if x is None else x
        y = self.y if y is None else y
        d = (self.rot if rot is None else rot) - self.rot0
        x0, y0, x1, y1 = self.box
        pts = [geom.rot(px, py, d) for px, py in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        return (x + min(p[0] for p in pts), y + min(p[1] for p in pts), x + max(p[0] for p in pts), y + max(p[1] for p in pts))


def _parts(board, keep, plan, refs):
    """Every footprint as a Part: its pads relative to its origin (as it stands), its courtyard box, fixed or not."""
    fixed_stage = {r for r, e in (plan.get("parts") or {}).items() if e.get("stage") == "fixed"}
    out = {}
    for fp in board.fp_list:
        if not fp.pads and not fp.courtyard():
            continue
        p = Part()
        p.ref, p.fp, p.side = fp.ref, fp, fp.side
        p.x, p.y, p.rot = fp.x, fp.y, fp.angle
        p.x0, p.y0, p.rot0 = fp.x, fp.y, fp.angle
        p.pads = [(q.x - fp.x, q.y - fp.y, q.net, q.num) for q in fp.pads]
        p.tht = any(q.drill for q in fp.pads)
        cy = fp.courtyard()
        pts = [q for l in cy for q in l] or [q for q in (pt for q in fp.pads for pl in (q.polys or [q.poly]) for pt in pl)]
        if not pts:
            pts = [(fp.x - 0.5, fp.y - 0.5), (fp.x + 0.5, fp.y + 0.5)]
        bx = geom.bbox(pts)
        m = 0.0 if cy else 0.25
        p.box = (bx[0] - fp.x - m, bx[1] - fp.y - m, bx[2] - fp.x + m, bx[3] - fp.y + m)
        p.fixed = (fp.locked or bool(CONN.match(fp.ref)) or fp.ref in fixed_stage or fp.ref in keep
                   or (refs is not None and fp.ref not in refs))
        p.kind, p.anchor, p.why, p.region, p.pin_side = "fixed" if p.fixed else "main", None, "", None, None
        out[fp.ref] = p
    return out


def _nets(parts, planes):
    """{net: [(ref, pad index)]} of the nets that pull parts together (no grounds, planes or wide supplies)."""
    nets = collections.defaultdict(list)
    for p in parts.values():
        for k, (_, _, net, _) in enumerate(p.pads):
            if net and not net.startswith("unconnected-") and net not in planes and not GROUND.match(net.rsplit("/", 1)[-1]):
                nets[net].append((p.ref, k))
    return {n: v for n, v in nets.items() if 2 <= len(v) <= BIG_NET and len({r for r, _ in v}) >= 2}


# ----------------------------------------------------------------------------- support parts and their pins
def _supports(parts, nets_all, plan, nl=None):
    """Mark the support parts: each two-pad passive tied by a pin to one chip pin it serves (a placement-plan "near"
    constraint names it outright). anchor: (chip ref, pad index). A capacitor goes to a chip's supply pin on its net, the
    supply pins shared out among the capacitors; anything goes to a chip's pin before a connector's."""
    def rank(ref, k, r):
        q = parts[ref]
        num = str(q.pads[k][3])
        typ = (nl.pin_type(ref, num) if nl is not None else "") or ""
        cap = r[:1].upper() == "C"
        # chips before connectors; then the pins of the rail shared out (a regulator's output gets its capacitor as
        # well as the chip it feeds); then supply pins (in or out) before signal pins
        return (1 if q.fixed else 0, 0 if ref[:1].upper() == "U" else 1, used[(ref, k)],
                0 if (not cap or typ in ("power_in", "power_out")) else 1)
    near = {}
    for c in plan.get("constraints") or []:
        if c.get("kind") == "near" and c.get("ref") and c.get("to"):
            near[c["ref"]] = c["to"]
    mains = {r for r, p in parts.items() if not PASSIVE.match(r) and len(p.pads) >= 3}
    used = collections.Counter()
    for r, p in sorted(parts.items()):
        if p.fixed or not PASSIVE.match(r) or len(p.pads) > 4:
            continue
        cand = []
        if r in near:
            to = near[r]
            ref, _, pin = to.partition(".")
            q = parts.get(ref)
            if q is not None:
                ks = [k for k, pd in enumerate(q.pads) if not pin or str(pd[3]) == pin]
                ks = [k for k in ks if any(pd[2] and pd[2] == q.pads[k][2] for pd in p.pads)] or ks
                if ks:
                    cand.append((-1, 0, 0, 0, ref, ks[0]))
        if not cand:
            for net in {pd[2] for pd in p.pads if pd[2] and not GROUND.match(pd[2].rsplit("/", 1)[-1])}:
                for ref, k in nets_all.get(net, []):
                    if ref in mains and ref != r:
                        cand.append(rank(ref, k, r) + (ref, k))
        if cand:
            ref, k = min(cand)[-2:]
            used[(ref, k)] += 1
            p.kind, p.anchor = "support", (ref, k)


# ----------------------------------------------------------------------------- the board's room
class Room:
    def __init__(self, board, parts, keepouts=()):
        self.board = board
        self.ol = board.outline[0] if board.outline else None
        self.holes = board.outline[1:] if board.outline else []
        self.keep = [tuple(k) for k in keepouts]
        self.placed = {"F": {}, "B": {}}
        xs = [q[0] for q in self.ol] if self.ol else [0]
        ys = [q[1] for q in self.ol] if self.ol else [0]
        self.bb = (min(xs), min(ys), max(xs), max(ys))

    def on_board(self, b):
        if self.ol is None:
            return True
        x0, y0, x1, y1 = b
        if x0 < self.bb[0] + EDGE or y0 < self.bb[1] + EDGE or x1 > self.bb[2] - EDGE or y1 > self.bb[3] - EDGE:
            return False
        for q in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
            if not geom.inside(q, self.ol) or self._edge(q) < EDGE:
                return False
        for h in self.holes:
            hb = geom.bbox(h)
            if x0 < hb[2] + EDGE and hb[0] - EDGE < x1 and y0 < hb[3] + EDGE and hb[1] - EDGE < y1:
                return False
        return True

    def _edge(self, q):
        """Distance from a point to the outline's line (a rectangle's corners are not the only place it comes close)."""
        n = len(self.ol)
        return min(geom.seg_point_dist(q, self.ol[i], self.ol[(i + 1) % n]) for i in range(n))

    def free(self, p, b, ignore=()):
        """Is box b (p's, its margin included) free? A part keeps the larger of its own and the other's margin from it,
        except a support part and its chip, and support parts among themselves, which stand at their true courtyards."""
        g = getattr(p, "grow", 0.0) or 0.0
        raw = (b[0] + g, b[1] + g, b[2] - g, b[3] - g) if g else b
        if not self.on_board(raw):
            return False
        for k in self.keep:
            if b[0] < k[2] and k[0] < b[2] and b[1] < k[3] and k[1] < b[3]:
                return False
        mine = p.anchor[0] if p.anchor else None
        def hit(x, y):
            return x[0] < y[2] + SPACING and y[0] < x[2] + SPACING and x[1] < y[3] + SPACING and y[1] < x[3] + SPACING
        def clash(r, ob, oraw, oanchor):
            if mine == r or oanchor == p.ref or (mine and oanchor):
                return hit(raw, oraw)
            return hit(b, oraw) or hit(raw, ob)
        sides = ("F", "B") if p.tht else (p.side,)
        for sd in sides:
            for r, (ob, oraw, tht, oan) in self.placed[sd].items():
                if r == p.ref or r in ignore:
                    continue
                if clash(r, ob, oraw, oan):
                    return False
        if not p.tht:                                    # a through-hole part on the other side takes this side too
            other = "B" if p.side == "F" else "F"
            for r, (ob, oraw, tht, oan) in self.placed[other].items():
                if tht and r != p.ref and r not in ignore and clash(r, ob, oraw, oan):
                    return False
        return True

    def put(self, p):
        self.placed[p.side][p.ref] = (p.bbox(), p._bbox(), p.tht, p.anchor[0] if p.anchor else None)

    def take(self, p):
        self.placed[p.side].pop(p.ref, None)


def _spiral(p, room, tx, ty, rot, step=0.25, max_r=None):
    """The nearest free spot to (tx, ty) for the part turned to rot, searching outwards ring by ring."""
    max_r = max_r or max(room.bb[2] - room.bb[0], room.bb[3] - room.bb[1])
    n = int(max_r / step) + 1
    for r in range(n):
        ring = [(0, 0)] if r == 0 else [(dx, dy) for dx in range(-r, r + 1) for dy in (-r, r)] + \
                                        [(dx, dy) for dx in (-r, r) for dy in range(-r + 1, r)]
        ring.sort(key=lambda d: d[0] * d[0] + d[1] * d[1])
        for dx, dy in ring:
            x, y = tx + dx * step, ty + dy * step
            b = p.bbox(x, y, rot)
            if room.free(p, b):
                return x, y
    return None


# ----------------------------------------------------------------------------- cost
def _hpwl(pins):
    xs = [q[0] for q in pins]
    ys = [q[1] for q in pins]
    return (max(xs) - min(xs)) + (max(ys) - min(ys))


class Cost:
    def __init__(self, parts, nets, plan, supply=()):
        self.parts, self.nets = parts, nets
        # each chip supply pin wants a capacitor of its net within DEC_MM: [(chip, pad index, [(cap, pad index)])]
        caps = collections.defaultdict(list)
        for r, p in parts.items():
            if r[:1].upper() == "C" and r[1:2].isdigit():
                for k, pd in enumerate(p.pads):
                    if pd[2]:
                        caps[pd[2]].append((r, k))
        self.supply = [(ref, k, caps[net]) for ref, k, net in supply if caps.get(net)]
        self.supply_of = collections.defaultdict(list)
        for i, (ref, k, cs) in enumerate(self.supply):
            self.supply_of[ref].append(i)
            for c, _ in cs:
                self.supply_of[c].append(i)
        self.of = collections.defaultdict(list)
        for n, v in nets.items():
            for r, k in v:
                self.of[r].append(n)
        self.cons = [c for c in plan.get("constraints") or [] if c.get("kind") in ("near", "away", "together")]
        self.cons_of = collections.defaultdict(list)
        for i, c in enumerate(self.cons):
            for r in [c.get("ref")] + list(c.get("refs") or []) + list(c.get("from") or []):
                if r:
                    self.cons_of[r].append(i)
            to = str(c.get("to") or "").partition(".")[0]
            if to:
                self.cons_of[to].append(i)

    def net(self, n):
        return _hpwl([self.parts[r].pad_xy(k) for r, k in self.nets[n]])

    def sup(self, r):
        """A support part's distance from its pin, beyond SUP_MM, priced high: it stays at the pin it serves."""
        p = self.parts[r]
        if p.anchor is None:
            return 0.0
        ref, k = p.anchor
        q = self.parts[ref]
        net = q.pads[k][2]
        tx, ty = q.pad_xy(k)
        ks = [i for i, pd in enumerate(p.pads) if pd[2] == net] or list(range(len(p.pads)))
        d = min(math.dist(p.pad_xy(i), (tx, ty)) for i in ks)
        return SUP_K * max(0.0, d - SUP_MM)

    def con(self, i):
        c, P = self.cons[i], self.parts
        try:
            if c["kind"] == "near":
                p = P[c["ref"]]
                ref, _, pin = str(c["to"]).partition(".")
                q = P[ref]
                if pin:
                    k = next(k for k, pd in enumerate(q.pads) if str(pd[3]) == pin)
                    tx, ty = q.pad_xy(k)
                else:
                    tx, ty = q.x, q.y
                d = min(math.dist(p.pad_xy(k), (tx, ty)) for k in range(len(p.pads))) if p.pads else math.dist((p.x, p.y), (tx, ty))
                return 20.0 * max(0.0, d - float(c.get("max_mm", 3)))
            if c["kind"] == "away":
                p = P[c["ref"]]
                d = min(math.dist((p.x, p.y), (P[r].x, P[r].y)) for r in c.get("from") or [] if r in P)
                return 20.0 * max(0.0, float(c.get("min_mm", 5)) - d)
            if c["kind"] == "together":
                ps = [P[r] for r in c.get("refs") or [] if r in P]
                d = max(math.dist((a.x, a.y), (b.x, b.y)) for a in ps for b in ps)
                return 5.0 * max(0.0, d - float(c.get("max_mm", 15)))
        except (KeyError, StopIteration, ValueError):
            return 0.0
        return 0.0

    def dec(self, i):
        ref, k, cs = self.supply[i]
        px, py = self.parts[ref].pad_xy(k)
        d = min(math.dist((px, py), self.parts[c].pad_xy(kk)) for c, kk in cs)
        return DEC_K * max(0.0, d - DEC_MM)

    def total(self):
        return (sum(self.net(n) for n in self.nets) + sum(self.con(i) for i in range(len(self.cons)))
                + sum(self.sup(r) for r in self.parts) + sum(self.dec(i) for i in range(len(self.supply))))

    def local(self, refs):
        ns = {n for r in refs for n in self.of.get(r, ())}
        cs = {i for r in refs for i in self.cons_of.get(r, ())}
        sp = set(refs) | {r for r in self.sup_of_chip(refs)}
        ds = {i for r in refs for i in self.supply_of.get(r, ())}
        return (sum(self.net(n) for n in ns) + sum(self.con(i) for i in cs) + sum(self.sup(r) for r in sp)
                + sum(self.dec(i) for i in ds))

    def sup_of_chip(self, refs):
        """The support parts of these chips (moving a chip moves the pins they are held to)."""
        if not hasattr(self, "_sups"):
            self._sups = collections.defaultdict(list)
            for r, p in self.parts.items():
                if p.anchor:
                    self._sups[p.anchor[0]].append(r)
        return [s for r in refs for s in self._sups.get(r, ())]


# ----------------------------------------------------------------------------- the steps
def _pull(parts, nets, regions, rounds=40, only=None):
    """The main parts to the weighted centre of what they are wired to, again and again (fixed pins weigh double).
    only: just these refs move."""
    movable = [p for p in parts.values() if p.kind == "main" and (only is None or p.ref in only)]
    for _ in range(rounds):
        for p in movable:
            sx = sy = sw = 0.0
            for k, (_, _, net, _) in enumerate(p.pads):
                if net not in nets:
                    continue
                others = [(r, kk) for r, kk in nets[net] if r != p.ref]
                if not others:
                    continue
                ox = sum(parts[r].pad_xy(kk)[0] for r, kk in others) / len(others)
                oy = sum(parts[r].pad_xy(kk)[1] for r, kk in others) / len(others)
                w = 2.0 if all(parts[r].fixed for r, _ in others) else 1.0
                px, py = p.pad_xy(k)
                sx += w * (ox - (px - p.x))
                sy += w * (oy - (py - p.y))
                sw += w
            if sw:
                nx_, ny_ = sx / sw, sy / sw
                rg = regions.get(p.ref)
                if rg:
                    nx_ = min(max(nx_, rg[0]), rg[2])
                    ny_ = min(max(ny_, rg[1]), rg[3])
                p.x, p.y = 0.5 * p.x + 0.5 * nx_, 0.5 * p.y + 0.5 * ny_


def _support_spot(p, parts, room, row_slot):
    """Where a support part goes: beside its chip's pin, out from the chip's body, the pad on the pin's net nearest to
    the pin; the next along that side of the chip when several share it."""
    ref, k = p.anchor
    q = parts[ref]
    px, py = q.pad_xy(k)
    qb = q._bbox()
    cx, cy = (qb[0] + qb[2]) / 2, (qb[1] + qb[3]) / 2
    dl, dr, dt, db = px - qb[0], qb[2] - px, py - qb[1], qb[3] - py
    side = min((dl, "W"), (dr, "E"), (dt, "N"), (db, "S"))[1]
    nvec = {"W": (-1, 0), "E": (1, 0), "N": (0, -1), "S": (0, 1)}[side]
    net = q.pads[k][2]
    mine = next((i for i, pd in enumerate(p.pads) if pd[2] == net), 0)
    other = next((i for i in range(len(p.pads)) if i != mine), mine)
    best = None
    for rot in (0, 90, 180, 270):                        # turned so its own pad on the net faces the pin
        a = p.pad_xy(mine, 0, 0, rot)
        b = p.pad_xy(other, 0, 0, rot)
        v = (b[0] - a[0], b[1] - a[1])
        along = v[0] * nvec[0] + v[1] * nvec[1]
        if best is None or along > best[0]:
            best = (along, rot, a)
    _, rot, a = best
    bb = p._bbox(0, 0, rot)
    if side == "W":
        x = qb[0] - SAT_GAP - bb[2]
        y = py - a[1]
    elif side == "E":
        x = qb[2] + SAT_GAP - bb[0]
        y = py - a[1]
    elif side == "N":
        y = qb[1] - SAT_GAP - bb[3]
        x = px - a[0]
    else:
        y = qb[3] + SAT_GAP - bb[1]
        x = px - a[0]
    p.pin_side = (ref, side)
    return x, y, rot


def _anneal(parts, room, cost, iters, seed=1, max_step=None):
    rnd = random.Random(seed)
    movable = [p for p in parts.values() if not p.fixed]
    if not movable:
        return
    likes = collections.defaultdict(list)
    for p in movable:
        likes[(p.fp.lib_id, p.side)].append(p)
    span = max(room.bb[2] - room.bb[0], room.bb[3] - room.bb[1])
    T0 = 0.5
    for it in range(iters):
        T = T0 * (1 - it / iters) + 1e-3
        p = rnd.choice(movable)
        kind = rnd.random()
        if kind < 0.15 and len(likes[(p.fp.lib_id, p.side)]) > 1:          # swap two like parts
            q = rnd.choice(likes[(p.fp.lib_id, p.side)])
            if q is p:
                continue
            before = cost.local([p.ref, q.ref])
            room.take(p)
            room.take(q)
            (p.x, q.x), (p.y, q.y), (p.rot, q.rot) = (q.x, p.x), (q.y, p.y), (q.rot, p.rot)
            ok = room.free(p, p.bbox()) and room.free(q, q.bbox(), ignore=(p.ref,))
            after = cost.local([p.ref, q.ref]) if ok else None
            if ok and (after <= before or rnd.random() < math.exp(-(after - before) / T)):
                room.put(p)
                room.put(q)
                continue
            (p.x, q.x), (p.y, q.y), (p.rot, q.rot) = (q.x, p.x), (q.y, p.y), (q.rot, p.rot)
            room.put(p)
            room.put(q)
            continue
        before = cost.local([p.ref])
        ox, oy, orot = p.x, p.y, p.rot
        if kind < 0.35:
            p.rot = (p.rot + rnd.choice((90, 180, 270))) % 360
        else:
            r = max(0.25, (max_step or span * 0.1) * (1 - it / iters))
            p.x += rnd.uniform(-r, r)
            p.y += rnd.uniform(-r, r)
        room.take(p)
        b = p.bbox()
        if room.free(p, b):
            after = cost.local([p.ref])
            if after <= before or rnd.random() < math.exp(-(after - before) / T):
                room.put(p)
                continue
        p.x, p.y, p.rot = ox, oy, orot
        room.put(p)


def _rows(parts, room):
    """Support parts in a row on one side of a chip: lined up on the line nearest the chip that all of them can take, in
    the order of their pins along that side."""
    rows = collections.defaultdict(list)
    for p in parts.values():
        if p.kind == "support" and p.pin_side:
            rows[p.pin_side].append(p)
    for (ref, side), ps in rows.items():
        if len(ps) < 2:
            continue
        horiz = side in ("N", "S")
        for p in ps:
            room.take(p)
        key = (lambda b: b[3]) if side == "N" else (lambda b: b[1]) if side == "S" else (lambda b: b[2]) if side == "W" else (lambda b: b[0])
        boxes = [p.bbox() for p in ps]
        target = min(key(b) for b in boxes) if side in ("S", "E") else max(key(b) for b in boxes)
        for p, b in zip(ps, boxes):
            d = target - key(b)
            nx_, ny_ = (p.x, p.y + d) if horiz else (p.x + d, p.y)
            if room.free(p, p.bbox(nx_, ny_)):
                p.x, p.y = nx_, ny_
            room.put(p)


# ----------------------------------------------------------------------------- the whole
def plan_check(project, moves):
    """The route plan of the board as these moves would leave it (a copy is routed on the coarse grid only):
    (tracks over the room, [(x, y, over)] the hot spots)."""
    import os, shutil, tempfile
    from . import env
    from .pcb import client
    from .route import driver, plan as planmod
    tmp = tempfile.mkdtemp(prefix="tw-place-")
    try:
        rel = os.path.relpath(project.hw, project.root)
        shutil.copytree(project.hw, os.path.join(tmp, rel), ignore=lambda d, n: [x for x in n if x.endswith(("-backups", ".lck"))])
        shutil.copy(os.path.join(project.root, "tracewright.json"), os.path.join(tmp, "tracewright.json"))
        os.makedirs(os.path.join(tmp, "build"), exist_ok=True)
        for f in os.listdir(project.build) if os.path.isdir(project.build) else []:
            if f.endswith(".net"):
                shutil.copy(os.path.join(project.build, f), os.path.join(tmp, "build", f))
        p = env.Project(tmp)
        if moves:
            client.apply(p, [{k: v for k, v in m.items() if k != "why"} for m in moves], live=False)
        g = driver.GridRoute(p, log=lambda m: None, v2=True).setup()
        jobs = g.jobs()
        P = planmod.Plan(g)
        P.run({j.net: j for j in jobs}, budget_s=30, log=lambda m: None, rounds=15)
        return P.excess, [(h["at"][0], h["at"][1], h["over"]) for h in P.over]
    except Exception:
        return None, []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def arrange_routable(project, refs=None, keep=(), log=lambda m: None, **kw):
    """arrange, then the route plan of the result: where it finds more tracks than a channel holds, the parts there get
    more room round them (half a millimetre for each track over, two at most) and are placed again; the placement whose
    plan asks least of the channels is kept. {"moves", ..., "plan_over": tracks over the room}."""
    base, _ = plan_check(project, [])
    r = arrange(project, refs=refs, keep=keep, log=log, **kw)
    over, hot = plan_check(project, r["moves"])
    r["plan_over"] = over
    r["plan_over_before"] = base
    if over and hot:
        grow = {}
        from .board import Board
        b = Board.load(project.pcb)
        pos = {m["ref"]: (m["x"], m["y"]) for m in r["moves"]}
        for fp in b.fp_list:
            x, y = pos.get(fp.ref, (fp.x, fp.y))
            g = sum(min(2.0, 0.5 * o) for hx, hy, o in hot if abs(hx - x) < 3 and abs(hy - y) < 3)
            if g:
                grow[fp.ref] = min(2.0, g)
        if grow:
            r2 = arrange(project, refs=refs, keep=keep, log=log, grow=grow, **kw)
            over2, _ = plan_check(project, r2["moves"])
            r2["plan_over"], r2["plan_over_before"] = over2, base
            log(f"placement: route plan {over:.0f} -> {over2 if over2 is not None else '?'} tracks over the room after "
                f"giving {len(grow)} parts more room")
            if over2 is not None and over2 < over:
                r, over = r2, over2
    if base is not None and over is not None and over > base + 1:      # harder to route than as it was: keep the board
        log(f"placement: the solver's placement asks more of the channels ({over:.0f} over) than the board as it is "
            f"({base:.0f}); kept as it is")
        return {"moves": [], "cost_before": r["cost_before"], "cost_after": r["cost_before"], "parts": r["parts"],
                "plan_over": base, "plan_over_before": base, "kept": "the placement as it is routes more easily"}
    return r


def arrange(project, refs=None, keep=(), scramble=False, iters=None, seed=1, board=None, log=lambda m: None, grow=None):
    """The placement the solver would make (nothing changes on the board): {"moves", "cost_before", "cost_after", ...}.
    grow: {ref: mm} more room kept round those parts (the route plan found their surroundings crowded)."""
    from .board import Board
    from . import placeplan, floorplan as fpmod
    from .route.driver import plane_nets
    b = board or Board.load(project.pcb)
    plan = placeplan.load(project)
    nl = None
    try:
        import glob, os
        from .netlist import Netlist
        f = sorted(glob.glob(os.path.join(project.build, "*.net")))
        nl = Netlist.load(f[0]) if f else None
    except Exception:
        nl = None
    refs = set(refs) if refs else None
    parts = _parts(b, set(keep), plan, refs)
    for p_ in parts.values():                           # room round a chip for its tracks to get out: more pins, more room
        n = len(p_.pads)
        if not p_.fixed and n >= 6 and not PASSIVE.match(p_.ref):
            p_.grow = min(HALO_MAX, HALO_BASE + n * HALO_PER_PIN)
    for r_, g_ in (grow or {}).items():
        if r_ in parts and not parts[r_].fixed:
            parts[r_].grow = (getattr(parts[r_], "grow", 0.0) or 0.0) + g_
    planes = set(plane_nets(b))
    nets_all = collections.defaultdict(list)
    for p in parts.values():
        for k, pd in enumerate(p.pads):
            if pd[2]:
                nets_all[pd[2]].append((p.ref, k))
    nets = _nets(parts, planes)
    _supports(parts, nets_all, plan, nl)
    supply = []
    if nl is not None:
        try:
            from .checks.power import power_pins
            for ref, pin, net in power_pins(nl, set()):
                q = parts.get(ref)
                if q is None:
                    continue
                for k, pd in enumerate(q.pads):
                    if str(pd[3]) == str(pin) and pd[2]:
                        supply.append((ref, k, pd[2]))
        except Exception:
            supply = []
    cost = Cost(parts, nets, plan, supply)
    before = cost.total()
    # the floorplan's blocks: a part named on a block stays inside its rectangle
    regions = {}
    fp = fpmod.load(project)
    keepouts = []
    if fp:
        pl = fpmod.placed(fp, fpmod.origin_for(b))
        for blk in pl.get("blocks") or []:
            for r in str(blk.get("ref") or "").replace(",", " ").split():
                if r in parts and blk.get("rect"):
                    regions[r] = tuple(blk["rect"])
        keepouts = [tuple(k["rect"]) for k in pl.get("keepouts") or [] if k.get("rect")]
    room = Room(b, parts, keepouts)
    for p in parts.values():
        if p.fixed:
            room.put(p)
    cx, cy = (room.bb[0] + room.bb[2]) / 2, (room.bb[1] + room.bb[3]) / 2
    if scramble:                                         # start from nothing: every movable part at the board's centre
        rnd = random.Random(seed)
        for p in parts.values():
            if not p.fixed:
                p.x, p.y = cx + rnd.uniform(-1, 1), cy + rnd.uniform(-1, 1)
    # 2. the main parts where their connections pull them, then legalised, largest first. A board already placed keeps its
    # arrangement (someone spread it out for a reason): only parts off the board are pulled in.
    off = {r for r, p_ in parts.items() if not p_.fixed and p_.kind == "main" and not room.on_board(p_._bbox())}
    if scramble or off:
        if not scramble:
            for r, p_ in parts.items():
                if not p_.fixed and p_.kind == "main" and r not in off:
                    p_.fixed_pull = True
        _pull(parts, nets, regions, only=None if scramble else off)
    local = not scramble
    mains = sorted((p for p in parts.values() if p.kind == "main"), key=lambda p: -(p.box[2] - p.box[0]) * (p.box[3] - p.box[1]))
    for p in mains:
        spot = _spiral(p, room, p.x, p.y, p.rot)
        if spot is None:
            p.x, p.y, p.rot = p.x0, p.y0, p.rot0
        else:
            p.x, p.y = spot
        room.put(p)
    # 3. support parts at their pins
    sups = [p for p in parts.values() if p.kind == "support"]
    sups.sort(key=lambda p: (p.anchor[0], p.anchor[1]))
    for p in sups:
        x, y, rot = _support_spot(p, parts, room, None)
        spot = _spiral(p, room, x, y, rot, step=0.1, max_r=6.0) or _spiral(p, room, x, y, rot)
        if spot is None:
            p.x, p.y, p.rot = p.x0, p.y0, p.rot0
        else:
            p.x, p.y, p.rot = spot[0], spot[1], rot
        p.why = f"at {p.anchor[0]} pin {parts[p.anchor[0]].pads[p.anchor[1]][3]}"
        room.put(p)
    # 4. annealing: moves, turns and swaps that shorten the connections
    n_mov = sum(1 for p in parts.values() if not p.fixed)
    _anneal(parts, room, cost, iters or min(60000, 400 * n_mov + 2000), seed, max_step=LOCAL_STEP if local else None)
    _rows(parts, room)
    for p in parts.values():                             # on the grid
        if p.fixed:
            continue
        gx, gy = round(p.x / GRID) * GRID, round(p.y / GRID) * GRID
        room.take(p)
        if room.free(p, p.bbox(gx, gy)):
            p.x, p.y = gx, gy
        room.put(p)
    after = cost.total()
    moves = []
    for p in parts.values():
        if p.fixed:
            continue
        if abs(p.x - p.x0) < 1e-6 and abs(p.y - p.y0) < 1e-6 and (p.rot - p.rot0) % 360 == 0:
            continue
        why = p.why or ("where its connections are shortest" if p.kind == "main" else "beside the parts it connects to")
        moves.append({"op": "move", "ref": p.ref, "x": round(p.x, 4), "y": round(p.y, 4), "rot": round(p.rot % 360, 3),
                      "why": why})
    log(f"placement: {len(moves)} parts moved; wire length {before:.0f} -> {after:.0f} mm")
    return {"moves": moves, "cost_before": round(before, 1), "cost_after": round(after, 1),
            "parts": {"fixed": sum(1 for p in parts.values() if p.fixed), "main": len(mains), "support": len(sups)}}


def main(argv):
    import json
    from . import env
    from .pcb import client
    p = env.project()
    refs = None
    if "--refs" in argv:
        refs = argv[argv.index("--refs") + 1].split(",")
    r = arrange(p, refs=refs, scramble="--scramble" in argv, log=print)
    if "--apply" in argv and r["moves"]:
        ops = [{k: v for k, v in m.items() if k != "why"} for m in r["moves"]]
        res = client.apply(p, ops, live="auto")
        print("applied" if res.get("ok") else f"not applied: {res}")
        from . import placeplan
        placeplan.set_why(p, {m["ref"]: m["why"] for m in r["moves"]}, None, "solver")
    else:
        print(json.dumps({k: v for k, v in r.items() if k != "moves"}))
        for m in r["moves"][:40]:
            print(f"  {m['ref']}: ({m['x']}, {m['y']}) {m['rot']} deg -- {m['why']}")
    return 0
