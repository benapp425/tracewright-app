"""Getting it made: the BOM, stock and stand-ins, orders, data sheets, sign-off, bring-up."""
from kit import *


@test()
def order_code_is_the_part_drawn():
    """A code one digit off (68 ohm drawn, a 37.4 ohm part ordered) is an error; a maker's other name for the same value a
    warning; packing suffixes and notations (68R, 4k7, 100n 16V) are neither. What LCSC says is given here, no network."""
    from types import SimpleNamespace as NS
    from tw.checks import bom, integrity
    from tw.jlc import LookupFailed
    q = bom.quantity
    assert [q("68R", "R"), q("4k7", "R"), q("4.7k", "R"), q("37.4Ω", "R"), q("0R", "R"), q("10 kΩ 1%", "R")] == [68, 4700, 4700, 37.4, 0, 1e4]
    assert abs(q("100n 16V", "C") - 1e-7) < 1e-15 and abs(q("4u7", "C") - 4.7e-6) < 1e-12 and abs(q("4.7uH", "L") - 4.7e-6) < 1e-12
    assert q("red", "R") is None and q("22", "C") is None and q("DNP", "R") is None
    part = lambda v, code, mpn="": {"value": v, "fields": {"LCSC": code, "MPN": mpn}, "in_bom": True, "dnp": False, "footprint": "x:y"}
    parts = {"R1": part("68R", "C100", "RES-68"), "R2": part("68R", "C100", "RES-68"), "R3": part("4k7", "C101", "RES-4K7"),
             "C1": part("100n 16V", "C102", "CAP100N"), "U1": part("LDO", "C103", "AMS1117-3.3"), "U2": part("LDO", "C104", "AMS1117-3.3"),
             "R9": part("1k", "C999", "X")}
    says = {"C100": ("RES-37R4", {"Resistance": "37.4Ω"}), "C101": ("RES-4K7-T", {"Resistance": "4.7kΩ"}), "C102": ("CAP100N", {"Capacitance": "100nF"}),
            "C103": ("AMS1117-3.3", {}), "C104": ("LM1117MPX-3.3", {})}

    class DB:
        def detail(self, code, **kw):
            if code not in says:
                raise LookupFailed("no answer")
            return {"mpn": says[code][0], "params": says[code][1]}
    old, integrity._parts_db = integrity._parts_db, lambda ctx: DB()
    try:
        got = bom.bom_code(NS(netlist=NS(parts=parts), setting=lambda k, d=None: d))
    finally:
        integrity._parts_db = old
    assert [(f.severity, f.where["ref"]) for f in got] == [("error", "R1"), ("warning", "U2")], [f.message for f in got]
    assert "R1, R2: 68R on the sheet, but C100 is 37.4Ω" in got[0].message, got[0].message


@test()
def cpl_reads_the_projects_own_pick_and_place():
    """An imported design ships its own CPL (JLC's columns, KiCad's pos export, the plugins'): it is
    found outside build/ and read into JLC's columns."""
    from tw.checks.cpl import read_cpl, project_cpl_files
    d = os.path.join(TMP, "cplproj")
    os.makedirs(os.path.join(d, "assembly"), exist_ok=True)
    os.makedirs(os.path.join(d, "build", "fab"), exist_ok=True)
    with open(os.path.join(d, "assembly", "JLCPCB_CPL.csv"), "w", encoding="utf-8-sig") as f:
        f.write("Designator,Mid X,Mid Y,Layer,Rotation\nU1,90.000000mm,116.000000mm,Top,180.000000\nR2,1mm,2mm,Bottom,90\n")
    with open(os.path.join(d, "kicad-pos.csv"), "w") as f:
        f.write("Ref,Val,Package,PosX,PosY,Rot,Side\nC1,10u,C_0805,8.0,77.0,90.0,top\n")
    with open(os.path.join(d, "build", "fab", "x-CPL-JLC.csv"), "w") as f:
        f.write("Designator,Mid X,Mid Y,Layer,Rotation\nU9,0,0,Top,0\n")
    with open(os.path.join(d, "bom.csv"), "w") as f:
        f.write("Comment,Designator,Footprint,LCSC Part #\n10k,R1,R_0805,C17414\n")
    found = sorted(os.path.relpath(p, d) for p in project_cpl_files(d))
    assert found == ["assembly/JLCPCB_CPL.csv", "kicad-pos.csv"], found
    a = read_cpl(os.path.join(d, "assembly", "JLCPCB_CPL.csv"))
    assert a["U1"]["Mid X"] == "90.0000mm" and a["U1"]["Rotation"] == "180.000" and a["R2"]["Layer"] == "Bottom", a
    k = read_cpl(os.path.join(d, "kicad-pos.csv"))
    assert k["C1"]["Mid Y"] == "77.0000mm" and k["C1"]["Layer"] == "Top", k
    assert read_cpl(os.path.join(d, "bom.csv")) is None


@test()
def jlc_lookups_have_a_time_budget_and_remember_failures():
    """A parts service that stops answering must not hang a check: every lookup shares the run's time
    budget, and a code that failed is not asked again (40 resistors of one code wait once)."""
    import tw.jlc as jlc
    calls = []
    real = jlc._http

    def stall(url, body=None, headers=None, timeout=40):
        calls.append(url)
        time.sleep(min(timeout, 0.4))
        raise jlc.LookupFailed(f"no answer in {timeout:.0f} s")
    jlc._http = stall
    try:
        root = os.path.join(TMP, "lookups")
        parts = jlc.Parts(root, deadline=time.time() + 2.0, timeout=1.0)
        t0 = time.time()
        fails = 0
        for code in ["C1", "C1", "C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8"]:
            try:
                parts.easyeda(code)
            except jlc.LookupFailed:
                fails += 1
        took = time.time() - t0
    finally:
        jlc._http = real
    assert fails == 10 and took < 4.5, (fails, took)
    assert sum(1 for u in calls if "/C1/" in u) <= 2, calls           # C1 asked once (plus its one retry)


@test(needs=("kicad",))
def bom_tab_data_and_exports():
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    pid = ProjectStore().import_copy(FIXTURE, "BOM demo").id

    async def go():
        async with TestClient(TestServer(make_app())) as c:
            d = await (await c.get(f"/api/projects/{pid}/bom")).json()
            refs = {r for row in d["rows"] for r in row["refs"]}
            assert {"U1", "U2", "R1", "R2", "J1"} <= refs, sorted(refs)
            r4 = next(row for row in d["rows"] if "R1" in row["refs"])
            assert r4["lcsc"] and r4["qty"] == len(r4["refs"]) and "R2" in r4["refs"], r4          # both 5.1k on one line
            assert d["totals"]["parts"] == sum(row["qty"] for row in d["rows"]), d["totals"]
            t = await (await c.get(f"/api/projects/{pid}/bom.csv?kind=jlc")).text()
            assert t.splitlines()[0] == "Comment,Designator,Footprint,LCSC Part #" and len(t.splitlines()) > 5, t[:300]
            t = await (await c.get(f"/api/projects/{pid}/bom.csv?kind=full")).text()
            assert "JLC library" in t.splitlines()[0]
    asyncio.run(go())


