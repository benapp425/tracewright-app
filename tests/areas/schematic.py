"""The schematic: reading sheets, the engine that draws them, conventions, edits in place."""
from kit import *


@test()
def schematic_reader_pins_land_on_wires():
    from tw.schematic import Hierarchy
    h = Hierarchy.load(os.path.join(FIXTURE, "hardware", "demo", "demo.kicad_sch"))
    assert sorted(s.name_path for s in h.sheets) == ["/", "/MCU/", "/Power/"], [s.name_path for s in h.sheets]
    miss = 0
    for sh in h.sheets:
        pts = {(round(x, 2), round(y, 2)) for w in sh.sf.wires for x, y in w}
        pts |= {(round(x, 2), round(y, 2)) for x, y in sh.sf.no_connects}
        pts |= {(round(l["x"], 2), round(l["y"], 2)) for l in sh.sf.labels}
        for jx, jy in sh.sf.junctions:                    # a T: a pin on a wire's run, marked by a dot
            for w in sh.sf.wires:
                for (ax, ay), (bx, by) in zip(w, w[1:]):
                    if min(ax, bx) - 0.01 <= jx <= max(ax, bx) + 0.01 and min(ay, by) - 0.01 <= jy <= max(ay, by) + 0.01 \
                            and abs((bx - ax) * (jy - ay) - (by - ay) * (jx - ax)) < 0.01:
                        pts.add((round(jx, 2), round(jy, 2)))
        from collections import Counter
        at_pin = Counter((round(x, 2), round(y, 2)) for s in sh.symbols for n, nm, t, x, y in s.pins)
        for s in sh.symbols:
            for n, nm, t, x, y in s.pins:
                k = (round(x, 2), round(y, 2))
                if k not in pts and at_pin[k] < 2:        # a power symbol straight on a pin also connects
                    miss += 1
    assert miss == 0, f"{miss} pins not on a wire, label or no-connect"


@test(needs=("kicad",))
def svg_plot_and_readability_lint():
    from tw import kicad
    from tw.svg import SvgDoc
    from tw.checks.schematic_checks import render_findings
    p = fixture_copy("svg")
    files = kicad.sch_svg(p.sch, os.path.join(p.build, "sch_svg"), drawing_sheet=False, theme="_builtin_default")
    assert len(files) == 3
    doc = SvgDoc.load([f for f in files if f.endswith("-Power.svg")][0])
    assert any(t.text == "5.1k" for t in doc.texts)
    assert not render_findings(doc, [], "/Power/")


@test(needs=("kicad",))
def schematic_field_edit_in_place():
    from tw.sch import edit
    from tw import kicad
    from tw.netlist import Netlist
    p = fixture_copy("schedit")
    before = open(os.path.join(p.hw, "power.kicad_sch")).read()
    rep = edit.set_fields(p, {"R1": {"LCSC": "C99999", "Tolerance": "1%"}})
    assert rep, "nothing changed"
    after = open(os.path.join(p.hw, "power.kicad_sch")).read()
    assert len(after) - len(before) < 400, "the edit rewrote more than the fields"
    nl = Netlist.load(kicad.netlist(p.sch, os.path.join(p.build, "t.net")))
    f = nl.parts["R1"]["fields"]
    assert f.get("LCSC") == "C99999" and f.get("Tolerance") == "1%", f


@test()
def netlist_pin_names_and_types():
    from tw.netlist import Netlist
    nl = Netlist.parse("""(export (version "E")
      (components (comp (ref "U1") (value "X") (libsource (lib "L") (part "P"))))
      (nets (net (code "1") (name "GND") (class "Default")
              (node (ref "U1") (pin "1") (pinfunction "VCC_1") (pintype "power_in")))
            (net (code "2") (name "unconnected-(U1-PG-Pad10)") (class "Default")
              (node (ref "U1") (pin "10") (pinfunction "~{RESET}/PB5_10") (pintype "open_collector+no_connect")))))""")
    assert nl.pin_name("U1", "1") == "VCC" and nl.pin_type("U1", "1") == "power_in"      # KiCad 10 "<name>_<pin>"
    assert nl.pin_name("U1", "10") == "~{RESET}/PB5" and nl.pin_type("U1", "10") == "open_collector"
    assert nl.pin_info["U1", "10"].get("nc_flag") and nl.net_of("U1", "10") == "NC"


@test(needs=("kicad",))
def sheet_connectivity_rules_match_kicad():
    """The schematic reading the style converter relies on, against KiCad's own netlist, over every rule it
    models: wire ends and dots (a T without a dot and crossing wires do not join), a pin on the middle of a
    wire (no), labels anywhere on a wire, same-name labels on one sheet (local, hierarchical, global, and
    a power symbol), global labels and power symbols across sheets, local labels across sheets (no), sheet
    pins, and PWR_FLAG (names nothing)."""
    from tw.sch import Design as SchDesign, Part, stock, style
    from tw import kicad
    hw = os.path.join(TMP, "rules", "hw")
    R = stock("Device", "R")
    cat = {"R": Part(R, "Resistor_SMD:R_0402_1005Metric", "10k")}
    d = SchDesign("rules")
    root = d.root("Root", paper="A4")
    sub, sub2 = d.sheet("Sub", "sub.kicad_sch", "Sub", paper="A4"), d.sheet("Sub2", "sub2.kicad_sch", "Sub2", paper="A4")
    rb, sb, s2 = d.builder(root, 0, cat), d.builder(sub, 100, cat), d.builder(sub2, 200, cat)
    n = [0]

    def glabel(sh, name, at):
        n[0] += 1
        sh.items.append(["global_label", sexp_q(name), ["shape", "input"], ["at", at[0], at[1], 0],
                         ["effects", ["font", ["size", 1.27, 1.27]], ["justify", "left"]], ["uuid", sexp_q(f"00000000-0000-4000-a000-{n[0]:012d}")]])
    from tw.sexp import Q as sexp_q
    two = lambda b, ref, at: b.two("R", "R", at, "down", ref=ref)
    r = two(sb, "R101", (30.48, 30.48)); sb.lab(r.pin("1"), "A")                  # local + hierarchical, one sheet
    r = two(sb, "R102", (50.8, 30.48)); sb.hl(r.pin("1"), "A", "r", "input")
    r = two(sb, "R103", (30.48, 60.96)); sb.lab(r.pin("1"), "B")                  # local + global, one sheet
    r = two(sb, "R104", (50.8, 60.96)); glabel(sub, "B", r.pin("1"))
    r5 = two(sb, "R105", (30.48, 91.44)); sb.w(r5.pin("1"), (60.96, 91.44))       # a T without a dot
    r6 = two(sb, "R106", (45.72, 101.6)); sb.w(r6.pin("1"), (45.72, 91.44))
    sb.w((76.2, 91.44), (101.6, 91.44))                                             # a pin on the middle of a wire
    two(sb, "R107", (88.9, 91.44)); two(sb, "R108", (101.6, 91.44))
    r = two(sb, "R109", (76.2, 30.48)); glabel(sub, "+3V3", r.pin("1"))           # global label = power symbol
    r = two(rb, "R1", (30.48, 30.48)); rb.rail(r.pin("1"), "+3V3"); rb.flag(r.pin("2"))
    r = two(sb, "R110", (30.48, 121.92)); sb.w(r.pin("1"), (60.96, 121.92))       # crossing wires
    r = two(sb, "R111", (45.72, 132.08)); sb.w(r.pin("1"), (45.72, 111.76))
    r = two(sb, "R112", (30.48, 152.4)); sb.w(r.pin("1"), (60.96, 152.4)); sb.lab((45.72, 152.4), "L8")   # label mid-wire
    r = two(sb, "R113", (76.2, 152.4)); sb.lab(r.pin("1"), "L8")
    r3 = two(sb, "R114", (101.6, 60.96)); sb.w(r3.pin("1"), (132.08, 60.96))      # a T with a dot
    r4 = two(sb, "R115", (116.84, 71.12)); sb.w(r4.pin("1"), (116.84, 60.96)); sb.j((116.84, 60.96))
    r = two(sb, "R116", (132.08, 30.48)); sb.lab(r.pin("1"), "C2B")               # local here, global elsewhere
    r = two(rb, "R2", (50.8, 30.48)); glabel(root, "C2B", r.pin("1"))
    r = two(sb, "R117", (132.08, 91.44)); sb.lab(r.pin("1"), "SAME")              # one local name on two sheets
    r = two(s2, "R201", (30.48, 30.48)); s2.lab(r.pin("1"), "SAME")
    r = two(s2, "R202", (50.8, 30.48)); glabel(sub2, "G15", r.pin("1"))            # globals on two sheets
    r = two(sb, "R118", (132.08, 121.92)); glabel(sub, "G15", r.pin("1"))
    r = two(sb, "R119", (152.4, 30.48)); sb.lab(r.pin("1"), "+5V")                # local + power symbol, one sheet
    r = two(sb, "R120", (172.72, 30.48)); sb.rail(r.pin("1"), "+5V")
    r = two(s2, "R203", (76.2, 30.48)); s2.lab(r.pin("1"), "+5V")                 # ... and on a sheet without one
    r = two(s2, "R204", (101.6, 30.48)); s2.hl(r.pin("1"), "HX", "r", "input")     # hierarchical label to a sheet pin
    root.subsheet(sub, (101.6, 30.48), (30.48, 20.32), [("A", "left", 5.08, "input")])
    root.subsheet(sub2, (101.6, 71.12), (30.48, 20.32), [("HX", "left", 5.08, "input")])
    r = two(rb, "R3", (76.2, 35.56)); rb.w(r.pin("1"), root.sheet_pin_pos(sub, "A"))
    r = two(rb, "R4", (76.2, 76.2)); rb.w(r.pin("1"), root.sheet_pin_pos(sub2, "HX"))
    d.write(hw)
    open(os.path.join(hw, "rules.kicad_pro"), "w").write("{}")
    sch = os.path.join(hw, "rules.kicad_sch")
    kicad.netlist(sch, os.path.join(hw, "rules.net"))
    from tw.netlist import Netlist
    nl = Netlist.load(os.path.join(hw, "rules.net"))
    same = lambda a, b: nl.pin[(a, "1")] == nl.pin[(b, "1")]
    assert same("R101", "R102") and same("R103", "R104") and same("R109", "R1") and same("R112", "R113")
    assert same("R114", "R115") and same("R202", "R118") and same("R119", "R120") and same("R3", "R102") and same("R4", "R204")
    assert not same("R105", "R106") and not same("R107", "R108") and not same("R110", "R111")
    assert not same("R116", "R2") and not same("R117", "R201") and not same("R203", "R120")
    ours = style.Design(sch).partition()
    theirs = {frozenset((r, p) for r, p in nodes if not r.startswith("#")) for nodes in nl.nets.values()} - {frozenset()}
    assert ours == theirs, style._diff(theirs, ours)


