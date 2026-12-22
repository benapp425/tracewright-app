"""What makes the app's Claude good at the work: measuring the board, the checks after each change, look-ups, the
project's memory, the design review, one list of models, the picture of the board."""
from kit import *


def _demo():
    from tw.board import Board
    p = fixture_copy("harness-" + str(time.time_ns()))
    return p, Board.load(p.pcb)


@test()
def models_are_named_once_and_old_defaults_move_once():
    from tracewright import config, models
    assert models.resolve("opus") == models.OPUS and models.resolve("default") is None and models.resolve("off") is None
    assert models.resolve("claude-opus-4-8") == "claude-opus-4-8"
    ids = [m["id"] for m in models.MODELS]
    assert set(models.ROLES.values()) <= set(ids) and config.DEFAULTS["model"] in ids
    d = {"model": "claude-opus-5-5", "lookup_model": "off"}
    assert models.move(d) and d["model"] == models.OPUS and d["lookup_model"] == "sonnet"
    d["model"] = "claude-opus-5-5"                         # picked again on purpose: left alone from then on
    assert not models.move(d) and d["model"] == "claude-opus-5-5"
    root = os.path.join(ROOT, "tracewright")
    for f in os.listdir(root):
        if f.endswith(".py") and f != "models.py":
            assert not re.search(r"claude-(opus|sonnet|haiku|fable)-\d", open(os.path.join(root, f)).read()), f"{f} names a model itself"


@test()
def find_measures_the_board():
    from tw import find
    p, b = _demo()
    F = find.Finder(b)
    a, c = [f for f in b.fp_list if f.pads and f.ref][:2]
    r = find.answer(b, {"ask": "near", "of": a.ref, "radius": 5})
    assert "within 5 mm of " + a.ref in r, r
    g, back = F.gap(a.ref, c.ref), F.gap(c.ref, a.ref)
    assert g["mm"] >= 0 and abs(g["mm"] - back["mm"]) < 1e-6, (g, back)
    # two pads by hand: rectangles side by side in one part
    fp = next(f for f in b.fp_list if f.ref.startswith("C") and len(f.pads) == 2)
    d = F.gap(f"{fp.ref}.1", f"{fp.ref}.2")
    assert 0 < d["mm"] < d["centres"] and "edge to edge" in find.answer(b, {"ask": "gap", "of": f"{fp.ref}.1", "to": f"{fp.ref}.2"})
    nets = sorted({t.net for t in b.tracks if t.net})
    t0 = time.time()
    F.gap(nets[0], nets[1])
    assert time.time() - t0 < 5
    n, mm = nets[0], sum(t.length() for t in b.tracks if t.net == nets[0])
    assert f"({mm:.1f} mm)" in find.answer(b, {"ask": "copper", "net": n}), find.answer(b, {"ask": "copper", "net": n})[:200]
    for bad, word in (({"ask": "nonsense"}, "near"), ({"ask": "gap", "of": a.ref}, "to"), ({"ask": "near", "of": a.ref, "kinds": ["wires"]}, "wires")):
        try:
            find.answer(b, bad)
            assert False, bad
        except ValueError as e:
            assert word in str(e), e


@test()
def find_offers_via_places_that_keep_clear():
    from tw import find
    p, b = _demo()
    F = find.Finder(b)
    gnd = next(n for n in {pd.net for f in b.fp_list for pd in f.pads if pd.net} if n.endswith("GND"))
    pad = next(f"{f.ref}.{pd.num}" for f in b.fp_list for pd in f.pads if pd.net == gnd and f.ref.startswith("C"))
    spots = F.via_spots(pad, radius=4)
    assert spots
    for away, x, y, room in spots:
        assert room >= 0 and away <= 4.01
        near = F.region([x - 0.5, y - 0.5, x + 0.5, y + 0.5], kinds=["pad", "via"])
        for it in near:
            if it.net != gnd:                              # 0.6 mm via with 0.2 mm around it
                ix, iy = it.at
                assert ((ix - x) ** 2 + (iy - y) ** 2) ** 0.5 > 0.5, (x, y, find.say(it))


