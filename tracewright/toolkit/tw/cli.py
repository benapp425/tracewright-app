#!/usr/bin/env python3
"""Tracewright toolkit command line. In a project folder: ./tw <command> (or python3 tools/tw/cli.py).

  status                     what the project contains, board summary, last check verdict
  check [ids...]             run the design checks (build/checks.json, checks_report.md, readiness.md)
        --list  --refresh  --offline  --json
  selftest                   plant a fault for every check and make sure it is caught
  erc | drc                  KiCad's checks alone (JSON in build/)
  netlist                    export build/<name>.net
  svg                        plot the schematic sheets to build/sch_svg/
  render [--sheet S] [--board] [--region x0,y0,x1,y1] [-o out.png]
                             PNG of a schematic sheet or the board, for a quick look
  outputs [--no-renders]     fab + docs outputs and the release zip
  parts search TEXT... | parts code C123...     JLC / LCSC lookups (cached in sourcing/cache)
  cpl [--write]              CPL against JLC's footprints; --write stores the corrections
  api [MODULE] [NAME]        the toolkit's own calls with their arguments: api sch (drawing schematics), api board,
                             api route.driver; with a name, its whole description (api sch decouple)
  sync                       update the board from the schematic (keeps placement and routing)
  place FILE.json            apply a placement [{ref, x, y, rot, side}] to the board
  route [--nets N...] [--engine grid|freerouting] [--clear]
  fill                       refill copper zones
  silk [--dry-run]           move silk reference designators off pads, other silk and the edge
  pcb OPS.json               apply a list of board operations (see tw/pcb/ops.py)
  style [flat|hierarchical] [--dry-run]
                             how the sheets are joined; redraw them the other way (sheet pins and
                             hierarchical labels, or global labels), checked against KiCad's netlist
"""
import os, sys, json, argparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from tw import env, kicad, __version__            # noqa: E402


def cmd_status(a):
    p = env.project()
    k = env.kicad()
    print(f"project   {p.name}  ({p.root})")
    print(f"kicad     {k['version'] or 'not found'}  cli={k['cli']}")
    print(f"schematic {os.path.relpath(p.sch, p.root) if p.has_sch() else '-'}")
    print(f"board     {os.path.relpath(p.pcb, p.root) if p.has_pcb() else '-'}")
    if p.has_pcb():
        from tw.board import Board
        s = Board.load(p.pcb).summary()
        print("          " + ", ".join(f"{k}={v}" for k, v in s.items() if k != "layers"))
    f = os.path.join(p.build, "checks.json")
    if os.path.exists(f):
        from tw.checks.runner import verdict
        with open(f) as fh:
            res = json.load(fh)
        print(f"checks    {verdict(res)} ({res['counts']['error']} errors, {res['counts']['warning']} warnings) at {res['generated']}")


def cmd_api(a):
    """What a script can call: signatures and the first line of each description, read from the code itself."""
    import importlib, inspect, pkgutil, re
    import tw
    if not a.module:
        print("modules (./tw api MODULE for its calls):")
        for m in pkgutil.iter_modules(tw.__path__):
            if m.name in ("cli", "examples", "sim_worker"):
                continue
            try:
                doc = (inspect.getdoc(importlib.import_module("tw." + m.name)) or "").split("\n\n")[0]
            except Exception:
                doc = ""
            doc = " ".join(doc.split())
            print(f"  {m.name:14} {doc[:150]}")
        return 0
    name = a.module.replace("tw.", "", 1)
    mods = ["sch.auto", "sch.builder", "sch.kisch", "sch"] if name in ("sch", "schematic-script") else [name]

    def lines(label, o, full):
        try:
            sig = re.sub(r"\bself,? ?", "", str(inspect.signature(o)), count=1)
        except (TypeError, ValueError):
            sig = "(...)"
        doc = inspect.getdoc(o) or ""
        if not full:
            doc = re.sub(r"\s+", " ", doc.split("\n\n")[0])
            if len(doc) > 260:                                 # as many whole sentences as fit
                cut = max(doc.rfind(x, 60, 260) for x in (". ", "; ", ": "))
                doc = doc[:cut + 1] if cut > 0 else doc[:257] + "..."
        print(f"{label}{sig}" + ("\n    " + doc.replace("\n", "\n    ") if doc else ""))

    found = 0
    for m in mods:
        try:
            mod = importlib.import_module("tw." + m)
        except ImportError as e:
            print(f"no module {m}: {e}", file=sys.stderr)
            return 1
        if not a.name and len(mods) > 1:
            print(f"\n# tw.{m}")
        for n, o in vars(mod).items():
            own = getattr(o, "__module__", None) == mod.__name__
            if n.startswith("_") or not own or not (inspect.isfunction(o) or inspect.isclass(o)):
                continue
            meths = [(k, f) for k, f in vars(o).items() if inspect.isfunction(f) and not k.startswith("_")] if inspect.isclass(o) else []
            if a.name:
                hits = ([(n, o)] if n == a.name else []) + [(f"{n}.{k}", f) for k, f in meths if k == a.name]
                for label, f in hits:
                    lines(label, f, True)
                    found += 1
                continue
            if inspect.isfunction(o) and not o.__doc__:
                continue                                       # a helper: nothing to say about it
            lines(("class " if inspect.isclass(o) else "") + n, o, False)
            for k, f in meths:
                if f.__doc__:
                    lines(f"  .{k}", f, False)
            found += 1
    if not found:
        print(f"nothing called {a.name} in {', '.join(mods)}" if a.name else f"no described calls in {name}", file=sys.stderr)
        return 1


