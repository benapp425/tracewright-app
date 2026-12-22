"""The design checks: a planted fault for each, what they examined, design limits, simulation, golden results."""
from kit import *


@test(needs=("kicad", "kpy"))
def checks_selftest_catches_every_planted_fault():
    import io, contextlib
    from tw.checks import selftest
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = selftest.main()
    assert rc == 0, buf.getvalue()[-2000:]


@test(needs=("kicad",))
def fixture_passes_its_checks():
    from tw.checks.runner import run_all
    p = fixture_copy("checks")
    res = run_all(p, offline=True)
    crashed = [c["id"] for c in res["checks"] if c["status"] == "error"]
    assert not crashed, crashed
    assert res["counts"]["error"] == 0, [f["message"] for c in res["checks"] for f in c["findings"] if f["severity"] == "error"]


@test(needs=("kicad",))
def every_check_says_what_it_examined():
    """A pass means something was checked: on the demo board every built-in check either names what it
    looked at ("1 regulator (U1)") or is n/a with the reason; waived findings are counted by severity."""
    from tw.checks import runner, load_all, REGISTRY
    p = fixture_copy("scopes")
    res = runner.run_all(p, offline=True, write=True)
    builtin = {c.id for c in load_all()}
    bare = [c["id"] for c in res["checks"] if c["id"] in builtin and c["status"] in ("pass", "warn", "fail") and not c.get("scope")]
    assert not bare, f"checks that pass without saying what they examined: {bare}"
    silent = [c["id"] for c in res["checks"] if c["status"] == "skipped" and not c.get("reason")]
    assert not silent, silent
    by = {c["id"]: c for c in res["checks"]}
    assert by["lessons.usb_c"]["scope"].startswith("1 USB-C receptacle"), by["lessons.usb_c"]
    assert by["lessons.rpi_ffc"].get("na") and "camera" in by["lessons.rpi_ffc"]["reason"], by["lessons.rpi_ffc"]
    assert set(res["waived"]) == {"error", "warning", "info"}
    md = open(os.path.join(p.build, "readiness.md")).read()
    assert "n/a: Raspberry Pi camera FFC numbering (no 15- or 22-pin camera FFC connector)" in md, md[:800]
    txt = runner.summary_text(res)
    assert "USB-C receptacle" in txt


@test(needs=("kicad",))
def design_limits_held_against_the_board():
    """The requirements' Advanced limits: values are cleaned (sizes and ranges as pairs, choices from their
    list), unset ones are left to Claude, Claude hears the ones set, and req.limits holds the board to them:
    size either way round, layers, part heights from the 3D models, temperature ratings from LCSC data."""
    from tw import constraints
    from tw.checks import runner
    assert constraints.validate({"max_size_mm": "45 x 90", "temp_c": [60, -20], "layers": "4", "finish": "enig"}) == \
        {"max_size_mm": [45, 90], "temp_c": [-20, 60], "layers": 4, "finish": "ENIG"}
    for bad in ({"layers": 3}, {"max_height_mm": -1}, {"max_size_mm": [45]}, {"nope": 1}):
        try:
            constraints.validate(bad)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass
    cfg = {}
    assert constraints.merge(cfg, {"max_height_mm": 9, "layers": 2}) == {"max_height_mm": 9, "layers": 2}
    assert constraints.merge(cfg, {"max_height_mm": None}) == {"layers": 2} and constraints.describe(cfg).startswith("Hard limits")
    assert constraints.describe({}) == ""
    p = fixture_copy("limits")
    res = runner.run_all(p, only=["req.limits"], offline=True, write=False)
    assert res["checks"][0].get("na"), res["checks"][0]                     # nothing set: Claude decides
    cfg = json.load(open(os.path.join(p.root, "tracewright.json")))
    from tw.board import Board
    w, hgt = Board.load(p.pcb).size()
    cfg["constraints"] = {"max_size_mm": [round(hgt) + 1, round(w) + 1], "layers": 4, "max_height_mm": 1.0}
    json.dump(cfg, open(os.path.join(p.root, "tracewright.json"), "w"))
    res = runner.run_all(env.Project(p.root), only=["req.limits"], offline=True, write=False)
    c = res["checks"][0]
    msgs = [f["message"] for f in c["findings"]]
    assert not any("the board is" in m and "limit" in m for m in msgs), msgs        # fits turned round
    assert any("2 copper layers" in m for m in msgs), msgs
    assert any("stands" in m and "tall" in m for m in msgs), msgs                  # something is taller than 1 mm
    assert "limits: size, layers, height" in (c.get("scope") or ""), c


