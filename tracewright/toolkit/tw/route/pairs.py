"""A differential pair drawn at its own gap. The grid router lays the two halves side by side on its 0.1 mm grid, each a
full clearance from the other, so a pair meant to run 0.15 mm apart ends up at 0.3 or more -- and the impedance its widths
were worked out for is gone. Here one half is slid over: where the two run together it takes the other's own line, moved
across by exactly the width and the gap, corners and all, with a 45-degree step in and out at the ends. The other half,
the vias and the pads stay where they are. What it moves into is the strip between the two, and every new piece is still
measured against all the copper near it.

    new = tighten(mine, theirs, gap, clear)     mine, theirs: (points, width) on one layer; None when nothing is gained
    Copper(...)                                 the board's copper, for `clear`
"""
import collections, math

from .. import geom

REACH = 0.75          # mm: how much further apart than the gap two halves may run and still be brought together
WORTH = (1.5, 1.5)    # mm of a run worth moving, and mm it must bring together for each extra 45-degree corner
STRICT = (0.8, 0.4)   # the same where the board has a rule for the widest gap: the short stretch beside a via counts too
EPS = 1e-4


class Copper:
    """Copper by layer in tiles of a few millimetres, to ask what a new track would come near."""
    TILE = 4.0

    def __init__(self):
        self.t = collections.defaultdict(list)

    def add(self, layer, kind, shape, half, net, cl):
        """kind 'seg' (a, b), 'dot' (centre) or 'poly' (points); half: its half width or radius; cl: its clearance."""
        pts = shape if kind != "dot" else [shape]
        x0, y0, x1, y1 = geom.bbox(pts)
        it = (kind, shape, half, net, cl, (x0 - half, y0 - half, x1 + half, y1 + half))
        for k in self._tiles(layer, it[5], 0.0):
            self.t[k].append(it)

    def _tiles(self, layer, box, m):
        T = self.TILE
        for i in range(int((box[0] - m) // T), int((box[2] + m) // T) + 1):
            for j in range(int((box[1] - m) // T), int((box[3] + m) // T) + 1):
                yield layer, i, j

    def clear(self, layer, a, b, half, net, cl, mate=None, gap=None):
        """Is a track a-b of `net` far enough from everything? The mate's tracks at `gap`, all else at its clearance."""
        box = geom.bbox([a, b])
        seen = set()
        for k in self._tiles(layer, box, half + 1.5):
            for it in self.t.get(k, ()):
                if id(it) in seen or it[3] == net:
                    continue
                seen.add(id(it))
                kind, sh, h, n2, c2, bb = it
                need = gap if n2 == mate and kind == "seg" and gap is not None else max(cl, c2)
                m = need + half
                if bb[0] > box[2] + m or bb[2] < box[0] - m or bb[1] > box[3] + m or bb[3] < box[1] - m:
                    continue
                d = geom.seg_seg_dist(a, b, *sh) if kind == "seg" else geom.seg_point_dist(sh, a, b) if kind == "dot" else \
                    min(geom.poly_dist(a, sh), geom.poly_dist(b, sh), min(geom.seg_seg_dist(a, b, p, q) for p, q in zip(sh, sh[1:] + sh[:1])))
                if d - half - h < need - EPS:
                    return False
        return True


# ---------------------------------------------------------------- lines
def _along(pts):
    s = [0.0]
    for p, q in zip(pts, pts[1:]):
        s.append(s[-1] + geom.dist(p, q))
    return s


def _at(pts, s, t):
    t = min(max(t, 0.0), s[-1])
    for k in range(len(pts) - 1):
        if t <= s[k + 1] + 1e-12:
            f = (t - s[k]) / max(s[k + 1] - s[k], 1e-12)
            return pts[k][0] + (pts[k + 1][0] - pts[k][0]) * f, pts[k][1] + (pts[k + 1][1] - pts[k][1]) * f
    return pts[-1]


def _onto(pts, s, q):
    """(distance, how far along) of the nearest point of the line to q."""
    best = (9e9, 0.0)
    for k in range(len(pts) - 1):
        a, b = pts[k], pts[k + 1]
        L = s[k + 1] - s[k]
        t = 0.0 if L < 1e-12 else max(0.0, min(1.0, ((q[0] - a[0]) * (b[0] - a[0]) + (q[1] - a[1]) * (b[1] - a[1])) / (L * L)))
        d = math.hypot(a[0] + (b[0] - a[0]) * t - q[0], a[1] + (b[1] - a[1]) * t - q[1])
        if d < best[0] - 1e-9:
            best = (d, s[k] + t * L)
    return best


def _part(pts, s, t0, t1):
    """The line from t0 to t1 along it, its corners kept."""
    return [_at(pts, s, t0)] + [p for p, u in zip(pts, s) if t0 + 1e-6 < u < t1 - 1e-6] + [_at(pts, s, t1)]


def tidy(pts):
    """Doubled points and points on a straight line taken out."""
    out = []
    for p in pts:
        if out and geom.dist(p, out[-1]) < 1e-5:
            continue
        while len(out) > 1:
            a, b = out[-2], out[-1]
            if abs((b[0] - a[0]) * (p[1] - b[1]) - (b[1] - a[1]) * (p[0] - b[0])) < 1e-7 and \
                    (b[0] - a[0]) * (p[0] - b[0]) + (b[1] - a[1]) * (p[1] - b[1]) > 0:
                out.pop()
            else:
                break
        out.append(p)
    return out


def beside(pts, d):
    """The line moved d to its left (right when negative), its corners mitred; None when a short piece would turn round."""
    pts = tidy(pts)
    if len(pts) < 2:
        return None
    dirs = []
    for a, b in zip(pts, pts[1:]):
        L = geom.dist(a, b)
        dirs.append(((b[0] - a[0]) / L, (b[1] - a[1]) / L))
    nrm = [(-uy * d, ux * d) for ux, uy in dirs]
    out = [(pts[0][0] + nrm[0][0], pts[0][1] + nrm[0][1])]
    for k in range(1, len(pts) - 1):
        (ux, uy), (vx, vy) = dirs[k - 1], dirs[k]
        c = 1 + ux * vx + uy * vy                         # 2 straight on, 1.71 at 45 degrees, 1 at a right angle
        if c < 0.55:
            return None
        nx, ny = nrm[k - 1][0] + nrm[k][0], nrm[k - 1][1] + nrm[k][1]
        out.append((pts[k][0] + nx / c, pts[k][1] + ny / c))
    out.append((pts[-1][0] + nrm[-1][0], pts[-1][1] + nrm[-1][1]))
    for (a, b), (ux, uy) in zip(zip(out, out[1:]), dirs):
        if (b[0] - a[0]) * ux + (b[1] - a[1]) * uy < 1e-6:
            return None
    return out


def _runs(flags):
    k = 0
    while k < len(flags):
        j = k
        while j < len(flags) and flags[j] == flags[k]:
            j += 1
        if flags[k]:
            yield k, j - 1
        k = j


# ---------------------------------------------------------------- one half beside the other
def tighten(mine, theirs, gap, clear, step=0.1, worth=WORTH):
    """`mine` drawn at `gap` beside `theirs` where the two run together. clear(a, b) -> is a new piece legal.
    Returns (points, mm moved) or None."""
    (pts, w), (ref, w2) = mine, theirs
    pts, ref = tidy(pts), tidy(ref)
    if len(pts) < 2 or len(ref) < 2:
        return None
    pitch = w / 2 + w2 / 2 + gap
    moved = 0.0
    done = 0.0                                             # how far along `pts` is settled
    while True:
        s, r = _along(pts), _along(ref)
        n = max(2, int(s[-1] / step))
        where = [_onto(ref, r, _at(pts, s, s[-1] * k / n)) for k in range(n + 1)]
        near = [s[-1] * k / n >= done and pitch - 0.02 <= d <= pitch + REACH and 1e-6 < u < r[-1] - 1e-6
                for k, (d, u) in enumerate(where)]
        run = next(((i, j) for i, j in _runs(near) if s[-1] * (j - i) / n >= worth[0] and
                    max(where[k][0] for k in range(i, j + 1)) > pitch + 0.02), None)
        if run is None:
            break
        i, j = run
        t0, t1 = s[-1] * i / n, s[-1] * j / n
        done = t1
        way = 1 if where[j][1] > where[i][1] else -1        # the same direction as the other half, or against it
        rf = ref if way > 0 else ref[::-1]
        rs = _along(rf)
        mid = _at(pts, s, (t0 + t1) / 2)
        _, u = _onto(rf, rs, mid)
        a, b = _at(rf, rs, max(0.0, u - 0.01)), _at(rf, rs, min(rs[-1], u + 0.01))
        side = 1 if (b[0] - a[0]) * (mid[1] - a[1]) - (b[1] - a[1]) * (mid[0] - a[0]) > 0 else -1
        line = beside(rf, side * pitch)
        if line is None:
            continue
        got = _slide(pts, s, line, t0, t1, clear, step, worth)
        if got:
            pts, done, dm = got
            moved += dm
    return (pts, moved) if moved else None


def _slide(pts, s, line, t0, t1, clear, step, worth):
    """pts with its stretch t0..t1 put on `line` as far as that is clear: (points, where to go on, mm on the line)."""
    q, (least, per_turn) = _along(line), worth
    o0, o1 = _onto(line, q, _at(pts, s, t0))[1], _onto(line, q, _at(pts, s, t1))[1]
    if o1 - o0 < least:
        return None
    n = max(2, int((o1 - o0) / step))
    ok = [clear(_at(line, q, o0 + (o1 - o0) * k / n), _at(line, q, o0 + (o1 - o0) * (k + 1) / n)) for k in range(n)]
    best = max(_runs(ok), key=lambda r: r[1] - r[0], default=None)
    if best is None:
        return None
    u0, u1 = o0 + (o1 - o0) * best[0] / n, o0 + (o1 - o0) * (best[1] + 1) / n
    if u1 - u0 < least:
        return None
    mid = (u0 + u1) / 2
    on = _join(pts, s, line, q, u0, mid, clear)
    if not on:
        return None
    L, Q = s[-1], q[-1]
    back = _join(pts[::-1], _along(pts[::-1]), line[::-1], _along(line[::-1]), Q - u1, Q - mid, clear)
    if not back:
        return None
    (k0, way0, u0), (k1, way1, u1) = on, (L - back[0], back[1][::-1], Q - back[2])
    if k1 - k0 < least or u1 - u0 < least:
        return None
    mid = tidy([_at(pts, s, k0)] + way0 + _part(line, q, u0, u1) + way1 + [_at(pts, s, k1)])
    new = tidy(_part(pts, s, 0.0, k0) + mid + _part(pts, s, k1, L))
    more = turning(new) - turning(pts)
    if u1 - u0 < max(least, per_turn * more) or _sharp(new) > _sharp(pts) or not all(clear(a, b) for a, b in zip(mid, mid[1:])):
        return None
    return new, k0 + sum(geom.dist(a, b) for a, b in zip(mid, mid[1:])), u1 - u0


def _join(pts, s, line, q, u0, u1, clear):
    """How the track best leaves its old line for the new one, near where the new one may begin (u0) and before u1:
    (where it leaves the old, the points between, where it meets the new). Either a corner of its own -- a piece of the
    old line drawn on, or cut short, to where it meets the new -- or a step across at 45 degrees; the way with the
    fewest and gentlest turns, and the most of the pair together."""
    lim = min(u1, u0 + 6.0)
    top = _onto(pts, s, _at(line, q, lim))[1]
    cands = []
    for k in range(len(pts) - 1):
        if s[k] > top or s[k + 1] < _onto(pts, s, _at(line, q, u0))[1] - 6.0:
            continue
        a, b = pts[k], pts[k + 1]
        for m in range(len(line) - 1):
            if q[m] > lim or q[m + 1] < u0:
                continue
            c, d = line[m], line[m + 1]
            rx, ry, tx, ty = b[0] - a[0], b[1] - a[1], d[0] - c[0], d[1] - c[1]
            z = rx * ty - ry * tx
            if abs(z) < 1e-9:
                continue
            f = ((c[0] - a[0]) * ty - (c[1] - a[1]) * tx) / z
            g = ((c[0] - a[0]) * ry - (c[1] - a[1]) * rx) / z
            u = q[m] + g * (q[m + 1] - q[m])
            if f < 1e-6 or not -1e-9 <= g <= 1 + 1e-9 or not u0 - 1e-6 <= u <= lim or (f - 1) * (s[k + 1] - s[k]) > 2.5:
                continue
            X = (a[0] + rx * f, a[1] + ry * f)
            cands.append((s[k] + min(f, 1.0) * (s[k + 1] - s[k]), [X], u))
    u = u0
    while u <= lim:
        p = _at(line, q, u)
        d, t = _onto(pts, s, p)
        if t - d >= -1e-9:
            cands.append((max(0.0, t - d), [], u))
        u += 0.2
    start = max(0.0, min((t for t, _, _ in cands), default=0.0) - 0.5)
    best = None
    for t, way, u in cands:
        new = tidy(_part(pts, s, start, t) + way + _part(line, q, u, u1)) if t > start else tidy([_at(pts, s, t)] + way + _part(line, q, u, u1))
        cost = turning(new) + 0.5 * (u - u0)
        if (best is None or cost < best[0] - 1e-9) and not _sharp(new):
            leg = tidy([_at(pts, s, t)] + way + [_at(line, q, u)])
            if all(clear(a, b) for a, b in zip(leg, leg[1:])):
                best = (cost, t, way, u)
    return best and best[1:]


def turning(pts):
    """How much a line turns, in corners of 45 degrees."""
    out = 0.0
    for a, b, c in zip(pts, pts[1:], pts[2:]):
        x, y, u, v = b[0] - a[0], b[1] - a[1], c[0] - b[0], c[1] - b[1]
        out += abs(math.atan2(x * v - y * u, x * u + y * v))
    return out / (math.pi / 4)


def _sharp(pts):
    """How many of its corners are sharper than a right angle."""
    return sum((b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1]) < -1e-6 for a, b, c in zip(pts, pts[1:], pts[2:]))


# ---------------------------------------------------------------- a route's copper
def lines(segments):
    """[(layer, width, points, [indices])] of a route's segments: each run of one width on one layer as one line."""
    near = lambda p, q: abs(p[0] - q[0]) < 1e-3 and abs(p[1] - q[1]) < 1e-3
    out, left = [], list(range(len(segments)))
    while left:
        k = left.pop(0)
        layer, a, b, w = segments[k]
        pts, ids = [a, b], [k]
        grew = True
        while grew:
            grew = False
            for end in (1, 0):
                tip = pts[-1] if end else pts[0]
                same = [i for i in range(len(segments)) if segments[i][0] == layer and (near(segments[i][1], tip) or near(segments[i][2], tip))]
                nxt = [i for i in same if i in left and abs(segments[i][3] - w) < 1e-6]
                if len(same) != 2 or len(nxt) != 1:          # a branch, a change of width or an end
                    continue
                i = nxt[0]
                far = segments[i][2] if near(segments[i][1], tip) else segments[i][1]
                pts = pts + [far] if end else [far] + pts
                ids = ids + [i] if end else [i] + ids
                left.remove(i)
                grew = True
        out.append((layer, w, pts, ids))
    return out


def _held(layer, pts, w, segments, points):
    """The line in parts that keep their ends: cut where something of the same net joins it on the way (another track's
    end, a via or a pad: (layer or None, point, reach))."""
    s, cuts = _along(pts), set()
    ends = [(l, q, 0.0) for l, a, b, _ in segments for q in (a, b)]
    corners = [tuple(p) for p in pts]
    for l, q, reach in ends + list(points):
        if l is not None and l != layer:
            continue
        d, t = _onto(pts, s, q)
        if d <= reach + w / 2 and 1e-3 < t < s[-1] - 1e-3:
            if not reach and any(geom.dist(q, c) < 1e-3 for c in corners) and \
                    sum(1 for l2, a, b, _ in segments if l2 == layer and (geom.dist(a, q) < 1e-3 or geom.dist(b, q) < 1e-3)) <= 2:
                continue                                      # one of its own corners
            t = min(s, key=lambda u: abs(u - t)) if min(abs(u - t) for u in s) < 0.06 else t      # at the corner beside it
            if 1e-3 < t < s[-1] - 1e-3:
                cuts.add(round(t, 4))
    marks = [0.0] + sorted(cuts) + [s[-1]]
    return [_part(pts, s, a, b) for a, b in zip(marks, marks[1:]) if b - a > 1e-6]


def pull_together(mine, theirs, gap, copper, net, mate, cl, points=(), worth=WORTH):
    """The segments of `mine` [(layer, a, b, w)] with every line that runs beside one of `theirs` drawn at the pair's gap.
    points: the net's vias and pads [(layer or None, point, reach)], which its tracks go on meeting where they did.
    Returns (segments, mm brought together); (mine, 0) when there is nothing to gain."""
    other = [(l, w, p) for l, w, p, _ in lines(theirs)]
    usual = max((w for _, _, _, w in mine), default=0.0)
    out, total = [], 0.0
    for layer, w, whole, _ in lines(mine):
        for pts in _held(layer, whole, w, mine, points):
            if worth is STRICT and w < usual - 1e-6:       # necked down between a connector's pins: it follows the pins there
                worth_ = WORTH
            else:
                worth_ = worth
            for l2, w2, ref in sorted((o for o in other if o[0] == layer), key=lambda o: -_along(o[2])[-1]):
                got = tighten((pts, w), (ref, w2), gap,
                              lambda a, b: copper.clear(layer, a, b, w / 2, net, cl, mate, gap - EPS), worth=worth_)
                if got:
                    pts, total = got[0], total + got[1]
            out += [(layer, (round(a[0], 4), round(a[1], 4)), (round(b[0], 4), round(b[1], 4)), w) for a, b in zip(pts, pts[1:])]
    return (out, total) if total else (mine, 0.0)