def cmd_check(a):
    from tw.checks import load_all, REGISTRY
    from tw.checks.runner import run_all, summary_text, load_project_checks
    p = env.project()
    if a.list:
        load_all()
        load_project_checks(p.root)
        for c in REGISTRY:
            print(f"{c.id:<24} {c.group:<14} {c.title}")
        return 0
    prog = None
    if not a.json:
        def prog(c, r):
            if r["status"] == "running":
                return
            extra = f"  ({r.get('reason')})" if r["status"] == "skipped" and r.get("reason") else \
                (f"  {r['scope']}" if r.get("scope") else "")
            print(f"  {'n/a' if r.get('na') else r['status']:<7} {c.id:<24} {len(r['findings']):>3}  "
                  f"{r.get('seconds', 0):5.1f}s{extra}", flush=True)
    res = run_all(p, only=a.ids or None, refresh=a.refresh, offline=a.offline or None, progress=prog)
    if a.json:
        print(json.dumps(res))
    else:
        print(summary_text(res))
    return 1 if res["counts"]["error"] or any(c["status"] == "error" for c in res["checks"]) else 0


def cmd_selftest(a):
    from tw.checks import selftest
    return selftest.main(verbose=a.verbose, only=a.ids or None)


def cmd_erc(a):
    p = env.project()
    d = kicad.erc(p.sch, os.path.join(p.build, "erc.json"))
    n = sum(len(s.get("violations", [])) for s in d.get("sheets", []))
    print(f"ERC: {n} violations -> build/erc.json")
    return 1 if n else 0


def cmd_drc(a):
    p = env.project()
    d = kicad.drc(p.pcb, os.path.join(p.build, "drc.json"), parity=p.has_sch())
    print(f"DRC: {len(d.get('violations', []))} violations, {len(d.get('unconnected_items', []))} unrouted, "
          f"{len(d.get('schematic_parity', []))} parity -> build/drc.json")
    return 1 if d.get("violations") or d.get("unconnected_items") else 0


def cmd_netlist(a):
    p = env.project()
    print(kicad.netlist(p.sch, os.path.join(p.build, f"{p.stem}.net")))


def cmd_schematic(a):
    """Run design/schematic.py in the foreground: each sheet as it is laid out, then finish's steps, and one last line
    that says it is done (or failed). Under a minute even for a big BGA; no need to run it in the background."""
    import subprocess, time
    p = env.project()
    script = os.path.join(p.root, "design", "schematic.py")
    if not os.path.exists(script):
        print("no design/schematic.py: write the schematic script first (skill: schematic-capture)")
        return 1
    t0 = time.time()
    limit = float(os.environ.get("TW_SCHEMATIC_MINUTES") or 10) * 60
    try:
        r = subprocess.run([sys.executable, "-u", script], cwd=p.root, env=dict(os.environ, PYTHONUNBUFFERED="1"), timeout=limit)
    except subprocess.TimeoutExpired:                   # the script is stopped: a schematic never takes this long
        print(f"Schematic failed: design/schematic.py did not finish in {limit / 60:.0f} min and was stopped. The last "
              "sheet it printed above is where it stuck: split that sheet's groups, or look for a loop in the script.")
        return 1
    took = time.time() - t0
    rep = os.path.join(p.build, "schematic-report.json")
    if r.returncode == 0:
        print(f"Schematic done in {took:.0f} s (the script ended; report: build/schematic-report.json)"
              if os.path.exists(rep) and os.path.getmtime(rep) >= t0 else
              f"Schematic done in {took:.0f} s (the script ended; it did not call finish(), so nothing was checked)")
        return 0
    print(f"Schematic failed in {took:.0f} s: design/schematic.py exited with {r.returncode} (the error is above)")
    return r.returncode or 1


