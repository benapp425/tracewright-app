"""Placement by a solver, the way a person lays a board out. Claude decides the groups and the rules (what stays near which
pin, at which edge, on which side: hardware/<board>/placement-plan.json); the solver puts the parts down.

  1. The fixed parts stay: locked ones, connectors and holes, the parts the placement plan's "fixed" stage placed, and
     any named in `keep`.
  2. A first place for the rest. A part that already stands on the board starts there. The main parts (chips, modules,
     regulators, large passives) start where their connections pull them; their support parts at the pins they serve, by
     recipe: a decoupling capacitor at its supply pin with its other pad turned away from the chip, a pull-up or series
     resistor at its pin, a crystal's load capacitors at the crystal.
  3. Then everything that may move is moved, turned and swapped a few hundred thousand times (place.c), several runs side by
     side, and the best kept: short connections, the plan's rules, a capacitor at each supply pin, no overlaps, parts in
     their floorplan block, and the ways between the chips left open for their tracks.
  4. Nothing overlaps at the end: a part still in another's way goes to the nearest free spot (courtyards SPACING apart,
     on the board, out of keep-outs).
  5. Tidied as by hand: parts nearly in line are put in line, and every part is snapped to a 0.05 mm grid.

    arrange(project, refs=None, keep=(), scramble=False) -> {"moves": [{op, ref, x, y, rot, why}], "cost_before",
                                                            "cost_after", "parts", "rules": [those it could not keep]}
    ./tw place [--apply] [--refs C1,C2,...] [--scramble]
"""
import collections, ctypes, math, os, random, re, time

from . import geom

SPACING = 0.2           # mm between courtyards
EDGE = 0.5              # mm from the board's edge to a courtyard
GRID = 0.05             # mm: positions snapped to it
SAT_GAP = 0.25          # mm between a support part's courtyard and its chip's
CONN = re.compile(r"^(J|P|CN|X|XS|USB|CONN|SW|BT|H|MH|TP|FID)\d", re.I)
PASSIVE = re.compile(r"^(R|C|L|FB|D|LED|Y|RN|CN|F)\d", re.I)
GROUND = re.compile(r"^(/)?(GND|AGND|DGND|PGND|SGND|VSS|0V)\b", re.I)
LIGHT = re.compile(r"(^|[:_])LED", re.I)
BIG_NET = 24            # nets with more pins than this (supplies) do not pull parts together
SUP_MM = 1.5            # a support part's pad may sit this far from the pin it serves at no cost ...
SUP_K = 15.0            # ... and costs this much a millimetre beyond
DEC_MM = 2.5            # a chip's supply pin wants a capacitor of its net this near (pad to pad) ...
DEC_K = 25.0            # ... and costs this much a millimetre beyond
HALO_BASE = 0.4         # mm kept clear round a chip's courtyard for its tracks to get out ...
HALO_PER_PIN = 0.02     # ... and this much more for each of its pins
HALO_MAX = 2.5          # ... up to this
LOCAL_STEP = 2.0        # mm: how far the first moves reach when improving a board that is already placed
FAR_STEP = 8.0          # ... and when parts have yet to find their place
NEAR_K = 30.0           # a millimetre beyond a "near", "away" or "together" rule of the placement plan
FACE_K = 0.6            # a support part's pad pulled to its pin (turns the part the right way round)
HOLD_K = 0.4            # a part that stood on the board already: a millimetre moved must gain this much
CHAN_TILE = 1.0         # mm: the tiles the room for tracks is counted on
CHAN_USE = 0.55         # of a tile's width in tracks, what vias and bends leave
CHAN_K = 2.5            # a track too many through a tile costs this many millimetres of wire
SHORT_K = {"switch": 4.0, "clock": 2.5, "pair": 2.0, "fast": 1.5}    # nets worth keeping shorter than others
HOT, WARM = 40.0, 2.0   # millimetres of wire a move may cost at first: parts finding their place, a placement improved
RUNS = 4                # runs side by side, each from its own seed
STEPS = (16000, 200_000, 2_400_000)    # moves tried a part, at least, at most
ROW_K = 1.5             # a small part in line with a like one beside it: worth this many millimetres of wire
LATTICE = 0.25          # mm: small parts stand on this grid while the solver works
ALIGN_MM = 0.7          # parts whose centres are this near being in line are put in line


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
    def sheet(r):
        return ((nl.parts.get(r) or {}).get("sheet") if nl is not None else "") or ""

    def rank(ref, k, r):
        q = parts[ref]
        num = str(q.pads[k][3])
        typ = (nl.pin_type(ref, num) if nl is not None else "") or ""
        cap = r[:1].upper() == "C"
        # the same sheet first (what was drawn together belongs together); chips before connectors; then the pins of the rail shared out (a regulator's output gets its capacitor as
        # well as the chip it feeds); then supply pins (in or out) before signal pins
        return (0 if sheet(ref) == sheet(r) else 1, 1 if CONN.match(ref) else 0, 0 if ref[:1].upper() == "U" else 1, used[(ref, k)],
                0 if (not cap or typ in ("power_in", "power_out")) else 1)
    near = {}
    for c in _asked(plan):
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
                    cand.append((-1, 0, 0, 0, 0, ref, ks[0]))
        mine = {pd[2] for pd in p.pads if pd[2] and not GROUND.match(pd[2].rsplit("/", 1)[-1])}
        if not cand and r[:1].upper() == "R":                # a light's resistor stands beside the light
            cand = [(-1, 0, 0, 0, 0, ref, k) for net in mine for ref, k in nets_all.get(net, []) if LIGHT.search(parts[ref].fp.lib_id)
                    and re.match(r"^(D|LED)\d", ref) and len(nets_all[net]) == 2]
        if not cand:
            for net in mine:
                for ref, k in nets_all.get(net, []):
                    if ref in mains and ref != r:
                        cand.append(rank(ref, k, r) + (ref, k))
        if cand:
            ref, k = min(cand)[-2:]
            used[(ref, k)] += 1
            p.kind, p.anchor = "support", (ref, k)


