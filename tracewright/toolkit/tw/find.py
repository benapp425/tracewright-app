"""Questions about where things are on the board, answered from the copper itself.

    f = Finder(Board.load("x.kicad_pcb"))
    f.near("U3.4", 2.0)                  what lies within 2 mm of a pin, nearest first
    f.gap("U3.4", "J1")                  how far apart two things are, edge to edge
    f.region((x0, y0, x1, y1))           what is inside a box
    f.copper(net="+3V3", layer="F.Cu")   a net's tracks and vias, piece by piece
    f.path("U1.3", "J1.2")               the copper between two pads: length, narrowest piece, vias, resistance
    f.via_spots("U3.4", net="GND")       places near a point where a via fits
    f.compare(other)                     what differs from another version of the board

A place is written as a part (U3), a pin (U3.4), a net (GND, or net:GND when a part has that name), the board's edge
(edge) or a point ("12.5,30" or [12.5, 30]). Distances are copper edge to copper edge in mm on the layers the two
share, so they compare directly with a clearance rule."""
import math, re

from . import geom

KINDS = ("part", "pad", "track", "via", "zone", "text", "hole")
RHO_CU = 1.72e-5                                       # ohm mm, copper at 20 C


class Item:
    """One thing on the board: its outline as a core (filled polygon, line or point) grown by r."""
    __slots__ = ("kind", "name", "net", "layers", "polys", "line", "r", "box", "src")

    def __init__(self, kind, name, net, layers, polys=None, line=None, r=0.0, src=None):
        self.kind, self.name, self.net, self.layers = kind, name, net or "", tuple(layers)
        self.polys, self.line, self.r, self.src = polys, line, r, src
        pts = [p for pl in polys for p in pl] if polys else line
        x0, y0, x1, y1 = geom.bbox(pts)
        self.box = (x0 - r, y0 - r, x1 + r, y1 + r)

    @property
    def at(self):
        return ((self.box[0] + self.box[2]) / 2, (self.box[1] + self.box[3]) / 2)


def _segs(pts, closed):
    if len(pts) == 1:
        return [(pts[0], pts[0])]
    out = list(zip(pts, pts[1:]))
    if closed:
        out.append((pts[-1], pts[0]))
    return out


def _core_dist(a_pts, a_fill, b_pts, b_fill, over):
    """Core to core; anything farther than `over` may come back as inf. Two outlines that do not cross are either
    apart or one wholly inside the other, so one point of each settles that; then only the pieces that can still be
    the closest are measured (a pour has thousands)."""
    if (a_fill and len(a_pts) > 2 and geom.inside(b_pts[0], a_pts)) or \
            (b_fill and len(b_pts) > 2 and geom.inside(a_pts[0], b_pts)):
        return 0.0
    x, y = b_pts[0]
    over = min(over, math.sqrt(min((p[0] - x) ** 2 + (p[1] - y) ** 2 for p in a_pts))) + 1e-9     # never farther than this

    def close(segs, box):
        x0, y0, x1, y1 = box[0] - over, box[1] - over, box[2] + over, box[3] + over
        return [(p, q) for p, q in segs if not (p[0] < x0 and q[0] < x0 or p[0] > x1 and q[0] > x1 or
                                                p[1] < y0 and q[1] < y0 or p[1] > y1 and q[1] > y1)]
    A = close(_segs(a_pts, a_fill), geom.bbox(b_pts))
    B = close(_segs(b_pts, b_fill), geom.bbox([p for s in A for p in s])) if A else []
    best = float("inf")
    for r, s in B:
        for p, q in close(A, geom.bbox((r, s))) if len(A) > 8 else A:
            d = geom.seg_seg_dist(p, q, r, s)
            if d < best:
                best = d
                if d == 0.0:
                    return 0.0
                over = min(over, d)
    return best


def _box_gap(a, b):
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx, dy)


def distance(a, b, over=float("inf")):
    """Edge to edge in mm (0 when they touch); inf when it is farther than `over`."""
    if _box_gap(a.box, b.box) > over:
        return float("inf")
    A = [(pl, True) for pl in a.polys] if a.polys else [(a.line, False)]
    B = [(pl, True) for pl in b.polys] if b.polys else [(b.line, False)]
    best = float("inf")
    for p, pf in A:
        for q, qf in B:
            best = min(best, _core_dist(p, pf, q, qf, min(best, over + a.r + b.r)))
    d = max(0.0, best - a.r - b.r)
    return d if d <= over + 1e-9 else float("inf")