@test(needs=("kicad", "kpy"))
def find_says_what_moved_between_two_boards():
    from tw import find
    from tw.pcb import client
    from tw.board import Board
    p, old = _demo()
    u = old.footprints["C4"]
    assert find.answer(old, {"ask": "changes"}, Board.load(p.pcb)) == "no changes"
    r = client.apply(p, [{"op": "move", "ref": "C4", "x": u.x + 1.5, "y": u.y}], live=False)
    assert r["ok"], r
    said = find.answer(Board.load(p.pcb), {"ask": "changes"}, old)
    assert "moved C4 by 1.50 mm" in said, said


@test(needs=("kicad", "kpy"))
def quick_checks_after_a_change_tell_only_the_difference():
    from tracewright.projects import ProjectStore
    from tracewright import autocheck
    from tw.board import Board
    from tw.pcb import client
    pid = ProjectStore().import_copy(FIXTURE, "Quick demo").id
    told = []

    class Hub:
        def emit(self, kind, **k): told.append((kind, k))

    class RT:
        p = ProjectStore().get(pid)
        hub = Hub()

        def mark_self(self, s): pass
    rt = RT()

    def later(s):                                          # files changed within one clock tick still count as changed
        os.utime(rt.p.tw.pcb, (time.time() + s, time.time() + s))

    async def go():
        rt.checks_lock = asyncio.Lock()
        ac = autocheck.AutoCheck(rt)
        assert await ac.after_change() == ""               # the first look only notes where things stand
        assert await ac.after_change() == ""               # nothing changed: nothing said
        later(5)
        await ac.after_change()
        b = Board.load(rt.p.tw.pcb)
        chip = next(f for f in b.fp_list if f.ref.startswith("U"))
        r = client.apply(rt.p.tw, [{"op": "move", "ref": "C4", "x": chip.x, "y": chip.y}], live=False)      # a capacitor on top of a chip
        assert r["ok"], r
        later(20)
        said = await ac.after_change()
        assert "new" in said and "C4" in said, said
        assert ac.last_s < autocheck.BUDGET_S + 3, ac.last_s
        assert [k for k, _ in told].count("checks.quick") >= 1 and told[-1][1]["errors"] + told[-1][1]["warnings"] > 0
        await rt.checks_lock.acquire()                     # a full run is on its way: it will say more
        later(40)
        assert await ac.after_change() == ""
    asyncio.run(go())


@test()
def one_problem_stays_one_while_its_numbers_move():
    from tracewright.autocheck import _sig
    a = {"message": "C5 is 3.2 mm from U1 pin 4", "where": {"ref": "C5"}, "severity": "warning"}
    b = {**a, "message": "C5 is 3.1 mm from U1 pin 4"}
    assert _sig("x", a) == _sig("x", b) and _sig("x", a) != _sig("x", {**a, "where": {"ref": "C6"}}) and _sig("x", a) != _sig("y", a)


@test()
def looked_up_answers_are_kept_and_grow_old():
    from tracewright import research
    from tracewright.projects import ProjectStore
    p = ProjectStore().get(ProjectStore().import_copy(FIXTURE, "Look-up demo").id)
    now = time.time()
    research.keep(p, [{"q": "What is the LCSC code of a 100 nF 0402?", "a": "C1525", "t": now, "cost": 0}])
    assert research.known(p, "what is the LCSC code of a 100 nF 0402")["a"] == "C1525"        # said a little differently
    research.keep(p, [{"q": "What is the LCSC code of a 100 nF 0402?", "a": "C307331", "t": now, "cost": 0}])
    assert len(research.load(p)) == 1 and research.known(p, "What is the LCSC code of a 100 nF 0402?")["a"] == "C307331"
    research.keep(p, [{"q": "Stock of C1525?", "a": "24M", "t": now - 40 * 86400, "cost": 0}])
    assert research.known(p, "Stock of C1525?") is None