@test(needs=("kicad",))
def order_packages_for_both_ways_to_build():
    """JLC turnkey and self-assembly: the sourcing switch drives fab.assembly (what the checks read),
    the price, the readiness list, JLC's package and sheet, PCBWay's plugin-format zip, and the parts
    lists for DigiKey / Mouser / LCSC with spares."""
    import zipfile, csv as csvmod
    from tw.board import Board
    from tracewright import order, bom as bomlib
    from tracewright.projects import ProjectStore
    prj = ProjectStore().import_copy(FIXTURE, "Order demo")
    tw = prj.tw
    assert order.mode(tw) == "jlc"
    b = Board.load(tw.pcb)
    sp = order.specs(b)
    assert sp["layers"] == 2 and sp["w"] > 10 and sp["smd_sides"] == ["F"], sp
    data = bomlib.bom_data(tw, b)
    est = order.estimate(sp, data["totals"], "jlc", 5)
    assert est["total"] >= est["pcb"] > 0 and any("setup" in l[0] for l in est["lines"])
    ready = order.readiness(tw, data, {"verdict": "review warnings", "counts": {"error": 0, "warning": 2}}, "jlc", False)
    chk = next(r for r in ready if r["id"] == "checks")
    assert chk["ok"] is False and not chk["blocker"], chk                    # warnings are not "ready"
    assert any(r["id"] == "lcsc" for r in ready)
    pk = order.jlc_package(tw, sp, est, "jlc", say=lambda m: None)
    assert any(f.endswith("-gerbers.zip") for f in pk["files"]) and any("CPL" in f for f in pk["files"]) and "Economic" in pk["sheet"]
    z = order.pcbway_zip(tw, say=lambda m: None)
    names = zipfile.ZipFile(z["zip"]).namelist()
    assert {"PCBWay_bom.csv", "PCBWay_positions.csv", "PCBWay_netlist.ipc"} <= set(names) and any(n.endswith(".gbr") or "Cu" in n for n in names), names
    order.set_mode(prj, "self")
    prj.reload()
    assert prj.cfg["fab"]["assembly"] is False and order.mode(prj.tw) == "self"
    pf = order.parts_files(prj.tw, 3, say=lambda m: None)
    rows = list(csvmod.DictReader(open(os.path.join(pf["dir"], pf["files"]["digikey"]))))
    c1 = next(r for r in rows if r["Customer Reference"] == "C1")
    assert int(c1["Quantity"]) == 3 + 2, c1                                  # three boards, two spare passives
    sheet = order.jlc_package(prj.tw, sp, order.estimate(sp, data["totals"], "self", 5), "self", say=lambda m: None)["sheet"]
    assert "stencil" in sheet and "PCB Assembly" not in sheet


@test()
def hand_assembly_check_only_for_self_built_boards():
    from tw.board import Board
    from tw.checks import assembly, NotApplicable
    class Ctx:
        def __init__(self, asm):
            self.board = Board.load(os.path.join(FIXTURE, "hardware", "demo", "demo.kicad_pcb"))
            self.asm = asm
        def setting(self, k, d=None):
            return self.asm if k == "fab.assembly" else d
    try:
        assembly.hand_assembly(Ctx(True))
        raise AssertionError("turnkey boards should be n/a")
    except NotApplicable:
        pass
    found = assembly.hand_assembly(Ctx(False))
    keys = {f.key for f in found}
    assert "assembly:time" in keys and all(f.severity in ("error", "warning", "info") for f in found), keys


@test(needs=("kicad",))
def my_parts_library_saved_and_used_again():
    """My parts: a part saved from one project (its symbol as the sheet has it, its footprint, its 3D model when the
    footprint names one, its fields and notes) is found by search and copied into another project's own libraries --
    the symbol once, the footprint pointing at its model in the project, both libraries in the project's tables."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import library, agent_tools
    st = ProjectStore()
    a_id, b_id = st.import_copy(FIXTURE, "Lib A").id, st.import_copy(FIXTURE, "Lib B").id

    async def go():
        webapp = make_app()
        app = webapp["app"]
        async with TestClient(TestServer(webapp)) as c:
            r = await c.post(f"/api/projects/{a_id}/library", json={"ref": "U1", "notes": "Its tab is the output: pour it."})
            it = await r.json()
            assert r.status == 200 and it["symbol"] and it["footprint"] and it["notes"].startswith("Its tab"), it
            assert (await c.post(f"/api/projects/{a_id}/library", json={"ref": "NOPE"})).status == 400
            found = (await (await c.get("/api/library", params={"q": it["value"].split("-")[0]})).json())["items"]
            assert [x["id"] for x in found] == [it["id"]], found
            rt = app.rt(b_id)
            T = {t.name: t.handler for t in agent_tools.tool_list(rt, app)}
            out = await T["library"]({"action": "search", "q": it["value"]})
            assert it["id"] in out["content"][0]["text"] and "pour it" in out["content"][0]["text"], out
            out = await T["library"]({"action": "use", "id": it["id"]})
            res = json.loads(out["content"][0]["text"])
            stem = rt.p.tw.stem
            assert res["symbol"] == f"{stem}:{it['symbol']}" and res["footprint"] == f"{stem}:{it['footprint']}", res
            lib = os.path.join(rt.p.tw.hw, "lib")
            sym = open(os.path.join(lib, f"{stem}.kicad_sym")).read()
            assert sym.count(f'(symbol "{it["symbol"]}"') == 1
            await T["library"]({"action": "use", "id": it["id"]})                     # again: still once
            assert open(os.path.join(lib, f"{stem}.kicad_sym")).read().count(f'(symbol "{it["symbol"]}"') == 1
            fp = open(os.path.join(lib, f"{stem}.pretty", it["footprint"] + ".kicad_mod")).read()
            if it["model"]:
                assert f"${{KIPRJMOD}}/lib/3d/{it['model']}" in fp and os.path.exists(os.path.join(lib, "3d", it["model"]))
            from tw.libtable import LibTables
            lt = LibTables(rt.p.tw.hw)
            assert lt.footprint_file(res["footprint"]) and lt.symbol_file(res["symbol"]), (res, lt.fp.get(stem), lt.sym.get(stem))
            r = await c.delete(f"/api/library/{it['id']}")
            assert r.status == 200 and not library.items()
            rt.stop()
    asyncio.run(go())


@test(needs=("kicad", "kpy"))
def getting_the_board_built():
    """Parts > Make: the BOM's health, the test points (ground on a through-hole pin, the rest added where there is
    room), the fab drawing and the assembly drawing as PDFs, a V-scored panel that keeps every copy a circuit of its own
    (and says when a connector reaches into the next board), the enclosure fit with its wall openings and an OpenSCAD
    box, and a block saved from one design, read back, listed and removed; the endpoints and Claude's tools."""
    import types
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import agent_tools, bomhealth, blocks
    from tw import testpoints, drawings, panel, enclosure, kicad
    from tw.board import Board
    from tw.checks.context import Context
    p = fixture_copy("make")
    ctx = Context(p, offline=True)
    tp = testpoints.plan(ctx)
    by = {i["net"]: i["at"] for i in tp["items"]}
    assert by["GND"]["kind"] == "through-hole pin" and by["RESET"]["kind"] == "add" and by["+3V3"].get("via"), by
    assert not tp["close"] and len(tp["add"]) >= 4, tp["lines"]
    fab = drawings.fab_drawing(p)
    assert os.path.getsize(fab["pdf"]) > 10000 and fab["pages"] == 2 and any("Smallest track" in n for n in fab["notes"]), fab
    asm = drawings.assembly(p)
    assert len(asm) == 1 and asm[0].endswith("-assembly-top.pdf") and os.path.getsize(asm[0]) > 10000, asm
    pn = panel.make(p, 2, 2)
    b = Board.load(pn["pcb"])
    assert len(b.nets) == 4 * len(Board.load(p.pcb).nets) and pn["size"] == [100.2, 80.2], (len(b.nets), pn["size"])
    assert any("J1 reaches" in l for l in pn["lines"]) and os.path.getsize(pn["zip"]) > 50000, pn["lines"]
    d = kicad.drc(pn["pcb"], os.path.join(p.build, "panel", "drc.json"), parity=False)
    assert not d["unconnected_items"] and not [v for v in d["violations"] if v["type"] not in ("courtyards_overlap",)], d["violations"][:3]
    assert not any("J1 reaches" in l for l in panel.make(p, 1, 3)["lines"])
    tri = types.SimpleNamespace(outline=[[(0, 0), (10, 0), (0, 10)]])
    assert panel.shape(tri)[0] is False
    f = enclosure.fit(ctx, {"w": 56, "l": 41, "h": 15})
    assert f["ok"] and {o["ref"] for o in f["openings"]} == {"J1", "J2"} and len(f["holes"]) == 4, f["lines"]
    assert not enclosure.fit(ctx, {"w": 40, "l": 30, "h": 8})["ok"]
    txt, _ = enclosure.scad(ctx, {"w": 56, "l": 41, "h": 15})
    assert "module lid()" in txt and "// J1" in txt and txt.count("cylinder(d =") == 8, txt[:400]

    pid = ProjectStore().import_copy(FIXTURE, "Make demo").id

    async def go():
        webapp = make_app()
        app = webapp["app"]
        async with TestClient(TestServer(webapp)) as c:
            rt = app.rt(pid)
            js = await (await c.get(f"/api/projects/{pid}/make")).json()
            assert js["bom"]["score"] is not None and js["testpoints"]["items"] and js["blocks"] == [], {k: js[k] for k in ("bom", "blocks")}
            h = bomhealth.health(rt.p.tw, rt.board())
            assert h["rows"] and all("flags" in r for r in h["rows"]), h
            r = await c.post(f"/api/projects/{pid}/make/drawings", json={"which": "fab"})
            assert r.status == 200 and (await r.json())["files"][0].endswith("-fab-drawing.pdf")
            r = await c.post(f"/api/projects/{pid}/make/enclosure", json={"w": 56, "l": 41, "h": 15})
            body = await r.json()
            assert r.status == 200 and body["ok"] and body["files"][0].endswith("-enclosure.scad"), body
            assert (await c.post(f"/api/projects/{pid}/make/enclosure", json={"w": 56})).status == 422
            r = await c.post(f"/api/projects/{pid}/blocks", json={"name": "3.3 V LDO", "refs": ["U1", "C1", "C2", "C3"], "description": "AMS1117 from 5 V"})
            body = await r.json()
            assert r.status == 200 and {"+5V", "+3V3", "GND"} <= set(body["ports"]), body
            items = (await (await c.get("/api/blocks")).json())["items"]
            assert items[0]["name"] == "3.3 V LDO" and items[0]["parts"] == 4, items
            b = await (await c.get(f"/api/blocks/{items[0]['id']}")).json()
            assert "PARTS" in b["text"] and "U1:" in b["text"] and "PLACEMENT" in b["text"], b["text"][:300]
            T = {t.name: t.handler for t in agent_tools.tool_list(rt, app)}
            out = (await T["blocks"]({"action": "list"}))["content"][0]["text"]
            assert "3.3 V LDO" in out, out
            out = (await T["make"]({"kind": "bom"}))["content"][0]["text"]
            assert out.startswith("BOM health"), out
            assert (await c.delete(f"/api/blocks/{items[0]['id']}")).status == 200 and blocks.items() == []
            assert (await c.post(f"/api/projects/{pid}/blocks", json={"name": "x", "refs": ["Q99"]})).status == 400
            rt.stop()
    asyncio.run(go())