# ----------------------------------------------------------------------------- the board's room
class Ground:
    """The cells no part may stand on: off the board, within EDGE of its outline or a hole, or in a keep-out. As summed
    areas, so a box is checked with four look-ups."""

    def __init__(self, outline, holes, keep=(), res=0.1):
        import numpy as np
        xs, ys = [q[0] for q in outline], [q[1] for q in outline]
        self.res = res = max(res, max(max(xs) - min(xs), max(ys) - min(ys)) / 2500)
        self.x0, self.y0 = min(xs) - res, min(ys) - res
        self.nx = int(math.ceil((max(xs) - self.x0) / res)) + 1
        self.ny = int(math.ceil((max(ys) - self.y0) / res)) + 1
        bad = ~self._inside(np, outline)
        for h in holes:
            if len(h) > 2:
                bad |= self._inside(np, h)
        reach = EDGE                                      # a cell stands for its middle
        for loop in [outline] + list(holes):
            for a, b in zip(loop, list(loop[1:]) + [loop[0]]):
                i0 = max(0, int((min(a[0], b[0]) - reach - self.x0) / res)); i1 = min(self.nx, int((max(a[0], b[0]) + reach - self.x0) / res) + 2)
                j0 = max(0, int((min(a[1], b[1]) - reach - self.y0) / res)); j1 = min(self.ny, int((max(a[1], b[1]) + reach - self.y0) / res) + 2)
                if i1 <= i0 or j1 <= j0:
                    continue
                X = self.x0 + (np.arange(i0, i1) + 0.5) * res
                Y = (self.y0 + (np.arange(j0, j1) + 0.5) * res)[:, None]
                dx, dy = b[0] - a[0], b[1] - a[1]
                L2 = dx * dx + dy * dy
                t = np.clip(((X - a[0]) * dx + (Y - a[1]) * dy) / L2, 0, 1) if L2 > 1e-12 else 0.0
                bad[j0:j1, i0:i1] |= (X - a[0] - t * dx) ** 2 + (Y - a[1] - t * dy) ** 2 < reach * reach
        for k in keep:
            i0, i1 = max(0, int(round((k[0] - self.x0) / res))), min(self.nx, int(round((k[2] - self.x0) / res)))
            j0, j1 = max(0, int(round((k[1] - self.y0) / res))), min(self.ny, int(round((k[3] - self.y0) / res)))
            if i1 > i0 and j1 > j0:
                bad[j0:j1, i0:i1] = True
        self.sum = np.zeros((self.ny + 1, self.nx + 1), np.int32)
        self.sum[1:, 1:] = bad.cumsum(0).cumsum(1)

    def _inside(self, np, poly):
        """The cells whose middle is inside a polygon (even-odd)."""
        out = np.zeros((self.ny, self.nx), bool)
        Y = self.y0 + (np.arange(self.ny) + 0.5) * self.res
        X = self.x0 + (np.arange(self.nx) + 0.5) * self.res
        for (ax, ay), (bx, by) in zip(poly, list(poly[1:]) + [poly[0]]):
            if ay == by:
                continue
            for j in np.nonzero((ay > Y) != (by > Y))[0]:
                out[j] ^= X < ax + (Y[j] - ay) * (bx - ax) / (by - ay)
        return out

    def any(self, b):
        """Does the box touch such a cell (or reach past the board altogether)?"""
        if b[0] < self.x0 or b[1] < self.y0 or b[2] > self.x0 + self.nx * self.res or b[3] > self.y0 + self.ny * self.res:
            return True
        i0, j0 = max(0, int(math.floor((b[0] - self.x0) / self.res + 0.5))), max(0, int(math.floor((b[1] - self.y0) / self.res + 0.5)))
        i1, j1 = min(self.nx, int(math.ceil((b[2] - self.x0) / self.res - 0.5))), min(self.ny, int(math.ceil((b[3] - self.y0) / self.res - 0.5)))
        S = self.sum
        return i1 > i0 and j1 > j0 and bool(S[j1, i1] - S[j0, i1] - S[j1, i0] + S[j0, i0])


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
        self._ground = None

    def on_board(self, b):
        """Is the box on the board, EDGE clear of its outline and of its holes?"""
        if self.ol is None:
            return True
        x0, y0, x1, y1 = b
        if x0 < self.bb[0] + EDGE - 1e-6 or y0 < self.bb[1] + EDGE - 1e-6 or x1 > self.bb[2] - EDGE + 1e-6 or y1 > self.bb[3] - EDGE + 1e-6:
            return False
        return not self.ground.any(b)

    @property
    def ground(self):
        if self._ground is None:
            self._ground = Ground(self.ol, self.holes, self.keep)
        return self._ground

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