@test(needs=("kicad",))
def project_checks_load_reload_and_stay_in_their_project():
    from tw.checks.runner import run_all
    p = fixture_copy("projchecks")
    other = fixture_copy("projchecks_other")
    d = os.path.join(p.root, "design", "checks")
    os.makedirs(d, exist_ok=True)
    src = """from tw.checks import check, Finding

@check("project.u2_vcc", "U2 pin 8 is VCC (ATtiny85 data sheet)", "Parts & BOM", needs=("netlist",))
def u2_vcc(ctx):
    got = ctx.netlist.pin_name("U2", "8")
    return [] if got == "WANT" else [Finding("project.u2_vcc", "error", f"U2 pin 8 is {got!r}")]
"""
    with open(os.path.join(d, "u2.py"), "w") as f:
        f.write(src.replace("WANT", "VCC"))
    res = run_all(p, only=["project.u2_vcc"], offline=True)
    assert [c["status"] for c in res["checks"] if c["id"] == "project.u2_vcc"] == ["pass"], res["checks"]
    time.sleep(1.1)                                      # a new file time
    with open(os.path.join(d, "u2.py"), "w") as f:
        f.write(src.replace("WANT", "GND"))              # a planted fault in the check's own table
    res = run_all(p, only=["project.u2_vcc"], offline=True)
    assert [c["status"] for c in res["checks"] if c["id"] == "project.u2_vcc"] == ["fail"], res["checks"]
    res = run_all(other, only=["project.*"], offline=True)
    assert not any(c["id"] == "project.u2_vcc" for c in res["checks"]), "another project's check ran"


@test()
def check_runner_time_limits_stop_and_not_applicable():
    """A hung check is reported as timed out (never a pass), a check with nothing to look at as n/a,
    and a stopped run skips what is left; each check reports when it starts."""
    import threading
    from tw.checks import Check, NotApplicable, run, STOPPED, Finding

    class Ctx:
        def __init__(self):
            self.stop, self.abandoned = threading.Event(), []
        def stopped(self): return self.stop.is_set()
        def setting(self, k, d=None): return d
        def waivers(self): return {}
        def available(self, n): return True
        def inputs_summary(self): return {}
    slow = Check("t.slow", "slow", "Test", lambda ctx: time.sleep(5) or [], (), "", timeout=0.4)
    na = Check("t.na", "n/a", "Test", lambda ctx: (_ for _ in ()).throw(NotApplicable("no relays here")), (), "")
    ok = Check("t.ok", "ok", "Test", lambda ctx: [Finding("t.ok", "warning", "look at this")], (), "")
    seen = []
    t0 = time.time()
    res = run(Ctx(), [slow, na, ok], lambda c, r: seen.append((c.id, r["status"])))
    by = {c["id"]: c for c in res["checks"]}
    assert time.time() - t0 < 3, time.time() - t0
    assert by["t.slow"]["status"] == "error" and "timed out" in by["t.slow"]["findings"][0]["message"], by["t.slow"]
    assert by["t.na"]["status"] == "skipped" and by["t.na"].get("na") and "no relays" in by["t.na"]["reason"], by["t.na"]
    assert by["t.ok"]["status"] == "warn"
    assert ("t.slow", "running") in seen and ("t.ok", "running") in seen, seen
    ctx = Ctx()
    threading.Timer(0.3, ctx.stop.set).start()
    slow2 = Check("t.slow2", "slow", "Test", lambda ctx: time.sleep(5) or [], (), "", timeout=10)
    t0 = time.time()
    res = run(ctx, [slow2, ok], None)
    assert time.time() - t0 < 2, time.time() - t0
    assert [c["reason"] for c in res["checks"]] == [STOPPED, STOPPED], res["checks"]


@test(needs=("kicad",))
def supply_rails_named_fed_and_fused():
    """Rails are found by name (V3V3, P12V, USB_VBUS), by the IC pins they feed and through fuses;
    control and sense nodes named after a rail (V3V3_FB, SD_PWR_ON) are not rails."""
    from tw.checks.context import Context
    from tw.checks.power import rail_voltage, fuse_amps
    p = fixture_copy("rails")
    ctx = Context(p)
    nl = ctx.netlist
    add = {("U9", "1"): "V3V3", ("U9", "2"): "V3V3_FB", ("J9", "1"): "USB_VBUS", ("J9", "2"): "P12V", ("F9", "1"): "P12V",
           ("F9", "2"): "LOGIC12_FUSED", ("J9", "3"): "Net-(J201D-SD_PWR_ON)", ("J9", "4"): "SENS3V3"}
    for (r, n), net in add.items():
        nl.pin[(r, n)] = net
        nl.nets.setdefault(net, []).append((r, n))
        nl.pin_info[(r, n)] = {"name": "VDD" if (r, n) == ("U9", "1") else "", "type": "power_in" if (r, n) == ("U9", "1") else "passive"}
    nl.parts["F9"] = {"value": "1A", "footprint": "Fuse", "fields": {}, "dnp": False, "in_bom": True}
    rails = ctx.power_nets()
    assert {"V3V3", "USB_VBUS", "P12V", "LOGIC12_FUSED", "SENS3V3", "+3V3", "+5V"} <= rails, sorted(rails)
    assert not {"V3V3_FB", "Net-(J201D-SD_PWR_ON)", "GND"} & rails, sorted(rails)
    assert [rail_voltage(n) for n in ("V3V3", "P12V", "VIN_12V", "+1V8", "USB_VBUS", "CM5_1.8V", "LOGIC_VIN")] == \
        [3.3, 12.0, 12.0, 1.8, 5.0, 1.8, None]
    assert fuse_amps({"value": "500mA"}) == 0.5 and fuse_amps({"value": "10A"}) == 10 and fuse_amps({"value": "PTC"}) is None