@test(needs=("kicad",))
def stage_gates_waivers_and_sign_off():
    """A stage only counts as done when its gate holds (requirements written, the checks run on the design as it
    is, nothing unrouted ...), moving on past a stage included. Claude's waiver on an error is a proposal: the
    error keeps counting until the user approves it; a waiver on a warning holds at once, and Claude cannot take
    back one the user approved. Signing off needs fresh checks with no errors; ordering needs a sign-off that
    still matches the design, and the release stage needs it too. The run report splits the run by stage."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import agent_tools, gates, signoff
    from tw.checks import runner
    pid = ProjectStore().import_copy(FIXTURE, "Sign-off demo").id

    async def go():
        webapp = make_app()
        app = webapp["app"]
        rt = app.rt(pid)
        p = rt.p
        rt.hub.emit = lambda *a, **k: None
        a = app.agent(pid)
        a.session = a.get_session()
        tools = {t.name: t for t in agent_tools.tool_list(rt, app)}
        say = lambda r: r["content"][0]["text"]
        req = os.path.join(p.root, "docs", "requirements.md")
        os.makedirs(os.path.dirname(req), exist_ok=True)
        with open(req, "w") as f:
            f.write("# Requirements\n\n## Function\n\n## Power\n")            # headings only
        r = await tools["stage"].handler({"stage": "brief", "status": "done"})
        assert r.get("is_error") and "requirements.md" in say(r), say(r)
        with open(req, "a") as f:
            f.write(" ".join(["The board takes 5 V from USB-C and makes 3.3 V for the ATtiny85 and the Qwiic port."] * 8))
        r = await tools["stage"].handler({"stage": "brief", "status": "done"})
        assert not r.get("is_error") and next(x for x in p.stages() if x["id"] == "brief")["status"] == "done", say(r)
        p.set_stage("architecture", "active")                                    # moving on past it without its doc
        arch = os.path.join(p.root, "docs", "architecture.md")
        if os.path.exists(arch):
            os.remove(arch)
        r = await tools["stage"].handler({"stage": "parts", "status": "active"})
        assert r.get("is_error") and "architecture.md" in say(r), say(r)
        assert gates.gate(p, "placement") == (True, []), gates.gate(p, "placement")
        # an error to waive: the board is bigger than the limit
        p.cfg["constraints"] = {"max_size_mm": [40, 30]}
        p.save()
        res = runner.run_all(p.tw, only=["req.limits"], offline=True, write=True)
        f = next(x for c in res["checks"] for x in c["findings"] if x["severity"] == "error")
        r = await tools["waive"].handler({"action": "propose", "key": f["key"], "reason": "short"})
        assert r.get("is_error"), say(r)                                          # a reason is required
        r = await tools["waive"].handler({"action": "propose", "key": f["key"], "reason": "the enclosure was changed to take a 50 x 35 board"})
        assert "proposed" in say(r) and not r.get("is_error"), say(r)
        t = say(await tools["run_checks"].handler({"open": True}))                 # what is open, with the keys a waiver needs
        assert "1 open" in t and f"key {f['key']}" in t, t
        r = await tools["waive"].handler({"action": "propose", "items": [{"key": "no:such", "reason": "never was there"},
                                                                        {"key": f["key"], "reason": "the enclosure was changed to take a 50 x 35 board"}]})
        assert "no finding no:such" in say(r) and "proposed: " + f["key"] in say(r) and not r.get("is_error"), say(r)
        res = runner.run_all(p.reload().tw, only=["req.limits"], offline=True, write=True)
        kept = [x for c in res["checks"] for x in c["findings"] if x["key"] == f["key"]]
        assert res["counts"]["error"] == 1 and kept and kept[0]["waiver"]["by"] == "claude", (res["counts"], kept)
        st = signoff.status(p.reload())
        assert not st["can_sign"] and any("waiting for your approval" in b for b in st["blockers"]), st["blockers"]
        assert [w["state"] for w in st["waivers"]] == ["proposed"], st["waivers"]
        assert gates.gate(p, "verification")[0] is False
        async with TestClient(TestServer(webapp)) as c:
            r = await c.post(f"/api/projects/{pid}/order/jlc", json={"qty": 5})
            assert r.status == 409 and "Sign the design off" in (await r.json())["error"], r.status
            assert (await c.post(f"/api/projects/{pid}/signoff", json={})).status == 409
            r = await c.post(f"/api/projects/{pid}/waivers", json={"action": "approve", "key": f["key"]})
            assert r.status == 200, await r.text()
            res = runner.run_all(env.Project(p.root), only=["req.limits"], offline=True, write=True)
            assert res["counts"]["error"] == 0 and res["waived"]["error"] == 1, (res["counts"], res["waived"])
            assert gates.gate(p.reload(), "verification") == (True, [])
            r = await c.post(f"/api/projects/{pid}/signoff", json={"note": "checked"})
            assert r.status == 200, await r.text()
            so = (await r.json())["signoff"]
            assert so["valid"] and so["by"] == "you" and so["note"] == "checked", so
            assert gates.gate(p.reload(), "release") == (True, []), gates.gate(p, "release")
            r = await c.post(f"/api/projects/{pid}/order/jlc", json={"qty": 5})
            assert r.status != 409, (r.status, await r.text())                    # the sign-off lets it through
            with open(p.tw.pro, "a") as fh:                                      # the design changes afterwards
                fh.write("\n")
            assert signoff.current(p.reload())["valid"] is False
            r = await c.post(f"/api/projects/{pid}/order/jlc", json={"qty": 5})
            assert r.status == 409 and "changed after" in (await r.json())["error"]
            assert gates.gate(p, "release")[0] is False
        r = await tools["waive"].handler({"action": "withdraw", "key": f["key"]})
        assert r.get("is_error") and "ask them" in say(r), say(r)
        # a waiver on a warning holds at once
        res = runner.run_all(p.reload().tw, only=["pcb.silk", "pcb.polarity", "req.limits", "pcb.placement"], offline=True, write=True)
        warn = next((x for c in res["checks"] for x in c["findings"] if x["severity"] == "warning"), None)
        if warn:
            await tools["waive"].handler({"action": "propose", "key": warn["key"], "reason": "reviewed: the silk sits beside the pad, readable"})
            again = runner.run_all(p.reload().tw, only=["pcb.silk", "pcb.polarity", "req.limits", "pcb.placement"], offline=True, write=False)
            assert not [x for c in again["checks"] for x in c["findings"] if x["key"] == warn["key"]]
        rep = signoff.run_report(p.reload())
        assert any(row["stage"] == "brief" for row in rep["stages"]), rep
        await a.disconnect()
        rt.stop()
    asyncio.run(go())


@test(needs=("kicad",))
def signoff_reads_like_a_review():
    """The Sign-off page's content: each waiver has a plain title (Claude's, else the finding's message, else the
    reason's first clause), its citations, and a state -- waiting for approval, in force, or no longer needed once
    its finding is gone (and those can be removed together); every requirement (the guided start's list and the
    limits) with its evidence, a limit's from the limits check itself; Claude records the rest with its evidence
    tool; the bring-up steps are counted; the review packet holds it all, escaped."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import agent_tools, signoff, canvas
    from tw.checks import runner
    pid = ProjectStore().import_copy(FIXTURE, "Sign-off review").id

    async def go():
        webapp = make_app()
        app = webapp["app"]
        rt = app.rt(pid)
        p = rt.p
        rt.hub.emit = lambda *a, **k: None
        tools = {t.name: t for t in agent_tools.tool_list(rt, app)}
        say = lambda r: r["content"][0]["text"]
        canvas.update(p.root, "requirements", {"items": [{"label": "Power", "value": "5 V from USB-C, 3.3 V for the MCU"},
                                                          {"label": "Size", "value": "no larger than a credit card"}]})
        p.cfg["constraints"] = {"max_size_mm": [40, 30]}
        p.save()
        res = runner.run_all(p.tw, only=["req.limits"], offline=True, write=True)
        f = next(x for c in res["checks"] for x in c["findings"] if x["key"] == "req:size")
        st = signoff.status(p.reload())
        lim = next(r for r in st["requirements"] if r["id"] == "lim:max_size_mm")
        assert lim["evidence"] and lim["evidence"][0]["status"] == "fail" and "limit" in lim["evidence"][0]["label"], lim
        assert [r["id"] for r in st["requirements"] if r["kind"] == "brief"] == ["r1", "r2"], st["requirements"]
        # Claude's waiver with a title and a citation; approved, it holds and the page still knows the finding
        r = await tools["waive"].handler({"action": "propose", "key": "req:size", "title": "The enclosure grew to fit 50 x 35",
                                          "reason": "Deliberate: the enclosure drawing rev B (docs/enclosure.pdf p.2) takes a 50 x 35 board; the limit is stale."})
        assert "proposed" in say(r), say(r)
        signoff.approve(p.reload(), "req:size")
        res = runner.run_all(env.Project(p.root), only=["req.limits"], offline=True, write=True)
        chk = next(c for c in res["checks"] if c["id"] == "req.limits")
        assert chk.get("waived_findings") and chk["waived_findings"][0]["key"] == "req:size", chk
        w = signoff.status(p.reload())["waivers"][0]
        assert w["title"] == "The enclosure grew to fit 50 x 35" and w["state"] == "applies" and w["message"] == f["message"], w
        assert "docs/enclosure.pdf p.2" in w["sources"][0] or "enclosure drawing rev B" in " ".join(w["sources"]), w["sources"]
        # without a title: the finding's message; a reason alone: its first clause
        assert signoff.waiver_view({"key": "k", "reason": "Fine: the pads are 0.5 mm apart (data sheet p.12); more."}, {}, {}, True, False)["title"] \
            == "the pads are 0.5 mm apart (data sheet p.12)"
        # the finding goes away (the limit raised): the waiver is no longer needed, and can be removed
        p.cfg["constraints"] = {"max_size_mm": [60, 40]}
        p.save()
        runner.run_all(env.Project(p.root), only=["req.limits"], offline=True, write=True)
        st = signoff.status(p.reload())
        assert st["waivers"][0]["state"] == "unused", st["waivers"]
        lim = next(r for r in st["requirements"] if r["id"] == "lim:max_size_mm")
        assert lim["evidence"][0]["status"] == "ok", lim
        async with TestClient(TestServer(webapp)) as c:
            r = await c.post(f"/api/projects/{pid}/waivers", json={"action": "prune"})
            assert r.status == 200 and (await r.json())["waivers"] == [], await r.text()
            # evidence from Claude, by id and by text
            r = await tools["evidence"].handler({"action": "add", "requirement": "r1", "kind": "calc", "status": "ok",
                                                 "label": "AMS1117 at 120 mA: 0.2 W, 30 °C rise in SOT-223", "ref": "docs/power.md"})
            assert not r.get("is_error"), say(r)
            r = await tools["evidence"].handler({"action": "add", "requirement": "size", "kind": "hardware", "status": "open",
                                                 "label": "Fit the board in the enclosure", "ref": "bring-up step 9"})
            assert not r.get("is_error"), say(r)
            r = await tools["evidence"].handler({"action": "add", "requirement": "nothing like this", "label": "x y z"})
            assert r.get("is_error"), say(r)
            listed = say(await tools["evidence"].handler({"action": "list"}))
            assert "AMS1117 at 120 mA" in listed and "lim:max_size_mm" in listed, listed
            st = (await (await c.get(f"/api/projects/{pid}/signoff")).json())
            r1 = next(x for x in st["requirements"] if x["id"] == "r1")
            r2 = next(x for x in st["requirements"] if x["id"] == "r2")
            assert r1["evidence"][0]["kind"] == "calc" and r2["evidence"][0]["status"] == "open", (r1, r2)
            # the bring-up steps, and the packet
            os.makedirs(os.path.join(p.root, "docs"), exist_ok=True)
            with open(os.path.join(p.root, "docs", "bring-up.md"), "w") as fh:
                fh.write("## Power\n- [x] 5 V at J1 <TP1>\n- [ ] 3.3 V at TP2 = 3.30 V ± 2 %\n")
            st = (await (await c.get(f"/api/projects/{pid}/signoff")).json())
            assert st["bringup_steps"] == {"steps": 2, "done": 1}, st["bringup_steps"]
            r = await c.get(f"/api/projects/{pid}/signoff/packet")
            html = await r.text()
            assert r.status == 200 and "design review" in html and "AMS1117 at 120 mA" in html and "&lt;TP1&gt;" in html, html[:400]
            assert os.path.exists(os.path.join(p.tw.build, "signoff", "review-packet.html"))
        rt.stop()
    asyncio.run(go())