# ----------------------------------------------------------------------------- the solver's core (place.c)
def _lib():
    from . import native
    L = native.load("place.c")
    if L is not None and not getattr(L, "ready", False):
        c = ctypes
        P = c.c_void_p
        L.tw_place.restype = c.c_long
        L.tw_place.argtypes = ([c.c_int] + [P] * 12 + [c.c_int] + [P] * 4 + [c.c_int] + [P] * 7 + [c.c_double]
                               + [c.c_int] * 2 + [c.c_double] * 3 + [P] * 2 + [c.c_int] * 2 + [c.c_double] * 6
                               + [c.c_double] * 2 + [c.c_long, c.c_uint64] + [c.c_double] * 4 + [P] * 2)
        L.ready = True
    return L


def _asked(plan):
    """The placement plan's rules as the solver takes them: where the user or Claude says how near a part belongs, the
    schematic's own guess for it is left out; so is a guess that ties a small part to another small part."""
    cs = plan.get("constraints") or []
    told = {c.get("ref") for c in cs if c.get("kind") == "near" and c.get("by") != "script"}
    return [c for c in cs if not (c.get("kind") == "near" and c.get("by") == "script"
                                  and (c.get("ref") in told or PASSIVE.match(str(c.get("to") or ""))))]


def _rules(parts, nets_all, plan, supply):
    """The solver's terms: [(kind, d0, k, [(point, point)])], a point a pad (ref, pad index) or a part's centre (ref, None).
    kind 0: the nearest pair no further than d0, 1: no nearer, 2: the furthest pair no further."""
    size = lambda p: 0.25 * ((p.box[2] - p.box[0]) + (p.box[3] - p.box[1]))
    free = lambda *refs: any(r in parts and not parts[r].fixed for r in refs)
    out, asked = [], _asked(plan)
    for c in asked:
        try:
            if c["kind"] == "near":
                p, (ref, _, pin) = parts[c["ref"]], str(c["to"]).partition(".")
                q = parts[ref]
                if not free(p.ref, ref):
                    continue
                ks = [k for k, pd in enumerate(q.pads) if not pin or str(pd[3]) == pin]
                if ks and len(p.pads) and len(ks) * len(p.pads) <= 1200:
                    same = [(a, b) for a in range(len(p.pads)) for b in ks if pin and p.pads[a][2] and p.pads[a][2] == q.pads[b][2]]
                    pairs = [((p.ref, a), (ref, b)) for a, b in same or [(a, b) for a in range(len(p.pads)) for b in ks]]
                else:
                    pairs = [((p.ref, None), (ref, None))]
                out.append((0, float(c.get("max_mm", 3)), NEAR_K, pairs))
            elif c["kind"] == "away":
                for a in [c["ref"]] if c.get("ref") else c.get("refs") or []:
                    for b in c.get("from") or []:
                        if a in parts and b in parts and a != b and free(a, b):
                            out.append((1, float(c.get("min_mm", 5)) + size(parts[a]) + size(parts[b]), NEAR_K, [((a, None), (b, None))]))
            elif c["kind"] == "together":
                ps = [r for r in c.get("refs") or [] if r in parts]
                if len(ps) > 1 and free(*ps):
                    big = sorted((size(parts[r]) for r in ps), reverse=True)
                    out.append((2, float(c.get("max_mm", 15)) + big[0] + big[1], NEAR_K / 2,
                                [((a, None), (b, None)) for i, a in enumerate(ps) for b in ps[i + 1:]]))
        except (KeyError, ValueError, TypeError):
            continue
    fed = {(ref, k) for ref, k, _ in supply}
    limit = {c["ref"]: float(c.get("max_mm") or 3) for c in asked if c.get("kind") == "near" and c.get("ref")}
    for p in parts.values():
        if p.anchor and free(p.ref, p.anchor[0]):         # a support part at its pin, its pad on that net towards it
            net = parts[p.anchor[0]].pads[p.anchor[1]][2]
            ks = [k for k, pd in enumerate(p.pads) if pd[2] == net] or list(range(len(p.pads)))
            pairs = [((p.ref, k), p.anchor) for k in ks]
            cap = p.ref[:1].upper() == "C"
            if p.ref in limit:
                d0, k_ = max(SUP_MM, 0.5 * limit[p.ref]), SUP_K / 2
            else:                                         # a capacitor close to its pin; a pull-up or a series resistor near it
                d0, k_ = (SUP_MM, SUP_K) if cap and (p.anchor in fed) else (4.0, 3.0)
            out.append((0, d0, k_, pairs))
            out.append((0, 0.0, FACE_K, pairs))
    caps = collections.defaultdict(list)
    for r, p in parts.items():
        if r[:1].upper() == "C" and r[1:2].isdigit():
            for k, pd in enumerate(p.pads):
                if pd[2]:
                    caps[pd[2]].append((r, k))
    for ref, k, net in supply:
        if caps.get(net) and free(ref, *(c for c, _ in caps[net])):
            out.append((0, DEC_MM, DEC_K, [(c, (ref, k)) for c in caps[net]]))
    return out


