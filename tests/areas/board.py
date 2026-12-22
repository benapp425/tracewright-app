"""The board: its reader, exact file edits, geometry, stack-ups, cut-outs, pictures and history frames."""
from kit import *


@test()
def sexp_roundtrip_and_splice():
    from tw import sexp
    txt = '(kicad_pcb (version 1)\n\t(footprint "A:B" (at 1 2 90))\n\t(net "x \\"q\\"")\n)'
    t = sexp.parse(txt, spans=True)
    fp = sexp.find(t, "footprint")
    at = sexp.find(fp, "at")
    new = sexp.splice(txt, [(at, "(at 3 4 0)")])
    assert "(at 3 4 0)" in new and new.count("(footprint") == 1
    assert sexp.parse(new)[0] == "kicad_pcb"
    assert str(sexp.find(t, "net")[1]) == 'x "q"'


@test()
def board_reader_on_fixture():
    from tw.board import Board
    b = Board.load(os.path.join(FIXTURE, "hardware", "demo", "demo.kicad_pcb"))
    s = b.summary()
    assert s["footprints"] == 22 and s["copper_layers"] == 2 and s["outline_closed"], s
    assert abs(s["size_mm"][0] - 50) < 0.01 and abs(s["size_mm"][1] - 35) < 0.01
    u2 = b.footprints["U2"]
    assert len(u2.pads) == 8 and all(len(p.poly) >= 4 for p in u2.pads)
    j = b.to_json()
    assert len(j["footprints"]) == 22 and j["tracks"]


@test()
def geometry_helpers():
    from tw import geom
    sq = [(0, 0), (10, 0), (10, 10), (0, 10)]
    assert geom.inside((5, 5), sq) and not geom.inside((15, 5), sq)
    assert abs(geom.area(sq)) == 100
    loops, open_ = geom.chain_loops([[(0, 0), (1, 0)], [(1, 1), (1, 0)], [(1, 1), (0, 1)], [(0, 1), (0, 0)]])
    assert len(loops) == 1 and not open_
    x, y = geom.rot(1, 0, 90)
    assert abs(x) < 1e-9 and abs(y + 1) < 1e-9          # KiCad: +90 turns +x toward screen-up


@test(needs=("kicad", "kpy"))
def board_ops_roundtrip_is_exact():
    from tw.pcb import client
    from tw.board import Board
    from tw import sexp
    p = fixture_copy("ops")
    before = open(p.pcb).read()
    u = Board.load(p.pcb).footprints["C4"]
    # 90 degrees: KiCad turns a footprint's rectangles into polygons at any other angle, for good
    r1 = client.apply(p, [{"op": "move", "ref": "C4", "x": u.x + 1, "y": u.y, "rot": 90},
                          {"op": "track", "net": "GND", "layer": "B.Cu", "a": [101, 101], "b": [102, 101], "w": 0.3}], live=False)
    assert r1["ok"], r1
    r2 = client.apply(p, [{"op": "delete", "region": [100.9, 100.9, 102.1, 101.1], "kinds": ["track"]},
                          {"op": "move", "ref": "C4", "x": u.x, "y": u.y, "rot": u.angle}], live=False)
    assert r2["ok"], r2

    def norm(t):
        def strip(n):
            return [strip(x) for x in n if not (isinstance(x, list) and x and x[0] in ("uuid", "tstamp"))] if isinstance(n, list) else str(n)
        return strip(sexp.parse(t))
    assert norm(before) == norm(open(p.pcb).read()), "board content changed after an undone edit"