@test(needs=("kicad",))
def datasheet_library_and_pin_tables():
    """The project's data sheet library: a data sheet downloads into docs/datasheets (a viewer page that links
    to the PDF is followed; anything that is not a PDF is refused); a pin table read from a data sheet is saved
    beside it; the pinout check trusts it over the parts library (a regulator's table with VIN and GND the other
    way round flags the symbol), and the part card compares it pin by pin with the symbol."""
    import threading, http.server, functools
    from tracewright.projects import ProjectStore
    from tracewright import partinfo, agent_tools
    from tracewright.server import App
    from tw import datasheets
    from tw.checks import runner
    pid = ProjectStore().import_copy(FIXTURE, "Datasheet demo").id
    served = os.path.join(TMP, "served")
    os.makedirs(served, exist_ok=True)
    with open(os.path.join(served, "ams1117.pdf"), "wb") as f:
        f.write(b"%PDF-1.4\n1 0 obj << >> endobj\ntrailer << >>\n%%EOF\n")
    with open(os.path.join(served, "viewer.html"), "w") as f:
        f.write('<html><a href="http://127.0.0.1:{port}/ams1117.pdf">PDF</a></html>')
    with open(os.path.join(served, "nope.html"), "w") as f:
        f.write("<html>no pdf here</html>")
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=served))
    port = httpd.server_address[1]
    with open(os.path.join(served, "viewer.html"), "w") as f:
        f.write(f'<html><a href="http://127.0.0.1:{port}/ams1117.pdf">PDF</a></html>')
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    async def go():
        app = App()
        rt = app.rt(pid)
        tw = rt.p.tw
        f = datasheets.fetch(tw, f"http://127.0.0.1:{port}/ams1117.pdf", mpn="AMS1117-3.3")
        assert f == "docs/datasheets/AMS1117-3.3.pdf" and open(os.path.join(tw.root, f), "rb").read(4) == b"%PDF"
        assert datasheets.fetch(tw, f"http://127.0.0.1:{port}/viewer.html", lcsc="C6186") == "docs/datasheets/C6186.pdf"
        for bad in (f"http://127.0.0.1:{port}/nope.html", "", "ftp://x/y.pdf"):
            try:
                datasheets.fetch(tw, bad, mpn="X")
                raise AssertionError(f"fetched {bad!r}")
            except ValueError:
                pass
        # the regulator's pin table, VIN and GND the other way round from the symbol (SOT-223: 1 GND, 2 VOUT, 3 VIN)
        tools = {t.name: t for t in agent_tools.tool_list(rt, app)}
        r = await tools["parts"].handler({"action": "pins", "mpn": "AMS1117-3.3", "pins": {"1": "VIN", "2": "VOUT", "3": "GND", "4": "VOUT"},
                                          "source": "AMS1117 data sheet, pin table, page 1"})
        assert not r.get("is_error"), r
        names, src, _ = datasheets.pins_for(tw, value="AMS1117-3.3")
        assert names["1"] == "VIN" and "page 1" in src
        lib = {d["name"]: d for d in datasheets.library(tw)}
        assert lib["AMS1117-3.3"]["pdf"].endswith(".pdf") and lib["AMS1117-3.3"]["pins"] == 4, lib
        res = runner.run_all(tw, only=["sch.pinout"], offline=True, write=False)
        c = res["checks"][0]
        msgs = [x["message"] for x in c["findings"] if x["severity"] == "error"]
        assert any(m.startswith("U1 ") and "on the data sheet" in m for m in msgs), msgs
        assert "against the pin tables of their data sheets" in c.get("scope", ""), c.get("scope")
        info = partinfo.part_info(rt.p, rt.board(), "U1")
        assert info["datasheet_saved"] == "docs/datasheets/AMS1117-3.3.pdf", info["datasheet_saved"]   # by MPN first, then LCSC code
        rows = {x["pin"]: x["match"] for x in info["pin_table"]["rows"]}
        assert rows["2"] == "match" and "critical" in (rows["1"], rows["3"]) and info["pin_table"]["differ"] >= 2, rows
        r = await tools["parts"].handler({"action": "pins", "mpn": "X", "pins": {"1": "A"}, "source": "p1"})
        assert r.get("is_error"), r                                             # one pin is not a table
        rt.stop()
    try:
        asyncio.run(go())
    finally:
        httpd.shutdown()