def _weights(project, board, nets):
    """{net: weight}: a switching node, a clock or a pair is worth keeping shorter than an ordinary signal."""
    try:
        from .nettypes import from_board
        kinds = from_board(board, getattr(project, "cfg", None))
    except Exception:
        kinds = {}
    out = {}
    for n in nets:
        k = (kinds.get(n) or {}).get("kind")
        if re.search(r"(^|[_/])(SW\d?|LX\d?|PH|SWITCH|BOOT|BST)$", n.rsplit("/", 1)[-1], re.I):
            k = "switch"
        out[n] = SHORT_K.get(k, 1.0)
    return out


def _tracks(project, board):
    """(tracks a millimetre of an outer layer holds, layers for tracks besides the outer two)."""
    pitch, inner = 0.4, 0
    try:
        from . import stackup
        inner = max(0, len(stackup.routing_layers(stackup.get(getattr(project, "cfg", None) or {}), board.copper)) - 2)
        import json
        with open(os.path.splitext(project.pcb)[0] + ".kicad_pro", encoding="utf-8") as f:
            base = json.load(f)["net_settings"]["classes"][0]
        pitch = max(0.15, float(base["track_width"]) + float(base["clearance"]))
    except Exception:
        pass
    return 1.0 / pitch, inner


def _solve(project, board, parts, nets, room, rules, fresh, regions, seed=1, iters=None, stop=None, T0=None, wall=3.0):
    """Runs of place.c side by side, each from its own seed, on threads; the parts take the best one's places. Returns its
    figures, or None when there is no compiled core."""
    import numpy as np
    from concurrent.futures import ThreadPoolExecutor
    L = _lib()
    order = list(parts.values())
    movable = sum(1 for p in order if not p.fixed)
    if L is None or not movable:
        return None
    at = {p.ref: i for i, p in enumerate(order)}
    n = len(order)
    quarter = lambda f: np.array([[f(p, 90 * q) for q in range(4)] for p in order], np.float32)
    box = quarter(lambda p, d: p._bbox(0, 0, p.rot + d))
    pstart = np.cumsum([0] + [len(p.pads) for p in order]).astype(np.int32)
    pxy = np.array([[p.pad_xy(k, 0, 0, p.rot + 90 * q) for q in range(4)] for p in order for k in range(len(p.pads))] or
                   np.zeros((0, 4, 2)), np.float32)
    names = sorted(nets)
    num = {e: i for i, e in enumerate(names)}
    pnet = np.array([num.get(pd[2], -1) for p in order for pd in p.pads], np.int32)
    nstart = np.cumsum([0] + [len(nets[e]) for e in names]).astype(np.int32)
    npads = np.array([pstart[at[r]] + k for e in names for r, k in nets[e]], np.int32)
    w = _weights(project, board, names)
    nw = np.array([w[e] for e in names], np.float32)
    pt = lambda q: int(pstart[-1]) + at[q[0]] if q[1] is None else int(pstart[at[q[0]]]) + q[1]
    tkind = np.array([t[0] for t in rules], np.int32)
    td0, tk = np.array([t[1] for t in rules], np.float32), np.array([t[2] for t in rules], np.float32)
    tstart = np.cumsum([0] + [len(t[3]) for t in rules]).astype(np.int32)
    ta = np.array([pt(a) for t in rules for a, _ in t[3]], np.int32)
    tb = np.array([pt(b) for t in rules for _, b in t[3]], np.int32)
    flags = np.array([(0 if p.fixed else 1) | (2 if p.side == "B" else 0) | (4 if p.tht else 0) | (0 if p.fixed else 8)
                      for p in order], np.uint8)
    row = np.array([len(p.pads) <= 3 and max(p.box[2] - p.box[0], p.box[3] - p.box[1]) < 5.0 for p in order], np.uint8)
    grow = np.array([getattr(p, "grow", 0.0) or 0.0 for p in order], np.float32)
    anc = np.array([at[p.anchor[0]] if p.anchor and p.anchor[0] in at else -1 for p in order], np.int32)
    hold = np.array([0.0 if p.fixed or p.ref in fresh else HOLD_K for p in order], np.float32)
    big = 1e6
    zone = np.array([_zone(p, regions.get(p.ref)) or (-big, -big, big, big) for p in order], np.float32)
    kinds = {}
    cls = np.array([-1 if p.fixed else kinds.setdefault((p.fp.lib_id, p.side), len(kinds)) for p in order], np.int32)
    G = room.ground if room.ol is not None else None
    bb = room.bb if room.ol is not None else (min(p.x for p in order) - 20, min(p.y for p in order) - 20,
                                              max(p.x for p in order) + 20, max(p.y for p in order) + 20)
    tile = max(CHAN_TILE, max(bb[2] - bb[0], bb[3] - bb[1]) / 250)
    cx, cy = int((bb[2] - bb[0]) / tile) + 1, int((bb[3] - bb[1]) / tile) + 1
    per, inner = _tracks(project, board)
    cap = CHAN_USE * per * tile
    lo, floor_, most = STEPS
    iters = int(min(most, max(floor_, lo * movable))) if iters is None else iters
    T0 = T0 or (HOT if fresh else WARM)
    halt = np.zeros(1, np.int32)
    ptr = lambda a: a.ctypes.data

    def one(sd):
        x, y = np.array([p.x for p in order], np.float64), np.array([p.y for p in order], np.float64)
        rot, stats = np.zeros(n, np.int32), np.zeros(6)
        L.tw_place(n, ptr(x), ptr(y), ptr(rot), ptr(flags), ptr(row), ptr(box), ptr(grow), ptr(anc), ptr(hold), ptr(cls), ptr(pstart),
                   ptr(pxy), len(names), ptr(pnet), ptr(nstart), ptr(npads), ptr(nw), len(rules), ptr(tkind), ptr(td0), ptr(tk),
                   ptr(tstart), ptr(ta), ptr(tb), ptr(zone), SPACING,
                   G.nx if G else 0, G.ny if G else 0, G.x0 if G else 0, G.y0 if G else 0, G.res if G else 1,
                   ptr(G.sum) if G else None, ptr(G.sum) if G else None, cx, cy, bb[0], bb[1], tile, cap, cap * inner,
                   CHAN_K * tile, ROW_K, LATTICE, iters, sd, T0, 0.02, FAR_STEP if fresh else LOCAL_STEP, wall,
                   ptr(halt), ptr(stats))
        return stats[0] + stats[1] + 60 * stats[2] + stats[3], sd, x, y, rot, stats

    with ThreadPoolExecutor(min(RUNS, os.cpu_count() or 2)) as ex:
        jobs = [ex.submit(one, seed * 1000 + k) for k in range(RUNS if iters else 1)]
        while not all(j.done() for j in jobs):
            time.sleep(0.02)
            if stop is not None and stop.is_set():
                halt[0] = 1
        best = min((j.result() for j in jobs), key=lambda r: r[:2])
    _, _, x, y, rot, stats = best
    for i, p in enumerate(order):
        if not p.fixed:
            p.x, p.y, p.rot = float(x[i]), float(y[i]), (p.rot + 90 * int(rot[i])) % 360
    return {"total": round(best[0], 1), "wire": round(stats[0], 1), "rules": round(stats[1], 1), "clash": round(stats[2], 2),
            "channels": round(stats[3], 1)}