@test(needs=("kicad", "kpy"))
def board_worker_edits_in_milliseconds_and_reloads():
    """The board worker keeps the board loaded: edits answer with each new item's id, track_set and via_set change what
    they name, a delete by id takes it off, and an edit made to the file from elsewhere is seen (the worker reloads)."""
    from tw.pcb import worker, client
    from tw.board import Board
    p = fixture_copy("worker")
    b0 = Board.load(p.pcb)
    c4, r1 = b0.footprints["C4"], b0.footprints["R1"]
    res = worker.apply(p.pcb, [{"op": "move", "ref": "C4", "x": c4.x + 1, "y": c4.y},
                               {"op": "track", "net": "GND", "layer": "B.Cu", "a": [101, 101], "b": [103, 101], "w": 0.3},
                               {"op": "via", "net": "GND", "x": 103, "y": 101}])
    assert res["ok"] and res["saved"], res
    tr = [c for c in res["changes"] if c["kind"] == "track"][0]
    vi = [c for c in res["changes"] if c["kind"] == "via"][0]
    assert tr["uuid"] and vi["uuid"], res["changes"]
    t0 = time.time()
    res = worker.apply(p.pcb, [{"op": "track_set", "uuid": tr["uuid"], "w": 0.5, "b": [104, 101]},
                               {"op": "via_set", "uuid": vi["uuid"], "x": 104}])
    assert res["ok"], res
    assert time.time() - t0 < 2.0, "the worker should not start KiCad's Python again"
    b1 = Board.load(p.pcb)
    t = [t for t in b1.tracks if t.uuid == tr["uuid"]][0]
    assert abs(t.w - 0.5) < 1e-6 and abs(t.b[0] - 104) < 1e-6, (t.w, t.b)
    assert any(abs(v.x - 104) < 1e-6 and v.uuid == vi["uuid"] for v in b1.vias)
    # an edit to the file the worker did not make: the worker picks it up before its next one
    one = client.kicad.kpy("kpy_ops.py", input_json={"board": p.pcb, "ops": [{"op": "move", "ref": "R1", "x": r1.x + 2, "y": r1.y}],
                                                     "save": True}, check=False)
    assert client.kicad.last_json(one[1])["ok"], one
    res = worker.apply(p.pcb, [{"op": "delete", "uuids": [tr["uuid"], vi["uuid"]]}])
    assert res["ok"], res
    b2 = Board.load(p.pcb)
    assert abs(b2.footprints["R1"].x - (r1.x + 2)) < 1e-6, "the worker saved over an edit made elsewhere"
    assert abs(b2.footprints["C4"].x - (c4.x + 1)) < 1e-6
    assert not [t for t in b2.tracks if t.uuid == tr["uuid"]] and not [v for v in b2.vias if v.uuid == vi["uuid"]]
    bad = worker.apply(p.pcb, [{"op": "track_set", "uuid": "00000000-0000-0000-0000-000000000000", "w": 1}])
    assert not bad["ok"], bad


@test(needs=("kicad", "kpy"))
def ratsnest_from_the_copper_agrees_with_drc():
    """The board view's ratsnest comes from the copper (pads, tracks, vias, filled pours): none on the routed demo, as
    KiCad's DRC says; take a track off and the connection it made shows, one line per break, as DRC counts them."""
    from tw import ratsnest, kicad
    from tw.board import Board
    from tw.pcb import worker
    p = fixture_copy("ratsnest")
    assert ratsnest.ratsnest(Board.load(p.pcb)) == []
    b = Board.load(p.pcb)
    cut = [t for t in b.tracks if t.net.split("/")[-1] not in ("GND",) and t.length() > 2][:2]
    res = worker.apply(p.pcb, [{"op": "delete", "uuids": [t.uuid for t in cut]}])
    assert res["ok"], res
    b = Board.load(p.pcb)
    links = ratsnest.ratsnest(b)
    d = kicad.drc(p.pcb, os.path.join(p.build, "drc-rats.json"))
    assert links and len(links) == len(d["unconnected_items"]), (len(links), len(d["unconnected_items"]))
    nets = {l[4] for l in links}
    assert nets == {t.net for t in cut}, (nets, {t.net for t in cut})