def cmd_svg(a):
    p = env.project()
    files = kicad.sch_svg(p.sch, os.path.join(p.build, "sch_svg"), drawing_sheet=False, theme="_builtin_default")
    for f in files:
        print(os.path.relpath(f, p.root))


def cmd_render(a):
    from tw import render
    p = env.project()
    region = tuple(float(v) for v in a.region.split(",")) if a.region else None
    if a.board or not a.sheet and p.has_pcb() and not p.has_sch():
        out = render.board_png(p, a.output or p.out("render", "board.png"), region=region, layers=a.layers,
                               px_per_mm=a.scale or None)
    else:
        out = render.sheet_png(p, a.sheet or "/", a.output or p.out("render", "sheet.png"), region=region,
                               px_per_mm=a.scale or None)
    print(out)


def cmd_outputs(a):
    from tw.outputs import Outputs
    Outputs().all(renders=not a.no_renders)


def cmd_parts(a):
    from tw.jlc import Parts
    p = env.project()
    parts = Parts(p.root)
    if a.mode == "search":
        for t in a.terms:
            r = parts.search(t, max(a.n, 10), a.refresh)
            print(f"## JLC search '{t}'  (queried {r['_utc']})")
            for it in r["items"][:a.n]:
                print(f"{it.get('lcsc') or '':>10}  {str(it.get('mpn'))[:28]:28}  {str(it.get('brand'))[:16]:16}  "
                      f"{str(it.get('package'))[:14]:14}  jlc={it.get('jlc_stock')!s:>7}  {str(it.get('lib')):8}  "
                      f"${it.get('price_1')!s:7}  {(it.get('describe') or '')[:60]}")
    else:
        for t in a.terms:
            r = parts.detail(t, a.refresh)
            print(f"{r['lcsc']}  {r['mpn']}  {r['brand']}  {r['package']}  lcsc_stock={r['lcsc_stock']}  ${r['price_1']}  "
                  f"(queried {r['_utc']})")
            for k, v in list((r.get("params") or {}).items())[:12]:
                print(f"      {k}: {v}")


def cmd_cpl(a):
    from tw.outputs import Outputs
    from tw.jlc import Parts, fit_placements, write_corrections
    from tw.board import Board
    p = env.project()
    o = Outputs(p)
    parts = o.parts(o.netlist())
    rows, _ = o.cpl_rows(parts, corrections=not a.write)
    b = Board.load(p.pcb)
    res, fitted, _ = fit_placements(Parts(p.root), b, {r["Designator"]: r for r in rows},
                                    {x["ref"]: x["lcsc"] for x in parts}, p.setting("fab.cpl_pad_map", {}), a.refresh)
    bad = [r for r in res if r[-1] != "ok"]
    for r in bad:
        print("  " + " | ".join(r))
    print(f"{len(res) - len(bad)} of {len(res)} placements agree with JLC's footprints")
    if a.write:
        out = write_corrections(fitted, b, p.path("sourcing", "jlc-placement.json"))
        print(f"corrections for {len(out)} LCSC codes -> sourcing/jlc-placement.json (re-run ./tw outputs, then ./tw cpl)")
    return 1 if bad and not a.write else 0


def cmd_pcb(a):
    from tw.pcb import client
    with open(a.file) as f:
        ops = json.load(f)
    res = client.apply(env.project(), ops if isinstance(ops, list) else ops.get("ops", []))
    print(json.dumps(res, indent=1))


def cmd_place(a):
    from tw.pcb import client
    with open(a.file) as f:
        moves = json.load(f)
    res = client.apply(env.project(), [dict(op="move", **m) for m in moves])
    print(json.dumps(res, indent=1))


def cmd_arrange(a):
    """The placement solver (tw/place.py): main chips where their connections pull them, support parts at their pins,
    nothing overlapping. Without --apply it prints the moves; with it they go onto the board."""
    from tw import place
    argv = (["--apply"] if a.apply else []) + (["--refs", ",".join(a.refs)] if a.refs else []) + \
           (["--scramble"] if a.scramble else [])
    return place.main(argv)


def cmd_sync(a):
    from tw.pcb import client
    res = client.sync(env.project())
    print(json.dumps(res, indent=1))


def cmd_fill(a):
    from tw.pcb import client
    print(json.dumps(client.apply(env.project(), [{"op": "fill"}]), indent=1))