@test(needs=("kicad",))
def firmware_starter_from_the_schematic():
    """The firmware starter: each microcontroller pin's net as a constant in its Arduino core's naming, with
    what it drives (an LED through its resistor, with the level that lights it; a button; a bus), a pin table,
    and a bring-up sketch that compiles against the Arduino API; the sketch is written once, pins.h each time."""
    import subprocess
    from tw import firmware
    from tw.netlist import Netlist
    from tw.checks.context import Context
    p = fixture_copy("firmware-demo")
    nl = Context(p, offline=True).netlist
    m = firmware.build(nl, p.name)
    assert [x["ref"] for x in m] == ["U2"] and m[0]["family"] == "attiny", m
    h = firmware.header(m[0], p.name)
    assert "#define PIN_I2C_SDA            PIN_PB0  // pin 5 (PB0): to J2.3, R8.2 (4.7k)" in h, h
    assert "PIN_USB_N" in h and "PIN_NC" not in h, h
    # a made-up RP2040 board: an LED through a resistor, one to 3V3 (lit by LOW), a button, a UART, an ADC
    x = Netlist()
    x.parts = {"U1": {"value": "RP2040", "lib": "MCU_RaspberryPi:RP2040", "footprint": "QFN-56"},
               "R1": {"value": "330R"}, "D1": {"value": "LED green", "lib": "Device:LED"}, "R2": {"value": "330R"},
               "D2": {"value": "LED red", "lib": "Device:LED"}, "SW1": {"value": "BOOT"}, "J1": {"value": "Conn_01x03"}}
    wires = {"/GPIO25_LED": [("U1", "37"), ("R1", "1")], "/LED_A": [("R1", "2"), ("D1", "1")], "GND": [("D1", "2")],
             "/STATUS": [("U1", "36"), ("D2", "1")], "/STATUS_R": [("D2", "2"), ("R2", "1")], "+3V3": [("R2", "2")],
             "/BUTTON": [("U1", "35"), ("SW1", "1")], "/UART_TX": [("U1", "2"), ("J1", "2")], "/VBAT_SENSE": [("U1", "38"), ("J1", "3")],
             "+3V3_IO": [("U1", "1")], "unconnected-(U1-GPIO1-Pad3)": [("U1", "3")]}
    names = {("U1", "37"): "GPIO25", ("U1", "36"): "GPIO24", ("U1", "35"): "GPIO23", ("U1", "2"): "GPIO0", ("U1", "38"): "GPIO26_ADC0",
             ("U1", "1"): "IOVDD", ("U1", "3"): "GPIO1", ("D1", "1"): "A", ("D1", "2"): "K", ("D2", "1"): "K", ("D2", "2"): "A"}
    x.nets = wires
    x.pin = {rp: n for n, rps in wires.items() for rp in rps}
    x.pin_info = {k: {"name": v, "type": ""} for k, v in names.items()}
    for r, pn in [("U1", "1"), ("U1", "3"), ("SW1", "2"), ("J1", "1")]:
        x.pin_info.setdefault((r, pn), {"name": "", "type": ""})
    mm = firmware.build(x, "Pico board")[0]
    roles = {p_["short"]: (p_["role"], p_["on"], p_["arduino"]) for p_ in mm["pins"]}
    assert roles["GPIO25_LED"] == ("led", "HIGH", "25") and roles["STATUS"] == ("led", "LOW", "24"), roles
    assert roles["BUTTON"][0] == "button" and roles["UART_TX"][0] == "uart" and roles["VBAT_SENSE"][0] == "analog", roles
    hh = firmware.header(mm, "Pico board")
    assert "#define PIN_STATUS_ON" in hh and "LOW" in hh, hh
    sk = firmware.sketch(mm, "Pico board")
    assert "Serial.begin(115200)" in sk and "INPUT_PULLUP" in sk and "analogRead(PIN_VBAT_SENSE)" in sk, sk
    # both sketches compile against the Arduino API (stubs)
    cc = shutil.which("c++") or shutil.which("clang++") or shutil.which("g++")
    if cc:
        stub = ("#include <stdint.h>\n#define HIGH 1\n#define LOW 0\n#define OUTPUT 1\n#define INPUT_PULLUP 2\n#define HEX 16\n"
                "enum { PIN_PB0, PIN_PB1, PIN_PB2, PIN_PB3, PIN_PB4, PIN_PB5 };\n"
                "void pinMode(int, int); void digitalWrite(int, int); int digitalRead(int); int analogRead(int); void delay(unsigned long);\n"
                "struct S { void begin(long); void print(const char*); void print(int, int = 10); void println(const char*); void println(int, int = 10); } Serial;\n"
                "struct W { void begin(); void beginTransmission(uint8_t); uint8_t endTransmission(); } Wire;\n")
        for tag, mcu in (("tiny", m[0]), ("pico", mm)):
            d = os.path.join(TMP, "fw-" + tag)
            os.makedirs(d, exist_ok=True)
            open(os.path.join(d, "Arduino.h"), "w").write(stub)
            open(os.path.join(d, "Wire.h"), "w").write("")
            open(os.path.join(d, "pins.h"), "w").write(firmware.header(mcu, "b"))
            open(os.path.join(d, "s.cpp"), "w").write('#include "Arduino.h"\n' + firmware.sketch(mcu, "b"))
            r = subprocess.run([cc, "-fsyntax-only", "-I", d, os.path.join(d, "s.cpp")], capture_output=True, text=True)
            assert r.returncode == 0, (tag, r.stderr[-1500:])
    # written: pins.h again each time, the sketch once
    out = firmware.write(p, nl, p.name)
    assert {"firmware/pins.h", "firmware/PINS.md", "firmware/bringup/bringup.ino", "firmware/bringup/pins.h"} <= set(out), out
    ino = os.path.join(p.root, "firmware", "bringup", "bringup.ino")
    with open(ino, "a") as f:
        f.write("// my change\n")
    out = firmware.write(p, nl, p.name)
    assert "firmware/bringup/bringup.ino" not in out and open(ino).read().endswith("// my change\n")