@test(needs=("kicad",))
def schematic_style_round_trip_with_proof():
    """The demo redrawn flat and back: each time KiCad's netlist is unchanged, the parent sheet loses (or
    regains) its sheet pins, facing sheets are wired straight across; the CLI keeps the project's choice;
    a sheet used twice is not flattened; the API redraws and records the style."""
    from tw.sch import style
    from tw import cli as twcli
    p = fixture_copy("style")
    before = style.detect(p.sch)
    assert before["style"] == "hierarchical" and before["sheet_pins"] == 4, before
    r = style.convert(p.sch, "flat")
    assert r["ok"] and r["proof"]["same"] and r["after"] == "flat", r
    d = style.detect(p.sch)
    assert d["style"] == "flat" and d["sheet_pins"] == 0 and d["crossing"] == ["USB_D_N", "USB_D_P"], d
    root = open(p.sch).read()
    assert "(pin " not in root.split("(sheet_instances")[0].split("(sheet")[1] and root.count("(wire") == before_wires(p) - 2
    r = style.convert(p.sch, "hierarchical")
    assert r["ok"] and r["proof"]["same"] and r["report"].get("wired") == 2, r
    d = style.detect(p.sch)
    assert d["style"] == "hierarchical" and d["sheet_pins"] == 4 and d["global_labels"] == 0, d
    assert style.convert(p.sch, "hierarchical")["message"] == "Already hierarchical."
    # the CLI: shows the style, converts, keeps the choice for tw.sch.finish
    cwd = os.getcwd()
    os.chdir(p.root)
    try:
        assert twcli.main(["style", "flat"]) == 0
    finally:
        os.chdir(cwd)
    assert json.load(open(os.path.join(p.root, "tracewright.json")))["schematic"]["style"] == "flat"
    assert style.detect(p.sch)["style"] == "flat"
    # a sheet used twice stays hierarchical
    q = fixture_copy("style_reuse")
    t = open(q.sch).read()
    i = t.index("\n\t(sheet\n")
    j = t.index("\n\t)\n", i) + 4
    dup = t[i:j].replace("mcu.kicad_sch", "power.kicad_sch")
    dup = re.sub(r'\(uuid "[^"]+"\)', '(uuid "0badc0de-0000-4000-a000-00000000beef")', dup, count=1)
    open(q.sch, "w").write(t[:j] + dup[1:] + t[j:])
    r = style.convert(q.sch, "flat")
    assert not r["ok"] and "used 2 times" in r["message"], r
    # the API
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    proj = ProjectStore().import_copy(FIXTURE, "Style demo")

    async def go():
        webapp = make_app()
        async with TestClient(TestServer(webapp)) as c:
            g = await (await c.get(f"/api/projects/{proj.id}/schematic/style")).json()
            assert g["style"] == g["detected"]["style"] == "hierarchical", g            # the demo says so in its settings
            res = await c.post(f"/api/projects/{proj.id}/schematic/style", json={"style": "flat"})
            j = await res.json()
            assert res.status == 200 and j["ok"] and j["changed"], j
            g = await (await c.get(f"/api/projects/{proj.id}/schematic/style")).json()
            assert g["style"] == "flat" and g["detected"]["style"] == "flat", g
            assert (await c.post(f"/api/projects/{proj.id}/schematic/style", json={"style": "sideways"})).status == 400
        webapp["app"].rt(proj.id).stop()
    asyncio.run(go())


def before_wires(p):
    return open(os.path.join(FIXTURE, "hardware", "demo", "demo.kicad_sch")).read().count("(wire")


@test(needs=("kicad",))
def schematic_laid_out_by_rule():
    """The demo's power and MCU sheets described as groups and patterns (no coordinates) and laid out by
    tw.sch.auto: KiCad's netlist has exactly the connections asked for, every pattern found a clear
    spot, nothing overlaps on the plotted sheets, and the notes and style checks pass."""
    from tw.sch import Design, finish
    from tw.sch.auto import Page
    from tw.examples.demo_board import catalog
    from tw.checks import load_all, REGISTRY
    from tw.checks.context import Context
    root_dir = os.path.join(TMP, "auto")
    hw = os.path.join(root_dir, "hardware", "demo")
    os.makedirs(hw)
    json.dump({"name": "Auto", "kicad_project": "hardware/demo/demo.kicad_pro"}, open(os.path.join(root_dir, "tracewright.json"), "w"))
    from tw.examples.auto_demo import schematic as auto_demo
    cat = catalog()
    auto_demo(hw)
    open(os.path.join(hw, "demo.kicad_pro"), "w").write("{}")
    proj = env.Project(root_dir)
    r = finish(proj)
    assert r.get("connections") == "as asked", r.get("connections")
    assert not r.get("crowded"), r.get("crowded")
    assert r["plot"].get("sheets", 0) >= 2 and r["plot"]["count"] == 0, r["plot"]      # clear on KiCad's own plot
    from tw.netlist import Netlist
    nl = Netlist.load(os.path.join(proj.build, "demo.net"))
    assert nl.net_of("R1", "1") == "CC1" and nl.net_of("R7", "2") == nl.net_of("J1", "A7") and nl.net_of("C2", "1") == "+3V3"
    load_all()
    reg_ = {c.id: c for c in REGISTRY} if isinstance(REGISTRY, list) else REGISTRY
    ctx = Context(proj)
    for cid in ("sch.render", "sch.text"):
        fs = [f for f in reg_[cid].fn(ctx) if f.severity in ("error", "warning")]
        assert not fs, (cid, [f.message for f in fs][:5])
    st = [f for f in reg_["sch.style"].fn(ctx) if f.severity in ("error", "warning") and "title block" not in f.message]
    assert not st, [f.message for f in st][:5]
    # a crystal with its load capacitors, an LED on a pin, a pull-up on the bottom pin: all clear, all as asked
    from tw.sch import Part, stock
    cat["Y16M"] = Part(stock("Device", "Crystal"), "Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm", "16MHz", "X322516MLB4SI", "YXC", "C13738")
    cat["C18p"] = Part(stock("Device", "C"), "Capacitor_SMD:C_0402_1005Metric", "18p", "0402CG180J500NT", "FH", "C1549")
    root2 = os.path.join(TMP, "auto2")
    hw2 = os.path.join(root2, "hardware", "p")
    os.makedirs(hw2)
    json.dump({"name": "P", "kicad_project": "hardware/p/p.kicad_pro"}, open(os.path.join(root2, "tracewright.json"), "w"))
    d2 = Design("p", title="Patterns", company="t")
    r2 = d2.root("Cover", paper="A4")
    sh2 = d2.sheet("MCU", "mcu.kicad_sch", "MCU", paper="A4")
    r2.subsheet(sh2, (38.1, 40.64), (50.8, 25.4), [])
    pg = Page(d2, sh2, base=100, catalog=cat)
    g2 = pg.group("PROCESSOR")
    U3 = g2.part("MCU", "U", ref="U101")
    g2.decouple(U3, "8", ["C100n"], "+3V3")
    g2.power(U3, "4", "GND")
    y, caps = g2.crystal(U3, "2", "3", "Y16M", ["C18p", "C18p"])
    g2.indicator(U3, "5", "R1k", "LED_R")
    g2.pull(U3, "1", "R10k", "+3V3", net="RESET")
    g2.net(U3, "7", "SCL")
    g2.nc(U3, "6")
    j150 = g2.part("JST4", "J", ref="J150")                   # the same net on a neighbour: wired, labelled once
    g2.net(j150, "4", "SCL")
    g2.power(j150, "1", "GND")
    g2.power(j150, "2", "+3V3")
    g2.nc(j150, "3")
    # a FET's gate with its series resistor and pull-down: one line, the pull hanging from a junction
    cat["AO3400A"] = Part(stock("Transistor_FET", "AO3400A"), "Package_TO_SOT_SMD:SOT-23", "AO3400A", "AO3400A", "AOS", "C20917")
    g3 = pg.group("PYRO SWITCH")
    q = g3.part("AO3400A", "Q", ref="Q101")
    g3.series(q, "1", "R68", "FIRE", ref="R150", before="GATE")
    g3.pull(q, "1", "R10k", "GND", net="GATE", ref="R151")
    g3.power(q, "2", "GND")
    g3.net(q, "3", "PYRO_OUT")
    pg.layout()
    assert not any("R151" in c or "R150" in c for c in pg.crowded), pg.crowded
    assert sum(op[0] == "label" and op[1] == "SCL" for op in g2.ops) <= 2
    gops = [op for op in g3.ops if op[0] in ("junction", "llabel", "label")]
    assert [op[0] for op in gops].count("junction") == 1 and sum(op[0] == "llabel" and op[1] == "GATE" for op in gops) == 1, gops
    d2.write(hw2)
    open(os.path.join(hw2, "p.kicad_pro"), "w").write("{}")
    r = finish(env.Project(root2))
    assert r.get("connections") == "as asked" and not r.get("crowded"), (r.get("connections"), r.get("crowded"))
    nl2 = Netlist.load(os.path.join(env.Project(root2).build, "p.net"))
    assert nl2.net_of(y, "1") == nl2.net_of("U101", "2") and nl2.net_of(caps[1], "1") == nl2.net_of("U101", "3")
    assert nl2.net_of(caps[0], "2") == "GND"
    assert nl2.net_of("R151", "1") == nl2.net_of("Q101", "1") == nl2.net_of("R150", "1") and nl2.net_of("R151", "2") == "GND"
    assert nl2.net_of("J150", "4") == nl2.net_of("U101", "7") == "SCL"
    # a connector beside the MCU on one net: a wire from its pin to the MCU's label, not a second label
    root3 = os.path.join(TMP, "auto3")
    hw3 = os.path.join(root3, "hardware", "q")
    os.makedirs(hw3)
    json.dump({"name": "Q", "kicad_project": "hardware/q/q.kicad_pro"}, open(os.path.join(root3, "tracewright.json"), "w"))
    d3 = Design("q", title="Wired", company="t")
    r3 = d3.root("Cover", paper="A4")
    sh3 = d3.sheet("S", "s.kicad_sch", "S", paper="A4")
    r3.subsheet(sh3, (38.1, 40.64), (50.8, 25.4), [])
    pg3 = Page(d3, sh3, base=100, catalog=cat)
    g4 = pg3.group("PORT")
    u4 = g4.part("MCU", "U", ref="U101")
    g4.power(u4, "8", "+3V3")
    g4.power(u4, "4", "GND")
    g4.net(u4, "5", "SDA_X")
    g4.nc(u4, ["1", "2", "3", "6", "7"])
    j4 = g4.part("JST4", "J", ref="J101")
    g4.net(j4, "3", "SDA_X")
    g4.power(j4, "1", "GND")
    g4.power(j4, "2", "+3V3")
    g4.nc(j4, "4")
    pg3.layout()
    d3.write(hw3)
    open(os.path.join(hw3, "q.kicad_pro"), "w").write("{}")
    r = finish(env.Project(root3))
    assert r.get("connections") == "as asked" and not r.get("crowded"), (r.get("connections"), r.get("crowded"))
    assert sum(op[0] == "label" and op[1] == "SDA_X" for op in g4.ops) == 1, [op for op in g4.ops if op[0] == "label"]
    nl3 = Netlist.load(os.path.join(env.Project(root3).build, "q.net"))
    assert nl3.net_of("J101", "3") == nl3.net_of("U101", "5") == "SDA_X"
    assert nl2.net_of("R150", "2") != nl2.net_of("Q101", "1")