def cmd_silk(a):
    from tw.pcb import client
    from tw.board import Board
    from tw import silk
    p = env.project()
    ops, rep = silk.tidy(Board.load(p.pcb))
    print(f"references: {len(rep['kept'])} clear, {len(rep['moved'])} moved, {len(rep['stuck'])} with no clear spot"
          + (f" ({', '.join(rep['stuck'])})" if rep["stuck"] else ""))
    if ops and not a.dry_run:
        r = client.apply(p, ops)
        print("applied" if r.get("ok") else f"failed: {r}")


def cmd_route(a):
    from tw.route import driver
    res = driver.route(env.project(), nets=a.nets or None, engine=a.engine, clear=a.clear, apply=not a.dry_run)
    print(json.dumps(res.get("summary", res), indent=1))


def cmd_style(a):
    from tw.sch import style
    p = env.project()
    if not p.has_sch():
        print("no schematic yet")
        return 1
    want = (p.cfg.get("schematic") or {}).get("style")
    if not a.style:
        d = style.detect(p.sch)
        print(f"style     {d['style']}" + (f"  (project setting: {want})" if want else ""))
        print(f"sheets    {d['sheets']}: {d['sheet_pins']} sheet pins, {d['hierarchical_labels']} hierarchical labels, "
              f"{d['global_labels']} global labels")
        if d["crossing"]:
            print("across sheets by global label: " + ", ".join(d["crossing"][:16]) + (" ..." if len(d["crossing"]) > 16 else ""))
        if d["reused"]:
            print("sheets used more than once: " + ", ".join(d["reused"]))
        return 0
    r = style.convert(p.sch, a.style, write=not a.dry_run)
    print(r["message"])
    rep = r.get("report") or {}
    for k, v in rep.items():
        if v and k not in ("stale_notes",):
            print(f"  {k.replace('_', ' ')}: {v if not isinstance(v, (list, dict)) else json.dumps(v)[:300]}")
    for n in rep.get("stale_notes") or []:
        print(f"  note that may be out of date: {n}")
    if r["ok"] and not a.dry_run:
        p.cfg.setdefault("schematic", {})["style"] = a.style
        p.save_cfg()
        if r["changed"]:
            kicad.netlist(p.sch, os.path.join(p.build, f"{p.stem}.net"))
    return 0 if r["ok"] else 1


def cmd_firmware(a):
    """A firmware starter from the schematic: firmware/pins.h, PINS.md and a bring-up sketch."""
    from tw import firmware
    from tw.checks.context import Context
    p = env.project()
    if not p.has_sch():
        print("no schematic yet")
        return 1
    out = firmware.write(p, Context(p, offline=True).netlist, p.name)
    if not out:
        print("no microcontroller in the schematic (a part with port-named pins, or a known family)")
        return 1
    print("wrote " + ", ".join(out))
    return 0


def cmd_floorplan(a):
    """The guided start's floorplan: print it in board coordinates, or put it on the board."""
    from tw import floorplan
    from tw.board import Board
    p = env.project()
    fp = floorplan.load(p)
    if not fp:
        print("no floorplan (it comes from a guided start's canvas)")
        return 1
    b = Board.load(p.pcb) if p.has_pcb() else None
    origin = floorplan.origin_for(b)
    if a.action == "show":
        print("\n".join(floorplan.describe(fp, origin)))
        return 0
    if b is None:
        print("no board yet: sync the board from the schematic first")
        return 1
    ops = floorplan.ops(fp, b, origin, outline=True if a.outline else None)
    from tw.pcb import client
    res = client.apply(p, ops)
    moved = [o["ref"] for o in ops if o["op"] == "move"]
    print(("applied: " if res.get("ok") else "FAILED: ") + ", ".join(
        [x for x in ("outline" if any(o["op"] == "outline" for o in ops) else "", "areas on Dwgs.User" if any(o["op"] == "floorplan" for o in ops) else "",
                     f"moved {', '.join(moved)}" if moved else "") if x]) + f" ({res.get('via')})")
    if not res.get("ok"):
        print(json.dumps(res.get("results"), indent=1))
        return 1
    print("Turn each connector so its opening faces off its edge; place the rest of each block inside its area.")
    return 0


def cmd_design(a):
    """The design in one read: every part and net, compact (tw/design.py)."""
    from tw import design
    print(design.text(env.project(), ref=a.ref, net=a.net))
    return 0


