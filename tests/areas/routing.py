"""Routing: the router, dense boards and fan-out, pairs, buses, time limits."""
from kit import *


@test(needs=("kicad", "kpy"))
def router_routes_on_the_stackups_signal_layers():
    """On a six-layer stack-up the router routes the whole demo board again on the signal layers only (no track on a
    plane), every net, and KiCad's DRC is clean with nothing unconnected."""
    from tw import stackup, kicad
    from tw.board import Board
    from tw.route import driver
    p = fixture_copy("route6")
    b = Board.load(p.pcb)
    nets = collections.Counter(pd.net for pd in b.pads() if pd.net)
    plan, probs = stackup.validate({"layers": 6}, dict(nets))
    assert stackup.apply(p, plan, live=False)["ok"]
    p.cfg["stackup"] = plan
    p.save_cfg()
    p = env.Project(p.root)
    r = driver.route(p, clear=True, live=False, log=lambda m: None)
    s_ = r["summary"]
    assert s_["routed"] == s_["nets"] and not s_["failed"], s_
    b = Board.load(p.pcb)
    planes = {l for l, ro in zip(stackup.names(6), plan["roles"]) if ro == "plane"}
    assert not [t for t in b.tracks if t.layer in planes], collections.Counter(t.layer for t in b.tracks)
    d = kicad.drc(p.pcb, os.path.join(p.build, "drc.json"))
    assert not d["violations"] and not d["unconnected_items"], ([v.get("description") for v in d["violations"]][:5], len(d["unconnected_items"]))


@test()
def diff_pairs_are_held_to_their_skew_budget():
    """hs.pairs holds each pair's two halves to its interface's length budget (USB 2.0 1.25 mm; MIPI, HDMI, LVDS, PCIe,
    Ethernet, SATA 0.15 mm; a clock or other fast pair 0.5 mm; USB full speed 10 mm; the project's highspeed.skew_mm
    over all of them): a pair just inside its budget passes, one just over is flagged with the budget and why. A pair
    with no interface or clock name has no budget."""
    from tw.checks.context import Context
    from tw.checks import signal
    from tw.board import Track
    p = fixture_copy("pairs")
    ctx = Context(p, offline=True)
    b = ctx.board
    cases = [("CSI_D0", 0.15, "MIPI"), ("HDMI_TX2", 0.15, "HDMI"), ("LVDS_A", 0.15, "LVDS"), ("PCIE_TX0", 0.15, "PCIe"),
             ("ETH_TX", 0.15, "Ethernet"), ("SATA_TX", 0.15, "SATA"), ("USB2", 1.25, "USB 2.0"), ("REFCLK", 0.5, "a clock pair"),
             ("LANE0", 0.5, "a high-speed pair")]

    def half(net, y, L):
        t = Track()
        t.a, t.b, t.mid, t.w, t.layer, t.net, t.uuid, t.locked = (300.0, y), (300.0 + L, y), None, 0.2, "F.Cu", net, None, False
        return t

    def lay(over):
        """Every case's pair drawn side by side, the N half longer by just under (or just over) its budget."""
        b.tracks = [t for t in b.tracks if not t.net.startswith("/T/")]
        for i, (name, tol, _) in enumerate(cases):
            pn, nn = f"/T/{name}_P", f"/T/{name}_N"
            b.nets.update((pn, nn))
            b.tracks += [half(pn, 10.0 * i, 20.0), half(nn, 10.0 * i + 0.4, 20.0 + (tol * 1.2 + 0.01 if over else tol * 0.8))]
        return {f.where["net"]: f.message for f in signal.hs_pairs(ctx) if f.key and f.key.startswith("hs:skew:")}

    for name, tol, why in cases:
        assert signal.pair_tolerance(ctx, f"/T/{name}_P", f"/T/{name}_N") == {"mm": tol, "why": why}, name
    assert signal.pair_tolerance(ctx, "/T/ISENSE_P", "/T/ISENSE_N") is None
    inside = lay(False)
    assert not any(n.startswith(tuple(c[0] for c in cases)) for n in inside), inside
    over = lay(True)
    for name, tol, why in cases:
        msg = over.get(f"{name}_P")
        assert msg and f"> {tol:g} mm ({why})" in msg, (name, msg)
    p.cfg.setdefault("highspeed", {})["skew_mm"] = {"^CSI_": 0.05}          # the project's own budget wins
    assert signal.pair_tolerance(ctx, "/T/CSI_D0_P", "/T/CSI_D0_N") == {"mm": 0.05, "why": "set for this project"}
    assert "> 0.05 mm (set for this project)" in lay(False)["CSI_D0_P"]
    if HAVE_KICAD:                                                          # the demo's USB chip is full speed only
        assert signal.pair_tolerance(ctx, "/MCU/USB_D_P", "/MCU/USB_D_N") == {"mm": 10.0, "why": "USB full speed"}


@test(needs=("kicad", "kpy"))
def router_reroutes_cleanly():
    """The whole demo board routed again from nothing (every track and via taken off first): every net routed,
    KiCad's DRC clean with nothing left unconnected, the USB pair run side by side and matched, no net far longer
    than the way its pads lie, few vias; and routing the finished board again changes nothing."""
    from tw.route import driver
    from tw import kicad, geom
    from tw.board import Board
    p = fixture_copy("route")
    before = Board.load(p.pcb)
    r = driver.route(p, clear=True, live=False, log=lambda m: None)
    s_ = r["summary"]
    assert s_["nets"] >= 8 and s_["routed"] == s_["nets"] and not s_["failed"], s_
    d = kicad.drc(p.pcb, os.path.join(p.build, "drc.json"))
    assert not d["violations"] and not d["unconnected_items"], ([v.get("description") for v in d["violations"]][:5], len(d["unconnected_items"]))
    b = Board.load(p.pcb)
    length = collections.defaultdict(float)
    for t in b.tracks:
        length[t.net] += t.length()
    usb = [n for n in length if n.split("/")[-1] in ("USB_D_P", "USB_D_N")]
    assert len(usb) == 2 and s_.get("coupled_pairs"), (usb, s_.get("coupled_pairs"))          # the pair run side by side
    from tw.checks import runner                                  # judged as the checks judge it (skew per interface)
    res = runner.run_all(p, only=["hs.pairs", "route.quality", "route.style", "si.stubs", "si.layer_change", "si.crosstalk"],
                         offline=True, write=False)
    bad = [(c["id"], f["message"]) for c in res["checks"] for f in c["findings"] if f["severity"] in ("error", "warning")]
    assert not bad, bad[:6]
    for net, L in length.items():                                  # no wild detours
        pads = [(pd.x, pd.y) for f in b.fp_list for pd in f.pads if pd.net == net]
        if len(pads) < 2:
            continue
        bx = geom.bbox(pads)
        span = (bx[2] - bx[0]) + (bx[3] - bx[1])
        assert L <= 3.0 * span + 6.0, (net, round(L, 1), round(span, 1))
    assert s_["vias"] <= max(12, len(before.vias) * 2), (s_["vias"], len(before.vias))
    again = driver.route(p, live=False, log=lambda m: None)["summary"]           # nothing left to do
    assert again["tracks"] == 0 and again["vias"] == 0 and not again["failed"], again


@test(needs=("kicad", "kpy"))
def a_route_sketch_pulls_the_router_along_it():
    """The user's sketch of where a track should run steers the router: routed along a sketch with a detour, the
    track keeps much closer to the sketch than routed without it, and it still connects."""
    from tw.board import Board
    from tw.route import driver
    from tw.pcb import client
    from tw import geom
    p, p2 = fixture_copy("sketch"), fixture_copy("sketch-free")
    for q in (p, p2):                                      # the board without its tracks: room for either way
        assert client.apply(q, [{"op": "delete", "all": True, "kinds": ["track", "via"]}], live=False)["ok"]
    net = "/MCU/PB3_USB_N"
    b = Board.load(p.pcb)
    pads = [(pd.x, pd.y) for pd in b.pads() if pd.net == net]
    assert len(pads) == 2, pads
    (ax, ay), (bx, by) = pads
    mx, my = (ax + bx) / 2, (ay + by) / 2
    import math
    L = math.hypot(bx - ax, by - ay)
    nx, ny = -(by - ay) / L, (bx - ax) / L
    sketch = [{"t": "route", "p": [[ax, ay], [mx - 4 * nx, my - 4 * ny], [bx, by]]}]

    def spread(pp):
        b2 = Board.load(pp.pcb)
        segs = [(t.a, t.b) for t in b2.tracks if t.net == net]
        assert segs, "not routed"
        pts = [((a[0] + c[0]) / 2, (a[1] + c[1]) / 2) for a, c in segs for _ in range(1)]
        sk = sketch[0]["p"]
        return sum(min(geom.seg_point_dist(q, sk[i], sk[i + 1]) for i in range(len(sk) - 1)) for q in pts) / len(pts)
    r0 = driver.route(p2, nets=[net], clear=True, live=False, log=lambda m: None)
    assert r0["summary"]["routed"] == 1, r0["summary"]
    r1 = driver.route(p, nets=[net], clear=True, live=False, log=lambda m: None, sketch=sketch)
    assert r1["summary"]["routed"] == 1, r1["summary"]
    free, along = spread(p2), spread(p)
    assert along < 0.6 * free, (round(along, 2), round(free, 2))