@test(needs=("kicad",))
def schematic_draws_like_a_reference_design():
    """The shapes a reference design uses, measured the way a person's sheet is (tw.sch.measure): a regulator's input
    capacitor on the wire from the supply to VIN, its enable tied to that wire, its feedback divider standing at the FB
    pin; a big chip's supply pins on one bar with one symbol and its capacitors in one row on a supply and a ground wire;
    two labels of one net that a short wire can join, joined. KiCad's netlist is as asked, nothing overlaps, supplies
    point up and grounds down, and no wires cross."""
    from tw.sch import Design, finish, Part, stock
    from tw.sch.auto import Page
    from tw.sch.kisch import make_ic
    from tw.sch.measure import measure
    from tw.examples.demo_board import catalog
    cat = catalog()
    cat["BUCK"] = Part(make_ic("BUCK", [{"left": [("1", "VIN", "power_in"), ("2", "EN", "input")],
                                         "right": [("3", "SW", "output"), ("4", "FB", "input")],
                                         "bottom": [("5", "GND", "power_in")], "width": 10.16}], ref="U", value="BUCK"),
                       "Package_TO_SOT_SMD:SOT-23-5", "BUCK", "BUCK", "x", "")
    cat["CHIP"] = Part(make_ic("CHIP", [{"left": [("1", "VDD", "power_in"), ("2", "VDD", "power_in"), ("3", "VDD", "power_in"),
                                                  ("4", "VDDA", "power_in")],
                                         "right": [("5", "PA0", "bidirectional"), ("6", "PA1", "bidirectional")],
                                         "bottom": [("7", "VSS", "power_in")], "width": 12.7}], ref="U", value="CHIP"),
                       "Package_QFP:LQFP-32_7x7mm_P0.8mm", "CHIP", "CHIP", "x", "")
    cat["R100k"] = Part(stock("Device", "R"), "Resistor_SMD:R_0402_1005Metric", "100k", "0402WGF1003TCE", "UNI-ROYAL", "C25741")
    cat["R33k"] = Part(stock("Device", "R"), "Resistor_SMD:R_0402_1005Metric", "33k", "0402WGF3302TCE", "UNI-ROYAL", "C25779")
    root = os.path.join(TMP, "refdesign")
    hw = os.path.join(root, "hardware", "r")
    os.makedirs(hw)
    json.dump({"name": "R", "kicad_project": "hardware/r/r.kicad_pro"}, open(os.path.join(root, "tracewright.json"), "w"))
    d = Design("r", title="Reference", company="t")
    top = d.root("Cover", paper="A4")
    sh = d.sheet("Power", "power.kicad_sch", "Power", paper="A4")
    top.subsheet(sh, (38.1, 40.64), (50.8, 25.4), [])
    pg = Page(d, sh, base=100, catalog=cat)
    g = pg.group("3.3 V REGULATOR")
    u = g.part("BUCK", "U", ref="U101")
    g.decouple(u, "1", ["C10u"], "VBUS")
    g.power(u, "2", "VBUS")                                     # enable on the input: tied to its wire
    g.net(u, "3", "SW_3V3")
    g.net(u, "4", "FB_3V3")
    g.power(u, "5", "GND")
    g.divider("+3V3", "FB_3V3", "R100k", "R33k", refs=("R101", "R102"))
    g2 = pg.group("PROCESSOR")
    c = g2.part("CHIP", "U", ref="U102")
    for pin in "1234":
        g2.decouple(c, pin, ["C100n"], "+3V3")
    g2.power(c, "7", "GND")
    g2.net(c, "5", "LINK")
    r = g2.part("R10k", "R", ref="R103")
    g2.net(r, "1", "LINK")
    g2.power(r, "2", "GND")
    g2.nc(c, "6")
    pg.layout()
    ops = [op for op in g.ops]
    assert sum(op[0] == "power" and op[1] == "VBUS" for op in ops) == 1, [op for op in ops if op[0] == "power"]
    assert not any(op[0] == "text" and "near U101" in op[1] for op in ops), [op for op in ops if op[0] == "text"]
    assert sum(op[0] == "power" and op[1] == "+3V3" for op in g2.ops) == 2                 # the bar's, the row's
    rows = [op[1] for op in g2.ops if op[0] == "text"]
    assert "near U102 pins 1, 2, 3, 4" in rows, rows
    d.write(hw)
    open(os.path.join(hw, "r.kicad_pro"), "w").write("{}")
    rep = finish(env.Project(root))
    assert rep.get("connections") == "as asked" and not rep.get("crowded"), (rep.get("connections"), rep.get("crowded"))
    assert rep["plot"]["count"] == 0, rep["plot"]
    text = open(os.path.join(hw, "power.kicad_sch"), encoding="utf-8").read()
    assert text.count('(label "LINK"') == 1, text.count('(label "LINK"')            # one name, on the wire that joins them
    m = measure(os.path.join(hw, "power.kicad_sch"))
    assert m["power_dir"]["right_way"] == 1.0 and m["crossings"] == 0 and m["four_way"] == 0, (m["power_dir"], m["crossings"])
    assert m["decoupling"]["upright"] == 1.0 and m["decoupling"]["ground_below"] == 1.0, m["decoupling"]


@test(needs=("kicad",))
def schematic_generator_traps_found_end_to_end():
    """Three traps the in-app run hit (an ESP32 sensor node, 2026-10-27): g.why() still works after a part was placed
    round something (a collision record had taken its name), a power flag on a chip's downward ground pin stands sideways
    on the stub instead of leaving the rail a label and the flag floating, and one net on both sides of a flow-through
    ESD part is labelled on each side instead of wired across the body."""
    from tw.sch import Design, finish, Part
    from tw.sch.auto import Page
    from tw.sch.kisch import make_ic
    from tw.examples.demo_board import catalog
    cat = catalog()
    cat["CHIPG"] = Part(make_ic("CHIPG", [{"left": [("1", "IN", "input")], "right": [("2", "OUT", "output")],
                                          "bottom": [("3", "GND", "power_in")], "top": [("4", "VDD", "power_in")], "width": 7.62}],
                                ref="U", value="CHIPG"), "Package_TO_SOT_SMD:SOT-23-5", "CHIPG", "x", "x", "")
    cat["ESD"] = Part(make_ic("ESD", [{"left": [("1", "IO1", "passive"), ("2", "GND", "passive")],
                                       "right": [("6", "IO1", "passive"), ("5", "VBUS", "passive")], "width": 7.62}],
                              ref="U", value="ESD"), "Package_TO_SOT_SMD:SOT-23-6", "ESD", "x", "x", "")
    root = os.path.join(TMP, "traps")
    hw = os.path.join(root, "hardware", "t")
    os.makedirs(hw)
    json.dump({"name": "T", "kicad_project": "hardware/t/t.kicad_pro"}, open(os.path.join(root, "tracewright.json"), "w"))
    d = Design("t", title="Traps", company="t")
    top = d.root("Cover", paper="A4")
    sh = d.sheet("S", "s.kicad_sch", "S", paper="A4")
    top.subsheet(sh, (38.1, 40.64), (50.8, 25.4), [])
    pg = Page(d, sh, base=100, catalog=cat)
    g = pg.group("CHIP")
    u = g.part("CHIPG", "U", ref="U101")
    g.power(u, "3", "GND", flag=True)
    g.power(u, "4", "+3V3", flag=True)                    # upright both ways: the flags stand sideways on the stubs
    g.net(u, "1", "SIG_IN")
    g.net(u, "2", "SIG_OUT")
    e = g.part("ESD", "U", ref="U102")
    g.net(e, ["1", "6"], "USB_X")
    g.power(e, "2", "GND")
    g.power(e, "5", "+5V")
    g.why(u, "The chip's reason")                         # after a part was placed round another: still the method
    pg.layout()
    assert pg.design_notes and pg.design_notes[-1]["why"] == "The chip's reason"
    assert not [c for c in pg.crowded if "U101 pin 3" in c or "U101 pin 4" in c], pg.crowded
    assert any(op[0] == "flag" for op in g.ops), [op[0] for op in g.ops]
    assert sum(op[0] == "label" and op[1] == "USB_X" for op in g.ops) == 2
    d.write(hw)
    open(os.path.join(hw, "t.kicad_pro"), "w").write("{}")
    rep = finish(env.Project(root))
    assert rep.get("connections") == "as asked" and rep["plot"]["count"] == 0, (rep.get("connections"), rep["plot"])
    assert not (rep.get("erc") or {}).get("by_type", {}).get("power_pin_not_driven"), rep.get("erc")


