"""The route plan: where each net runs, decided for the whole board before any track is drawn -- the channel it takes
and the layer it is on -- so that no channel is asked to hold more tracks than fit, the way a person plans a dense board.

The board is cut into tiles of about a millimetre. On each layer, each tile edge holds as many tracks as fit across it
(the free stretches of the grid router's raster at that edge, at the track pitch), and each tile as many vias as fit in
it. Every net is routed over the tiles, as a tree that joins its pads. Nets may crowd an edge past its room at a price
that rises each round, and edges crowded in a round stay dearer for good (negotiated congestion: PathFinder, McMurchie
and Ebeling), until no edge holds more than it can. On a few thousand tiles a round takes a moment, where the same
negotiation on the fine raster takes minutes and does not settle.

Each net then has a corridor -- the tiles and layers of its plan -- and the detailed router draws its tracks inside it.

    P = Plan(g)                      g: a GridRoute after setup(), its raster as it stands
    P.run(jobs)                      {net: Job}; afterwards P.over: [(layer, x, y, nets)] edges still over their room
    P.corridor(net, grow=1)          [layers, N] uint8: the raster cells the net's tracks may use
"""
import math, time, collections

import numpy as np

from . import router as R
from .. import geom

DIR_K = 1.5         # a step against its layer's direction (a stack-up plan's) costs this much more
BEND = 0.3          # a corner, in tiles of track
PRES0 = 0.5         # an edge's first price for a track over its room
PRES_GROW = 1.5     # ... rising each round
HIST_K = 0.4        # an edge over its room in a round: dearer by this (times the excess) for good
ROUNDS = 40
BLOCKED = 40.0      # an edge with no room at all (pads, a keep-out, the board's edge): this many tiles to cross
OWN = 0.05          # an edge the net's own tree already takes: nearly free for its next branch
OFF_TILE = 3.0      # the detailed router, a step off the net's planned tiles (within its corridor): this much dearer
OFF_LAYER = 6.0     # ... on a layer the plan did not give it there
REPLAN_K = 1.5      # a tile where nets still share copper on the fine raster: its edges this much dearer in the plan