def cmd_sim(a):
    """Run a SPICE netlist with KiCad's ngspice and print each probe's summary. A run kept in docs/sim (by Claude's
    simulate tool) is run again in place, with its probes and pass criterion unless others are given."""
    import json as _json
    from tw import sim
    text = open(a.netlist, encoding="utf-8").read()
    folder, base = os.path.split(os.path.abspath(a.netlist))
    name, ext = os.path.splitext(base)
    kept = os.path.join(folder, name + ".json")
    if ext == ".cir" and os.path.exists(kept):
        old = _json.load(open(kept))
        info = sim.simulate(folder, name, text, a.probes or old.get("probes") or [], old.get("title") or name,
                            old.get("criteria"), old.get("requirement") or "")
        if info.get("error"):
            print("FAILED: " + info["error"])
            print("\n".join(info.get("log") or []))
            return 1
        print("\n".join(info["lines"]))
        print(f"updated {name}.csv, .svg and .json beside it")
        return 0 if info.get("status") != "fail" else 1
    res = sim.run(text, probes=a.probes or None)
    if not res.get("ok"):
        print("FAILED: " + (res.get("error") or "ngspice"))
        print("\n".join(res.get("log", [])[-12:]))
        return 1
    print("\n".join(sim.report(res, a.probes or [n for n in res["vectors"] if n != res.get("scale")][:8])))
    return 0


def cmd_stackup(a):
    """The stack-up: show the plan (or a starting point for N layers), or put the saved plan on the board."""
    from tw import stackup, constraints
    from tw.board import Board
    p = env.project()
    plan = stackup.get(p.cfg)
    b = Board.load(p.pcb) if p.has_pcb() else None
    limit = (constraints.get(p.cfg) or {}).get("layers")
    if a.action == "show":
        if b is not None:
            kinds = {n: t for _, n, t, _ in b.layers}
            print("board: " + ", ".join(f"{l} ({kinds.get(l, '?')})" for l in b.copper) + f", {b.thickness:g} mm")
        print("agreed limit: " + (f"{limit} copper layers" if limit else "none"))
        if plan:
            print(stackup.describe(plan))
        else:
            n = a.layers or limit or 4
            print(f"no plan; a starting point for {n} layers:")
            nets = {}
            for pd in (b.pads() if b is not None else []):
                if pd.net:
                    nets[pd.net] = nets.get(pd.net, 0) + 1
            print(stackup.describe(stackup.default_plan(n, nets)))
        return 0
    if not plan:
        print("no plan in tracewright.json (Claude's stackup tool makes one)")
        return 1
    if b is None:
        print("no board yet: sync the board from the schematic first")
        return 1
    plan, probs = stackup.validate(plan, list(b.nets), limit)
    errs = [t for s_, t in probs if s_ == "error"]
    if errs:
        print("the plan does not hold: " + "; ".join(errs))
        return 1
    res = stackup.apply(p, plan)
    print(("applied: " if res.get("ok") else "FAILED: ") + "; ".join(res.get("did", []) + ([res["error"]] if res.get("error") else [])))
    return 0 if res.get("ok") else 1


def cmd_escape(a):
    """The dense parts' escape plans (tracks between balls, vias, rings per layer, layers needed, HDI)."""
    from tw import escape, hdi
    p = env.project()
    print(hdi.describe(p.cfg))
    plans = escape.plan(p, refs=[a.ref] if a.ref else None)
    for pl in plans:
        print("\n".join(pl["lines"]))
    if not plans:
        print("no ball-grid or fine-pitch parts on the board")
    return 0


def cmd_routability(a):
    from tw import routability
    r = routability.estimate(env.project(), deep=True)
    print({"fine": "Routable", "tight": "Tight", "impossible": "Not routable as it is", "unknown": "Unknown"}[r["verdict"]] + ":")
    for l in r["lines"]:
        print("  " + l)
    for f in r["fixes"]:
        print("  fix: " + f)


def cmd_pins(a):
    from tw import pinplan
    p = env.project()
    plan = pinplan.propose(p, log=lambda m: None)
    for l in plan["lines"]:
        print(l)
    if not plan["moves"]:
        return
    if a.apply:
        r = pinplan.apply(p, plan)
        if r.get("error"):
            print("error: " + r["error"], file=sys.stderr)
            return 1
        print(f"Pin plan applied: {r['moves']} moves in design/pin-plan.json and docs/pin-plan.md; " + r.get("schematic", "")
              + ("; board updated" if r.get("board") else ""))
    else:
        for m in plan["moves"][:40]:
            print(f"  {m['net'].rsplit('/', 1)[-1]}: {m['ref']} pin {m['from']} -> {m['to']}")
        print("(a proposal: ./tw pins --apply draws the schematic with it and updates the board)")