@test(needs=("kicad",))
def schematic_notes_in_two_layers():
    """Comments in two layers: a short line on the sheet beside its part, the reasoning in the design notes (tied to the
    part, kept off the sheet, shown in the app beside it); a long note, or one with no part, is reported back; an RC on a
    pin is drawn at the pin; finish() reports the critic; new boards are joined by sheet pins; the notes API and tool."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import agent_tools
    from tw.sch import Design, finish, notes as dn
    from tw.sch.auto import Page
    from tw.examples.demo_board import catalog
    from tw.netlist import Netlist
    import math
    cat = catalog()
    root = os.path.join(TMP, "notes2")
    hw = os.path.join(root, "hardware", "n")
    os.makedirs(hw)
    json.dump({"name": "N", "kicad_project": "hardware/n/n.kicad_pro"}, open(os.path.join(root, "tracewright.json"), "w"))
    d = Design("n", title="Notes", company="t")
    r = d.root("Cover", paper="A4")
    sh = d.sheet("MCU", "mcu.kicad_sch", "MCU", paper="A4")
    r.subsheet(sh, (38.1, 40.64), (50.8, 25.4), [])
    pg = Page(d, sh, base=100, catalog=cat)
    g = pg.group("PROCESSOR")
    u = g.part("MCU", "U", ref="U101")
    g.decouple(u, "8", ["C100n"], "+3V3")
    g.power(u, "4", "GND")
    rr, cc = g.pull(u, "1", "R10k", "+3V3", net="RESET", ref="R101", cap="C10u", cap_ref="C150")
    g.nc(u, ["2", "3", "5", "6", "7"])
    g.note("Reset RC: about 10 ms", near=rr, why="10k and 1u hold the MCU in reset for about 10 ms while the supply settles.")
    g.why("net:RESET", "A programmer pulls RESET low to flash the part.")
    g.note("This note goes on and on about why the reset network was chosen and what else might have worked instead")
    pg.layout()
    d.write(hw)
    open(os.path.join(hw, "n.kicad_pro"), "w").write("{}")
    res = finish(env.Project(root))
    assert res.get("connections") == "as asked", res.get("connections")
    assert any("no part to sit beside" in x for x in res["notes"]) and any("long note" in x for x in res["notes"]), res.get("notes")
    assert "critic" in res and isinstance(res["critic"].get("count"), int), res.get("critic")
    nl = Netlist.load(os.path.join(env.Project(root).build, "n.net"))
    assert nl.net_of("C150", "1") == nl.net_of("U101", "1") == nl.net_of("R101", "2") and nl.net_of("C150", "2") == "GND"
    ns = dn.load(hw)
    by = {(n["anchor"].get("ref") or "net:" + n["anchor"].get("net", "")): n for n in ns}
    assert by["R101"]["by"] == "script" and by["R101"]["short"] == "Reset RC: about 10 ms" and "10 ms" in by["R101"]["why"], ns
    assert "net:RESET" in by and by["net:RESET"]["why"].startswith("A programmer"), ns
    from tw.schematic import Hierarchy
    h = Hierarchy.load(env.Project(root).sch)
    syms = {s_.ref: s_ for s_ in next(x for x in h.sheets if x.filename == "mcu.kicad_sch").symbols}
    upin = next((x, y) for n_, _, _, x, y in syms["U101"].pins if str(n_) == "1")
    cpin = min((math.hypot(x - upin[0], y - upin[1]) for _, _, _, x, y in syms["C150"].pins))
    assert cpin < 25, f"the RC's capacitor is {cpin:.0f} mm from the pin it serves"
    from tw.checks import runner as _runner
    sty = _runner.run_all(env.Project(root), only=["sch.style"], offline=True, write=False)["checks"][0]["findings"]
    assert not [f_ for f_ in sty if "four-way" in f_["message"]], [f_["message"] for f_ in sty]     # the RC: two T's
    # running the script again keeps notes by others, rewrites its own
    dn.add(hw, {"ref": "U101"}, "Keep it away from the heater.", by="user")
    d.write(hw)
    assert sum(1 for n in dn.load(hw) if n["by"] == "user") == 1 and sum(1 for n in dn.load(hw) if n["by"] == "script") == 2
    # new boards are joined by sheet pins unless the user picks flat
    p = ProjectStore().create("Style default", "", {"layers": 2})
    assert p.cfg["schematic"]["style"] == "hierarchical"
    # the notes in the app: placed beside their part; the user's own; Claude's notes tool
    pid = ProjectStore().import_copy(FIXTURE, "Notes demo").id

    async def go():
        webapp = make_app()
        app = webapp["app"]
        async with TestClient(TestServer(webapp)) as c:
            rt = app.rt(pid)
            T = {t.name: t.handler for t in agent_tools.tool_list(rt, app)}
            out = await T["notes"]({"action": "add", "ref": "R4", "why": "Holds the ATtiny85 out of reset when nothing drives it."})
            assert not out.get("is_error"), out
            out = await T["notes"]({"action": "add", "ref": "R4", "why": "short"})
            assert out.get("is_error"), out
            r_ = await c.post(f"/api/projects/{pid}/schematic/notes", json={"action": "add", "anchor": {"ref": "U2", "pin": "1"}, "why": "Mind the programmer's pull."})
            mine = await r_.json()
            assert r_.status == 200 and mine["by"] == "user", mine
            got = (await (await c.get(f"/api/projects/{pid}/schematic/notes")).json())["notes"]
            r4 = next(n for n in got if n["anchor"].get("ref") == "R4")
            u2 = next(n for n in got if n["anchor"].get("ref") == "U2")
            assert r4["sheet_path"] and r4["x"] is not None and u2["x"] is not None, got
            assert any("noted on U2 pin 1" in x for x in rt.user_changes), rt.user_changes
            text = (await T["notes"]({"action": "list", "ref": "R4"}))["content"][0]["text"]
            assert "Holds the ATtiny85" in text, text
            from tw import design
            assert "note: Holds the ATtiny85" in design.text(rt.p.tw, ref="R4")
            r_ = await c.post(f"/api/projects/{pid}/schematic/notes", json={"action": "remove", "id": mine["id"]})
            assert r_.status == 200 and not [n for n in dn.load(rt.p.tw) if n["by"] == "user"]
            rt.stop()
    asyncio.run(go())


@test(needs=("kicad",))
def net_kinds_part_inspector_and_schematic_conventions():
    """Every net gets a kind by the checks' rules (ground, a supply with its voltage, a differential pair
    with its partner, a clock, a signal); the inspector's part info has the pins with their nets and
    kinds, the footprint's pads, and nothing from the network unless asked; a project keeps its own
    schematic conventions and Claude is told them."""
    from tw import nettypes
    k = nettypes.classify(["GND", "+3V3", "VBUS", "ACT_12V", "USB_D_P", "USB_D_N", "SPI_SCK", "I2C_SDA", "VCC", "VIN_SENSE",
                           "MIPI_CSI_D0_P", "MIPI_CSI_D0_N", "A_PUMP_COIL"])
    assert k["GND"]["kind"] == "ground" and k["+3V3"] == {"kind": "power", "tag": "3.3 V", "voltage": 3.3}
    assert k["VBUS"]["voltage"] == 5 and k["ACT_12V"]["kind"] == "power" and k["VCC"]["kind"] == "power"
    assert k["USB_D_P"]["kind"] == "pair" and k["USB_D_P"]["pair"] == "USB_D_N" and k["USB_D_P"]["tag"] == "USB"
    assert k["MIPI_CSI_D0_N"]["tag"] == "MIPI" and k["SPI_SCK"]["kind"] == "clock"
    assert k["I2C_SDA"]["kind"] == k["VIN_SENSE"]["kind"] == k["A_PUMP_COIL"]["kind"] == "signal"
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import prompts
    proj = ProjectStore().import_copy(FIXTURE, "Inspector demo")

    async def go():
        webapp = make_app()
        async with TestClient(TestServer(webapp)) as c:
            n = (await (await c.get(f"/api/projects/{proj.id}/nets")).json())["nets"]
            by = {nettypes.short(x): v for x, v in n.items()}
            assert by["GND"]["kind"] == "ground" and by["+3V3"]["kind"] == "power" and by["USB_D_P"]["kind"] == "pair", by
            assert by["USB_D_P"]["skew_mm"] == by["USB_D_N"]["skew_mm"] == 10.0, by["USB_D_P"]      # the board view's pair budget
            assert by["USB_D_P"]["skew_why"] == "USB full speed" and "skew_mm" not in by["GND"]
            info = await (await c.get(f"/api/projects/{proj.id}/parts/U2")).json()
            assert info["value"].startswith("ATtiny85") and len(info["pins"]) == 8, info
            vcc = next(p for p in info["pins"] if p["pin"] == "8")
            assert vcc["net"] == "+3V3" and vcc["kind"] == "power" and vcc["tag"].startswith("3.3 V"), vcc
            assert any(p["kind"] == "unconnected" and not p["net"] for p in info["pins"])
            assert info["board"]["pads"] and info["board"]["side"] == "F"
            assert "KiLib_Generator" not in info["fields"]
            assert (await c.get(f"/api/projects/{proj.id}/parts/NOPE")).status == 404
            cv = await (await c.get(f"/api/projects/{proj.id}/schematic/conventions")).json()
            assert cv["values"]["active_low"] == "_N" and set(cv["chosen"]) <= {"style"} and any(o["key"] == "decoupling" for o in cv["options"])
            r = await c.patch(f"/api/projects/{proj.id}", json={"schematic": {"active_low": "#", "decoupling": "row", "bogus": 1,
                                                                             "style": "flat"}})
            s = (await r.json())["schematic"]
            assert s["active_low"] == "#" and s["decoupling"] == "row" and s["style"] == "hierarchical" and "bogus" not in s, s
            rt = webapp["app"].rt(proj.id)
            text = prompts.system_append(rt.p.reload())
            assert "active-low nets like RESET#" in text and "decoupling in a row" in text, text[-600:]
        webapp["app"].rt(proj.id).stop()
    asyncio.run(go())


@test(needs=("kicad",))
def schematic_edits_in_the_app_with_undo():
    """Editing the schematic in the app: a part's fields and its DNP flag written in place, a net renamed by its labels
    (a local label's sheet, a hierarchical label with the sheet pins that meet it) with KiCad's netlist proving the
    connections hold; a name already used, or a supply's, is refused; each edit one undo step (undo, redo); refused
    while Claude works or while KiCad has the schematic open; Claude hears what the user did; a field the user set
    that Claude later changes is listed for their OK. The text the engine places is measured with KiCad's own
    glyph widths."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import approvals, boardedit, history
    from tw import font
    from tw.netlist import Netlist
    from tw import kicad as twkicad
    from tw.sch.style import _netlist_partition
    assert abs(font.width("I2C_SDA") - 7.8232) < 1e-3 and abs(font.ink_width("U101_2") - 6.744) < 1e-3     # KiCad's numbers
    assert font.width("~{RESET}") == font.width("RESET") and font.width("WWW") > 2 * font.width("iii")
    pid = ProjectStore().import_copy(FIXTURE, "Sch edit demo").id

    async def go():
        webapp = make_app()
        app = webapp["app"]
        async with TestClient(TestServer(webapp)) as c:
            rt = app.rt(pid)
            p = rt.p
            base = f"/api/projects/{pid}/schematic"
            mcu = os.path.join(p.tw.hw, "mcu.kicad_sch")
            sheets = (await (await c.get(base)).json())["sheets"]
            mcu_np = next(s_["name_path"] for s_ in sheets if s_["file"] == "mcu.kicad_sch")
            lab = next(l for s_ in sheets for l in s_["labels"] if l["text"] == "I2C_SDA")
            assert lab["box"][2] - lab["box"][0] > font.width("I2C_SDA") or lab["box"][3] - lab["box"][1] > font.width("I2C_SDA"), lab
            r = await c.post(base + "/edit", json={"ops": [{"op": "fields", "ref": "R8", "fields": {"Value": "3.3k", "LCSC": "C25890"}}],
                                                   "label": "R8: value, LCSC code"})
            js = await r.json()
            assert r.status == 200 and js["history"]["undo"] == 1 and "R8.Value = 3.3k" in js["changes"], js
            t = open(mcu).read()
            assert '(property "Value" "3.3k"' in t and '"C25890"' in t
            assert any("R8.Value = 3.3k" in u for u in rt.user_changes), rt.user_changes
            r = await c.post(base + "/edit", json={"ops": [{"op": "flags", "ref": "R8", "dnp": True}], "label": "R8: not fitted"})
            assert r.status == 200, await r.text()
            nl = Netlist.load(twkicad.netlist(p.tw.sch, os.path.join(p.tw.build, "t.net")))
            assert nl.parts["R8"]["dnp"], nl.parts["R8"]
            joined = set(_netlist_partition(nl))
            # a local label's net: both of the sheet's I2C_SDA labels; a hierarchical label with its sheet pin
            r = await c.post(base + "/edit", json={"ops": [{"op": "rename", "from": "I2C_SDA", "to": "SDA", "kind": "label", "sheet": mcu_np}]})
            js = await r.json()
            assert r.status == 200 and "Renamed I2C_SDA to SDA (2 labels)" in js["changes"][0], js
            r = await c.post(base + "/edit", json={"ops": [{"op": "rename", "from": "USB_D_P", "to": "USB_DP", "kind": "hierarchical_label", "sheet": mcu_np}]})
            js = await r.json()
            assert r.status == 200 and "1 sheet pin" in js["changes"][0] and js["board_out_of_date"], js
            root_t = open(p.tw.sch).read()
            assert root_t.count('(pin "USB_DP"') == 1 and root_t.count('(pin "USB_D_P"') == 1, "only the MCU sheet's pin follows"
            nl = Netlist.load(twkicad.netlist(p.tw.sch, os.path.join(p.tw.build, "t.net")))
            assert set(_netlist_partition(nl)) == joined, "a rename changed what is connected"
            assert any(n.endswith("USB_DP") for n in nl.nets) and any(n.endswith("/SDA") for n in nl.nets), sorted(nl.nets)[:30]
            for to, why in (("I2C_SCL", "already a label"), ("GND", "supply"), ("TWO WORDS", "no spaces")):
                r = await c.post(base + "/edit", json={"ops": [{"op": "rename", "from": "SDA", "to": to, "kind": "label", "sheet": mcu_np}]})
                assert r.status == 422 and why in (await r.json())["error"], (to, await r.text())
            hist = await (await c.get(base + "/history")).json()
            assert hist["undo"] == 4 and hist["undo_label"].startswith("Renamed USB_D_P"), hist
            # undo twice: the names come back; redo once
            assert (await c.post(base + "/undo", json={})).status == 200 and (await c.post(base + "/undo", json={})).status == 200
            t = open(mcu).read()
            assert t.count('(label "I2C_SDA"') == 2 and '(hierarchical_label "USB_D_P"' in t and '(label "SDA"' not in t
            r = await c.post(base + "/redo", json={})
            assert r.status == 200 and open(mcu).read().count('(label "SDA"') == 2
            # refused while Claude works, and while KiCad has the schematic open
            app.agent_busy = lambda _pid: True
            r = await c.post(base + "/edit", json={"ops": [{"op": "fields", "ref": "R8", "fields": {"Value": "1k"}}]})
            assert r.status == 409 and "Claude is working" in (await r.json())["error"]
            app.agent_busy = lambda _pid: False
            rt.live["sch_open"] = True
            r = await c.post(base + "/edit", json={"ops": [{"op": "fields", "ref": "R8", "fields": {"Value": "1k"}}]})
            assert r.status == 409 and "open in KiCad" in (await r.json())["error"]
            rt.live["sch_open"] = False
            # a field the user set by hand, changed in a later run by Claude: listed for the user's OK
            assert boardedit.handmade(p)["fields"]["R8"]["Value"] == "3.3k"
            a = history.snapshot(p.root, "the user's edits")
            t = open(mcu).read()
            with open(mcu, "w") as f:
                f.write(t.replace('(property "Value" "3.3k"', '(property "Value" "10k"', 1))
            b = history.snapshot(p.root, "Claude's run")
            items = approvals.review_run(p, a, b, on=dict(approvals.DEFAULTS), handmade=boardedit.handmade(p))
            hm = [x for x in items if x["kind"] == "handmade" and x.get("ref") == "R8"]
            assert hm and "value 3.3k -> 10k" in hm[0]["title"] and "by hand" in hm[0]["detail"], items
            rt.stop()
    asyncio.run(go())


@test(needs=("kicad",))
def schematic_generator_on_a_big_part():
    """A BGA-like part with sixteen supplies of its own, its capacitors drawn aside in the project's row style, its
    ground balls stacked on one point, and a diode the script names D101 beside an LED that numbers itself. The layout
    stays quick (KiCad's power library was parsed again for every rail it has no symbol for: minutes on an RT1176),
    each capacitor set aside says which ball it serves and the layout is asked to keep it there (on the bottom, under
    the BGA), the block stays within its width, the LED takes D102, and KiCad's netlist has exactly what was asked (a
    second D101 had joined VSYS to GND; stacked balls had left their ground symbol on nothing). The script's placement
    constraints give way to the user's, and two parts given one reference stop the write."""
    from tw.sch import Design, finish, Part, kisch, builder
    from tw.sch.auto import Page, Group, _project_conventions, _farads
    from tw.sch.kisch import make_ic
    from tw.examples.demo_board import catalog
    from tw import sexp, placeplan
    assert [round(_farads(v) * 1e9, 3) for v in ("100n", "2u2", "10u 25V", "4.7u")] == [100, 2200, 10000, 4700] and _farads("x") is None
    cat = catalog()
    rails = [f"VDD_R{i}" for i in range(16)]
    sym = make_ic("BALLS", [{"left": [(f"A{i + 1}", rails[i], "power_in") for i in range(16)],
                             "right": [(f"B{i + 1}", f"IO{i}", "bidirectional") for i in range(6)],
                             "bottom": [("C1", "GND", "power_in"), ("C2", "GND", "power_in"), ("C3", "GND", "power_in")],
                             "width": 20.32}], ref="U", value="BALLS")
    pins = {str(kisch.find(q, "number")[1]): q for sub in kisch.findall(sym.tree, "symbol") for q in kisch.findall(sub, "pin")}
    at0 = kisch.find(pins["C1"], "at")
    for n in ("C2", "C3"):                                     # the ground balls on one point, as libraries draw a BGA
        at = kisch.find(pins[n], "at")
        at[1], at[2] = at0[1], at0[2]
    cat["BALLS"] = Part(kisch.LibSymbol(sym.name, sym.tree), "Package_BGA:BGA-25_5x5_4.0x4.0mm", "BALLS", "BALLS", "x", "")
    root = os.path.join(TMP, "bigpart")
    hw = os.path.join(root, "hardware", "b")
    os.makedirs(hw)
    json.dump({"name": "B", "kicad_project": "hardware/b/b.kicad_pro"}, open(os.path.join(root, "tracewright.json"), "w"))
    parsed, orig = [], sexp.parse
    sexp.parse = lambda *a, **k: parsed.append(1) or orig(*a, **k)
    try:
        kisch._LIBS.clear(), builder._STOCK.clear(), builder._POWER.clear()
        d = Design("b", title="Big part", company="t")
        top = d.root("Cover", paper="A4")
        sh = d.sheet("Supplies", "supplies.kicad_sch", "Supplies", paper="A3")
        top.subsheet(sh, (38.1, 40.64), (50.8, 25.4), [])
        pg = Page(d, sh, base=100, catalog=cat, conventions=dict(_project_conventions(), decoupling="row"))
        g = pg.group("BIG PART")
        u = g.part("BALLS", "U", ref="U101")
        for i, r in enumerate(rails):
            g.decouple(u, f"A{i + 1}", ["C100n"], r)
        g.power(u, ["C1", "C2", "C3"], "GND")
        for i in range(6):
            g.net(u, f"B{i + 1}", f"IO{i}")
        g2 = pg.group("INDICATORS")
        d1 = g2.part("LED_R", "D", ref="D101")
        g2.power(d1, "1", "GND")
        g2.net(d1, "2", "LAMP")
        g2.led("+3V3", "R1k", "LED_R")                         # numbers itself: D102, not a second D101
        t0 = time.time()
        pg.layout()
        took = time.time() - t0
    finally:
        sexp.parse = orig
    assert took < 15 and len(parsed) <= 6, (round(took, 1), len(parsed))
    bb = g.bbox()
    assert bb[2] - bb[0] <= Group.WIDE + 30, bb               # shelves below, not one row off the paper
    d.write(hw)
    refs = [i.ref for i in sh.insts]
    assert refs.count("D101") == 1 and "D102" in refs, sorted(r for r in refs if r.startswith("D"))
    txt = open(os.path.join(hw, "supplies.kicad_sch"), encoding="utf-8").read()
    assert all(f"near U101 pin A{i + 1}" in txt for i in range(16)), [i for i in range(16) if f"near U101 pin A{i + 1}" not in txt]
    plan = placeplan.load(hw)
    near = {c["ref"]: c for c in plan["constraints"] if c["kind"] == "near" and c["by"] == "script"}
    side = {c["ref"]: c for c in plan["constraints"] if c["kind"] == "side" and c["by"] == "script"}
    assert len(near) == 16 and all(c["to"].startswith("U101.A") and c["max_mm"] == 3 for c in near.values()), list(near.values())[:2]
    assert set(side) == set(near) and all(c["side"] == "B" for c in side.values()), side
    open(os.path.join(hw, "b.kicad_pro"), "w").write("{}")
    r = finish(env.Project(root))
    assert r.get("connections") == "as asked", r.get("connections")
    one = sorted(near)[0]                                     # the user's own constraint wins over the script's
    placeplan.add_constraint(hw, {"kind": "near", "ref": one, "to": near[one]["to"], "max_mm": 2}, by="user")
    again = placeplan.replace_script(hw, pg.near)
    cs = placeplan.load(hw)["constraints"]
    assert not any(c["ref"] == one and c["kind"] == "near" for c in again) and len(again) == 31, len(again)
    assert [c["max_mm"] for c in cs if c["ref"] == one and c["kind"] == "near"] == [2.0]
    d2 = Design("dup", title="Dup", company="t")              # two parts, one reference
    sh2 = d2.root("Dup", paper="A4")
    pg2 = Page(d2, sh2, base=0, catalog=cat)
    g3 = pg2.group("TWO")
    for key in ("R1k", "R10k"):
        r_ = g3.part(key, "R", ref="R5")
        g3.power(r_, "1", "+3V3")
        g3.power(r_, "2", "GND")
    pg2.layout()
    try:
        d2.write(os.path.join(TMP, "dup"))
        raise AssertionError("two R5s were written")
    except ValueError as e:
        assert "R5" in str(e) and "KiCad would join their nets" in str(e), e


@test(needs=("kicad",))
def schematic_bundles_and_the_cover_page():
    """Six signals between two sheets travel as one bus ({SENSE_LINE}: one pin per sheet on the cover, the members'
    plain labels on each sheet join it by name, as measured with kicad-cli); a seventh, to a third sheet, keeps its own
    pin; the cover page is laid out again around the pins (the script left the sheet symbols on top of each other and
    the contents on them); KiCad's netlist is as asked and its plot has no overlaps. On the header the grounds between
    the signals had no room for their symbols and became labels: once the signals' labels are plain, so are theirs (a
    flag beside a plain label runs into its text). `./tw schematic` runs it in the foreground and its last line says
    it is done."""
    import subprocess
    from tw import sexp
    root = os.path.join(TMP, "bundles")
    os.makedirs(os.path.join(root, "design"))
    hw = os.path.join(root, "hardware", "b")
    json.dump({"name": "B", "kicad_project": "hardware/b/b.kicad_pro", "schematic": {"style": "hierarchical"}},
              open(os.path.join(root, "tracewright.json"), "w"))
    script = f"""import sys
sys.path.insert(0, {os.path.join(ROOT, "tracewright", "toolkit")!r})
from tw import env
from tw.sch import Design, finish, Part, stock
from tw.sch.auto import Page
from tw.sch.kisch import make_ic
from tw.examples.demo_board import catalog
cat = catalog()
cat["BIG"] = Part(make_ic("BIG", [{{"right": [(str(i + 1), f"S{{i}}", "bidirectional") for i in range(7)],
                                    "left": [("8", "VDD", "power_in"), ("9", "GND", "power_in")], "width": 12.7}}], ref="U", value="BIG"),
                  "Package_SO:SOIC-16_3.9x9.9mm_P1.27mm", "BIG", "BIG", "x", "")
cat["HDR9"] = Part(make_ic("HDR9", [{{"left": [(str(i + 1), f"P{{i + 1}}", "passive") for i in range(9)], "width": 7.62}}], ref="J", value="HDR9"),
                   "Connector_PinHeader_2.54mm:PinHeader_1x09_P2.54mm_Vertical", "HDR9", "HDR9", "x", "")
d = Design("b", title="Bundles", company="t")
top = d.root("Cover", paper="A4")
a = d.sheet("Chip", "chip.kicad_sch", "The chip", paper="A4", description="the chip")
b = d.sheet("Header", "header.kicad_sch", "The header", paper="A4", description="the header")
c = d.sheet("Led", "led.kicad_sch", "The light", paper="A4", description="the light")
top.subsheet(a, (25.4, 25.4), (25.4, 12.7), [])
top.subsheet(b, (30.48, 27.94), (25.4, 12.7), [])          # on top of the first, as a script might leave it
top.subsheet(c, (33.02, 30.48), (25.4, 12.7), [])
d.contents((27.94, 30.48))
names = [f"SENSE_LINE_{{i:02d}}" for i in range(6)] + ["IRQ"]
pa = Page(d, a, base=100, catalog=cat)
g = pa.group("CHIP")
u = g.part("BIG", "U", ref="U101")
g.power(u, "8", "+3V3")
g.power(u, "9", "GND")
for i, n in enumerate(names):
    g.net(u, str(i + 1), n)
pa.layout()
pb = Page(d, b, base=200, catalog=cat)
g = pb.group("HEADER")
j = g.part("HDR9", "J", ref="J201")
for pin, n in zip("124578", names[:6]):
    g.net(j, pin, n)
for pin in "369":                                           # grounds between the signals, as on a board-to-board connector
    g.power(j, pin, "GND")
pb.layout()
pc = Page(d, c, base=300, catalog=cat)
g = pc.group("LIGHT")
r = g.part("R1k", "R", ref="R301")
g.net(r, "1", "IRQ")
g.power(r, "2", "GND")
pc.layout()
d.write({hw!r})
print(finish(env.project({root!r}))["connections"])
"""
    open(os.path.join(root, "design", "schematic.py"), "w").write(script)
    os.makedirs(hw, exist_ok=True)
    open(os.path.join(hw, "b.kicad_pro"), "w").write("{}")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tracewright", "toolkit", "tw", "cli.py"), "schematic"], cwd=root,
                       capture_output=True, text=True, timeout=600)
    lines = [l for l in r.stdout.strip().splitlines() if l.strip()]
    assert r.returncode == 0 and lines and lines[-1].startswith("Schematic done in"), (r.returncode, r.stdout[-800:], r.stderr[-1500:])
    assert "laid out chip.kicad_sch" in r.stderr and "Schematic done:" in r.stderr, r.stderr[-800:]
    rep = json.load(open(os.path.join(root, "build", "schematic-report.json")))
    assert rep["connections"] == "as asked" and rep["style"]["ok"], (rep.get("connections"), rep.get("style"))
    assert rep["plot"]["count"] == 0, rep["plot"]
    cover = open(os.path.join(hw, "b.kicad_sch"), encoding="utf-8").read()
    t = sexp.parse(cover)
    sheets = [n for n in t[1:] if isinstance(n, list) and n and n[0] == "sheet"]
    pins = sorted(str(q[1]) for s in sheets for q in sexp.findall(s, "pin"))
    assert pins == ["IRQ", "IRQ", "{SENSE_LINE}", "{SENSE_LINE}"], pins         # six signals: one bus; IRQ alone
    assert '(bus_alias "SENSE_LINE"' in cover and "SENSE_LINE_05" in cover, cover[:400]
    boxes = []
    for s in sheets:
        at, size = sexp.find(s, "at"), sexp.find(s, "size")
        boxes.append((float(at[1]), float(at[2]), float(at[1]) + float(size[1]), float(at[2]) + float(size[2])))
    for i, a_ in enumerate(boxes):                                             # pulled apart
        for b_ in boxes[i + 1:]:
            assert a_[2] <= b_[0] or b_[2] <= a_[0] or a_[3] <= b_[1] or b_[3] <= a_[1], boxes
    # a block diagram: the boxes joined by level lines, each saying what is on it and its page; the plain contents list gone
    mid = next(s_ for s_ in sheets if any(str(q[2]) == "Chip" for q in sexp.findall(s_, "property")))
    at = {(str(q[1]), i): [float(v) for v in sexp.find(q, "at")[1:3]] for i, s_ in enumerate(sheets) for q in sexp.findall(s_, "pin")}
    bus = [v for (n, _), v in at.items() if n == "{SENSE_LINE}"]
    assert abs(bus[0][1] - bus[1][1]) < 0.01 and len([n for n in t[1:] if isinstance(n, list) and n and n[0] == "bus"]) == 1, (bus, mid[1][:3])
    assert "CONTENTS" not in cover and '"The chip"' in cover and '(text "2"' in cover, cover[:300]
    chip = open(os.path.join(hw, "chip.kicad_sch"), encoding="utf-8").read()
    assert chip.count("(bus_entry") == 6, chip.count("(bus_entry")               # each name's wire runs on to the bus
    assert 'hierarchical_label "{SENSE_LINE}"' in chip and '(label "SENSE_LINE_00"' in chip and '(bus_alias "SENSE_LINE"' in chip, chip[-600:]
    header = open(os.path.join(hw, "header.kicad_sch"), encoding="utf-8").read()
    assert '(global_label "GND"' not in header, header.count('(global_label "GND"')     # symbols, or plain labels: no flags


