"""Benchmark the router on whole boards, as they would be routed for real.

Each board is copied to a folder of its own and its routed copper taken off (a board with a ball-grid part is broken
out again, the way a person starts it). The route then runs, its copper goes onto the board, and KiCad's DRC judges it
with the pours refilled. The scorecard:
  routed / open    nets joined, and those KiCad still finds open
  clean            every net joined and no copper error the route added (shorts, clearance, holes, dangling copper; errors
                   the bare board had before are not counted, and solder-mask bridges are reported apart)
  vias, length     the routed copper (planes' stitching left out)
  detour           each net's track length over its pads' spanning tree: median and 90th percentile
  bends_per_10mm   corners per 10 mm of track: a person's board has few
  jogs             Z-shaped sidesteps (a short run between two corners that turn opposite ways): the grid's tell
  off_direction    the share of track on a layer that runs against that layer's direction (stack-up plans only)
  seconds          the route alone

    python3 -m tw.route.bench prepare SRC... --into DIR           project folders, or bare .kicad_pcb files
    python3 -m tw.route.bench run DIR... [--engine grid|freerouting] [--budget S] [--jobs N] [--out FILE.jsonl]
                                         [--tag NAME] [--opts '{"plan": true}']   each run in DIR__NAME
"""
import sys, os, json, time, math, shutil, statistics, collections

from .. import env, geom, kicad, sexp

TEMPLATE_PRO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "fixtures", "demo", "hardware", "demo",
                            "demo.kicad_pro")
# what the route itself can get wrong (a solder-mask bridge between a board's own fine-pitch pads is the board's: its
# mask openings merge whatever the tracks do, and it is reported, not counted against "clean")
COPPER_ERRORS = {"clearance", "shorting_items", "tracks_crossing", "hole_clearance", "hole_to_hole", "copper_edge_clearance",
                 "track_dangling", "via_dangling", "annular_width", "track_width", "via_diameter", "drill_out_of_range",
                 "items_not_allowed", "connection_width", "track_angle", "track_segment_length", "isolated_copper",
                 "starved_thermal", "length_out_of_range", "skew_out_of_range", "diff_pair_gap_out_of_range"}
SKIP = {"build", ".tracewright", "sourcing", "reference", ".git", "docs", "tools", "uploads", "tw", "tw.cmd", "design",
        "__pycache__"}


# ----------------------------------------------------------------------------- preparing boards
def clear_copper(pcb):
    """Take every track, arc and via off a board file (pours and everything else stay). Returns how many went."""
    text = open(pcb, encoding="utf-8").read()
    root = sexp.parse(text, spans=True)
    gone = [n for n in root if isinstance(n, list) and n and n[0] in ("segment", "arc", "via")]
    if gone:
        with open(pcb, "w", encoding="utf-8") as f:
            f.write(sexp.splice(text, [(n, "") for n in gone]))
    return len(gone)


def _legacy_classes(text):
    """[(name, {clearance, track_width, via_diameter, via_drill}, [nets])] from a KiCad 4/5 board's net_class lists."""
    try:
        root = sexp.parse(text)
    except ValueError:
        return []
    out = []
    keys = (("clearance", "clearance"), ("trace_width", "track_width"), ("via_dia", "via_diameter"),
            ("via_drill", "via_drill"), ("diff_pair_width", "diff_pair_width"), ("diff_pair_gap", "diff_pair_gap"))
    for nc in sexp.findall(root, "net_class"):
        vals = {}
        for k, key in keys:
            v = sexp.value(nc, k)
            try:
                vals[key] = float(v)
            except (TypeError, ValueError):
                pass
        out.append((str(nc[1]), vals, [str(x[1]) for x in sexp.findall(nc, "add_net")]))
    return out