def _short(net):
    return net.rsplit("/", 1)[-1]


class Finder:
    def __init__(self, board):
        self.b = board
        self._items = None

    # ------------------------------------------------------------------ everything on the board
    def items(self):
        if self._items is not None:
            return self._items
        b, out = self.b, []
        for f in b.fp_list:
            cy = f.courtyard()
            x0, y0, x1, y1 = f.bbox()
            out.append(Item("part", f.ref, "", (f"{f.side}.Cu",), polys=cy or [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]], src=f))
            for p in f.pads:
                cu = [l for l in p.layers if l.endswith(".Cu")]
                kind = "pad" if cu else "hole" if p.drill else None
                if kind and p.polys:
                    out.append(Item(kind, f"{f.ref}.{p.num}" if p.num else f.ref, p.net, cu or b.copper, polys=p.polys, src=p))
            for t in f.texts:
                if not t.hidden and "Silk" in t.layer and t.text:
                    out.append(self._text(t, f.ref))
        for t in b.tracks:
            pts = geom.arc_points(t.a, t.mid, t.b) if t.mid else [t.a, t.b]
            out.append(Item("track", "", t.net, (t.layer,), line=pts, r=t.w / 2, src=t))
        for v in b.vias:
            out.append(Item("via", "", v.net, v.span(b.copper), line=[(v.x, v.y)], r=v.d / 2, src=v))
        for z in b.zones:
            if z.is_rule_area:
                if z.outline:
                    out.append(Item("zone", z.name or "keep-out", "", z.layers, polys=[z.outline[0]], src=z))
                continue
            for layer, polys in z.fills.items():
                for pl in polys:
                    if len(pl) > 2:
                        out.append(Item("zone", z.name or _short(z.net), z.net, (layer,), polys=[pl], src=z))
        for t in b.texts:
            if not t.hidden and "Silk" in t.layer and t.text:
                out.append(self._text(t, None))
        self._items = out
        return out

    @staticmethod
    def _text(t, owner):
        w = max(len(l) for l in t.text.split("\n")) * t.w * 0.95
        poly = geom.rect_poly(t.x, t.y, max(w, 0.1), max(t.h, 0.1), t.angle)
        return Item("text", t.text, "", (t.layer,), polys=[poly], src=owner)

    # ------------------------------------------------------------------ naming a place
    def net_name(self, name):
        """The board's full net name for a name as people write it, or None."""
        name = name[4:] if name.startswith("net:") else name
        if name in self.b.nets:
            return name
        same = [n for n in self.b.nets if _short(n) == name]
        if len(same) > 1:
            raise ValueError(f"{name} could be {', '.join(sorted(same))}: write the full name")
        return same[0] if same else None

    def place(self, what):
        """The items a place names. Raises ValueError with what was meant when it is unknown."""
        if isinstance(what, (list, tuple)) and len(what) == 2:
            return [Item("point", f"({what[0]:g}, {what[1]:g})", "", self.b.copper, line=[(float(what[0]), float(what[1]))])]
        s = str(what).strip()
        m = re.fullmatch(r"@?\(?\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*\)?", s)
        if m:
            return self.place((float(m.group(1)), float(m.group(2))))
        if s.lower() in ("edge", "outline", "board edge"):
            if not self.b.outline:
                raise ValueError("the board has no closed outline")
            return [Item("edge", "the board edge", "", self.b.copper, line=list(l) + [l[0]]) for l in self.b.outline]
        its = self.items()
        if not s.startswith("net:"):
            if s in self.b.footprints:
                return [i for i in its if i.kind == "part" and i.name == s]
            pads = [i for i in its if i.kind in ("pad", "hole") and i.name == s]
            if pads:
                return pads
            ref, dot, num = s.rpartition(".")
            if dot and ref in self.b.footprints:
                have = sorted({p.num for p in self.b.footprints[ref].pads if p.num})
                raise ValueError(f"{ref} has no pin {num}: it has {', '.join(have[:40])}")
        net = self.net_name(s)
        if net:
            return [i for i in its if i.net == net and i.kind in ("pad", "track", "via", "zone")]
        raise ValueError(f"nothing on the board is called {s}. Name a part (U3), a pin (U3.4), a net (GND), edge, or a point (x,y)")

    # ------------------------------------------------------------------ the questions
    def near(self, what, radius=2.0, kinds=None, layer=None, net=None, limit=40):
        """[(mm, item)] within `radius` of a place, nearest first. The place itself is left out: a part's own pads,
        or the rest of a net."""
        own = self.place(what)
        mine = {id(i) for i in own}
        refs = {i.name for i in own if i.kind == "part"}
        nets = {i.net for i in own} if len(own) > 1 and own[0].kind != "part" else set()
        net = self.net_name(net) if net else None
        out = []
        for it in self.items():
            if id(it) in mine or (kinds and it.kind not in kinds) or (net and it.net != net) or (layer and layer not in it.layers):
                continue
            if refs and ((it.kind in ("pad", "hole") and it.src.ref in refs) or (it.kind == "text" and it.src in refs)):
                continue
            if nets and it.net in nets and it.net:
                continue
            best = float("inf")
            for o in own:
                if it.kind not in ("part", "text") and o.kind not in ("part", "point", "edge") and not set(o.layers) & set(it.layers):
                    continue                               # copper on layers that never meet
                best = min(best, distance(o, it, over=min(radius, best)))
            if best <= radius:
                out.append((best, it))
        out.sort(key=lambda x: (x[0], x[1].kind, x[1].name))
        return out[:limit] if limit else out

    def gap(self, a, b):
        """{"mm", "a", "b", "at", "centres", "layers"}: the closest two pieces of the two places."""
        A, B = self.place(a), self.place(b)
        best = None
        pairs = sorted(((_box_gap(i.box, j.box), n, i, j) for n, (i, j) in enumerate((i, j) for i in A for j in B)), key=lambda p: p[:2])
        for far, _, i, j in pairs:
            if best and far >= best["mm"]:
                break
            shared = [l for l in i.layers if l in j.layers]
            if not shared and "part" not in (i.kind, j.kind):
                continue
            d = distance(i, j, over=best["mm"] if best else float("inf"))
            if best is None or d < best["mm"]:
                best = {"mm": d, "a": i, "b": j, "layers": shared,
                        "centres": geom.dist(i.at, j.at), "dx": j.at[0] - i.at[0], "dy": j.at[1] - i.at[1]}
        if best is None:
            raise ValueError(f"{a} and {b} share no copper layer")
        return best

    def region(self, box, kinds=None, layer=None, net=None, limit=80):
        """Items touching a box (x0, y0, x1, y1)."""
        x0, y0, x1, y1 = min(box[0], box[2]), min(box[1], box[3]), max(box[0], box[2]), max(box[1], box[3])
        rect = Item("box", "", "", self.b.copper, polys=[[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]])
        net = self.net_name(net) if net else None
        out = [it for it in self.items() if not (kinds and it.kind not in kinds) and not (net and it.net != net)
               and not (layer and layer not in it.layers) and distance(rect, it, over=0.0) == 0.0]
        out.sort(key=lambda i: (KINDS.index(i.kind), i.name, i.net))
        return out[:limit] if limit else out

    def copper(self, net=None, layer=None, kinds=("track", "via"), narrower=None, wider=None, limit=120):
        """Tracks and vias, filtered: by net, layer, and width or diameter."""
        net = self.net_name(net) if net else None
        out = []
        for it in self.items():
            if it.kind not in kinds or (net and it.net != net) or (layer and layer not in it.layers):
                continue
            w = it.r * 2
            if (narrower is not None and not w < narrower) or (wider is not None and not w > wider):
                continue
            out.append(it)
        out.sort(key=lambda i: (i.net, i.kind, i.layers[0], i.at))
        return out[:limit] if limit else out

    def path(self, a, b, oz=1.0):
        """The copper from one pin to another: {"net", "mm", "narrowest", "vias", "layers", "pours", "mohm", "steps"}, along
        the route whose narrowest piece is widest. None when no copper joins them."""
        from .copper import NetGraph
        pa, pb = self.place(a), self.place(b)
        for what, its in ((a, pa), (b, pb)):
            if its[0].kind != "pad":
                raise ValueError(f"{what} is not a pin: a path runs between two pins (U1.3, J1.2)")
        if pa[0].net != pb[0].net:
            raise ValueError(f"{a} is on {pa[0].net or 'no net'} and {b} on {pb[0].net or 'no net'}: different nets")
        g = NetGraph(self.b, pa[0].net)
        w, steps = g.widest_path((pa[0].src.ref, pa[0].src.num), (pb[0].src.ref, pb[0].src.num))
        if steps is None:
            return None
        tr = [s for s in steps if s[0] == "track"]
        mm = sum(geom.dist(s[2], s[3]) for s in tr)
        ohm = sum(RHO_CU * geom.dist(s[2], s[3]) / (s[4] * 0.0348 * oz) for s in tr if s[4])
        return {"net": pa[0].net, "mm": mm, "narrowest": min((s[4] for s in tr), default=None), "steps": steps,
                "vias": sum(1 for s in steps if s[0] == "via"), "pours": sorted({s[1] for s in steps if s[0] == "pour"}),
                "layers": sorted({s[1] for s in tr}, key=lambda l: self.b.copper.index(l) if l in self.b.copper else 99),
                "mohm": ohm * 1000}

    def via_spots(self, what, net=None, radius=2.0, d=0.6, drill=0.3, clearance=0.2, hole_gap=0.25, edge=0.3, step=0.1, n=5):
        """Where a through via fits near a place: [(mm from the place, x, y, room mm)], nearest first and spread out.
        `room` is the space left beyond the clearance to the closest other copper."""
        own = self.place(what)
        net = self.net_name(net) if net else (own[0].net or None)
        cx, cy = own[0].at
        reach = radius + max(own[0].box[2] - own[0].box[0], own[0].box[3] - own[0].box[1]) / 2
        lim = d / 2 + clearance
        around = Item("box", "", "", self.b.copper, line=[(cx, cy)], r=reach + d)
        block, holes = [], []
        for it in self.items():
            if it.kind in ("part", "text") or _box_gap(around.box, it.box) > 0:
                continue
            if it.kind in ("via", "hole") or (it.kind == "pad" and it.src.drill):
                holes.append((it, (it.src.drill if it.kind == "via" else max(it.src.drill_w, it.src.drill_h)) or 0.0))
            if it.kind == "zone" and it.src.is_rule_area:
                if (it.src.keepout or {}).get("vias"):
                    block.append((it, 0.0))
            elif it.kind == "zone":
                continue                                   # a pour pulls back when it is refilled
            elif it.net != net or not net:
                block.append((it, clearance))
            elif it.kind == "pad" and not it.src.drill:
                block.append((it, 0.0))                    # not in a pad of its own net either: solder would run into it
        rim = [Item("edge", "", "", (), line=list(l) + [l[0]]) for l in self.b.outline]
        spots, k = [], int(reach / step)
        for ix in range(-k, k + 1):
            for iy in range(-k, k + 1):
                x, y = cx + ix * step, cy + iy * step
                p = Item("point", "", "", (), line=[(x, y)], r=d / 2)
                dist = min(distance(o, p) for o in own)
                if dist > radius or (self.b.outline and not geom.inside((x, y), self.b.outline[0])):
                    continue
                room = float("inf")
                for it, c in block:
                    room = min(room, distance(it, p, over=lim + 1.0) - c)
                    if room < 0:
                        break
                if room < 0 or any(geom.dist((x, y), it.at) - (h + drill) / 2 < hole_gap for it, h in holes):
                    continue
                if any(distance(e, p, over=edge + 1.0) < edge for e in rim):
                    continue
                spots.append((dist, x, y, min(room, 9.99)))
        spots.sort(key=lambda s: (round(s[0], 1), -s[3]))
        out = []
        for s in spots:                                    # one per place, not five touching each other
            if all(geom.dist(s[1:3], o[1:3]) >= d + clearance for o in out):
                out.append(s)
            if len(out) >= n:
                break
        return out

    def compare(self, old, eps=0.005):
        """What this board changed from an older one."""
        a, b = old.footprints, self.b.footprints
        moved = []
        for r in sorted(set(a) & set(b)):
            p, q = a[r], b[r]
            if abs(p.x - q.x) > eps or abs(p.y - q.y) > eps or abs((p.angle - q.angle + 180) % 360 - 180) > 0.01 or p.side != q.side:
                moved.append((r, geom.dist((p.x, p.y), (q.x, q.y)), (q.angle - p.angle) % 360, p.side != q.side))

        def tk(t):
            e = sorted([(round(t.a[0], 3), round(t.a[1], 3)), (round(t.b[0], 3), round(t.b[1], 3))])
            return (t.net, t.layer, round(t.w, 3), *e)

        def vk(v):
            return (v.net, round(v.x, 3), round(v.y, 3), round(v.d, 3))
        ta, tb = {tk(t) for t in old.tracks}, {tk(t) for t in self.b.tracks}
        va, vb = {vk(v) for v in old.vias}, {vk(v) for v in self.b.vias}
        nets = {}
        for sign, rows, i in (("+", tb - ta, 0), ("-", ta - tb, 1)):
            for r in rows:
                nets.setdefault(r[0], [0, 0, 0, 0])[i] += 1
        for rows, i in ((vb - va, 2), (va - vb, 3)):
            for r in rows:
                nets.setdefault(r[0], [0, 0, 0, 0])[i] += 1
        return {"added": sorted(set(b) - set(a)), "removed": sorted(set(a) - set(b)), "moved": moved,
                "values": [(r, a[r].value, b[r].value) for r in sorted(set(a) & set(b)) if a[r].value != b[r].value],
                "footprints": [(r, a[r].lib_id, b[r].lib_id) for r in sorted(set(a) & set(b)) if a[r].lib_id != b[r].lib_id],
                "nets": nets, "outline": [[tuple(round(v, 3) for v in p) for p in l] for l in old.outline] !=
                [[tuple(round(v, 3) for v in p) for p in l] for l in self.b.outline]}