@test()
def design_rules_validation_and_save():
    """The DRU validator catches what KiCad would silently drop the whole file for; saving refuses a
    broken file, writes a good one, and leaves the .kicad_pro untouched when nothing changed there."""
    from tw import dru
    rules, probs = dru.check('(version 1)\n(rule "a"\n  (constraint clearanc (min 0.2mm))\n  (condition "A.NetClass == \'Power\'"))\n')
    assert probs and any("clearanc" in x["message"] for x in probs) and probs[0]["line"] == 3, probs
    rules, probs = dru.check('(version 1)\n(rule "a"\n  (constraint clearance (min 0.2mm))\n  (condition "A.NetClass == \'Power\'"))\n')
    assert not [x for x in probs if x["severity"] == "error"] and len(rules) == 1, probs
    rules, probs = dru.check('(version 1)\n(rule "a" (constraint track_width (min 0.2mm) (max 0.1mm)))\n')
    assert probs, "min above max"


@test(needs=("kicad",))
def design_rules_kicad_probe_and_rules_api():
    from tw import dru
    from tracewright import rules as rulelib
    p = fixture_copy("rules")
    ok, why = dru.kicad_accepts(p.pcb, '(version 1)\n(rule "w" (constraint track_width (min 0.15mm)))\n')
    assert ok, why
    ok, why = dru.kicad_accepts(p.pcb, '(version 1)\n(rule "w" (constraint track_widht (min 0.15mm)))\n')
    assert not ok
    from tracewright.projects import ProjectStore
    st = ProjectStore().import_copy(FIXTURE, "Rules API demo")
    s = rulelib.state(st.tw, None, None)
    assert s["constraints"] and "dru" in s
    pro_before = open(st.tw.pro).read()
    good, msgs = rulelib.save(st.tw, {"dru": '(version 1)\n(rule "w" (constraint track_width (min 0.15mm)))\n'})
    assert good, msgs
    assert open(st.tw.pro).read() == pro_before
    bad, msgs = rulelib.save(st.tw, {"dru": '(version 1)\n(rule "w" (constraint trak_width (min 0.15mm)))\n'})
    assert not bad and msgs