def _zone(p, rect):
    """Where a part's origin may be so that the part stays inside its floorplan block (the block's middle when it is too
    big for it)."""
    if not rect:
        return None
    b = p._bbox(0, 0)
    x0, x1, y0, y1 = rect[0] - b[0], rect[2] - b[2], rect[1] - b[1], rect[3] - b[3]
    if x1 < x0:
        x0 = x1 = (x0 + x1) / 2
    if y1 < y0:
        y0 = y1 = (y0 + y1) / 2
    return x0, y0, x1, y1


def _legal(parts, room):
    """Every movable part on a free spot, the largest first: where the solver left it when that is free, else the nearest."""
    todo = sorted((p for p in parts.values() if not p.fixed), key=lambda p: -(p.box[2] - p.box[0]) * (p.box[3] - p.box[1]))
    for p in todo:
        gx, gy = round(p.x / GRID) * GRID, round(p.y / GRID) * GRID
        for x, y in ((gx, gy), (p.x, p.y)):
            if room.free(p, p.bbox(x, y)):
                p.x, p.y = x, y
                break
        else:
            spot = _spiral(p, room, gx, gy, p.rot, step=2 * GRID, max_r=6.0) or _spiral(p, room, gx, gy, p.rot, step=0.5)
            if spot is None and room.on_board(p._bbox(p.x0, p.y0, p.rot0)):
                p.x, p.y, p.rot = p.x0, p.y0, p.rot0
            elif spot is not None:
                p.x, p.y = spot
        room.put(p)