def cmd_pinout(a):
    from tw import pinout
    p = env.project()
    path = pinout.write(p)
    print(f"{os.path.relpath(path, p.root)}: {len(pinout.table(p))} connectors")


def cmd_tune(a):
    from tw.route import tune
    r = tune.tune(env.project(), apply=not a.dry_run)
    for t in r["tuned"]:
        print(f"  {t['net'].rsplit('/', 1)[-1]}: +{t['added_mm']} mm ({t['why']})")
    for t in r["left"]:
        print(f"  not tuned: {t['net'].rsplit('/', 1)[-1]}: {t['why']}")
    print(f"Tuning done: {len(r['tuned'])} tuned, {len(r['left'])} left")


def cmd_breakout(a):
    from tw import breakout
    p = env.project()
    if a.make_room:
        mr = breakout.make_room(p, refs=a.refs or None, apply=not a.dry_run, log=lambda m: None)
        for x in mr["parts"]:
            print(f"  {x['ref']}: {x['with_a_spot_after']} of {x['balls_needing_vias']} balls with a via spot "
                  f"(was {x['with_a_spot_before']}), {len(mr['moves'])} parts under it moved")
        p = env.project()
    rep = breakout.run(p, refs=a.refs or None, apply=not a.dry_run)
    for r in rep["parts"]:
        if r.get("left"):
            print(f"  {r['ref']}: not broken out: " + ", ".join(f"{x['pad']} {x['net'].rsplit('/', 1)[-1]} ({x['why']})"
                                                           for x in r["left"][:20]) + (" ..." if len(r["left"]) > 20 else ""))
    if rep.get("error"):
        print("the board was not changed: " + rep["error"])
    print(f"Breakout done: {rep['tracks']} tracks, {rep['vias']} vias" + ("" if not a.dry_run else " (dry run: nothing written)")
          + "; ./tw route takes the nets up at their ports")


def cmd_space(a):
    """Where tracks fit: the crowded regions (connections against the room), or at one point what keeps a track out."""
    from tw import space
    p = env.project()
    if a.x is not None and a.y is not None:
        print(space.why(p, a.x, a.y, a.layer, a.net)["text"])
        return 0
    c = space.congestion(p, a.net_class or "Default")
    print(f"{c['links']} connections to route; {c['track']}/{c['clearance']} mm {c['class']} tracks; {c['cell']} mm blocks")
    for hot in c["hot"]:
        print(f"  crowded at ({hot['box'][0]:.1f}, {hot['box'][1]:.1f})-({hot['box'][2]:.1f}, {hot['box'][3]:.1f}): {hot['text']}")
    if c["links"] and not c["hot"]:
        print("  nowhere asked for more tracks than fit")
    return 0


def cmd_nets(a):
    """The net model: list it, declare a net's facts, or size net classes from them."""
    from tw import netmodel
    p = env.project()
    if a.action == "set":
        if not a.args:
            print("usage: ./tw nets set NET kind=power voltage=3.3 current=0.5 [pair=... impedance=... class=... note=...]")
            return 1
        net, fields = a.args[0], {}
        for kv in a.args[1:]:
            if "=" not in kv:
                print(f"not a field=value: {kv}")
                return 1
            k, v = kv.split("=", 1)
            fields[k.strip()] = v.strip()
        try:
            rec = netmodel.declare(p, net, **fields)
        except ValueError as e:
            print(f"error: {e}")
            return 1
        print(f"{net}: {json.dumps(rec) if rec else '(no declarations)'}")
        return 0
    m = netmodel.for_project(p)
    if a.action == "classes":
        from tw.board import Board
        board = Board.load(p.pcb) if p.has_pcb() else None
        from tw.pro import ProjectSettings
        classes, assign = netmodel.suggest_classes(m, board, pro=ProjectSettings.load(p.pro) if p.pro else None)
        if not classes and not assign:
            print("no net needs its own class: declare currents (supplies) or impedances (pairs, RF) first")
            return 0
        for name, spec in classes.items():
            nets = sorted(n for n, c in assign.items() if c == name)
            dp = f", pair {spec['diff_pair_width']} / gap {spec['diff_pair_gap']} mm" if "diff_pair_width" in spec else ""
            print(f"{name}: track {spec['track_width']} mm, clearance {spec['clearance']} mm{dp}  <- {', '.join(nets)}")
            if spec.get("_note"):
                print(f"    note: {spec['_note']}")
        if a.apply:
            if not p.pro:
                print("no .kicad_pro yet")
                return 1
            changed = netmodel.apply_classes(p.pro, classes, assign)
            print(f"written to {os.path.relpath(p.pro, p.root)}: " + (", ".join(changed) if changed else "nothing changed"))
        else:
            print("(preview: add --apply to write them into the KiCad project)")
        return 0
    if a.json:
        print(json.dumps(m.to_json(), indent=1))
        return 0
    print(m.summary())
    order = {k: i for i, k in enumerate(netmodel.KINDS)}
    for n, r in sorted(m.records.items(), key=lambda t: (order.get(t[1]["kind"], 99), t[0])):
        bits = []
        if r.get("voltage") is not None:
            bits.append(f"{r['voltage']:g} V")
        if r.get("current") is not None:
            bits.append(f"{r['current']:g} A")
        if r.get("pair"):
            bits.append(f"pair {r['pair']}")
        if r.get("impedance"):
            bits.append(f"{r['impedance']:g} ohm")
        if r.get("iface"):
            bits.append(r["iface"])
        if r.get("class"):
            bits.append(f"class {r['class']}")
        decl = sorted({v for k, v in r["source"].items() if v != "inferred"})
        print(f"  {netmodel.short(n):<22} {r['kind']:<8} {', '.join(bits):<34} {'declared: ' + ', '.join(decl) if decl else 'inferred'}")
    unused = m.unused_keys()
    if unused:
        print("declared but matching no net: " + ", ".join(k for k, _ in unused))
    return 0