@test(needs=("kicad", "kpy"))
def routing_plan_says_who_routes_each_net():
    """Every net gets a mode and its reason: an RF feed, a current-sense line and mains are left for a person; pairs,
    crystals, clocks, switching nodes and heavy currents are routed first with their rules; the rest go to the router.
    The user moves a net to another mode (in the app); the router leaves open hand nets alone (named, it routes them),
    weighs vias by the chosen preset and writes how each net went; the route tool's reply names what it left."""
    import types
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import agent_tools
    from tw import routeplan
    from tw.route import driver
    from tw.board import Board
    fake = types.SimpleNamespace(cfg={"route": {"modes": {"DATA": "hand"}}})
    nl = types.SimpleNamespace(parts={"R8": types.SimpleNamespace(value="100k"), "R9": types.SimpleNamespace(value="R005")}, nets={
        "/ANT": [("U1", "3"), ("AE1", "1")], "/ISENSE_P": [("R1", "1"), ("U2", "4")], "/IMU_CS_N": [("U1", "8"), ("U4", "5")], "/VBAT_SENSE": [("R8", "2"), ("U1", "9")],
        "/CS_P": [("R9", "1"), ("U5", "1")], "/MAINS_L": [("F1", "1"), ("T1", "1")],
        "/USB_DP": [("J1", "3"), ("U1", "9")], "/XTAL_IN": [("Y1", "1"), ("U1", "5")], "/SW": [("U3", "2"), ("L1", "1")],
        "/MOTOR_A": [("Q1", "3"), ("J2", "1")], "/CLK": [("U1", "7"), ("U4", "2")], "/DATA": [("U1", "8"), ("U4", "3")],
        "/LED": [("U1", "10"), ("D1", "1")], "GND": [("U1", "1"), ("U2", "1")], "/+3V3": [("U1", "2"), ("U2", "2")]})
    recs = {"/ANT": {"kind": "rf", "impedance": 50}, "/ISENSE_P": {"kind": "analog"}, "/MAINS_L": {"kind": "signal", "voltage": 230},
            "/USB_DP": {"kind": "pair", "pair": "/USB_DN", "impedance": 90}, "/MOTOR_A": {"kind": "signal", "current": 2.5},
            "/CLK": {"kind": "clock"}, "GND": {"kind": "ground"}, "/+3V3": {"kind": "power"}}
    plan = routeplan.classify(fake, nl, types.SimpleNamespace(records=recs))
    mode = {n.rsplit("/", 1)[-1]: m["mode"] for n, m in plan.items()}
    assert mode == {"ANT": "hand", "ISENSE_P": "hand", "IMU_CS_N": "auto", "VBAT_SENSE": "auto", "CS_P": "hand", "MAINS_L": "hand", "USB_DP": "guided", "XTAL_IN": "guided", "SW": "guided",
                    "MOTOR_A": "guided", "CLK": "guided", "DATA": "hand", "LED": "auto"}, mode
    assert "50 Ω" in plan["/ANT"]["rules"] and "90 Ω" in plan["/USB_DP"]["rules"] and "no vias" in plan["/XTAL_IN"]["rules"], plan
    assert plan["/DATA"]["why"].startswith("set by you") and "2.5 A" in plan["/MOTOR_A"]["why"], plan
    assert plan["/USB_DP"]["order"] < plan["/MOTOR_A"]["order"] < plan["/LED"]["order"], plan
    try:
        routeplan.set_mode(fake, "LED", "sideways")
        raise AssertionError("an unknown mode was taken")
    except ValueError:
        pass

    # the router: an open hand net is left (and said), named it routes; the preset sets the via cost; the report
    p = fixture_copy("routeplan")
    routeplan.set_mode(p, "RESET", "hand")
    routeplan.set_preset(p, "dense")
    assert json.load(open(os.path.join(p.root, "tracewright.json")))["route"] == {"modes": {"RESET": "hand"}, "preset": "dense"}
    g = driver.GridRoute(p, clear=True, log=lambda m: None)
    assert g.via_cost == routeplan.PRESETS["dense"]["via"] and g.bends == (30, 110), (g.via_cost, g.bends)
    r = driver.route(p, clear=True, live=False, log=lambda m: None)
    s_ = r["summary"]
    assert [n.rsplit("/", 1)[-1] for n in s_["left_for_hand"]] == ["RESET"] and s_["preset"] == "dense" and not s_["failed"], s_
    b = Board.load(p.pcb)
    assert not [t for t in b.tracks if t.net.endswith("/RESET")], "the router routed a hand net"
    rep = json.load(open(os.path.join(p.build, "route-report.json")))
    sda = next(v for k, v in rep["nets"].items() if k.endswith("/RESET"))
    usb = next(v for k, v in rep["nets"].items() if k.endswith("/USB_D_P"))
    assert sda["status"] == "hand" and sda["mode"] == "hand", sda
    assert usb["status"] == "routed" and usb["mode"] == "guided" and usb["length_mm"] > 0, usb
    r2 = driver.route(p, nets=["RESET"], live=False, log=lambda m: None)["summary"]
    assert r2["routed"] == 1 and not r2["left_for_hand"], r2
    assert [t for t in Board.load(p.pcb).tracks if t.net.endswith("/RESET")], "named, the hand net was not routed"

    # the app: the plan per net, a net moved by the user, the preset; the route tool's reply
    pid = ProjectStore().import_copy(FIXTURE, "Routing plan").id

    async def go():
        webapp = make_app()
        app = webapp["app"]
        async with TestClient(TestServer(webapp)) as c:
            rt = app.rt(pid)
            js = await (await c.get(f"/api/projects/{pid}/routing")).json()
            by = {n["net"]: n for n in js["nets"]}
            assert by["USB_D_P"]["mode"] == "guided" and by["I2C_SDA"]["mode"] == "auto" and by["USB_D_P"]["status"] == "routed", by
            assert js["preset"] == "balanced" and {x["id"] for x in js["presets"]} == set(routeplan.PRESETS), js
            assert (await c.post(f"/api/projects/{pid}/routing", json={"net": "I2C_SDA", "mode": "hand"})).status == 200
            assert (await c.post(f"/api/projects/{pid}/routing", json={"preset": "clean"})).status == 200
            assert (await c.post(f"/api/projects/{pid}/routing", json={"net": "I2C_SDA", "mode": "maybe"})).status == 400
            assert (await c.post(f"/api/projects/{pid}/routing", json={"preset": "fastest"})).status == 400
            js = await (await c.get(f"/api/projects/{pid}/routing")).json()
            assert js["nets"][0]["net"] == "I2C_SDA" and js["nets"][0]["mode"] == "hand" and js["preset"] == "clean", js["nets"][:2]
            assert any("I2C_SDA to hand routing" in u for u in rt.user_changes) and any("Few vias preset" in u for u in rt.user_changes), rt.user_changes
            T = {t.name: t.handler for t in agent_tools.tool_list(rt, app)}
            bp = rt.p.tw.pcb
            from tw.pcb import client as twpcb
            twpcb.apply(rt.p.tw, [{"op": "delete", "nets": ["/MCU/I2C_SDA", "/MCU/I2C_SCL"], "kinds": ["track", "via"]}])
            out = (await T["route"]({}))["content"][0]["text"]
            assert "Left for hand routing" in out and "I2C_SDA" in out and "preset clean" in out, out
            assert not [t for t in Board.load(bp).tracks if t.net.endswith("/I2C_SDA")], "the route tool routed a hand net"
            q = (await T["board"]({"what": "routing"}))["content"][0]["text"]
            assert q.startswith("router preset: Few vias") and "I2C_SDA: set by you" in q and "last route: hand" in q, q
            assert "USB_D_P: differential pair with USB_D_N [routed together" in q and "AUTO (" in q, q
            assert [t for t in Board.load(bp).tracks if t.net.endswith("/I2C_SCL")], "the route tool did not route I2C_SCL"
            rt.stop()
    asyncio.run(go())


def _bga_board(name, fp_name, layers, sig_rings, hdi_on=False):
    """The demo board grown to fit a ball-grid part placed beside it: the outline 95 x 45 mm, the stack-up for `layers`
    (the HDI layout when HDI is on), the part U9 at (172, 122) with its outer rings on signals SIG_<ball> and the rest on
    GND and +3V3."""
    import re
    from tw import stackup, hdi
    from tw.pcb import client
    from tw.board import Board
    p = fixture_copy(name)
    if hdi_on:
        p.cfg["hdi"] = hdi.validate({"on": True})
        p.save_cfg()
    assert client.apply(p, [{"op": "outline", "rect": [100, 100, 195, 145]}], live=False)["ok"]
    plan, _ = stackup.validate({"layers": layers}, {x: 1 for x in Board.load(p.pcb).nets}, None, hdi.get(p.cfg))
    p.cfg["stackup"] = plan
    p.save_cfg()
    assert stackup.apply(p, plan, live=False)["ok"]
    lib = os.path.join(env.share_dir("footprints"), "Package_BGA.pretty")
    txt = open(os.path.join(lib, fp_name + ".kicad_mod")).read()
    pads = re.findall(r'\(pad "([A-Z]+\d+)" smd \w+\s*\(at ([-\d.]+) ([-\d.]+)', txt)
    xs, ys = sorted({float(x) for _, x, _ in pads}), sorted({float(y) for _, _, y in pads})
    nets = {}
    for ball, x, y in pads:
        r, c = ys.index(float(y)), xs.index(float(x))
        ring = min(r, c, len(ys) - 1 - r, len(xs) - 1 - c)
        nets[ball] = f"SIG_{ball}" if ring < sig_rings and (r + c) % 5 else ("GND" if (r + c) % 2 == 0 else "+3V3")
    res = client.apply(p, [{"op": "footprint", "dir": lib, "name": fp_name, "ref": "U9", "x": 172, "y": 122, "nets": nets}], live=False)
    assert res["ok"], res
    return p


@test(needs=("kicad", "kpy"))
def twelve_layers_hdi_and_bga_fanout():
    """Up to 12 layers, each signal layer beside a plane; HDI off unless the user turns it on (its own stack-up layout,
    DRC rules and fab notes); a BGA's escape plan (tracks between balls, a via between four, rings per layer, layers
    needed) and its fan-out -- dog-bones on a 0.8 mm part, microvias stacked to the ground plane on a 0.5 mm one -- clean
    in KiCad's DRC; the checks say when vias and the build disagree."""
    from tw import stackup, hdi, escape, kicad
    from tw.pcb import client
    from tw.board import Board
    from tw.checks import runner
    plan = stackup.default_plan(12, {"GND": 40, "+3V3": 20})
    plan, probs = stackup.validate(plan, ["GND", "+3V3"])
    assert not [t for s_, t in probs if s_ == "error"] and plan["layers"] == 12, probs
    assert stackup.routing_layers(plan) == ["F.Cu", "In2.Cu", "In4.Cu", "In7.Cu", "In9.Cu", "B.Cu"], stackup.routing_layers(plan)
    assert not [t for s_, t in probs if "no plane next to it" in t], probs
    assert stackup.validate({"layers": 14})[1][0][0] == "error"
    assert stackup.default_plan(6, None, hdi=True)["roles"][:2] == ["signal", "signal"]
    _, probs = stackup.validate({"layers": 6, "hdi_layout": False}, ["GND"], None, {"on": True, "microvias": True})
    assert any("microvias land on In1.Cu" in t for _, t in probs), probs
    assert hdi.get({})["on"] is False and hdi.describe({}).startswith("HDI off")
    try:
        hdi.validate({"micro_d": 0.1, "micro_drill": 0.15})
        raise AssertionError("a microvia with no ring was taken")
    except ValueError:
        pass
    assert not hdi.dru_rules({}) and "A.Via_Type == 'Micro'" in hdi.dru_rules({"hdi": {"on": True}})["tw microvias"]
    assert escape.tracks_between(0.4, 0.1, 0.1) == 1 and escape.tracks_between(0.25, 0.1, 0.1) == 0
    assert escape.via_fits(0.8, 0.4, 0.45, 0.1) and not escape.via_fits(0.5, 0.25, 0.45, 0.1)

    # a 0.8 mm BGA on four layers: dog-bones, DRC clean (only the test's one-ball signals dangle)
    p = _bga_board("bga08", "BGA-169_11.0x11.0mm_Layout13x13_P0.8mm_Ball0.5mm_Pad0.4mm_NSMD", 4, 5)
    pl = escape.plan(p)
    u9 = next(x for x in pl if x["ref"] == "U9")
    assert u9["kind"] == "array" and u9["pitch"] == 0.8 and u9["via_fits"] and u9["method"] == "dog-bone", u9
    assert u9["tracks_between_balls"] == 1 and u9["top_rings"] == 2 and u9["have"] == 2 and u9["need"] > 2, u9
    assert any("signal layers needed" in l for l in u9["lines"]), u9["lines"]
    ops, summ = escape.fanout(p, "U9")
    assert summ["method"] == "dog-bone" and summ["vias"] == summ["stubs"] > 0, summ
    assert any(o["op"] == "rule_area" and o["name"] == "TW neck U9" for o in ops) and any(o["op"] == "zone" and o["name"].startswith("TW patch") for o in ops), [o["op"] for o in ops]
    assert client.apply(p, ops, live=False)["ok"]
    d = kicad.drc(p.pcb, os.path.join(p.build, "drc.json"))
    bad = [v["description"] for v in d["violations"] if v["type"] not in ("via_dangling",)]
    assert not bad, bad[:4]
    res = runner.run_all(p, only=["hdi.fanout", "hdi.vias"], offline=True, write=False)
    by = {c["id"]: c for c in res["checks"]}
    assert any("needs about" in f["message"] for f in by["hdi.fanout"]["findings"]), by["hdi.fanout"]
    assert not [f for f in by["hdi.vias"]["findings"] if f["severity"] in ("error", "warning")], by["hdi.vias"]["findings"]

    # a 0.5 mm BGA: no via fits between its balls; with HDI off it says so, on it takes microvias in the pads
    p = _bga_board("bga05", "BGA-256_11.0x11.0mm_Layout20x20_P0.5mm_Ball0.3mm_Pad0.25mm_NSMD", 6, 4)
    u9 = next(x for x in escape.plan(p) if x["ref"] == "U9")
    assert u9["method"] is None and "microvias" in u9["hdi"], u9
    try:
        escape.fanout(p, "U9")
        raise AssertionError("fanned out with HDI off")
    except ValueError as e:
        assert "HDI" in str(e), e
    p = _bga_board("bga05h", "BGA-256_11.0x11.0mm_Layout20x20_P0.5mm_Ball0.3mm_Pad0.25mm_NSMD", 6, 4, hdi_on=True)
    assert stackup.get(p.cfg)["roles"] == ["signal", "signal", "plane", "plane", "signal", "signal"], stackup.get(p.cfg)
    ops, summ = escape.fanout(p, "U9")
    assert summ["method"] == "microvia" and summ["vias"] > 100, summ
    vias = [v for o in ops if o["op"] == "vias" for v in o["items"]]
    gnd = [v for v in vias if v["net"] == "GND"]
    assert gnd and all(v["kind"] == "micro" for v in vias) and {tuple(v["layers"]) for v in gnd} == {("F.Cu", "In1.Cu"), ("In1.Cu", "In2.Cu")}, gnd[:2]
    assert "power or ground ball" in summ.get("note", ""), summ          # +3V3 is three layers down: said, not faked
    assert client.apply(p, ops, live=False)["ok"]
    d = kicad.drc(p.pcb, os.path.join(p.build, "drc.json"))
    bad = [v["description"] for v in d["violations"] if v["type"] in ("annular_width", "via_diameter", "drill_out_of_range", "clearance", "hole_clearance")]
    assert not bad, bad[:4]
    res = runner.run_all(p, only=["hdi.vias"], offline=True, write=False)
    f = res["checks"][0]["findings"]
    assert [x for x in f if "deep with a 0.1 mm hole" in x["message"]] and not [x for x in f if x["severity"] == "error"], f
    p.cfg["hdi"]["on"] = False
    p.save_cfg()
    res = runner.run_all(p, only=["hdi.vias"], offline=True, write=False)
    assert any(x["severity"] == "error" and "HDI is off" in x["message"] for x in res["checks"][0]["findings"]), res["checks"][0]["findings"]