def _bare_project(pcb_src, into):
    """A project folder round a board file: the board upgraded to KiCad's current format, its own .kicad_pro (and custom
    rules) when they lie beside it, else one with the net classes the old board carried, and a tracewright.json."""
    name = os.path.splitext(os.path.basename(pcb_src))[0]
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in name)[:60]
    root = os.path.join(into, safe)
    hw = os.path.join(root, "hardware", safe)
    os.makedirs(hw, exist_ok=True)
    pcb = os.path.join(hw, safe + ".kicad_pcb")
    raw = open(pcb_src, encoding="utf-8", errors="replace").read()
    shutil.copy(pcb_src, pcb)
    kicad.pcb_upgrade(pcb)
    for f in os.listdir(hw):                     # the upgrade's view settings
        if f.endswith(".kicad_prl"):
            os.remove(os.path.join(hw, f))
    own = os.path.splitext(pcb_src)[0]
    with open(os.path.join(root, "tracewright.json"), "w") as f:
        json.dump({"schema": 1, "name": safe, "kicad_project": f"hardware/{safe}/{safe}.kicad_pro"}, f, indent=1)
    if os.path.exists(own + ".kicad_dru"):
        shutil.copy(own + ".kicad_dru", os.path.join(hw, safe + ".kicad_dru"))
    if os.path.exists(own + ".kicad_pro"):
        shutil.copy(own + ".kicad_pro", os.path.join(hw, safe + ".kicad_pro"))
        return root
    pro = json.load(open(TEMPLATE_PRO))
    pro["meta"]["filename"] = safe + ".kicad_pro"
    classes = _legacy_classes(raw)
    ns = pro.setdefault("net_settings", {})
    base = dict(next((c for c in ns.get("classes", []) if c.get("name") == "Default"), {}))
    out, assign = [], {}
    for cname, vals, nets in classes or [("Default", {}, [])]:
        c = dict(base)
        c.update(vals)
        c["name"] = cname
        out.append(c)
        for n in nets:
            if cname != "Default":
                assign[n] = cname
    if not any(c["name"] == "Default" for c in out):
        out.insert(0, dict(base, name="Default"))
    ns["classes"] = out
    ns["netclass_assignments"] = assign or None
    ns["netclass_patterns"] = []
    with open(os.path.join(hw, safe + ".kicad_pro"), "w") as f:
        json.dump(pro, f, indent=2)
    return root


def prepare(src, into):
    """Copy a project (or wrap a bare board) into `into`, take its routed copper off, and note whether it needs a
    breakout first. Returns the new project folder."""
    os.makedirs(into, exist_ok=True)
    if os.path.isfile(src) and src.endswith(".kicad_pcb"):
        root = _bare_project(src, into)
    else:
        root = os.path.join(into, os.path.basename(os.path.abspath(src).rstrip("/")))
        if os.path.exists(root):
            shutil.rmtree(root)
        shutil.copytree(src, root, ignore=lambda d, names: [n for n in names if n in SKIP or n.endswith(".lck")
                                                            or n.endswith("-backups") or n.endswith(".kicad_prl")])
        nets = [f for f in os.listdir(os.path.join(src, "build"))] if os.path.isdir(os.path.join(src, "build")) else []
        os.makedirs(os.path.join(root, "build"), exist_ok=True)
        for f in nets:                           # the netlist's net classes (the router reads them)
            if f.endswith(".net"):
                shutil.copy(os.path.join(src, "build", f), os.path.join(root, "build", f))
    p = env.Project(root)
    n = clear_copper(p.pcb)
    from ..board import Board
    from .. import escape
    b = Board.load(p.pcb)
    dense = any(escape.grid(fp) for fp in b.fp_list)
    with open(os.path.join(root, "bench.json"), "w") as f:
        json.dump({"source": os.path.abspath(src), "cleared": n, "breakout": dense}, f, indent=1)
    return root


# ----------------------------------------------------------------------------- judging
def _drc(pcb, out_json):
    """KiCad DRC with the pours refilled (the board is saved with them): (violations by type, unconnected nets)."""
    os.makedirs(os.path.dirname(out_json), exist_ok=True)
    kicad.cli("pcb", "drc", "--format", "json", "--severity-error", "--units", "mm", "--refill-zones", "--save-board",
              "-o", out_json, pcb, ok=(0, 5, 6))
    d = json.load(open(out_json))
    kinds = collections.Counter(v.get("type", "?") for v in d.get("violations", []))
    open_nets = set()
    for u in d.get("unconnected_items", []):
        for it in u.get("items", []):
            desc = it.get("description", "")
            if "[" in desc and "]" in desc:
                open_nets.add(desc[desc.index("[") + 1:desc.index("]")])
    return kinds, sorted(open_nets), len(d.get("unconnected_items", []))