@test(needs=("kicad", "kpy"))
def board_edits_from_the_app_undo_and_redo():
    """The board view's edits: applied (one undo step each), told to Claude in words, remembered as the user's own
    (handmade.json); undo and redo put the board back and forth; an edit from elsewhere ends the history; refused
    while Claude works, and for ops the board view does not make."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import boardedit
    from tw.board import Board
    from tw.pcb import client
    pid = ProjectStore().import_copy(FIXTURE, "Edit demo").id

    async def go():
        webapp = make_app()
        app = webapp["app"]
        async with TestClient(TestServer(webapp)) as c:
            base = f"/api/projects/{pid}/board"
            rt = app.rt(pid)
            pcb = rt.p.tw.pcb
            u = Board.load(pcb).footprints["C4"]
            h = await (await c.get(base + "/history")).json()
            assert h["undo"] == 0 and h["redo"] == 0, h
            r = await c.post(base + "/edit", json={"ops": [{"op": "move", "ref": "C4", "x": u.x + 1.5, "y": u.y, "rot": 90}], "label": "Move C4"})
            d = await r.json()
            assert r.status == 200 and d["ok"] and d["history"]["undo"] == 1 and d["history"]["undo_label"] == "Move C4", d
            assert abs(Board.load(pcb).footprints["C4"].x - (u.x + 1.5)) < 1e-6
            said = " ".join(rt.user_changes)
            assert "moved C4 to" in said and "90°" in said, said
            assert "C4" in boardedit.handmade(rt.p)["footprints"]
            r = await c.post(base + "/edit", json={"ops": [{"op": "track", "net": "GND", "layer": "B.Cu", "a": [101, 101], "b": [104, 101], "w": 0.3}],
                                                   "label": "Draw a track"})
            d = await r.json()
            assert r.status == 200 and d["history"]["undo"] == 2, d
            uid = [x for x in d["changes"] if x["kind"] == "track"][0]["uuid"]
            assert uid in boardedit.handmade(rt.p)["tracks"]
            r = await c.post(base + "/undo")
            d = await r.json()
            assert r.status == 200 and d["label"] == "Draw a track" and d["history"]["redo"] == 1, d
            assert not [t for t in Board.load(pcb).tracks if t.uuid == uid]
            d = await (await c.post(base + "/undo")).json()
            assert d["label"] == "Move C4" and abs(Board.load(pcb).footprints["C4"].x - u.x) < 1e-6, d
            assert (await c.post(base + "/undo")).status == 409                        # nothing more to undo
            d = await (await c.post(base + "/redo")).json()
            assert d["label"] == "Move C4" and abs(Board.load(pcb).footprints["C4"].x - (u.x + 1.5)) < 1e-6, d
            assert d["history"] == {"undo": 1, "redo": 1, "undo_label": "Move C4", "redo_label": "Draw a track"}, d
            # an edit from elsewhere (Claude, KiCad): the history ends there
            client.kicad.kpy("kpy_ops.py", input_json={"board": pcb, "ops": [{"op": "move", "ref": "R1", "x": 120, "y": 100}], "save": True}, check=False)
            h = await (await c.get(base + "/history")).json()
            assert h["undo"] == 0 and h["redo"] == 0, h
            assert (await c.post(base + "/redo")).status == 409
            r = await c.post(base + "/edit", json={"ops": [{"op": "outline", "rect": [0, 0, 10, 10]}]})
            assert r.status == 400 and "outline" in (await r.json())["error"]
            r = await c.post(base + "/edit", json={"ops": [{"op": "move", "ref": "NOPE", "x": 1, "y": 1}]})
            assert r.status == 422 and (await (await c.get(base + "/history")).json())["undo"] == 0
            app.agent_busy = lambda _pid: True
            r = await c.post(base + "/edit", json={"ops": [{"op": "move", "ref": "C4", "x": u.x, "y": u.y}]})
            assert r.status == 409 and "Claude is working" in (await r.json())["error"]
    asyncio.run(go())


@test(needs=("kicad", "kpy"))
def stackups_planned_checked_and_put_on_the_board():
    """Stack-ups, 2 to 10 layers: every count's starting point holds (every signal layer next to a plane); a plane on
    an outer layer, an unknown build or net, or a count past the agreed limit is refused; Claude's tool saves the plan
    with its reason and puts it on the board: six copper layers, the planes typed as such and poured, the fab's build
    written into the board file (read back for impedance, kept by KiCad), named for the order; the board view gets
    each layer's role; going down to four with copper on the layers that would go is refused."""
    from tracewright.server import App
    from tracewright.projects import ProjectStore
    from tracewright import agent_tools
    from tw import stackup
    from tw.board import Board
    from tracewright import order
    for n in stackup.COUNTS:
        plan, probs = stackup.validate({"layers": n}, ["GND", "+3V3", "SDA"])
        assert not [t for s_, t in probs if s_ == "error"], (n, probs)
        assert len(plan["roles"]) == n and plan["roles"][0] == plan["roles"][-1] == "signal"
        if n >= 4:
            assert "GND" in plan["planes"].values() and not [t for s_, t in probs if "no plane next" in t], (n, probs)
    bad = {"outer plane": {"layers": 4, "roles": ["plane", "signal", "plane", "signal"]},
           "unknown build": {"layers": 6, "preset": "JLC04161H-7628"}, "unknown net": {"layers": 4, "planes": {"In1.Cu": "VNOPE"}},
           "three layers": {"layers": 3}}
    for what, pl in bad.items():
        _, probs = stackup.validate(pl, ["GND", "+3V3"])
        assert any(s_ == "error" for s_, _ in probs), (what, probs)
    _, probs = stackup.validate({"layers": 6}, ["GND"], limit=4)
    assert any("agreed limit is 4" in t for _, t in probs), probs
    assert "In1.Cu: GND plane" in stackup.describe(stackup.default_plan(4, {"GND": 9, "+3V3": 4}))
    pid = ProjectStore().import_copy(FIXTURE, "Stack-up demo").id

    async def go():
        app = App()
        rt = app.rt(pid)
        try:
            T = {t.name: t.handler for t in agent_tools.tool_list(rt, app)}
            out = (await T["stackup"]({"action": "plan", "layers": 6, "why": "short"}))
            assert out.get("is_error"), out
            out = (await T["stackup"]({"action": "plan", "layers": 6, "why": "Two signal layers between ground planes for the USB pair."}))
            txt = out["content"][0]["text"]
            assert not out.get("is_error") and "In1.Cu: GND plane" in txt and "saved" in txt, txt
            assert rt.p.cfg["stackup"]["why"].startswith("Two signal layers"), rt.p.cfg.get("stackup")
            out = await T["stackup"]({"action": "apply"})
            assert not out.get("is_error"), out
            pcb = rt.p.tw.pcb
            b = Board.load(pcb)
            assert b.copper == stackup.names(6), b.copper
            types = {n: t for _, n, t, _ in b.layers}
            assert [types[l] for l in b.copper] == ["signal", "power", "signal", "power", "power", "signal"], types
            assert b.dielectric_between("F.Cu", "In1.Cu") == (0.1088, 4.16), b.dielectric_between("F.Cu", "In1.Cu")
            assert stackup.identify(b) == "JLC06161H-2116" and order.specs(b)["stackup"] == "JLC06161H-2116"
            planes = {z.layers[0]: z.net for z in b.zones if z.name.endswith(z.layers[0]) and "plane" in z.name}
            assert planes.get("In1.Cu") == "GND" and planes.get("In4.Cu") == "GND" and planes.get("In3.Cu"), planes
            assert all(sum(len(f) for f in z.fills.values()) for z in b.zones if "plane" in z.name), "a plane is not poured"
            js = rt.board_json()
            assert js["stackup"]["roles"]["In2.Cu"]["role"] == "signal" and js["stackup"]["roles"]["In1.Cu"] == {"role": "plane", "net": "GND"}, js["stackup"]
            # down to four layers: In3 and In4 hold planes, so no
            plan4, _ = stackup.validate({"layers": 4}, list(b.nets))
            res = stackup.apply(rt.p.tw, plan4)
            assert not res["ok"] and "In3.Cu" in res["error"], res
            # the same six layers with In3 a signal layer now: its old plane comes off, the new one goes on In2
            plan_b = dict(rt.p.cfg["stackup"], roles=["signal", "plane", "plane", "signal", "plane", "signal"],
                          planes={"In1.Cu": "GND", "In2.Cu": planes["In3.Cu"], "In4.Cu": "GND"})
            res = stackup.apply(rt.p.tw, plan_b)
            assert res["ok"] and any("taken off" in d for d in res["did"]), res
            on = {z.layers[0] for z in Board.load(pcb).zones if "plane" in z.name}
            assert on == {"In1.Cu", "In2.Cu", "In4.Cu"}, on
        finally:
            rt.stop()
    asyncio.run(go())