def _dense_board(name, layers=6):
    """A 0.8 mm 13 x 13 BGA (U9) on top whose signals (on its outer, third and fifth rings) go to two 0.5 mm 2 x 20
    board-to-board connectors on the bottom below it (J8, J9), on `layers` copper layers; its other balls GND and +3V3."""
    import re
    from tw import stackup
    from tw.pcb import client
    from tw.board import Board
    p = fixture_copy(name)
    assert client.apply(p, [{"op": "outline", "rect": [100, 100, 195, 145]}], live=False)["ok"]
    plan, _ = stackup.validate({"layers": layers}, {x: 1 for x in Board.load(p.pcb).nets})
    p.cfg["stackup"] = plan
    p.save_cfg()
    assert stackup.apply(p, plan, live=False)["ok"]
    root = env.share_dir("footprints")
    bga, conn = "BGA-169_11.0x11.0mm_Layout13x13_P0.8mm_Ball0.5mm_Pad0.4mm_NSMD", "Molex_SlimStack_501920-4001_2x20_P0.50mm_Vertical"
    txt = open(os.path.join(root, "Package_BGA.pretty", bga + ".kicad_mod")).read()
    pads = re.findall(r'\(pad "([A-Z]+\d+)" smd \w+\s*\(at ([-\d.]+) ([-\d.]+)', txt)
    xs, ys = sorted({float(x) for _, x, _ in pads}), sorted({float(y) for _, _, y in pads})
    nets, sig = {}, []
    for ball, x, y in pads:
        r, c = ys.index(float(y)), xs.index(float(x))
        ring = min(r, c, len(ys) - 1 - r, len(xs) - 1 - c)
        if ring in (0, 2, 4) and (r + c) % 3:
            nets[ball] = f"SIG_{ball}"
            sig.append((float(x), float(y), ball))
        else:
            nets[ball] = "GND" if (r + c) % 2 == 0 else "+3V3"
    ctxt = open(os.path.join(root, "Connector_Molex.pretty", conn + ".kicad_mod")).read()
    cpins = sorted({int(n) for n in re.findall(r'\(pad "(\d+)" smd', ctxt)})
    sig.sort()                                                   # left half of the balls to J8, right half to J9
    half = len(sig) // 2
    jn = {"J8": {}, "J9": {}}
    for k, (x, y, ball) in enumerate(sig):
        ref, i = ("J8", k) if k < half else ("J9", k - half)
        jn[ref][str(cpins[i])] = f"SIG_{ball}"
    ops = [{"op": "footprint", "dir": os.path.join(root, "Package_BGA.pretty"), "name": bga, "ref": "U9", "x": 172, "y": 122, "nets": nets},
           {"op": "footprint", "dir": os.path.join(root, "Connector_Molex.pretty"), "name": conn, "ref": "J8", "x": 163, "y": 137,
            "side": "B", "nets": jn["J8"]},
           {"op": "footprint", "dir": os.path.join(root, "Connector_Molex.pretty"), "name": conn, "ref": "J9", "x": 181, "y": 137,
            "side": "B", "nets": jn["J9"]}]
    res = client.apply(p, ops, live=False)
    assert res["ok"], res
    from tw.pro import set_board_rules                          # KiCad's default hole clearance, as most boards have it
    set_board_rules(p.pro, {"min_hole_clearance": 0.25})
    return p, len(sig)


@test(needs=("kicad", "kpy"))
def dense_board_breakout_and_route():
    """A dense board the way a person starts it: the routability read (escapes against layers, crowded lines, demand),
    the BGA broken out (a dog-bone via for each ball that needs one, every signal ball's escape out to the edge of the
    ball field on its layer, the outer rings on top and the inner ones on the layers below), vias beside the fine-pitch
    connectors on the bottom whose nets change layer, then the router taking each net up at its port: every net routed,
    unused escapes taken off, and KiCad's DRC clean with nothing left unconnected."""
    import json as _json
    from tw import breakout, routability, kicad, geom
    from tw.route import driver
    from tw.board import Board
    p, n_sig = _dense_board("dense6")
    r = routability.estimate(p)
    assert r["verdict"] in ("fine", "tight") and r["escapes"] and r["escapes"][0]["ref"] == "U9", r
    rep = breakout.run(p, log=lambda m: None)
    u9 = next(x for x in rep["parts"] if x["ref"] == "U9")
    assert u9["escaped"] == n_sig and not u9["left"], (u9["escaped"], n_sig, u9["left"][:5])
    assert u9["by_layer"].get("F.Cu") and len(u9["by_layer"]) >= 2, u9["by_layer"]       # outer rings on top, inner ones below
    fx0, fy0, fx1, fy1 = u9["field"]

    def outside(segs):                        # an escape leaves its field and stops: none runs along beside it
        out = 0.0
        for _l, a, b_, _w in segs:
            k = max(1, int(geom.dist(a, b_) / 0.05))
            for i in range(k):
                x, y = a[0] + (b_[0] - a[0]) * (i + 0.5) / k, a[1] + (b_[1] - a[1]) * (i + 0.5) / k
                out += 0 if fx0 <= x <= fx1 and fy0 <= y <= fy1 else geom.dist(a, b_) / k
        return out
    long_ = [(e["net"], round(outside(e["segments"]), 2)) for e in u9["escapes"] if outside(e["segments"]) > 1.25]
    assert not long_, long_[:4]
    fields = {x["ref"]: x for x in rep["parts"] if x["kind"] == "fine-pitch"}
    assert set(fields) >= {"J8", "J9"} and all(fields[j]["vias"] >= 1 for j in ("J8", "J9")), fields.keys()
    assert _json.load(open(os.path.join(p.build, "breakout.json")))["parts"], "no ports for the router"
    d = kicad.drc(p.pcb, os.path.join(p.build, "drc.json"))
    bad = [v["description"] for v in d["violations"] if v["type"] not in ("via_dangling", "track_dangling")]
    assert not bad, bad[:4]
    res = driver.route(p, live=False, log=lambda m: None)
    s_ = res["summary"]
    assert not s_["failed"], list(s_["failed"])[:8]
    d = kicad.drc(p.pcb, os.path.join(p.build, "drc.json"))
    bad = [v["description"] for v in d["violations"] if v["type"] not in ("via_dangling",)]
    assert not bad and not d["unconnected_items"], (bad[:4], len(d["unconnected_items"]))
    b = Board.load(p.pcb)
    assert sum(1 for t in b.tracks if t.net.startswith("SIG_")) > n_sig


@test()
def length_tuning_and_pin_plan_rules():
    """The router's meander adds exactly the length asked for (as the board editor's does) and reports what is missing
    when the run is too short; the pin plan moves only nets named after the chip pin they bring out."""
    from tw.route import tune
    from tw import pinplan, geom
    for extra in (0.2, 1.0, 3.0, 7.5):
        pts, added, short = tune.serpentine((0, 0), (20, 0), extra, 1.0, 2.0)
        assert abs(added - extra) < 1e-6 and not short, (extra, added)
        assert all(geom.octilinear(a, b) for a, b in zip(pts, pts[1:])), "a bump off 45-degree steps"
    pts, added, short = tune.serpentine((0, 0), (6, 0), 10, 1.0, 1.5)
    assert short > 4 and abs(added + short - 10) < 1e-6, (added, short)
    assert tune.serpentine((0, 0), (2, 0), 1, 1.0, 1.0) is None
    assert pinplan._named_after("/GPIO_Right/GPIO_AD_18", "GPIO_AD_18")
    assert pinplan._named_after("/GPIO_SNVS_02_1V8", "GPIO_SNVS_02")
    assert not pinplan._named_after("/UART1_TX", "GPIO_AD_24") and not pinplan._named_after("USB2_D_P", "USB2_DP")


