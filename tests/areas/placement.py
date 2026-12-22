"""Placement and the floorplan: the solver, its rules and reasons, suggested layouts, pin plans."""
from kit import *


@test(needs=("kicad", "kpy"))
def suggested_placement_on_the_board():
    """Suggest placement: the notes and the picked parts go to Claude; its place tool in propose mode moves nothing
    and refuses locked or missing parts; the user takes some of the moves (their edit, one undo step), the rest
    waits, or is set aside."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import agent_tools, boardedit
    from tw.board import Board
    pid = ProjectStore().import_copy(FIXTURE, "Placement demo").id

    async def go():
        webapp = make_app()
        app = webapp["app"]
        rt = app.rt(pid)
        sent = {}

        async def fake_send(text, sid=None, attachments=None, title=None, images=None, hidden=None, by=None):
            sent.update(text=text, hidden=hidden)
            return "sid-1"
        a = app.agent(pid)
        a.send = fake_send
        async with TestClient(TestServer(webapp)) as c:
            base = f"/api/projects/{pid}/board"
            r = await c.post(f"{base}/edit", json={"ops": [{"op": "lock", "refs": ["R1"], "locked": True}], "label": "Lock R1"})
            assert r.status == 200, await r.text()
            r = await c.post(f"{base}/suggest", json={"notes": ["C3 and C4 right at U2"], "refs": ["C3", "C4"]})
            assert r.status == 200 and "these parts: C3, C4" in sent["hidden"] and "Locked, leave them: R1" in sent["hidden"], sent
            assert "1. C3 and C4 right at U2" in sent["hidden"] and sent["text"].startswith("Suggest placement for C3, C4"), sent
            b0 = Board.load(rt.p.tw.pcb)
            T = {t.name: t.handler for t in agent_tools.tool_list(rt, app)}
            out = await T["place"]({"propose": True, "moves": [{"ref": "R1", "x": 1, "y": 1}]})
            assert out.get("is_error") and "locked" in out["content"][0]["text"], out
            c3, c4 = b0.footprints["C3"], b0.footprints["C4"]
            out = await T["place"]({"propose": True, "moves": [{"ref": "C3", "x": c3.x + 1, "y": c3.y, "why": "next to U2 pin 8"},
                                                                 {"ref": "C4", "x": c4.x, "y": c4.y + 1, "rot": 90, "why": "shorter GND return"}],
                                    "replies": [{"note": 1, "text": "Both within 1 mm of the pins.", "outcome": "followed"}], "summary": "Tighter decoupling."})
            assert not out.get("is_error") and "suggested 2 moves" in out["content"][0]["text"], out
            b1 = Board.load(rt.p.tw.pcb)
            assert abs(b1.footprints["C3"].x - c3.x) < 1e-6, "a suggestion moved a part by itself"
            r = await c.get(f"{base}/proposal")
            pr = (await r.json())["proposal"]
            assert [m["ref"] for m in pr["moves"]] == ["C3", "C4"] and pr["replies"][0]["outcome"] == "followed", pr
            r = await c.post(f"{base}/proposal", json={"action": "take", "refs": ["C3"]})
            d = await r.json()
            assert r.status == 200 and [m["ref"] for m in d["proposal"]["moves"]] == ["C4"], d
            assert d["history"]["undo_label"] == "Take the suggested placement (1 part)", d["history"]
            assert abs(Board.load(rt.p.tw.pcb).footprints["C3"].x - (c3.x + 1)) < 1e-6
            assert "C3" in boardedit.handmade(rt.p)["footprints"]
            r = await c.post(f"{base}/proposal", json={"action": "dismiss"})
            assert (await r.json())["proposal"] is None and boardedit.proposal(rt.p) is None
        rt.stop()
    asyncio.run(go())


@test
def floorplan_edits_from_the_side_panel_hold():
    """The side panel's edits (add, remove, size, name) are saved, said to Claude in words, and still there when Claude
    sends its plan again: what was added stays on it, what was removed stays off, sizes and names stay the user's."""
    from tracewright import canvas
    p = fixture_copy("floorplan-panel")
    plan = {"board": {"w": 50, "h": 35, "radius": 1}, "holes": [{"id": "H1", "x": 4, "y": 4, "d": 3.2}, {"id": "H2", "x": 46, "y": 4, "d": 3.2}],
            "items": [{"id": "usb", "ref": "J1", "label": "USB-C", "edge": "left", "at": 17.5, "w": 9.6, "h": 6.3},
                      {"id": "mcu", "label": "MCU", "kind": "mcu", "x": 30, "y": 20, "w": 12, "h": 10},
                      {"id": "power", "label": "Power", "kind": "power", "x": 14, "y": 27, "w": 10, "h": 8}], "keepouts": []}
    canvas.update(p.root, "floorplan", plan)
    find = lambda cv, i: next((o for k in ("items", "holes", "keepouts") for o in cv["floorplan"][k] if o["id"] == i), None)
    said = []
    for kind, iid in (("connector", "conn1"), ("block", "block1"), ("hole", "H3"), ("keepout", "K1")):
        cv, line = canvas.move(p.root, {"add": {"kind": kind}})
        assert find(cv, iid)["added"] and iid in line, (kind, line)
        said.append(line)
    cv, line = canvas.move(p.root, {"id": "mcu", "w": 14, "h": 11})
    assert (find(cv, "mcu")["w"], find(cv, "mcu")["h"]) == (14, 11) and "14 x 11 mm" in line, line
    cv, line = canvas.move(p.root, {"id": "conn1", "label": "Battery"})
    assert find(cv, "conn1")["label"] == "Battery" and "Battery" in line, line
    cv, line = canvas.move(p.root, {"id": "H1", "d": 2.2})
    assert find(cv, "H1")["d"] == 2.2 and "2.2 mm across" in line, line
    cv, line = canvas.move(p.root, {"remove": "power"})
    assert find(cv, "power") is None and "removed Power" in line, line
    canvas.move(p.root, {"remove": "K1"})                                            # added, then removed: nothing to remember
    cv = canvas.update(p.root, "floorplan", plan)                                     # Claude's plan, unchanged
    fp = cv["floorplan"]
    assert {i["id"] for i in fp["items"]} == {"usb", "mcu", "conn1", "block1"} and not fp["keepouts"], fp
    assert fp["gone"] == ["power"] and find(cv, "conn1")["label"] == "Battery", fp
    assert (find(cv, "mcu")["w"], find(cv, "mcu")["h"], find(cv, "H1")["d"]) == (14, 11, 2.2) and find(cv, "H3"), fp
    for bad in ({"add": {"kind": "banana"}}, {"remove": "nothing"}, {"id": "nothing", "w": 3}):
        try:
            canvas.move(p.root, bad)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass


