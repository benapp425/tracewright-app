"""Several ways to route the same board, side by side, the way a team compares layouts before choosing one.

Each candidate routes a copy of the board (.tracewright/candidates/<id>/) with a different strategy -- the route plan, few
vias, the dense preset, Freerouting -- and is judged the same way: nets left open, KiCad's DRC errors the route added,
vias, length, corners, the time it took; a picture of its copper is kept beside it. Taking one copies its board over the
project's (the caller checkpoints first, so it can be undone).

    run(project, ids=None, budget=None, on_progress=None)   -> [{id, label, ...metrics}]   (also index.json)
    load(project)                                            -> the last run's list
    take(project, id)                                        -> the candidate's board file is the project's now
"""
import json, os, shutil, time

VARIANTS = [
    {"id": "planned", "label": "Planned", "why": "Every net's channel planned first, then drawn in it",
     "route": {"plan": True, "preset": "balanced"}},
    {"id": "few_vias", "label": "Few vias", "why": "Stays on a layer and turns less, at some length",
     "route": {"plan": "auto", "preset": "clean"}},
    {"id": "dense", "label": "Dense", "why": "Cheap vias, for crowded boards and fan-outs",
     "route": {"plan": "auto", "preset": "dense"}},
    {"id": "direct", "label": "Unplanned", "why": "Each net drawn as it comes, nothing planned first: quick on open boards",
     "route": {"plan": False, "preset": "balanced"}},
    {"id": "planned_clean", "label": "Planned, few vias", "why": "Channels planned first, then drawn staying on a layer",
     "route": {"plan": True, "preset": "clean"}},
    {"id": "planned_dense", "label": "Planned, dense", "why": "Channels planned first, then drawn with cheap vias",
     "route": {"plan": True, "preset": "dense"}},
    {"id": "freerouting", "label": "Freerouting", "why": "The open-source autorouter, as it routes", "engine": "freerouting"},
]


def _dir(project):
    return os.path.join(project.root, ".tracewright", "candidates")