@test(needs=("kicad", "kpy"))
def length_groups_tuned_as_pairs_and_over_several_runs():
    """A pair in a length group is lengthened as a pair: both halves round the same bumps, at their gap, neither longer
    than the other. A group from the board's own rules (.kicad_dru) counts too, and a line whose straight runs are each
    too short for all of it takes some on each. KiCad finds no skew and no clearance broken."""
    from tw import kicad, geom
    from tw.route import tune
    from tw.pcb import client
    from tw.board import Board
    p = fixture_copy("tunes")
    line = lambda net, w, *pts: [{"net": net, "layer": "F.Cu", "a": a, "b": b, "w": w} for a, b in zip(pts, pts[1:])]
    P, N, S = "/MCU/USB_D_P", "/MCU/USB_D_N", "/MCU/I2C_SCL"
    C1, C2 = "/Power/CC1", "/Power/CC2"
    items = line(P, 0.2, [105, 145], [140, 145]) + line(N, 0.2, [105, 145.4], [140, 145.4]) + line(S, 0.2, [104, 150], [148, 150]) + \
        line(C1, 0.2, [104, 155], [106.5, 155], [107.5, 156], [110, 156], [111, 157], [113.5, 157]) + line(C2, 0.2, [104, 161], [123, 161])
    r = client.apply(p, [{"op": "delete", "all": True, "kinds": ["track", "via"]}, {"op": "outline", "rect": [100, 100, 150, 165]},
                         {"op": "tracks", "items": items}], live=False)
    assert r["ok"], r
    p.cfg.setdefault("checks", {})["length_groups"] = [{"name": "lanes", "nets": ["USB_D_?", "I2C_SCL"], "tolerance_mm": 1}]
    dru = os.path.splitext(p.pcb)[0] + ".kicad_dru"
    had = open(dru).read() if os.path.exists(dru) else "(version 1)\n"
    open(dru, "w").write(had + f"""\n(rule "CC match"\n  (condition "A.NetName == '{C1}' || A.NetName == '{C2}'")\n  (constraint skew (max 0.5mm)))\n""")
    skews = lambda: [v["description"] for v in kicad.drc(p.pcb, os.path.join(p.build, "drc.json"))["violations"]
                     if v["type"] in ("skew_out_of_range", "clearance", "shorting_items", "tracks_crossing")]
    assert len(skews()) == 1, skews()
    r = tune.tune(p, log=lambda m: None)
    assert not r["left"] and len(r["tuned"]) == 2, r
    b = Board.load(p.pcb)
    L = b.net_lengths()
    assert abs(L[P] - L[N]) < 0.02 and 0 <= L[S] - L[P] <= 1, dict(L)
    assert 0 <= L[C2] - L[C1] <= 0.5 and not skews(), (L[C1], L[C2], skews())
    tr = {n: [t for t in b.tracks if t.net == n] for n in (P, N, C1)}
    assert all(geom.octilinear(t.a, t.b) for v in tr.values() for t in v), "a bump off 45-degree steps"
    near = [min(geom.seg_seg_dist(t.a, t.b, u.a, u.b) for u in tr[N]) for t in tr[P]]
    assert max(near) < 0.41 and min(near) > 0.39, (min(near), max(near))
    assert sum(1 for x0, x1 in ((104, 106.5), (107.5, 110), (111, 113.5)) if
               sum(1 for t in tr[C1] if x0 <= min(t.a[0], t.b[0]) and max(t.a[0], t.b[0]) <= x1) > 1) > 1, [(t.a, t.b) for t in tr[C1]]
    assert not tune.tune(p, log=lambda m: None)["tuned"], "tuned what was in its budget"


@test(needs=("kicad", "kpy"))
def routing_space_regions_and_layer_plan():
    """Where tracks fit and why not: the crowded spots of an unrouted board in words; at a point, the plane layer, the
    pad in the way, or room for a track. Regions with their own rules: no vias under a part and a keep-out are kept by the
    router, more spacing keeps the pours out, DRC clean. A net planned onto an inner layer is routed there (its pads keep a
    short escape). The app's endpoints for all of it."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tw import space, regions, routeplan, stackup, kicad, geom
    from tw.pcb import client
    from tw.route import driver
    from tw.board import Board
    p = fixture_copy("space")
    assert client.apply(p, [{"op": "delete", "all": True, "kinds": ["track", "via"]}], live=False)["ok"]
    c = space.congestion(p, cell=0.5)
    assert c["links"] > 20 and c["hot"] and "connection" in c["hot"][0]["text"] and c["hot"][0]["parts"], c["hot"][:2]
    assert len(c["ratio"]) == c["ny"] and len(c["ratio"][0]) == c["nx"]
    b = Board.load(p.pcb)
    assert space.why(p, 50, 50, "F.Cu", board=b)["text"] == "Outside the board."
    pd = next(x for x in b.footprints["U2"].pads if str(x.num) == "1")
    w = space.why(p, pd.x, pd.y, "F.Cu", board=b)
    assert not w["free"] and any(r["kind"] == "pad" and "U2 pin 1" in r["text"] for r in w["reasons"]), w
    w = space.why(p, 103.0, 103.0, "F.Cu", board=b)
    assert w["free"] or w["reasons"], w

    # regions, then a route that keeps them
    p = fixture_copy("regions")
    b = Board.load(p.pcb)
    bb = b.footprints["U2"].bbox()
    ops = regions.add(p, "Under U2", [[bb[0] - 1, bb[1] - 1], [bb[2] + 1, bb[1] - 1], [bb[2] + 1, bb[3] + 1], [bb[0] - 1, bb[3] + 1]], "novias")
    ops += regions.add(p, "Antenna", [[140, 101], [149, 101], [149, 108], [140, 108]], "keepout")
    ops += regions.add(p, "HV", [[100.5, 125], [112, 125], [112, 134], [100.5, 134]], "spacing", clearance=0.6)
    assert client.apply(p, ops, live=False)["ok"]
    try:
        regions.add(p, "bad", [[0, 0], [1, 0]], "keepout")
        raise AssertionError("a region with no area was taken")
    except ValueError:
        pass
    r = driver.route(p, clear=True, live=False, log=lambda m: None)["summary"]
    assert r["routed"] == r["nets"] and not r["failed"], r
    b = Board.load(p.pcb)
    zone = {z.name: z for z in b.zones if z.is_rule_area}
    assert not [v for v in b.vias if geom.inside((v.x, v.y), zone["TW region Under U2"].outline[0])]
    assert not [t for t in b.tracks if geom.inside(t.a, zone["TW region Antenna"].outline[0]) or geom.inside(t.b, zone["TW region Antenna"].outline[0])]
    d = kicad.drc(p.pcb, os.path.join(p.build, "drc.json"))
    from tw.checks.kicad_reports import pour_stops_at          # (KiCad 10.0.9 counts a pour that ends on the border)
    assert not [v for v in d["violations"] if v["type"] not in ("via_dangling",) and not pour_stops_at(b, v)], [(v["description"], [(i["description"], i.get("pos")) for i in v["items"]]) for v in d["violations"]][:4]
    told = {"type": "items_not_allowed", "description": "Items not allowed (keepout area 'TW region HV')", "items": [{"description": "Zone 'GND pour' [GND] on F.Cu and B.Cu, priority 0"}]}
    assert pour_stops_at(b, told) and not pour_stops_at(b, {**told, "items": [{"description": "Track [GND] on F.Cu"}]})
    for z in b.zones:                                    # a pour that does run into it stays an error
        if z.net == "GND" and not z.is_rule_area:
            z.fills = {**z.fills, "F.Cu": z.fills.get("F.Cu", []) + [[(101, 126), (111, 126), (111, 133), (101, 133)]]}
    assert not pour_stops_at(b, told)
    b = Board.load(p.pcb)
    assert [x["text"] for x in regions.listing(p, b)] == ["Under U2: no vias", "Antenna: no tracks or vias", "HV: 0.6 mm between nets, no pour"]
    assert client.apply(p, regions.remove(p, "Antenna"), live=False)["ok"]
    assert "TW region Antenna" not in {z.name for z in Board.load(p.pcb).zones}

    # a layer plan: I2C_SDA on In2.Cu of six layers
    p = fixture_copy("layerplan")
    plan, _ = stackup.validate({"layers": 6}, {x: 1 for x in Board.load(p.pcb).nets})
    p.cfg["stackup"] = plan
    p.save_cfg()
    assert stackup.apply(p, plan, live=False)["ok"]
    routeplan.set_layers(p, "I2C_SDA", ["In2.Cu"], Board.load(p.pcb).copper)
    sug = routeplan.classify(p)
    usb = next(m for n, m in sug.items() if n.endswith("USB_D_P"))
    assert usb["suggest"]["layers"] == ["F.Cu", "In2.Cu", "B.Cu"] and "ground plane" in usb["suggest"]["why"], usb
    r = driver.route(p, clear=True, live=False, log=lambda m: None)["summary"]
    assert not r["failed"] and not r["off_layer_plan"], r
    b = Board.load(p.pcb)
    sda = [t for t in b.tracks if t.net.endswith("/I2C_SDA")]
    pads = [(x.x, x.y) for x in b.pads() if x.net.endswith("/I2C_SDA")]
    on = sum(t.length() for t in sda if t.layer == "In2.Cu")
    off = [t for t in sda if t.layer != "In2.Cu"]
    assert on > 5 and all(min(geom.dist(e, q) for e in (t.a, t.b) for q in pads) < 1.6 for t in off), (on, [(t.layer, t.a, t.b) for t in off])
    try:
        routeplan.set_layers(p, "I2C_SDA", ["In9.Cu"], b.copper)
        raise AssertionError("a layer the board does not have was taken")
    except ValueError:
        pass

    # the app
    pid = ProjectStore().import_copy(FIXTURE, "Dense demo").id

    async def go():
        webapp = make_app()
        app = webapp["app"]
        async with TestClient(TestServer(webapp)) as c_:
            rt = app.rt(pid)
            sp = await (await c_.get(f"/api/projects/{pid}/board/space")).json()
            assert sp["nx"] > 10 and "hot" in sp and sp["links"] == 0, {k: sp[k] for k in ("nx", "links")}
            w = await (await c_.get(f"/api/projects/{pid}/board/why?x=50&y=50&layer=F.Cu")).json()
            assert w["text"] == "Outside the board.", w
            e = await (await c_.get(f"/api/projects/{pid}/escape")).json()
            assert e["hdi"]["on"] is False and e["parts"] is not None, e
            r = await c_.post(f"/api/projects/{pid}/hdi", json={"on": True})
            assert r.status == 200 and any("turned it on" in u for u in rt.user_changes), rt.user_changes
            assert (await c_.post(f"/api/projects/{pid}/hdi", json={"micro_d": 0.05, "micro_drill": 0.1})).status == 400
            assert "tw microvias" in open(os.path.splitext(rt.p.tw.pcb)[0] + ".kicad_dru").read()
            r = await c_.post(f"/api/projects/{pid}/regions", json={"name": "Keep clear", "kind": "keepout",
                                                                     "polygon": [[140, 101], [149, 101], [149, 108], [140, 108]]})
            assert r.status == 200, await r.text()
            g = await (await c_.get(f"/api/projects/{pid}/regions")).json()
            assert g["regions"][0]["text"] == "Keep clear: no tracks or vias" and g["regions"][0]["box"], g
            assert (await c_.post(f"/api/projects/{pid}/regions", json={"remove": "Keep clear"})).status == 200
            assert (await c_.post(f"/api/projects/{pid}/routing", json={"net": "I2C_SDA", "layers": ["B.Cu"]})).status == 200
            js = await (await c_.get(f"/api/projects/{pid}/routing")).json()
            assert next(n for n in js["nets"] if n["net"] == "I2C_SDA")["layers"] == ["B.Cu"], js["nets"][:3]
            assert (await c_.post(f"/api/projects/{pid}/routing", json={"net": "I2C_SDA", "layers": ["In7.Cu"]})).status == 400
            rt.stop()
    asyncio.run(go())


def _turned(rel, k):
    """A footprint's box (relative to its origin) after k quarter turns, whichever way KiCad turns it."""
    x0, y0, x1, y1 = rel
    if k % 2 == 0:
        return rel if k % 4 == 0 else (-x1, -y1, -x0, -y0)
    return (min(-y1, y0), min(x0, -x1), max(-y0, y1), max(x1, -x0))