@test(needs=("kicad",))
def floorplan_from_the_start_to_the_board():
    """The guided start's floorplan: validated and kept on the board; what the user drags keeps its place when
    Claude sends the plan again (and Claude hears of the move); in board coordinates for ./tw floorplan; as board
    operations (the outline only when the board has none, the areas as one group that the next plan replaces,
    the connectors and holes that are on the board moved); and placement.floorplan holds the board to it."""
    from tracewright import canvas
    from tw import floorplan
    from tw.board import Board
    from tw.checks import runner
    from tw.pcb import client
    p = fixture_copy("floorplan-demo")
    plan = {"board": {"w": 50, "h": 35, "radius": 1},
            "holes": [{"ref": "H1", "x": 3.5, "y": 3.5}, {"ref": "H2", "x": 46.5, "y": 3.5}, {"ref": "H3", "x": 3.5, "y": 31.5},
                      {"ref": "H4", "x": 46.5, "y": 31.5}, {"id": "stray", "x": 900, "y": -5}],
            "items": [{"id": "usb", "ref": "J1", "label": "USB-C", "edge": "left", "at": 17.5, "w": 9.6, "h": 6.3},
                      {"id": "qwiic", "ref": "J2", "label": "Qwiic", "edge": "right", "at": 17.5, "w": 6.8, "h": 5.6},
                      {"id": "mcu", "label": "MCU", "kind": "mcu", "x": 30, "y": 16, "w": 12, "h": 10},
                      {"id": "power", "label": "Power", "kind": "power", "x": 14, "y": 26, "w": 14, "h": 10},
                      {"id": "bad", "label": "Nowhere", "kind": "banana", "x": "far"}],
            "keepouts": [{"label": "logo", "x": 40, "y": 30, "w": 8, "h": 4}]}
    cv = canvas.update(p.root, "floorplan", plan)
    fp = cv["floorplan"]
    stray = next(h for h in fp["holes"] if h["id"] == "stray")
    assert 0 < stray["x"] <= 50 and 0 < stray["y"] <= 35, stray                    # kept on the board
    bad = next(i for i in fp["items"] if i["id"] == "bad")
    from tracewright import fpsolve
    assert bad["kind"] == "other" and 0 < bad["x"] < 50, bad                         # on the board, clear of the MCU
    assert not fpsolve._hit(fpsolve.block_rect(bad), fpsolve.block_rect(next(i for i in fp["items"] if i["id"] == "mcu"))), bad
    # the user drags the Qwiic connector to the top edge and the MCU over; Claude then sends its plan again
    cv, line = canvas.move(p.root, {"id": "qwiic", "edge": "top", "at": 30})
    assert "J2 on the top edge, 30 mm along it" in line, line
    cv, line = canvas.move(p.root, {"id": "mcu", "x": 33, "y": 14})
    assert "moved MCU to x 33, y 14" in line, line
    cv = canvas.update(p.root, "floorplan", plan)                               # Claude's unchanged plan
    q = next(i for i in cv["floorplan"]["items"] if i["id"] == "qwiic")
    m = next(i for i in cv["floorplan"]["items"] if i["id"] == "mcu")
    assert (q["edge"], q["at"], q["moved"]) == ("top", 30, True) and (m["x"], m["y"]) == (33, 14), (q, m)
    try:
        canvas.move(p.root, {"id": "nothing"})
        raise AssertionError("moved something that is not there")
    except ValueError:
        pass
    # in board coordinates (the demo's outline corner is 100, 100)
    b = Board.load(p.pcb)
    fp = floorplan.load(p)
    pl = floorplan.placed(fp, floorplan.origin_for(b))
    j1 = next(c for c in pl["connectors"] if c["ref"] == "J1")
    assert (j1["x"], j1["y"], j1["edge"]) == (103.15, 117.5, "left"), j1
    text = "\n".join(floorplan.describe(fp, floorplan.origin_for(b)))
    assert "outline rect [100, 100, 150, 135]" in text and "Connector J2 Qwiic: on the top edge" in text and "(the user put it here)" in text, text
    # the check: J1 is on its edge; J2 is planned on the top edge but sits on the right
    res = runner.run_all(p, only=["placement.floorplan"], offline=True, write=False)
    c = res["checks"][0]
    msgs = [f["message"] for f in c["findings"]]
    assert c["status"] == "warn" and msgs == ["J2 (Qwiic) was planned on the top edge; it is on the right edge"], (c["status"], msgs)
    assert "6 connectors and holes against the floorplan" in c.get("scope", ""), c.get("scope")
    # on the board: the board has an outline, so only the areas and the moves
    ops = floorplan.ops(fp, b)
    kinds = [o["op"] for o in ops]
    assert "outline" not in kinds and kinds.count("floorplan") == 1 and {o["ref"] for o in ops if o["op"] == "move"} == {"J1", "J2", "H1", "H2", "H3", "H4"}, ops
    res = client.apply(p, ops, live=False)
    assert res["ok"], res
    res = client.apply(p, floorplan.ops(floorplan.load(p), Board.load(p.pcb)), live=False)   # again: replaced, not doubled
    assert res["ok"], res
    text = open(p.pcb).read()
    assert text.count('(group "Floorplan"') == 1, text.count('(group "Floorplan"')
    assert "MCU" in text and "keep out: logo" in text
    b2 = Board.load(p.pcb)
    j2 = next(f for f in b2.fp_list if f.ref == "J2")
    assert abs(j2.x - 130) < 0.01 and abs(j2.y - 102.8) < 0.01, (j2.x, j2.y)
    res = runner.run_all(p, only=["placement.floorplan"], offline=True, write=False)
    assert res["checks"][0]["status"] == "pass", res["checks"][0]
    # no floorplan: not applicable (not a pass)
    os.remove(os.path.join(p.root, ".tracewright", "canvas.json"))
    c = runner.run_all(p, only=["placement.floorplan"], offline=True, write=False)["checks"][0]
    assert c.get("na") and c["status"] != "pass", c