@test(needs=("kicad",))
def net_model_declared_over_inferred():
    """The net model: names and pins give a first reading (+3V3 a 3.3 V supply, GND ground, USB_D_P/N a
    pair); declarations in tracewright.json win (a current makes a net loaded, not a supply; a declared
    supply gets its voltage); the checks follow the model; net classes are sized from currents (IPC-2221)
    and impedances; a declaration naming no net is reported."""
    from tw import netmodel
    from tw.checks import runner
    from tw.checks.context import Context
    from tw.pro import ProjectSettings
    from tw.board import Board
    p = fixture_copy("netmodel")
    m = netmodel.for_project(p)
    assert m.kind("+3V3") == "power" and m.voltage("+3V3") == 3.3 and m.kind("GND") == "ground", m.get("+3V3")
    assert m.kind("USB_D_P") == "pair" and m.partner("USB_D_P") == "USB_D_N", m.get("USB_D_P")
    assert m.get("+3V3")["source"]["kind"] == "inferred" and "3 supplies" not in m.summary()
    netmodel.declare(p, "+5V", kind="power", voltage=5, current=2.5)
    netmodel.declare(p, "RESET", current=3)                                  # heavy, kind still guessed
    netmodel.declare(p, "USB_D_P", impedance=90)
    netmodel.declare(p, "NOT_A_NET", kind="power", voltage=12)
    p = env.Project(p.root)
    m = netmodel.for_project(p)
    r = m.get("+5V")
    assert r["current"] == 2.5 and r["source"]["current"] == "tracewright.json" and r["kind"] == "power", r
    assert m.kind("RESET") != "power" and m.current("RESET") == 3.0
    assert [k for k, _ in m.unused_keys()] == ["NOT_A_NET"]
    ctx = Context(p, offline=True)
    assert "RESET" not in ctx.power_nets() and "+5V" in ctx.power_nets()
    res = runner.run_all(p, only=["nets.model"], offline=True, write=False)
    msgs = [f["message"] for c in res["checks"] for f in c["findings"]]
    assert any("NOT_A_NET" in x for x in msgs) and any("RESET carries 3 A" in x for x in msgs), msgs
    classes, assign = netmodel.suggest_classes(m, Board.load(p.pcb), pro=ProjectSettings.load(p.pro))
    assert assign.get("+5V") == "Power 2.5 A" and classes["Power 2.5 A"]["track_width"] >= 0.8, (classes, assign)
    assert assign.get("USB_D_P") == assign.get("USB_D_N") and "diff_pair_gap" in classes[assign["USB_D_P"]]
    changed = netmodel.apply_classes(p.pro, classes, assign)
    again = netmodel.apply_classes(p.pro, classes, assign)
    assert changed and not again, (changed, again)                          # writing it twice changes nothing
    pro = ProjectSettings.load(p.pro)
    assert pro.class_of("+5V") == "Power 2.5 A" and pro.cls("Power 2.5 A")["track_width"] >= 0.8
    netmodel.declare(p, "+5V", current=12)                                     # more than a track carries: a pour, and it says so
    heavy, _ = netmodel.suggest_classes(netmodel.for_project(env.Project(p.root)), Board.load(p.pcb))
    assert heavy["Power 12 A"]["track_width"] == netmodel.POUR_W and "pour" in heavy["Power 12 A"]["_note"], heavy
    netmodel.declare(p, "NOT_A_NET", kind=None, voltage=None)                 # clearing every field removes it
    assert "NOT_A_NET" not in (json.load(open(os.path.join(p.root, "tracewright.json"))).get("nets") or {})