def _scatter(p, seed, reach=5.0, clear=0.5):
    """The demo's parts moved about at random: connectors and holes stay, every other part goes up to `reach` mm
    from where it was and turns by a random quarter, inside the outline and clear of every other part (checked
    against the parts not yet moved where they are now, so a part that finds no spot can stay put)."""
    import random
    from tw.board import Board
    from tw.pcb import client
    rnd = random.Random(seed)
    b = Board.load(p.pcb)
    ox0, oy0, ox1, oy1 = b.bbox()
    fixed = [f for f in b.fp_list if f.ref[:1] in ("J", "H") or f.locked]
    todo = [f for f in b.fp_list if f not in fixed]
    rnd.shuffle(todo)
    placed = [f.bbox() for f in fixed]
    waiting = {f.ref: f.bbox() for f in todo}

    def free(box, others):
        return all(box[2] + clear <= o[0] or o[2] + clear <= box[0] or box[3] + clear <= o[1] or o[3] + clear <= box[1]
                   for o in others)
    ops, moved = [], 0
    for f in todo:
        bb = waiting.pop(f.ref)
        rel = (bb[0] - f.x, bb[1] - f.y, bb[2] - f.x, bb[3] - f.y)
        spot = None
        for _ in range(300):
            k = rnd.randrange(4)
            r = _turned(rel, k)
            x, y = f.x + rnd.uniform(-reach, reach), f.y + rnd.uniform(-reach, reach)
            box = (x + r[0], y + r[1], x + r[2], y + r[3])
            if box[0] < ox0 + 1.5 or box[1] < oy0 + 1.5 or box[2] > ox1 - 1.5 or box[3] > oy1 - 1.5:
                continue
            if free(box, placed + list(waiting.values())):
                spot = (round(x, 2), round(y, 2), (f.angle + 90 * k) % 360, box)
                break
        if spot:
            ops.append({"op": "move", "ref": f.ref, "x": spot[0], "y": spot[1], "rot": spot[2]})
            placed.append(spot[3])
            moved += 1
        else:
            placed.append(bb)
    res = client.apply(p, ops, live=False)
    assert res.get("ok"), res
    return moved


@test(needs=("kicad", "kpy"))
def router_property_random_placements():
    """The router on the demo's parts placed at random (seeded): every net is routed or named as failed -- none
    dropped without a word -- what DRC finds unconnected is only on the nets it named (or the pour islands it
    could not join, named too), and the copper it lays never shorts, crowds, crosses or dangles, whatever the
    placement."""
    from tw.route import driver
    from tw import kicad
    tolerated = ("silk", "courtyard", "lib_", "footprint", "text", "starved_thermal", "isolated_copper")
    for seed in _seeds(3, 7):
        p = fixture_copy(f"prop-route-{seed}")
        moved = _scatter(p, seed)
        assert moved >= 5, (seed, moved)
        s_ = driver.route(p, clear=True, live=False, log=lambda m: None)["summary"]
        failed = set(s_["failed"])
        assert s_["routed"] + len(failed) == s_["nets"], (seed, s_)
        d = kicad.drc(p.pcb, os.path.join(p.build, "drc.json"))
        bad = [(v.get("type"), v.get("description")) for v in d["violations"]
               if not any(t in (v.get("type") or "") for t in tolerated)]
        assert not bad, (seed, bad[:6])
        loose = set()
        for u in d["unconnected_items"]:
            for it in u.get("items", []):
                m = re.search(r"\[([^\]]+)\]", it.get("description", ""))
                if m:
                    loose.add(m.group(1).split("/")[-1])
        said = {n.split("/")[-1] for n in failed} | {n.split("/")[-1] for n in s_.get("islands") or {}}
        unnamed = loose - said
        assert not unnamed, (seed, f"unconnected but not reported: {sorted(unnamed)}", sorted(failed), s_.get("islands"))
        assert len(failed) <= 2, (seed, f"{len(failed)} of {s_['nets']} nets failed on a board with room to spare", sorted(failed))


OLD_BOARD = """(kicad_pcb (version 20240108) (generator "test")
  (general (thickness 1.6))
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user) (45 "Margin" user))
  (setup (pad_to_mask_clearance 0))
  (net 0 "") (net 1 "A") (net 2 "B")
  (footprint "T:JMP" (layer "F.Cu") (at 3 3)
    (property "Reference" "J1")
    (fp_line (start -0.3 0) (end 0.3 0) (stroke (width 0.2) (type solid)) (layer "F.Cu"))
    (pad "1" smd rect (at -0.3 0) (size 0.4 0.2) (layers "F.Cu" "F.Mask") (net 1 "A"))
    (pad "2" smd rect (at 0.3 0) (size 0.4 0.2) (layers "F.Cu" "F.Mask") (net 2 "B")))
  (footprint "T:EXT" (layer "F.Cu") (at 15 15)
    (property "Reference" "TP1")
    (fp_line (start 0 0) (end 2 0) (stroke (width 0.3) (type solid)) (layer "F.Cu"))
    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask") (net 1 "A")))
  (footprint "T:IN" (layer "F.Cu") (at 10 10)
    (property "Reference" "TP2")
    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask") (net 2 "B")))
  (gr_rect (start 0 0) (end 20 20) (stroke (width 0.1) (type solid)) (fill no) (layer "Edge.Cuts"))
  (gr_circle (center 10 10) (end 15 10) (stroke (width 0.2) (type solid)) (fill no) (layer "Margin"))
)
"""


@test()
def router_reads_old_boards_as_their_designers_meant():
    """What made public boards unroutable: a Margin circle drawn through a round board's middle (pads on both sides)
    is no wall; a shorting jumper's copper line leaves its pads reachable, and a pad's own copper extension belongs to
    its net; vias and tracks are never smaller than the board's own minimums; and an old board's 0.254 mm solder-mask
    margin does not close the channel between a grid of test pads that a track passes at clearance."""
    import numpy as np
    from tw.board import Board
    from tw.route import driver, router as R
    b = Board.parse(OLD_BOARD)
    d = driver.dump_for_router(b)
    assert d["margin_skipped"] == 1 and not any(c.get("extra") == 0.1 for c in d["copper"]), d["copper"]
    jumper = [c for c in d["copper"] if c["kind"] == "seg" and abs(c["geom"][1] - 3) < 0.01]
    assert not jumper, jumper
    ext = [c for c in d["copper"] if c["kind"] == "seg" and abs(c["geom"][1] - 15) < 0.01]
    assert ext and all(c.get("net") == "A" for c in ext), ext

    class Pro:
        rules = {"min_through_hole_diameter": 0.3, "min_via_diameter": 0.5, "min_via_annular_width": 0.1,
                 "min_track_width": 0.15}
        def rule(self, k, default=None):
            return self.rules.get(k, default)
        def cls(self, name):
            return {"track_width": 0.1, "clearance": 0.15, "via_diameter": 0.4, "via_drill": 0.2}
    profs, _ = driver.profiles_for(Pro(), {}, ["A"], necks=True, neck_via=(0.3, 0.15))
    d_ = profs["Default"]
    assert d_.via_drill >= 0.3 and d_.via_d >= 0.5 and d_.w >= 0.15, (d_.w, d_.via_d, d_.via_drill)
    nk = profs["Default~neck"]                           # the fan-out via as the fab makes it (the board's minimums
    assert (nk.via_d, nk.via_drill) == (0.3, 0.15), (nk.via_d, nk.via_drill)       # are lowered to it where it is used)

    sq = lambda x, y, s: [(x - s / 2, y - s / 2), (x + s / 2, y - s / 2), (x + s / 2, y + s / 2), (x - s / 2, y + s / 2)]
    pads = [{"ref": f"P{i}{j}", "num": "1", "net": f"N{i}{j}", "pos": (2.54 * i, 2.54 * j), "layers": ["F.Cu"],
             "shape": {"F.Cu": [{"outline": sq(2.54 * i, 2.54 * j, 1.9)}]}, "drill": 0.0, "size": (1.9, 1.9),
             "orient": 0.0, "npth": False, "mask": 0.254, "clearance": 0.0} for i in range(3) for j in range(3)]
    dump = {"outline": [{"outline": sq(2.54, 2.54, 12.0), "holes": []}], "pads": pads, "rules": [], "tracks": [],
            "vias": [], "footprints": []}
    B = R.Board(dump, {"Default": R.Profile("Default", 0.1778, 0.1778, 0.6, 0.3)}, {"Default": 0.1778}, {},
                layers=("F.Cu", "B.Cu"))
    def channel(B):                                      # the centre pad's net gets out of the grid of pads
        T = B.T["Default"][0]
        ok = (T == -1) | (T == B.netcode["N11"])
        seen = np.zeros_like(ok)
        seen[B.cell(2.54, 2.54)] = True
        while True:
            grow = seen.copy()
            grow[1:] |= seen[:-1]; grow[:-1] |= seen[1:]; grow[:, 1:] |= seen[:, :-1]; grow[:, :-1] |= seen[:, 1:]
            grow &= ok
            if (grow == seen).all():
                return bool(seen[B.cell(-2.5, 2.54)])
            seen = grow
    B.stamp_pads()
    assert channel(B)
    B2 = R.Board(dump, {"Default": R.Profile("Default", 0.1778, 0.1778, 0.6, 0.3)}, {"Default": 0.1778}, {},
                 layers=("F.Cu", "B.Cu"))
    B2._mask_caps = lambda: [None] * len(pads)          # the whole margin kept off: the channel closes
    B2.stamp_pads()
    assert not channel(B2)


@test()
def island_vias_keep_off_other_nets_on_every_layer():
    """A GND pour island on top that only reaches the rest of GND through a via: the via goes where the island has
    room and keeps clear of a signal track that runs under the island on the bottom (a via passes every layer)."""
    from tw.board import Board
    from tw.pcb import stitch
    from tw import geom
    sq = lambda x0, y0, x1, y1: f"(pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))"
    b = Board.parse(f"""(kicad_pcb (version 20240108) (generator "test")
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (net 0 "") (net 1 "GND") (net 2 "SIG")
  (segment (start 0 5) (end 20 5) (width 0.2) (layer "B.Cu") (net 2))
  (zone (net 1) (net_name "GND") (layer "F.Cu") (polygon {sq(0, 0, 20, 20)})
    (filled_polygon (layer "F.Cu") {sq(3.5, 3.5, 6.5, 6.5)}) (filled_polygon (layer "F.Cu") {sq(10, 10, 19, 19)}))
  (zone (net 1) (net_name "GND") (layer "B.Cu") (polygon {sq(0, 0, 20, 20)})
    (filled_polygon (layer "B.Cu") {sq(0.5, 0.5, 19.5, 19.5)}))
  (gr_rect (start 0 0) (end 20 20) (stroke (width 0.1) (type solid)) (fill no) (layer "Edge.Cuts"))
)""")
    vias = stitch.plan(b, "GND", 0.6, 0.3)
    near = [v for v in vias if 3.5 <= v["x"] <= 6.5 and 3.5 <= v["y"] <= 6.5]
    assert near, vias
    for v in near:                                       # clear of the track: its half width, the via's, a clearance
        assert geom.seg_point_dist((v["x"], v["y"]), (0, 5), (20, 5)) >= 0.1 + 0.3 + 0.25 - 1e-6, v