@test(needs=("kicad", "kpy"))
def placement_with_reasons_constraints_and_score():
    """Placement with intent: each move carries its reason (shown when the part is picked), the stage it belongs to,
    and constraints to keep; a move that breaks one is reported; the score's parts are measured on the board; the user
    sets and drops constraints in the app; with the stop setting on, a finished stage stops Claude for the user's OK."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import agent_tools, partinfo
    from tw import placeplan
    pid = ProjectStore().import_copy(FIXTURE, "Placement demo").id

    async def go():
        webapp = make_app()
        app = webapp["app"]
        async with TestClient(TestServer(webapp)) as c:
            rt = app.rt(pid)
            T = {t.name: t.handler for t in agent_tools.tool_list(rt, app)}
            b = rt.board()
            u2 = b.footprints["U2"]
            pin8 = next(p_ for p_ in u2.pads if str(p_.num) == "8")
            out = (await T["place"]({"moves": [{"ref": "C4", "x": pin8.x + 2.2, "y": pin8.y, "why": "beside U2 pin 8 (VCC), GND via next to it"}],
                                     "stage": "support", "constraints": [{"kind": "near", "ref": "C4", "to": "U2.8", "max_mm": 3}]}))["content"][0]["text"]
            assert "placed 1 parts" in out and "Breaks" not in out, out
            plan = placeplan.load(rt.p.tw)
            assert plan["parts"]["C4"]["why"].startswith("beside U2 pin 8") and plan["parts"]["C4"]["stage"] == "support", plan
            out = (await T["place"]({"moves": [{"ref": "C4", "x": pin8.x + 15, "y": pin8.y + 10}]}))["content"][0]["text"]
            assert "Breaks a constraint" in out and "C4 within 3 mm of U2.8" in out, out
            out = (await T["place"]({"moves": [{"ref": "C4", "x": pin8.x + 2.2, "y": pin8.y, "why": "back beside U2 pin 8"}], "stage": "support", "done": True}))["content"][0]["text"]
            assert "stop here" not in out, out
            app.settings.update({"placement_stop_stages": True})
            out = (await T["place"]({"moves": [{"ref": "R4", "x": b.footprints["R4"].x, "y": b.footprints["R4"].y, "why": "pull-up beside U2"}],
                                     "stage": "rest", "done": True}))["content"][0]["text"]
            assert "stop here" in out and "wait for their OK" in out, out
            app.settings.update({"placement_stop_stages": False})
            js = await (await c.get(f"/api/projects/{pid}/placement")).json()
            ids = {p_["id"] for p_ in js["score"]["parts"]}
            assert {"length", "crossings", "decoupling", "edge", "constraints"} <= ids and 0 <= js["score"]["total"] <= 100, js["score"]
            assert [s_["id"] for s_ in js["stages"] if s_["done"]] == ["support", "rest"], js["stages"]
            assert js["constraints"][0]["ok"] is True, js["constraints"]
            r = await c.post(f"/api/projects/{pid}/placement", json={"action": "add", "constraint": {"kind": "edge", "ref": "J1"}})
            k = await r.json()
            assert r.status == 200 and k["by"] == "user" and any("keep it: J1 at the board edge" in u for u in rt.user_changes), (k, rt.user_changes)
            assert (await c.post(f"/api/projects/{pid}/placement", json={"action": "add", "constraint": {"kind": "nope"}})).status == 400
            assert (await c.post(f"/api/projects/{pid}/placement", json={"action": "remove", "id": k["id"]})).status == 200
            info = partinfo.part_info(rt.p, rt.board(), "C4")
            assert info["placed_why"] == "back beside U2 pin 8", info["placed_why"]
            board_q = (await T["board"]({"what": "placement"}))["content"][0]["text"]
            assert board_q.startswith("placement score") and "constraint KEPT" in board_q and "stage support: done" in board_q, board_q
            rt.stop()
    asyncio.run(go())


@test()
def floorplan_solver_keeps_what_was_drawn():
    """A sketch's floorplan comes back as drawn when nothing clashes: a module drawn over its antenna keep-out stays
    over it (and that is said), blocks 0.5 mm apart are left alone, an L-shaped slot's corner keeps its sensor; only a
    block that really overlaps another moves, as little as it can, and the reply says which, how far and why."""
    from tracewright import fpsolve
    fp = {"board": {"w": 40, "h": 30, "radius": 1}, "holes": [{"id": "H1", "x": 3.5, "y": 3.5, "d": 2.2}, {"id": "H2", "x": 3.5, "y": 26.5, "d": 2.2}],
          "items": [{"id": "J1", "label": "USB-C", "ref": "J1", "kind": "connector", "edge": "left", "at": 15, "w": 9, "h": 7.4},
                    {"id": "esd", "label": "ESD + CC", "ref": "U2", "x": 11.5, "y": 15, "w": 4, "h": 7},
                    {"id": "ldo", "label": "3.3 V LDO", "ref": "U1", "x": 15, "y": 6, "w": 9, "h": 8},
                    {"id": "mcu", "label": "ESP32-C3-MINI-1", "ref": "U3", "x": 31.2, "y": 7.6, "w": 16.6, "h": 13.2},
                    {"id": "btn", "label": "RESET  BOOT", "ref": "SW1/SW2", "x": 15, "y": 25, "w": 13, "h": 6},
                    {"id": "led", "label": "WS2812B", "ref": "D1", "x": 25, "y": 25, "w": 6, "h": 6},
                    {"id": "bme", "label": "BME280", "ref": "U4", "x": 35.5, "y": 25.5, "w": 6, "h": 6}],
          "keepouts": [{"id": "K1", "label": "Antenna keep-out (no copper)", "x": 37, "y": 7.6, "w": 6, "h": 15.2},
                       {"id": "K2", "label": "Routed slot", "x": 32, "y": 19.5, "w": 12, "h": 1.2},
                       {"id": "K3", "label": "Routed slot", "x": 29.6, "y": 24.4, "w": 1.2, "h": 8}]}
    out, rep = fpsolve.solve(fp)
    pos = {it["id"]: (it.get("x"), it.get("y"), int(it.get("rot") or 0)) for it in out["items"] if not it.get("edge")}
    want = {it["id"]: (it.get("x"), it.get("y"), 0) for it in fp["items"] if not it.get("edge")}
    assert pos == want, (pos, rep["lines"])
    assert any("sits over the antenna keep-out, as drawn" in l for l in rep["lines"]) and not rep["moved"], rep["lines"]
    fp["items"][5]["x"] = 21                             # the LED now on top of the buttons: it alone moves, a little
    out, rep = fpsolve.solve(fp)
    pos = {it["id"]: (it.get("x"), it.get("y")) for it in out["items"] if not it.get("edge")}
    assert rep["moved"] == ["led"] and pos["bme"] == (35.5, 25.5) and pos["btn"] == (15, 25), (rep["moved"], pos)
    led = next(it for it in out["items"] if it["id"] == "led")
    assert ((led["x"] - 21) ** 2 + (led["y"] - 25) ** 2) ** 0.5 < 8, led
    assert rep["lines"][0].startswith("The floorplan solver moved D1 WS2812B") and "RESET" in rep["lines"][0], rep["lines"]


@test()
def floorplan_comes_out_solved():
    """A floorplan is solved as it is saved: a 2x20 header written across a 40 mm board lies along its edge, connectors on
    one edge never overlap, blocks sit inside the board clear of the holes, the connectors and each other (a bottom-side
    connector may sit under a top-side block), as near as they can to where they were asked for; what the user placed
    stays; what cannot fit is named with what would make it fit. A connector turns in place; Solve and its Undo."""
    from tracewright import canvas, fpsolve
    root = os.path.join(TMP, "fp-solve")
    os.makedirs(os.path.join(root, ".tracewright"))
    fp = {"board": {"w": 40, "h": 65},
          "holes": [{"id": f"H{i}", "x": x, "y": y, "d": 2.7} for i, (x, y) in enumerate([(3, 3), (37, 3), (3, 62), (37, 62)])],
          "items": [{"id": "usbc", "label": "USB-C", "ref": "J1", "edge": "top", "at": 20, "w": 8.94, "h": 7.35},
                    {"id": "swd", "label": "SWD JST-SH", "ref": "J2", "edge": "top", "at": 16, "w": 5.8, "h": 4.3},
                    {"id": "hdrL", "label": "GPIO 2x20 left", "ref": "J5", "edge": "left", "at": 33, "w": 5.08, "h": 50.8},
                    {"id": "hdrR", "label": "GPIO 2x20 right", "ref": "J6", "edge": "right", "at": 33, "w": 5.08, "h": 50.8},
                    {"id": "mcu", "label": "RT1176 BGA-289", "x": 20, "y": 24, "w": 16, "h": 16},
                    {"id": "phy", "label": "Ethernet PHY", "x": 20, "y": 30, "w": 14, "h": 9},
                    {"id": "mezz", "label": "DF40 80p (bottom side)", "x": 20, "y": 24, "w": 3.6, "h": 19.6}]}
    canvas.update(root, "floorplan", fp)
    got = canvas.load(root)["floorplan"]
    by = {o["id"]: o for o in got["items"]}
    W, H = 40, 65
    assert by["hdrL"]["rot"] == 90 and by["hdrR"]["rot"] == 90, (by["hdrL"], by["hdrR"])
    rects = {i: fpsolve.conn_rect(o, W, H) if o.get("edge") else fpsolve.block_rect(o) for i, o in by.items()}
    for i, r in rects.items():
        assert r[0] >= -1e-6 and r[1] >= -1e-6 and r[2] <= W + 1e-6 and r[3] <= H + 1e-6, (i, r)
    tops = [i for i in by if fpsolve.side(by[i]) == "top"]
    for a in tops:
        for b in tops:
            if a < b:
                assert not fpsolve._hit(rects[a], rects[b]), (a, b, rects[a], rects[b])
    assert fpsolve._hit(rects["mezz"], rects["mcu"]), "a bottom-side connector may sit under the MCU"
    assert not fpsolve._hit(rects["usbc"], rects["swd"], fpsolve.CONN_GAP - 0.01)
    assert any("J5 GPIO 2x20 left turned to lie along the left edge" in l for l in got["solved"]["lines"]), got["solved"]
    # what cannot fit, and what would: a 60 mm header on a 40 x 40 board
    small, rep = fpsolve.solve({"board": {"w": 40, "h": 40}, "holes": [], "keepouts": [],
                                "items": [{"id": "long", "label": "2x30 header", "edge": "top", "at": 20, "w": 76.2, "h": 5.08}]})
    assert rep["unfit"] == ["long"] and any("make that side at least 79 mm" in l for l in rep["lines"]), rep
    # the user's own placement stays, even when it overlaps
    fp2 = json.loads(json.dumps(got))
    mcu = next(o for o in fp2["items"] if o["id"] == "mcu")
    mcu.update(moved=True, x=10, y=50)
    out, rep = fpsolve.solve(fp2)
    m2 = next(o for o in out["items"] if o["id"] == "mcu")
    assert (m2["x"], m2["y"]) == (10, 50) and any("placed by you" in l for l in rep["lines"]), (m2, rep)
    # a connector turns in place; Solve and its Undo
    cv, line = canvas.move(root, {"id": "usbc", "rot": 90})
    u = next(o for o in cv["floorplan"]["items"] if o["id"] == "usbc")
    assert u["rot"] == 90 and u["moved"] and "turned J1" in line and "solved" not in cv["floorplan"], (u, line)
    before = json.loads(json.dumps(cv["floorplan"]))
    cv, rep = canvas.solve_saved(root)
    assert "solved" in cv["floorplan"]
    cv = canvas.restore_floorplan(root, before)
    assert next(o for o in cv["floorplan"]["items"] if o["id"] == "usbc")["rot"] == 90


@test()
def floorplan_turns_locks_and_keepouts():
    """The floorplan's quarter turns, locks and keep-outs: a turned block's area turns (and a one-part block's part
    is placed turned), a lock keeps the user's item when Claude sends the plan again, keep-outs move like blocks."""
    from tracewright import canvas
    from tw import floorplan as twfp
    root = os.path.join(TMP, "fp-turns")
    os.makedirs(os.path.join(root, ".tracewright"))
    fp = {"board": {"w": 50, "h": 35}, "holes": [{"id": "H1", "x": 3.5, "y": 3.5, "d": 3.2}],
          "items": [{"id": "mcu", "ref": "U2", "label": "MCU", "x": 30, "y": 16, "w": 12, "h": 6},
                    {"id": "usb", "ref": "J1", "label": "USB-C", "edge": "left", "at": 17.5, "w": 9, "h": 6}],
          "keepouts": [{"label": "logo", "x": 40, "y": 29, "w": 8, "h": 5}]}
    canvas.update(root, "floorplan", fp)
    cv, line = canvas.move(root, {"id": "mcu", "x": 30, "y": 16, "rot": 90})
    m = cv["floorplan"]["items"][0]
    assert m["rot"] == 90 and m["moved"] and "turned 90" in line, (m, line)
    cv, line = canvas.move(root, {"id": "mcu", "locked": True})
    assert cv["floorplan"]["items"][0]["locked"] and "locked" in line and cv["floorplan"]["items"][0]["x"] == 30, line
    cv, line = canvas.move(root, {"id": "K1", "x": 36, "y": 27})
    assert cv["floorplan"]["keepouts"][0]["x"] == 36 and cv["floorplan"]["keepouts"][0]["moved"], cv["floorplan"]["keepouts"]
    # Claude sends the plan again: the locked, turned block stays as the user left it
    again = json.loads(json.dumps(fp))
    again["items"][0].update(x=10, y=10, rot=0)
    cv = canvas.update(root, "floorplan", again)
    m = cv["floorplan"]["items"][0]
    assert (m["x"], m["y"], m["rot"], m["locked"]) == (30, 16, 90, True), m
    pl = twfp.placed(cv["floorplan"])
    blk = pl["blocks"][0]
    w, hh = blk["rect"][2] - blk["rect"][0], blk["rect"][3] - blk["rect"][1]
    assert abs(w - 6) < 1e-6 and abs(hh - 12) < 1e-6 and blk["rot"] == 90, blk          # 12 x 6 turned: 6 wide, 12 tall
    assert any("turned 90°" in l and "locked" in l for l in twfp.describe(cv["floorplan"])), twfp.describe(cv["floorplan"])

    class B:                                       # a board holding U2 and J1
        outline = [[(100, 100), (150, 100), (150, 135), (100, 135)]]
        fp_list = [type("F", (), {"ref": "U2"})(), type("F", (), {"ref": "J1"})()]
    ops = twfp.ops(cv["floorplan"], board=B())
    mv = next(o for o in ops if o.get("op") == "move" and o["ref"] == "U2")
    assert mv["rot"] == 90 and abs(mv["x"] - 130) < 1e-6 and abs(mv["y"] - 116) < 1e-6, mv