@test(needs=("kicad",))
def board_model_for_the_3d_view_and_dropped_files():
    """The 3D view's model: KiCad's GLB export (parts named by reference), cached until the board
    changes. Files dropped on the window are copied into uploads/ (not on a server)."""
    import struct
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    pid = ProjectStore().import_copy(FIXTURE, "Model demo").id
    drop = os.path.join(TMP, "datasheet-test.pdf")
    with open(drop, "wb") as f:
        f.write(b"%PDF-1.4 dropped")

    async def go():
        webapp = make_app()
        app = webapp["app"]
        async with TestClient(TestServer(webapp)) as c:
            r = await c.get(f"/api/projects/{pid}/model.glb")
            data = await r.read()
            assert r.status == 200 and r.headers["Content-Type"] == "model/gltf-binary" and data[:4] == b"glTF", (r.status, data[:80])
            jl = struct.unpack("<I", data[12:16])[0]
            names = {n.get("name") for n in json.loads(data[20:20 + jl])["nodes"]}
            assert {"U1", "U2", "J1", "C3"} <= names, sorted(n for n in names if n)[:20]
            first = app.rt(pid).glb()
            t0 = os.path.getmtime(first)
            assert app.rt(pid).glb() == first and os.path.getmtime(first) == t0       # cached
            assert not first.startswith(app.rt(pid).p.root), first                     # not in the project (iCloud)
            r = await c.post(f"/api/projects/{pid}/add-files", json={"paths": [drop, "/nonexistent/x.pdf"]})
            assert (await r.json())["saved"] == ["uploads/datasheet-test.pdf"]
            root = ProjectStore().get(pid).root
            assert open(os.path.join(root, "uploads", "datasheet-test.pdf"), "rb").read() == b"%PDF-1.4 dropped"
            app.server_mode = True
            assert (await c.post(f"/api/projects/{pid}/add-files", json={"paths": [drop]})).status == 400
    asyncio.run(go())


@test(needs=("kicad",))
def glb_optimizer_merges_primitives_and_keeps_every_triangle():
    from tw import kicad as twk, glbopt
    p = fixture_copy("glb")
    raw = os.path.join(TMP, "glb-raw.glb")
    twk.pcb_glb(p.pcb, raw)
    out = os.path.join(TMP, "glb-light.glb")
    r = glbopt.optimize(raw, out)
    assert r["primitives"][1] < r["primitives"][0], r

    def census(path):
        js, b = glbopt.read_glb(path)
        tris = sum(js["accessors"][q["indices"]]["count"] // 3 if "indices" in q else js["accessors"][q["attributes"]["POSITION"]]["count"] // 3
                   for m in js["meshes"] for q in m["primitives"])
        return tris, {n.get("name") for n in js["nodes"]}
    t0, n0 = census(raw)
    t1, n1 = census(out)
    assert t0 == t1, (t0, t1)
    assert {"U1", "U2", "J1"} <= n1 and any(str(n).endswith("_PCB") for n in n1), sorted(str(x) for x in n1)[:30]