@test(needs=("kicad",))
def schematic_engine_connectors_dividers_power_bars():
    """The layout engine's newer patterns, through KiCad: a connector that opens a group faces its circuit
    (mirrored, pin 1 still on top) and one that follows faces back; an IC's supply pins on one side share a bar
    and one symbol; a divider stands top to bottom with its tap labelled and its filter capacitor beside --
    KiCad's netlist has exactly what was asked, and nothing overlaps on the plotted sheet."""
    from tw.sch import Design, finish, Part, stock
    from tw.sch.auto import Page
    from tw.sch.kisch import make_ic
    from tw.sch.auto import LEFT, RIGHT
    from tw.examples.demo_board import catalog
    from tw.netlist import Netlist
    from tw.checks import load_all, REGISTRY
    from tw.checks.context import Context
    cat = catalog()
    cat["SENSOR"] = Part(make_ic("SENSOR3V", [{"left": [("1", "SDA", "bidirectional"), ("2", "SCL", "input"), ("3", "INT", "output")],
                                               "right": [("9", "NC", "no_connect")],
                                               "top": [("4", "VDD", "power_in"), ("5", "VDDIO", "power_in"), ("6", "VDDA", "power_in")],
                                               "bottom": [("7", "GND", "power_in"), ("8", "GNDA", "power_in")], "width": 12.7}],
                              ref="U", value="SENSOR3V"), "Package_LGA:LGA-8_2x2mm_P0.5mm", "SENSOR3V", "SENSOR3V", "x", "")
    cat["R100k"] = Part(stock("Device", "R"), "Resistor_SMD:R_0402_1005Metric", "100k", "0402WGF1003TCE", "UNI-ROYAL", "C25741")
    cat["R33k"] = Part(stock("Device", "R"), "Resistor_SMD:R_0402_1005Metric", "33k", "0402WGF3302TCE", "UNI-ROYAL", "C25779")
    root = os.path.join(TMP, "engine")
    hw = os.path.join(root, "hardware", "e")
    os.makedirs(hw)
    json.dump({"name": "E", "kicad_project": "hardware/e/e.kicad_pro"}, open(os.path.join(root, "tracewright.json"), "w"))
    d = Design("e", title="Engine", company="t")
    top = d.root("Cover", paper="A4")
    sh = d.sheet("IO", "io.kicad_sch", "IO", paper="A4")
    top.subsheet(sh, (38.1, 40.64), (50.8, 25.4), [])
    pg = Page(d, sh, base=100, catalog=cat)
    g = pg.group("SENSOR PORT")
    j = g.part("JST4", "J", ref="J101")                        # opens the group: faces right, toward the sensor
    assert j.mirror == "y" and all(j.pin_dir(n) == RIGHT for n in ("1", "2", "3", "4")), (j.mirror, [j.pin_dir(n) for n in "1234"])
    assert j.pin("1")[1] < j.pin("4")[1]                       # mirrored, not turned: pin 1 stays on top
    g.power(j, "1", "GND")
    g.power(j, "2", "+3V3")
    g.net(j, "3", "SDA")
    g.net(j, "4", "SCL")
    u = g.part("SENSOR", "U", ref="U101")
    g.power(u, ["4", "5", "6"], "+3V3")                         # three supply pins on top: one bar, one symbol
    g.power(u, ["7", "8"], "GND")
    g.net(u, "1", "SDA")
    g.net(u, "2", "SCL")
    g.net(u, "3", "SENSE_INT")
    g.nc(u, "9")
    j2 = g.part("JST4", "J", ref="J102")                       # after the sensor: faces back, left, as drawn
    assert j2.mirror is None and all(j2.pin_dir(n) == LEFT for n in "1234")
    g.power(j2, "1", "GND")
    g.net(j2, "2", "SENSE_INT")
    g.nc(j2, "3")
    g.nc(j2, "4")
    rt_, rb_, cref = g.divider("+5V", "VIN_SENSE", "R100k", "R33k", cap="C100n", kind="analog")
    g.finish()
    pg.layout()
    d.write(hw)
    open(os.path.join(hw, "e.kicad_pro"), "w").write("{}")
    proj = env.Project(root)
    r = finish(proj)
    assert r.get("connections") == "as asked", r
    assert not r.get("crowded"), r.get("crowded")
    nl = Netlist.load(os.path.join(proj.build, "e.net"))
    assert {nl.net_of("U101", p_) for p_ in ("4", "5", "6")} == {"+3V3"} and {nl.net_of("U101", p_) for p_ in ("7", "8")} == {"GND"}
    assert nl.net_of(rt_, "1") == "+5V" and nl.net_of(rt_, "2") == nl.net_of(rb_, "1") == nl.net_of(cref, "1") == "VIN_SENSE"
    assert nl.net_of(rb_, "2") == nl.net_of(cref, "2") == "GND"
    text = open(os.path.join(hw, "io.kicad_sch")).read()
    assert text.count("(mirror y)") == 1, text.count("(mirror y)")
    # the bar: one +3V3 symbol for the sensor's three pins (another for the connector's pin 2), not four
    n33 = len(re.findall(r'\(lib_id "[^"]*:\+3V3"\)', text))                  # placed symbols (not the library's)
    assert n33 == 2, n33
    load_all()
    reg_ = {c.id: c for c in REGISTRY} if isinstance(REGISTRY, list) else REGISTRY
    ctx = Context(proj)
    for cid in ("sch.render", "sch.text", "sch.wiring"):
        fs = [f for f in reg_[cid].fn(ctx) if f.severity in ("error", "warning")]
        assert not fs, (cid, [f.message for f in fs][:5])
    st = [f.message for f in reg_["sch.style"].fn(ctx) if f.severity in ("error", "warning") and "title block" not in f.message]
    assert not st, st                                         # the bars' joints: no four-way junctions