@test(needs=("kicad",))
def simulation_and_regulator_heat_as_evidence():
    """Simulation with KiCad's own ngspice, each run in a process of its own: an operating point (a divider), a
    transient (an RC at one time constant: 63 %), an AC sweep (its -3 dB point at 1/(2 pi RC)); a broken netlist is
    reported, not a crash. Claude's simulate tool keeps the netlist, waveforms, plot and result in docs/sim, judges
    its pass criterion and records it as the requirement's evidence; run again (the app, ./tw sim) after the netlist
    changes, the evidence follows; removed, it goes. The regulators' heat (power.thermal, worked out at the top of the
    operating range) is evidence for the temperature requirements."""
    import math
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import agent_tools, signoff
    from tw import sim, cli as twcli
    from tw.checks import runner
    assert sim.library(), "no libngspice in KiCad"
    r = sim.run("divider\nV1 in 0 DC 10\nR1 in mid 10k\nR2 mid 0 10k\n.op\n.end\n", ["v(mid)", "i(v1)"])
    assert r["ok"] and abs(sim.summary(r, "v(mid)")["final"] - 5.0) < 1e-6, r
    assert abs(sim.summary(r, "i(v1)")["final"] + 0.5e-3) < 1e-9, sim.summary(r, "i(v1)")
    r = sim.run("rc\nV1 in 0 PULSE(0 10 0 1n 1n 1 2)\nR1 in out 1k\nC1 out 0 1u\n.tran 10u 5m\n.end\n", ["v(out)"])
    assert r["ok"] and r["scale"] == "time" and abs(sim.at(r, "v(out)", 1e-3) - 6.321) < 0.06, sim.at(r, "v(out)", 1e-3)
    lowpass = "lowpass\nV1 in 0 AC 1\nR1 in out 1k\nC1 out 0 {c}\n.ac dec 50 10 1meg\n.end\n"
    r = sim.run(lowpass.format(c="100n"), ["v(out)"])
    fc = 1 / (2 * math.pi * 1e3 * 100e-9)
    assert r["ok"] and r["scale"] == "frequency" and abs(sim.corner(r, "v(out)") - fc) / fc < 0.01, sim.corner(r, "v(out)")
    bad = sim.run("broken\nR1 a\nX9 q w nosuchmodel\n.op\n.end\n", ["v(a)"])
    assert not bad["ok"] and bad.get("error"), bad
    pid = ProjectStore().import_copy(FIXTURE, "Sim demo").id

    async def go():
        webapp = make_app()
        app = webapp["app"]
        async with TestClient(TestServer(webapp)) as c:
            rt = app.rt(pid)
            p = rt.p
            p.cfg["constraints"] = {"temp_c": [-20, 70]}
            p.cfg["nets"]["+3V3"]["current"] = 0.2
            p.save()
            with open(os.path.join(p.root, "docs", "requirements.md"), "w") as f:
                f.write("# Requirements\n\n- Battery sense filter: corner between 1 kHz and 2 kHz\n- Survives a hot car\n- USB-C power\n")
            T = {t.name: t.handler for t in agent_tools.tool_list(rt, app)}
            ask = {"netlist": lowpass.format(c="100n"), "probes": ["v(out)"], "name": "sense filter",
                   "check": {"probe": "v(out)", "corner": {"min": 1000, "max": 2000}}, "requirement": "r1", "label": "Battery sense RC filter"}
            out = await T["simulate"]({**ask, "requirement": "r9"})
            assert out.get("is_error") and "no requirement r9" in out["content"][0]["text"], out
            out = await T["simulate"](ask)
            txt = out["content"][0]["text"]
            assert not out.get("is_error") and "PASS: v(out) -3 dB at 15" in txt and "recorded for r1" in txt, txt
            d = os.path.join(p.root, "docs", "sim")
            assert all(os.path.exists(os.path.join(d, "sense-filter." + e)) for e in ("cir", "csv", "svg", "json")), os.listdir(d)
            assert open(os.path.join(d, "sense-filter.csv")).readline().strip() == "frequency,v(out)"
            ev = lambda rid: next(r_ for r_ in signoff.status(p)["requirements"] if r_["id"] == rid)["evidence"]
            e = [x for x in ev("r1") if x["kind"] == "sim"]
            assert len(e) == 1 and e[0]["status"] == "ok" and e[0]["label"].startswith("Battery sense RC filter (PASS") and e[0]["ref"] == "docs/sim/sense-filter.cir", e
            items = (await (await c.get(f"/api/projects/{pid}/sims")).json())["items"]
            assert [x["name"] for x in items] == ["sense-filter"] and items[0]["status"] == "ok" and items[0]["files"]["svg"] == "sense-filter.svg", items
            # the netlist changes (a bigger capacitor: the corner falls to 340 Hz): run again, the evidence follows
            with open(os.path.join(d, "sense-filter.cir"), "w") as f:
                f.write(lowpass.format(c="470n"))
            info = await (await c.post(f"/api/projects/{pid}/sims/sense-filter", json={"action": "run"})).json()
            assert info["status"] == "fail" and info["check"].startswith("FAIL: v(out) -3 dB at 33"), info
            e = [x for x in ev("r1") if x["kind"] == "sim"]
            assert e[0]["status"] == "fail" and "(FAIL: v(out) -3 dB at 33" in e[0]["label"] and e[0]["label"].count("(PASS") == 0, e
            cwd = os.getcwd()
            os.chdir(p.root)
            try:
                assert twcli.main(["sim", "docs/sim/sense-filter.cir"]) == 1             # still failing, in place
                with open(os.path.join(d, "sense-filter.cir"), "w") as f:
                    f.write(lowpass.format(c="100n"))
                assert twcli.main(["sim", "docs/sim/sense-filter.cir"]) == 0
            finally:
                os.chdir(cwd)
            assert json.load(open(os.path.join(d, "sense-filter.json")))["status"] == "ok"
            assert (await c.post(f"/api/projects/{pid}/sims/nope", json={"action": "run"})).status == 404
            r_ = await (await c.post(f"/api/projects/{pid}/sims/sense-filter", json={"action": "delete"})).json()
            assert r_["evidence"] == 1 and not os.listdir(d) and not [x for x in ev("r1") if x["kind"] == "sim"], (r_, os.listdir(d))
            # the regulator's heat, at the top of the operating range, for the temperature requirements
            res = runner.run_all(p.tw, only=["power.thermal"], offline=True, write=True)
            th = next(x for x in res["checks"] if x["id"] == "power.thermal")
            m = th["measured"][0]
            assert m["ref"] == "U1" and m["ambient"] == 70 and m["hot"] and abs(m["watts"] - 0.34) < 0.01 and m["status"] == "ok", th
            heat = [x for x in ev("lim:temp_c") if x["ref"] == "power.thermal"]
            assert len(heat) == 1 and heat[0]["kind"] == "calc" and "U1 drops 5 V to 3.3 V at 0.2 A: 0.34 W, about 90 °C" in heat[0]["label"] \
                and "70 °C air, the top of the operating range" in heat[0]["label"], heat
            assert [x for x in ev("r2") if x["ref"] == "power.thermal"] and not [x for x in ev("r3") if x["ref"] == "power.thermal"]
            rt.stop()
    asyncio.run(go())


SYNTH_TRACK = """(kicad_pcb (version 20240108) (generator "tw-test")
  (general (thickness 1.6))
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup (pad_to_mask_clearance 0))
  (net 0 "")
  (net 1 "VCC")
  (footprint "T:PAD" (layer "F.Cu") (at 2 5)
    (property "Reference" "J1" (at 0 0 0) (layer "F.SilkS"))
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net 1 "VCC")))
  (footprint "T:PAD" (layer "F.Cu") (at 28 5)
    (property "Reference" "U1" (at 0 0 0) (layer "F.SilkS"))
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net 1 "VCC")))
  (segment (start 2 5) (end 28 5) (width 0.5) (layer "F.Cu") (net 1))
  (gr_rect (start 0 0) (end 30 10) (layer "Edge.Cuts") (width 0.1))
)
"""