def cmd_find(a):
    """./tw find near U3.4 --radius 1 | gap U3 U4 | region 10,10,20,20 | copper +3V3 | path U1.3 J1.2 | via_spots U3.4 --net GND"""
    from tw import find
    from tw.board import Board
    p = env.project()
    q = {"ask": a.ask, "radius": a.radius, "layer": a.layer, "net": a.net, "kinds": a.kinds, "limit": a.limit,
         "narrower": a.narrower, "wider": a.wider}
    if a.ask == "region":
        q["box"] = [float(v) for v in ",".join(a.what).split(",")]
    elif a.ask == "copper":
        q["net"] = a.net or (a.what[0] if a.what else None)
    else:
        q["of"], q["to"] = (a.what + [None, None])[:2]
    try:
        print(find.answer(Board.load(p.pcb), {k: v for k, v in q.items() if v is not None}, Board.load(a.old) if a.old else None))
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="tw", description=f"Tracewright toolkit {__version__}")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status")
    ai = sub.add_parser("api", help="the toolkit's calls with their arguments, for scripts: api sch, api board, api sch decouple")
    ai.add_argument("module", nargs="?")
    ai.add_argument("name", nargs="?")
    c = sub.add_parser("check")
    c.add_argument("ids", nargs="*")
    c.add_argument("--list", action="store_true")
    c.add_argument("--refresh", action="store_true")
    c.add_argument("--offline", action="store_true")
    c.add_argument("--json", action="store_true")
    s = sub.add_parser("selftest")
    s.add_argument("ids", nargs="*")
    s.add_argument("-v", "--verbose", action="store_true")
    sub.add_parser("schematic")
    sub.add_parser("erc")
    sub.add_parser("drc")
    sub.add_parser("netlist")
    sub.add_parser("svg")
    r = sub.add_parser("render")
    r.add_argument("--sheet")
    r.add_argument("--board", action="store_true")
    r.add_argument("--region")
    r.add_argument("--layers")
    r.add_argument("--scale", type=float)
    r.add_argument("-o", "--output")
    o = sub.add_parser("outputs")
    o.add_argument("--no-renders", action="store_true")
    pp = sub.add_parser("parts")
    pp.add_argument("mode", choices=["search", "code"])
    pp.add_argument("terms", nargs="+")
    pp.add_argument("-n", type=int, default=12)
    pp.add_argument("--refresh", action="store_true")
    cp = sub.add_parser("cpl")
    cp.add_argument("--write", action="store_true")
    cp.add_argument("--refresh", action="store_true")
    pc = sub.add_parser("pcb")
    pc.add_argument("file")
    pl = sub.add_parser("place")
    pl.add_argument("file")
    ar = sub.add_parser("arrange", help="the placement solver: chips where their connections pull them, decoupling and "
                                        "pull-ups at their pins, nothing overlapping; --apply puts it on the board")
    ar.add_argument("--apply", action="store_true")
    ar.add_argument("--refs", nargs="*")
    ar.add_argument("--scramble", action="store_true", help="start from nothing (every movable part at the centre)")
    sub.add_parser("sync")
    sub.add_parser("fill")
    sk = sub.add_parser("silk")
    sk.add_argument("--dry-run", action="store_true")
    rt = sub.add_parser("route")
    rt.add_argument("--nets", nargs="*")
    rt.add_argument("--engine", default="grid", choices=["grid", "freerouting"])
    rt.add_argument("--clear", action="store_true")
    rt.add_argument("--dry-run", action="store_true")
    nt = sub.add_parser("nets", help="the net model: list, set NET field=value ..., classes [--apply]")
    nt.add_argument("action", nargs="?", default="list", choices=["list", "set", "classes"])
    nt.add_argument("args", nargs="*")
    nt.add_argument("--apply", action="store_true")
    nt.add_argument("--json", action="store_true")
    sub.add_parser("firmware", help="a firmware starter: firmware/pins.h (nets to pins), PINS.md, a bring-up sketch")
    fpp = sub.add_parser("floorplan", help="the guided start's floorplan: show (board coordinates) | apply (outline, areas, connectors, holes)")
    fpp.add_argument("action", nargs="?", default="show", choices=["show", "apply"])
    fpp.add_argument("--outline", action="store_true", help="replace the board's outline with the floorplan's")
    dg = sub.add_parser("design", help="the design in one read: every part (value, part number, footprint, sheet, board "
                                       "position) and net (kind, pins); --ref U2 or --net +3V3 for one")
    dg.add_argument("--ref")
    dg.add_argument("--net")
    sm = sub.add_parser("sim", help="run a SPICE netlist with KiCad's ngspice: sim file.cir [v(out) i(v1) ...]")
    sm.add_argument("netlist")
    sm.add_argument("probes", nargs="*")
    su = sub.add_parser("stackup", help="the copper layers: show (the plan, or a starting point) | apply (the saved plan onto the board)")
    su.add_argument("action", nargs="?", default="show", choices=["show", "apply"])
    su.add_argument("--layers", type=int, choices=[2, 4, 6, 8, 10, 12])
    es = sub.add_parser("escape", help="how each BGA and fine-pitch part gets its pins out: tracks between balls, vias, layers needed, HDI")
    es.add_argument("ref", nargs="?")
    bo = sub.add_parser("breakout", help="bring the pins of BGAs and fine-pitch parts out before routing: vias, each ball's escape "
                                         "on its layer to the edge of the part; ./tw route then starts from those ends")
    bo.add_argument("refs", nargs="*")
    bo.add_argument("--dry-run", action="store_true")
    bo.add_argument("--make-room", action="store_true", help="first move the parts under a BGA off its via spots")
    sub.add_parser("routability", help="can the board be routed in its room and layers: escapes, crowded lines, demand")
    pn = sub.add_parser("pins", help="the pin plan: free GPIO moved to the connector pins that lie the way they leave the chip")
    pn.add_argument("--apply", action="store_true")
    sub.add_parser("pinout", help="docs/connectors.md: every connector's pins and their nets, from KiCad's netlist")
    tn = sub.add_parser("tune", help="meanders: pairs within their skew budget, length groups within their tolerance")
    tn.add_argument("--dry-run", action="store_true")
    sp = sub.add_parser("space", help="where tracks fit: the crowded regions; with --x --y, what keeps a track off that point")
    sp.add_argument("--x", type=float)
    sp.add_argument("--y", type=float)
    sp.add_argument("--layer", default="F.Cu")
    sp.add_argument("--net")
    sp.add_argument("--class", dest="net_class")
    fd = sub.add_parser("find", help="where things are: near U3.4 --radius 1 | gap U3 U4 | region x0,y0,x1,y1 | copper NET | path U1.3 J1.2 | "
                                     "via_spots U3.4 --net GND | changes --old earlier.kicad_pcb")
    fd.add_argument("ask", choices=["near", "gap", "region", "copper", "path", "via_spots", "changes"])
    fd.add_argument("what", nargs="*", help="a part (U3), a pin (U3.4), a net (GND), edge, or a point (12.5,30)")
    for flag, kind in (("--radius", float), ("--layer", str), ("--net", str), ("--limit", int), ("--narrower", float), ("--wider", float), ("--old", str)):
        fd.add_argument(flag, type=kind)
    fd.add_argument("--kinds", nargs="+")
    st = sub.add_parser("style")
    st.add_argument("style", nargs="?", choices=["flat", "hierarchical"])
    st.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 0
    fn = globals()["cmd_" + a.cmd.replace("-", "_")]
    try:
        return fn(a) or 0
    except kicad.KiCadError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except env.KiCadMissing as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