@test()
def a_suggested_floorplan_layout_with_notes():
    """Let Claude suggest a layout: the user's notes go to Claude with the locked items named; its suggestion is
    stored as ghosts (moves with why, a reply to each note), never moving what is locked or what is not there; the
    user takes some of it (those become theirs, moved), the rest stays to take later, or is set aside."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import canvas, agent_tools
    pid = ProjectStore().import_copy(FIXTURE, "Suggest demo").id

    async def go():
        webapp = make_app()
        app = webapp["app"]
        rt = app.rt(pid)
        root = rt.p.root
        canvas.update(root, "floorplan", {"board": {"w": 50, "h": 35}, "holes": [{"id": "H1", "ref": "H1", "x": 3.5, "y": 3.5, "d": 3.2}],
                                          "items": [{"id": "usb", "ref": "J1", "label": "USB-C", "kind": "connector", "edge": "left", "at": 17.5, "w": 9, "h": 7},
                                                    {"id": "mcu", "label": "MCU", "kind": "mcu", "x": 30, "y": 16, "w": 12, "h": 10},
                                                    {"id": "pwr", "label": "Power", "kind": "power", "x": 14, "y": 26, "w": 12, "h": 8}]})
        canvas.move(root, {"id": "pwr", "locked": True})
        sent = {}

        async def fake_send(text, sid=None, attachments=None, title=None, images=None, hidden=None, by=None):
            sent.update(text=text, hidden=hidden)
            return "sid-1"
        a = app.agent(pid)
        a.send = fake_send
        async with TestClient(TestServer(webapp)) as c:
            base = f"/api/projects/{pid}/canvas/floorplan"
            r = await c.post(f"{base}/suggest", json={"notes": ["USB-C stays on the left", "MCU near the top"]})
            assert r.status == 200, await r.text()
            assert "Locked, leave them: Power" in sent["hidden"] and "1. USB-C stays on the left" in sent["hidden"], sent
            assert sent["text"].startswith("Suggest a layout: USB-C stays on the left"), sent["text"]
            T = {t.name: t.handler for t in agent_tools.tool_list(rt, app)}
            out = await T["canvas"]({"section": "proposal", "data": {"moves": [{"id": "pwr", "x": 40, "y": 28, "why": "nearer the USB"}]}})
            assert out.get("is_error") and "locked by the user" in out["content"][0]["text"], out
            out = await T["canvas"]({"section": "proposal", "data": {"moves": [{"id": "nope", "x": 1, "y": 1}]}})
            assert out.get("is_error") and "not on the floorplan" in out["content"][0]["text"], out
            out = await T["canvas"]({"section": "proposal", "data": {
                "moves": [{"id": "mcu", "x": 30, "y": 9, "why": "near the top, as asked"}, {"id": "usb", "edge": "left", "at": 12, "why": "lines up with the MCU"},
                          {"id": "H1", "x": 4, "y": 4, "why": "clear of the USB shell"}],
                "replies": [{"note": 2, "text": "Moved it up 7 mm.", "outcome": "followed"}], "summary": "Shorter USB and sensor runs."}})
            assert not out.get("is_error") and "reply to note 1 too" in out["content"][0]["text"], out
            cv = canvas.load(root)
            assert [m["id"] for m in cv["proposal"]["moves"]] == ["mcu", "usb", "H1"] and cv["proposal"]["replies"][0]["outcome"] == "followed"
            assert cv["floorplan"]["items"][1]["y"] == 16, "the suggestion moved the floorplan by itself"
            r = await c.post(f"{base}/proposal", json={"action": "accept", "ids": ["mcu", "H1"]})
            d = await r.json()
            assert r.status == 200 and [m["id"] for m in d["proposal"]["moves"]] == ["usb"], d
            mcu = next(i for i in d["floorplan"]["items"] if i["id"] == "mcu")
            assert mcu["y"] == 9 and mcu["moved"], mcu
            assert any("accepted your suggestion for MCU, H1" in u for u in rt.user_changes), rt.user_changes
            r = await c.post(f"{base}/proposal", json={"action": "dismiss"})
            assert r.status == 200 and (await r.json())["proposal"] is None
            assert next(i for i in canvas.load(root)["floorplan"]["items"] if i["id"] == "usb")["at"] == 17.5
        rt.stop()
    asyncio.run(go())


@test(needs=("kicad",))
def pin_plan_redraws_the_schematic():
    """A pin plan (design/pin-plan.json, as tw.pinplan writes it) moves nets between a connector's pins: the generator
    draws each net on its planned pin whatever the script says, KiCad's netlist has them there, the connections are
    as asked, and the connector pinout written from the netlist shows it."""
    import subprocess
    from tw import pinout
    from tw.netlist import Netlist
    root = os.path.join(TMP, "pinplan")
    os.makedirs(os.path.join(root, "design"))
    hw = os.path.join(root, "hardware", "pp")
    json.dump({"name": "PP", "kicad_project": "hardware/pp/pp.kicad_pro"}, open(os.path.join(root, "tracewright.json"), "w"))
    json.dump({"swaps": {"J1": {"1": "3", "3": "1"}}}, open(os.path.join(root, "design", "pin-plan.json"), "w"))
    script = f"""import sys