@test()
def look_ups_run_side_by_side_and_one_failing_leaves_the_others():
    from tracewright import research, agent_tools
    from tracewright.projects import ProjectStore
    p = ProjectStore().get(ProjectStore().import_copy(FIXTURE, "Side demo").id)
    events, busy, most = [], [0], [0]

    class Hub:
        def emit(self, kind, **k): events.append(k)
    rt = type("RT", (), {"p": p, "hub": Hub()})()
    app = type("App", (), {"log": staticmethod(lambda *a: None), "settings": {}})()

    async def fake(app_, rt_, q, server):
        busy[0] += 1
        most[0] = max(most[0], busy[0])
        await asyncio.sleep(0.05)
        busy[0] -= 1
        if "bad" in q:
            raise RuntimeError("no such page")
        return "answer to " + q, 0.01
    real, real_sub = research._one, agent_tools.subset
    research._one, agent_tools.subset = fake, lambda *a: None
    try:
        rows = asyncio.run(research.ask(app, rt, ["one", "two", "bad one", "three", "four", "five"]))
        assert [r["q"] for r in rows] == ["one", "two", "bad one", "three", "four", "five"] and most[0] == research.AT_ONCE
        assert "no such page" in rows[2]["error"] and all(r["a"] for i, r in enumerate(rows) if i != 2)
        again = asyncio.run(research.ask(app, rt, ["two", "bad one"]))
        assert again[0].get("cached") and not again[1].get("cached")          # a failure is asked again
        assert events[-1]["state"] == "done"
    finally:
        research._one, agent_tools.subset = real, real_sub


@test()
def a_new_conversation_is_told_where_the_project_stands():
    from tracewright import memory
    from tracewright.projects import ProjectStore
    p = ProjectStore().get(ProjectStore().import_copy(FIXTURE, "Memory demo").id)
    docs = os.path.join(p.root, "docs")
    os.makedirs(docs, exist_ok=True)
    open(os.path.join(docs, "requirements.md"), "w").write("# Requirements\n\n## Power\n\n## Size\n- 40 x 30 mm\n")
    open(os.path.join(docs, "decisions.md"), "w").write("# Decisions\n" + "".join(f"\n## {i}. Choice {i}\nBecause of reason {i}. " + "x" * 300 + "\n" for i in range(30)))
    t = memory.brief(p)
    assert "40 x 30 mm" in t and "## Power" not in t                              # a heading with nothing under it says nothing
    assert "Choice 29" in t and "Choice 3\n" not in t and "earlier ones in the file" in t      # the newest, whole
    i = t.index("(earlier ones in the file)\n") + len("(earlier ones in the file)\n")
    assert t[i:].startswith("## "), t[i:i + 60]
    assert len(t) < 12000
    sess = p.state_dir("sessions")
    open(os.path.join(sess, "s1.jsonl"), "w").write(json.dumps({"kind": "assistant", "text": "The board is routed."}) + "\n")
    t = memory.brief(p, [{"sid": "s1", "turns": 3, "title": "Route it", "updated": "2026-12-01"}], sid="s2")
    assert "Route it" in t and "The board is routed." in t
    assert "Route it" not in memory.brief(p, [{"sid": "s1", "turns": 3, "title": "Route it", "updated": "2026-12-01"}], sid="s1")


@test()
def design_review_findings_are_read_kept_and_answered():
    from tracewright import reviewer
    from tracewright.projects import ProjectStore
    p = ProjectStore().get(ProjectStore().import_copy(FIXTURE, "Review kept demo").id)
    assert reviewer.load(p)["findings"] is None and "No design review" in reviewer.as_text(reviewer.load(p))
    d = reviewer.parse_design('Here is what I found.\n{"summary": "Looked at U1.", "checked": ["U1 pins"], "findings": ['
                              '{"severity": "error", "title": "U1 pin 4 is on 5V", "why": "3.6 V at most", "where": "U1.4", "source": "p. 6", "fix": "3V3"},'
                              '{"severity": "awful", "title": "Odd"}, {"title": ""}, "nonsense"]}')
    assert [f["id"] for f in d["findings"]] == ["d1", "d2"] and d["findings"][1]["severity"] == "warning"
    try:
        reviewer.parse_design("I could not finish.")
        assert False
    except ValueError:
        pass
    from tracewright import signoff
    d.update(hash=signoff.design_hash(p), at="2026-12-22T01:00:00")
    reviewer._save(p, d)
    assert not reviewer.load(p)["stale"]
    for bad in (("d9", "fixed", "moved the pin"), ("d1", "ignored", "moved the pin"), ("d1", "fixed", "ok")):
        try:
            reviewer.answer(p, *bad)
            assert False, bad
        except ValueError:
            pass
    assert reviewer.answer(p, "d1", "fixed", "U1 pin 4 now on 3V3")["state"] == "fixed"
    assert "3V3" in reviewer.as_text(reviewer.load(p))
    t = open(p.tw.sch).read()
    open(p.tw.sch, "w").write(t.replace("(uuid", "(uuid ", 1) + "\n(comment)" if False else t.replace("0402", "0603"))
    assert reviewer.load(p)["stale"]