# ---------------------------------------------------------------------- in words
def say(it):
    """One item in a line, with what is needed to name it again."""
    x, y = it.at
    lay = "all layers" if len(it.layers) > 2 else "/".join(it.layers)
    n = f" {_short(it.net)}" if it.net else ""
    if it.kind == "track":
        t = it.src
        return f"track{n} {it.layers[0]} {t.w:g} mm ({t.a[0]:.2f}, {t.a[1]:.2f}) to ({t.b[0]:.2f}, {t.b[1]:.2f})"
    if it.kind == "via":
        return f"via{n} ({x:.2f}, {y:.2f}) {it.src.d:g}/{it.src.drill:g}"
    if it.kind == "part":
        return f"part {it.name} {it.src.value} {it.src.side} side ({it.src.x:.2f}, {it.src.y:.2f})"
    if it.kind in ("pad", "hole"):
        return f"{it.kind} {it.name}{n} {lay} ({it.src.x:.2f}, {it.src.y:.2f})"
    if it.kind == "text":
        return f"text \"{it.name}\" {lay} ({x:.2f}, {y:.2f})" + (f" of {it.src}" if it.src else "")
    if it.kind == "zone":
        return f"{'keep-out' if it.src.is_rule_area else 'pour'} {it.name} {lay}"
    return f"{it.kind} {it.name}".strip()