@test(needs=("kicad",))
def stock_watch_and_stand_ins():
    """The stock watch: each placed part's stock against the planned order (its count x the boards, plus spares),
    out below that, low below three times it; a part that has just run short is reported once (and told to
    Claude), again only after it recovered; a resistor's stand-ins are exact equivalents in stock."""
    import time as _t
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import stock, bom as bomlib, overview
    from tw.jlc import Parts
    pid = ProjectStore().import_copy(FIXTURE, "Stock demo").id

    async def run():
        webapp = make_app()
        app = webapp["app"]
        rt = app.rt(pid)
        tw = rt.p.tw
        rows = [r for r in bomlib.bom_data(tw, rt.board())["rows"] if r["assembled"] and r["lcsc"]]
        assert len(rows) >= 4, rows
        a, b, c = rows[0], rows[1], rows[2]
        assert stock.need(1, 5) == 7 and stock.need(10, 20) == 210
        cache = os.path.join(tw.root, "sourcing", "cache")
        os.makedirs(cache, exist_ok=True)

        def jlc(levels):
            items = [{"lcsc": r["lcsc"], "jlc_stock": levels.get(r["lcsc"], 100000), "lib": "base", "price_1": 0.01} for r in rows]
            with open(os.path.join(cache, "jlc_zz_test.json"), "w") as f:
                json.dump({"items": items, "_epoch": _t.time(), "_utc": "2026-09-29T10:00:00"}, f)
        n_a = stock.need(a["qty"], 5)
        jlc({a["lcsc"]: n_a - 1, b["lcsc"]: n_a * 2 if a["qty"] == b["qty"] else stock.need(b["qty"], 5) * 2})
        st = stock.status(tw)
        by = {x["lcsc"]: x for x in st["rows"]}
        assert by[a["lcsc"]]["state"] == "out" and by[b["lcsc"]]["state"] == "low" and by[c["lcsc"]]["state"] == "ok", {k: v["state"] for k, v in by.items()}
        news = stock.record(tw, st)
        assert {x["lcsc"] for x in news} == {a["lcsc"], b["lcsc"]}, news
        assert not stock.record(tw)                                             # said once
        jlc({})                                                                   # back in stock, then short again
        stock.record(tw)
        jlc({a["lcsc"]: 0})
        again = stock.record(tw)
        assert [x["lcsc"] for x in again] == [a["lcsc"]] and again[0]["state"] == "out", again
        assert len(stock.history(tw, a["lcsc"])) >= 3
        rt.p.cfg["constraints"] = {"quantity": 50}
        rt.p.save()
        assert stock.status(env.Project(rt.p.root))["boards"] == 50
        rt.p.cfg["constraints"] = {}
        rt.p.save()
        # stand-ins for a resistor: the same value, package, tolerance and power, in stock
        r10 = next((r for r in rows if r["refs"][0].startswith("R") and savings_value(r["value"])), None)
        orig = Parts.search
        pkg = next(x for x in ("0402", "0603", "0805", "1206") if x in r10["footprint"])
        val = r10["value"].split()[0]
        Parts.search = lambda self, q, n=25: {"items": [
            {"lcsc": "C900001", "mpn": "GOOD", "describe": f"{val}Ω ±1% 100mW {pkg}", "package": pkg, "jlc_stock": 50000, "lib": "base", "price_1": 0.001},
            {"lcsc": "C900002", "mpn": "WRONGVAL", "describe": f"1.23kΩ ±1% 100mW {pkg}", "package": pkg, "jlc_stock": 50000, "lib": "base", "price_1": 0.001},
            {"lcsc": "C900003", "mpn": "NOSTOCK", "describe": f"{val}Ω ±1% 100mW {pkg}", "package": pkg, "jlc_stock": 3, "lib": "base", "price_1": 0.001}]}
        try:
            alt = stock.alternates(tw, {"refs": r10["refs"], "value": r10["value"], "footprint": r10["footprint"], "qty": r10["qty"], "lcsc": r10["lcsc"]})
            assert [x["lcsc"] for x in alt["items"]] == ["C900001"], alt
            async with TestClient(TestServer(webapp)) as cl:
                jlc({r10["lcsc"]: 0})
                d = await (await cl.get(f"/api/projects/{pid}/bom")).json()
                row = next(x for x in d["rows"] if x.get("lcsc") == r10["lcsc"])
                assert row["stock_state"] == "out" and d["stock"]["out"] >= 1, (row.get("stock_state"), d.get("stock"))
                r = await cl.post(f"/api/projects/{pid}/stock/alternates", json={"lcsc": r10["lcsc"]})
                assert r.status == 200 and [x["lcsc"] for x in (await r.json())["items"]] == ["C900001"], await r.text()
                ov = overview.overview(app, rt)
                assert any("short for 5 boards" in x["title"] for x in ov["next"]), ov["next"]
        finally:
            Parts.search = orig
        rt.stop()

    def savings_value(v):
        from tracewright import savings
        return savings.ohms(v.split()[0]) if v else None
    asyncio.run(run())


@test()
def bring_up_checklist_reads_the_plan_and_judges_readings():
    from tracewright import bringup
    md = """# Bring-up
## 1. Power
- [ ] Plug USB: current < 150 mA idle.
- [ ] TP5 V3V3 = 3.30 V ± 2 %; LED on.
      (scope on TP5)
- [ ] No shorts: VBUS to GND > 1 kΩ.
## 2. Firmware
- [ ] Flash it; the LED blinks about 2 Hz
"""
    secs = bringup.parse(md)
    assert [s["title"] for s in secs] == ["1. Power", "2. Firmware"] and len(secs[0]["items"]) == 3
    usb, v33, short = secs[0]["items"]
    assert "scope on TP5" in v33["text"], v33["text"]                       # continuation lines belong to the step
    assert bringup.judge(usb["expects"], "148 mA") == "pass" and bringup.judge(usb["expects"], "0.2 A") == "fail"
    assert bringup.judge(v33["expects"], "3290 mV") == "pass" and bringup.judge(v33["expects"], "3.5") == "fail"
    assert bringup.judge(short["expects"], "4.7 kΩ") == "pass" and bringup.judge(short["expects"], "300 Ω") == "fail"
    warm, loud = (bringup.clean_steps([{"do": "Read it", "readings": [{"min": 20, "max": 30, "unit": u}]}])[0]["expects"] for u in ("C", "dBm"))
    assert warm[0]["unit"] == "°C" and bringup.judge(warm, "24.5 degC") == "pass" and bringup.judge(loud, "14 dBm") == "fail" and bringup.judge(loud, "22") == "pass"
    assert bringup.judge(usb["expects"], "lots") is None and secs[1]["items"][0]["expects"][0]["kind"] == "approx"
    assert bringup.judge(usb["expects"], "148") == "pass" and bringup.judge(usb["expects"], "0.1 V") is None   # bare = the plan's mA
    assert bringup.judge(short["expects"], "4.7k") == "pass" and bringup.judge(short["expects"], "0.5k") == "fail"
    assert bringup.judge(short["expects"], "2 Mohm") == "pass" and usb["expects"][0]["shown"] == "mA"
    numbered = bringup.parse("Intro = 3 V ± 1 % is not a step\n1. Look it over\n   closely\n2) Power: < 20 mA\n")
    assert [i["text"] for i in numbered[0]["items"]] == ["Look it over closely", "Power: < 20 mA"] and numbered[0]["items"][1]["expects"]
    p = fixture_copy("bringup")
    os.makedirs(os.path.join(p.root, "docs"), exist_ok=True)
    open(os.path.join(p.root, "docs", "bring-up.md"), "w").write(md)
    bringup.record(p.root, "1", usb["key"], done=True, value="148 mA")
    serial = bringup.add_board(p.root, "SN-002")
    bringup.record(p.root, serial, v33["key"], value="3.9")
    st = bringup.state(p.root)
    assert st["current"] == "SN-002" and st["fails"] == 1 and st["done"] == 0 and st["total"] == 4, st
    rep = bringup.report(p.root)
    assert "Board 1: 1 of 4" in rep and "fail" in rep and "SN-002" in rep


