"""Wires inside a block: signals its parts share, drawn as lines instead of a name at each end.

A person drawing a circuit joins the parts of one function with lines and keeps names for what leaves the drawing.
Group.finish leaves a name at each pin that has company; once the whole design is known (which nets leave the sheet),
wire_nets() finds an orthogonal way between the names of one net -- round bodies and texts, crossing another line only
square on and rarely, with few corners -- and draws it when it stays easy to follow. One name stays, on the line.

    wire_nets(group, global_nets) -> how many names were replaced by lines
"""
import heapq, math
from .. import font
from .kisch import snap

G = 1.27                                     # the drawing grid
BEND, CROSS, OUTSIDE = 5.0, 14.0, 0.7        # a corner, a crossing, a step beyond what is drawn: in grid steps
MAX_ENDS = 5                                 # more names than this read better as names
MAX_CROSS, MAX_BENDS = 1, 4                  # per line drawn
DIRS = ((1, 0), (0, 1), (-1, 0), (0, -1))


def _g(v):
    return int(round(v / G))


def _segments(ops):
    out = []
    for op in ops:
        if op[0] == "wire":
            out += [(a, b) for a, b in zip(op[1], op[1][1:]) if a != b]
    return out


def _on(p, a, b, eps=0.01):
    return min(a[0], b[0]) - eps <= p[0] <= max(a[0], b[0]) + eps and min(a[1], b[1]) - eps <= p[1] <= max(a[1], b[1]) + eps and \
        (abs(a[0] - b[0]) < eps and abs(p[0] - a[0]) < eps or abs(a[1] - b[1]) < eps and abs(p[1] - a[1]) < eps)


def _touching(segs, pts):
    """The lines joined to these points, and to each other end to end."""
    got, reach = [], list(pts)
    grew = True
    while grew:
        grew = False
        for s in segs:
            if s in got:
                continue
            if any(_on(p, *s) for p in reach) or any(_on(e, *t) for e in s for t in got):
                got.append(s)
                reach += [s[0], s[1]]
                grew = True
    return got