def answer(board, q, older=None):
    """Answer one question {ask, ...} in text: what both the app's find tool and ./tw find print."""
    f, ask = Finder(board), q.get("ask")
    kinds = q.get("kinds") or None
    bad = [k for k in kinds or [] if k not in KINDS]
    if bad:
        raise ValueError(f"unknown kind {', '.join(bad)}: use {', '.join(KINDS)}")

    def need(*keys):
        miss = [k for k in keys if q.get(k) in (None, "", [])]
        if miss:
            raise ValueError(f"{ask} needs {' and '.join(miss)}")
    if ask == "near":
        need("of")
        r, lim = float(q.get("radius") or 2.0), int(q.get("limit") or 40)
        rows = f.near(q["of"], r, kinds, q.get("layer"), q.get("net"), limit=0)
        head = f"{len(rows)} within {r:g} mm of {q['of']}" + (f", nearest {lim}" if len(rows) > lim else "")
        return "\n".join([head] + [f"  {d:.3f}  {say(i)}" for d, i in rows[:lim]])
    if ask == "gap":
        need("of", "to")
        g = f.gap(q["of"], q["to"])
        return (f"{g['mm']:.3f} mm edge to edge" + (f" on {', '.join(g['layers'][:2])}" if g["layers"] else "") +
                f"; centres {g['centres']:.3f} mm apart (dx {g['dx']:.3f}, dy {g['dy']:.3f})\n  {say(g['a'])}\n  {say(g['b'])}")
    if ask == "region":
        need("box")
        lim = int(q.get("limit") or 80)
        rows = f.region(q["box"], kinds, q.get("layer"), q.get("net"), limit=0)
        return "\n".join([f"{len(rows)} in the box" + (f", first {lim}" if len(rows) > lim else "")] + [f"  {say(i)}" for i in rows[:lim]])
    if ask == "copper":
        lim = int(q.get("limit") or 120)
        rows = f.copper(q.get("net"), q.get("layer"), tuple(kinds or ("track", "via")), q.get("narrower"), q.get("wider"), limit=0)
        mm = sum(i.src.length() for i in rows if i.kind == "track")
        return "\n".join([f"{sum(i.kind == 'track' for i in rows)} tracks ({mm:.1f} mm), {sum(i.kind == 'via' for i in rows)} vias" +
                          (f", first {lim}" if len(rows) > lim else "")] + [f"  {say(i)}" for i in rows[:lim]])
    if ask == "path":
        need("of", "to")
        p = f.path(q["of"], q["to"], float(q.get("oz") or 1.0))
        if p is None:
            return f"no copper joins {q['of']} and {q['to']}"
        return (f"{_short(p['net'])}: {p['mm']:.2f} mm of track" + (f", narrowest {p['narrowest']:g} mm" if p["narrowest"] else "") +
                f", {p['vias']} vias" + (f", through pours on {', '.join(p['pours'])}" if p["pours"] else "") +
                (f", on {', '.join(p['layers'])}" if p["layers"] else "") + f"; {p['mohm']:.1f} mohm in the tracks")
    if ask == "via_spots":
        need("of")
        opt = {k: float(q[k]) for k in ("radius", "d", "drill", "clearance") if q.get(k) is not None}
        rows = f.via_spots(q["of"], q.get("net"), **opt)
        if not rows:
            return f"no room for a via within {opt.get('radius', 2.0):g} mm of {q['of']}: try a larger radius or a smaller via"
        return "\n".join([f"{len(rows)} places for a via near {q['of']}"] +
                         [f"  ({x:.2f}, {y:.2f})  {d:.2f} mm away, {'over 1' if room > 1 else f'{room:.2f}'} mm to spare" for d, x, y, room in rows])
    if ask == "changes":
        if older is None:
            raise ValueError("no earlier version of the board to compare with")
        c = f.compare(older)
        L = [f"added {', '.join(c['added'])}"] if c["added"] else []
        L += [f"removed {', '.join(c['removed'])}"] if c["removed"] else []
        L += [f"moved {r} by {d:.2f} mm" + (f", turned {a:g} degrees" if a else "") + (", other side" if s else "") for r, d, a, s in c["moved"]]
        L += [f"{r} value {a} to {b}" for r, a, b in c["values"]] + [f"{r} footprint {a} to {b}" for r, a, b in c["footprints"]]
        for n, (tp, tm, vp, vm) in sorted(c["nets"].items()):
            bits = [f"{'+' if s > 0 else '-'}{k} {w}" for k, s, w in ((tp, 1, "tracks"), (tm, -1, "tracks"), (vp, 1, "vias"), (vm, -1, "vias")) if k]
            L.append(f"{_short(n) or 'no net'}: {', '.join(bits)}")
        L += ["the outline changed"] if c["outline"] else []
        return "\n".join(L) or "no changes"
    raise ValueError(f"unknown question {ask}: near, gap, region, copper, path, via_spots or changes")