@test(needs=("kicad",))
def simulation_of_the_board_as_laid_out():
    """The Simulate tab's physics, each against what it must give: the voltage drop along one straight track as Ohm's
    law has it, the demo's +3V3 drop and a hot spot only when the track is overloaded; the heat a part gives off all
    leaving through the board's faces; a return current round a gap; reflections (a fast edge rings, a series resistor
    tames it, an I2C edge does not); crosstalk; a rail's impedance against its target; a block of the schematic in
    ngspice against the RC charge. The endpoints and Claude's tool give the same."""
    import types
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import agent_tools
    from tw import fields, sigint, blocksim, sim
    from tw.board import Board
    from tw.checks.context import Context
    d = os.path.join(TMP, "synth")
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "s.kicad_pcb"), "w").write(SYNTH_TRACK)
    b = Board.load(os.path.join(d, "s.kicad_pcb"))
    ctx = types.SimpleNamespace(board=b, netlist=None, cfg={}, setting=lambda k, dflt=None: dflt, available=lambda x: True,
                                ground_nets=lambda: set(), power_nets=lambda: {"VCC"})
    r = fields.ir_drop(ctx, "VCC", amps=1.0, loads={"U1": 1.0}, source="J1.1")
    ohm = 1.72e-5 * 24 / (0.5 * 0.035) * 1000                    # the 24 mm between the pads, mV at 1 A
    assert ohm <= r["loads"][0]["drop_mv"] <= ohm * 1.06, (r["loads"], ohm)
    assert abs(r["max_density"] - 2.0) < 0.15, r["max_density"]  # 1 A in 0.5 mm

    p = fixture_copy("simulate")
    ctx = Context(p, offline=True)
    r = fields.ir_drop(ctx, "+3V3", amps=0.5)
    assert {x["ref"] for x in r["loads"]} == {"J2", "U2"} and 10 < max(x["drop_mv"] for x in r["loads"]) < 60 and not r["hot"], r["lines"]
    assert any("assumed" in l for l in r["lines"]) is False and r["source"] == "U1.2", r["lines"]
    r = fields.ir_drop(ctx, "+3V3", amps=1.5)
    assert r["hot"] and "widen it" in r["hot"][0]["text"], r["hot"]
    h = fields.heat(ctx, [{"ref": "U1", "watts": 0.5, "why": "test"}])
    F = h["frame"]
    rise = sum((v - h["ambient"]) for row in h["grid"] for v in row if v is not None)
    out = rise * 2 * fields.AIR["still"] * (F["cell"] * 1e-3) ** 2
    assert abs(out - 0.5) < 0.01 and h["parts"][0]["ref"] == "U1" and h["max_c"] > h["ambient"] + 5, (out, h["parts"][:2])
    rp = sigint.return_paths(ctx, "USB_D_P")
    assert any("over GND on B.Cu" in l for l in rp["lines"]) and not rp["gaps"], rp["lines"]
    from tw.pcb import client                                   # a slot in the ground under it: the return goes round
    assert client.apply(p, [{"op": "rule_area", "name": "slot", "layers": ["B.Cu"], "polygon": [[115, 102.5], [117, 102.5], [117, 109], [115, 109]],
                             "no_tracks": False, "no_vias": False, "no_pour": True}, {"op": "fill"}], live="off")["ok"]
    rp = sigint.return_paths(Context(env.Project(p.root), offline=True), "USB_D_P")
    assert any(g.get("detour") and g["loop"] > 0 for g in rp["gaps"]), rp["lines"]
    assert sigint.edge(ctx, "I2C_SDA")[0] == 100.0 and sigint.edge(ctx, "USB_D_P")[0] == 4.0
    slow = sigint.reflections(ctx, "I2C_SDA")
    assert slow["result"]["overshoot_pct"] < 2 and slow["svg"].startswith("<svg"), slow["result"]
    fast = sigint.reflections(ctx, "USB_D_P", rise_ns=0.3)
    assert fast["route"]["receiver"] == "R6.2" and fast["result"]["overshoot_pct"] > 20, fast["result"]
    assert fast["fix"] and fast["fix"]["result"]["overshoot_pct"] < 5 and "series" in fast["lines"][-1], fast["lines"]
    xt = sigint.crosstalk(ctx, "USB_D_P")
    assert "CC1" in [n["net"] for n in xt["neighbours"]], xt["lines"]
    pd = sigint.pdn(ctx, "+3V3")
    assert {c["ref"] for c in pd["caps"]} == {"C2", "C3", "C4"} and pd["ok"] and pd["svg"].startswith("<svg"), pd["lines"]
    pd = sigint.pdn(ctx, "+3V3", step=20)
    assert not pd["ok"] and any("above the target" in l for l in pd["lines"]), pd["lines"]
    cm = sigint.cap_model("100n", "Capacitor_SMD:C_0402_1005Metric")
    assert abs(cm[0] - 100e-9) < 1e-15 and cm[1] == 0.02 and abs(cm[2] - 0.45e-9) < 1e-15, cm
    info = blocksim.run(p, "sda-rise", ["R8", "U2"], sources=[{"net": "+3V3", "kind": "step", "v": 3.3}],
                        extra=[{"kind": "C", "net": "I2C_SDA", "value": "100p"}], analysis={"kind": "tran", "stop": 3e-6}, probes=["I2C_SDA"])
    assert info["status"] != "error" and any("U2 left out" in n for n in info["notes"]), info
    res = sim.run(open(os.path.join(p.root, "docs", "sim", "sda-rise.cir")).read(), ["v(i2c_sda)"])
    assert abs(sim.at(res, "v(i2c_sda)", 4.7e-7) - 3.3 * (1 - math.exp(-1))) < 0.02

    pid = ProjectStore().import_copy(FIXTURE, "Simulate demo").id

    async def go():
        webapp = make_app()
        app = webapp["app"]
        async with TestClient(TestServer(webapp)) as c:
            rt = app.rt(pid)
            js = await (await c.get(f"/api/projects/{pid}/simulate")).json()
            assert "+3V3" in [x["net"] for x in js["rails"]] and js["signals"][0]["kind"], js
            r = await c.post(f"/api/projects/{pid}/simulate/drop", json={"net": "+3V3", "amps": 0.5})
            body = await r.json()
            assert r.status == 200 and body["layers"]["F.Cu"] and body["frame"]["nx"] > 10, body.get("lines")
            assert json.load(open(os.path.join(rt.p.tw.build, "sim", "drop.json")))["lines"][0].startswith("+3V3")
            assert (await c.post(f"/api/projects/{pid}/simulate/pdn", json={"net": "+3V3"})).status == 200
            assert (await c.post(f"/api/projects/{pid}/simulate/bogus", json={})).status == 404
            assert (await c.post(f"/api/projects/{pid}/simulate/drop", json={"net": "NOPE"})).status == 422
            T = {t.name: t.handler for t in agent_tools.tool_list(rt, app)}
            out = (await T["board_sim"]({"kind": "signal", "net": "USB_D_P", "rise_ns": 0.3}))["content"][0]["text"]
            assert "overshoot" in out and "impedance along the route" in out and "series" in out, out
            out = (await T["board_sim"]({"kind": "heat", "sources": [{"ref": "U1", "watts": 0.5, "why": "test"}]}))["content"][0]["text"]
            assert "hottest spot" in out, out
            rt.stop()
    asyncio.run(go())