def _align(parts, room, cost):
    """Parts nearly in line are put in line, as a person does: for each small part, the nearest neighbours on its side of the
    board whose centre is within ALIGN_MM of its own along x or y; it moves onto their line when the spot is free and the
    connections are no longer for it (a little longer is a fair price for a row)."""
    small = [p for p in parts.values() if not p.fixed and len(p.pads) <= 8]
    for axis in (0, 1, 0, 1):
        done = set()
        for p in sorted(small, key=lambda q: (q.x, q.y) if axis else (q.y, q.x)):
            c = (p.x, p.y)
            best = None
            for q in parts.values():
                if q is p or q.side != p.side or len(q.pads) > 8 or (q.kind == "main" and q.fixed and len(q.pads) > 4):
                    continue
                d = (q.x, q.y)
                off, along = d[axis] - c[axis], abs(d[1 - axis] - c[1 - axis])
                if 1e-6 < abs(off) <= ALIGN_MM and along <= 6.0 and (q.ref in done or q.fixed or best is None):
                    k = (0 if q.ref in done or q.fixed else 1, along)
                    if best is None or k < best[0]:
                        best = (k, d[axis])
            if best is None:
                continue
            x, y = (best[1], p.y) if axis == 0 else (p.x, best[1])
            before, was = cost.local([p.ref]), (p.x, p.y)
            room.take(p)
            if room.free(p, p.bbox(x, y)):
                p.x, p.y = x, y
                if cost.local([p.ref]) > before + 1.0:
                    p.x, p.y = was
                else:
                    done.add(p.ref)
            room.put(p)