def style(b, dirs=None, planes=()):
    """How the copper is drawn: bends per 10 mm, Z-jogs, off-direction share, vias, length."""
    by = collections.defaultdict(list)
    length = 0.0
    for t in b.tracks:
        if not t.net or t.net in planes:
            continue
        by[(t.net, t.layer)].append(t)
        length += t.length()
    bends = jogs = small_jogs = 0
    off = along = 0.0
    key = lambda p: (round(p[0], 3), round(p[1], 3))
    for (net, layer), ts in by.items():
        ends = collections.defaultdict(list)
        for k, t in enumerate(ts):
            ends[key(t.a)].append((k, 0))
            ends[key(t.b)].append((k, 1))
        unit = []
        for t in ts:
            dx, dy = t.b[0] - t.a[0], t.b[1] - t.a[1]
            L = math.hypot(dx, dy) or 1.0
            unit.append((dx / L, dy / L))
        turn_at = {}
        for p, inc in ends.items():
            if len(inc) != 2 or inc[0][0] == inc[1][0]:
                continue
            (k1, e1), (k2, e2) = inc
            u1 = unit[k1] if e1 == 1 else (-unit[k1][0], -unit[k1][1])        # arriving at p along k1
            u2 = unit[k2] if e2 == 0 else (-unit[k2][0], -unit[k2][1])        # leaving p along k2
            cr = u1[0] * u2[1] - u1[1] * u2[0]
            if abs(cr) > 0.02 or u1[0] * u2[0] + u1[1] * u2[1] < 0:
                bends += 1
                turn_at[p] = cr
        for k, t in enumerate(ts):               # a run between two corners that turn opposite ways: a sidestep
            ca, cb = turn_at.get(key(t.a)), turn_at.get(key(t.b))
            if ca is not None and cb is not None and ca * cb < 0:
                jogs += 1
                if t.length() < 1.0:
                    small_jogs += 1
        d = (dirs or {}).get(layer)
        if d in ("x", "y"):
            for t in ts:
                dx, dy = abs(t.b[0] - t.a[0]), abs(t.b[1] - t.a[1])
                L = math.hypot(dx, dy)
                a, o = (dx, dy) if d == "x" else (dy, dx)
                off += L if o > a + 1e-6 else (L / 2 if abs(o - a) <= 1e-6 and L else 0.0)    # a 45-degree run: half
                along += L
    vias = sum(1 for v in b.vias if v.net and v.net not in planes)
    return {"length_mm": round(length, 1), "vias": vias, "bends": bends,
            "bends_per_10mm": round(10 * bends / length, 2) if length else None,
            "jogs": jogs, "small_jogs": small_jogs,
            "off_direction": round(off / along, 3) if along else None}


def _detours(b, planes):
    from ..checks.layout_quality import _mst
    L = collections.defaultdict(float)
    for t in b.tracks:
        if t.net and t.net not in planes:
            L[t.net] += t.length()
    pads = collections.defaultdict(list)
    for fp in b.fp_list:
        for p in fp.pads:
            if p.net:
                pads[p.net].append((p.x, p.y))
    ds = []
    for net, length in L.items():
        m = _mst(pads[net])
        if m > 1.0:
            ds.append(length / m)
    ds.sort()
    return (round(statistics.median(ds), 3) if ds else None, round(ds[int(0.9 * (len(ds) - 1))], 3) if ds else None)