class _Field:
    """What is drawn, on the grid: cells a line may not enter, cells where it may only pass straight over."""

    def __init__(self, group, own_boxes, own_segs):
        xs = [b for _, b, _ in group.boxes]
        self.x0, self.y0 = _g(min(b[0] for b in xs)) - 6, _g(min(b[1] for b in xs)) - 5
        self.x1, self.y1 = _g(max(b[2] for b in xs)) + 6, _g(max(b[3] for b in xs)) + 5
        self.inner = (self.x0 + 6, self.y0 + 5, self.x1 - 6, self.y1 - 5)
        self.shut, self.over = set(), {}
        for kind, b, owner in group.boxes:
            if (kind, b, owner) in own_boxes or kind in ("wire", "halo", "vlane", "room"):
                continue
            m = 0.75 if kind == "body" else 0.35
            for i in range(math.ceil((b[0] - m) / G), math.floor((b[2] + m) / G) + 1):
                for j in range(math.ceil((b[1] - m) / G), math.floor((b[3] + m) / G) + 1):
                    self.shut.add((i, j))
        for a, b in _segments(group.ops):
            if (a, b) in own_segs:
                continue
            i0, j0, i1, j1 = _g(min(a[0], b[0])), _g(min(a[1], b[1])), _g(max(a[0], b[0])), _g(max(a[1], b[1]))
            flat = j0 == j1
            for i in range(i0, i1 + 1):
                for j in range(j0, j1 + 1):
                    end = (i, j) in ((i0, j0), (i1, j1))
                    if end:
                        self.shut.add((i, j))
                    elif (i, j) in self.over and self.over[(i, j)] != flat:
                        self.shut.add((i, j))          # two lines cross here already
                    else:
                        self.over[(i, j)] = flat
        for op in group.ops:                              # a point something hangs on is not to be touched
            if op[0] in ("junction", "nc"):
                self.shut.add((_g(op[1][0]), _g(op[1][1])))

    def path(self, starts, goals, first):
        """The best way from a start to a goal cell: [(i, j), ...] corners included, its corners and crossings counted;
        None when there is none. first: {start: the directions it may leave in}."""
        goals = set(goals)
        if not goals:
            return None
        gx, gy = [g[0] for g in goals], [g[1] for g in goals]
        far = lambda i, j: max(0, min(gx) - i, i - max(gx)) + max(0, min(gy) - j, j - max(gy))
        best, heap, came, n = {}, [], {}, 0
        for s in starts:
            for d in first.get(s, range(4)):
                heapq.heappush(heap, (far(*s), n, 0.0, s, d, 0, 0))
                best[(s, d)] = 0.0
                n += 1
        while heap:
            _, _, c, (i, j), d, bends, cross = heapq.heappop(heap)
            if c > best.get(((i, j), d), 1e18) + 1e-9:
                continue
            if (i, j) in goals and (i, j) not in starts:
                out, k = [(i, j)], ((i, j), d)
                while k in came:
                    k = came[k]
                    out.append(k[0])
                return out[::-1], bends, cross
            for e, (dx, dy) in enumerate(DIRS):
                if e == (d + 2) % 4:
                    continue
                turn = e != d
                if turn and (i, j) in self.over:          # on another line: straight on only
                    continue
                if turn and (i, j) in starts and e not in first.get((i, j), range(4)):
                    continue
                a, b = i + dx, j + dy
                if not (self.x0 <= a <= self.x1 and self.y0 <= b <= self.y1):
                    continue
                goal = (a, b) in goals
                if (a, b) in self.shut and not goal:
                    continue
                x = 0
                if (a, b) in self.over and not goal:
                    if self.over[(a, b)] == (dy == 0):    # along it: never
                        continue
                    x = 1
                bb, xx = bends + turn, cross + x
                if bb > MAX_BENDS or xx > MAX_CROSS:
                    continue
                out_ = 0 if self.inner[0] <= a <= self.inner[2] and self.inner[1] <= b <= self.inner[3] else OUTSIDE
                w = c + 1 + BEND * turn + CROSS * x + out_
                # beside another line: a step away is tight
                w += 0.6 * sum(1 for q in ((a + dy, b + dx), (a - dy, b - dx)) if q in self.over or q in self.shut)
                if w < best.get(((a, b), e), 1e18) - 1e-9:
                    best[((a, b), e)] = w
                    came[((a, b), e)] = ((i, j), d)
                    n += 1
                    heapq.heappush(heap, (w + far(a, b), n, w, (a, b), e, bb, xx))
        return None


def _corners(cells):
    """The cells as points, only where the line turns."""
    out = [cells[0]]
    for p, q, r in zip(cells, cells[1:], cells[2:]):
        if (q[0] - p[0], q[1] - p[1]) != (r[0] - q[0], r[1] - q[1]):
            out.append(q)
    out.append(cells[-1])
    return [(snap(i * G), snap(j * G)) for i, j in out]


def _dir(d):
    return DIRS.index((int(round(d[0])), int(round(d[1]))))


def _name_spot(group, name, segs, skip):
    """Where the net's name goes on its lines: over the longest level piece it fits on, clear of everything; else along
    a standing one. (point, direction, box) or None."""
    from .auto import _label_box, _near, _gap, RIGHT, UP
    w = font.ink_width(name)
    runs = []
    for a, b in segs:
        flat = abs(a[1] - b[1]) < 0.01
        ln = abs(a[0] - b[0]) + abs(a[1] - b[1])
        if ln >= w + 0.9:
            runs.append((not flat, -ln, (min(a[0], b[0]), max(a[1], b[1])), flat, ln))
    for _, _, (x, y), flat, ln in sorted(runs):
        free = ln - w - 0.6
        ks = range(int(free / G) + 1)
        for k in sorted(ks, key=lambda k: abs(k * G - min(free / 2, 2.54))):
            pt = (snap(x + k * G), y) if flat else (x, snap(y - k * G))
            d = RIGHT if flat else UP
            box = _label_box(name, pt, d, flag=False)
            if all(not _near(box, "label", b, kind, _gap("label", kind) if kind != "wire" else 0.05)
                   for kind, b, owner in group.boxes if (kind, b, owner) not in skip and
                   not (kind == "wire" and any(_on(((b[0] + b[2]) / 2, (b[1] + b[3]) / 2), *s) for s in segs))):
                return pt, d, ("label", box, None)
    return None