@test()
def checks_older_than_the_design_say_so_everywhere():
    from tracewright import overview, signoff
    from tracewright.projects import ProjectStore
    import datetime
    p = ProjectStore().get(ProjectStore().import_copy(FIXTURE, "Stale demo").id)
    os.makedirs(p.tw.build, exist_ok=True)
    f = os.path.join(p.tw.build, "checks.json")

    def ran(at):
        json.dump({"generated": datetime.datetime.fromtimestamp(at).isoformat(timespec="seconds"), "counts": {"error": 0, "warning": 0, "info": 0}, "checks": []}, open(f, "w"))
    ran(time.time() + 5)
    assert p.checks_summary()["stale"] is False
    os.utime(p.tw.pcb)                                     # the board saved just now
    ran(time.time() - 3600)
    assert p.checks_summary()["stale"] is True             # (the summary itself is kept; whether it is out of date is not)
    steps = overview.next_steps(p, None, None, p.checks_summary(), "jlc")
    assert steps[0]["title"] == "Run the checks again" and not [s for s in steps if "Sign" in s["title"]], steps
    assert any(x["action"] == "run" for x in signoff.status(p)["todo"])


@test()
def the_boards_picture_is_quick_and_looks_like_the_board():
    from tw import portrait
    p, b = _demo()
    t0 = time.time()
    im = portrait.portrait(b, 1000)
    assert time.time() - t0 < 3 and im.mode == "RGBA" and im.width == 1000
    assert im.getpixel((2, 2))[3] == 0                     # the ground is clear, so it sits on any page
    greens = sum(1 for r, g, bl, al in im.resize((100, max(1, 100 * im.height // 1000))).getdata() if al > 200 and g > r and g > bl)
    assert greens > 1000, greens


@test()
def descriptions_and_checkpoint_names_end_at_a_word():
    from tracewright.projects import one_line, _tidy
    from tracewright.agent import _label
    t = "A flight computer for a rocket. It logs at 1 kHz and drives four pyro channels with continuity sensing. " + "More words follow here " * 12
    assert one_line(t) == "A flight computer for a rocket. It logs at 1 kHz and drives four pyro channels with continuity sensing."
    assert one_line("short") == "short"
    cut = one_line("word " * 100)
    assert cut.endswith("word…") and len(cut) <= 221
    assert _tidy(t[:160]) and not _tidy(t[:160]).endswith("wor")
    n = _label("The usage limit has reset. Carry on with the design from where it stopped, and finish the routing", 60)
    assert n.endswith("…") and " " in n and len(n) <= 61 and "stoppe…" not in n


def _pdf(path, pages):
    """A small PDF with real text: one page for each list of (x, y, words)."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for lines in pages:
        body = "BT /F1 11 Tf " + " ".join(f"1 0 0 1 {x} {y} Tm ({w}) Tj" for x, y, w in lines) + " ET 60 60 200 90 re f"
        objs.append(f"<< /Length {len(body)} >>\nstream\n{body}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(objs)} 0 R /Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, at = "%PDF-1.4\n", []
    for i, o in enumerate(objs):
        at.append(len(out))
        out += f"{i + 1} 0 obj\n{o}\nendobj\n"
    x = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n" + "".join(f"{a:010d} 00000 n \n" for a in at)
    out += f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF\n"
    open(path, "w", encoding="latin-1").write(out)


@test()
def data_sheet_pages_are_read_and_seen_with_the_parts_tool():
    import base64, io
    from PIL import Image
    from tw import datasheets
    from tracewright import agent_tools
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    proj = ProjectStore().import_copy(FIXTURE, "Pages")
    os.makedirs(os.path.join(proj.root, "docs", "datasheets"), exist_ok=True)
    f = os.path.join(proj.root, "docs", "datasheets", "XYZ123.pdf")
    _pdf(f, [[(60, 700, "XYZ123 regulator")], [(60, 700, "Pin"), (200, 700, "Name"), (60, 680, "1"), (200, 680, "VIN")], [(60, 700, "Layout example")]])
    assert datasheets.page_numbers("2-9, 1", 3) == [2, 3, 1] and datasheets.page_numbers(["p2", 7], 3) == [2] and datasheets.page_numbers("x", 3) == []
    t = datasheets.page_text(f, [2])
    assert t.startswith("== page 2 ==") and re.search(r"Pin\s{2,}Name", t) and re.search(r"1\s{2,}VIN", t), t
    assert "ask for the pages from 2 on" in datasheets.page_text(f, [1, 2, 3], limit=45)

    async def go():
        web = make_app()
        rt = web["app"].rt(proj.id)
        tool = next(x for x in agent_tools.tool_list(rt, web["app"]) if x.name == "parts")
        r = await tool.handler({"action": "pages", "mpn": "XYZ123", "read": "2", "show": "1-3"})
        kinds = [c["type"] for c in r["content"]]
        assert kinds[0] == "text" and "VIN" in r["content"][0]["text"], r["content"][0]
        pics = [c for c in r["content"] if c["type"] == "image"]
        if sys.platform == "darwin":                                      # every Mac can draw one; elsewhere it says so
            assert len(pics) == 3, kinds
            im = Image.open(io.BytesIO(base64.b64decode(pics[0]["data"]))).convert("L")
            assert abs(im.width / im.height - 612 / 792) < 0.01 and im.getpixel((im.width // 5, int(im.height * 0.87))) < 40 and \
                im.getpixel((im.width - 5, 5)) > 240, im.size
            r = await tool.handler({"action": "pages", "mpn": "XYZ123", "show": "1", "box": [0, 0.75, 0.5, 1]})
            im = Image.open(io.BytesIO(base64.b64decode(next(c for c in r["content"] if c["type"] == "image")["data"])))
            assert im.width > im.height
        r = await tool.handler({"action": "pages", "mpn": "XYZ123", "show": "12"})
        assert "it has 3" in r["content"][0]["text"], r
        rt.stop()
    asyncio.run(go())


@test(needs=("kicad",))
def kicads_own_libraries_are_searched_and_read():
    from tw import kilib
    from tracewright import agent_tools
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    p, _ = _demo()
    rows, n = kilib.find(p, "qfn 48 7x7 0.5 5.6", "footprint")
    assert n >= 1 and rows[0]["id"] == "Package_DFN_QFN:QFN-48-1EP_7x7mm_P0.5mm_EP5.6x5.6mm", rows[:3]
    x = kilib.footprint(p, rows[0]["id"])
    assert x["pads"] == 49 and x["pitch"] == 0.5 and x["body"] == [7.0, 7.0], x
    s = kilib.symbol(p, "Regulator_Linear:AMS1117-3.3")                       # one that extends another
    assert {q["n"]: q["name"] for q in s["pins"]} == {"1": "GND", "2": "VO", "3": "VI"}, s
    proj = ProjectStore().import_copy(FIXTURE, "Libs")

    async def go():
        web = make_app()
        rt = web["app"].rt(proj.id)
        tool = next(x for x in agent_tools.tool_list(rt, web["app"]) if x.name == "library")
        r = (await tool.handler({"action": "kicad", "kind": "symbol", "q": "ams1117 3.3"}))["content"][0]["text"]
        assert "Regulator_Linear:AMS1117-3.3" in r, r
        r = (await tool.handler({"action": "kicad", "id": "Regulator_Linear:AMS1117-3.3, Package_TO_SOT_SMD:SOT-223-3_TabPin2, Nope:Nothing"}))["content"][0]["text"]
        assert "3 VI [power_in, left]" in r and "pitch 2.3 mm" in r and "Nope:Nothing: not in the libraries" in r, r
        rt.stop()
    asyncio.run(go())


@test(needs=("kicad",))
def parts_are_made_from_jlcs_drawing_and_from_a_land_pattern():
    """A part KiCad has not: symbol and footprint from JLC's drawing (cached with the demo), or a footprint from numbers; KiCad
    reads both, a chip resistor keeps KiCad's own, and wrong numbers are said."""
    from tw import partmaker as M, kilib, env, kicad
    from tw.sch import builder
    p, _ = _demo()
    r = M.from_jlc(p, "C6186")
    assert r["symbol"] == "parts:AMS1117-3.3" and r["footprint"].startswith("parts:SOT-223-3") and r["fields"]["MPN"] == "AMS1117-3.3", r
    s, f = kilib.symbol(p, r["symbol"]), kilib.footprint(p, r["footprint"])
    assert {(q["n"], q["name"], q["side"]) for q in s["pins"]} == {("1", "GND", "bottom"), ("2", "VOUT", "right"), ("3", "VIN", "top"), ("4", "VOUT", "right")}, s
    assert f["pads"] == 4 and f["pitch"] == 2.3 and f["courtyard"][0] > f["body"][0], f
    assert M.from_jlc(p, "C11702")["footprint"] == "Resistor_SMD:R_0402_1005Metric"
    u = M.from_jlc(p, "C3020560")                                      # a USB-C receptacle: slots, pegs, pads that share a net
    uf = kilib.footprint(p, u["footprint"])
    assert not u["notes"] and any(g["kind"] == "np_thru_hole" for g in uf["groups"]) and any(g["kind"] == "thru_hole" for g in uf["groups"]), (u, uf)
    # from numbers: a QFN with rows given once, a pad in the middle whose paste comes in windows
    rows = [{"n": 1, "to": 4, "x": -1.5, "y": -0.75, "step": [0, 0.5], "w": 0.6, "h": 0.25}, {"n": 5, "to": 8, "x": 1.5, "y": 0.75, "step": [0, -0.5], "w": 0.6, "h": 0.25},
            {"n": 9, "x": 0, "y": 0, "w": 1.7, "h": 3.2}]
    d = M.draw_footprint(p, "MY QFN-8", rows, body=[3, 3.4], descr="test")
    text = open(d["path"]).read()
    assert d["footprint"] == "parts:MY_QFN-8" and not d["notes"] and text.count('"F.Paste"') == 8 + 2 and '(pad "8" smd roundrect\n' in text.replace("\t", ""), d
    q = kilib.footprint(p, d["footprint"])
    assert q["pads"] == 9 and q["body"] == [3.0, 3.4], q
    close = [{**x, "step": [0, 0.3]} if x.get("to") else x for x in rows]
    assert "pads 1 and 2" in M.draw_footprint(p, "BAD", close)["notes"][0]
    for bad, say in (([{"n": 1, "x": 0, "y": 0, "w": 100, "h": 40}], "mm, not mil"), ([{"n": 1, "x": 0, "y": 0, "w": 1, "h": 1, "drill": 0.95}], "thin a ring"), ([], "no pads")):
        try:
            M.draw_footprint(p, "X", bad)
            raise SystemExit("drawn")
        except M.NotDrawn as e:
            assert say in str(e), e
    # KiCad reads what was made, and a schematic script finds the symbol by the library's name
    out = os.path.join(p.build, "fp")
    os.makedirs(out, exist_ok=True)
    k = env.kicad()["cli"]
    import subprocess
    x = subprocess.run([k, "fp", "export", "svg", "-o", out, os.path.join(p.hw, "lib", "parts.pretty")], capture_output=True, text=True)
    assert x.returncode == 0 and len(os.listdir(out)) >= 4, x.stderr[-400:]
    x = subprocess.run([k, "sym", "export", "svg", "-o", out, os.path.join(p.hw, "lib", "parts.kicad_sym")], capture_output=True, text=True)
    assert x.returncode == 0, x.stderr[-400:]
    cwd = os.getcwd()
    os.chdir(p.root)
    try:
        assert len(builder.stock("parts", "AMS1117-3.3").pins) == 4
    finally:
        os.chdir(cwd)


@test()
def the_toolkits_calls_are_printed_from_the_code():
    import contextlib, io
    from tw import cli
    def said(*a):
        f = io.StringIO()
        with contextlib.redirect_stdout(f):
            assert cli.main(["api", *a]) == 0
        return f.getvalue()
    t = said("sch")
    assert ".decouple(inst, pin, caps, rail, refs=None)" in t and "make_ic(" in t and "stock(lib, name)" in t and len(t) < 15000, len(t)
    assert "smallest nearest" in said("sch", "decouple") and "partmaker" in said()