@test()
def timelapse_frames_replay_to_the_board():
    """Every change becomes a delta frame (keyframes between); replaying the frames gives the board's
    picture; the router's in-flight frames are retired by the next file frame; history rebuilds it."""
    import subprocess
    from tw.board import Board
    from tracewright.timelapse import Timelapse, picture, apply
    p = fixture_copy("tl")
    b = Board.load(p.pcb)
    tl = Timelapse(p.root)
    assert tl.record(b, "start")["n"] == 1
    assert tl.record(b, "you") is None                               # nothing changed: no frame
    fp = b.fp_list[0]
    fp.x += 3.0
    b.tracks = b.tracks[:-5]
    fr = tl.record(b, "claude")
    assert fr and "moved" in fr["note"] and "-5 tracks" in fr["note"], fr
    tl.record_route("GND", [{"a": [1, 1], "b": [2, 2], "w": 0.3, "layer": "F.Cu"}], [], 1, 1)
    frames = tl.frames()
    assert [f["src"] for f in frames] == ["start", "claude", "router"] and frames[0].get("k") and frames[2].get("tmp")
    st = None
    for f in frames:
        st = apply(st, f)
    assert any(k.startswith("r:") for k in st["tr"])
    b.tracks = b.tracks[:-1]
    tl.record(b, "you")
    st = apply(st, tl.frames(3)[0])
    pic = picture(b)
    assert not any(k.startswith("r:") for k in st["tr"]) and st["fp"] == pic["fp"] and set(st["tr"]) == set(pic["tr"])
    tl2 = Timelapse(p.root)                                          # read back from the file
    assert tl2.count() == 4
    # rebuilt from git history: one frame per commit that changed the board
    run = lambda *a: subprocess.run(["git", "-C", p.root, *a], capture_output=True, text=True, check=True)
    run("init", "-q"); run("-c", "user.email=t@t", "-c", "user.name=t", "add", "-A"); run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "first")
    b2 = Board.load(p.pcb)
    txt = open(p.pcb).read()
    open(p.pcb, "w").write(txt.replace(f'(at {b2.fp_list[0].x:g} {b2.fp_list[0].y:g}', f'(at {b2.fp_list[0].x + 2:g} {b2.fp_list[0].y:g}', 1))
    run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", "moved a part")
    n = tl2.from_history(os.path.relpath(p.pcb, p.root))
    notes = [f.get("note") for f in tl2.frames()]
    assert n == 2 and notes[0] == "first" and len(notes) == 2, notes


@test(needs=("kicad", "kpy"))
def cutouts_and_slots_on_the_outline():
    """A milled slot or cut-out goes on the outline layer in one operation; drawn again over the same place it replaces
    the old one, and it can be taken away; the floorplan's keep-outs named as a slot become one when the plan is applied."""
    from tw.pcb import client
    from tw.board import Board
    from tw import floorplan
    p = fixture_copy("cutouts")
    n0 = len(Board.load(p.pcb).outline)
    for _ in range(2):
        r = client.apply(p, [{"op": "cutout", "slot": {"a": [126, 119], "b": [138, 119], "w": 1.2}}], live=False)
        assert r["ok"], r
        assert len(Board.load(p.pcb).outline) == n0 + 1, len(Board.load(p.pcb).outline)
    assert client.apply(p, [{"op": "cutout", "polygon": [[140, 125], [144, 125], [144, 129], [140, 129]]}], live=False)["ok"]
    assert len(Board.load(p.pcb).outline) == n0 + 2
    assert client.apply(p, [{"op": "cutout", "slot": {"a": [126, 119], "b": [138, 119], "w": 1.2}, "remove": True}], live=False)["ok"]
    assert len(Board.load(p.pcb).outline) == n0 + 1
    fp = {"board": {"w": 40, "h": 30}, "items": [], "holes": [],
          "keepouts": [{"id": "K1", "label": "Routed slot (thermal break)", "x": 20, "y": 15, "w": 12, "h": 1.2},
                       {"id": "K2", "label": "Antenna keep-out", "x": 35, "y": 8, "w": 6, "h": 15}]}
    ops = floorplan.ops(fp, None, origin=(100, 100), outline=False)
    cuts = [o for o in ops if o["op"] == "cutout"]
    assert len(cuts) == 1 and cuts[0]["slot"]["w"] == 1.2 and cuts[0]["slot"]["a"] == [114.6, 115.0], cuts


@test(needs=("kicad", "kpy"))
def silkscreen_tidied_before_release():
    """Before the fab files are plotted the silkscreen is tidied (every reference off pads, other silk and the
    edge; fab.tidy_silk false leaves it), and the release stage waits while a reference still sits on a pad."""
    from tracewright.projects import ProjectStore
    from tracewright import gates
    from tw.board import Board
    from tw.pcb import client
    from tw.outputs import Outputs
    prj = ProjectStore().import_copy(FIXTURE, "Silk demo")
    tw = prj.tw
    r8 = next(f for f in Board.load(tw.pcb).fp_list if f.ref == "R8")
    pad = r8.pads[0]
    res = client.apply(tw, [{"op": "ref_text", "ref": "R8", "x": pad.x, "y": pad.y}], live=False)
    assert res["ok"], res
    ok, miss = gates.gate(prj, "release")
    assert any("reference designator" in m for m in miss), miss
    prj.cfg.setdefault("fab", {})["tidy_silk"] = False
    prj.save()
    assert Outputs(env.Project(prj.root)).silk() is None                  # left as it is when asked
    prj.cfg["fab"]["tidy_silk"] = True
    prj.save()
    rep = Outputs(env.Project(prj.root)).silk()
    assert "R8" in rep["moved"], rep
    ok, miss = gates.gate(prj.reload(), "release")
    assert not any("reference designator" in m for m in miss), miss