@test(needs=("kicad", "kpy"))
def final_check_takes_out_a_route_that_touches_another_net():
    """Before anything is written, the route's copper is checked against every other net's copper, pads and copper
    text: a clean route passes untouched; a track laid across another net's pad (a slip of the grid) is taken out and
    its net named open with why. Copper text of several lines is kept clear of whole, not as its first line."""
    from tw.route import driver
    from tw.board import Board
    p = fixture_copy("audit")
    g = driver.GridRoute(p, clear=True, log=lambda m: None).setup()
    summary, segs, vias = g.run()
    assert not summary["failed"] and g.audited == [], (summary["failed"], g.audited)
    rec = next(r for r in g.Rt.routes if not r.get("fixed") and r["segments"])
    pad = next(q for q in g.dump["pads"] if q["net"] and q["net"] != rec["net"] and "F.Cu" in q["shape"])
    x, y = pad["pos"]
    rec["segments"].append(("F.Cu", (x - 0.05, y), (x + 0.05, y), 0.2))     # on the pad, and nothing else
    failed = {}
    out = g.audit(failed)
    assert out == {rec["net"]} and "taken out: too close to" in failed[rec["net"]], (out, failed)
    assert not any(r["net"] == rec["net"] for r in g.Rt.routes if not r.get("fixed"))
    b = Board.parse(OLD_BOARD.replace('(gr_rect', '(gr_text "Design\\nLayout\\nBy" (at 10 17) (layer "F.Cu") '
                                      '(effects (font (size 1 1) (thickness 0.15))))\n  (gr_rect'))
    box = next(c["geom"] for c in driver.dump_for_router(b)["copper"] if c["kind"] == "poly")
    assert max(q[1] for q in box) - min(q[1] for q in box) > 6, box


@test(needs=("kicad",))
def every_tool_call_ends():
    """No tool holds a turn forever: one that runs past its limit is cut off and Claude is told so in plain words (what
    it did is not known, read the board again, tell the user, try a smaller piece)."""
    from tracewright.server import App
    from tracewright.projects import ProjectStore
    from tracewright import agent_tools
    pid = ProjectStore().import_copy(FIXTURE, "Tool limits").id
    keep = dict(agent_tools.TOOL_LIMIT_MIN)

    async def go():
        app = App()
        rt = app.rt(pid)
        agent_tools.TOOL_LIMIT_MIN["routability"] = 0.00001          # well under a millisecond
        try:
            T = {t.name: t.handler for t in agent_tools.tool_list(rt, app)}
            out = await T["routability"]({})
            txt = out["content"][0]["text"]
            assert out.get("is_error") and "did not finish in" in txt and "Tell the user" in txt, txt
        finally:
            agent_tools.TOOL_LIMIT_MIN.clear()
            agent_tools.TOOL_LIMIT_MIN.update(keep)
    asyncio.run(go())


@test()
def router_keeps_the_boards_own_rules():
    """The rules file the router keeps while it routes: a class kept further from other nets than from its own pair
    ("CSI to other nets 0.2 mm"), an area where only GND may run, an area where some lines may not change layer; a rule
    it cannot read in full (a relaxation inside an area, a property it does not know) is left to KiCad's DRC. The clearance
    between two classes is the larger rule; inside the class, its own (a pair's gap). The neck-down rule Tracewright adds
    leaves the board's own tighter areas to their rules, and work done -- not seconds -- decides when the rip-up ends."""
    from tw.route import drurules
    from tw.route import router as R
    from tw.pcb import rules as prules
    from tw import dru
    text = """(version 1)
(rule "CSI to other nets" (condition "A.NetClass == 'CSI_100R' && !AB.isCoupledDiffPair()") (constraint clearance (min 0.2mm)))
(rule "CSI coupled gap" (condition "A.NetClass == 'CSI_100R' && AB.isCoupledDiffPair()") (constraint clearance (min 0.14mm)))
(rule "CSI in the fanout" (condition "A.NetClass == 'CSI_100R' && A.insideArea('FFC*')") (constraint clearance (min 0.15mm)))
(rule "only GND" (condition "A.intersectsArea('GNSS under module') && A.NetName != 'GND'") (constraint disallow track via))
(rule "no vias" (condition "A.intersectsArea('GNSS 20 mm') && (A.NetName == '*/U4_?X' || A.NetName == '*/GNSS_*')") (constraint disallow via))
(rule "fanout" (condition "A.intersectsArea('J201 fanout')") (constraint clearance (min 0.1mm)))
(rule "odd" (condition "A.Type == 'Via' && A.Net_Tie == 'x'") (constraint clearance (min 0.5mm)))
"""
    rules, probs = dru.check(text)
    assert not [p_ for p_ in probs if p_["severity"] == "error"], probs
    assert drurules.class_clearances(rules) == {"CSI_100R": 0.2}
    bans = drurules.area_bans(rules)
    assert [(b_["area"], b_["track"], b_["via"]) for b_ in bans] == [("GNSS under module", True, True), ("GNSS 20 mm", False, True)]
    assert bans[0]["except"] == ["GND"] and bans[1]["only"] == ["*/U4_?X", "*/GNSS_*"]
    assert drurules.lower_areas(rules, 0.15) == ["J201 fanout"]
    nets = ["/U4_RX", "/GNSS_PPS", "/SDA", "GND"]
    cls = {"/U4_RX": "RF", "/GNSS_PPS": "Default", "/SDA": "Default", "GND": "Default"}
    dump = {"rules": [{"name": "GNSS 20 mm", "layers": ["F.Cu"], "no_tracks": False, "no_vias": False, "poly": []},
                      {"name": "GNSS under module", "layers": ["F.Cu"], "no_tracks": False, "no_vias": False, "poly": []}]}
    assert drurules.apply_bans(dump, bans, nets, cls) == 2
    added = [r for r in dump["rules"] if r.get("dru")]
    assert added[0]["classes"] == ["Default", "RF"] and added[0]["no_tracks"] and added[0]["no_vias"]   # every net but GND
    assert added[1]["classes"] == ["Default", "RF"] and added[1]["no_vias"] and not added[1]["no_tracks"]
    # the clearance between classes: the larger rule; inside the class its own
    B = R.Board.__new__(R.Board)
    B.profiles = {"CSI_100R": R.Profile("CSI_100R", 0.12, 0.15, 0.45, 0.25), "Default": R.Profile("Default", 0.2, 0.15, 0.6, 0.3)}
    B.class_cl, B.class_cl_other = {"CSI_100R": 0.15, "Default": 0.15}, {"CSI_100R": 0.2}
    assert B.clearance("Default", "CSI_100R") == 0.2 and B.clearance("CSI_100R", "Default") == 0.2
    assert B.clearance("CSI_100R", "CSI_100R") == 0.15 and B.clearance("Default", "Default") == 0.15
    rule = prules.neck_rule(0.15, ["J201 fanout"])[1]
    assert "!A.intersectsArea('J201 fanout')" in rule and not [p_ for p_ in dru.check("(version 1)\n" + rule)[1] if p_["severity"] == "error"]
    from tw.route import driver
    g = driver.GridRoute.__new__(driver.GridRoute)
    g.Rt = type("Rt", (), {"work": 0, "hurry": False, "max_expand": 1})()
    g.log = lambda m: None
    g.budget_s, g.work_budget, g.work0, g.t_start = 10.0, 1000.0, 0, 0.0      # long past ten seconds, little work done
    assert not g._over_budget()
    g.Rt.work = 1001
    assert g._over_budget()


@test(needs=("kicad", "kpy"))
def route_ends_by_its_time_limit_and_says_what_would_help():
    """A route never runs on: past its time limit no search starts, every pass winds down and the nets left open say
    the limit came first, with what would help; stopped by the user, it ends at once and writes nothing. Without a
    limit set, it is the board's size (5 to 30 min)."""
    import threading
    from tw.route import driver
    assert driver.time_limit(None, 0) == 300 and driver.time_limit(None, 1000) == 1800
    assert driver.time_limit(type("P", (), {"cfg": {"route": {"minutes": 12}}})(), 50) == 720
    p = fixture_copy("limit")
    before = open(p.pcb).read()
    t0 = time.time()
    res = driver.route(p, clear=True, apply=False, live=False, log=lambda m: None, minutes=0.0005)
    s = res["summary"]
    assert time.time() - t0 < 60, time.time() - t0
    assert s["halted"] == "time" and s["failed"], s
    assert all("the time limit came first" in str(w) for w in s["failed"].values()), s["failed"]
    assert s["advice"] and "time limit" in s["advice"][0], s["advice"]
    stop = threading.Event()
    stop.set()
    res = driver.route(p, clear=True, apply=True, live=False, log=lambda m: None, stop=stop)
    assert res["summary"]["halted"] == "stopped" and "apply" not in res, res["summary"]
    assert open(p.pcb).read() == before


@test(needs=("kicad", "kpy"))
def route_plan_buses_tidy_and_claim_counts():
    """The demo routed with the route plan, buses and the tidy pass forced on: every net planned within its channels'
    room and each corridor holding the net's pads; the board complete and DRC clean; and a negotiation's claim counts
    back at zero once every route is taken out again (nothing to redraw when a net is ripped)."""
    import numpy as np
    from tw.route import driver, plan as planmod, router as R
    from tw import kicad
    p = fixture_copy("plan20")
    g = driver.GridRoute(p, clear=True, log=lambda m: None, v2=True).setup()
    jobs = g.jobs()
    P = planmod.Plan(g).run({j.net: j for j in jobs}, log=lambda m: None)
    assert P.paths and P.excess == 0, (len(P.paths), P.excess)
    for j in jobs:
        if j.net in P.paths:
            m = P.corridor(j.net, 1)
            cells = [c for pd in j.pads for c in R.pad_cells(g.B, pd, j.prof)]
            assert any(m[l][i] for l, i in cells), j.net
    Rt = g.Rt
    g.coupled, g.by_pads = {}, {j.net: j.pads for j in jobs}
    Rt.pf = {"hist": np.zeros(len(g.B.layers) * g.B.N, dtype=np.float32), "pres": 4.0, "light": True}
    Rt.occ_start()
    for j in jobs[:6]:
        g.route_job(j, keep_going=True)
    assert Rt.occ_t.sum() > 0
    Rt.rip({j.net for j in jobs})
    Rt.rebuild()
    assert int(Rt.occ_t.sum()) == 0 and int(Rt.occ_v.sum()) == 0, (int(Rt.occ_t.sum()), int(Rt.occ_v.sum()))
    Rt.pf = None
    p.cfg.setdefault("route", {}).update(plan=True, buses=True, tidy=True)
    p.save_cfg()
    s_ = driver.route(p, clear=True, live=False, log=lambda m: None)["summary"]
    assert s_["routed"] == s_["nets"] and not s_["failed"] and s_.get("plan"), s_
    d = kicad.drc(p.pcb, os.path.join(p.build, "drc.json"))
    assert not d["violations"] and not d["unconnected_items"], ([v.get("description") for v in d["violations"]][:5], len(d["unconnected_items"]))