def _random_ic(rnd, name):
    """A box symbol with a random number of signal pins each side, supply pins on top, grounds below."""
    from tw.sch.kisch import make_ic
    n, sides = 1, {}
    for side, prefix, kind in (("left", "PA", "bidirectional"), ("right", "PB", "output")):
        pins = []
        for i in range(rnd.randint(2, 6)):
            pins.append((str(n), f"{prefix}{i}", rnd.choice((kind, "input", "bidirectional"))))
            n += 1
        sides[side] = pins
    sides["top"] = [(str(n + i), nm, "power_in") for i, nm in enumerate(rnd.sample(["VDD", "VDDA", "VBAT", "VIO"], rnd.randint(1, 3)))]
    n += len(sides["top"])
    sides["bottom"] = [(str(n + i), nm, "power_in") for i, nm in enumerate(["GND", "GNDA"][:rnd.randint(1, 2)])]
    return make_ic(name, [{**sides, "width": 12.7}], ref="U", value=name), sides


def _random_schematic(seed, root):
    """One random sheet for the engine (see schematic_engine_property_random_circuits): the project, and what was
    asked -- (ref, pin, net) on / not on it, (part, {nets it joins}), (ref, pin) left alone, the spec."""
    import random
    from tw.sch import Design, Part
    from tw.sch.auto import Page
    from tw.examples.demo_board import catalog
    rnd = random.Random(seed)
    cat = catalog()
    hw = os.path.join(root, "hardware", "p")
    os.makedirs(hw)
    json.dump({"name": "P", "kicad_project": "hardware/p/p.kicad_pro"}, open(os.path.join(root, "tracewright.json"), "w"))
    d = Design("p", title=f"Property {seed}", company="t")
    top = d.root("Cover", paper="A4")
    sh = d.sheet("IO", "io.kicad_sch", "IO", paper="A3")
    top.subsheet(sh, (38.1, 40.64), (50.8, 25.4), [])
    pg = Page(d, sh, base=100, catalog=cat)
    on, off, between, alone, spec = [], [], [], [], []   # (ref, pin, net) on / not on it; (ref, {nets}); (ref, pin)
    names = [f"SIG_{i}" for i in range(1, 9)]
    for gi in range(rnd.randint(2, 3)):
        sym, sides = _random_ic(rnd, f"IC{seed}_{gi}")
        key = f"IC{gi}"
        cat[key] = Part(sym, "Package_QFP:LQFP-32_7x7mm_P0.8mm", f"IC{seed}_{gi}", f"IC{seed}_{gi}", "x", "")
        g = pg.group(f"BLOCK {gi + 1}")
        u = g.part(key, "U")
        ref = u.ref
        rails = rnd.sample(["+3V3", "+5V", "+1V8"], 2)
        tops = [p_[0] for p_ in sides["top"]]
        if len(tops) >= 2 and rnd.random() < 0.5:
            g.power(u, tops, rails[0])
            on += [(ref, p_, rails[0]) for p_ in tops]
            spec.append(("power bar", ref, tops, rails[0]))
        else:
            for p_ in tops:
                rail = rnd.choice(rails)
                if rnd.random() < 0.6:
                    caps = rnd.choice((["C100n"], ["C10u", "C100n"]))
                    crefs = g.decouple(u, p_, caps, rail)
                    on.append((ref, p_, rail))
                    between += [(c, {rail, "GND"}) for c in crefs]
                    spec.append(("decouple", ref, p_, rail, crefs))
                else:
                    g.power(u, p_, rail)
                    on.append((ref, p_, rail))
                    spec.append(("power", ref, p_, rail))
        gnds = [p_[0] for p_ in sides["bottom"]]
        g.power(u, gnds, "GND")
        on += [(ref, p_, "GND") for p_ in gnds]
        for p_, _, _ in sides["left"] + sides["right"]:
            what = rnd.choice(("net", "net", "pull", "series", "indicator", "nc"))
            name = rnd.choice(names)
            if what == "net":
                g.net(u, p_, name)
                on.append((ref, p_, name))
            elif what == "pull":
                to = rnd.choice((rails[0], "GND"))
                r = g.pull(u, p_, "R10k", to, net=name)
                on.append((ref, p_, name))
                between.append((r, {name, to}))
            elif what == "series":
                r = g.series(u, p_, "R68", name)
                between.append((r, {("pin", ref, p_), name}))
                off.append((ref, p_, name))
            elif what == "indicator":
                r, led = g.indicator(u, p_, "R1k", "LED_R")
                between += [(r, {("pin", ref, p_), ("mid", r)}), (led, {("mid", r), "GND"})]
            else:
                g.nc(u, p_)
                alone.append((ref, p_))
            spec.append((what, ref, p_, name))
        if rnd.random() < 0.5:
            mid = f"VSENSE_{gi}"
            refs = g.divider("+5V", mid, "R10k", "R4k7", cap="C100n" if rnd.random() < 0.5 else None)
            between += [(refs[0], {"+5V", mid}), (refs[1], {mid, "GND"})] + [(c, {mid, "GND"}) for c in refs[2:]]
            spec.append(("divider", refs))
        if rnd.random() < 0.4:
            r, led = g.led(rails[0], "R1k", "LED_R")
            between += [(r, {rails[0], ("mid", r)}), (led, {("mid", r), "GND"})]
            spec.append(("led", r, led))
        g.finish()
    pg.layout()
    d.write(hw)
    open(os.path.join(hw, "p.kicad_pro"), "w").write("{}")
    return env.Project(root), on, off, between, alone, spec


