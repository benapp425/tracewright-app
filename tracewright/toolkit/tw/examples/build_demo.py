"""Builds the example project (tw/fixtures/demo) from its scripts: the schematic by rule (auto_demo), the board from it, the
placement (demo_board), the routes, the silkscreen, then the reports the app ships with it.

    .venv/bin/python -m tw.examples.build_demo OUT        a fresh copy of the fixture, rebuilt in OUT
        ... --install                                      and made the fixture, when its checks have no errors
"""
import glob, json, os, shutil, sys, time

from .. import env, kicad
from ..pcb import client as pcb
from ..board import Board
from . import auto_demo, demo_board


def build(out, log=print):
    fixture = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures", "demo")
    shutil.copytree(fixture, out)
    p = env.Project(out)
    for f in glob.glob(os.path.join(p.hw, "*.kicad_sch")):
        os.remove(f)
    auto_demo.schematic(p.hw)
    p = env.Project(out)
    from ..sch import finish, summary
    s = finish(p)
    log(summary(s))
    log(f"connections: {s.get('connections')}; ERC {s['erc']}; reads {(s.get('readability') or {}).get('score')}")
    # ---- the board: a new one from the schematic, so nothing of the old one stays
    os.remove(p.pcb)
    pcb.new_board(p, 2)
    p = env.Project(out)
    r = pcb.sync(p)
    log(f"board: {json.dumps(r)[:200]}")
    from .. import netmodel                                  # what the names cannot say, and the classes that follow
    netmodel.declare(p, "+5V", voltage=5.0, current=0.5, note="USB 2.0 port: 500 mA at most")
    netmodel.declare(p, "+3V3", voltage=3.3, current=0.3, note="ATtiny85, the LED and up to 250 mA for a Qwiic module")
    netmodel.apply_classes(p.pro, {}, {"+5V": "Power", "+3V3": "Power"})
    p = env.Project(out)
    ops = [demo_board.outline_op()]
    ops += [{"op": "move", "ref": ref, **at} for ref, at in demo_board.placement().items()]
    ops += [demo_board.pour_op()] + demo_board.hand_routes()
    r = pcb.apply(p, ops, live="off")
    bad = [x for x in r.get("results", []) if not x.get("ok")]
    if bad:
        raise SystemExit(f"the board could not be drawn: {bad}")
    from ..route.driver import route
    g = route(p, live="off", log=log)
    from .. import silk
    b = Board.load(p.pcb)
    ops = silk.tidy(b)
    if isinstance(ops, tuple):
        ops = ops[0]
    if ops:
        pcb.apply(p, list(ops) + [{"op": "fill"}], live="off")
    kicad.netlist(p.sch, os.path.join(p.build, "demo.net"))
    return p, g


KEEP = ("tracewright.json", "hardware", "sourcing", os.path.join("build", "demo.net"), os.path.join("build", "sch_svg"))


def forget_stock(fixture):
    """Today's stock would be wrong for whoever opens the demo later; what the parts are stays."""
    for f in glob.glob(os.path.join(fixture, "sourcing", "cache", "lcsc_*.json")):
        with open(f, encoding="utf-8") as h:
            d = json.load(h)
        if isinstance(d, dict) and d.pop("lcsc_stock", None) is not None:
            with open(f, "w", encoding="utf-8") as h:
                json.dump(d, h, indent=1)


def install(out):
    """Make the rebuilt copy the fixture: the files the app ships, without this machine's paths."""
    from ..checks.runner import run_all
    p = env.Project(out)
    res = run_all(p, refresh=True)                             # fills the parts cache and the plots
    if res["counts"]["error"]:
        raise SystemExit(f"not installed: {res['counts']}")
    fixture = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures", "demo")
    shutil.rmtree(fixture)
    for k in KEEP:
        a, b = os.path.join(out, k), os.path.join(fixture, k)
        os.makedirs(os.path.dirname(b), exist_ok=True)
        shutil.copytree(a, b) if os.path.isdir(a) else shutil.copy(a, b)
    forget_stock(fixture)
    net = os.path.join(fixture, "build", "demo.net")
    s = open(net, encoding="utf-8").read().replace(os.path.realpath(out) + os.sep, "").replace(out.rstrip(os.sep) + os.sep, "")
    open(net, "w", encoding="utf-8").write(s)
    return res["counts"]


if __name__ == "__main__":
    t = time.time()
    p, _ = build(sys.argv[1])
    print(f"built in {time.time() - t:.0f} s: {p.root}")
    if "--install" in sys.argv:
        print("installed:", install(sys.argv[1]))