@test()
def buses_found_in_their_order_at_both_ends():
    """Three or more two-ended nets between the same two parts are a bus, in their order across it; where one end's
    order crosses the other's, the longest run that agrees is the bus."""
    from tw.route import driver
    class J:
        def __init__(self, net, a, b):
            self.net, self.prof = net, "Default"
            self.pads = [{"ref": "U1", "num": net, "pos": a}, {"ref": "J1", "num": net, "pos": b}]
    by = {f"N{i}": J(f"N{i}", (0.0, i * 0.5), (20.0, i * 2.54)) for i in range(5)}
    by["N9"] = J("N9", (0.0, 9.0), (20.0, -5.0))         # crosses the rest
    g = driver.GridRoute.__new__(driver.GridRoute)
    g.ports = {}
    out = g.buses(by, list(by))
    assert len(out) == 1 and set(out[0]) == {f"N{i}" for i in range(5)}, out
    assert out[0] == sorted(out[0], key=lambda n: by[n].pads[0]["pos"][1]) or out[0] == sorted(out[0], key=lambda n: -by[n].pads[0]["pos"][1])
    assert driver._longest_rising([3, 1, 2, 5, 4, 6]) == [1, 2, 4, 5]


@test(needs=("kicad", "kpy"))
def several_ways_to_route_compared_and_one_taken():
    """The board routed two ways in copies (the board itself untouched), each judged the same way with a picture of its
    copper; taking one makes its copper the board's."""
    from tw.route import candidates
    from tw.board import Board
    p = fixture_copy("ways")
    from tw.route import bench
    bench.clear_copper(p.pcb)
    n0 = len(Board.load(p.pcb).tracks)
    res = candidates.run(p, ids=["planned", "few_vias"], budget=120, log=lambda m: None, jobs=2)
    assert {c["id"] for c in res} == {"planned", "few_vias"}, res
    assert all(c.get("open") == 0 and c.get("picture") for c in res), res
    assert len(Board.load(p.pcb).tracks) == n0
    c = candidates.take(p, "planned")
    assert c["id"] == "planned" and len(Board.load(p.pcb).tracks) > n0


@test(needs=("kicad", "kpy"))
def copper_taken_off_in_an_area_only():
    """delete with a net and a region takes that net's tracks inside the region (both ends in it) and nothing else: not the
    net's other tracks, not another net's in the same place."""
    from tw.board import Board
    from tw.pcb import client
    p = fixture_copy("delete-region")
    b = Board.load(p.pcb)
    net = next(t.net for t in b.tracks if t.net.endswith("USB_D_N"))
    long_ = max((t for t in b.tracks if t.net == net), key=lambda t: t.length())
    x0, x1 = sorted((long_.a[0], long_.b[0]))
    y0, y1 = sorted((long_.a[1], long_.b[1]))
    key = lambda t: (t.net, t.layer, tuple(round(v, 3) for v in (*t.a, *t.b)))
    before = {key(t) for t in b.tracks}
    region = [x0 - 0.05, y0 - 0.05, x1 + 0.05, y1 + 0.9]                          # (its partner runs 0.7 mm below)
    r = client.apply(p, [{"op": "delete", "nets": ["USB_D_N"], "kinds": ["track"], "region": region}], live="off")
    assert r["ok"] and r["results"][0]["result"] == 1, r
    assert before - {key(t) for t in Board.load(p.pcb).tracks} == {key(long_)}
    r = client.apply(p, [{"op": "delete", "kinds": ["track"], "region": region}], live="off")      # the area alone: whatever is in it
    assert r["results"][0]["result"] >= 1 and all(t.net != net or key(t) in before for t in Board.load(p.pcb).tracks), r


@test()
def the_boards_own_least_widths_are_read():
    """Width rules by net name or class in the .kicad_dru: the last that holds a net counts, wildcards match with or without
    the sheet's path, a rule for one area or a condition not understood is left to DRC."""
    from tw import dru
    from tw.route import drurules
    rules, _ = dru.check("""(version 1)
(rule "logic" (condition "A.Type == 'Track' && A.NetName == 'V3V3_*'") (constraint track_width (min 0.8mm)))
(rule "loads" (condition "A.Type == 'Track' && (A.NetName == '*_OUT' || A.NetName == '*_FUSED') && A.NetName != 'VIN_FUSED'") (constraint track_width (min 1.0mm)))
(rule "motors" (condition "A.NetClass == 'Motor'") (constraint track_width (min 2mm)))
(rule "escape" (condition "A.Type == 'Track' && A.NetName == 'V3V3_A' && A.enclosedByArea('Q1')") (constraint track_width (min 0.3mm)))
(rule "odd" (condition "A.Type == 'Track' && A.memberOf('x')") (constraint track_width (min 9mm)))
(rule "later" (condition "A.NetName == 'FAN_OUT'") (constraint track_width (min 0.6mm)))""")
    nets = ["V3V3_A", "/Power/V3V3_B", "PUMP_OUT", "FAN_OUT", "VIN_FUSED", "M1", "SDA", ""]
    got = drurules.min_widths(rules, nets, {"M1": "Motor"})
    assert got == {"V3V3_A": 0.8, "/Power/V3V3_B": 0.8, "PUMP_OUT": 1.0, "FAN_OUT": 0.6, "M1": 2.0}, got
    assert drurules.area_bans(rules) == [] and drurules.class_clearances(rules) == {}


@test()
def a_pair_is_drawn_at_its_own_gap():
    """One half laid 0.5 mm from the other is slid over to the pair's gap, corners and all, its ends where they were; not
    where something is in the way, and not through a point its own copper joins it at."""
    from tw import geom
    from tw.route import pairs as P, drurules
    ref = [("F.Cu", (0.0, 0.0), (20.0, 0.0), 0.2), ("F.Cu", (20.0, 0.0), (30.0, 10.0), 0.2), ("F.Cu", (30.0, 10.0), (30.0, 25.0), 0.2)]
    mine = [("F.Cu", (0.0, 0.7), (19.7, 0.7), 0.2), ("F.Cu", (19.7, 0.7), (29.3, 10.3), 0.2), ("F.Cu", (29.3, 10.3), (29.3, 25.0), 0.2)]

    def gaps(segs):
        out = []
        for _, a, b, w in segs:
            for k in range(20):
                q = (a[0] + (b[0] - a[0]) * k / 20, a[1] + (b[1] - a[1]) * k / 20)
                out.append((min(geom.seg_point_dist(q, x, y) for _, x, y, _ in ref) - 0.2, geom.dist(a, b) / 20))
        return out
    copper = P.Copper()
    for l, a, b, w in ref:
        copper.add(l, "seg", (a, b), w / 2, "D_N", 0.2)
    new, mm = P.pull_together(mine, ref, 0.15, copper, "D_P", "D_N", 0.2)
    g = gaps(new)
    assert mm > 40 and min(x for x, _ in g) > 0.1495 and sum(L for x, L in g if x < 0.152) > 0.93 * sum(L for _, L in g), (mm, new)
    ends = [q for _, a, b, _ in new for q in (a, b)]
    assert (0.0, 0.7) in ends and (29.3, 25.0) in ends                       # it starts and ends where it did
    assert not any(P._sharp([a, b, d]) for (_, a, b, _), (_, c, d, _) in zip(new, new[1:]) if geom.dist(b, c) < 1e-6)
    # a via of another net in the strip: that stretch stays out, nothing comes nearer to it than its clearance
    copper.add("F.Cu", "dot", (10.0, 1.4), 0.3, "GND", 0.2)
    copper.add("F.Cu", "dot", (24.0, 5.2), 0.02, "X", 0.2)
    new, mm = P.pull_together(mine, ref, 0.15, copper, "D_P", "D_N", 0.2)
    assert mm > 10 and all(geom.seg_point_dist((24.0, 5.2), a, b) >= 0.3199 for _, a, b, _ in new
                           if (a, b) not in [(m[1], m[2]) for m in mine]), new
    # a tap in the middle of the straight keeps its place on the line
    tapped = mine + [("F.Cu", (8.0, 0.7), (8.0, 3.0), 0.2)]
    new, mm = P.pull_together(tapped, ref, 0.15, P.Copper(), "D_P", "D_N", 0.2)
    assert mm and any(geom.dist(q, (8.0, 0.7)) < 1e-6 for l, a, b, _ in new for q in (a, b) if not (a[0] == b[0] == 8.0)), new
    # the gap itself: the board's rule for the class, else the class's own, never under a clearance the pair must keep too
    rule = lambda cond, **c: {"name": "r", "condition": cond, "constraints": [c]}
    gap = {"type": "diff_pair_gap", "min": "0.14mm", "opt": "0.15mm", "max": "0.2mm"}
    assert drurules.pair_gap([], "USB", 0.2) == 0.2 and drurules.pair_gap([], "USB", None) is None
    assert drurules.pair_gap([rule("A.inDiffPair('*') && A.NetClass == 'USB'", **gap)], "USB", 0.25) == 0.15
    assert drurules.pair_gap([rule("A.NetClass == 'USB'", type="clearance", min="0.3mm")], "USB", 0.2) == 0.3
    assert drurules.pair_gap([rule("A.NetClass == 'USB' && !AB.isCoupledDiffPair()", type="clearance", min="0.3mm")], "USB", 0.2) == 0.2


@test(needs=("kicad", "kpy"))
def routed_pairs_run_at_the_class_gap_and_pass_drc():
    from tw import kicad, geom
    from tw.board import Board
    from tw.route import driver
    p = fixture_copy("pairgap")
    r = driver.route(p, clear=True, live=False, log=lambda m: None)
    assert not r["summary"]["failed"], r["summary"]
    b = Board.load(p.pcb)
    P_, N_ = ([t for t in b.tracks if t.net.endswith(e)] for e in ("USB_D_P", "USB_D_N"))
    at = total = 0.0
    for t in P_:
        L = t.length()
        for k in range(20):
            q = (t.a[0] + (t.b[0] - t.a[0]) * (k + 0.5) / 20, t.a[1] + (t.b[1] - t.a[1]) * (k + 0.5) / 20)
            d = min([geom.seg_point_dist(q, u.a, u.b) - (u.w + t.w) / 2 for u in N_ if u.layer == t.layer], default=9)
            at, total = at + (L / 20 if d < 0.21 else 0), total + L / 20
    assert at > 14 and at > 0.45 * total, (at, total)            # the rest of it is on the far side of the pull-up
    d = kicad.drc(p.pcb, os.path.join(p.build, "drc.json"))
    assert not d["violations"] and not d["unconnected_items"], [v.get("description") for v in d["violations"]][:5]