sys.path.insert(0, {os.path.join(ROOT, "tracewright", "toolkit")!r})
from tw import env
from tw.sch import Design, finish, Part
from tw.sch.auto import Page
from tw.sch.kisch import make_ic
from tw.examples.demo_board import catalog
cat = catalog()
cat["CHIP"] = Part(make_ic("CHIP", [{{"right": [(str(i + 1), f"GPIO_{{i}}", "bidirectional") for i in range(4)],
                                     "left": [("5", "VDD", "power_in"), ("6", "GND", "power_in")], "width": 12.7}}], ref="U", value="CHIP"),
                   "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", "CHIP", "CHIP", "x", "")
cat["HDR4"] = Part(make_ic("HDR4", [{{"left": [(str(i + 1), f"P{{i + 1}}", "passive") for i in range(4)], "width": 7.62}}], ref="J", value="HDR4"),
                   "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical", "HDR4", "HDR4", "x", "")
d = Design("pp", title="Pin plan", company="t")
top = d.root("Board", paper="A4")
pg = Page(d, top, base=1, catalog=cat)
g = pg.group("CHIP")
u = g.part("CHIP", "U", ref="U1")
g.power(u, "5", "+3V3")
g.power(u, "6", "GND")
for i in range(4):
    g.net(u, str(i + 1), f"GPIO_{{i}}")