def _drop_outline(pcb):
    """The board file without its Edge.Cuts drawings."""
    from tw import sexp
    txt = open(pcb, encoding="utf-8").read()
    t = sexp.parse(txt, spans=True)
    cut = []
    for n in t[1:]:
        if isinstance(n, list) and n and str(n[0]).startswith("gr_"):
            lay = sexp.find(n, "layer")
            if lay is not None and str(lay[1]) == "Edge.Cuts":
                cut.append((n, ""))
    open(pcb, "w", encoding="utf-8").write(sexp.splice(txt, cut))


def _corpus():
    """Odd boards, each made from the demo: (name, project)."""
    import math
    from tw.pcb import client
    out = []
    p = fixture_copy("corpus-round")
    circle = [[125 + 30 * math.cos(a * math.pi / 24), 117.5 + 30 * math.sin(a * math.pi / 24)] for a in range(48)]
    assert client.apply(p, [{"op": "outline", "polygon": circle}], live=False)["ok"]
    out.append(("round", p))
    p = fixture_copy("corpus-offboard")
    assert client.apply(p, [{"op": "move", "ref": "U2", "x": 260, "y": 40}], live=False)["ok"]
    out.append(("part off the board", p))
    p = fixture_copy("corpus-unrouted")
    assert client.apply(p, [{"op": "delete", "all": True, "kinds": ["track", "via"]}], live=False)["ok"]
    out.append(("unrouted", p))
    p = fixture_copy("corpus-nooutline")
    _drop_outline(p.pcb)
    out.append(("no outline", p))
    p = fixture_copy("corpus-names")
    txt = open(p.pcb, encoding="utf-8").read().replace("I2C_SDA", "µC SDA#1").replace("/Power/CC1", "/Pow er/CC 1")
    open(p.pcb, "w", encoding="utf-8").write(txt)
    out.append(("odd net names", p))
    return out


@test(needs=("kicad", "kpy"))
def edge_case_corpus_crashes_nothing():
    """Odd boards -- round, a part off the board, nothing routed, no outline, net names with spaces and symbols -- through
    every check and every analysis: no check crashes, and each analysis answers or says plainly why it cannot."""
    from tw.checks import runner, NotApplicable
    from tw.checks.context import Context
    from tw import routeplan, space, escape, testpoints, fields, panel, enclosure, drawings, sigint
    from tw.board import Board
    bad = []
    for name, p in _corpus():
        res = runner.run_all(p, offline=True, write=False)
        crashed = [(c["id"], (c.get("error") or c.get("message") or "")[:120]) for c in res["checks"] if c["status"] == "error"]
        if crashed:
            bad.append((name, "checks crashed", crashed[:4]))
        ctx = Context(p, offline=True)
        b = Board.load(p.pcb)
        sig = next((n for n in sorted({t.net for t in b.tracks}) if n and "GND" not in n and "+" not in n), None)
        power = sorted(ctx.power_nets())
        tasks = [("classify", lambda: routeplan.classify(p)), ("congestion", lambda: space.congestion(p)),
                 ("why", lambda: space.why(p, 125, 117, "F.Cu", None, b)), ("escape", lambda: escape.plan(p, b)),
                 ("testpoints", lambda: testpoints.plan(ctx)), ("drop", lambda: fields.ir_drop(ctx, power[0])),
                 ("heat", lambda: fields.heat(ctx, [{"ref": "U1", "watts": 0.3, "why": "test"}])),
                 ("panel", lambda: panel.shape(b)), ("enclosure", lambda: enclosure.fit(ctx, {"w": 60, "l": 45, "h": 20})),
                 ("fab drawing", lambda: drawings.fab_drawing(p)), ("return", lambda: sigint.return_paths(ctx, sig) if sig else None),
                 ("pdn", lambda: sigint.pdn(ctx, power[0]))]
        for what, fn in tasks:
            try:
                fn()
            except (ValueError, NotApplicable) as e:
                if not str(e) or len(str(e)) > 300 or "Traceback" in str(e):
                    bad.append((name, what, f"an unclear refusal: {str(e)[:120]}"))
            except Exception as e:
                bad.append((name, what, f"{type(e).__name__}: {str(e)[:160]}"))
    assert not bad, "\n".join(map(str, bad))