@test(needs=("kicad",))
def schematic_engine_property_random_circuits():
    """The layout engine on random circuits (seeded): ICs with random pins, each pin given at random a label, a
    pull-up or -down, a series resistor, an LED, a supply or its decoupling, or no connection; dividers and power
    LEDs beside. KiCad's netlist has exactly what was asked -- every pin on its net, the parts between the nets
    they were asked to join, no two asked nets merged, the unconnected pins alone -- no wire joins nets by
    touching, the drawing keeps the conventions, and nothing collides on a sheet the engine calls clear (where
    it ran out of room it says so, and the parts it could not fit in line are drawn beside, joined by labels)."""
    from tw.sch import finish
    from tw.netlist import Netlist
    from tw.checks import load_all, REGISTRY
    from tw.checks.context import Context
    load_all()
    reg_ = {c.id: c for c in REGISTRY} if isinstance(REGISTRY, list) else REGISTRY
    aside = patterns = collided = 0
    for seed in _seeds(5, 11):
        proj, on, off, between, alone, spec = _random_schematic(seed, os.path.join(TMP, f"prop-sch-{seed}"))
        r = finish(proj, erc=False)
        where = f"seed {seed}: " + json.dumps(spec)[:600]
        assert r.get("connections") == "as asked", (where, r.get("connections"))
        aside += len(r.get("crowded") or [])           # drawn beside the part, joined by labels: right, if less tidy
        patterns += len(spec)
        nl = Netlist.load(os.path.join(proj.build, "p.net"))
        full = lambda ref_, pin_: nl.pin.get((ref_, str(pin_)))
        for ref_, pin_, net in on:
            assert nl.net_of(ref_, pin_) == net, (where, ref_, pin_, net, nl.net_of(ref_, pin_))
        for ref_, pin_, net in off:
            assert nl.net_of(ref_, pin_) != net, (where, ref_, pin_, "joined straight to", net)
        for ref_, pin_ in alone:
            got = full(ref_, pin_)
            assert got is None or got.startswith("unconnected-"), (where, ref_, pin_, got)
        mids = {}
        for part, want in between:
            got = {nl.net_of(part, "1"), nl.net_of(part, "2")}
            named = {w for w in want if isinstance(w, str)}
            assert named <= got, (where, part, want, got)
            for w in want:
                if isinstance(w, tuple) and w[0] == "pin":
                    assert nl.net_of(w[1], w[2]) in got, (where, part, "not on", w, got)
                elif isinstance(w, tuple) and w[0] == "mid":
                    rest = got - named - ({nl.net_of(x[1], x[2]) for x in want if isinstance(x, tuple) and x[0] == "pin"})
                    assert len(rest) == 1, (where, part, want, got)
                    mids.setdefault(w[1], set()).update(rest)
        assert all(len(v) == 1 for v in mids.values()), (where, mids)          # an LED's resistor and LED share one net
        asked = collections.defaultdict(set)
        for ref_, pin_, net in on:
            asked[net].add(full(ref_, pin_))
        merged = [n for n, got in asked.items() if len(got) != 1]
        assert not merged, (where, {n: asked[n] for n in merged})
        seen = collections.defaultdict(set)
        for n, got in asked.items():
            seen[next(iter(got))].add(n)
        joined = {k: v for k, v in seen.items() if len(v) > 1}
        assert not joined, (where, "asked nets merged into one:", joined)
        ctx = Context(proj)
        col = [f.message for f in reg_["sch.render"].fn(ctx) if f.severity in ("error", "warning")]
        if col:                        # only where the engine said it ran out of room (finish() reports it as crowded)
            collided += 1
            assert r.get("crowded"), (where, "collisions on a sheet the engine called clear:", col[:5])
        fs = [f.message for f in reg_["sch.wiring"].fn(ctx) if f.severity in ("error", "warning")]
        assert not fs, (where, "sch.wiring", fs[:5])
        st = [f.message for f in reg_["sch.style"].fn(ctx) if f.severity in ("error", "warning") and "title block" not in f.message]
        assert not st, (where, st[:5])
    print(f"    {patterns} patterns on {len(_seeds(5, 11))} random sheets: {aside} drawn beside their part, "
          f"{collided} sheet{'s' if collided != 1 else ''} with a collision where the engine said it was crowded")