g = pg.group("HEADER")
j = g.part("HDR4", "J", ref="J1")
for i in range(4):
    g.net(j, str(i + 1), f"GPIO_{{i}}")
pg.layout()
d.write({hw!r})
print(finish(env.project({root!r}))["connections"])
"""
    open(os.path.join(root, "design", "schematic.py"), "w").write(script)
    os.makedirs(hw, exist_ok=True)
    open(os.path.join(hw, "pp.kicad_pro"), "w").write("{}")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tracewright", "toolkit", "tw", "cli.py"), "schematic"], cwd=root,
                       capture_output=True, text=True, timeout=600)
    assert r.returncode == 0 and "Schematic done" in r.stdout, (r.stdout[-600:], r.stderr[-1200:])
    rep = json.load(open(os.path.join(root, "build", "schematic-report.json")))
    assert rep["connections"] == "as asked", rep.get("connections")
    p = env.Project(root)
    nl = Netlist.load(os.path.join(p.build, f"{p.stem}.net"))
    assert nl.net_of("J1", "1") == "GPIO_2" and nl.net_of("J1", "3") == "GPIO_0" and nl.net_of("J1", "2") == "GPIO_1", \
        [nl.net_of("J1", str(k)) for k in range(1, 5)]
    pinout.write(p)
    doc = open(os.path.join(root, "docs", "connectors.md")).read()
    assert "| 1 | GPIO_2 |" in doc and "| 3 | GPIO_0 |" in doc, doc[:400]


@test(needs=("kicad", "kpy"))
def gpio_lines_move_to_the_pins_facing_their_parts():
    """Four LEDs wired to GPIO in the reverse order of where their resistors sit: every line crosses. tw.gpioswap moves
    them to the pins that face their parts (no crossings left), within the plain GPIO pins and nowhere else; the design
    changes after a failed route put that first; applied, the schematic is drawn on the new pins (design/pin-plan.json),
    the board follows and docs/pin-plan.md lists the moves. Three tries that do not route it stop the retries."""
    import subprocess
    from tw import gpioswap, redesign
    from tw.pcb import client
    from tw.board import Board
    root = os.path.join(TMP, "gpioswap")
    os.makedirs(os.path.join(root, "design"))
    hw = os.path.join(root, "hardware", "g")
    os.makedirs(hw)
    json.dump({"name": "G", "kicad_project": "hardware/g/g.kicad_pro"}, open(os.path.join(root, "tracewright.json"), "w"))
    open(os.path.join(hw, "g.kicad_pro"), "w").write("{}")
    script = f"""import sys
sys.path.insert(0, {os.path.join(ROOT, "tracewright", "toolkit")!r})
from tw import env
from tw.sch import Design, finish, Part
from tw.sch.auto import Page
from tw.sch.kisch import make_ic
from tw.examples.demo_board import catalog
cat = catalog()
cat["MCU32"] = Part(make_ic("STM32F030K6T6", [{{"left": [(str(i + 1), f"PA{{i}}", "bidirectional") for i in range(8)],
                                              "right": [("17", "VDD", "power_in"), ("16", "VSS", "power_in")], "width": 12.7}}],
                            ref="U", value="STM32F030K6T6"), "Package_QFP:LQFP-32_7x7mm_P0.8mm", "STM32F030K6T6", "x", "x", "")