def _broken(parts, plan):
    """The placement plan's rules this placement does not keep, each as a line of text with what it measures."""
    from . import placeplan

    class Fp:                                            # a part where the solver put it, for placeplan's own measure
        def __init__(self, p):
            self.ref, self.side, self._b = p.ref, p.side, p._bbox()
            self.pads = [type("Pad", (), {"num": pd[3], "x": q[0], "y": q[1]}) for pd, q in ((pd, p.pad_xy(k)) for k, pd in enumerate(p.pads))]

        def bbox(self):
            return self._b
    b = type("Placed", (), {"footprints": {r: Fp(p) for r, p in parts.items()}, "outline": None})
    out = []
    for e in placeplan.evaluate(b, plan):
        if e["ok"] is False and e["text"] not in out:
            out.append(e["text"])
    return out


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
    r = arrange(project, refs=refs, keep=keep, log=log, **kw)
    # a placement improved is held against the board as it was; parts still in a heap beside the board say nothing
    base = plan_check(project, [])[0] if not r["fresh"] else None
    over, hot = plan_check(project, r["moves"])
    r["plan_over"], r["plan_over_before"] = over, base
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
            if over2 is not None and over2 < 0.9 * over and len(r2["rules"]) <= len(r["rules"]) + 1:
                r, over = r2, over2
    if base is not None and over is not None and over > 1.05 * base + 1:      # harder to route than as it was: keep the board
        log(f"placement: the solver's placement asks more of the channels ({over:.0f} over) than the board as it is "
            f"({base:.0f}); kept as it is")
        return {**r, "moves": [], "cost_after": r["cost_before"], "plan_over": base, "plan_over_before": base,
                "kept": "the placement as it is routes more easily"}
    return r


class Job:
    """One placement to work out: the board's parts, nets, rules and room, read once."""

    def __init__(self, project, refs=None, keep=(), board=None, grow=None):
        from .board import Board
        from . import placeplan, floorplan as fpmod
        from .route.driver import plane_nets
        self.project = project
        self.board = b = board or Board.load(project.pcb)
        self.plan = plan = placeplan.load(project)
        nl = self._netlist(project)
        self.parts = parts = _parts(b, set(keep), plan, set(refs) if refs else None)
        for p in parts.values():                         # room round a chip for its tracks to get out: more pins, more room
            n = len(p.pads)
            if not p.fixed and n >= 6 and not PASSIVE.match(p.ref):
                p.grow = min(HALO_MAX, HALO_BASE + n * HALO_PER_PIN)
        for r, g in (grow or {}).items():
            if r in parts and not parts[r].fixed:
                parts[r].grow = (getattr(parts[r], "grow", 0.0) or 0.0) + g
        nets_all = collections.defaultdict(list)
        for p in parts.values():
            for k, pd in enumerate(p.pads):
                if pd[2]:
                    nets_all[pd[2]].append((p.ref, k))
        self.nets = _nets(parts, set(plane_nets(b)))
        _supports(parts, nets_all, plan, nl)
        supply = self._supply(nl, parts)
        self.cost = Cost(parts, self.nets, plan, supply)
        # the floorplan's blocks: a part named on a block stays inside its rectangle
        self.regions, keepouts = {}, []
        fp = fpmod.load(project)
        if fp:
            pl = fpmod.placed(fp, fpmod.origin_for(b))
            for blk in pl.get("blocks") or []:
                for r in str(blk.get("ref") or "").replace(",", " ").split():
                    if r in parts and blk.get("rect"):
                        self.regions[r] = tuple(blk["rect"])
            keepouts = [tuple(k["rect"]) for k in pl.get("keepouts") or [] if k.get("rect")]
        self.room = Room(b, parts, keepouts)
        for p in parts.values():
            if p.fixed:
                self.room.put(p)
        self.rules = _rules(parts, nets_all, plan, supply)

    @staticmethod
    def _netlist(project):
        import glob
        from .netlist import Netlist
        try:
            f = sorted(glob.glob(os.path.join(project.build, "*.net")))
            return Netlist.load(f[0]) if f else None
        except Exception:
            return None

    @staticmethod
    def _supply(nl, parts):
        """[(chip, pad index, net)] of the supply pins that want a capacitor."""
        if nl is None:
            return []
        try:
            from .checks.power import power_pins
            pins = power_pins(nl, set())
        except Exception:
            return []
        return [(ref, k, pd[2]) for ref, pin, net in pins if ref in parts and not GROUND.match(net.rsplit("/", 1)[-1])
                for k, pd in enumerate(parts[ref].pads) if str(pd[3]) == str(pin) and pd[2]]

    def solve(self, fresh, seed=1, iters=None, stop=None, wall=3.0):
        return _solve(self.project, self.board, self.parts, self.nets, self.room, self.rules, fresh, self.regions, seed, iters,
                      stop, wall=wall)

    def figures(self):
        """What the placement as it stands costs, by the solver's own measure (None without the compiled core)."""
        return self.solve(set(), iters=0)

    def lift(self):
        for p in self.parts.values():
            if not p.fixed:
                self.room.take(p)