@test()
def bring_up_plan_finds_the_fault_and_feeds_the_next_revision():
    """Claude's plan (steps with readings, limits and where to put the probe) reads back as written until the .md is edited;
    a reading out of range fails its step; the measurements added to find the fault show after it on that board only; and
    what failed is offered for the next revision, whose list closes with causes and changes and is written out."""
    from tracewright import bringup, respin, history
    p = fixture_copy("bench")
    p.tw = p                                                                       # (the app's project holds the toolkit's)
    history.init(p.root)
    history.snapshot(p.root, "start")
    steps = [{"section": "Before power", "do": "Look the board over."},
             {"section": "First power", "do": "Apply 5 V.", "caution": "100 mA limit.",
              "readings": [{"what": "Current", "at": "C1.1", "max": 25, "unit": "mA"}, {"what": "+3V3", "net": "+3V3", "at": "C3.1", "min": 3.23, "max": 3.37, "unit": "V"}]}]
    assert bringup.write(p.root, steps) == 2
    secs = bringup.plan(p.root)
    look, power = [i for s in secs for i in s["items"]]
    assert [s["title"] for s in secs] == ["Before power", "First power"] and power["caution"] and power["expects"][0]["label"] == "under 25 mA", secs
    assert abs(power["expects"][0]["hi"] - 0.025) < 1e-12 and power["expects"][1]["at"] == "C3.1", power
    for bad in ([], [{"do": ""}], [{"do": "x", "readings": [{"unit": "V"}]}], [{"do": "x", "readings": [{"unit": "bananas", "min": 1}]}]):
        try:
            bringup.write(p.root, bad)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass
    assert bringup._unit("mVpp") == ("V", 1e-3) and bringup._unit("Vrms") == ("V", 1.0) and bringup._unit("pp") is None
    assert abs(bringup.reading("40 mVpp", "V") - 0.04) < 1e-12
    bringup.record(p.root, "1", look["key"], done=True, ok=True)
    bringup.record(p.root, "1", power["key"], done=True, values_=["9", "2.41"])
    st = bringup.state(p.root)
    assert (st["done"], st["fails"], st["total"]) == (2, 1, 2), st
    bringup.diagnose(p.root, "1", power["key"], [{"do": "Measure U1's input.", "readings": [{"what": "VIN", "min": 4.7, "unit": "V"}]}])
    order = [i.get("for_") for s in bringup.state(p.root)["sections"] for i in s["items"]]
    assert order == [None, None, power["key"]], order
    bringup.add_board(p.root, "2")
    assert bringup.state(p.root)["total"] == 2                                     # the other board has no fault to find
    txt = bringup.as_text(p.root, "1")
    assert "FAIL" in txt and "expected 3.23 to 3.37 V, measured 2.41 (fail)" in txt and "(fault finding)" in txt, txt
    # the next revision
    st = respin.state(p)
    assert st["current"] == "A" and st["next"] == "B" and len(st["suggest"]) == 1 and "+3V3 2.41, expected 3.23 to 3.37 V" in st["suggest"][0]["text"], st
    r = respin.start(p, "B", [st["suggest"][0], "Add a test point on SDA"])
    assert r["base"] and respin.rev_of(p) == "B" and '(rev "B")' in open(p.pcb, encoding="utf-8").read(), r
    st = respin.state(p)
    assert st["current"] == "B" and [i["id"] for i in st["open"]["items"]] == ["c1", "c2"] and not st["suggest"], st
    for bad in (lambda: respin.start(p, "C", []), lambda: respin.finish(p), lambda: respin.update(p, "c1", status="done"),
                lambda: respin.update(p, "c2", status="not_needed"), lambda: respin.update(p, "c9", text="x"), lambda: respin.add(p, [" "])):
        try:
            bad()
            raise AssertionError("accepted something it should not")
        except ValueError:
            pass
    respin.update(p, "c1", status="done", cause="The divider is wrong.", change="U1 fixed at 3.3 V.", refs=["U1", "R1"])
    respin.update(p, "c2", status="not_needed", cause="J2 brings SDA out already.")
    out = respin.finish(p)
    md = open(os.path.join(p.root, out["path"]), encoding="utf-8").read()
    assert "Cause: The divider is wrong." in md and "No change: J2 brings SDA out already." in md and "Found by: Bench" in md, md
    assert respin.state(p)["open"] is None and [respin.next_rev(x) for x in ("A", "Z", "1", "1.9", "v2", "")] == ["B", "AA", "2", "1.10", "v3", "B"]
    # a plan edited by hand since is read from the .md
    with open(os.path.join(p.root, "docs", "bring-up.md"), "a", encoding="utf-8") as f:
        f.write("- [ ] VOUT = 3.3 V +/- 2 %\n")
    last = bringup.plan(p.root)[-1]["items"][-1]
    assert last["expects"][0]["kind"] == "range" and abs(last["expects"][0]["lo"] - 3.234) < 1e-9, last


def _small_pdf(path, pages):
    """A PDF of text pages (each a list of lines), written by hand: no PDF writer is needed to test a reader."""
    objs, kids = [], []
    font = 3
    objs += [None, None, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for lines in pages:
        body = b"BT /F1 11 Tf 14 TL 60 740 Td " + b" ".join(b"(" + l.encode("latin-1").replace(b"(", b"[").replace(b")", b"]") + b") Tj T*" for l in lines) + b" ET"
        objs.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(body), body))
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R /Resources << /Font << /F1 %d 0 R >> >> >>" % (len(objs), font))
        kids.append(len(objs))
    objs[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[1] = b"<< /Type /Pages /Count %d /Kids [%s] >>" % (len(kids), b" ".join(b"%d 0 R" % k for k in kids))
    out, at = b"%PDF-1.4\n", []
    for i, o in enumerate(objs):
        at.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i + 1, o)
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % a for a in at)
    out += b"trailer << /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, x)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(out)


@test()
def data_sheet_card_numbers_are_looked_for_on_their_page():
    """A card's figures are searched for on the page each cites: one that is not there is marked and named, a card whose
    figures all check out serves other projects too, and a page opens as a PDF of its own."""
    import io
    from pypdf import PdfReader
    from tracewright import datacard
    p = fixture_copy("cards")
    p.tw = p
    filler = ["This page describes the regulator in the usual words, long enough to be read as text and not as a picture."] * 4
    _small_pdf(os.path.join(p.root, "docs", "datasheets", "TLV75533.pdf"),
               [["TLV755 500 mA low-dropout regulator"] + filler, ["Input voltage 1.45 to 5.5 V", "Output current 500 mA", "Quiescent current 25 uA"] + filler,
                ["Typical application: COUT 1.0 uF or more, X5R"] + filler])
    card = {"what": "500 mA LDO, 3.3 V", "limits": [
        {"name": "Input voltage", "min": 1.45, "max": 5.5, "unit": "V", "page": 2}, {"name": "Output current", "max": "500", "unit": "mA", "page": 2},
        {"name": "Quiescent current", "typ": 35, "unit": "uA", "page": 2}, {"name": "Nothing", "unit": "V", "page": 2}],
        "needs": [{"text": "1 uF X5R at the output", "page": 3}], "traps": [], "circuit_page": 3, "layout_page": 9}
    c, odd = datacard.save(p, card, "TLV75533", "C2861882")
    assert len(c["limits"]) == 3 and [r["seen"] for r in c["limits"]] == [True, True, False], c["limits"]
    assert odd == ["Quiescent current: 35 uA is not in the text of page 2"] and c["layout_page"] is None and c["circuit_page"] == 3, (odd, c)
    other = fixture_copy("cards-other")
    other.tw = other
    assert datacard.find(other, "TLV75533") is None                              # a doubtful card stays where it is
    card["limits"][2]["typ"] = 25
    c, odd = datacard.save(p, card, "TLV75533", "C2861882")
    got = datacard.find(other, "TLV75533")
    assert not odd and got and got["from"] == "another project" and got["pdf"] is None, (odd, got)
    assert datacard.find(p, "", "c2861882") is None and datacard.find(p, "TLV75533")["pdf"].endswith("TLV75533.pdf")
    txt = datacard.as_text(c)
    assert "Input voltage [operating]: min 1.45, max 5.5 V (p. 2)" in txt and "Typical circuit: page 3" in txt, txt
    one = datacard.one_page(os.path.join(p.root, c["pdf"]), 2)
    assert len(PdfReader(io.BytesIO(one)).pages) == 1 and "5.5 V" in PdfReader(io.BytesIO(one)).pages[0].extract_text()
    for bad in ({}, {"what": "x"}, {"what": "", "needs": [{"text": "y"}]}):
        try:
            datacard.save(p, bad, "TLV75533")
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass


@test()
def savings_finds_only_exact_basic_equivalents():
    """An Extended 0402 10k gets the Basic 10k; a 50 V capacitor never gets a 25 V one; C0G stays C0G."""
    from tracewright import savings, bom as bomlib
    assert savings.ohms("4k7") == 4700 and savings.ohms("10k") == 10000 and savings.ohms("100R") == 100 and savings.ohms("5mR") == 0.005
    assert abs(savings.farads("100n") - 1e-7) < 1e-15 and abs(savings.farads("22p C0G") - 2.2e-11) < 1e-18
    assert savings.ohms("49.9k 1%") == 49900 and savings.ohms("2R2") == 2.2 and savings.ohms("10 k") == 10000 and savings.ohms("DNP") is None
    assert abs(savings.farads("4u7") - 4.7e-6) < 1e-15 and abs(savings.farads("2n2") - 2.2e-9) < 1e-18
    assert savings._tolerance("10kΩ ±0.1% 0402") == 0.1 and savings._watts("62.5mW 0402") == 0.0625
    assert savings.package_of("R_0402_1005Metric") == "0402" and savings.package_of("TO-252-2") is None
    rows = [{"refs": ["R7"], "qty": 1, "value": "10k", "footprint": "R_0402_1005Metric", "assembled": True, "lcsc": "C999", "mpn": "",
             "source": {"lib": "Extended", "jlc_price": 0.02}},
            {"refs": ["C3", "C4"], "qty": 2, "value": "470n 50V", "footprint": "C_0603_1608Metric", "assembled": True, "lcsc": "C888", "mpn": "",
             "source": {"lib": "Extended", "jlc_price": 0.01}},
            {"refs": ["C9"], "qty": 1, "value": "22p C0G", "footprint": "C_0402_1005Metric", "assembled": True, "lcsc": "C777", "mpn": "",
             "source": {"lib": "Extended"}},
            {"refs": ["R8"], "qty": 1, "value": "10k 0.1%", "footprint": "R_0402_1005Metric", "assembled": True, "lcsc": "C666", "mpn": "",
             "source": {"lib": "Extended"}},
            {"refs": ["R9"], "qty": 1, "value": "49.9k", "footprint": "R_0402_1005Metric", "assembled": True, "lcsc": "C555", "mpn": "",
             "source": {"lib": "Extended"}},
            {"refs": ["R10"], "qty": 1, "value": "100R", "footprint": "R_0603_1608Metric", "assembled": True, "lcsc": "C444", "mpn": "",
             "source": {"lib": "Extended", "describe": "100Ω 250mW ±1% 0603 Anti-surge Resistor"}}]
    found = {
        "10kΩ 0402": [{"lcsc": "C25744", "lib": "base", "package": "0402", "jlc_stock": 10 ** 6, "price_1": 0.001, "describe": "10kΩ 50V 62.5mW ±1% 0402 Chip Resistor"}],
        "470nF 0603": [{"lcsc": "C1623", "lib": "Basic", "package": "0603", "jlc_stock": 10 ** 6, "price_1": 0.002, "describe": "25V 470nF X7R ±10% 0603 MLCC"}],
        "22pF 0402": [{"lcsc": "C1555", "lib": "Basic", "package": "0402", "jlc_stock": 10 ** 6, "price_1": 0.001, "describe": "50V 22pF X7R ±5% 0402 MLCC"},
                      {"lcsc": "C1554", "lib": "Basic", "package": "0402", "jlc_stock": 10 ** 6, "price_1": 0.002, "describe": "50V 22pF C0G ±5% 0402 MLCC"}],
        "49.9kΩ 0402": [{"lcsc": "C25777", "lib": "Basic", "package": "0402", "jlc_stock": 10 ** 6, "price_1": 0.001, "describe": "50kΩ 62.5mW ±1% 0402 Chip Resistor"}],
        "100Ω 0603": [{"lcsc": "C22775", "lib": "Basic", "package": "0603", "jlc_stock": 10 ** 6, "price_1": 0.001, "describe": "100Ω 100mW ±1% 0603 Chip Resistor"}],
    }
    import tw.jlc as jlc
    real_bom, real_parts = bomlib.bom_data, jlc.Parts
    class FakeParts:
        def __init__(self, *a, **k): pass
        def search(self, q, n=25): return {"items": found.get(q, [])}
    bomlib.bom_data = lambda tw, board=None: {"rows": rows}
    jlc.Parts = FakeParts
    try:
        import types
        r = savings.suggestions(types.SimpleNamespace(root=FIXTURE), None, boards=5)
    finally:
        bomlib.bom_data, jlc.Parts = real_bom, real_parts
    got = {tuple(i["refs"]): i["instead"]["lcsc"] for i in r["items"]}
    # 25 V refused for 50 V; X7R refused for C0G; 1 % refused for 0.1 %; 50 k refused for 49.9 k; 100 mW refused for 250 mW
    assert got == {("R7",): "C25744", ("C9",): "C1554"}, (got, r["skipped"])
    assert {tuple(s["refs"]) for s in r["skipped"]} == {("C3", "C4"), ("R8",), ("R9",), ("R10",)} and r["total"] >= 6.0
    assert "C999 -> C25744" in savings.claude_message(r["items"])


@test()
def data_sheet_pages_for_the_typical_application():
    """The data sheet's typical application circuit and layout example are found by their headings."""
    import io
    from tw import datasheets
    def page(text):
        stream = f"BT /F1 14 Tf 72 720 Td ({text}) Tj ET".encode()
        return stream
    pages = ["1 Features", "9.2 Typical Application", "10.1 Layout Guidelines", "Revision history"]
    objs, kids = [], []
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offs = []
    def obj(n, body):
        offs.append((n, out.tell()))
        out.write(f"{n} 0 obj\n".encode() + body + b"\nendobj\n")
    n_pages = len(pages)
    obj(1, b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n_pages))
    obj(2, f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    font = 3 + 2 * n_pages
    for i, t in enumerate(pages):
        obj(3 + 2 * i, f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {4 + 2 * i} 0 R /Resources << /Font << /F1 {font} 0 R >> >> >>".encode())
        st = page(t)
        obj(4 + 2 * i, f"<< /Length {len(st)} >>\nstream\n".encode() + st + b"\nendstream")
    obj(font, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    xref = out.tell()
    out.write(f"xref\n0 {font + 1}\n0000000000 65535 f \n".encode())
    for n, o in sorted(offs):
        out.write(f"{o:010d} 00000 n \n".encode())
    out.write(f"trailer << /Size {font + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    f = os.path.join(TMP, "ds.pdf")
    os.makedirs(TMP, exist_ok=True)
    open(f, "wb").write(out.getvalue())
    found = datasheets.find_pages(f)
    assert [(x["page"], x["kind"]) for x in found] == [(2, "application"), (3, "layout")], found