BUDGETS = {"classify": 5, "congestion": 6, "why": 1, "escape": 3, "testpoints": 5, "drop": 6, "heat": 5, "reflections": 6,
           "pdn": 2, "return": 4, "fab drawing": 20, "panel": 30, "route": 40}


@test(needs=("kicad", "kpy"))
def time_and_quality_budgets():
    """Each analysis on the demo board within its time (a few times what it takes on a laptop, for slower machines), and
    the routed board within its quality: every net routed, DRC clean, few vias, no wild detours."""
    from tw import routeplan, space, escape, testpoints, fields, sigint, drawings, panel, kicad
    from tw.route import driver
    from tw.checks.context import Context
    from tw.board import Board
    p = fixture_copy("budgets")
    ctx = Context(p, offline=True)
    b = Board.load(p.pcb)
    took, over = {}, []
    runs = [("classify", lambda: routeplan.classify(p)), ("congestion", lambda: space.congestion(p)),
            ("why", lambda: space.why(p, 125, 117, "F.Cu", None, b)), ("escape", lambda: escape.plan(p, b)),
            ("testpoints", lambda: testpoints.plan(ctx)), ("drop", lambda: fields.ir_drop(ctx, "+3V3")),
            ("heat", lambda: fields.heat(ctx, [{"ref": "U1", "watts": 0.5, "why": "test"}])),
            ("reflections", lambda: sigint.reflections(ctx, "USB_D_P", rise_ns=0.3)), ("pdn", lambda: sigint.pdn(ctx, "+3V3")),
            ("return", lambda: sigint.return_paths(ctx, "USB_D_P")), ("fab drawing", lambda: drawings.fab_drawing(p)),
            ("panel", lambda: panel.make(p, 2, 2))]
    for name, fn in runs:
        t0 = time.time()
        fn()
        took[name] = round(time.time() - t0, 2)
    t0 = time.time()
    s_ = driver.route(p, clear=True, live=False, log=lambda m: None)["summary"]
    took["route"] = round(time.time() - t0, 2)
    over = [f"{k} {v} s (budget {BUDGETS[k]} s)" for k, v in took.items() if v > BUDGETS[k]]
    print("    " + ", ".join(f"{k} {v}s" for k, v in took.items()))
    assert not over, over
    assert s_["routed"] == s_["nets"] and not s_["failed"] and s_["vias"] <= 45, s_
    d = kicad.drc(p.pcb, os.path.join(p.build, "drc.json"))
    assert not d["violations"] and not d["unconnected_items"], [v["description"] for v in d["violations"]][:4]


GOLDEN = os.path.join(ROOT, "tests", "golden")


UPDATE_GOLDEN = "--update-golden" in sys.argv


def _digest(p):
    """What a design comes to, in a form that is the same run after run: every check's status and finding keys,
    the netlist, the BOM, the board's copper totals."""
    from tw.checks import runner
    from tw.netlist import Netlist
    from tw.board import Board
    from tracewright import bom as bomlib
    res = runner.run_all(p, offline=True, write=True)
    checks = {c["id"]: {"status": c["status"], "findings": sorted(f["key"] for f in c["findings"])} for c in res["checks"]}
    moved = [k for c in checks.values() for k in c["findings"] if os.path.realpath(p.root) in k or p.root in k]
    assert not moved, f"finding keys hold the project's folder, so a waiver stops matching when it moves: {moved[:3]}"
    nl = Netlist.load(os.path.join(p.build, f"{p.stem}.net"))
    nets = {n: sorted(f"{r}.{q}" for r, q in m) for n, m in nl.nets.items() if not n.startswith("unconnected-")}
    b = Board.load(p.pcb)
    rows = bomlib.bom_data(p, b).get("rows", [])
    from tw import env as twenv
    return {"kicad": ".".join((twenv.kicad().get("version") or "?").split(".")[:2]),
            "checks": checks, "nets": nets, "bom": sorted([",".join(r["refs"]), r["value"], r["lcsc"] or ""] for r in rows),
            "board": {"footprints": len(b.fp_list), "tracks": len(b.tracks), "vias": len(b.vias),
                      "length_mm": round(sum(t.length() for t in b.tracks), 1)}}


