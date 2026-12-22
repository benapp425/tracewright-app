"""Length tuning after the route: the shorter half of each differential pair brought within its skew budget (the
budget hs.pairs holds it to: tw.checks.signal.pair_tolerance, and the board's own skew rules), and the short members of
each length group (checks.length_groups, and the skew and length rules in the board's .kicad_dru) within the group's
tolerance of its longest -- by meanders on the straight runs of the track, as a person tunes: square bumps with
45-degree shoulders, evenly spaced, on the side with room, clear of everything else. What does not fit on one run goes
on over the next. A pair in a group is lengthened as a pair: both halves go round the same bumps at their own gap, so
neither gets longer than the other and the impedance stays.

    rep = tune(project, apply=True)   {"tuned": [{net, added_mm, why}], "left": [{net, short_mm, why}]}

The meander shape is the board editor's (web/js/boardgeom.js serpentine): one bump of height h with shoulders c adds
2h - (8 - 4 sqrt 2) c; the fewest bumps that reach, each the height that makes it exact.
"""
import collections, fnmatch, math, re

from .. import geom

MEANDER_K = 8 - 4 * math.sqrt(2)
TALLEST = 3.0         # mm: no bump higher than this


def _bump(s0, h, gap, c):
    """One bump as (along, out) points: up a leg, over, and down the next one, the legs `gap` apart."""
    return [(s0, 0.0), (s0 + c, c), (s0 + c, h - c), (s0 + 2 * c, h), (s0 + gap, h), (s0 + c + gap, h - c),
            (s0 + c + gap, c), (s0 + gap + 2 * c, 0.0)]


def _height(extra, nb, c):
    """(height, shoulder) of nb bumps that add `extra` between them."""
    h = (extra / nb + MEANDER_K * c) / 2
    if h < 2 * c:
        c = max(0.01, extra / nb / (4 - MEANDER_K))
        h = 2 * c
    return h, c


def _line(a, b, starts, h, gap, c, side):
    """a -> b with a bump at each start."""
    L = math.hypot(b[0] - a[0], b[1] - a[1])
    ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
    nx, ny = uy * side, -ux * side
    out = [a]
    for s0 in sorted(starts):
        out += [(a[0] + ux * s + nx * o, a[1] + uy * s + ny * o) for s, o in _bump(s0, h, gap, c)]
    out.append(b)
    pts = [out[0]]
    for q in out[1:]:
        if geom.dist(q, pts[-1]) > 1e-6:
            pts.append(q)
    return pts


