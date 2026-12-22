"""Room for a net that found none: the tracks in its way taken up and laid again round it, on the board as it stands.

    done = open_up(project, ["/TR2_TAP"])      -> {"done": [net], "left": {net: why}, "moved": {net: [the nets moved for it]}}

A route that ends with a net or two open has usually filled the board well except where those want to go. A person then asks
which tracks are in the way, moves those few and leaves the rest alone. So does this: the net's way is looked for on the board
without its tracks, each cell under someone else's copper dear; whoever lies on it is taken up together with it, and the lot is
routed again as one small job with all other copper held. All of it or nothing, a wider circle with each try."""
import time

import numpy as np

from .. import geom
from . import router as R

DEAR = 40.0          # a cell under another net's track (a step is 10): round three tracks rather than through four
TRIES = 3
MOST = 24            # nets moved for one
ROUND = (None, 25.0, 80.0)      # mm round its ends the way is looked for: as routing does, then wider (round a whole connector)


def _quiet(*a, **k):
    pass


def _way(bare, full, net, free=()):
    """([(layer, (x, y))], how far round its ends): the net's cheapest way over the bare board where it is taken as the board
    stands; None when it has none at all (walled in by pads, keep-outs and copper that stays). free: nets whose own tracks
    cost nothing (they are laid again too)."""
    from .driver import islands
    by_net = bare._by_net
    job = by_net.get(net)
    if job is None:
        return None
    B, Rt = bare.B, bare.Rt
    isl = sorted(islands(B, Rt, net, job.pads, bare.dump, ports=bare.ports.get(net), prof=job.prof), key=lambda g: g[2], reverse=True)
    taken, tree, wide = [], list(isl[0][0]) if isl else [], None
    for prof in dict.fromkeys((job.prof,)):
        for g in isl[1:]:
            (lt0, lv0), (lt1, lv1) = B.legal(net, prof), full.B.legal(net, prof)
            lt0, lt1 = np.asarray(lt0).reshape(len(B.layers), B.N), np.asarray(lt1).reshape(len(B.layers), B.N)
            if free:
                lt1 = _uncovered(full, free, lt0, lt1, B.profiles[prof])
            cost = ((lt0 != 0) & (lt1 == 0)).astype(np.float32).ravel() * np.float32(DEAR)
            mx, Rt.max_expand = Rt.max_expand, 6 * Rt.max_expand
            try:
                for m in ROUND[ROUND.index(wide):]:
                    path = Rt.astar(net, prof, tree, g[0], 1.0, True, _legal=(lt0.astype(np.uint8), np.asarray(lv0).astype(np.uint8)),
                                    cell_cost=cost, margin=m)
                    if path is not None:
                        break
            finally:
                Rt.max_expand = mx
            if path is None:
                return None
            wide = m
            xy = lambda idx: (float(B.GX[idx // B.nx, idx % B.nx]), float(B.GY[idx // B.nx, idx % B.nx]))
            taken += [(B.layers[l], xy(i)) for l, i in path if not lt1[l][i]]
            lv1 = np.asarray(lv1).ravel()
            taken += [(None, xy(i)) for (l0, i), (l1, _) in zip(path, path[1:]) if l0 != l1 and not lv1[i]]
            tree += list(path)
    return taken, wide


def _uncovered(full, nets, lt0, lt1, pr):
    """lt1 with the cells free again that only these nets' own tracks and vias close."""
    B, out = full.B, lt1.copy()
    for t in full.dump["tracks"]:
        if t["net"] in nets and t["layer"] in B.layers:
            r = t["w"] / 2 + pr.w / 2 + pr.cl + 0.1
            xs, ys = sorted((t["a"][0], t["b"][0])), sorted((t["a"][1], t["b"][1]))
            j0, j1, i0, i1 = B._window(xs[0] - r, ys[0] - r, xs[1] + r, ys[1] + r)
            l = B.layers.index(t["layer"])
            near = R._seg_dist(B.GX[j0:j1, i0:i1], B.GY[j0:j1, i0:i1], t["a"][0], t["a"][1], t["b"][0], t["b"][1]) <= r
            sub = out[l].reshape(B.ny, B.nx)[j0:j1, i0:i1]
            sub[near] = lt0[l].reshape(B.ny, B.nx)[j0:j1, i0:i1][near]
    return out


def _owners(full, taken, reach):
    """The nets whose tracks and vias lie within reach(net) of those points."""
    out = {}
    if not taken:
        return out
    by_layer = {}
    for l, q in taken:
        by_layer.setdefault(l, []).append(q)
    anywhere = by_layer.pop(None, [])
    every = [q for qs in by_layer.values() for q in qs] + anywhere
    for t in full.dump["tracks"]:
        pts = by_layer.get(t["layer"], []) + anywhere
        d = min((geom.seg_point_dist(q, t["a"], t["b"]) for q in pts), default=1e9) - t["w"] / 2
        if d <= reach(t["net"]):
            out[t["net"]] = min(d, out.get(t["net"], 1e9))
    for v in full.dump["vias"]:
        d = min((geom.dist(q, v["pos"]) for q in every), default=1e9) - v["d"] / 2
        if d <= reach(v["net"]):
            out[v["net"]] = min(d, out.get(v["net"], 1e9))
    return out


def apart(g, pairs):
    """{(net, partner): how much of it runs side by side} for the pairs that run apart for longer than their ends need, by the
    router's own measure (APART_MM where the board has a rule for the pair's widest gap, else COUPLED)."""
    from . import driver, drurules
    out, seen = {}, set()
    for a, b in sorted(pairs.items()):
        k = tuple(sorted((a, b)))
        if k in seen:
            continue
        seen.add(k)
        c, want = min(g.coupling(a, b), g.coupling(b, a)), driver.COUPLED
        if drurules.has_widest_gap(g.dru, g.net_class.get(a, "Default")):
            L = sum(geom.dist(x[1], x[2]) for r in g.Rt.routes if r["net"] == a for x in r["segments"])
            want = max(want, 1 - driver.APART_MM / max(L, 1e-6))
        if 0 < c < want:
            out[k] = c
    return out


def bring_together(project, pairs, minutes=3.0, live="auto", log=print, stop=None):
    """Pairs whose halves run apart because another net's via or track stands between them: the pair laid again as one with
    the nets in its way moved over. pairs: {(net, partner): how much of it runs side by side now}. Kept when more of it does
    and every net is joined. Returns the pairs brought together."""
    from ..pcb import client
    from .driver import GridRoute
    t_end, done, grids = time.time() + 60.0 * minutes, [], None
    for (a, b), c0 in sorted(pairs.items(), key=lambda kv: kv[1]):
        tried = []
        for first, second, along in ((a, b, True), (b, a, True), (a, b, False), (b, a, False)):
            if time.time() > t_end or (stop is not None and stop.is_set()):
                return done
            if grids is None:
                grids = _boards(project, GridRoute)
            bare, full = grids
            pr = bare.B.profiles[bare._by_net[first].prof]
            pitch = bare.pair_pitch(a, b, pr.name)[0]
            if along:                                          # what stands beside this half where the other left it
                way = _alone(full, first, second, pitch)
            else:                                              # another way altogether, wide enough for both
                found = _way(bare, full, first, free=(a, b))
                way = found[0] if found else None
            who = _movers(bare, full, way, pr, (a, b), pitch) if way else None
            if not who or set(who) in tried:
                continue
            tried.append(set(who))
            h = GridRoute(project, nets=[a, b] + who, clear=True, log=_quiet, v2=True).setup()
            h.minutes, h.stop = max(0.5, min(1.5, (t_end - time.time()) / 60.0)), stop
            s, segs, vias = h.run()
            c = min(h.coupling(a, b), h.coupling(b, a))
            if s["failed"] or s.get("halted") == "stopped" or c < c0 + (1 - c0) / 3 or _worse(full, h, [a, b] + who):
                continue
            if client.apply(project, h.ops(segs, vias), live=live).get("ok"):
                done.append((a, b))
                log(f"  {a.rsplit('/', 1)[-1]} and {b.rsplit('/', 1)[-1]} side by side again ({100 * c0:.0f}% to {100 * c:.0f}%), {len(who)} net{'s' if len(who) != 1 else ''} moved over")
                grids = None
            break
    return done


def tie_in(project, nets, minutes=3.0, live="auto", log=print, stop=None):
    """Pieces of a pour with pads on them that other nets' tracks cut off from the rest, where no track or via finds a way out:
    the tracks round the piece taken up, the piece joined, the tracks laid again round that. Returns the pads joined."""
    from ..pcb import client, stitch
    from .driver import Board, GridRoute, tie_pieces
    t_end, done = time.time() + 60.0 * minutes, []
    for net in nets:
        stuck = set()
        for _ in range(8):                                     # one piece at a time: the fill changes with each
            pieces = stitch.parts(Board.load(project.pcb), net)
            loose = [c for k, c in pieces[3].items() if k != pieces[2] and c["pads"]] if pieces[2] is not None else []
            name = lambda c: tuple(sorted(f"{p.ref}.{p.num}" for p in c["pads"]))
            loose = [c for c in loose if name(c) not in stuck]
            if not loose:
                break
            c = min(loose, key=lambda c: len(c["pads"]))
            full, joined = GridRoute(project, log=_quiet, v2=True).setup(), False
            by_net = {j.net: j for j in full.jobs()}
            mates = full.pairs(list(by_net.values()))
            spots = [(l, (p.x, p.y)) for p in c["pads"] for l in p.layers if l in full.B.layers]
            for l, pl, _a in c["islands"]:
                spots += [(l, tuple(q)) for q in pl]
            for reach in (0.6, 1.5, 2.5):
                if time.time() > t_end or (stop is not None and stop.is_set()):
                    return done
                near = _owners(full, spots, lambda n: reach)
                who = [n for n in sorted(near, key=near.get) if n in by_net and n != net]
                who += [mates[n] for n in who if n in mates and mates[n] not in who]
                if not who or len(who) > MOST:
                    continue
                h = GridRoute(project, nets=who, clear=True, log=_quiet, v2=True).setup()
                small = {**pieces[3]}
                made = tie_pieces(h, net, (None, None, pieces[2], {k: x for k, x in small.items() if k == pieces[2] or x is c}))
                if not made:
                    continue
                h.minutes, h.stop = max(0.5, min(1.5, (t_end - time.time()) / 60.0)), stop
                s, segs, vias = h.run()
                if s["failed"] or s.get("halted") == "stopped" or _worse(full, h, who):
                    continue
                if client.apply(project, h.ops(segs, vias), live=live).get("ok"):
                    done += made
                    joined = True
                    log(f"  {net.rsplit('/', 1)[-1]}: {', '.join(made[:4])} joined to the rest of the pour, {len(who)} net{'s' if len(who) != 1 else ''} moved over")
                break
            if not joined:
                stuck.add(name(c))
    return done


def _alone(full, net, mate, pitch):
    """[(layer, point)] along the net's tracks where its partner does not run beside it."""
    theirs = [t for t in full.dump["tracks"] if t["net"] == mate]
    out = []
    for t in full.dump["tracks"]:
        if t["net"] != net:
            continue
        n = max(1, int(geom.dist(t["a"], t["b"]) / 0.4))
        for k in range(n + 1):
            q = tuple(t["a"][i] + (t["b"][i] - t["a"][i]) * k / n for i in (0, 1))
            if min((geom.seg_point_dist(q, u["a"], u["b"]) for u in theirs if u["layer"] == t["layer"]), default=9e9) > pitch + 0.15:
                out.append((t["layer"], q))
    return out


def _boards(project, GridRoute):
    """The board without its tracks, and as it stands."""
    grids = [GridRoute(project, clear=c, log=_quiet, v2=True).setup() for c in (True, False)]
    grids[0]._by_net = {j.net: j for j in grids[0].jobs()}
    return grids


def _movers(bare, full, way, pr, own, extra):
    """The nets to take up for a way through (pairs whole), nearest first; None when they are too many or not to be moved."""
    keep = lambda n: max(pr.cl, bare.B.profiles[bare.net_class.get(n, "Default")].cl) if n else pr.cl
    who = _owners(full, way, lambda n: pr.w / 2 + keep(n) + 0.12 + extra)
    mates = bare.pairs(list(bare._by_net.values()))
    who = [n for n in sorted(who, key=who.get) if n not in own and n in bare._by_net]
    who += [mates[n] for n in who if n in mates and mates[n] not in who and mates[n] not in own]
    return who if len(who) <= MOST else None


def _copper(g, routed):
    """[(net, layer or None for every layer, a, b, half width)] of a router's board: its tracks and vias, and those it laid."""
    out = [(t["net"], t["layer"], t["a"], t["b"], t["w"] / 2) for t in g.dump["tracks"]]
    out += [(v["net"], None, v["pos"], v["pos"], v["d"] / 2) for v in g.dump["vias"]]
    for r in g.Rt.routes if routed else ():
        if not r.get("fixed"):
            out += [(r["net"], l, a, b, w / 2) for l, a, b, w in r["segments"]] + [(r["net"], None, q, q, d / 2) for q, d, _ in r["vias"]]
    return out


def _close(g, nets, routed):
    """How many places the copper of `nets` comes nearer another net's than the classes and the board's rules ask. A pair's
    halves are not counted against each other, nor anything in a fine-pitch area (it has a rule of its own)."""
    B, mates, every = g.B, g.pairs(g.jobs()), _copper(g, routed)
    n, nets = 0, set(nets)
    for x in (c for c in every if c[0] in nets):
        (ax, ay), (bx, by) = x[2], x[3]
        for y in every:
            if y[0] == x[0] or y[0] in nets and y[0] < x[0] or x[1] and y[1] and x[1] != y[1]:
                continue
            need = max(g._cl_of(x[0]), g._cl_of(y[0])) + x[4] + y[4] - 0.002
            if min(ax, bx) - need > max(y[2][0], y[3][0]) or max(ax, bx) + need < min(y[2][0], y[3][0]) or \
                    min(ay, by) - need > max(y[2][1], y[3][1]) or max(ay, by) + need < min(y[2][1], y[3][1]):
                continue
            if mates.get(x[0]) == y[0] or B.neck_mask[B.cell((ax + bx) / 2, (ay + by) / 2)]:
                continue
            n += geom.seg_seg_dist(x[2], x[3], y[2], y[3]) < need
    return n


def _worse(full, h, nets):
    """Would the board take harm: a pair moved that runs apart now, or copper nearer than the rules allow where it was not?"""
    return bool(_split(full, h, nets)) or _close(h, nets, True) > _close(full, nets, False)


def _split(full, h, who):
    """The pairs among the nets moved that run side by side for less of their way than they did."""
    mates, out = full.pairs(full.jobs() + h.jobs()), []
    kept = full.Rt.routes
    try:
        full.Rt.routes = [{"net": n, "vias": [], "segments": [(t["layer"], t["a"], t["b"], t["w"]) for t in full.dump["tracks"] if t["net"] == n]} for n in who]
        for n in who:
            m = mates.get(n)
            if m in who and n < m and min(h.coupling(n, m), h.coupling(m, n)) < min(full.coupling(n, m), full.coupling(m, n)) - 0.05:
                out.append(n)
    finally:
        full.Rt.routes = kept
    return out


def open_up(project, nets, minutes=5.0, live="auto", log=print, stop=None):
    """See the module. minutes: for all of them together."""
    from ..pcb import client
    from .driver import GridRoute
    t_end, res = time.time() + 60.0 * minutes, {"done": [], "left": {}, "moved": {}}
    grids = None
    for net in list(nets):
        short = net.rsplit("/", 1)[-1]
        why = "pads and keep-outs close every way at its class's width and clearance, even with all other tracks taken up"
        for k in range(TRIES):
            if time.time() > t_end or (stop is not None and stop.is_set()):
                why = "out of time"
                break
            if grids is None:
                grids = _boards(project, GridRoute)
            bare, full = grids
            found = _way(bare, full, net)
            if found is None:
                break
            way, wide = found
            job = bare._by_net[net]
            pr = bare.B.profiles[job.prof]
            who = _movers(bare, full, way, pr, (net,), (0.0, 1.0, 2.5)[k])
            if who is None:
                why = f"over {MOST} nets are in its way"
                break
            if not who and k:
                continue
            h = GridRoute(project, nets=[net] + who, clear=True, log=_quiet, v2=True).setup()
            if wide:
                h.Rt.margin = int(wide / R.RES)
            h.minutes, h.stop = max(0.5, min(2.0, (t_end - time.time()) / 60.0)), stop
            s, segs, vias = h.run()
            if s["failed"] or s.get("halted") == "stopped":
                why = f"moving {len(who)} net{'s' if len(who) != 1 else ''} for it left {', '.join(n.rsplit('/', 1)[-1] for n in list(s['failed'])[:4])} open"
                continue
            split = _split(full, h, who)
            if split:                                          # not at the price of a pair that no longer runs as one
                why = f"moving {len(who)} nets for it pulled {', '.join(n.rsplit('/', 1)[-1] for n in split[:3])} away from its partner"
                continue
            if _close(h, [net] + who, True) > _close(full, [net] + who, False):
                why = f"moving {len(who)} nets for it brought tracks nearer than the rules allow"
                continue
            got = client.apply(project, h.ops(segs, vias), live=live)
            if not got.get("ok"):
                why = str(got.get("error") or "the board did not take it")
                break
            res["done"].append(net)
            res["moved"][net] = who
            log(f"  {short}: joined after moving {len(who)} net{'s' if len(who) != 1 else ''}" + (f" ({', '.join(n.rsplit('/', 1)[-1] for n in who[:6])}{' ...' if len(who) > 6 else ''})" if who else ""))
            why, grids = None, None
            break
        if why:
            res["left"][net] = why
            log(f"  {short}: still open: {why}")
    return res