d = Design("g", title="GPIO", company="t")
top = d.root("Board", paper="A4")
pg = Page(d, top, base=1, catalog=cat)
g = pg.group("MCU")
u = g.part("MCU32", "U", ref="U1")
g.power(u, "17", "+3V3")
g.power(u, "16", "GND")
for i, n in enumerate("ABCD"):
    g.net(u, str(i + 1), "LED_" + n)
g.nc(u, ["5", "6", "7", "8"])
g2 = pg.group("LIGHTS")
for i, n in enumerate("ABCD"):
    r = g2.part("R1k", "R", ref="R" + str(i + 1))
    g2.net(r, "1", "LED_" + n)
    g2.net(r, "2", "K_" + n)
    led = g2.part("LED_R", "D", ref="D" + str(i + 1))
    g2.net(led, "2", "K_" + n)
    g2.power(led, "1", "GND")
pg.layout()
d.write({hw!r})
finish(env.project({root!r}))
"""
    open(os.path.join(root, "design", "schematic.py"), "w").write(script)
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tracewright", "toolkit", "tw", "cli.py"), "schematic"], cwd=root,
                       capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stderr[-1500:]
    proj = env.Project(root)
    res = client.sync(proj)
    assert res.get("ok", True), res
    ops = [{"op": "move", "ref": "U1", "x": 100, "y": 100, "rot": 0}]
    for i in range(4):                                   # LED_A (pin 1, the top) to the lowest resistor, and so on
        ops.append({"op": "move", "ref": f"R{i + 1}", "x": 85, "y": 106 - 4 * i, "rot": 0})
        ops.append({"op": "move", "ref": f"D{i + 1}", "x": 75, "y": 106 - 4 * i, "rot": 0})
    assert client.apply(proj, ops).get("ok")
    plan = gpioswap.propose(proj, log=lambda m: None)
    assert plan["chips"] and plan["chips"][0]["family"] == "STM32", plan["chips"]
    assert plan["crossings_before"] >= 3 and plan["crossings_after"] == 0, (plan["crossings_before"], plan["crossings_after"])
    assert plan["moves"] and all(m["to_name"].startswith("PA") for m in plan["moves"]), plan["moves"]
    from tw import pinplan
    real, src = pinplan._units, os.path.join(root, "design", "schematic.py")
    pinplan._units = lambda pr: {"U1": {"1": 1, "2": 1, "3": 2, "4": 2, "5": 3, "6": 3, "7": 3, "8": 3}}      # a symbol in units: each net stays in its own
    try:
        split = gpioswap.propose(proj, log=lambda m: None)
    finally:
        pinplan._units = real
    assert {tuple(sorted((m["from"], m["to"]))) for m in split["moves"]} == {("1", "2"), ("3", "4")}, split["moves"]
    good = open(src).read()
    open(src, "w").write("raise RuntimeError('no such pin')\n")            # it cannot be drawn: nothing is left behind
    bad = pinplan.apply(proj, plan, log=lambda m: None)
    open(src, "w").write(good)
    assert not bad["saved"] and "no such pin" in bad["error"] and not os.path.exists(os.path.join(root, "design", "pin-plan.json")), bad
    rd = redesign.changes(proj)
    assert rd["open"] and rd["changes"][0]["id"] == "pins" and rd["changes"][0]["auto"], [c["id"] for c in rd["changes"]]
    out = gpioswap.apply(proj, plan, log=lambda m: None)
    assert not out.get("error") and out.get("board") == "updated", out
    b = Board.load(proj.pcb)
    u = next(f for f in b.fp_list if f.ref == "U1")
    ys = {}
    for p in u.pads:
        for n in "ABCD":
            if p.net and p.net.endswith("LED_" + n):
                ys[n] = p.y
    ry = {n: next(f.y for f in b.fp_list if f.ref == f"R{i + 1}") for i, n in enumerate("ABCD")}
    assert sorted(ys, key=ys.get) == sorted(ry, key=ry.get), (ys, ry)        # the pins now run the way the parts sit
    assert os.path.exists(os.path.join(root, "design", "pin-plan.json"))
    assert "LED_" in open(os.path.join(root, "docs", "pin-plan.md")).read()
    assert gpioswap.propose(proj, log=lambda m: None)["crossings_before"] == 0
    for _ in range(3):                                   # three tries that leave the same nets open: no more retries
        redesign.record(proj, {"failed": {"/X": "", "/Y": "", "/Z": ""}})
    rd = redesign.changes(proj, gpio=False)
    assert rd["stop"] and not any(c["id"] in ("open", "time") for c in rd["changes"]), rd
    os.remove(os.path.join(proj.build, "redesign.json"))      # the same few nets routed again and again: a stop too
    net = rd["open_nets"][0]
    for _ in range(3):
        redesign.record(proj, {"failed": {"/" + net: "(1, 1) (no path even on the fixed copper)"}}, nets=["/" + net])
    rd = redesign.changes(proj, gpio=False)
    assert rd["stop"] and net in rd["lines"][-1], rd["lines"]


@test(needs=("kicad", "kpy"))
def placement_solver_keeps_rules_and_supports_at_pins():
    """The placement solver on the demo: nothing overlapping, nothing off the board, the connectors and locked parts
    where they were, each support part it moved within reach of the pin it serves, and the placement score no lower
    than before."""
    from tw import place, placeplan
    from tw.board import Board
    from tw.pcb import client
    from tw.netlist import Netlist
    import glob
    p = fixture_copy("arrange")
    b0 = Board.load(p.pcb)
    def sc():
        f = glob.glob(os.path.join(p.build, "*.net"))
        nl = Netlist.load(f[0]) if f else None
        return placeplan.score(Board.load(p.pcb), nl, placeplan.load(p))["total"]
    before = sc()
    r = place.arrange(p)
    fixed = {f.ref: (f.x, f.y, f.angle) for f in b0.fp_list if f.locked or place.CONN.match(f.ref)}
    assert not any(m["ref"] in fixed for m in r["moves"]), [m["ref"] for m in r["moves"] if m["ref"] in fixed]
    if r["moves"]:
        assert client.apply(p, [{k: v for k, v in m.items() if k != "why"} for m in r["moves"]], live=False).get("ok")
    b = Board.load(p.pcb)
    from tw.checks.placement import _polys_overlap
    cys = [(f, l) for f in b.fp_list for l in f.courtyard()]
    for i, (f, l) in enumerate(cys):
        for g_, m in cys[i + 1:]:
            if g_ is not f and g_.side == f.side and _polys_overlap(l, m):
                raise AssertionError(f"{f.ref} overlaps {g_.ref}")
    assert all(b.on_board(f) for f in b.fp_list if f.ref in {m["ref"] for m in r["moves"]})
    assert sc() >= before - 2, (before, sc())


@test()
def the_boards_edge_is_kept_on_a_rounded_outline():
    """The solver's ground: a box is on the board when it is clear of the outline (rounded corners too), of a hole and of a
    keep-out, to a tenth of a millimetre of the exact distance."""
    import math, random
    from tw import geom, place
    arc = lambda cx, cy, a0: [(cx + 4 * math.cos(math.radians(a0 + k * 6)), cy + 4 * math.sin(math.radians(a0 + k * 6))) for k in range(16)]
    ol = arc(104, 104, 180) + arc(156, 104, 270) + arc(156, 136, 0) + arc(104, 136, 90)
    hole = [(130 + 3 * math.cos(math.radians(k * 15)), 120 + 3 * math.sin(math.radians(k * 15))) for k in range(24)]
    G = place.Ground(ol, [hole], [(140, 100, 150, 110)])
    edges = [(ol[i], ol[(i + 1) % len(ol)]) for i in range(len(ol))] + [(hole[i], hole[(i + 1) % len(hole)]) for i in range(len(hole))]
    rnd = random.Random(3)
    wrong = 0
    for _ in range(1200):
        x, y, w, h = rnd.uniform(98, 162), rnd.uniform(98, 142), rnd.uniform(0.5, 4), rnd.uniform(0.5, 4)
        b = (x - w / 2, y - h / 2, x + w / 2, y + h / 2)
        pts = [(b[0] + w * i / 12, b[1] + h * j / 12) for i in range(13) for j in range(13)]
        inside = all(geom.inside(q, ol) and not geom.inside(q, hole) for q in pts)
        d = min(geom.seg_point_dist(q, *e) for q in pts[:13] + pts[-13:] + pts[::13] + pts[12::13] for e in edges)
        inkeep = b[0] < 150 and 140 < b[2] and b[1] < 110 and 100 < b[3]
        if abs(d - place.EDGE) < 0.12 or (inkeep and min(150 - b[0], b[2] - 140, 110 - b[1], b[3] - 100) < 0.12):
            continue                                     # too near the line to call
        wrong += G.any(b) != (not inside or d < place.EDGE or inkeep)
    assert wrong == 0, wrong


@test(needs=("kicad", "kpy"))
def the_solver_places_a_board_from_a_heap():
    """Every part that may move starts in a heap beside the demo's board, as a sync leaves them: the solver puts each on the
    board, nothing overlapping, a capacitor at the supply pins, the plan's rules kept and named when they are not; the same
    seed gives the same board; without the compiled core the plain Python still ends with a legal placement."""
    from tw import place, placeplan, native
    from tw.board import Board
    from tw.pcb import client
    from tw.checks.placement import _polys_overlap
    p = fixture_copy("heap")
    b0 = Board.load(p.pcb)
    x1 = max(q[0] for q in b0.outline[0])
    small = [f for f in b0.fp_list if not f.locked and not place.CONN.match(f.ref)]
    where = {f.ref: (f.x, f.y) for f in small}
    assert client.apply(p, [{"op": "move", "ref": f.ref, "x": x1 + 10 + 5 * (i % 8), "y": 100 + 6 * (i // 8), "rot": 0}
                            for i, f in enumerate(small)], live=False).get("ok")
    placeplan.add_constraint(p, {"kind": "near", "ref": "C3", "to": "U2", "max_mm": 4, "why": "test"}, "user")
    placeplan.add_constraint(p, {"kind": "near", "ref": "C4", "to": "H1" if "H1" in b0.footprints else "U2", "max_mm": 0.01, "why": "cannot be"}, "user")

    def legal(moves, n=[0]):
        n[0] += 1
        q = fixture_copy(f"heap{n[0]}")
        shutil.copy(p.pcb, q.pcb)
        assert client.apply(q, [{k: v for k, v in m.items() if k != "why"} for m in moves], live=False).get("ok")
        b = Board.load(q.pcb)
        moved = {m["ref"] for m in moves}
        off = [f.ref for f in b.fp_list if f.ref in moved and not b.on_board(f)]
        cys = [(f, l) for f in b.fp_list for l in f.courtyard()]
        over = [(f.ref, g.ref) for i, (f, l) in enumerate(cys) for g, m in cys[i + 1:] if g is not f and g.side == f.side
                and (f.ref in moved or g.ref in moved) and _polys_overlap(l, m)]
        assert not off and not over, (off, over)
        return b
    t = time.time()
    r = place.arrange(p)
    took = time.time() - t
    assert {m["ref"] for m in r["moves"]} == set(where), set(where) ^ {m["ref"] for m in r["moves"]}
    b = legal(r["moves"])
    if native.load("place.c") is not None:
        assert took < 60, took
        assert r["fresh"] == len(where) and r["figures"]["clash"] < 0.5, r["figures"]
        assert r["moves"] == place.arrange(p)["moves"], "the same seed, another placement"
    c3 = next(e for e in placeplan.evaluate(b, placeplan.load(p)) if e["constraint"]["ref"] == "C3")
    assert c3["ok"], c3
    assert any(x.startswith("C4 within") for x in r["rules"]), r["rules"]
    sc = {x["id"]: x["score"] for x in placeplan.score(b, None, placeplan.load(p))["parts"]}
    assert sc["length"] >= 60, sc
    core, place._lib = place._lib, lambda: None
    try:
        legal(place.arrange(p, iters=4000)["moves"])
    finally:
        place._lib = core