def _tees(segs):
    """Where three or more line ends of one net meet, or an end meets the middle of another line: a dot each."""
    pts = {p for s in segs for p in s}
    out = []
    for p in pts:
        n = 0
        for a, b in segs:
            if abs(p[0] - a[0]) + abs(p[1] - a[1]) < 0.01 or abs(p[0] - b[0]) + abs(p[1] - b[1]) < 0.01:
                n += 1
            elif _on(p, a, b):
                n += 2
        if n >= 3:
            out.append(p)
    return out


def wire_nets(group, global_nets):
    from .auto import is_ground
    labs = {}
    for op in group.ops:
        if op[0] == "label" and (len(op) < 5 or op[4] is None) and not is_ground(op[1]):
            labs.setdefault(op[1], []).append(op)
    done = 0
    todo = sorted((k for k, v in labs.items() if 2 <= len(v) <= MAX_ENDS), key=lambda k: _spread(labs[k]))
    for name in todo:
        done += _wire_net(group, name, labs[name], name in global_nets)
    return done


def _spread(ops):
    xs, ys = [o[2][0] for o in ops], [o[2][1] for o in ops]
    return max(xs) - min(xs) + max(ys) - min(ys)


def _wire_net(group, name, ops, leaves):
    """Join these labels of one net. All of them or none: a net half joined by lines and half by names is harder to
    read than either. A net that leaves the block keeps one of its labels where it stands."""
    box_of = {}
    for op in ops:
        near = [bx for bx in group.boxes if bx[0] == "label" and
                bx[1][0] - 0.3 <= op[2][0] + op[3][0] * 0.6 <= bx[1][2] + 0.3 and bx[1][1] - 0.3 <= op[2][1] + op[3][1] * 0.6 <= bx[1][3] + 0.3]
        box_of[id(op)] = near
    keeps = [None]
    if leaves:                                             # the one left standing: the outermost, reading outward
        keeps = sorted(ops, key=lambda o: -(o[2][0] * o[3][0] + o[2][1] * o[3][1]))
    for keep in keeps[:3]:
        r = _try(group, name, ops, keep, box_of)
        if r:
            wires, spot, dots, gone = r
            own = {id(o) for o in ops if o is not keep}
            group.ops = [o for o in group.ops if id(o) not in own] + [("wire", w) for w in wires] + [("junction", p) for p in dots]
            _trim(group, [o[2] for o in ops if o is not keep])
            if spot:
                group.ops.append(("llabel", name, spot[0], spot[1]))
            group.boxes = [b for b in group.boxes if not any(b is g for g in gone)]
            for w in wires:
                group.boxes += group._wire_items(w)
            if spot:
                group.boxes.append(spot[2])
            return len(ops) - 1
    return 0


def _hanging(group):
    """Every point something hangs on besides a line: pins, supply symbols, names, flags, no-connects."""
    pins = set()
    for op in group.ops:
        if op[0] == "part":
            inst = op[1]
            for q in inst.lib.pins:
                if q["unit"] in (0, inst.unit):
                    try:
                        pins.add(tuple(inst.pin(q["number"])))
                    except (KeyError, IndexError, ValueError):
                        pass
        elif op[0] == "power":
            pins.add(tuple(op[2]))
        elif op[0] in ("label", "llabel"):
            pins.add(tuple(op[2]))
        elif op[0] in ("flag", "nc"):
            pins.add(tuple(op[1]))
    return pins