def _golden(name, got, where=GOLDEN):
    """Compare with the recorded results (record them with --update-golden, or when there are none yet)."""
    path = os.path.join(where, name + ".json")
    if UPDATE_GOLDEN or not os.path.exists(path):
        os.makedirs(where, exist_ok=True)
        with open(path, "w") as f:
            json.dump(got, f, indent=1, sort_keys=True)
        print(f"    recorded {os.path.relpath(path, ROOT)}")
        return
    want = json.load(open(path))
    if want.get("kicad") and want["kicad"] != got["kicad"]:          # DRC and ERC differ between KiCad releases
        print(f"    {os.path.relpath(path, ROOT)} was recorded with KiCad {want['kicad']}; this is {got['kicad']}: not compared")
        return
    diff = []
    for cid in sorted(set(want["checks"]) | set(got["checks"])):
        a, b_ = want["checks"].get(cid), got["checks"].get(cid)
        if a != b_:
            if a is None or b_ is None:
                diff.append(f"check {cid}: {'new' if a is None else 'gone'}")
            else:
                gone, new = sorted(set(a["findings"]) - set(b_["findings"])), sorted(set(b_["findings"]) - set(a["findings"]))
                diff.append(f"check {cid}: {a['status']} -> {b_['status']}" + (f"; gone {gone[:3]}" if gone else "") + (f"; new {new[:3]}" if new else ""))
    for n in sorted(set(want["nets"]) | set(got["nets"])):
        if want["nets"].get(n) != got["nets"].get(n):
            diff.append(f"net {n}: {want['nets'].get(n)} -> {got['nets'].get(n)}")
    if want["bom"] != got["bom"]:
        diff.append(f"BOM: {len(want['bom'])} -> {len(got['bom'])} lines, changed {[r for r in got['bom'] if r not in want['bom']][:3]}")
    for k in want["board"]:
        if want["board"][k] != got["board"].get(k):
            diff.append(f"board {k}: {want['board'][k]} -> {got['board'].get(k)}")
    assert not diff, "results differ from " + os.path.relpath(path, ROOT) + " (if on purpose: --update-golden):\n  " + "\n  ".join(diff[:25])


@test(needs=("kicad",))
def golden_demo_results():
    """The demo board's checks, netlist, BOM and copper as recorded in tests/golden/demo.json: a change in what
    the checks find or in what the toolkit makes of the design shows here and has to be meant."""
    _golden("demo", _digest(fixture_copy("golden")))


@test(needs=("kicad",))
def golden_local_projects():
    """The same for the local projects named in tests/golden/local/projects.txt (one folder per line; kept out of
    git with their results), each run on a copy so the project itself is never touched. Skipped without any."""
    lst = os.path.join(GOLDEN, "local", "projects.txt")
    if not os.path.exists(lst):
        print("    no local projects listed (tests/golden/local/projects.txt)")
        return
    for line in open(lst):
        src = os.path.expanduser(line.strip())
        if not src or src.startswith("#") or not os.path.isdir(src):
            continue
        name = os.path.basename(src.rstrip("/"))
        dst = os.path.join(TMP, "golden-" + name)
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".git", "build", "node_modules", ".tracewright"), symlinks=True)
        _golden(name, _digest(env.Project(dst)), where=os.path.join(GOLDEN, "local"))


@test()
def one_check_read_in_full_and_classes_never_narrowed():
    """run_checks details: every finding of the checks asked for, with its place and hint, without a run; and net classes
    written from the declared currents leave a class the project made wider as it is."""
    from tw.checks.runner import details_text
    from tw import netmodel
    p = fixture_copy("details")
    os.makedirs(p.build, exist_ok=True)
    json.dump({"checks": [{"id": "power.width", "title": "Widths", "status": "warn", "group": "Power", "findings": [
        {"severity": "warning", "message": "+5V is thin", "where": {"net": "+5V", "x": 1.0}, "hint": "widen it"}]},
        {"id": "bom.code", "title": "Codes", "status": "pass", "group": "Parts", "findings": []}]}, open(os.path.join(p.build, "checks.json"), "w"))
    t = details_text(p, ["power.*"])
    assert "+5V is thin" in t and '"net": "+5V"' in t and "hint: widen it" in t and "bom.code" not in t, t
    assert "no check named" in details_text(p, ["nope"])
    pro = json.load(open(p.pro))
    pro.setdefault("net_settings", {}).setdefault("classes", []).append({"name": "Wide", "track_width": 0.5, "clearance": 0.2, "via_diameter": 0.8, "via_drill": 0.4})
    json.dump(pro, open(p.pro, "w"))
    did = netmodel.apply_classes(p.pro, {"Wide": {"track_width": 0.2, "clearance": 0.25, "via_diameter": 0.6, "via_drill": 0.3}}, {"+5V": "Wide"})
    c = next(c for c in json.load(open(p.pro))["net_settings"]["classes"] if c["name"] == "Wide")
    assert (c["track_width"], c["clearance"], c["via_diameter"]) == (0.5, 0.25, 0.8), c
    assert any("keeps its" in x and "track_width 0.5" in x for x in did), did


@test(needs=("kicad",))
def half_a_bridge_needs_no_freewheel_diode():
    """A motor phase between two MOSFETs is clamped by their body diodes; one MOSFET alone is not."""
    from tw.checks.context import Context
    from tw.checks import power, selftest
    def found(high):
        ctx = Context(fixture_copy("bridge" + str(high)), offline=True)
        nl = ctx.netlist
        selftest._add_part(nl, "J9", "MOTOR", {"1": ("", "passive", "MOTOR_A"), "2": ("", "passive", "+5V")})
        selftest._add_part(nl, "Q9", "AO3400A", {"1": ("G", "input", "GL"), "2": ("S", "passive", "GND"), "3": ("D", "passive", "MOTOR_A")})
        if high:
            selftest._add_part(nl, "Q8", "AO3400A", {"1": ("G", "input", "GH"), "2": ("S", "passive", "MOTOR_A"), "3": ("D", "passive", "+5V")})
        fn = next(f for f in vars(power).values() if callable(f) and "flyback" in getattr(f, "__name__", ""))
        return [f.message for f in fn(ctx) or [] if "MOTOR_A" in f.message]
    assert found(False) and not found(True), (found(False), found(True))