def _count(L, gap, c):
    """How many bumps a straight run of length L holds, half a gap left at each end."""
    return max(0, int((L - gap - (gap + 2 * c) + 1e-9) // (2 * gap)) + 1) if L >= 2 * gap + 2 * c else 0


def serpentine(a, b, extra, gap, max_amp, side=1):
    """A straight run a -> b made `extra` mm longer by bumps whose legs are `gap` apart, in the middle of the run:
    (points, added, short) or None (the run is too short for a bump)."""
    L = math.hypot(b[0] - a[0], b[1] - a[1])
    c = gap / 4
    room = _count(L, gap, c)
    most = 2 * max_amp - MEANDER_K * c
    if L < 3 * gap or not room or extra <= 0 or most <= 0:
        return None
    nb = min(room, max(1, math.ceil(extra / most - 1e-9)))
    adds = min(extra, nb * most)
    h, c = _height(adds, nb, c)
    start = (L - (2 * nb - 1) * gap - 2 * c) / 2
    pts = _line(a, b, [start + i * 2 * gap for i in range(nb)], h, gap, c, side)
    added = sum(geom.dist(p, q) for p, q in zip(pts, pts[1:])) - L
    return pts, added, max(0.0, extra - adds)


NEARLY = 0.97         # KiCad's own length can differ by a hundredth: a budget all but used up is tuned too


def _rule_groups(project, b, ctx):
    """The skew and length rules of the board's own .kicad_dru: [{"name", "nets", "tol" | "least", "pairs": bool}]. A
    rule whose condition says something not understood here is left to KiCad's DRC."""
    from . import drurules
    out = []
    rules = [r for r in drurules.load(project) if any(k["type"] in ("skew", "length") for k in r["constraints"])]
    if not rules:
        return out
    nl = ctx.netlist.net_class if ctx.available("netlist") else {}
    cls = {n: ctx.pro.class_of(n, nl.get(n)) for n in b.nets if n}
    for r in rules:
        cond = drurules.parse(re.sub(r"A\.inDiffPair\('\*'\)\s*&&|&&\s*A\.inDiffPair\('\*'\)|^\s*A\.inDiffPair\('\*'\)\s*$", "",
                                     r.get("condition") or ""), tracks=True)
        if not cond or cond["areas"] or cond["uncoupled"]:
            continue
        nets = [n for n in b.nets if n and (not cond["only"] or drurules._match(n, cond["only"])) and
                not drurules._match(n, cond["except"]) and all(cls.get(n, "Default") == k for k in cond["classes"])]
        for k in r["constraints"]:
            if k["type"] == "skew" and k.get("max"):
                out.append({"name": r["name"], "nets": nets, "tol": drurules._mm(k["max"]), "pairs": bool(k.get("within_diff_pairs"))})
            elif k["type"] == "length" and k.get("min"):
                out.append({"name": r["name"], "nets": nets, "least": drurules._mm(k["min"]), "pairs": False})
    return out


def groups(project, b, ctx=None):
    """Every length group: the project's own (checks.length_groups) and the board's rules, [{"name", "nets", "tol" | "least"}]."""
    from ..checks.context import Context
    ctx = ctx or Context(project, offline=True)
    out = []
    for grp in (ctx.setting("checks.length_groups", []) or []):
        pats = grp.get("nets", [])
        out.append({"name": grp.get("name", "?"), "tol": float(grp.get("tolerance_mm", 2.5)), "pairs": False,
                    "nets": [n for n in b.nets if any(fnmatch.fnmatch(x.lower(), q.lower()) for q in pats for x in (n, n.rsplit("/", 1)[-1]))]})
    return out + _rule_groups(project, b, ctx)


def _wants(project, b, ctx, L, what):
    """[(nets to lengthen together, by mm, why, tolerance)] -- `what` "groups": the members short of their group's
    longest, the two halves of a pair together; "pairs": the shorter half of each pair over its budget."""
    from ..checks import signal
    out = []
    grps = groups(project, b, ctx)
    short = lambda n: n.rsplit("/", 1)[-1]
    if what == "pairs":
        for p, n in signal.find_pairs(b.nets):
            kind = signal.pair_kind(p)
            tol = signal.pair_tolerance(ctx, p, n, kind) if kind else None
            for g in grps:
                if g["pairs"] and g.get("tol") and p in g["nets"] and n in g["nets"] and (not tol or g["tol"] < tol["mm"]):
                    tol = {"mm": g["tol"], "why": g["name"]}
            if not tol or L[p] == 0 or L[n] == 0:
                continue
            skew = abs(L[p] - L[n])
            if skew > NEARLY * tol["mm"]:
                out.append(((p if L[p] < L[n] else n,), skew, f"pair {short(p)}/{short(n)}: {skew:.2f} mm apart, "
                                                              f"{tol['mm']:g} mm allowed ({tol['why']})", tol["mm"]))
        return out
    mates = {}
    for p, n in signal.find_pairs(b.nets):
        mates[p], mates[n] = n, p
    need = {}
    for g in grps:
        mem = [n for n in g["nets"] if L[n] > 0]
        if g["pairs"] or not mem or (len(mem) < 2 and "tol" in g):
            continue
        tol = g.get("tol") or 0.0
        top = max(L[n] for n in mem) if g.get("tol") else g["least"]
        for n in mem:
            by = top - L[n]
            if by > NEARLY * tol and by > need.get(n, (0,))[0]:
                need[n] = (by, f"{g['name']}: {by:.2f} mm short of " + ("its longest" if tol else f"the {top:g} mm it must have"), tol, mem)
    seen = set()
    for n, (by, why, tol, mem) in sorted(need.items(), key=lambda kv: -kv[1][0]):
        if n in seen:
            continue
        m = mates.get(n)
        together = m if m in mem and L[m] > 0 else None    # both halves are held to the same length
        seen |= {n, together}
        by = min(by, max(0.0, by - (L[together] - L[n]) / 2)) if together else by
        out.append(((n, together) if together else (n,), by, why, tol))
    return out


def pairs(project, board=None):
    """Every pair the checks hold to a budget: [{p, n, kind, length_p, length_n, skew, budget, why, ok}], longest skew first."""
    from ..board import Board
    from ..checks.context import Context
    from ..checks import signal
    b = board or Board.load(project.pcb)
    ctx = Context(project, offline=True)
    L = b.net_lengths()
    out = []
    for p, n in signal.find_pairs(b.nets):
        kind = signal.pair_kind(p)
        tol = signal.pair_tolerance(ctx, p, n, kind) if kind else None
        if not tol:
            continue
        routed = L[p] > 0 and L[n] > 0
        skew = abs(L[p] - L[n])
        out.append({"p": p, "n": n, "kind": kind, "length_p": round(L[p], 3), "length_n": round(L[n], 3),
                    "skew": round(skew, 3) if routed else None, "budget": tol["mm"], "why": tol["why"],
                    "ok": (skew <= tol["mm"] + 1e-9) if routed else None})
    return sorted(out, key=lambda x: -(x["skew"] or 0) / max(x["budget"], 1e-6))


def tune(project, apply=True, log=print, apply_fn=None):
    from ..board import Board
    from ..checks.context import Context
    from ..checks import signal
    from ..pcb import client
    b = Board.load(project.pcb)
    ctx = Context(project, offline=True)
    L = b.net_lengths()
    if not (_wants(project, b, ctx, L, "groups") or _wants(project, b, ctx, L, "pairs")):
        return {"tuned": [], "left": []}
    T = Tuner(project, b, signal.find_pairs(b.nets))
    tuned, left = [], []
    for what in ("groups", "pairs"):                      # a pair's own skew last: it is the tighter of the two
        for nets, extra, why, tol in _wants(project, b, ctx, L, what):
            target = extra - tol / 2 if extra - tol / 2 > 0 else extra    # into the middle of the budget, not its edge
            added = T.longer(nets, target)
            for n in nets:
                L[n] += added
            name = "/".join(n.rsplit("/", 1)[-1] for n in nets)
            if added:
                tuned.append({"net": nets[0], "nets": list(nets), "added_mm": round(added, 3), "why": why})
                log(f"tuned {name}: +{added:.2f} mm ({why})")
            if extra - added > max(tol, 0.02) + 1e-6:
                left.append({"net": nets[0], "nets": list(nets), "short_mm": round(extra - added, 3),
                             "why": why + ("; only part of it fits" if added else
                                           "; no straight run with room for a meander" + (" of the pair" if len(nets) > 1 else ""))})
    ops = T.ops()
    rep = {"tuned": tuned, "left": left}
    if apply and ops:
        if any(z.net and not z.is_rule_area for z in b.zones):
            ops.append({"op": "fill"})
        res = (apply_fn or (lambda o: client.apply(project, o, live="auto")))(ops)
        rep["applied"] = bool(res.get("ok"))
    return rep


class Tuner:
    """The board's tracks while meanders are laid in them: what each net has, what is in the way, what to change."""

    def __init__(self, project, b, pairs=()):
        """pairs: a pair's halves may come as near each other as they run (nearer than the class's clearance): on the raster
        their copper is one net's, and how near a bump comes to either is measured."""
        from .driver import GridRoute
        self.b = b
        g = GridRoute(project, log=lambda m: None)
        g.as_one = {n: p for p, n in pairs}
        self.g = g.setup()
        self.mates = {**{n: p for p, n in pairs}, **{p: n for p, n in pairs}}
        self.B = self.g.B
        self.pads = collections.defaultdict(list)
        for p in self.g.dump["pads"]:
            self.pads[p["net"]].append(p)
        self.segs = collections.defaultdict(list)         # net -> [[layer, a, b, w, uuid of the board's track, takes no bump]]
        for t in b.tracks:
            if t.layer in self.B.layers:
                self.segs[t.net].append([t.layer, t.a, t.b, t.w, t.uuid, bool(t.mid or t.locked)])
        self.changed = set()                              # uuids of the tracks replaced
        self.copper = self.g.copper()
        self.rest = {}

    def ops(self):
        if not self.changed:
            return []
        new = [{"net": n, "layer": l, "a": [round(p[0], 4), round(p[1], 4)], "b": [round(q[0], 4), round(q[1], 4)], "w": w}
               for n, sg in self.segs.items() for l, p, q, w, uid, _ in sg if uid in self.changed]
        return [{"op": "delete", "uuids": sorted(self.changed), "kinds": ["track"]}, {"op": "tracks", "items": new}]

    # ------------------------------------------------------------------ what a bump must stay clear of
    def _copper(self, net, layer):
        """The net's own pads and vias on a layer, as (points, half width)."""
        k = (net, layer)
        if k not in self.rest:
            out = [([(v.x, v.y)], v.d / 2) for v in self.b.vias if v.net == net and layer in v.span(self.B.layers)]
            for p in self.pads.get(net, []):
                out += [([tuple(q) for q in poly["outline"]], 0.0) for poly in p["shape"].get(layer, [])]
            self.rest[k] = out
        return self.rest[k]

    def _free(self, run, lines, cl):
        """The bumps clear of everything: other nets on the router's raster, the net's and its pair's own copper measured."""
        layer, a, b, parts = run
        L = geom.dist(a, b)
        ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
        li = self.B.layers.index(layer)
        off = lambda q: abs((q[0] - a[0]) * -uy + (q[1] - a[1]) * ux)
        base = max(off(q) for _, sg, _ in parts for q in (sg[1], sg[2])) + 1e-3 if len(parts) > 1 else 1e-3
        mine = {n for n, _, _ in parts} | {self.mates.get(n) for n, _, _ in parts} - {None}
        near = [(sg[1], sg[2], sg[3] / 2) for n in mine for sg in self.segs[n]
                if sg[0] == layer and not any(sg is x for _, x, _ in parts)]
        dots = [c for n in mine for c in self._copper(n, layer)]
        for (net, sg, lt), pts in zip(parts, lines):
            h = sg[3] / 2
            for p, q in zip(pts, pts[1:]):
                if off(p) <= base and off(q) <= base:
                    continue                              # still on the line it was on
                if not _clear(self.B, lt, li, p, q) or \
                        not self.copper.clear(layer, p, q, h, net, self.g._cl_of(net), self.mates.get(net), -1.0):
                    return False
                if any(geom.seg_seg_dist(p, q, u, v) - h - hw < cl - 1e-4 for u, v, hw in near):
                    return False
                for poly, r in dots:
                    d = geom.seg_point_dist(poly[0], p, q) if len(poly) == 1 else \
                        min(geom.poly_dist(p, poly), geom.poly_dist(q, poly), min(geom.seg_seg_dist(p, q, u, v) for u, v in zip(poly, poly[1:] + poly[:1])))
                    if d - h - r < cl - 1e-4:
                        return False
        return True

    # ------------------------------------------------------------------ the straight runs
    def _runs(self, nets, lt):
        """[(layer, a, b, [(net, its segment, legal cells)])]: straight runs of a net, or where both halves of a pair run
        side by side (a, b: the middle between them), the longest first."""
        out = []
        if len(nets) == 1:
            for sg in self.segs[nets[0]]:
                if not sg[5]:
                    out.append((sg[0], sg[1], sg[2], [(nets[0], sg, lt[nets[0]])]))
        else:
            for s in self.segs[nets[0]]:
                Ls = geom.dist(s[1], s[2])
                if s[5] or Ls < 0.8:
                    continue
                ux, uy = (s[2][0] - s[1][0]) / Ls, (s[2][1] - s[1][1]) / Ls
                for t in self.segs[nets[1]]:
                    if t[5] or t[0] != s[0]:
                        continue
                    at = [((q[0] - s[1][0]) * ux + (q[1] - s[1][1]) * uy, (q[0] - s[1][0]) * -uy + (q[1] - s[1][1]) * ux) for q in (t[1], t[2])]
                    d = (at[0][1] + at[1][1]) / 2
                    w = (s[3] + t[3]) / 2
                    if abs(at[0][1] - at[1][1]) > 2e-3 or not w + 0.05 < abs(d) < w + 0.65:
                        continue
                    u0, u1 = max(0.0, min(at[0][0], at[1][0])), min(Ls, max(at[0][0], at[1][0]))
                    if u1 - u0 < 0.8:
                        continue
                    mid = [(s[1][0] + ux * u - uy * d / 2, s[1][1] + uy * u + ux * d / 2) for u in (u0, u1)]
                    out.append((s[0], mid[0], mid[1], [(nets[0], s, lt[nets[0]]), (nets[1], t, lt[nets[1]])]))
        return sorted(out, key=lambda r: -geom.dist(r[1], r[2]))

    def _shapes(self, run, starts, h, gap, c, side, d):
        """The run's lines with the bumps in: [points] for each of its nets; None when a corner has no room."""
        from .pairs import beside
        _, a, b, parts = run
        mid = _line(a, b, starts, h, gap, c, side)
        if len(parts) == 1:
            return [mid]
        out = [beside(mid, -d / 2), beside(mid, d / 2)]   # the first half lies on the other side of the middle from the second
        return out if all(out) else None

    def longer(self, nets, extra):
        """Bumps that make the net (or the pair, both halves alike) `extra` mm longer, over as many straight runs as it
        takes. Returns how much was added."""
        prof = {n: self.g.net_class.get(n, "Default") for n in nets}
        lt = {n: self.B.legal(n, prof[n])[0] for n in nets}
        cl = max(self.B.profiles[prof[n]].cl for n in nets)
        done = 0.0
        for _ in range(12):
            left = extra - done
            if left < 0.02:
                break
            best = None
            for run in self._runs(nets, lt)[:24]:
                got = self._on(run, left, cl)
                if got and (best is None or got[0] > best[0] + 1e-6):
                    best = got
                if best and best[0] >= left - 1e-6:
                    break
            if not best or best[0] < min(0.1, left / 2):
                break
            added, run, lines = best
            self._put(run, lines)
            done += added
        return done

    def _on(self, run, extra, cl):
        """(added, run, lines): what one straight run takes of `extra`; None for nothing."""
        layer, a, b, parts = run
        L = geom.dist(a, b)
        w = max(sg[3] for _, sg, _ in parts)
        d = 0.0
        if len(parts) > 1:
            s = parts[0][1]
            u = ((s[2][0] - s[1][0]) / geom.dist(s[1], s[2]), (s[2][1] - s[1][1]) / geom.dist(s[1], s[2]))
            q = parts[1][1][1]
            d = (q[0] - s[1][0]) * -u[1] + (q[1] - s[1][1]) * u[0]
        wide = abs(d) + w                                 # the copper of the run from edge to edge
        gap = max(wide + max(cl, 2 * w), 0.4)
        c0 = max(gap / 4, 0.45 * abs(d))
        if not _count(L, gap, c0):
            return None
        amps = sorted({round(max(v, wide + 0.25), 3) for v in (6 * w, 1.5, 2.2, TALLEST, 4.5 * w, 3 * w)}, key=lambda v: (v > max(1.5, 6 * w), -v))
        best = None
        for amp in amps:
            most = 2 * amp - MEANDER_K * c0
            if most <= 0:
                continue
            nb = max(1, math.ceil(extra / most - 1e-9))
            for side in (1, -1):
                if nb <= _count(L, gap, c0):              # all of it here, evenly: in the middle, else further along
                    h, c = _height(extra, nb, c0)
                    if len(parts) > 1 and c < 0.45 * abs(d):
                        continue
                    used = (2 * nb - 1) * gap + 2 * c
                    slack = (L - gap - used) / 2
                    k = int(max(0.0, slack) / (gap / 2))
                    for o in sorted((i * gap / 2 for i in range(-k, k + 1)), key=abs):
                        starts = [(L - used) / 2 + o + i * 2 * gap for i in range(nb)]
                        lines = self._shapes(run, starts, h, gap, c, side, d)
                        if lines and self._free(run, lines, cl):
                            return extra, run, lines
                starts, s0 = [], gap / 2                  # else as many full bumps as find room
                while s0 + gap + 2 * c0 <= L - gap / 2 + 1e-9 and len(starts) < nb:
                    one = self._shapes(run, [s0], amp, gap, c0, side, d)
                    if one and self._free(run, one, cl):
                        starts.append(s0)
                        s0 += 2 * gap
                    else:
                        s0 += gap / 4
                if starts:
                    adds = min(extra, len(starts) * most)
                    if best is None or adds > best[0] + 1e-6:
                        h, c = _height(adds, len(starts), c0)
                        if len(parts) > 1 and c < 0.45 * abs(d):
                            continue
                        lines = self._shapes(run, starts, h, gap, c, side, d)
                        if lines and self._free(run, lines, cl):
                            best = (adds, run, lines)
        return best

    def _put(self, run, lines):
        layer, a, b, parts = run
        for (net, sg, _), pts in zip(parts, lines):
            if geom.dist(sg[1], pts[0]) > geom.dist(sg[1], pts[-1]):
                pts = pts[::-1]
            whole = [sg[1]] + [q for q in pts] + [sg[2]]
            on = lambda q: geom.seg_point_dist(q, sg[1], sg[2]) < 1e-3
            pieces = [[layer, p, q, sg[3], sg[4], not (on(p) and on(q))] for p, q in zip(whole, whole[1:]) if geom.dist(p, q) > 1e-6]
            self.segs[net] = [x for x in self.segs[net] if x is not sg] + pieces
            self.changed.add(sg[4])
            for _, p, q, w, _, _ in pieces:
                self.B.stamp_track(net, layer, p, q, w)
                self.copper.add(layer, "seg", (p, q), w / 2, net, self.g._cl_of(net))


def _clear(B, lt, li, a, b):
    """Every raster cell along a run is legal for the net on that layer."""
    n = max(2, int(geom.dist(a, b) / 0.05) + 1)
    for k in range(n):
        f = k / (n - 1)
        x, y = a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f
        j, i = B.cell(x, y)
        if not (0 <= j < B.ny and 0 <= i < B.nx) or not lt[li][j * B.nx + i]:
            return False
    return True