def tidy(group):
    """Lines of one net drawn over each other become one line, and every place where one ends on another gets its dot: a
    reader sees what is joined. (A pin in the middle of a line is not joined to it, so lines stay divided at pins.)"""
    segs = _segments(group.ops)
    one = _merged(segs, touching=False)
    at = _hanging(group)
    out = []
    for a, b in one:
        k = 0 if abs(a[1] - b[1]) < 0.01 else 1
        cut = sorted({a, b} | {p for p in at if _on(p, a, b)}, key=lambda p: p[k])
        out += [(p, q) for p, q in zip(cut, cut[1:]) if abs(p[0] - q[0]) + abs(p[1] - q[1]) > 0.01]
    dots = [op[1] for op in group.ops if op[0] == "junction"]
    new = [p for p in _tees(out) if not any(abs(p[0] - q[0]) + abs(p[1] - q[1]) < 0.01 for q in dots)]
    if len(out) == len(segs) and not new:
        return
    group.ops = [op for op in group.ops if op[0] != "wire"] + [("wire", [a, b]) for a, b in out] + [("junction", p) for p in new]


def _trim(group, was):
    """A stub that led to a name now ends where the line leaves it: the piece beyond would hang in the air."""
    pins = _hanging(group)
    for p in was:
        if any(abs(q[0] - p[0]) + abs(q[1] - p[1]) < 0.01 for q in pins):
            continue
        segs = _segments(group.ops)
        if sum(1 for a, b in segs for e in (a, b) if abs(e[0] - p[0]) + abs(e[1] - p[1]) < 0.01) != 1 or \
                any(_on(p, a, b) and p not in (a, b) for a, b in segs):
            continue
        for i, op in enumerate(group.ops):
            if op[0] != "wire" or p not in (op[1][0], op[1][-1]):
                continue
            pts = list(op[1]) if op[1][-1] == p else list(op[1])[::-1]
            a, b = pts[-2], pts[-1]
            others = [e for j, o in enumerate(group.ops) if j != i and o[0] == "wire" for e in (o[1][0], o[1][-1])]
            others += [o[1] for o in group.ops if o[0] == "junction"] + list(pins)
            on = [e for e in others if _on(e, a, b) and e != a]
            if on:
                near = min(on, key=lambda e: abs(e[0] - b[0]) + abs(e[1] - b[1]))
                group.ops[i] = ("wire", pts[:-1] + [near])
                group.ops = [o for o in group.ops if not (o[0] == "junction" and o[1] == near and
                                                           near not in pins and _ends_at(_segments(group.ops), near) < 3)]
                group.boxes = [bx for bx in group.boxes if bx[0] != "wire"] + \
                    [w for o in group.ops if o[0] == "wire" for w in group._wire_items(o[1])]
            break


def _ends_at(segs, p):
    n = 0
    for a, b in segs:
        if abs(p[0] - a[0]) + abs(p[1] - a[1]) < 0.01 or abs(p[0] - b[0]) + abs(p[1] - b[1]) < 0.01:
            n += 1
        elif _on(p, a, b):
            n += 2
    return n