@test(needs=("node",))
def block_diagram_geometry():
    """The guided start's block diagram, laid out at three widths: no wire crosses a block or another wire's
    label, no two wires overlap, labels do not collide (tests/diagram_check.mjs, in Node)."""
    import subprocess
    r = subprocess.run(["node", os.path.join(ROOT, "tests", "diagram_check.mjs")], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, (r.stdout + r.stderr)[-1500:]


@test(needs=("kicad",))
def schematic_reads_and_flows():
    """The demo's sheets get a readability score (0-100) with the parts that make it up."""
    from tw.sch import readability
    p = fixture_copy("readable")
    r = readability.score(p)
    assert r["total"] is not None and 0 <= r["total"] <= 100 and r["sheets"], r
    assert all(set(s["parts"]) >= {"crossings", "corners", "labels", "critic"} for s in r["sheets"] if s.get("score") is not None)


@test()
def pages_fill_in_even_rows_clear_of_the_title_block():
    """Blocks side by side are as tall as each other, rows run the width of the sheet, nothing overlaps or lies on the title
    block; too much for the sheet is None, never a squeeze."""
    from tw.sch import compose
    import random
    for seed in range(60):
        rnd = random.Random(seed)
        n = rnd.randint(1, 13)
        sizes = [(rnd.uniform(35, 120), rnd.uniform(25, 90)) for _ in range(n)]
        for W, H in ((297, 210), (420, 297), (594, 420)):
            got = compose.page(sizes, W, H)
            if not got:
                continue
            rs = got["rects"]
            tb = (W - 15.24 - 115, H - 15.24 - 38, W, H)
            for i, (a, b) in enumerate(zip(rs, sizes)):
                assert a[2] - a[0] >= b[0] - 0.01 and a[3] - a[1] >= b[1] - 0.01, (seed, i)
                assert a[0] >= 15.2 and a[2] <= W - 15.2 and a[3] <= H - 15.2, (seed, i, a)
                assert not (a[2] > tb[0] and a[3] > tb[1]), (seed, i, a)
                for c in rs[i + 1:]:
                    assert a[2] <= c[0] + 0.01 or c[2] <= a[0] + 0.01 or a[3] <= c[1] + 0.01 or c[3] <= a[1] + 0.01, (seed, a, c)
            break
        else:
            assert sum(w * h for w, h in sizes) > 60000, (seed, "fits no sheet")
    assert compose.page([(900, 50)], 297, 210) is None


@test(needs=("kicad",))
def names_become_lines_where_a_line_reads_better():
    """In a block, two or three names of one net become a line round what is drawn, one name left on it; a net that leaves
    the sheet keeps a name of its own at the end; five or more, or no clear way, keep their names. Every pin stays joined to
    what it was (the drawing's own lines and dots, walked)."""
    from tw.sch import Design, Part, stock, wires
    from tw.sch.auto import Page
    R = Part(stock("Device", "R"), "Resistor_SMD:R_0402_1005Metric", "1k")
    Q = Part(stock("Transistor_FET", "2N7002"), "Package_TO_SOT_SMD:SOT-23", "FET")
    d = Design("w", title="w")
    d.root("Cover")
    p = Page(d, d.sheet("A", "a.kicad_sch", "A"), base=100, catalog={"R": R, "Q": Q})
    g = p.group("SWITCH")
    q = g.part("Q", "Q")
    g.net(q, "1", "DRIVE")
    g.power(q, "2", "GND")
    g.net(q, "3", "LOAD")
    a, b = g.part("R", "R"), g.part("R", "R")
    g.net(a, "1", "LOAD")
    g.net(a, "2", "SENSE")
    g.net(b, "1", "SENSE")
    g.net(b, "2", "OUT")
    p.layout()
    names = lambda: sorted(op[1] for op in g.ops if op[0] in ("label", "llabel"))
    before = names()
    assert before.count("LOAD") == 2 or before.count("SENSE") == 2, before
    wires.tidy(g)
    n = g.join_labels({"OUT"}) + wires.wire_nets(g, {"OUT"})
    wires.tidy(g)
    assert n >= 1 and all(names().count(k) == 1 for k in ("LOAD", "SENSE", "DRIVE", "OUT")), names()
    segs = wires._segments(g.ops)
    for net in ("LOAD", "SENSE"):
        ends = [q.pin("3"), a.pin("1")] if net == "LOAD" else [a.pin("2"), b.pin("1")]
        got = wires._touching(segs, [ends[0]])
        assert any(wires._on(ends[1], *s_) for s_ in got), (net, ends, got)
    tees = wires._tees(segs)
    dots = [op[1] for op in g.ops if op[0] == "junction"]
    assert all(any(abs(t_[0] - k[0]) + abs(t_[1] - k[1]) < 0.01 for k in dots) for t_ in tees), (tees, dots)


@test(needs=("kicad",))
def a_switching_regulator_is_drawn_as_its_data_sheet_does():
    """A buck converter's output drawn at the chip: the inductor straight out from the switch pin, the divider standing at the
    output with its middle wired back underneath to the feedback pin, the bootstrap capacitor over the switch line, a catch
    diode where there is one. No name stands for a wire, the switch node has no supply symbol, KiCad reads it as asked and
    nothing overlaps. A chip whose feedback pin is on the other side gets the same parts, joined by name."""
    from tw import env
    from tw.netlist import Netlist
    from tw.sch import Design, stock, finish
    from tw.sch.builder import Part
    from tw.sch.auto import Page, is_switch_node
    from tw.sch.kisch import make_ic
    import glob
    p = fixture_copy("bucks")
    for f in glob.glob(p.hw + "/*.kicad_sch"):
        os.remove(f)
    two = lambda sym, v, fp="Resistor_SMD:R_0402_1005Metric": Part(stock("Device", sym), fp, v)
    chip = lambda name, right, left: Part(make_ic(name, [{"right": right, "left": left, "width": 15.24}], ref="U", value=name),
                                          "Package_TO_SOT_SMD:SOT-23-6", name, name, "x", "")
    vin, en, gnd = ("1", "VIN", "power_in"), ("2", "EN", "input"), ("3", "GND", "power_in")
    cat = {"R100k": two("R", "100k"), "R22k": two("R", "22k"), "C22u": two("C", "22u 25V"), "C100n": two("C", "100n"), "L": two("L", "4u7 3A"),
           "DS": two("D_Schottky", "SS34"), "J": Part(stock("Connector", "Conn_01x04_Pin"), "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical", "IO"),
           "PLAIN": chip("PLAIN", [("4", "SW", "output"), ("5", "FB", "input"), ("6", "PG", "open_collector")], [vin, en, gnd]),
           "BOOT": chip("BOOT", [("6", "BST", "passive"), ("4", "SW", "output"), ("5", "FB", "input")], [vin, en, gnd]),
           "ASYNC": chip("ASYNC", [("4", "OUT", "output"), ("5", "FB", "input")], [vin, en, gnd]),
           "ODD": chip("ODD", [("4", "SW", "output")], [vin, en, gnd, ("5", "FB", "input")])}
    d = Design(p.stem, title="Bucks")
    d.root("Cover", paper="A4")
    s1 = d.sheet("Bucks", "bucks.kicad_sch", "Bucks", paper="A3")
    a = Page(d, s1, base=100, catalog=cat)
    got, groups = {}, {}
    for key, out, kw in (("PLAIN", "+3V3", {"divider": ("R100k", "R22k"), "current": 2}), ("BOOT", "+5V", {"divider": ("R100k", "R22k"), "boot": ("6", "C100n")}),
                         ("ASYNC", "+6V", {"diode": "DS"}), ("ODD", "+1V8", {"divider": ("R100k", "R22k")})):
        g = groups[key] = a.group(key)
        u = g.part(key, "U")
        g.decouple(u, "1", ["C22u"], "+12V")
        g.power(u, "2", "+12V")
        g.power(u, "3", "GND")
        if key == "PLAIN":
            g.nc(u, "6")
        got[key] = (u.ref, g.switcher(u, "4", "5", out, "L", ["C22u", "C22u"], **kw))
    g = a.group("IO")
    j = g.part("J", "J")
    g.power(j, "1", "+12V", flag=True)
    g.power(j, "4", "GND", flag=True)
    g.power(j, "2", "+3V3")
    g.power(j, "3", "+5V")
    a.layout()
    for key in ("PLAIN", "BOOT", "ASYNC"):                               # wires, not names: every label lies on a line of its own drawing
        assert not [op for op in groups[key].ops if op[0] == "label"], (key, [op for op in groups[key].ops if op[0] == "label"])
    assert not [op for g in groups.values() for op in g.ops if op[0] == "power" and is_switch_node(op[1])]
    d.write(p.hw)
    s = finish(env.Project(p.root))
    assert s["connections"] == "as asked" and s["plot"]["count"] == 0, (s["connections"], s["plot"])
    nl = Netlist.load(os.path.join(p.build, p.stem + ".net"))
    short = lambda ref, pin: (nl.net_of(ref, pin) or "").rsplit("/", 1)[-1]
    u, (L, c1, c2, rt, rb) = got["PLAIN"]
    assert short(u, "4") == short(L, "1") == "SW_3V3" and short(L, "2") == short(c1, "1") == short(c2, "1") == short(rt, "1") == "+3V3"
    assert short(u, "5") == short(rt, "2") == short(rb, "1") == "FB_3V3" and short(rb, "2") == "GND"
    u, (L, c1, c2, rt, rb, cb) = got["BOOT"]
    assert short(cb, "2") == short(u, "4") == "SW_5V" and short(cb, "1") == short(u, "6") != "SW_5V"
    u, (L, c1, c2, dx) = got["ASYNC"]
    assert short(u, "5") == short(L, "2") == "+6V" and short(dx, "1") == short(u, "4") == "SW_6V" and short(dx, "2") == "GND"
    u, (L, c1, c2, rt, rb) = got["ODD"]
    assert short(u, "5") == short(rt, "2") == "FB_1V8" and short(u, "4") == short(L, "1") == "SW_1V8"
    assert is_switch_node("SW_3V3") and is_switch_node("BUCK_SW") and is_switch_node("LX1") and not is_switch_node("+3V3") and not is_switch_node("SWDIO")
    # the cover composed again, on a page it composed itself, is the same page
    from tw.sch import cover
    once = open(p.sch).read()
    twice, rep = cover.arrange(once, cover.rails(env.Project(p.root)))
    texts = lambda t: sorted((str(n[1]), tuple(cover._at(n)[:2])) for n in __import__("tw.sexp", fromlist=["x"]).parse(t)[1:] if isinstance(n, list) and n and n[0] == "text")
    assert not rep.get("arranged") or texts(once) == texts(twice), (texts(once), texts(twice))


@test(needs=("kicad",))
def filters_run_on_from_the_pin_and_parts_stand_across_two_pins():
    """A chain that ends in a connector's net is drawn in front of that connector on one line; parts side by side between two
    nets sit one above the other; an inductor across two pins of a chip stands at them with its capacitor hanging from the line.
    None of them counts as a support part drawn far from its pin, while a pull-up joined only by a name does."""
    import glob
    from tw import env
    from tw.netlist import Netlist
    from tw.sch import Design, stock, make_ic, finish
    from tw.sch.builder import Part
    from tw.sch.auto import Page
    from tw.checks.runner import run_all
    p = fixture_copy("runson")
    for f in glob.glob(p.hw + "/*.kicad_sch"):
        os.remove(f)
    two = lambda sym, v: Part(stock("Device", sym), "Resistor_SMD:R_0402_1005Metric", v)
    ic = make_ic("RADIO", [dict(width=17.78, left=[("1", "TX", "output"), ("2", "RX", "input"), ("3", "EN", "input")], top=[("8", "VDD", "power_in")],
                                right=[("4", "PA", "passive"), ("5", "RFO", "passive"), None, ("6", "SW", "passive"), ("7", "VREG", "passive")],
                                bottom=[("9", "GND", "power_in")])], ref="U", description="radio")
    cat = {"C39p": two("C", "39p"), "L9n1": two("L", "9n1"), "C3p9": two("C", "3p9"), "L15u": two("L", "15u"), "C470n": two("C", "470n"),
           "R10k": two("R", "10k"), "C100n": two("C", "100n"), "IC": Part(ic, "Package_DFN_QFN:QFN-24-1EP_4x4mm_P0.5mm_EP2.6x2.6mm", "RADIO"),
           "ANT": Part(stock("Connector", "Conn_Coaxial"), "Connector_Coaxial:U.FL_Hirose_U.FL-R-SMT-1_Vertical", "u.FL")}
    d = Design(p.stem, title="Radio")
    d.root("Cover", paper="A4")
    a = Page(d, d.sheet("Radio", "radio.kicad_sch", "Radio", paper="A3"), base=100, catalog=cat)
    g = a.group("ANTENNA")
    line = g.chain("RF_RFO", ["L9n1", "C3p9"], "RF_FLT", "C39p", "RF_ANT", taps={"RF_ANT": [("C3p9", "GND")]})
    j = g.part("ANT", "J")
    g.net(j, "1", "RF_ANT")
    g.power(j, "2", "GND")
    g = a.group("RADIO")
    u = g.part("IC", "U")
    g.decouple(u, "8", ["C100n"], "+3V3")
    g.power(u, "9", "GND")
    g.net(u, "1", "TXD")
    g.net(u, "2", "RXD")
    g.net(u, "3", "RADIO_EN")
    turned = g.chain("RXD", "R10k", "RF_RFO")                             # ends at a pin that faces right: read from the pin on
    dcdc = g.across(u, "6", "7", "L15u", ("RF_SW", "RF_VREG"), taps={"RF_VREG": [("C470n", "GND")]})
    pa = g.across(u, "4", "5", "L9n1", ("RF_PA", "RF_RFO"), taps={"RF_PA": [("C39p", "GND"), ("C39p", "GND")]})
    g = a.group("ENABLE")
    far = g.chain("+3V3", "R10k", "RADIO_EN")
    for net in ("TXD", "RXD"):
        d.net(net)
    a.layout()
    ants = next(q for q in a.groups if q.title == "ANTENNA")
    inst = {op[1].ref: op[1] for op in ants.ops if op[0] == "part"}
    c = inst[line[2]]
    ends = [c.pin("1"), c.pin("2")]
    assert abs(ends[0][1] - inst[j.ref].pin("1")[1]) < 1e-6 and max(e[0] for e in ends) < inst[j.ref].pin("1")[0], "the filter is not on the antenna's line"
    l1, l2 = inst[line[0]], inst[line[1]]
    assert abs(l1.pin("1")[0] - l2.pin("1")[0]) < 1e-6 and l2.pin("1")[1] < l1.pin("1")[1], "side by side: one above the other"
    d.write(p.hw)
    s = finish(env.Project(p.root))
    assert s["connections"] == "as asked" and s["plot"]["count"] == 0, (s["connections"], s["plot"])
    nl = Netlist.load(os.path.join(p.build, p.stem + ".net"))
    pins = lambda ref: {(nl.net_of(ref, q) or "").rsplit("/", 1)[-1] for q in ("1", "2")}
    assert pins(line[0]) == pins(line[1]) == {"RF_RFO", "RF_FLT"} and pins(dcdc[0]) == {"RF_SW", "RF_VREG"} and pins(dcdc[1]) == {"RF_VREG", "GND"}, (line, dcdc)
    assert (nl.net_of(turned[0], "1") or "").endswith("RXD"), "a chain drawn from its other end turned its part's pins round"
    assert pins(pa[0]) == {"RF_PA", "RF_RFO"} and pins(pa[1]) == pins(pa[2]) == {"RF_PA", "GND"}, pa
    assert not a.crowded, a.crowded
    res = run_all(env.Project(p.root), only=["sch.support"], offline=True, write=False)
    said = {f["where"]["ref"] for c in res["checks"] for f in c["findings"]}
    assert said <= {far[0]}, said


@test(needs=("kicad",))
def chains_and_bridge_legs_are_drawn_as_a_person_draws_them():
    """A signal through two-pin parts on one straight line, what hangs from it below and above, diodes the right way round;
    half a bridge standing; parts asked for one by one joined straight under the net's name. KiCad's netlist is as asked and
    nothing overlaps on the plot."""
    from tw import env
    from tw.netlist import Netlist
    from tw.sch import Design, stock, finish
    from tw.sch.builder import Part
    from tw.sch.auto import Page
    import glob
    p = fixture_copy("chains")
    for f in glob.glob(p.hw + "/*.kicad_sch"):
        os.remove(f)
    two = lambda sym, v: Part(stock("Device", sym), "Resistor_SMD:R_0402_1005Metric", v)
    cat = {"R1k": two("R", "1k"), "R20k": two("R", "20k"), "C100n": two("C", "100n"), "C10u": two("C", "10u 50V"), "L22u": two("L", "22u"),
           "LED": Part(stock("Device", "LED"), "LED_SMD:LED_0603_1608Metric", "green"), "DS": Part(stock("Device", "D_Schottky"), "Diode_SMD:D_SMA", "SS34"),
           "TP": Part(stock("Connector", "TestPoint"), "TestPoint:TestPoint_Pad_D1.0mm", "TP"), "NMOS": Part(stock("Device", "Q_NMOS"), "Package_TO_SOT_SMD:TDSON-8-1", "BSC014"),
           "SHUNT": Part(stock("Device", "R_Shunt"), "Resistor_SMD:R_2512_6332Metric", "2m"), "J": Part(stock("Connector", "Conn_01x04_Pin"), "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical", "IO")}
    d = Design(p.stem, title="Patterns")
    d.root("Cover", paper="A4")
    one, two_ = d.sheet("Bridge", "bridge.kicad_sch", "Bridge", paper="A4"), d.sheet("Sense", "sense.kicad_sch", "Sense", paper="A4")
    a = Page(d, one, base=100, catalog=cat)                              # (neither sheet is put on the cover by hand)
    g = a.group("PHASE U")
    leg = g.bridge_leg("NMOS", "NMOS", "GATE_H", "GATE_L", "PHASE_U", "+24V", shunt="SHUNT", sense=("SNS_P", "SNS_N"), caps=["C10u", "C10u"])
    g = a.group("BUCK OUTPUT")
    buck = g.chain("SW", "L22u", "+5V", taps={"SW": [("DS", "GND")], "+5V": [("C10u", "GND")]})
    g = a.group("IO")
    j = g.part("J", "J")
    g.power(j, "1", "+24V", flag=True)
    g.power(j, "4", "GND", flag=True)
    g.net(j, "2", "SW")
    g.net(j, "3", "PHASE_U")
    b = Page(d, two_, base=200, catalog=cat)
    g = b.group("SENSE")
    sense = g.chain("SNS_P", "R1k", "AMP_P", "R20k", "AMP_OUT", taps={"AMP_P": [("R20k", "+5V"), ("C100n", "GND")], "AMP_OUT": [("TP", None)]})
    g.chain("SNS_N", "R1k", "AMP_N", "C100n", "GND")
    g = b.group("LEDS")
    led = g.chain("GATE_H", "R1k", "LED_A", "LED", "GND")
    r = g.part("R1k", "R", rot=90)                                        # the same by hand
    g.net(r, "1", "GATE_L")
    g.net(r, "2", "LED_BLUE_ANODE")
    x = g.part("LED", "D", rot=180)
    g.net(x, "2", "LED_BLUE_ANODE")
    g.power(x, "1", "GND")
    assert not [op for op in g.ops if op[0] == "wire" and len(op[1]) > 2], "a line steps round its own name"
    for q in (a, b):
        q.layout()
    d.write(p.hw)
    s = finish(env.Project(p.root))
    assert s["connections"] == "as asked" and s["plot"]["count"] == 0, (s["connections"], s["plot"])
    nl = Netlist.load(os.path.join(p.build, p.stem + ".net"))
    short = lambda ref, pin: (nl.net_of(ref, pin) or "").rsplit("/", 1)[-1]
    q1, q2, rs, c1, c2 = leg
    assert short(q1, "D") == "+24V" and short(q1, "S") == short(q2, "D") == "PHASE_U" and short(q2, "S") == short(rs, "1") == "PHASE_U_LS" and short(rs, "4") == "GND", leg
    assert short(rs, "2") == "SNS_P" and short(rs, "3") == "SNS_N" and short(c1, "1") == "+24V"
    assert short(buck[0], "1") == "SW" and short(buck[0], "2") == "+5V" and short(buck[1], "1") == "SW", buck       # the diode's cathode at the switch node
    assert short(led[1], "2") == "LED_A" and short(led[1], "1") == "GND", led                                      # lit from the signal
    assert short(sense[4], "1") == "AMP_OUT" and sense[4].startswith("TP") and short(sense[2], "2") in ("+5V", "AMP_P"), sense
    for bad, say in ((("A", "R1k"), "net, part, net"),):
        try:
            g.chain(*bad)
            raise SystemExit("drawn")
        except ValueError as e:
            assert say in str(e)