def run(root, engine="grid", budget=None, log=lambda *a: None, opts=None, tag=None):
    """Route one prepared board and score it, in a copy of its own (`root`__`tag`), so the prepared board stays bare.
    opts: route settings to try (tracewright.json route.* keys)."""
    from ..board import Board
    from ..route import driver
    root = os.path.abspath(root)
    meta = json.load(open(os.path.join(root, "bench.json")))
    dest = f"{root.rstrip('/')}__{tag or engine}"
    if os.path.exists(dest):
        shutil.rmtree(dest)
    shutil.copytree(root, dest)
    root = dest
    p = env.Project(root)
    if opts:
        p.cfg.setdefault("route", {}).update(opts)
        p.save_cfg()
    out = {"board": os.path.basename(root).split("__")[0], "engine": engine}
    t0 = time.time()
    if meta.get("breakout"):                     # a ball-grid part broken out first, whichever router follows
        from .. import breakout
        from ..pcb import client
        if not os.path.exists(os.path.join(p.build, "breakout.json")):
            breakout.run(p, log=log, apply_fn=lambda o: client.apply(p, o, live=False))
            out["breakout_s"] = round(time.time() - t0, 1)
    work = os.path.join(root, "build", "bench")
    before, _, _ = _drc(p.pcb, os.path.join(work, "before.json"))
    b0 = Board.load(p.pcb)
    total = len({pd.net for fp in b0.fp_list for pd in fp.pads if pd.net and not pd.net.startswith("unconnected-")
                 and sum(1 for f2 in b0.fp_list for q in f2.pads if q.net == pd.net) >= 2})
    t1 = time.time()
    try:
        res = driver.route(p, engine=engine, clear=False, apply=True, live=False, log=log,
                           minutes=budget / 60 if budget else None)   # the time limit: the app's unless given
        summ = res.get("summary", {})
    except Exception as e:                       # a board the router cannot take: scored as nothing routed
        summ = {"error": f"{type(e).__name__}: {e}"}
    out["seconds"] = round(time.time() - t1, 1)
    after, open_nets, n_unconn = _drc(p.pcb, os.path.join(work, "after.json"))
    new = {k: v - before.get(k, 0) for k, v in after.items() if v > before.get(k, 0) and k != "unconnected_items"}
    copper = {k: v for k, v in new.items() if k in COPPER_ERRORS}
    b = Board.load(p.pcb)
    from ..route.driver import plane_nets, stackup_dirs
    from .. import stackup
    planes = set(plane_nets(b))
    plan = stackup.get(p.cfg)
    out.update(nets=total, open=len(open_nets), routed=total - len(open_nets), unconnected_items=n_unconn,
               new_errors=sum(new.values()), new_error_kinds=new, copper_errors=sum(copper.values()),
               clean=not open_nets and not copper)
    out.update(style(b, stackup_dirs(plan) if plan and len(b.copper) == plan.get("layers") else None, planes))
    out["detour_median"], out["detour_p90"] = _detours(b, planes)
    if summ.get("error"):
        out["error"] = summ["error"]
    out["open_nets"] = open_nets[:40]
    return out


# ----------------------------------------------------------------------------- command line
def _one(args):
    root, engine, budget, opts, tag = args
    try:
        return run(root, engine, budget, opts=opts, tag=tag)
    except Exception as e:
        import traceback
        return {"board": os.path.basename(root), "engine": engine, "error": f"{type(e).__name__}: {e}",
                "trace": traceback.format_exc()[-800:]}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in ("prepare", "run"):
        print(__doc__)
        return 2

    def opt(name, default=None):
        if name in argv:
            i = argv.index(name)
            v = argv[i + 1]
            del argv[i:i + 2]
            return v
        return default
    cmd = argv.pop(0)
    if cmd == "prepare":
        into = opt("--into") or "bench"
        for src in argv:
            try:
                print(prepare(src, into), flush=True)
            except Exception as e:
                print(f"skipped {src}: {type(e).__name__}: {e}", flush=True)
        return 0
    engine = opt("--engine", "grid")
    budget = float(opt("--budget", "0") or 0) or None
    jobs = int(opt("--jobs", "1"))
    outf = opt("--out")
    opts = json.loads(opt("--opts", "null") or "null")
    tag = opt("--tag")
    roots = [d for d in argv if os.path.exists(os.path.join(d, "bench.json")) and "__" not in os.path.basename(d.rstrip("/"))]
    rows = []
    work = [(r, engine, budget, opts, tag) for r in roots]
    if jobs > 1:
        from concurrent.futures import ProcessPoolExecutor, as_completed
        with ProcessPoolExecutor(jobs) as ex:
            futs = [ex.submit(_one, w) for w in work]
            for f in as_completed(futs):                # each as it finishes (a slow board does not hold the rest back)
                m = f.result()
                rows.append(m)
                print(json.dumps(m), flush=True)
                if outf:
                    with open(outf, "a") as f:
                        f.write(json.dumps(m) + "\n")
    else:
        for w in work:
            m = _one(w)
            rows.append(m)
            print(json.dumps(m), flush=True)
            if outf:
                with open(outf, "a") as f:
                    f.write(json.dumps(m) + "\n")
    return rows


if __name__ == "__main__":
    main()