@test(needs=("kicad", "kpy"))
def the_compiled_raster_is_the_plain_one():
    """What the C core stamps, claims and reads on the router's grid is, cell for cell, what the plain numpy does: tracks at
    any angle, vias, polygons, holes, several profiles and layers; and in a window, the same cells as on the whole board."""
    import random
    import numpy as np
    from tw.route import driver, router as R
    if not R._lib():
        return
    p = fixture_copy("raster")
    g = driver.GridRoute(p, log=lambda m: None).setup()
    B = g.B
    B.h2h, B.hole_cl = 0.25, 0.2
    B.__dict__.pop("_thr", None)
    Rt, core = g.Rt, R._LIB
    names = list(B.netcode)[:6]
    prof = next(iter(B.profiles))
    x0, y0, x1, y1 = B.x0, B.y0, B.x0 + B.nx * R.RES, B.y0 + B.ny * R.RES

    def work():
        rnd = random.Random(7)
        B.TA[...], B.VA[...] = -1, -1
        pt = lambda: (rnd.uniform(x0 - 1, x1 + 1), rnd.uniform(y0 - 1, y1 + 1))
        recs = []
        for k in range(120):
            net, layer, a, b = rnd.choice(names), rnd.choice(B.layers), pt(), pt()
            b = (a[0] + (b[0] - a[0]) * 0.2, a[1] + (b[1] - a[1]) * 0.2)
            kind = k % 4
            if kind == 0:
                B.stamp_track(net, layer, a, b, 0.25)
            elif kind == 1:
                B.stamp_via(net, a, 0.6, None if k % 8 else [layer], 0.3)
            elif kind == 2:
                w, h = rnd.uniform(0.3, 3), rnd.uniform(0.3, 3)
                B.stamp(net, "Default", [layer], "poly", [(a[0], a[1]), (a[0] + w, a[1] + 0.3), (a[0] + w, a[1] + h), (a[0] + 0.2, a[1] + h)])
            else:
                B.stamp("", "Default", [layer], "poly", [a, (a[0] + 1, a[1]), (a[0] + 1, a[1] + 2)], via_only=True, block_all_vias=True, extra=0.05, bare=True)
            recs.append({"net": net, "profile": prof, "segments": [(layer, a, b, 0.25)], "vias": [(a, 0.6, 0.3)] if k % 3 == 0 else []})
        Rt.occ_start()
        for r in recs:
            Rt._occ(r, 1)
        for r in recs[::2]:
            Rt._occ(r, -1)
        return [B.TA.copy(), B.VA.copy(), Rt.occ_t.copy(), Rt.occ_v.copy()] + list(B.legal(names[0], prof))
    fast = work()
    R._LIB = False
    try:
        slow = work()
    finally:
        R._LIB = core
    for i, (a, b) in enumerate(zip(fast, slow)):
        assert (a == b).all(), (i, int((a != b).sum()), a.size)
    rnd = random.Random(5)                                    # paths pulled tight: the same corners either way
    for _ in range(300):
        free = np.array([rnd.random() > 0.004 for _ in range(B.N)], np.uint8) if _ % 30 == 0 else free
        j, i = rnd.randrange(60, B.ny - 60), rnd.randrange(60, B.nx - 60)
        pts, d = [(j, i)], rnd.randrange(8)
        for _k in range(rnd.randrange(3, 50)):
            d = (d + rnd.choice((0, 0, 0, 1, 7))) % 8
            dx, dy = R.DIRS[d]
            pts.append((pts[-1][0] + dy, pts[-1][1] + dx))
        for q in pts:
            free[q[0] * B.nx + q[1]] = 1
        a = Rt._pull_tight(free, pts)
        R._LIB = False
        try:
            b = Rt._pull_tight(free, pts)
        finally:
            R._LIB = core
        assert a == b, (a, b, pts)
    fast = B.legal(names[0], prof)
    win = (20, 90, 30, 140)
    lt, lv = B.legal(names[0], prof, win=win)
    at = np.zeros((B.ny, B.nx), bool)
    at[win[0]:win[1], win[2]:win[3]] = True
    assert (lt[:, at.ravel()] == fast[0][:, at.ravel()]).all() and (lv[at.ravel()] == fast[1][at.ravel()]).all()
    assert not lt[:, ~at.ravel()].any() and not lv[~at.ravel()].any()


@test()
def the_search_finds_the_cheapest_way():
    """The C search against a plain Dijkstra on small random grids -- walls, prices, vias, layers with a direction: a way is
    found exactly when there is one; it costs what the cheapest costs, or a few per cent more where the search settles for
    that; no turn is sharper than a right angle and no diagonal cuts a corner."""
    import ctypes, heapq, random
    import numpy as np
    from tw.route import router as R
    L = R._lib()
    if not L:
        return
    DX, DY = (1, 1, 0, -1, -1, -1, 0, 1), (0, 1, 1, 1, 0, -1, -1, -1)
    b45, b90, via = 40.0, 140.0, 300.0

    def step(l, d, c, fac):
        k = (19.0 if d & 1 else 10.0) * fac[l][0] * (fac[l][1] if d not in (0, 4) else 1) * (fac[l][2] if d not in (2, 6) else 1)
        return k + c * (1.9 if d & 1 else 1.0)

    def around(l, j, i, d, lt, lv, cc, fac, nl):
        for e in range(8):
            t = (e - d) % 8 if d != 8 else 0
            nj, ni = j + DY[e], i + DX[e]
            if t in (3, 4, 5) or not lt[l, nj, ni] or (e & 1 and not (lt[l, j, ni] and lt[l, nj, i])):
                continue
            yield (l, nj, ni, e), step(l, e, cc[l, nj, ni], fac) + (0 if t == 0 else b45 if t in (1, 7) else b90)
        if lv[j, i]:
            for m in range(nl):
                if m != l and lt[m, j, i]:
                    yield (m, j, i, 8), via + cc[m, j, i]

    def dijkstra(src, tgt, *grid):
        best, h, t = {}, [(0.0, (l, j, i, 8)) for l, j, i in src], set(tgt)
        while h:
            g, s = heapq.heappop(h)
            if s in best:
                continue
            best[s] = g
            if s[:3] in t:
                return g
            for n, c in around(*s, *grid):
                if n not in best:
                    heapq.heappush(h, (g + c, n))
        return None

    rnd, ways = random.Random(11), 0
    for k in range(60):
        nl, ny, nx = rnd.choice((1, 2, 3)), 34, 38
        rs = np.random.RandomState(k)
        lt = (rs.rand(nl, ny, nx) > rnd.choice((0.0, 0.15, 0.3))).astype(np.uint8)
        lt[:, 0], lt[:, -1], lt[:, :, 0], lt[:, :, -1] = 0, 0, 0, 0
        lv = (lt.all(axis=0) & (rs.rand(ny, nx) > 0.3)).astype(np.uint8)
        cc = (rs.rand(nl, ny, nx) * rnd.choice((0.0, 20.0, 400.0)) * (rs.rand(nl, ny, nx) > 0.5)).astype(np.float32)
        fac = [(rnd.choice((1.0, 1.2)), rnd.choice((1.0, 1.12)), rnd.choice((1.0, 1.12))) for _ in range(nl)]
        spot = lambda: (rnd.randrange(nl), rnd.randrange(2, ny - 2), rnd.randrange(2, nx - 2))
        src, tgt = [spot() for _ in range(3)], [spot() for _ in range(2)]
        for l, j, i in src + tgt:
            lt[l, j, i] = 1
        want = dijkstra(src, tgt, lt, lv, cc, fac, nl)
        N, idx = nx * ny, lambda q: q[0] * nx * ny + q[1] * nx + q[2]
        mask = np.zeros(nl * N, np.uint8)
        mask[[idx(q) for q in tgt]] = 1
        out, f = np.zeros(20000, np.int32), np.array(fac, np.float32)
        col = lambda a: np.ascontiguousarray(f[:, a])
        js, is_ = [q[1] for q in tgt], [q[2] for q in tgt]
        s_ = np.array([idx(q) for q in src], np.int32)
        flat = cc.reshape(-1).copy()
        n = L.astar(nx, ny, nl, lt.reshape(-1).copy(), lv.reshape(-1).copy(), flat.ctypes.data, None, s_, len(s_), mask, min(is_), max(is_),
                    min(js), max(js), 1, nx - 2, 1, ny - 2, b45, b90, via, col(0), col(1), col(2), 1.0, 1, 10 ** 7, out, 20000)
        assert (n > 0) == (want is not None), (k, n, want)
        if n <= 0:
            continue
        ways += 1
        p = [(int(v) // N, int(v) % N // nx, int(v) % N % nx) for v in out[:n]]
        assert p[0] in src and p[-1] in tgt, (k, p[0], p[-1])
        g, s = 0.0, (*p[0], 8)
        for q in p[1:]:
            hit = [(m, c) for m, c in around(*s, lt, lv, cc, fac, nl) if m[:3] == q]
            assert hit, (k, s, q)
            s, g = hit[0][0], g + hit[0][1]
        assert want - 0.5 <= g <= want * 1.001 + 9, (k, g, want)      # grids this small never need the shortcut
    assert ways > 30, ways


WALLED = """(kicad_pcb (version 20240108) (generator "test")
  (general (thickness 1.6))
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (36 "B.SilkS" user) (37 "F.SilkS" user) (38 "B.Mask" user) (39 "F.Mask" user) (44 "Edge.Cuts" user))
  (setup (pad_to_mask_clearance 0))
  (net 0 "") (net 1 "A") (net 2 "W1") (net 3 "W2")
  %s
  (segment (start 10 0.8) (end 10 19.2) (width 0.25) (layer "F.Cu") (net 2))
  (segment (start 11 0.8) (end 11 19.2) (width 0.25) (layer "B.Cu") (net 3))
  (gr_rect (start 0 0) (end 20 20) (stroke (width 0.1) (type solid)) (fill no) (layer "Edge.Cuts"))
)
"""


@test(needs=("kicad", "kpy"))
def a_net_walled_in_by_tracks_gets_in_by_moving_them():
    """A net between two halves of a board, cut in two by one track on each layer from edge to edge: nothing gets through while
    they stay. The route moves the track in the way (it hops to the other layer and back), joins the net and says so; KiCad finds
    everything connected and nothing too close. A net its own neighbours' pads close in is left alone with the reason."""
    from tw import kicad
    from tw.route import driver, room
    p = fixture_copy("walled")
    pad = lambda ref, x, y, n, net, kind="thru_hole circle", s=0.6: (
        f'(footprint "T:{ref}" (layer "F.Cu") (at {x} {y}) (property "Reference" "{ref}" (at 0 0) (layer "F.SilkS") hide) '
        f'(pad "1" {kind} (at 0 0) (size {s} {s}) ' + ('(drill 0.3) (layers "*.Cu" "*.Mask")' if "thru" in kind else '(layers "F.Cu" "F.Mask")') + f' (net {n} "{net}")))')
    pads = [pad("P1", 3, 10, 1, "A", "smd rect"), pad("P2", 17, 10, 1, "A", "smd rect"), pad("P3", 10, 0.8, 2, "W1"), pad("P4", 10, 19.2, 2, "W1"),
            pad("P5", 11, 0.8, 3, "W2"), pad("P6", 11, 19.2, 3, "W2")]
    with open(p.pcb, "w") as f:
        f.write(WALLED % "\n  ".join(pads))
    said = []
    s_ = driver.route(p, live=False, log=said.append, minutes=2)["summary"]
    assert not s_["failed"] and s_.get("moved_for") == {"A": ["W1"]} or s_.get("moved_for", {}).get("A"), ({k: s_.get(k) for k in ("nets", "routed", "failed", "moved_for", "tracks", "halted")}, said[-6:])
    assert any("joined after moving" in m for m in said), said
    d = kicad.drc(p.pcb, os.path.join(p.build, "drc.json"))
    close = [(v["type"], v["description"][-60:], [(i["description"][:40], i["pos"]) for i in v["items"]]) for v in d["violations"] if v["type"] in ("clearance", "shorting_items", "tracks_crossing", "hole_clearance")]
    assert not close and not d["unconnected_items"], (close, d["unconnected_items"])
    ring = [pad(f"R{i}", 3 + 1.1 * math.cos(i * math.pi / 5), 10 + 1.1 * math.sin(i * math.pi / 5), 0, "", s=0.6) for i in range(10)]
    with open(p.pcb, "w") as f:
        f.write(WALLED % "\n  ".join(pads + ring))
    res = room.open_up(p, ["A"], minutes=1, live=False, log=lambda m: None)
    assert not res["done"] and "close every way" in res["left"]["A"], res