def load(project):
    try:
        with open(os.path.join(_dir(project), "index.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"candidates": []}


def _save(project, d):
    os.makedirs(_dir(project), exist_ok=True)
    with open(os.path.join(_dir(project), "index.json"), "w") as f:
        json.dump(d, f, indent=1)


def _copy(project, dest):
    """The project's board, its KiCad project, the netlist and the breakout's ports, in a folder of their own."""
    if os.path.exists(dest):
        shutil.rmtree(dest)
    os.makedirs(dest)
    rel = os.path.relpath(project.hw, project.root)
    shutil.copytree(project.hw, os.path.join(dest, rel),
                    ignore=lambda d, n: [x for x in n if x.endswith(("-backups", ".lck", ".kicad_prl")) or x.startswith("~")])
    shutil.copy(os.path.join(project.root, "tracewright.json"), os.path.join(dest, "tracewright.json"))
    os.makedirs(os.path.join(dest, "build"), exist_ok=True)
    for f in os.listdir(project.build) if os.path.isdir(project.build) else []:
        if f.endswith(".net") or f == "breakout.json":
            shutil.copy(os.path.join(project.build, f), os.path.join(dest, "build", f))
    from .. import env
    return env.Project(dest)


def _picture(p, out):
    """The routed copper, every layer over the board, as an SVG."""
    from .. import kicad
    from ..board import Board
    b = Board.load(p.pcb)
    try:
        kicad.pcb_svg(p.pcb, out, list(b.copper) + ["Edge.Cuts"], mode_single=True)
        return os.path.exists(out)
    except Exception:
        return False


def _one_in_process(root, v, budget):
    """_one in a process of its own (the route is Python and numpy: threads would wait on each other)."""
    from .. import env
    return _one(env.Project(root), v, budget, lambda m: None)


def _one(project, v, budget, log):
    from . import driver, bench
    from ..board import Board
    from .driver import plane_nets
    dest = os.path.join(_dir(project), v["id"])
    p = _copy(project, dest)
    if v.get("route"):
        p.cfg.setdefault("route", {}).update(v["route"])
        p.save_cfg()
    t0 = time.time()
    out = {"id": v["id"], "label": v["label"], "why": v["why"]}
    try:
        res = driver.route(p, engine=v.get("engine", "grid"), apply=True, live=False, log=lambda m: None,
                           minutes=budget / 60 if budget else None)
        s = res.get("summary", {})
        if s.get("error") or s.get("ok") is False:
            out["error"] = s.get("error") or "the router stopped"
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"[:300]
    out["seconds"] = round(time.time() - t0, 1)
    try:
        kinds, open_nets, _ = bench._drc(p.pcb, os.path.join(p.build, "candidate-drc.json"))
        b = Board.load(p.pcb)
        st = bench.style(b, None, set(plane_nets(b)))
        out.update(open=len(open_nets), open_nets=open_nets[:20], copper_errors=sum(n for k, n in kinds.items() if k in bench.COPPER_ERRORS),
                   vias=st["vias"], length_mm=st["length_mm"], bends_per_10mm=st["bends_per_10mm"], jogs=st["jogs"])
        out["picture"] = _picture(p, os.path.join(dest, "copper.svg"))
    except Exception as e:
        out.setdefault("error", f"judging it: {type(e).__name__}: {e}"[:300])
    log(f"{v['label']}: " + (out.get("error") or f"{out.get('open')} open, {out.get('vias')} vias, {out.get('length_mm')} mm"))
    return out


def run(project, ids=None, budget=600.0, on_progress=None, log=print, jobs=None):
    """Route the board each way (in parallel, each in a process of its own: by default as many at once as the computer
    has cores to spare, two kept for the app and the user) and keep the results; the project's own board is untouched."""
    from concurrent.futures import ProcessPoolExecutor, as_completed
    vs = [v for v in VARIANTS if not ids or v["id"] in ids]
    if jobs is None:
        jobs = max(2, min(len(vs), (os.cpu_count() or 4) - 2))
    if any(v.get("engine") == "freerouting" for v in vs):
        from . import freerouting
        if not (freerouting.find_jar() and freerouting.java()[0]):
            vs = [v for v in vs if v.get("engine") != "freerouting"]
    d = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "board_mtime": os.path.getmtime(project.pcb), "candidates": [],
         "running": [v["id"] for v in vs]}
    _save(project, d)
    with ProcessPoolExecutor(max_workers=max(1, jobs)) as ex:
        futs = {ex.submit(_one_in_process, project.root, v, budget): v for v in vs}
        for f in as_completed(futs):
            try:
                r = f.result()
            except Exception as e:
                v = futs[f]
                r = {"id": v["id"], "label": v["label"], "why": v["why"], "error": f"{type(e).__name__}: {e}"[:300]}
            log(f"{r['label']}: " + (r.get("error") or f"{r.get('open')} open, {r.get('vias')} vias, {r.get('length_mm')} mm"))
            d["candidates"].append(r)
            d["running"] = [x for x in d["running"] if x != r["id"]]
            _save(project, d)
            if on_progress:
                on_progress(r)
    order = {v["id"]: i for i, v in enumerate(VARIANTS)}
    d["candidates"].sort(key=lambda c: order.get(c["id"], 99))
    d["running"] = []
    _save(project, d)
    return d["candidates"]


def take(project, cid):
    """Make a candidate's routed board the project's (the caller has checkpointed). Returns the candidate."""
    d = load(project)
    c = next((x for x in d.get("candidates", []) if x["id"] == cid), None)
    if c is None:
        raise KeyError(cid)
    if d.get("board_mtime") and abs(os.path.getmtime(project.pcb) - d["board_mtime"]) > 1:
        raise ValueError("the board changed after these routes were made: try the ways again")
    src = os.path.join(_dir(project), cid, os.path.relpath(project.pcb, project.root))
    shutil.copy(src, project.pcb)
    return c