def _try(group, name, ops, keep, box_of):
    all_segs = _segments(group.ops)
    gone = [b for o in ops if o is not keep for b in box_of[id(o)]]
    trees = []                                             # [the net's lines at each label, the label's point]
    for o in ops:
        segs = _touching(all_segs, [o[2]])
        at = next((t for t in trees if any(s in t["segs"] for s in segs)), None)
        if at:                                             # two labels on one line already
            at["ops"].append(o)
        else:
            trees.append({"segs": segs, "ops": [o]})
    if len(trees) < 2:
        return None
    mine = [s for t in trees for s in t["segs"]]
    field = _Field(group, [b for b in gone], mine)
    for o in ops:                                          # a stub's own end is open to this net
        field.shut.discard((_g(o[2][0]), _g(o[2][1])))
    wires = []
    trees.sort(key=lambda t: (keep not in t["ops"] if keep else 0, t["ops"][0][2]))
    base = trees.pop(0)
    have = list(base["segs"])
    ends = {(_g(o[2][0]), _g(o[2][1])): o for o in base["ops"]}
    goal = {k for k in ends}
    for a, b in have:                                      # anywhere along its line, but not at a pin
        i0, j0, i1, j1 = _g(a[0]), _g(a[1]), _g(b[0]), _g(b[1])
        n = max(abs(i1 - i0), abs(j1 - j0))
        for k in range(1, n):
            goal.add((i0 + (i1 - i0) * k // n, j0 + (j1 - j0) * k // n))
    while trees:
        best = None
        solid = set(field.shut)
        for t in trees:
            # the net's own lines that are not the goal are walls too: a line drawn along one would lie on top of it
            field.shut = solid | {c for u in trees for c in _cells(u["segs"])} | (_cells(have) - goal)
            for o in t["ops"][:1]:
                s = (_g(o[2][0]), _g(o[2][1]))
                f = _dir(o[3])
                r = field.path([s], goal - {s}, {s: [e for e in range(4) if e != (f + 2) % 4]})
                if r and (best is None or len(r[0]) + BEND * r[1] + CROSS * r[2] < best[0]):
                    best = (len(r[0]) + BEND * r[1] + CROSS * r[2], r, t, o)
        field.shut = solid
        if not best:
            return None
        _, (cells, bends, cross), t, o = best
        direct = min(abs(cells[0][0] - g[0]) + abs(cells[0][1] - g[1]) for g in goal)
        if len(cells) > 24 + 2.2 * direct or len(cells) * G > 130:       # a line round the houses: the name reads better
            return None
        pts = _corners(cells)
        wires.append(pts)
        new = [(a, b) for a, b in zip(pts, pts[1:])]
        have += t["segs"] + new
        for a, b in t["segs"] + new:
            i0, j0, i1, j1 = _g(a[0]), _g(a[1]), _g(b[0]), _g(b[1])
            n = max(abs(i1 - i0), abs(j1 - j0), 1)
            for k in range(0 if (a, b) in new else 1, n + 1 if (a, b) in new else n):
                goal.add((i0 + (i1 - i0) * k // n, j0 + (j1 - j0) * k // n))
        trees.remove(t)
    old = [op[1] for op in group.ops if op[0] == "junction"]
    dots = [p for p in _tees(have) if not any(abs(p[0] - q[0]) + abs(p[1] - q[1]) < 0.01 for q in old)]
    spot = None
    if keep is None:
        kept = group.boxes
        group.boxes = [b for b in kept if not any(b is g for g in gone)] + [i for w in wires for i in group._wire_items(w)]
        spot = _name_spot(group, name, _merged(have), [])
        group.boxes = kept
        if spot is None:
            return None
    return wires, spot, dots, gone


def _cells(segs):
    out = set()
    for a, b in segs:
        i0, j0, i1, j1 = _g(a[0]), _g(a[1]), _g(b[0]), _g(b[1])
        n = max(abs(i1 - i0), abs(j1 - j0), 1)
        out |= {(i0 + (i1 - i0) * k // n, j0 + (j1 - j0) * k // n) for k in range(n + 1)}
    return out


def _merged(segs, touching=True):
    """Lines that lie over each other (touching: or run on from each other) as one."""
    e = 0.01 if touching else -0.01
    out = [tuple(sorted(s)) for s in segs]
    grew = True
    while grew:
        grew = False
        for i, (a, b) in enumerate(out):
            for j in range(i + 1, len(out)):
                c, d = out[j]
                flat = abs(a[1] - b[1]) < 0.01 and abs(c[1] - d[1]) < 0.01 and abs(a[1] - c[1]) < 0.01
                up = abs(a[0] - b[0]) < 0.01 and abs(c[0] - d[0]) < 0.01 and abs(a[0] - c[0]) < 0.01
                if flat and max(a[0], c[0]) <= min(b[0], d[0]) + e or up and max(a[1], c[1]) <= min(b[1], d[1]) + e:
                    out[i] = (min(a, c), max(b, d))
                    del out[j]
                    grew = True
                    break
            if grew:
                break
    return out