def arrange(project, refs=None, keep=(), scramble=False, iters=None, seed=1, board=None, log=lambda m: None, grow=None, stop=None):
    """The placement the solver would make (nothing changes on the board): {"moves", "cost_before", "cost_after", "rules":
    [the plan's rules it does not keep], ...}. grow: {ref: mm} more room kept round those parts (the route plan found their
    surroundings crowded); stop: a threading.Event that ends it early with what it has."""
    job = Job(project, refs, keep, board, grow)
    parts, room, cost = job.parts, job.room, job.cost
    start = job.figures()
    before = start["total"] if start else cost.total()
    if scramble:                                         # start from nothing: every movable part at the board's centre
        rnd = random.Random(seed)
        for p in parts.values():
            if not p.fixed:
                p.x = (room.bb[0] + room.bb[2]) / 2 + rnd.uniform(-1, 1)
                p.y = (room.bb[1] + room.bb[3]) / 2 + rnd.uniform(-1, 1)
    # a first place. A part that stands on the board keeps it (someone put it there for a reason); the others start where
    # their connections pull them, support parts at their pins
    fresh = {r for r, p in parts.items() if not p.fixed and (scramble or not room.on_board(p._bbox()))}
    _pull(parts, job.nets, job.regions, only=fresh)
    mains = [p for p in parts.values() if p.kind == "main"]
    sups = sorted((p for p in parts.values() if p.kind == "support"), key=lambda p: (p.anchor[0], p.anchor[1]))
    for p in sups:
        x, y, rot = _support_spot(p, parts, room, None)
        if p.ref in fresh:
            p.x, p.y, p.rot = x, y, rot
        p.why = f"at {p.anchor[0]} pin {parts[p.anchor[0]].pads[p.anchor[1]][3]}"
    # then every part moved, turned and swapped until nothing gets better
    got = job.solve(fresh, seed, iters, stop)
    _legal(parts, room)
    if got is not None and fresh:                        # what had to make way is settled in among the others
        job.solve(set(), seed, iters, stop, wall=150.0)
        job.lift()
        _legal(parts, room)
    if got is None:                                      # no compiled core here: the same by plain Python, less of it
        n_mov = sum(1 for p in parts.values() if not p.fixed)
        _anneal(parts, room, cost, iters or min(60000, 400 * n_mov + 2000), seed, max_step=None if fresh else LOCAL_STEP)
        _rows(parts, room)
    _align(parts, room, cost)
    end = job.figures()
    after = end["total"] if end else cost.total()
    moves = []
    for p in parts.values():
        if p.fixed or (abs(p.x - p.x0) < 1e-6 and abs(p.y - p.y0) < 1e-6 and (p.rot - p.rot0) % 360 == 0):
            continue
        why = p.why or ("where its connections are shortest" if p.kind == "main" else "beside the parts it connects to")
        moves.append({"op": "move", "ref": p.ref, "x": round(p.x, 4), "y": round(p.y, 4), "rot": round(p.rot % 360, 3),
                      "why": why})
    log(f"placement: {len(moves)} parts moved; {before:.0f} -> {after:.0f}")
    return {"moves": moves, "cost_before": round(before, 1), "cost_after": round(after, 1), "rules": _broken(parts, job.plan),
            "figures": end, "fresh": len(fresh), "parts": {"fixed": sum(1 for p in parts.values() if p.fixed), "main": len(mains), "support": len(sups)}}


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