def _lanes(v, pitch_cells):
    """How many parallel tracks fit across a stretch of raster cells (True = a track's centre may be there)."""
    if not v.any():
        return 0
    x = np.concatenate(([0], v.astype(np.int8), [0]))
    d = np.diff(x)
    starts, ends = np.nonzero(d == 1)[0], np.nonzero(d == -1)[0]
    return int(sum(int((e - s - 1) // pitch_cells) + 1 for s, e in zip(starts, ends)))


class Plan:
    def __init__(self, g, tile_mm=None):
        B = g.B
        self.g, self.B, self.Rt = g, B, g.Rt
        span = max(B.nx, B.ny) * R.RES
        tile = tile_mm or min(2.0, max(0.6, span / 110.0))
        self.k = k = max(4, int(round(tile / R.RES)))
        self.tile = k * R.RES
        self.nx, self.ny = -(-B.nx // k), -(-B.ny // k)
        self.nl = len(B.layers)
        self.NT = self.nx * self.ny
        self.prof = "Default" if "Default" in B.profiles else next(iter(B.profiles))
        dirs = self.Rt.directions or {}
        self.xf = np.array([DIR_K if dirs.get(l) == "y" else 1.0 for l in B.layers], np.float32)   # a step along x
        self.yf = np.array([DIR_K if dirs.get(l) == "x" else 1.0 for l in B.layers], np.float32)   # a step along y
        self.via_tiles = float(self.Rt.via_cost) / 10.0 * R.RES / self.tile
        self._capacities()
        pr = B.profiles[self.prof]
        self.via_lanes = (pr.via_d + pr.cl) / self.pitch          # the lanes a via takes from a tile, either way
        shp = (self.nl, self.ny, self.nx)
        self.use_e, self.use_n = np.zeros(shp, np.float32), np.zeros(shp, np.float32)
        self.use_v = np.zeros((self.ny, self.nx), np.float32)
        self.hist_e, self.hist_n = np.zeros(shp, np.float32), np.zeros(shp, np.float32)
        self.hist_v = np.zeros((self.ny, self.nx), np.float32)
        self.pres = PRES0
        self.paths = {}           # net -> {"e", "n", "v": flat index arrays, "nodes": set((layer, tile)), "pins": set(tile)}
        self.failed = {}
        self.over = []

    # ---------------------------------------------------------------- room
    def _free(self):
        """Per layer: where a track of the default class may have its centre, for any net (the raster as it stands)."""
        B = self.B
        pr = B.profiles[self.prof]
        out = []
        for li in range(self.nl):
            f = B.T[self.prof][li] == -1
            if pr.neck:
                f = np.where(B.neck_mask, B.T[pr.neck][li] == -1, f)
            out.append(f)
        return out

    def _capacities(self):
        B, k = self.B, self.k
        pr = B.profiles[self.prof]
        pitch = pr.w + max(pr.cl, B.class_cl.get(self.prof, pr.cl))
        self.pitch = pitch
        pc = max(1, int(round(pitch / R.RES)))
        if pr.neck:
            npr = B.profiles[pr.neck]
            pcn = max(1, int(round((npr.w + npr.cl) / R.RES)))
        else:
            pcn = pc
        free = self._free()
        self.free = free
        nl, nx, ny = self.nl, self.nx, self.ny
        cap_e = np.zeros((nl, ny, nx), np.float32)
        cap_n = np.zeros((nl, ny, nx), np.float32)
        for li in range(nl):
            f = free[li]
            for ti in range(nx - 1):                      # the edge between tile columns ti and ti + 1
                c = (ti + 1) * k
                if c >= B.nx:
                    continue
                col = f[:, c]
                neck = B.neck_mask[:, c]
                for tj in range(ny):
                    r0, r1 = tj * k, min((tj + 1) * k, B.ny)
                    seg = col[r0:r1]
                    cap_e[li, tj, ti] = _lanes(seg, pcn if neck[r0:r1].mean() > 0.5 else pc)
            for tj in range(ny - 1):                      # between tile rows tj and tj + 1
                r = (tj + 1) * k
                if r >= B.ny:
                    continue
                row = f[r, :]
                neck = B.neck_mask[r, :]
                for ti in range(nx):
                    c0, c1 = ti * k, min((ti + 1) * k, B.nx)
                    cap_n[li, tj, ti] = _lanes(row[c0:c1], pcn if neck[c0:c1].mean() > 0.5 else pc)
        # vias: the spots in a tile where a through via of the default class fits, one per via's own square
        okv = B.via_ok.copy()
        for li in range(nl):
            okv &= B.V[self.prof][li] == -1
        a = max(1.0, ((pr.via_d + pr.cl) / R.RES) ** 2)
        pad = np.zeros((ny * k, nx * k), bool)
        pad[:B.ny, :B.nx] = okv
        cnt = pad.reshape(ny, k, nx, k).sum(axis=(1, 3))
        self.cap_v = np.floor(cnt / a).astype(np.float32)
        self.cap_e, self.cap_n = cap_e, cap_n

    # ---------------------------------------------------------------- terminals
    def tile_of(self, idx):
        j, i = divmod(int(idx), self.B.nx)
        return (j // self.k) * self.nx + i // self.k

    def terminals(self, job):
        """The net's islands (driver.islands) as sets of (layer, tile) nodes, largest first; and its pin tiles."""
        from .driver import islands
        g = self.g
        isl = islands(self.B, self.Rt, job.net, job.pads, g.dump, ports=g.ports.get(job.net), whole=True)
        out = []
        for cells, pts, n, _ in sorted(isl, key=lambda x: (x[2], len(x[0])), reverse=True):
            nodes = {(l, self.tile_of(idx)) for l, idx in cells}
            if nodes:
                out.append(nodes)
        return out

    # ---------------------------------------------------------------- prices
    def _costs(self, demand, pins, layers=None):
        """This net's step and via prices: the base (layer direction), times the history, times the present excess."""
        over_e = np.maximum(0.0, self.use_e + demand - self.cap_e)
        over_n = np.maximum(0.0, self.use_n + demand - self.cap_n)
        ce = self.xf[:, None, None] * (1.0 + self.hist_e) * (1.0 + self.pres * over_e)
        cn = self.yf[:, None, None] * (1.0 + self.hist_n) * (1.0 + self.pres * over_n)
        ce = ce + np.where(self.cap_e <= 0, BLOCKED, 0.0).astype(np.float32)
        cn = cn + np.where(self.cap_n <= 0, BLOCKED, 0.0).astype(np.float32)
        ce[:, :, self.nx - 1] = -1.0                       # nothing east of the last column, north of the last row
        cn[:, self.ny - 1, :] = -1.0
        over_v = np.maximum(0.0, self.use_v + 1.0 - self.cap_v)
        h = 0.5 * self.via_lanes                           # ... and a via takes lanes on every layer of its tile
        oe = np.maximum(0.0, self.use_e + h - self.cap_e).max(axis=0)
        on = np.maximum(0.0, self.use_n + h - self.cap_n).max(axis=0)
        round_ = oe.copy()
        round_[:, 1:] = np.maximum(round_[:, 1:], oe[:, :-1])
        round_ = np.maximum(round_, on)
        round_[1:, :] = np.maximum(round_[1:, :], on[:-1, :])
        cv = self.via_tiles * (1.0 + self.hist_v) * (1.0 + self.pres * (over_v + round_))
        cv = np.where(self.cap_v <= 0, -1.0, cv).astype(np.float32)
        for t in pins:                                     # round its own pads the net goes as it must (the detailed
            tj, ti = divmod(t, self.nx)                    # router finds its way out of a pad row)
            ce[:, tj, ti] = self.xf
            cn[:, tj, ti] = self.yf
            if ti > 0:
                ce[:, tj, ti - 1] = self.xf
            if tj > 0:
                cn[:, tj - 1, ti] = self.yf
            if self.cap_v[tj, ti] <= 0:
                cv[tj, ti] = 2.0 * self.via_tiles
        if layers is not None:
            for li in range(self.nl):
                if self.B.layers[li] not in layers:
                    ce[li] = -1.0
                    cn[li] = -1.0
        ce[:, :, self.nx - 1] = -1.0
        cn[:, self.ny - 1, :] = -1.0
        return np.ascontiguousarray(ce, np.float32), np.ascontiguousarray(cn, np.float32), np.ascontiguousarray(cv, np.float32)

    # ---------------------------------------------------------------- one net
    def _search(self, ce, cn, cv, sources, targets):
        L = R._lib()
        NT = self.NT
        src = np.array(sorted(l * NT + t for l, t in sources), dtype=np.int32)
        tmask = np.zeros(self.nl * NT, np.uint8)
        tt = [t for _, t in targets]
        tmask[np.array([l * NT + t for l, t in targets], dtype=np.int64)] = 1
        tj = [t // self.nx for t in tt]
        ti = [t % self.nx for t in tt]
        out = np.zeros(self.nl * NT + 16, np.int32)
        n = L.gr_search(self.nx, self.ny, self.nl, ce.ravel(), cn.ravel(), cv, src, len(src), tmask,
                        min(ti), max(ti), min(tj), max(tj), BEND, float(min(self.xf.min(), self.yf.min())), out, len(out))
        if n <= 0:
            return None
        return [(int(v) // NT, int(v) % NT) for v in out[:n]]

    def _route(self, net, job, demand):
        isl = self.terminals(job)
        if len(isl) < 2:
            return None
        pins = {t for nodes in isl for _, t in nodes}
        ce, cn, cv = self._costs(demand, pins, getattr(job, "layers", None))
        tree = set(isl[0])
        rest = isl[1:]
        E, Nn, V = set(), set(), set()
        nx, NT = self.nx, self.NT

        def txy(t):
            return (t % nx, t // nx)
        while rest:
            tpts = [txy(t) for _, t in tree]
            nxt = min(rest, key=lambda s: min(abs(a[0] - b[0]) + abs(a[1] - b[1]) for _, t in s for b in [txy(t)]
                                              for a in tpts[:400]))
            rest.remove(nxt)
            path = self._search(ce, cn, cv, tree, nxt)
            if path is None:
                self.failed[net] = "no way on the plan's tiles"
                continue
            for (l0, t0), (l1, t1) in zip(path, path[1:]):
                if l0 != l1:
                    V.add(t1)
                    continue
                if t1 == t0 + 1:
                    e = (l0, t0); E.add(e); ce[l0, t0 // nx, t0 % nx] = min(ce[l0, t0 // nx, t0 % nx], OWN)
                elif t1 == t0 - 1:
                    e = (l0, t1); E.add(e); ce[l0, t1 // nx, t1 % nx] = min(ce[l0, t1 // nx, t1 % nx], OWN)
                elif t1 == t0 + nx:
                    e = (l0, t0); Nn.add(e); cn[l0, t0 // nx, t0 % nx] = min(cn[l0, t0 // nx, t0 % nx], OWN)
                elif t1 == t0 - nx:
                    e = (l0, t1); Nn.add(e); cn[l0, t1 // nx, t1 % nx] = min(cn[l0, t1 // nx, t1 % nx], OWN)
            for t in V:
                cv[t // nx, t % nx] = min(cv[t // nx, t % nx], OWN) if cv[t // nx, t % nx] >= 0 else cv[t // nx, t % nx]
            tree |= set(path) | nxt
        def flat(es):
            return np.array([l * NT + t for l, t in es], dtype=np.int64)
        # the edges round its own pads are not counted against the room: the pad rows are the detailed router's
        own = lambda t: t in pins
        e_used = [(l, t) for l, t in E if not (own(t) or own(t + 1))]
        n_used = [(l, t) for l, t in Nn if not (own(t) or own(t + nx))]
        # a through via takes room on every layer of its tile: half its width in lanes from each of the tile's edges
        ve, vn = [], []
        for t in V:
            tj, ti = divmod(t, nx)
            for l in range(self.nl):
                ve.append(l * NT + t)
                vn.append(l * NT + t)
                if ti > 0:
                    ve.append(l * NT + t - 1)
                if tj > 0:
                    vn.append(l * NT + t - nx)
        return {"e": flat(e_used), "n": flat(n_used), "v": np.array(sorted(t for t in V if t not in pins), dtype=np.int64),
                "ve": np.array(ve, dtype=np.int64), "vn": np.array(vn, dtype=np.int64),
                "all_e": flat(E), "all_n": flat(Nn), "nodes": tree, "pins": pins, "demand": demand}

    def _add(self, p, sign=1.0):
        d = p["demand"] * sign
        np.add.at(self.use_e.reshape(-1), p["e"], d)
        np.add.at(self.use_n.reshape(-1), p["n"], d)
        np.add.at(self.use_v.reshape(-1), p["v"], sign)
        h = 0.5 * self.via_lanes * sign
        np.add.at(self.use_e.reshape(-1), p["ve"], h)
        np.add.at(self.use_n.reshape(-1), p["vn"], h)

    # ---------------------------------------------------------------- the negotiation
    def demand_of(self, job):
        """Lanes of the default class a net's track takes: a wide supply takes two or three."""
        B = self.B
        pr, d0 = B.profiles[job.prof], B.profiles[self.prof]
        p = pr.w + max(pr.cl, B.class_cl.get(job.prof, pr.cl))
        p0 = d0.w + max(d0.cl, B.class_cl.get(self.prof, d0.cl))
        return float(max(1.0, round(p / p0, 1)))

    def overflow(self):
        oe = np.maximum(0.0, self.use_e - self.cap_e)
        on = np.maximum(0.0, self.use_n - self.cap_n)
        ov = np.maximum(0.0, self.use_v - self.cap_v)
        return oe, on, ov

    def run(self, jobs, budget_s=90.0, log=print, rounds=ROUNDS):
        t0 = time.time()
        jobs = dict(jobs)
        span = {}
        for n, j in jobs.items():
            xs = [p["pos"][0] for p in j.pads]
            ys = [p["pos"][1] for p in j.pads]
            span[n] = (max(xs) - min(xs)) + (max(ys) - min(ys))
        order = sorted(jobs, key=lambda n: span[n])
        for net in order:
            p = self._route(net, jobs[net], self.demand_of(jobs[net]))
            if p is not None:
                self.paths[net] = p
                self._add(p)
        best = None
        for rnd in range(rounds):
            oe, on, ov = self.overflow()
            total = float(oe.sum() + on.sum() + ov.sum())
            if best is None or total < best[0]:
                best = (total, {n: p for n, p in self.paths.items()}, self.use_e.copy(), self.use_n.copy(), self.use_v.copy())
            halt = getattr(getattr(self.g, "Rt", None), "_halt", None)      # the route out of time or stopped
            if total == 0 or time.time() - t0 > budget_s or (halt is not None and halt()):
                break
            self.hist_e += HIST_K * oe
            self.hist_n += HIST_K * on
            self.hist_v += HIST_K * ov
            self.pres *= PRES_GROW
            hot_e = set(np.nonzero(oe.reshape(-1))[0].tolist())
            hot_n = set(np.nonzero(on.reshape(-1))[0].tolist())
            hot_v = set(np.nonzero(ov.reshape(-1))[0].tolist())
            redo = [n for n, p in self.paths.items()
                    if hot_e.intersection(p["e"].tolist()) or hot_n.intersection(p["n"].tolist())
                    or hot_v.intersection(p["v"].tolist()) or hot_e.intersection(p["ve"].tolist())
                    or hot_n.intersection(p["vn"].tolist())]
            redo.sort(key=lambda n: span[n])
            for net in redo:
                self._add(self.paths[net], -1.0)
                p = self._route(net, jobs[net], self.demand_of(jobs[net]))
                if p is None:
                    p = self.paths[net]
                self.paths[net] = p
                self._add(p)
            log(f"  plan round {rnd + 1}: {total:.0f} tracks over the room, {len(redo)} nets moved")
        if best is not None:                               # the round with the least excess
            _, self.paths, self.use_e, self.use_n, self.use_v = best
        oe, on, ov = self.overflow()
        self.excess = float(oe.sum() + on.sum() + ov.sum())
        self.over = self._hotspots(oe, on)
        self.seconds = round(time.time() - t0, 1)
        return self

    def _hotspots(self, oe, on):
        """[{"at", "layer", "over", "nets"}]: where the plan still asks more of an edge than it holds, worst first."""
        B, nx = self.B, self.nx
        spots = []
        for kind, arr in (("e", oe), ("n", on)):
            hot = set(np.nonzero(arr.reshape(-1))[0].tolist())
            who = collections.defaultdict(list)
            for n, p in self.paths.items():
                for f in hot.intersection(p[kind].tolist()):
                    who[f].append(n)
            for l, j, i in zip(*np.nonzero(arr)):
                t = j * nx + i
                f = l * self.NT + t
                nets = sorted(who.get(f, []))
                x = B.x0 + (i + (1.0 if kind == "e" else 0.5)) * self.tile
                y = B.y0 + (j + (1.0 if kind == "n" else 0.5)) * self.tile
                spots.append({"at": [round(x, 1), round(y, 1)], "layer": B.layers[l], "over": float(arr[l, j, i]),
                              "nets": nets})
        spots = sorted(spots, key=lambda s: -s["over"])[:40]
        b = getattr(self.g, "b", None)                  # the parts round each spot: what takes the room there
        if b is not None:
            boxes = [(fp.ref, fp.bbox()) for fp in b.fp_list]
            for s in spots:
                x, y = s["at"]
                near = [(max(bx[0] - x, x - bx[2], 0) + max(bx[1] - y, y - bx[3], 0), r) for r, bx in boxes
                        if bx[0] - 1.5 <= x <= bx[2] + 1.5 and bx[1] - 1.5 <= y <= bx[3] + 1.5]
                s["parts"] = [r for _, r in sorted(near)[:5]]
        return spots

    def replan(self, conf, jobs, k=REPLAN_K):
        """The detailed router's word back: where nets still share copper ({net: [(layer, cell)]}), the tiles' edges get
        dearer on that layer for good, and those nets are planned again round them. Returns the nets with a new plan."""
        B, nx, NT = self.B, self.nx, self.NT
        hot = set()
        for cells in conf.values():
            for l, idx in cells:
                hot.add((l, self.tile_of(idx)))
        for l, t in hot:
            tj, ti = divmod(t, nx)
            self.hist_e[l, tj, ti] += k
            self.hist_n[l, tj, ti] += k
            if ti > 0:
                self.hist_e[l, tj, ti - 1] += k
            if tj > 0:
                self.hist_n[l, tj - 1, ti] += k
        moved = []
        # only the worst quarter of the colliding nets is planned again: moving them all each time churns the board
        worst = sorted(conf, key=lambda n: -len(conf[n]))[:max(4, len(conf) // 4)]
        for net in sorted(worst, key=lambda n: self.length(n)):
            if net not in self.paths or net not in jobs:
                continue
            old = self.paths[net]
            self._add(old, -1.0)
            p = self._route(net, jobs[net], self.demand_of(jobs[net]))
            if p is None:
                p = old
            self.paths[net] = p
            self._add(p)
            if p is not old and p["nodes"] != old["nodes"]:
                moved.append(net)
        self.__dict__.get("_corr", {}).clear()
        return moved

    # ---------------------------------------------------------------- corridors
    def corridor(self, net, grow=1, all_layers=False):
        """[layers, N] uint8: the cells of the net's planned tiles (and `grow` tiles round them, on the same layer), on the
        layers its plan uses there; all_layers: every layer over those tiles."""
        key = (net, grow, all_layers)
        cache = self.__dict__.setdefault("_corr", {})
        if key not in cache:
            if len(cache) > 64:
                cache.clear()
            cache[key] = self._corridor(net, grow, all_layers)
        return cache[key]

    def tiles(self, mm):
        return max(2, int(round(mm / self.tile)))

    def box(self, net, grow=1):
        """The cells (j0, j1, i0, i1) round a net's corridor, a tile more on each side for its copper's clearance; None
        when it has no plan."""
        p = self.paths.get(net)
        if p is None:
            return None
        t = np.array([t for _, t in p["nodes"]] + list(p["pins"]), dtype=np.int64)
        tj, ti = t // self.nx, t % self.nx
        g = grow + 1 + int(1.0 / self.tile)
        return ((int(tj.min()) - g) * self.k, (int(tj.max()) + g + 1) * self.k, (int(ti.min()) - g) * self.k, (int(ti.max()) + g + 1) * self.k)

    def _corridor(self, net, grow, all_layers):
        p = self.paths.get(net)
        B, k = self.B, self.k
        if p is None:
            return None
        m = np.zeros((self.nl, self.ny, self.nx), bool)
        for l, t in p["nodes"]:
            m[l, t // self.nx, t % self.nx] = True
        for t in p["pins"]:                                # round its pads: every layer (the way down to a via)
            m[:, t // self.nx, t % self.nx] = True
        if all_layers:
            m[:] = m.any(axis=0)
        for _ in range(grow):
            g2 = m.copy()
            g2[:, 1:, :] |= m[:, :-1, :]
            g2[:, :-1, :] |= m[:, 1:, :]
            g2[:, :, 1:] |= m[:, :, :-1]
            g2[:, :, :-1] |= m[:, :, 1:]
            m = g2
        cells = np.repeat(np.repeat(m, k, axis=1), k, axis=2)[:, :B.ny, :B.nx]
        return np.ascontiguousarray(cells.reshape(self.nl, B.N), dtype=np.uint8)

    def guide(self, net, grow=1):
        """[layers * N] float32 cell costs that keep a net to its plan inside its corridor: nothing on its planned tiles and
        layers, OFF_TILE a step on the tiles round them, OFF_LAYER on another layer (the detailed router changes layer
        where the vias fit, not only where the plan put them)."""
        p = self.paths.get(net)
        if p is None:
            return None
        B, k = self.B, self.k
        m = np.zeros((self.nl, self.ny, self.nx), bool)
        for l, t in p["nodes"]:
            m[l, t // self.nx, t % self.nx] = True
        near = m.copy()
        for _ in range(grow):
            g2 = near.copy()
            g2[:, 1:, :] |= near[:, :-1, :]
            g2[:, :-1, :] |= near[:, 1:, :]
            g2[:, :, 1:] |= near[:, :, :-1]
            g2[:, :, :-1] |= near[:, :, 1:]
            near = g2
        c = np.where(m, 0.0, np.where(near, OFF_TILE, OFF_LAYER)).astype(np.float32)
        for t in p["pins"]:                                # round its own pads, any layer: the way down to a via
            c[:, t // self.nx, t % self.nx] = 0.0
        cells = np.repeat(np.repeat(c, k, axis=1), k, axis=2)[:, :B.ny, :B.nx]
        return np.ascontiguousarray(cells.reshape(-1), dtype=np.float32)

    def length(self, net):
        p = self.paths.get(net)
        return len(p["nodes"]) if p else 0