@test(needs=("node",))
def board_names_nets_on_copper():
    """The board view's net names: along tracks wide enough to hold them (reading left to right or bottom to
    top, repeated on long runs), inside pads under the number, on vias; the front layer first, a lower
    layer's name never on the front copper, no two names meeting (tests/netnames_check.mjs, in Node)."""
    import subprocess
    r = subprocess.run(["node", os.path.join(ROOT, "tests", "netnames_check.mjs")], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, (r.stdout + r.stderr)[-1500:]


@test(needs=("node", "kicad"))
def board_editor_routes_round_what_is_in_the_way():
    """The board editor's walkaround router and clearance check (web/js/boardgeom.js) on the demo board as the board
    view gets it: every net's pads joined at 45° steps clear of all other copper, crossings seen, keep-outs kept
    (tests/boardgeom_check.mjs, in Node)."""
    import subprocess
    from tracewright.runtime import ProjectRuntime

    class _App:
        server_mode = True

        class hubs:
            @staticmethod
            def get(pid):
                class H:
                    listeners = []

                    def emit(self, *a, **k):
                        pass
                return H()
    from tracewright.projects import Project
    rt = ProjectRuntime(_App(), Project(fixture_copy("geom").root))
    js = rt.board_json()
    assert js and js["rules"]["classes"]["Default"]["clearance"], js and js.get("rules")
    f = os.path.join(TMP, "geom-board.json")
    with open(f, "w") as fh:
        json.dump(js, fh)
    r = subprocess.run(["node", os.path.join(ROOT, "tests", "boardgeom_check.mjs"), f], capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, (r.stdout + r.stderr)[-1500:]


PARSE_BOARD = """(kicad_pcb (version 20240108) (generator "test")
  (general (thickness 1.6))
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user) (45 "Margin" user))
  (setup (pad_to_mask_clearance 0.05))
  (net 0 "") (net 1 "A") (net 2 "B")
  (footprint "T:U" (layer "F.Cu") (at 10 10 90)
    (property "Reference" "U1" (at 0 0 0) (layer "F.SilkS"))
    (clearance 0.3)
    (pad "1" smd rect (at 1 0) (size 1.35 0.4) (layers "F.Cu") (net 1 "A"))
    (pad "2" thru_hole oval (at -1 0 90) (size 1.6 1.1) (drill 0.8 (offset 0 0.25)) (layers "*.Cu")
      (solder_mask_margin 0.1) (net 2 "B")))
  (gr_line (start 0 0) (end 20 0) (layer "Edge.Cuts") (stroke (width 0.1)))
  (gr_line (start 20 0) (end 20 15) (layer "Edge.Cuts") (stroke (width 0.1)))
  (gr_line (start 20 15.05) (end 0 15) (layer "Edge.Cuts") (stroke (width 0.1)))
  (gr_line (start 0 15) (end 0 0) (layer "Edge.Cuts") (stroke (width 0.1)))
  (gr_line (start 0 5) (end 0 8) (layer "Edge.Cuts") (stroke (width 0.1)))
)"""


@test()
def board_reader_pad_angles_offsets_margins_and_loose_outlines():
    """What KiCad means and the reader once missed: a pad line without an angle is a pad at 0 degrees on the board
    (not its footprint's angle); a drill offset moves the copper off the hole; a footprint's own clearance and a pad's
    mask margin are read; an outline with a line drawn twice and a 0.05 mm gap still closes. A power QFN's inner pads
    are no ball grid; a ball grid is."""
    from tw.board import Board
    from tw import geom, escape
    b = Board.parse(PARSE_BOARD)
    fp = b.footprints["U1"]
    p1 = next(p for p in fp.pads if p.num == "1")
    x0, y0, x1, y1 = geom.bbox(p1.polys[0])
    assert abs((x1 - x0) - 1.35) < 1e-6 and abs((y1 - y0) - 0.4) < 1e-6, (x1 - x0, y1 - y0)
    p2 = next(p for p in fp.pads if p.num == "2")
    cx = sum(q[0] for q in p2.polys[0]) / len(p2.polys[0])
    assert abs((p2.x, p2.y)[0] - 10.0) < 1e-6 and abs(cx - 10.25) < 0.02, (p2.x, cx)
    assert p1.clearance == 0.3 and p2.mask == 0.1 and b.mask_margin == 0.05, (p1.clearance, p2.mask, b.mask_margin)
    assert len(b.outline) == 1 and not b.outline_open, (len(b.outline), b.outline_open)
    class F:                                             # footprints made of pads alone, for the ball-grid reader
        def __init__(self, pads):
            self.pads = pads
    class Pd:
        def __init__(self, x, y, w, h):
            self.x, self.y, self.w, self.h, self.layers, self.kind = x, y, w, h, ["F.Cu"], "smd"
    bga = F([Pd(i * 0.8, j * 0.8, 0.4, 0.4) for i in range(5) for j in range(5)])
    assert escape.grid(bga) and escape.grid(bga)["pitch"] == 0.8
    hotrod = F([Pd(0.3 * i, 0.0, 0.25, 0.7) for i in range(7)] + [Pd(0.3 * i, 2.4, 0.25, 0.7) for i in range(7)]
               + [Pd(0.35, 1.2, 0.3, 1.4), Pd(1.05, 1.0, 0.3, 1.0), Pd(1.6, 1.3, 0.3, 1.2), Pd(0.6, 0.9, 0.25, 0.5)])
    assert escape.grid(hotrod) is None


@test(needs=("kicad",))
def pads_of_many_parts_and_nets_in_one_question():
    """The board tool's pads view: every pad of several parts and nets in one answer, with its net, place, size as it lies
    on the board and layer; a trailing * takes every net that begins so; what is not on the board is named."""
    from tracewright.projects import ProjectStore
    from tracewright.server import App
    from tracewright import agent_tools
    pid = ProjectStore().import_copy(FIXTURE, "Pads demo").id

    async def go():
        app = App()
        T = {t.name: t.handler for t in agent_tools.tool_list(app.rt(pid), app)}
        ask = lambda **k: T["board"](k)
        out = (await ask(what="pads", refs=["R1", "NOPE1"], nets=["USB_D_*"]))
        t = out["content"][0]["text"]
        assert "R1.1 (" in t and "R1.2 (" in t and "USB_D_P:" in t and "USB_D_N:" in t and "not on the board: NOPE1" in t, t
        assert re.search(r"R1\.1 \(\d+\.\d{3}, \d+\.\d{3}\) \d\.\d\d x \d\.\d\d F", t), t
        out = await ask(what="pads")
        assert out.get("is_error"), out
        t = (await ask(what="net", nets=["USB_D_P", "USB_D_N", "XX"]))["content"][0]["text"]
        assert t.count(" tracks, ") == 2 and "no net XX" in t, t
    asyncio.run(go())


@test(needs=("kicad", "kpy"))
def names_without_room_and_loose_ground_islands():
    """Two chores at the end of a layout, each one call: a part name with no clear spot gets smaller, then hidden when
    asked, and comes back when asked; a ground island cut off from the rest gets its via."""
    from tracewright.projects import ProjectStore
    from tracewright.server import App
    from tracewright import agent_tools
    from tw.board import Board
    from tw.pcb import client, stitch
    from tw import silk
    prj = ProjectStore().import_copy(FIXTURE, "Chores demo")
    pid, tw = prj.id, prj.tw
    b = Board.load(tw.pcb)
    c = next(f for f in b.fp_list if f.ref == "C3")
    # walled in by silk on every side: there is no clear spot for its name
    grid = [{"op": "text", "text": "HHHHHHHHHH", "x": c.x, "y": c.y - 5 + k * 0.9, "layer": "F.SilkS", "size": 1.0} for k in range(12)]
    assert client.apply(tw, grid, live=False).get("ok")

    async def go():
        app = App()
        T = {t.name: t.handler for t in agent_tools.tool_list(app.rt(pid), app)}
        t = (await T["silk"]({"refs": ["C3"]}))["content"][0]["text"]
        assert "no clear spot: C3" in t, t
        t = (await T["silk"]({"refs": ["C3"], "hide": True}))["content"][0]["text"]
        assert "1 hidden: C3" in t, t
        name = lambda: next(x for x in Board.load(tw.pcb).footprints["C3"].texts if x.kind == "reference")
        assert name().hidden
        await T["silk"]({"refs": ["C3"], "show": ["C3"]})
        assert not name().hidden
        # a cut round a ground pad's pour leaves an island: the stitch op joins it
        out = t = (await T["copper"]({"ops": [{"op": "stitch"}]}))["content"][0]["text"]
        assert t.startswith("GND: ") and ("no loose island left" in t or "still loose" in t), t
        t = (await T["copper"]({"ops": [{"op": "stitch", "net": "NOPE"}]}))["content"][0]["text"]
        assert "no net NOPE" in t, t
        assert ("no loose island left" in out) == (not stitch.stray(Board.load(tw.pcb), "GND")), out
    asyncio.run(go())
    small = next(f for f in Board.load(tw.pcb).fp_list if f.ref == "R1")
    assert silk.SMALL <= 1.0 and small
    b = Board.load(tw.pcb)
    least = json.load(open(tw.pro))["board"]["design_settings"]["rules"].get("min_text_height") or 0
    assert silk.smallest(b) == max(silk.SMALL, least), (silk.smallest(b), least)             # never under what DRC asks for
