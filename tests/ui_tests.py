#!/usr/bin/env python3
"""Browser tests: the real UI in headless Chrome against a throwaway Tracewright -- a fresh data folder
holding only the demo project, no accounts, no update check, no Claude. Each test drives the app the way a
person would and checks what the page shows; a screenshot of each is saved for a look.

  python tests/ui_tests.py [-k name] [--out DIR] [--headful]

Needs Chrome, Chromium or Edge (TW_CHROME=path to choose). Exits 0 when every test passes."""
import argparse, asyncio, json, os, shutil, subprocess, sys, tempfile, time, traceback, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from cdp import Chrome, find_chrome, free_port  # noqa: E402

SERVER = """
import sys; sys.path.insert(0, {root!r})
from aiohttp import web
from tracewright.server import make_app
app = make_app(); app["app"].port = {port}
web.run_app(app, host="127.0.0.1", port={port}, print=None, access_log=None)
"""


class Server:
    """Tracewright from this source tree on a free port, with its own data and projects folders."""

    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix="tw-ui-")
        self.home, self.ws = os.path.join(self.tmp, "home"), os.path.join(self.tmp, "projects")
        os.makedirs(self.home), os.makedirs(self.ws)
        with open(os.path.join(self.home, "settings.json"), "w") as f:
            json.dump({"update_check": False, "open_browser": False, "workspace": self.ws, "stock_watch": False}, f)
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}/"
        env = dict(os.environ, TRACEWRIGHT_HOME=self.home, TRACEWRIGHT_CACHE=os.path.join(self.home, "cache"), TW_WORKSPACE=self.ws, TW_ACCOUNTS="0", PYTHONUNBUFFERED="1")
        env.pop("TW_LOCAL_KEY", None)
        self.log = open(os.path.join(self.tmp, "server.log"), "w")
        self.proc = subprocess.Popen([sys.executable, "-c", SERVER.format(root=ROOT, port=self.port)], env=env,
                                     stdout=self.log, stderr=subprocess.STDOUT)
        t0 = time.time()
        while True:
            try:
                urllib.request.urlopen(self.url + "api/health", timeout=2).read()
                break
            except OSError:
                if time.time() - t0 > 30 or self.proc.poll() is not None:
                    raise RuntimeError("the server did not start:\n" + open(self.log.name).read()[-3000:])
                time.sleep(0.2)
        self.demo = self.post("api/projects/demo")

    def post(self, path, body=None):
        req = urllib.request.Request(self.url + path, data=json.dumps(body or {}).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Origin": self.url.rstrip("/")})
        return json.loads(urllib.request.urlopen(req, timeout=120).read())

    def patch(self, path, body):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode(), method="PATCH",
                                     headers={"Content-Type": "application/json", "Origin": self.url.rstrip("/")})
        return json.loads(urllib.request.urlopen(req, timeout=60).read())

    def get(self, path):
        return json.loads(urllib.request.urlopen(self.url + path, timeout=60).read())

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()
        shutil.rmtree(self.tmp, ignore_errors=True)


TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


class Ctx:
    def __init__(self, server, page, out):
        self.s, self.page, self.out = server, page, out
        self.pid = server.demo["id"]

    async def open_project(self, view=None):
        await self.page.goto(self.s.url + f"#/p/{self.pid}" + (f"/{view}" if view else ""))
        await self.page.wait("document.querySelector('.places .tab[data-place]')", 30)
        if view:
            await self.page.wait(f"document.querySelector('.view.on[data-view={json.dumps(view)}], .view.on')", 20)

    async def place(self, place, view=None):
        await self.page.click(f".tab[data-place={json.dumps(place)}]")
        if view:
            await self.page.wait(f"document.querySelector('.subnav button[data-view={json.dumps(view)}]')", 10)
            await self.page.click(f".subnav button[data-view={json.dumps(view)}]")
        await asyncio.sleep(0.4)

    async def shot(self, name):
        path = os.path.join(self.out, name + ".png")
        if SCREENS["mode"] and name in STABLE:              # the same view every run: the board fitted, nothing moving
            await self.page.js("(() => { const c = document.querySelector('.viewer canvas'); if (c && c.__view) { c.__view.anim = {}; c.__view.fit(false); c.__view.draw(); } "
                               "document.querySelectorAll('.toast, .vtip').forEach((e) => e.remove()); return 1; })()")
            await asyncio.sleep(0.4)
        r = await self.page.shot(path)
        if SCREENS["mode"] and name in STABLE:
            compare_screen(name, path)
        return r


# Screenshot comparison (opt-in: --screens compare | update): the views that draw the same thing every run, against
# tests/screens/<name>.png on this machine's fonts. A mean difference over DIFF_LIMIT (0-255, grey, at 480 px wide)
# fails the run and leaves <name>-diff.png beside the shot.
SCREENS = {"mode": None, "failed": []}
STABLE = ("routing-panel", "routing-space", "simulate-drop", "simulate-heat", "light-routing")
SCREEN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "screens")
DIFF_LIMIT = 6.0


def compare_screen(name, path):
    from PIL import Image, ImageChops
    ref = os.path.join(SCREEN_DIR, name + ".png")
    if SCREENS["mode"] == "update" or not os.path.exists(ref):
        os.makedirs(SCREEN_DIR, exist_ok=True)
        Image.open(path).convert("RGB").save(ref)
        return
    a = Image.open(path).convert("L")
    b = Image.open(ref).convert("L")
    w = 480
    a = a.resize((w, int(a.height * w / a.width)))
    b = b.resize((w, int(b.height * w / b.width)))
    if a.size != b.size:
        SCREENS["failed"].append(f"{name}: {a.size} against {b.size}")
        return
    d = ImageChops.difference(a, b)
    mean = sum(i * n for i, n in enumerate(d.histogram())) / (w * a.height)
    if mean > DIFF_LIMIT:
        d.point(lambda v: min(255, v * 4)).save(path[:-4] + "-diff.png")
        SCREENS["failed"].append(f"{name}: differs by {mean:.1f} (limit {DIFF_LIMIT:g})")


def check(ok, what):
    if not ok:
        raise AssertionError(what)


# ------------------------------------------------------------------ the tests
@test
async def home_lists_the_demo(t):
    await t.page.goto(t.s.url)
    # the cards of the list, not the placeholders drawn while it loads (empty: they would join to "||")
    names = await t.page.wait("[...document.querySelectorAll('.pcard:not(.skel)')].map((c) => c.textContent).join('|') || null", 30)
    check("Demo" in names, f"no demo card on the home screen: {names!r}")
    await t.shot("home")


@test
async def new_project_offers_every_layer_count(t):
    # every layer count the toolkit can build a stack-up for, offered when a project starts (it stopped at 6 in 1.1.0)
    sys.path.insert(0, os.path.join(ROOT, "tracewright", "toolkit"))
    from tw import stackup
    await t.page.goto(t.s.url)
    new = "[...document.querySelectorAll('.page-head button')].find((b) => b.textContent.trim() === 'New project')"
    await t.page.wait(f"!!{new}", 30)
    await t.page.js(f"{new}.click(); 1")
    got = await t.page.wait("(() => { const s = document.querySelector('.modal .np-basics .seg'); "
                            "return s && [...s.querySelectorAll('button')].map((b) => b.textContent); })()", 10)
    check(got == [str(n) for n in stackup.COUNTS], f"layer choices {got}; the toolkit builds {list(stackup.COUNTS)}")
    await t.page.js("[...document.querySelectorAll('.modal button')].find((b) => b.textContent.trim() === 'Cancel').click(); 1")


@test
async def home_draws_at_once_while_the_list_loads(t):
    # no saved list: placeholder cards while the server's list is on its way, then the projects
    await t.page.wait("localStorage.getItem('tw.projects')", 15)                  # the page before has finished loading
    await t.page.js("localStorage.removeItem('tw.projects'); 1")
    await t.page.intercept("*/api/projects")
    await t.page.call("Page.navigate", url=t.s.url)
    req = await t.page.held_request()
    await t.page.wait("document.querySelector('.pcard.skel') && document.querySelector('.page-head h1')", 10)
    await t.shot("home-loading")
    await t.page.resume(req)
    await t.page.wait("[...document.querySelectorAll('.pcard')].some((c) => c.textContent.includes('Demo'))", 10)
    check(not await t.page.js("!!document.querySelector('.pcard.skel')"), "placeholders left after the list arrived")
    # the next visit shows the last list before the server answers
    await t.page.call("Page.navigate", url=t.s.url)
    req = await t.page.held_request()
    await t.page.wait("[...document.querySelectorAll('.pcard')].some((c) => c.textContent.includes('Demo'))", 10)
    check(not await t.page.js("!!document.querySelector('.pcard.skel')"), "placeholders although the last list was saved")
    await t.page.resume(req)
    await t.page.stop_intercept()


@test
async def home_says_when_projects_are_in_icloud_only(t):
    real = t.s.get("api/projects")
    await t.page.intercept("*/api/projects")
    await t.page.call("Page.navigate", url=t.s.url)
    await t.page.fulfill(await t.page.held_request(), json.dumps([dict(real[0], cloud_only=3)]))
    txt = await t.page.wait("document.querySelector('.cloudnote') && document.querySelector('.cloudnote').innerText", 10)
    check("iCloud only" in txt and "Keep Downloaded" in txt, f"note: {txt!r}")
    check(await t.page.js("!!document.querySelector('.pcard .badge.cloud')"), "no iCloud badge on the card")
    await t.shot("home-icloud")
    await t.page.click(".cloudnote button.ghost")                 # hide it: gone, and stays gone on the next visit
    check(not await t.page.js("!!document.querySelector('.cloudnote')"), "the note did not hide")
    await t.page.call("Page.navigate", url=t.s.url)
    await t.page.fulfill(await t.page.held_request(), json.dumps([dict(real[0], cloud_only=3)]))
    await t.page.wait("document.querySelector('.pcard .badge.cloud')", 10)
    check(not await t.page.js("!!document.querySelector('.cloudnote')"), "the hidden note came back")
    await t.page.stop_intercept()
    await t.page.js("localStorage.removeItem('tw.projects'); localStorage.removeItem('tw.cloudNote.hidden'); 1")


@test
async def seven_places_and_the_address_follows(t):
    await t.open_project()
    places = await t.page.js("[...document.querySelectorAll('.places .tab[data-place]')].map((e) => e.dataset.place)")
    check(places == ["overview", "design", "parts", "checks", "simulate", "bench", "project"], f"places: {places}")
    for place, views in (("design", ["board", "schematic", "3d"]), ("parts", ["bom", "outputs"]), ("bench", ["make", "bringup", "revisions"]),
                         ("checks", ["checks", "signoff", "rules"]), ("project", ["docs", "files", "history"])):
        await t.place(place)
        sub = await t.page.js("[...document.querySelectorAll('.subnav button')].map((b) => b.dataset.view)")
        check(sub == views, f"{place}: sub-views {sub}, wanted {views}")
        for v in views:
            await t.page.click(f".subnav button[data-view={json.dumps(v)}]")
            await t.page.wait(f"location.hash.endsWith('/{v}')", 5)
    await t.place("overview")
    await t.page.wait("location.hash.endsWith('/overview')", 5)
    for n, place in enumerate(places, 1):                              # the shortcut its tooltip names goes there
        await t.page.key(str(n), f"Digit{n}", modifiers=4 if sys.platform == "darwin" else 2)
        await t.page.wait(f"document.querySelector('.places .tab.on').dataset.place === '{place}'", 5)


@test
async def add_a_part_from_jlc(t):
    """Parts > Add a part: a search, the part's pins and footprint, then its symbol and footprint in the project's library."""
    root = t.s.demo["root"]
    sys.path.insert(0, os.path.join(ROOT, "tracewright", "toolkit"))
    from tw.jlc import Cache
    row = {"lcsc": "C6186", "mpn": "AMS1117-3.3", "brand": "Advanced Monolithic Systems", "package": "SOT-223", "jlc_stock": 98425, "lib": "Basic", "price_1": 0.2,
           "describe": "1A LDO", "datasheet": ""}
    Cache(root).put("jlc", "AMS1117|30", {"items": [row, {**row, "lcsc": "C99999999", "mpn": "AMS1117-5.0", "jlc_stock": 0}]})
    await t.open_project("bom")
    await t.page.wait("[...document.querySelectorAll('button')].some((b) => b.textContent.trim() === 'Add a part')", 10)
    await t.page.js("[...document.querySelectorAll('button')].find((b) => b.textContent.trim() === 'Add a part').click()")
    await t.page.wait("document.activeElement && document.activeElement.matches('.ap-find input')", 5)
    await t.page.type("AMS1117")
    await t.page.wait("document.querySelectorAll('.ap-row').length === 2", 10)
    check(await t.page.js("document.querySelectorAll('.ap-row')[1].querySelector('b.none') !== null"), "a part without stock does not say so")
    await t.page.click(".ap-row[data-code=C6186]")
    await t.page.wait("document.querySelectorAll('.ap-fp .fp-pad').length === 4 && document.querySelectorAll('.ap-pins > div').length === 4", 10)
    await t.shot("add_part")
    await t.page.js("[...document.querySelectorAll('.ap-foot button')].find((b) => /Add to the project/.test(b.textContent)).click()")
    await t.page.wait("document.querySelector('.ap-side .notice.ok') !== null", 10)
    lib = [os.path.join(d, f) for d, _, fs in os.walk(os.path.join(root, "hardware")) for f in fs if os.path.basename(d) in ("lib", "parts.pretty")]
    check(any(f.endswith("parts.kicad_sym") for f in lib) and any("parts.pretty" in f for f in lib), f"nothing in the library: {lib}")
    await t.page.js("[...document.querySelectorAll('.ap-foot button')].find((b) => /Use it in the design/.test(b.textContent)).click()")
    await t.page.wait("document.querySelector('.composer textarea, .chat textarea, textarea').value.includes('parts:AMS1117-3.3')", 5)
    check(await t.page.js("document.querySelectorAll('.modal').length") == 0, "the dialog stays open")


@test
async def no_ask_claude_buttons_anywhere(t):
    await t.open_project()
    seen = []
    for place, views in (("overview", [None]), ("design", ["board", "schematic", "3d"]), ("parts", ["bom", "outputs"]), ("bench", ["make", "bringup", "revisions"]),
                         ("checks", ["checks", "signoff", "rules"]), ("simulate", [None]), ("project", ["docs", "files", "history"])):
        for v in views:
            await t.place(place, v)
            await asyncio.sleep(0.6)
            txt = await t.page.js("document.querySelector('.main, main, #app, body').innerText")
            if "Ask Claude" in txt:
                seen.append(v or place)
    check(not seen, f"'Ask Claude' still shown in: {seen}")


@test
async def board_names_nets_when_zoomed(t):
    await t.open_project("board")
    await t.page.wait("document.querySelector('.viewer canvas') && document.querySelector('.viewer canvas').__view && document.querySelector('.viewer canvas').__view.data", 30)
    # record the text the board draws, then zoom in on the USB connector's pads and the regulator
    await t.page.js("""(() => { const v = document.querySelector('.viewer canvas').__view; window.__texts = [];
        const c = v.ctx, orig = c.fillText.bind(c); c.fillText = (s, x, y) => { window.__texts.push(String(s)); return orig(s, x, y); };
        return true; })()""")
    fit = await t.page.js("""(() => { const v = document.querySelector('.viewer canvas').__view; window.__texts = []; v.draw();
        return window.__texts.length; })()""")
    zoomed = await t.page.js("""(() => { const v = document.querySelector('.viewer canvas').__view;
        const f = v.fps.find((f) => /^J/.test(f.ref) && f.pads.length >= 6) || v.fps[0];
        const b = f.bbox, cx = (b[0] + b[2]) / 2, cy = (b[1] + b[3]) / 2;
        v.scale = 70; v.ox = v.w / 2 - cx * v.scale; v.oy = v.h / 2 - cy * v.scale;
        window.__texts = []; v.draw(); return {ref: f.ref, texts: window.__texts}; })()""")
    names = set(zoomed["texts"])
    nets = await t.page.js("""(() => { const v = document.querySelector('.viewer canvas').__view;
        return [...new Set(v.fps.flatMap((f) => f.pads.map((p) => p.net)).filter(Boolean).map((n) => n.split('/').pop()))]; })()""")
    shown = sorted(n for n in names if n in nets)
    check(len(shown) >= 2, f"zoomed on {zoomed['ref']}: net names drawn {shown} (all text: {sorted(names)[:30]})")
    await t.shot("board-net-names")
    # the Layers panel switch turns them off
    off = await t.page.js("""(() => { const v = document.querySelector('.viewer canvas').__view; v.vis.netnames = false;
        window.__texts = []; v.draw(); const n = window.__texts.filter((s) => %s.includes(s)).length; v.vis.netnames = true; v.draw(); return n; })()"""
                          % json.dumps(shown))
    check(off < len([s for s in zoomed["texts"] if s in shown]), "turning net names off drew as many names")
    check(fit < len(zoomed["texts"]), f"as many texts at fit ({fit}) as zoomed in ({len(zoomed['texts'])})")


@test
async def attachments_paste_drop_and_take_back(t):
    await t.open_project("board")
    await t.page.wait("document.querySelector('.composer textarea')", 10)
    # a screenshot pasted into the message box
    await t.page.js("""(async () => {
        const c = document.createElement('canvas'); c.width = 120; c.height = 80;
        const g = c.getContext('2d'); g.fillStyle = '#c33'; g.fillRect(0, 0, 120, 80);
        const blob = await new Promise((r) => c.toBlob(r, 'image/png'));
        const dt = new DataTransfer(); dt.items.add(new File([blob], 'image.png', { type: 'image/png' }));
        const ta = document.querySelector('.composer textarea'); ta.focus();
        ta.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
        return true; })()""")
    await t.page.wait("[...document.querySelectorAll('.attachrow .attach')].some((a) => /pasted-.*\\.png/.test(a.textContent) && !a.classList.contains('busy'))", 15)
    # a data sheet dropped on the window
    await t.page.js("""(() => {
        const dt = new DataTransfer(); dt.items.add(new File(['%PDF-1.4 test'], 'LM7805.pdf', { type: 'application/pdf' }));
        for (const type of ['dragenter', 'dragover', 'drop']) window.dispatchEvent(new DragEvent(type, { dataTransfer: dt, bubbles: true, cancelable: true }));
        return true; })()""")
    await t.page.wait("[...document.querySelectorAll('.attachrow .attach')].some((a) => a.textContent.includes('LM7805.pdf') && !a.classList.contains('busy'))", 15)
    check(not await t.page.js("!!document.querySelector('.dropzone')"), "the drop overlay stayed up")
    pics = t.s.get(f"api/projects/{t.pid}/files?path=uploads/images")["entries"]
    docs = t.s.get(f"api/projects/{t.pid}/files?path=docs/datasheets")["entries"]
    check(any(e["name"].startswith("pasted-") for e in pics), f"pasted picture not in uploads/images: {pics}")
    check(any(e["name"] == "LM7805.pdf" for e in docs), f"PDF not in docs/datasheets: {docs}")
    check(await t.page.js("!document.querySelector('.sendbtn').classList.contains('idle')"), "Send stays grey with files attached")
    await t.shot("attachments")
    # taken back: the chip goes and so does the file
    await t.page.js("[...document.querySelectorAll('.attachrow .attach')].find((a) => a.textContent.includes('LM7805.pdf')).querySelector('.ax').click()")
    await t.page.wait("![...document.querySelectorAll('.attachrow .attach')].some((a) => a.textContent.includes('LM7805.pdf'))", 5)
    await asyncio.sleep(0.4)
    docs = t.s.get(f"api/projects/{t.pid}/files?path=docs/datasheets")["entries"]
    check(not any(e["name"] == "LM7805.pdf" for e in docs), f"the taken-back PDF is still there: {docs}")


DEMO_FLOORPLAN = {
    "board": {"w": 50, "h": 35, "radius": 1},
    "holes": [{"id": "H1", "ref": "H1", "x": 3.5, "y": 3.5, "d": 3.2}, {"id": "H2", "ref": "H2", "x": 46.5, "y": 3.5, "d": 3.2},
              {"id": "H3", "ref": "H3", "x": 3.5, "y": 31.5, "d": 3.2}, {"id": "H4", "ref": "H4", "x": 46.5, "y": 31.5, "d": 3.2}],
    "items": [{"id": "usb", "ref": "J1", "label": "USB-C", "kind": "connector", "edge": "left", "at": 17.5, "w": 9.6, "h": 6.3},
              {"id": "qwiic", "ref": "J2", "label": "Qwiic", "kind": "connector", "edge": "right", "at": 17.5, "w": 6.8, "h": 5.6},
              {"id": "mcu", "label": "MCU", "kind": "mcu", "x": 30, "y": 16, "w": 12, "h": 10, "note": "ATtiny85"},
              {"id": "power", "label": "Power", "kind": "power", "x": 16, "y": 26, "w": 13, "h": 9, "note": "AMS1117 3.3 V"}],
    "keepouts": [{"label": "logo", "x": 40, "y": 29, "w": 8, "h": 5}], "note": ""}


async def plan_step(page, name, ready="1"):
    """Open one of the plan's steps (requirements, diagram, floorplan, parts) and wait for what it should show."""
    await page.wait(f"document.querySelector('.gd-step[data-step={name}]:not([disabled])')", 20)
    await page.js(f"document.querySelector('.gd-step[data-step={name}]').click(); 1")
    await page.wait(f"document.querySelector('.gd-step.on[data-step={name}]') && ({ready})", 10)


async def fp_drag(page, target, to_mm):
    """Drag a floorplan item (data-id, or the board's corner) to a spot given in board millimetres, once the
    drawing has stopped moving (it redraws when its column settles)."""
    last = None
    for _ in range(30):
        pts = await page.js("""((id, tx, ty) => { const v = document.querySelector('.fp').__fp, r = v.svg.getBoundingClientRect(), vb = v.svg.viewBox.baseVal;
        const g = id === 'corner' ? v.svg.querySelector('.fp-corner') : v.svg.querySelector(`[data-id="${id}"] rect, [data-id="${id}"] circle:not(.ring)`);
        const b = g.getBoundingClientRect();
        return { from: [b.x + b.width / 2, b.y + b.height / 2],
                 to: [r.left + (v.ox + tx * v.S) * r.width / vb.width, r.top + (v.oy + ty * v.S) * r.height / vb.height] }; })(%s, %s, %s)"""
                        % (json.dumps(target), to_mm[0], to_mm[1]))
        if pts == last:
            break
        last = pts
        await asyncio.sleep(0.15)
    (x0, y0), (x1, y1) = pts["from"], pts["to"]
    await page.call("Input.dispatchMouseEvent", type="mouseMoved", x=x0, y=y0)
    await page.call("Input.dispatchMouseEvent", type="mousePressed", x=x0, y=y0, button="left", clickCount=1)
    for i in range(1, 9):
        await page.call("Input.dispatchMouseEvent", type="mouseMoved", x=x0 + (x1 - x0) * i / 8, y=y0 + (y1 - y0) * i / 8, button="left", buttons=1)
    await page.call("Input.dispatchMouseEvent", type="mouseReleased", x=x1, y=y1, button="left", clickCount=1)
    await asyncio.sleep(0.4)


@test
async def floorplan_drag_to_place(t):
    root = t.s.demo["root"]
    cfgp = os.path.join(root, "tracewright.json")
    before = open(cfgp).read()
    cfg = json.loads(before)
    cfg["start"] = {"mode": "guided", "phase": "ready"}
    with open(cfgp, "w") as f:
        json.dump(cfg, f, indent=1)
    os.makedirs(os.path.join(root, ".tracewright"), exist_ok=True)
    with open(os.path.join(root, ".tracewright", "canvas.json"), "w") as f:
        json.dump({"requirements": {"items": [{"label": "Board", "value": "50 × 35 mm, 2 layers"}]}, "floorplan": DEMO_FLOORPLAN,
                   "plan": {"summary": "The demo board.", "steps": ["Schematic", "Board"]}}, f)
    try:
        await t.page.goto(t.s.url + f"#/p/{t.pid}")
        await plan_step(t.page, "floorplan", "document.querySelector('.fp-svg .fp-board')")
        n = await t.page.js("({conn: document.querySelectorAll('.fp-item.conn').length, blk: document.querySelectorAll('.fp-item.blk').length, "
                            "holes: document.querySelectorAll('.fp-hole').length, dims: [...document.querySelectorAll('.fp-dim')].map((e) => e.textContent)})")
        check(n["conn"] == 2 and n["blk"] == 2 and n["holes"] == 4 and n["dims"] == ["50 mm", "35 mm"], n)
        await t.shot("floorplan")
        cv = lambda: t.s.get(f"api/projects/{t.pid}/canvas")["floorplan"]
        # the Qwiic connector from the right edge to the top edge, 30 mm along it
        await fp_drag(t.page, "qwiic", (30, 1))
        q = next(i for i in cv()["items"] if i["id"] == "qwiic")
        check(q["edge"] == "top" and abs(q["at"] - 30) <= 0.5 and q["moved"], q)
        # the MCU 5 mm to the right
        await fp_drag(t.page, "mcu", (35, 16))
        m = next(i for i in cv()["items"] if i["id"] == "mcu")
        check(abs(m["x"] - 35) <= 0.5 and abs(m["y"] - 16) <= 0.5 and m["moved"], m)
        # the board's corner out to 60 x 40
        await fp_drag(t.page, "corner", (60, 40))
        got = cv()
        b = got["board"]
        check(abs(b["w"] - 60) <= 0.5 and abs(b["h"] - 40) <= 0.5, b)
        h4 = next(o for o in got["holes"] if o["id"] == "H4")                        # the corner hole kept to its corner
        check(abs(h4["x"] - (b["w"] - 3.5)) <= 0.01 and abs(h4["y"] - (b["h"] - 3.5)) <= 0.01, h4)
        check("placed by you" in await t.page.js("document.querySelector('.gd-fpnote').innerText"), "the card does not say what the user placed")
        await t.shot("floorplan-moved")
    finally:
        with open(cfgp, "w") as f:
            f.write(before)
        os.remove(os.path.join(root, ".tracewright", "canvas.json"))


async def fp_click(page, target):
    """Click a floorplan item (select it) without moving it."""
    b = await page.js("""((id) => { const g = document.querySelector(`.fp-svg [data-id="${id}"] rect, .fp-svg [data-id="${id}"] circle:not(.ring)`);
        const r = g.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })(%s)""" % json.dumps(target))
    await page.mouse(b[0], b[1])
    await asyncio.sleep(0.25)


@test
async def floorplan_turn_lock_nudge_and_keepouts(t):
    """Select by clicking: R turns a block a quarter (a connector along its edge or across it), L locks, the arrows nudge;
    keep-outs drag like blocks; and the page keeps its place when a drop redraws the cards."""
    root = t.s.demo["root"]
    cfgp = os.path.join(root, "tracewright.json")
    before = open(cfgp).read()
    cfg = json.loads(before)
    cfg["start"] = {"mode": "guided", "phase": "ready"}
    with open(cfgp, "w") as f:
        json.dump(cfg, f, indent=1)
    os.makedirs(os.path.join(root, ".tracewright"), exist_ok=True)
    reqs = [{"label": f"Requirement {i}", "value": "a long line of text to make the page scroll " * 2} for i in range(30)]
    with open(os.path.join(root, ".tracewright", "canvas.json"), "w") as f:
        json.dump({"requirements": {"items": reqs}, "floorplan": DEMO_FLOORPLAN}, f)
    cv = lambda: t.s.get(f"api/projects/{t.pid}/canvas")["floorplan"]
    item = lambda iid: next(i for i in cv()["items"] + cv()["holes"] + cv()["keepouts"] if i.get("id") == iid)
    try:
        await t.page.goto(t.s.url + f"#/p/{t.pid}")
        # reading the requirements, scrolled down: a change to the plan from elsewhere marks its step and leaves the page be
        await plan_step(t.page, "requirements", "document.querySelectorAll('.gd-rq').length === 30")
        top = await t.page.js("(() => { const sc = document.querySelector('.gd-body'); sc.scrollTop = 300; return sc.scrollTop; })()")
        check(top > 200, f"the requirements did not scroll ({top})")
        # where the row being read stands on the screen (the scroll offset alone moves when something above it settles)
        row = "(() => { const b = document.querySelector('.gd-body.requirements'), t = b.getBoundingClientRect().top; const r = [...b.querySelectorAll('.gd-rq')]; window.__row = window.__row ?? r.findIndex((x) => x.getBoundingClientRect().top >= t); return Math.round(r[window.__row].getBoundingClientRect().top - t); })()"
        top = await t.page.js(row)
        for _ in range(12):                                 # the page just opened: its panels and fonts have to settle first
            await asyncio.sleep(0.3)
            was, top = top, await t.page.js(row)
            if was == top:
                break
        t.s.patch(f"api/projects/{t.pid}/canvas/floorplan", {"id": "power", "x": 13, "y": 26})
        await t.page.wait("document.querySelector('.gd-step[data-step=floorplan] .gd-new')", 10)
        now = await t.page.js(row)
        check(abs(now - top) < 3, f"the row being read jumped from {top} to {now}")
        await plan_step(t.page, "floorplan", "document.querySelector('.fp-svg .fp-board')")
        await asyncio.sleep(0.4)
        await fp_click(t.page, "mcu")
        check(await t.page.js("!!document.querySelector('.fp-item.sel[data-id=mcu]') && !!document.querySelector('.fp-panel .fp-ph')"),
              "a click does not select the block or show it in the side panel")
        await t.page.key("r")
        await asyncio.sleep(0.6)
        m = item("mcu")
        check(m.get("rot") == 90 and m["moved"], m)
        rect = await t.page.js("(() => { const r = document.querySelector('.fp-item[data-id=mcu] rect'); return [+r.getAttribute('width'), +r.getAttribute('height')]; })()")
        check(rect[1] > rect[0], f"the turned block is not drawn turned: {rect}")
        await t.page.key("l")
        await asyncio.sleep(0.6)
        check(item("mcu").get("locked") is True, item("mcu"))
        check(await t.page.js("!!document.querySelector('.fp-item.locked[data-id=mcu] .fp-lock')"), "no lock mark on the locked block")
        x0 = item("mcu")["x"]
        for _ in range(4):
            await t.page.key("ArrowRight")
        await asyncio.sleep(0.9)
        check(abs(item("mcu")["x"] - (x0 + 2)) <= 0.01, (x0, item("mcu")))
        # a connector turns in place: across its edge, and back (dragging takes it to another edge)
        await fp_click(t.page, "usb")
        await t.page.key("r")
        await asyncio.sleep(0.6)
        check(item("usb")["edge"] == "left" and item("usb")["rot"] == 90, item("usb"))
        await t.page.key("r")
        await asyncio.sleep(0.6)
        check(item("usb")["rot"] == 0, item("usb"))
        # keep-outs drag like blocks
        await fp_drag(t.page, "K1", (36, 27))
        k = item("K1")
        check(abs(k["x"] - 36) <= 0.5 and abs(k["y"] - 27) <= 0.5 and k["moved"], k)
        await t.shot("floorplan-turned")
    finally:
        with open(cfgp, "w") as f:
            f.write(before)
        os.remove(os.path.join(root, ".tracewright", "canvas.json"))


@test
async def signoff_reads_like_a_review(t):
    """The sign-off page: the verdict with what is left and its buttons, each requirement with its evidence, the
    waivers as cards with plain titles (not finding keys), the reasoning a click away, citations, Approve on the
    ones waiting for you."""
    root = t.s.demo["root"]
    cfgp = os.path.join(root, "tracewright.json")
    before = open(cfgp).read()
    cfg = json.loads(before)
    cfg.setdefault("checks", {})["waive"] = [
        {"key": "bom:mpnfp:10164227-1004A1RLF", "by": "claude", "severity": "error", "title": "J201 and J202 share a land pattern on purpose",
         "reason": "Deliberate: J201 and J202 are the same Amphenol part with the same land pattern (PDS 10164227 rev C sheet 4); the CM5-J2 "
                   "footprint is numbered 101-200 so its pads match the CM5 pin numbers (docs/10). JLC's J2 numbering is mapped by an offset."},
        {"key": "decoup:far:U303:+3V3", "by": "claude", "severity": "warning",
         "reason": "u-blox SAM-M10Q integration manual UBX-22020019 R02 s4.4 p.61: nothing closer than 10 mm to each edge of the patch antenna; "
                   "its supply section asks for no external decoupling. C309 and C310 sit just outside the 10 mm ring."}]
    cfg["evidence"] = [{"req": "r1", "kind": "calc", "label": "AMS1117 at 120 mA: 0.2 W, 30 °C rise", "ref": "docs/power.md", "status": "ok"}]
    with open(cfgp, "w") as f:
        json.dump(cfg, f, indent=1)
    os.makedirs(os.path.join(root, ".tracewright"), exist_ok=True)
    with open(os.path.join(root, ".tracewright", "canvas.json"), "w") as f:
        json.dump({"requirements": {"items": [{"label": "Power", "value": "5 V from USB-C, 3.3 V for the MCU"}, {"label": "Port", "value": "Qwiic I2C"}]}}, f)
    try:
        await t.open_project()
        await t.place("checks", "signoff")
        await t.page.wait("document.querySelector('.so-verdict') && document.querySelectorAll('.so-card').length === 2", 10)
        got = await t.page.js("""(() => ({
          todo: [...document.querySelectorAll('.so-todo')].map((e) => e.innerText),
          titles: [...document.querySelectorAll('.so-ct')].map((e) => e.innerText),
          groups: [...document.querySelectorAll('.so-wgh')].map((e) => e.innerText),
          reqs: [...document.querySelectorAll('.so-req')].map((e) => e.innerText),
          srcs: [...document.querySelectorAll('.so-src')].map((e) => e.innerText),
          approve: !!document.querySelector('.so-card.proposed button.primary'),
          sign: document.querySelector('.so-signrow .btn.primary') && document.querySelector('.so-signrow .btn.primary').disabled }))()""")
        check(any("Approve or reject 1 waiver" in x for x in got["todo"]) and any("Run the checks" in x for x in got["todo"]), got["todo"])
        check(got["titles"][0] == "J201 and J202 share a land pattern on purpose" and got["titles"][1].startswith("u-blox SAM-M10Q integration manual"), got["titles"])
        check(not any(":" in ti and " " not in ti for ti in got["titles"]), f"a finding key used as a title: {got['titles']}")
        check(got["groups"][0].startswith("WAITING FOR YOUR APPROVAL") or got["groups"][0].lower().startswith("waiting for your approval"), got["groups"])
        check(any("AMS1117 at 120 mA" in x for x in got["reqs"]) and any("None yet" in x for x in got["reqs"]), got["reqs"])
        check(any("PDS 10164227 rev C sheet 4" in x for x in got["srcs"]) and any("UBX-22020019" in x for x in got["srcs"]), got["srcs"])
        check(got["approve"] and got["sign"] is True, got)
        # the reasoning, a click away
        n0 = await t.page.js("document.querySelectorAll('.so-card')[0].innerText.length")
        await t.page.js("document.querySelectorAll('.so-card')[0].querySelector('.so-more').click(); 1")
        await asyncio.sleep(0.2)
        n1 = await t.page.js("document.querySelectorAll('.so-card')[0].innerText.length")
        check(n1 > n0 + 40 and "numbered 101-200" in await t.page.js("document.querySelectorAll('.so-card')[0].innerText"), (n0, n1))
        await t.shot("signoff-review")
        # the packet, one printable page
        html = urllib.request.urlopen(urllib.request.Request(t.s.url + f"api/projects/{t.pid}/signoff/packet",
                                                             headers={"Origin": t.s.url.rstrip("/")})).read().decode()
        check("design review" in html and "J201 and J202 share a land pattern" in html, html[:300])
    finally:
        with open(cfgp, "w") as f:
            f.write(before)
        os.remove(os.path.join(root, ".tracewright", "canvas.json"))


@test
async def signoff_page_scrolls(t):
    """A long sign-off page (many waivers) scrolls inside its view."""
    root = t.s.demo["root"]
    cfgp = os.path.join(root, "tracewright.json")
    before = open(cfgp).read()
    cfg = json.loads(before)
    cfg.setdefault("checks", {})["waive"] = [{"key": f"test:waiver:{i}", "reason": "A reason long enough to take a few lines on the page. " * 3,
                                              "by": "claude", "severity": "warning", "message": f"Finding number {i}"} for i in range(24)]
    with open(cfgp, "w") as f:
        json.dump(cfg, f, indent=1)
    try:
        await t.open_project()
        await t.place("checks", "signoff")
        await t.page.wait("document.querySelector('.so .page-head')", 10)
        got = await t.page.js("(() => { const p = document.querySelector('.so').closest('.panel'); if (!p) return null;"
                              " const before = p.scrollTop; p.scrollTop = 400; return [p.scrollHeight > p.clientHeight + 100, p.scrollTop - before]; })()")
        check(got and got[0] and got[1] > 100, f"the sign-off page does not scroll: {got}")
    finally:
        with open(cfgp, "w") as f:
            f.write(before)


@test
async def floorplan_two_sided(t):
    """A block put on the bottom side (F, or the bar's button): drawn dashed, saved with its side (Claude is told), no
    longer clashing with a top-side block over it; Top / Bottom / Both shows one side faint; `floorplan apply` puts its
    part on the bottom."""
    root = t.s.demo["root"]
    cfgp = os.path.join(root, "tracewright.json")
    before = open(cfgp).read()
    cfg = json.loads(before)
    cfg["start"] = {"mode": "guided", "phase": "ready"}
    with open(cfgp, "w") as f:
        json.dump(cfg, f, indent=1)
    os.makedirs(os.path.join(root, ".tracewright"), exist_ok=True)
    fp = json.loads(json.dumps(DEMO_FLOORPLAN))
    fp["items"].append({"id": "caps", "label": "Bulk caps", "kind": "power", "x": 30, "y": 16, "w": 8, "h": 6})   # right over the MCU
    with open(os.path.join(root, ".tracewright", "canvas.json"), "w") as f:
        json.dump({"floorplan": fp}, f)
    cv = lambda: t.s.get(f"api/projects/{t.pid}/canvas")["floorplan"]
    item = lambda iid: next(i for i in cv()["items"] if i.get("id") == iid)
    try:
        await t.page.goto(t.s.url + f"#/p/{t.pid}")
        await plan_step(t.page, "floorplan", "document.querySelector('.fp-svg .fp-board') && document.querySelector('.fp-sides')")
        await asyncio.sleep(1.0)                             # the page settles (the floorplan redraws as its column sizes)
        check(await t.page.js("document.querySelector('.fp-item[data-id=caps]').classList.contains('bad')"),
              "two blocks on one side, one over the other, are not flagged")
        await fp_click(t.page, "caps")
        await t.page.key("f")
        for _ in range(40):                                  # saved (the PATCH lands a moment after the key)
            if item("caps").get("side") == "bottom":
                break
            await asyncio.sleep(0.15)
        check(item("caps").get("side") == "bottom" and item("caps")["moved"], item("caps"))
        cls = await t.page.js("document.querySelector('.fp-item[data-id=caps]').getAttribute('class')")
        check("bottom" in cls and "bad" not in cls, cls)
        check(not await t.page.js("document.querySelector('.fp-item[data-id=mcu]').classList.contains('bad')"),
              "a top block still clashes with the one now on the bottom")
        await t.page.js("[...document.querySelectorAll('.fp-side')].find((b) => b.textContent.startsWith('Top')).click(); 1")
        await asyncio.sleep(0.3)
        check(await t.page.js("document.querySelector('.fp-item[data-id=caps]').classList.contains('off')"), "the bottom block is not faint in the top view")
        await t.page.js("[...document.querySelectorAll('.fp-side')].find((b) => b.textContent.startsWith('Bottom')).click(); 1")
        await asyncio.sleep(0.3)
        check(await t.page.js("document.querySelector('.fp-item[data-id=mcu]').classList.contains('off') && !document.querySelector('.fp-item[data-id=caps]').classList.contains('off')"),
              "the bottom view does not show the bottom side")
        await t.shot("floorplan-bottom-side")
        # the board: `floorplan apply` puts a one-part block that is on the bottom onto the bottom
        sys.path.insert(0, os.path.join(ROOT, "tracewright", "toolkit"))
        from tw import floorplan, env as twenv
        from tw.board import Board
        brd = Board.load(twenv.Project(root).pcb)
        ops = floorplan.ops({**cv(), "items": [{**i, "ref": "U1"} if i["id"] == "caps" else i for i in cv()["items"]]}, board=brd)
        mv = next(o for o in ops if o.get("op") == "move" and o.get("ref") == "U1")
        check(mv.get("side") == "B", mv)
        check(any("on the bottom side" in l for l in floorplan.describe(cv())), floorplan.describe(cv()))
    finally:
        with open(cfgp, "w") as f:
            f.write(before)
        os.remove(os.path.join(root, ".tracewright", "canvas.json"))


@test
async def floorplan_shows_on_the_board_until_there_is_one(t):
    pr = t.s.post("api/projects", {"name": "Floorplan board", "brief": ""})     # no start: nothing goes to Claude
    check(not pr.get("has_pcb"), f"a new project already has a board: {pr}")
    os.makedirs(os.path.join(pr["root"], ".tracewright"), exist_ok=True)
    with open(os.path.join(pr["root"], ".tracewright", "canvas.json"), "w") as f:
        json.dump({"floorplan": DEMO_FLOORPLAN}, f)
    await t.page.goto(t.s.url + f"#/p/{pr['id']}/board")
    await t.page.wait("document.querySelector('.vb-fp .fp-svg .fp-board')", 20)
    check("Start the layout" in await t.page.js("document.querySelector('.vb-fp').innerText"), "no Start the layout button")
    await t.shot("board-floorplan")
    await fp_drag(t.page, "power", (20, 24))
    pw = next(i for i in t.s.get(f"api/projects/{pr['id']}/canvas")["floorplan"]["items"] if i["id"] == "power")
    check(abs(pw["x"] - 20) <= 0.5 and abs(pw["y"] - 24) <= 0.5 and pw["moved"], pw)


@test
async def bench_steps_faults_and_the_next_revision(t):
    """Bring-up one step at a time: a reading is judged as it is typed, one out of range says so and offers to find out why;
    what failed waits on the Revisions page, where a list is started, added to and shown."""
    sys.path.insert(0, ROOT)
    from tracewright import bringup
    root, base = t.s.demo["root"], f"api/projects/{t.pid}"
    bringup.write(root, [{"section": "First power", "do": "Apply 5 V to C1.", "caution": "100 mA limit.",
                          "readings": [{"what": "Current", "at": "C1.1", "max": 25, "unit": "mA"}, {"what": "+3V3", "at": "C3.1", "min": 3.23, "max": 3.37, "unit": "V"}]},
                         {"section": "Interfaces", "do": "Plug a sensor into J2."}])
    try:
        await t.open_project("bringup")
        await t.page.wait("document.querySelectorAll('.bb-read input').length === 2 && document.querySelector('.bb-pic canvas')", 15)
        typ = lambda k, v: t.page.js("(() => { const x = document.querySelectorAll('.bb-read input')[%d]; x.value = %s; x.dispatchEvent(new Event('input')); x.dispatchEvent(new Event('change')); return 1; })()" % (k, json.dumps(v)))
        await typ(0, "9")
        await t.page.wait("document.querySelectorAll('.bb-read')[0].classList.contains('pass')", 5)
        await typ(1, "2.41")
        await t.page.wait("document.querySelector('.bb-fault') && document.querySelector('.bb-fault').innerText.includes('+3V3 reads 2.41 V')", 5)
        await t.shot("bench-fault")
        await t.page.wait("document.querySelector('.bb-it.fail')", 5)
        await t.page.js("[...document.querySelectorAll('.bb-foot button')].find((b) => b.textContent.trim() === 'Next').click(); 1")
        await t.page.wait("document.querySelector('.bb-yesno')", 5)
        await t.page.js("document.querySelector('.bb-yesno button').click(); 1")
        await t.page.wait("document.querySelector('.bb-end') && document.querySelector('.bb-end').innerText.includes('1 step out of range')", 5)
        await t.page.js("[...document.querySelectorAll('.bb-end button')].find((b) => b.textContent.includes('Start the next revision')).click(); 1")
        await t.page.wait("document.querySelector('.rv-sug') && document.querySelector('.rv-sug').innerText.includes('expected 3.23 to 3.37 V')", 10)
        await t.page.js("(() => { document.querySelector('.rv-new textarea').value = 'Add a test point on SDA'; [...document.querySelectorAll('.rv-go button')].pop().click(); return 1; })()")
        await t.page.wait("document.querySelectorAll('.rv-it').length === 2 && document.querySelector('.revs h1').innerText === 'Rev B'", 15)
        st = t.s.get(base + "/revisions")
        check(st["open"]["from"] == "A" and [i["source"] for i in st["open"]["items"]] == ["bench", "you"], st)
        await t.shot("next-revision")
    finally:
        for f in ("bring-up.md", "bring-up.json", "revisions.json"):
            try:
                os.remove(os.path.join(root, "docs", f))
            except OSError:
                pass
        from tracewright import respin
        import types
        from tw import env as twenv
        respin.set_rev(types.SimpleNamespace(root=root, tw=twenv.Project(root)), "A")


@test
async def turn_changes_card(t):
    await t.open_project("board")
    await t.page.wait("[...document.querySelectorAll('*')].some((e) => e.__chat)", 10)
    card = {"turn": "T1", "base": "a1", "head": "b2", "files": [["M", "hardware/demo/demo.kicad_pcb"]],
            "board": {"added": ["C12"], "removed": [], "moved": ["J1", "U1"], "tracks": 48, "vias": 6, "routed": ["SDA", "SCL", "VBUS"], "unrouted": [], "outline": False},
            "schematic": {"added": ["C12"], "removed": [], "values": [["R8", "4.7k", "10k"]]}, "docs": ["docs/decisions.md"], "other": []}
    await t.page.js("(() => { const c = [...document.querySelectorAll('*')].find((e) => e.__chat).__chat; c.changesCard(%s, false);"
                    " c.changesCard(Object.assign({}, %s, { turn: 'T2' }), false); return 1; })()" % (json.dumps(card), json.dumps(card)))
    txt = await t.page.js("[...document.querySelectorAll('.changes')].map((e) => e.innerText)")
    check(len(txt) == 2 and "moved J1, U1" in txt[1] and "routed 3 nets" in txt[1] and "48 tracks more, 6 vias more" in txt[1] and "R8 from 4.7k to 10k" in txt[1]
          and "decisions.md" in txt[1], txt)
    check(await t.page.js("document.querySelectorAll('.changes .undo').length") == 1 and
          await t.page.js("!!document.querySelector('.changes[data-turn=T2] .undo')"), "Undo should be on the latest turn only")
    await t.shot("turn-changes")
    await t.page.js("[...document.querySelectorAll('.changes[data-turn=T2] button')].find((b) => b.textContent.includes('Show on board')).click(); 1")
    hl = await t.page.wait("(() => { const v = document.querySelector('.viewer canvas').__view; return v.hl && [...v.hl.refs]; })()", 5)
    check(sorted(hl) == ["C12", "J1", "U1"], hl)


@test
async def plan_usage_in_the_header_and_the_run_monitor(t):
    # the last reading of the plan's limit (tracewright/usage.py): 86 % used, so the chat header says so too
    with open(os.path.join(t.s.home, "plan_usage.json"), "w") as f:
        json.dump({"status": "allowed_warning", "window": "five_hour", "used": 0.86, "resets_at": int(time.time()) + 5400,
                   "at": int(time.time())}, f)
    await t.open_project("board")
    pill = await t.page.wait("(() => { const p = document.querySelector('.chathead .planpill'); return p && !p.hidden && p.innerText; })()", 10)
    check(pill == "86 %", pill)
    tip = await t.page.js("document.querySelector('.chathead .planpill').dataset.tip")
    check(tip.startswith("86 % of the 5-hour limit, resets ") and "share your plan" in tip, tip)
    await t.page.js("(() => { document.querySelector('.mcbtn').click(); return 1; })()")
    meter = await t.page.wait("(() => { const m = document.querySelector('.mc-plan'); return m && !m.hidden && m.innerText; })()", 10)
    check(meter.startswith("86 % of the 5-hour limit, resets ") and "warn" in await t.page.js("document.querySelector('.mc-plan').className"), meter)
    await t.shot("plan-usage")
    await t.page.key("Escape")
    os.remove(os.path.join(t.s.home, "plan_usage.json"))


@test
async def sign_off_before_ordering(t):
    await t.open_project()
    await t.place("checks", "signoff")
    head = await t.page.wait("document.querySelector('.so .page-head') && document.querySelector('.so .page-head').innerText", 10)
    check("Sign-off" in head and ("Not ready" in head or "Ready to sign off" in head), head)
    txt = await t.page.js("document.querySelector('.so').innerText")
    check("Checks" in txt and "Waivers" in txt and "Needs the built board" in txt, txt[:400])
    await t.shot("signoff")
    await t.place("parts", "outputs")
    lock = await t.page.wait("document.querySelector('.or-lock') && document.querySelector('.or-lock').innerText", 10)
    check("Sign the design off first" in lock, lock)
    check(await t.page.js("[...document.querySelectorAll('.or-acts button')].filter((b) => !b.closest('.or-lock')).every((b) => b.disabled)"),
          "order buttons enabled before sign-off")
    await t.shot("order-locked")


@test
async def mentions_point_claude_at_parts_and_nets(t):
    await t.open_project("board")
    await t.page.wait("document.querySelector('.viewer canvas').__view.data", 20)
    ta = "document.querySelector('.composer textarea')"
    await t.page.js(f"{ta}.focus(); 1")
    await t.page.type("Check @U")
    rows = await t.page.wait("[...document.querySelectorAll('.mentions .mrow b')].map((b) => b.textContent).join(',') || null", 10)
    check(rows.split(",")[0].startswith("U"), rows)
    await t.shot("mentions")
    await t.page.key("ArrowDown", code="ArrowDown")
    await t.page.key("Enter", code="Enter")
    val = await t.page.js(f"{ta}.value")
    pick = rows.split(",")[1]
    check(val == f"Check @{pick} ", f"{val!r} (picked {pick})")
    check(await t.page.js("document.querySelector('.mentions').style.display") == "none", "the list stayed open")
    # what the message would carry: the part, where it is, which sheet
    ment = await t.page.js(f"(() => {{ const c = [...document.querySelectorAll('*')].find((e) => e.__chat).__chat; return c.takeMentions({ta}.value); }})()")
    check(len(ment) == 1 and ment[0]["mtype"] == "part" and ment[0]["ref"] == pick and "on the top of the board" in ment[0]["label"], ment)
    # a sent message's mention shows the part when clicked
    await t.page.js("(() => { const c = [...document.querySelectorAll('*')].find((e) => e.__chat).__chat; c.userMsg('Check @%s now', %s); return 1; })()"
                    % (pick, json.dumps(ment)))
    await t.page.click(".msg.user .mention")
    hl = await t.page.wait("(() => { const v = document.querySelector('.viewer canvas').__view; return v.hl && [...v.hl.refs]; })()", 5)
    check(hl == [pick], hl)


@test
async def part_card_without_ask(t):
    await t.open_project("board")
    await t.page.wait("document.querySelector('.viewer canvas').__view.data", 20)
    await t.page.js("document.querySelector('.viewer canvas').__view.ws.select([{ ref: 'U1' }], 'board'); 1")
    card = await t.page.wait("document.querySelector('.in-acts') && document.querySelector('.in-acts').innerText", 15)
    check("Ask" not in card and "Open" in card, card)
    await t.shot("part-card")


# a speech recognizer the test speaks through (headless Chrome has no microphone or speech service)
FAKE_SPEECH = """
window.SpeechRecognition = window.webkitSpeechRecognition = class {
  constructor() { window.__sr = this; this.state = 'new'; }
  start() { this.state = 'on'; setTimeout(() => this.onstart && this.onstart(), 5); }
  stop() { this.state = 'stopped'; setTimeout(() => this.onend && this.onend(), 5); }
  abort() { this.state = 'aborted'; this.onend && this.onend(); }
  say(parts, final) {
    const results = parts.map((t, i) => Object.assign([{ transcript: t }], { isFinal: !!final || i < parts.length - 1 }));
    this.onresult && this.onresult({ results });
  }
};
"""


@test
async def dictation_writes_into_the_message_box(t):
    await t.page.call("Page.addScriptToEvaluateOnNewDocument", source=FAKE_SPEECH)
    await t.page.call("Page.reload")
    await asyncio.sleep(0.5)
    await t.open_project("board")
    await t.page.wait("document.querySelector('.composer .micbtn')", 10)
    ta = "document.querySelector('.composer textarea')"
    await t.page.js(f"{ta}.value = 'Route '; {ta}.dispatchEvent(new Event('input')); 1")
    # a click starts it; words land after what was typed
    await t.page.click(".composer .micbtn")
    await t.page.wait("document.querySelector('.micbtn.rec') && window.__sr && window.__sr.state === 'on'", 5)
    await t.page.js("window.__sr.say(['the USB pair'], false); 1")
    check(await t.page.js(f"{ta}.value") == "Route the USB pair", await t.page.js(f"{ta}.value"))
    await t.page.js("window.__sr.say(['the USB pair', ' first.'], true); 1")
    check(await t.page.js(f"{ta}.value") == "Route the USB pair first.", await t.page.js(f"{ta}.value"))
    await t.page.wait("document.querySelector('.composer-bar').innerText.includes('Listening')", 5)   # the bar says it is listening
    await t.shot("dictation")
    # a second click stops it; the text stays
    await t.page.click(".composer .micbtn")
    await t.page.wait("!document.querySelector('.micbtn.rec')", 5)
    check(await t.page.js(f"{ta}.value") == "Route the USB pair first.", "the dictated text did not stay")
    # Esc while listening drops what was said
    await t.page.click(".composer .micbtn")
    await t.page.wait("window.__sr.state === 'on'", 5)
    await t.page.js("window.__sr.say(['scratch that'], false); 1")
    await t.page.js(f"{ta}.focus(); 1")
    await t.page.key("Escape", code="Escape")
    await t.page.wait("!document.querySelector('.micbtn.rec')", 5)
    check(await t.page.js(f"{ta}.value") == "Route the USB pair first.", f"Esc left: {await t.page.js(ta + '.value')!r}")
    # held down: listens until let go
    box = await t.page.js("(() => { const r = document.querySelector('.composer .micbtn').getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()")
    t0 = time.time()
    await t.page.call("Input.dispatchMouseEvent", type="mouseMoved", x=box[0], y=box[1], timestamp=t0)
    await t.page.call("Input.dispatchMouseEvent", type="mousePressed", x=box[0], y=box[1], button="left", clickCount=1, timestamp=t0)
    await t.page.wait("!!document.querySelector('.micbtn.rec') && window.__sr.state === 'on'", 5)   # listening while held
    await t.page.js("window.__sr.say(['and the power'], true); 1")
    await t.page.call("Input.dispatchMouseEvent", type="mouseReleased", x=box[0], y=box[1], button="left", clickCount=1, timestamp=t0 + 0.9)
    await t.page.wait("!document.querySelector('.micbtn.rec')", 5)
    check(await t.page.js(f"{ta}.value") == "Route the USB pair first. and the power", await t.page.js(f"{ta}.value"))


BV = "document.querySelector('.viewer canvas').__view"


async def board_point(page, wx, wy):
    """Where a board point (mm) is on the page."""
    return await page.js(f"(() => {{ const v = {BV}, r = v.canvas.getBoundingClientRect(), [sx, sy] = v.toScreen({wx}, {wy}); return [r.left + sx, r.top + sy]; }})()")


async def board_drag(page, a, b, steps=10):
    """A press at board point a, a drag to b, a release (board mm)."""
    (x0, y0), (x1, y1) = await board_point(page, *a), await board_point(page, *b)
    await page.call("Input.dispatchMouseEvent", type="mouseMoved", x=x0, y=y0)
    await page.call("Input.dispatchMouseEvent", type="mousePressed", x=x0, y=y0, button="left", clickCount=1)
    for i in range(1, steps + 1):
        await page.call("Input.dispatchMouseEvent", type="mouseMoved", x=x0 + (x1 - x0) * i / steps, y=y0 + (y1 - y0) * i / steps, button="left", buttons=1)
    await page.call("Input.dispatchMouseEvent", type="mouseReleased", x=x1, y=y1, button="left", clickCount=1)


async def settle(page):
    """Wait for the board view's camera to stop moving (it flies to what is found or picked)."""
    last = None
    for _ in range(40):
        cam = await page.js(f"[{BV}.scale, {BV}.ox, {BV}.oy].map((v) => Math.round(v * 100))")
        if cam == last:
            return
        last = cam
        await asyncio.sleep(0.12)


async def board_click(page, wx, wy):
    await page.mouse(*(await board_point(page, wx, wy)))


@test
async def board_editor_moves_routes_and_undoes(t):
    """Editing in the board view: a part dragged 2 mm (saved to the board, one undo step) and put back with ⌘Z; a net's
    copper deleted and routed again with the route tool, pad to pad, round everything in the way; a keep-out drawn,
    picked by its edge and deleted; the board as it was at the end."""
    base = f"api/projects/{t.pid}/board"
    await t.open_project("board")
    await t.page.wait(f"{BV} && {BV}.data && {BV}.data.footprints.length", 30)
    await t.page.click(".tbtn.editbtn")
    await t.page.wait("document.querySelector('.editbar .tbtn') && document.querySelector('.viewer.editing')", 5)
    await t.shot("board-edit-bar")
    board = lambda: t.s.get(base)
    fp = lambda b, ref: next(f for f in b["footprints"] if f["ref"] == ref)
    b0 = board()
    c4 = fp(b0, "C4")
    cx, cy = (c4["bbox"][0] + c4["bbox"][2]) / 2, (c4["bbox"][1] + c4["bbox"][3]) / 2
    # 1. C4 found and picked, then dragged 2 mm to the right (from its middle, where a track runs over it)
    await t.page.click(".findbox input")
    await t.page.type("C4")
    await t.page.wait("document.querySelector('.findres .fr')", 5)
    await t.page.key("Enter", "Enter")
    await t.page.wait(f"{BV}.sel.has('C4')", 5)
    await settle(t.page)
    await board_drag(t.page, (cx, cy), (cx + 2, cy))
    await t.page.wait(f"!document.querySelector('.estat .spinner')", 20)
    for _ in range(50):
        moved = fp(board(), "C4")
        if abs(moved["x"] - (c4["x"] + 2)) < 0.05:
            break
        await asyncio.sleep(0.2)
    check(abs(moved["x"] - (c4["x"] + 2)) < 0.05 and abs(moved["y"] - c4["y"]) < 0.05, f"C4 at {moved['x']}, {moved['y']}, wanted {c4['x'] + 2}, {c4['y']}")
    h = t.s.get(base + "/history")
    check(h["undo"] == 1 and h["undo_label"] == "Move C4", h)
    # 2. ⌘Z puts it back
    await t.page.wait(f"{BV}.data && Math.abs({BV}.byRef.C4.x - {c4['x'] + 2}) < 0.05", 10)
    await t.page.key("z", "KeyZ", modifiers=4)
    for _ in range(50):
        back = fp(board(), "C4")
        if abs(back["x"] - c4["x"]) < 0.01:
            break
        await asyncio.sleep(0.2)
    check(abs(back["x"] - c4["x"]) < 0.01, f"undo left C4 at {back['x']}")
    await t.page.key("f", "KeyF", text="f")                                          # the whole board in view
    await settle(t.page)
    # 3. a two-pad net's copper deleted, then routed again in the view
    pads = {}
    for f in b0["footprints"]:
        for pd in f["pads"]:
            if pd["net"] and "F.Cu" in pd["l"]:
                pads.setdefault(pd["net"], []).append((f["ref"], pd))
    net = next(n for n in ("/MCU/PB3_USB_N", "/MCU/PB4_USB_P") if len(pads.get(n, [])) == 2)
    (ra, pa), (rb, pb) = pads[net]
    t.s.post(base + "/edit", {"ops": [{"op": "delete", "nets": [net]}], "label": "Clear " + net})
    await t.page.wait(f"{BV}.data && !{BV}.data.tracks.some((x) => x[6] === {json.dumps(net)})", 15)
    rats = [l for l in board()["ratsnest"] if l[4] == net]
    check(rats, f"no ratsnest line for {net} with its tracks gone")
    await t.page.key("x", "KeyX", text="x")
    await t.page.wait("document.querySelector('.editbar .tbtn.on') && " + BV + ".ed.tool === 'route'", 5)
    await board_click(t.page, pa["x"], pa["y"])
    await t.page.wait(f"{BV}.ed.route && {BV}.ed.route.net === {json.dumps(net)}", 5)
    (sx, sy) = await board_point(t.page, pb["x"], pb["y"])
    await t.page.call("Input.dispatchMouseEvent", type="mouseMoved", x=sx, y=sy)
    await t.page.wait(f"{BV}.ed.route && {BV}.ed.route.preview && !{BV}.ed.route.blocked", 10)
    await t.shot("board-edit-route")
    await t.page.mouse(sx, sy)
    for _ in range(60):
        b1 = board()
        if any(x[6] == net for x in b1["tracks"]) and not any(l[4] == net for l in b1["ratsnest"] or []):
            break
        await asyncio.sleep(0.25)
    check(any(x[6] == net for x in b1["tracks"]), f"{net} was not routed again")
    check(not any(l[4] == net for l in b1["ratsnest"] or []), f"{net} still has a ratsnest line: {[l for l in b1['ratsnest'] if l[4] == net]}")
    # 4. a keep-out in a corner of the board, picked by its edge, then deleted
    bb = b0["bbox"]
    k0 = [bb[0] + 3, bb[1] + 3]
    corners = [k0, [k0[0] + 3, k0[1]], [k0[0] + 3, k0[1] + 2]]
    await t.page.key("Escape", "Escape")
    await t.page.key("k", "KeyK", text="k")
    for c in corners:
        await board_click(t.page, *c)
    await t.page.key("Enter", "Enter")
    await t.page.wait("document.querySelector('.epop')", 5)
    await t.shot("board-edit-keepout")
    await t.page.js("[...document.querySelectorAll('.epop button')].find((b) => b.textContent.includes('Add the keep-out')).click(); 1")
    n0 = len([z for z in b0["zones"] if z["rule"]])
    for _ in range(60):
        b2 = board()
        if len([z for z in b2["zones"] if z["rule"]]) == n0 + 1:
            break
        await asyncio.sleep(0.25)
    ko = [z for z in b2["zones"] if z["rule"] and z["name"] == "Keep-out"]
    check(ko and ko[0]["ko"]["tracks"], f"no keep-out drawn: {[z['name'] for z in b2['zones'] if z['rule']]}")
    await t.page.wait(f"{BV}.data.zones.some((z) => z.id === {json.dumps(ko[0]['id'])})", 10)
    await t.page.key("Escape", "Escape")
    await board_click(t.page, (corners[0][0] + corners[1][0]) / 2, corners[0][1])         # the middle of its top edge
    await t.page.wait(f"{BV}.ed.items.has('z:' + {json.dumps(ko[0]['id'])})", 5)
    await t.page.key("Delete", "Delete")
    for _ in range(60):
        b3 = board()
        if not any(z["id"] == ko[0]["id"] for z in b3["zones"]):
            break
        await asyncio.sleep(0.25)
    check(not any(z["id"] == ko[0]["id"] for z in b3["zones"]), "the keep-out was not deleted")
    # back to the board as it was
    for _ in range(20):
        h = t.s.get(base + "/history")
        if not h["undo"]:
            break
        t.s.post(base + "/undo")
    end = board()
    check(len(end["tracks"]) == len(b0["tracks"]) and len(end["zones"]) == len(b0["zones"]), "undoing everything did not give the board back")
    await t.page.click(".tbtn.editbtn")


@test
async def flags_are_threads_with_drawings(t):
    """A flag drawn as a route sketch and asked as a question: the sketch shows on the board and is saved with the
    flag; Claude's disagreement turns it red with its reasons in the thread; Do it anyway sends it back open."""
    base = f"api/projects/{t.pid}/review"
    await t.open_project("board")
    await t.page.wait(f"{BV} && {BV}.data && {BV}.data.footprints.length", 30)
    await t.page.key("f", "KeyF", text="f")
    await settle(t.page)
    await t.page.key("c", "KeyC", text="c")
    await t.page.wait("document.querySelector('.vhint .fmodes')", 5)
    await t.page.js("[...document.querySelectorAll('.vhint .fmodes .tbtn')][3].click(); 1")             # the route sketch
    bb = (await t.page.js(f"{BV}.data.bbox"))
    pts = [(bb[0] + 12, bb[1] + 8), (bb[0] + 20, bb[1] + 8), (bb[0] + 20, bb[1] + 14)]
    for x, y in pts:
        await board_click(t.page, x, y)
    await t.page.wait("document.querySelectorAll('.flagmarks .fmark.route circle').length === 3", 5)
    await t.page.key("Enter", "Enter")
    await t.page.wait("document.querySelector('.flag-editor .fe-ask')", 5)
    chips = await t.page.js("[...document.querySelectorAll('.flag-editor .fe-ctx .ctx')].map((c) => c.textContent).join('|')")
    check("route sketch" in chips, chips)
    await t.page.js("[...document.querySelectorAll('.flag-editor .fe-ask button')].find((b) => b.textContent === 'Ask first').click(); 1")
    await t.page.js("const ta = document.querySelector('.flag-editor textarea'); ta.value = 'Would this way keep the pair away from the crystal?'; 1")
    await t.shot("flag-route-sketch")
    await t.page.js("[...document.querySelectorAll('.flag-editor button')].find((b) => b.textContent === 'Add flag').click(); 1")
    for _ in range(40):
        fl = t.s.get(base)["flags"]
        if fl:
            break
        await asyncio.sleep(0.2)
    f = fl[-1]
    check(f["ask"] == "question" and f["marks"] and f["marks"][0]["t"] == "route" and len(f["marks"][0]["p"]) == 3, f)
    await t.page.wait("document.querySelectorAll('.flagmarks .fmark.route.open').length === 1", 5)
    # Claude disagrees (written as its review tool would)
    root = t.s.demo["root"]
    path = os.path.join(root, ".tracewright", "review.json")
    d = json.load(open(path))
    for x in d["flags"]:
        if x["id"] == f["id"]:
            x["status"] = "declined"; x["resolved_by"] = "claude"; x["resolution"] = "It would pass right over the crystal's guard ring."
            x["thread"].append({"who": "claude", "text": x["resolution"], "at": "2026-10-01T09:00:00", "outcome": "declined"})
    json.dump(d, open(path, "w"))
    await t.page.js(f"{BV}.ws.review.load(); 1")
    await t.page.wait(f"document.querySelector('.fpin.declined')", 5)
    await t.page.click(".fpin.declined")
    await t.page.wait("document.querySelector('.flag-editor .fe-thread .fe-msg.claude.declined')", 5)
    say = await t.page.js("document.querySelector('.flag-editor .fe-msg.claude .fe-say').textContent")
    check("guard ring" in say, say)
    await t.shot("flag-thread-declined")
    await t.page.js("[...document.querySelectorAll('.flag-editor button')].find((b) => b.textContent.includes('Do it anyway')).click(); 1")
    for _ in range(40):
        g = next(x for x in t.s.get(base)["flags"] if x["id"] == f["id"])
        if g["status"] == "open":
            break
        await asyncio.sleep(0.2)
    check(g["status"] == "open" and g["thread"][-1].get("anyway"), g)
    await t.page.key("Escape", "Escape")
    req = urllib.request.Request(t.s.url + f"{base}/{f['id']}", method="DELETE", headers={"Origin": t.s.url.rstrip("/")})
    urllib.request.urlopen(req, timeout=30).read()


@test
async def needs_your_ok_list_in_review(t):
    """What a run went ahead with shows at the top of the Review panel: Keep marks it kept; an asked change has
    Approve and Decline instead."""
    root = t.s.demo["root"]
    os.makedirs(os.path.join(root, ".tracewright"), exist_ok=True)
    path = os.path.join(root, ".tracewright", "approvals.json")
    with open(path, "w") as f:
        json.dump({"next": 3, "items": [
            {"id": "A1", "kind": "floorplan", "group": "confirm", "title": "J1 (connector) moved", "ref": "J1", "status": "pending",
             "detail": "Its place was agreed with the floorplan.", "at": "2026-10-01T09:00:00", "from": [103.675, 117.5, -90, "F"]},
            {"id": "A2", "kind": "limits", "group": "ask", "title": "Change the agreed limits: largest board 50 × 35 -> 60 × 40",
             "status": "pending", "agreed": {"max_size_mm": [50, 35]}, "proposed": {"max_size_mm": [60, 40]}, "at": "2026-10-01T09:00:00"}]}, f)
    try:
        await t.open_project("board")
        await t.page.wait(f"!!({BV} && {BV}.ws)", 30)
        await t.page.js(f"{BV}.ws.approvals.load(); {BV}.ws.toggleReview(true); 1")
        await t.page.wait("document.querySelector('.drawer .oklist .ok-row')", 10)
        txt = await t.page.js("document.querySelector('.drawer .oklist').innerText")
        check("Needs your OK (2)" in txt and "J1 (connector) moved" in txt and "Approve" in txt and "Keep" in txt, txt)
        await t.shot("needs-your-ok")
        await t.page.js("[...document.querySelectorAll('.drawer .ok-row')][0].querySelector('.btn.primary').click(); 1")
        for _ in range(40):
            items = t.s.get(f"api/projects/{t.pid}/approvals")["items"]
            if items[0]["status"] == "kept":
                break
            await asyncio.sleep(0.2)
        check(items[0]["status"] == "kept", items[0])
        await t.page.wait("document.querySelector('.drawer .oklist') && document.querySelector('.drawer .oklist').innerText.includes('Needs your OK (1)')", 5)
    finally:
        os.remove(path)
        await t.page.js(f"{BV}.ws.toggleReview(false); 1")


@test
async def suggested_layout_as_ghosts(t):
    """Claude's suggested layout shows as numbered ghosts on the floorplan with each move's reason; leaving one out
    and taking the rest moves only those."""
    root = t.s.demo["root"]
    cfgp = os.path.join(root, "tracewright.json")
    before = open(cfgp).read()
    cfg = json.loads(before)
    cfg["start"] = {"mode": "guided", "phase": "ready"}
    with open(cfgp, "w") as f:
        json.dump(cfg, f, indent=1)
    cvp = os.path.join(root, ".tracewright", "canvas.json")
    os.makedirs(os.path.dirname(cvp), exist_ok=True)
    with open(cvp, "w") as f:
        json.dump({"floorplan": DEMO_FLOORPLAN, "proposal": {"asked": 1, "notes": ["MCU nearer the top"], "ready": 2, "summary": "Shorter runs.",
                   "moves": [{"id": "mcu", "x": 30, "y": 10, "why": "near the top, as asked"}, {"id": "power", "x": 14, "y": 22, "why": "beside the USB"}],
                   "replies": [{"note": 1, "text": "Moved it up 6 mm.", "outcome": "followed"}]}}, f)
    try:
        await t.page.goto(t.s.url + f"#/p/{t.pid}")
        await plan_step(t.page, "floorplan", "document.querySelectorAll('.fp-svg .fp-ghost').length === 2")
        txt = await t.page.js("document.querySelector('.gd-suggest').innerText")
        check("near the top, as asked" in txt and "Followed: Moved it up 6 mm." in txt and "Take all of it" in txt, txt)
        await t.shot("suggested-layout")
        await t.page.js("document.querySelectorAll('.gd-sg input')[1].click(); 1")                      # leave the power block out
        await t.page.wait("[...document.querySelectorAll('.gd-sgacts .btn.primary')].some((b) => b.textContent === 'Take 1 of 2')", 5)
        await t.page.js("[...document.querySelectorAll('.gd-sgacts .btn.primary')].find((b) => b.textContent === 'Take 1 of 2').click(); 1")
        for _ in range(40):
            fp = t.s.get(f"api/projects/{t.pid}/canvas")["floorplan"]
            mcu = next(i for i in fp["items"] if i["id"] == "mcu")
            if mcu["y"] == 10:
                break
            await asyncio.sleep(0.2)
        pw = next(i for i in fp["items"] if i["id"] == "power")
        check(mcu["y"] == 10 and mcu.get("moved") and pw["y"] == 26, (mcu, pw))
    finally:
        with open(cfgp, "w") as f:
            f.write(before)
        os.remove(cvp)


@test
async def placement_suggestion_on_the_board(t):
    """Claude's suggested placement shows on the board as numbered ghosts with a list to take from; taking one moves
    that part only (an undoable edit)."""
    root = t.s.demo["root"]
    b = t.s.get(f"api/projects/{t.pid}/board")
    fp = {f["ref"]: f for f in b["footprints"]}
    c3, c4 = fp["C3"], fp["C4"]
    path = os.path.join(root, ".tracewright", "board_proposal.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump({"asked": 1, "ready": 2, "notes": ["Decoupling right at U2"], "refs": ["C3", "C4"], "summary": "Tighter decoupling.",
                   "moves": [{"ref": "C3", "x": c3["x"] + 1.5, "y": c3["y"], "rot": c3["a"], "side": "F", "why": "next to U2 pin 8"},
                             {"ref": "C4", "x": c4["x"], "y": c4["y"] + 1.5, "rot": c4["a"], "side": "F", "why": "shorter GND return"}],
                   "replies": [{"note": 1, "text": "Both within 1 mm.", "outcome": "followed"}]}, f)
    try:
        await t.open_project("board")
        await t.page.wait(f"!!({BV} && {BV}.data && {BV}.ed.proposal)", 30)
        await t.page.wait("document.querySelector('.eprop .epr-row')", 10)
        txt = await t.page.js("document.querySelector('.eprop').innerText")
        check("next to U2 pin 8" in txt and "Followed: Both within 1 mm." in txt and "Take all of it" in txt, txt)
        await t.shot("placement-suggestion")
        await t.page.js("document.querySelectorAll('.eprop .epr-row input')[1].click(); 1")
        await t.page.wait("[...document.querySelectorAll('.eprop .btn.primary')].some((b) => b.textContent === 'Take 1 of 2')", 5)
        await t.page.js("[...document.querySelectorAll('.eprop .btn.primary')].find((b) => b.textContent === 'Take 1 of 2').click(); 1")
        for _ in range(50):
            now = {f["ref"]: f for f in t.s.get(f"api/projects/{t.pid}/board")["footprints"]}
            if abs(now["C3"]["x"] - (c3["x"] + 1.5)) < 0.01:
                break
            await asyncio.sleep(0.2)
        check(abs(now["C3"]["x"] - (c3["x"] + 1.5)) < 0.01 and abs(now["C4"]["y"] - c4["y"]) < 0.01, (now["C3"]["x"], now["C4"]["y"]))
        h = t.s.get(f"api/projects/{t.pid}/board/history")
        check(h["undo"] >= 1 and "suggested placement" in h["undo_label"], h)
    finally:
        t.s.post(f"api/projects/{t.pid}/board/proposal", {"action": "dismiss"})
        for _ in range(5):
            if not t.s.get(f"api/projects/{t.pid}/board/history")["undo"]:
                break
            t.s.post(f"api/projects/{t.pid}/board/undo")


@test
async def board_editor_routes_a_pair_and_tunes_a_length(t):
    """A differential pair routed together from its connector: both halves side by side at the pair's pitch; and a
    track lengthened by a meander to the length asked for."""
    base = f"api/projects/{t.pid}/board"
    b0 = t.s.get(base)
    nets = [n for n in b0["nets"] if n.split("/")[-1] in ("USB_D_P", "USB_D_N")]
    check(len(nets) == 2, nets)
    t.s.post(base + "/edit", {"ops": [{"op": "delete", "nets": nets}], "label": "Clear the USB pair"})
    try:
        await t.open_project("board")
        await t.page.wait(f"!!({BV} && {BV}.data && {BV}.netKinds && Object.keys({BV}.netKinds).length)", 30)
        await t.page.wait(f"!{BV}.data.tracks.some((x) => {json.dumps(nets)}.includes(x[6]))", 15)
        await t.page.key("f", "KeyF", text="f")
        await settle(t.page)
        await t.page.click(".tbtn.editbtn")
        await t.page.key("x", "KeyX", text="x")
        j1 = next(f for f in b0["footprints"] if f["ref"] == "J1")
        pd = next(p for p in j1["pads"] if p["net"] == nets[0] and "F.Cu" in p["l"])
        await board_click(t.page, pd["x"], pd["y"])
        await t.page.wait(f"!!({BV}.ed.route && {BV}.ed.route.pair)", 5)
        check(await t.page.js(f"{BV}.ed.route.pair.net") == nets[1], "the pair's other half was not found")
        tx, ty = pd["x"] + 3, pd["y"]                       # a clear spot east of the connector
        sx, sy = await board_point(t.page, tx, ty)
        await t.page.call("Input.dispatchMouseEvent", type="mouseMoved", x=sx, y=sy)
        await t.page.wait(f"!!({BV}.ed.route.halves && !{BV}.ed.route.blocked)", 10)
        await t.shot("board-edit-pair")
        await t.page.mouse(sx, sy)
        await t.page.key("Enter", "Enter")
        for _ in range(60):
            b1 = t.s.get(base)
            got = {n: [x for x in b1["tracks"] if x[6] == n] for n in nets}
            if all(got.values()):
                break
            await asyncio.sleep(0.25)
        check(all(got.values()), f"the pair was not routed: {[(n, len(v)) for n, v in got.items()]}")
        # the halves run side by side: their longest segments are parallel at the pair's pitch
        import math
        la = max(got[nets[0]], key=lambda x: math.hypot(x[2] - x[0], x[3] - x[1]))
        lb = max(got[nets[1]], key=lambda x: math.hypot(x[2] - x[0], x[3] - x[1]))
        da = (la[2] - la[0], la[3] - la[1]); db = (lb[2] - lb[0], lb[3] - lb[1])
        cross = abs(da[0] * db[1] - da[1] * db[0]) / (math.hypot(*da) * math.hypot(*db))
        check(cross < 0.02, f"the halves are not parallel ({cross:.3f})")
        # tune: the longest straight run on the board, 2 mm longer
        await t.page.key("Escape", "Escape")
        await t.page.key("t", "KeyT", text="t")
        cand = max((x for x in b1["tracks"] if len(x) == 7 and x[6] not in nets and x[5] == "F.Cu"), key=lambda x: math.hypot(x[2] - x[0], x[3] - x[1]))
        net = cand[6]
        before = sum(math.hypot(x[2] - x[0], x[3] - x[1]) for x in b1["tracks"] if x[6] == net)
        await board_click(t.page, (cand[0] + cand[2]) / 2, (cand[1] + cand[3]) / 2)
        await t.page.wait("document.querySelector('.epop input.einp')", 5)
        await t.page.js(f"const i = document.querySelector('.epop input.einp'); i.value = '{before + 2:.3f}'; 1")
        await t.page.js("[...document.querySelectorAll('.epop button')].find((b) => b.textContent === 'Tune it').click(); 1")
        for _ in range(60):
            b2 = t.s.get(base)
            after = sum(math.hypot(x[2] - x[0], x[3] - x[1]) for x in b2["tracks"] if x[6] == net)
            if after > before + 0.5:
                break
            await asyncio.sleep(0.25)
        check(abs(after - (before + 2)) < 0.05, f"{net}: {before:.3f} -> {after:.3f}, wanted {before + 2:.3f}")
        await t.shot("board-edit-tuned")
    finally:
        for _ in range(10):
            if not t.s.get(base + "/history")["undo"]:
                break
            t.s.post(base + "/undo")


@test
async def board_pair_says_its_skew_budget_and_tunes_within_it(t):
    """A differential pair picked on the board says how far apart its halves are and the budget the checks hold it to
    (the demo's USB pair: full speed, 10 mm), in the selection bar and in the spotlight card; the tune popup says it too
    and offers the other half's length, and tuning the shorter half to it leaves the pair within 0.15 mm (MIPI's
    budget, the tightest)."""
    import math
    base = f"api/projects/{t.pid}/board"
    b0 = t.s.get(base)
    nets = sorted(n for n in b0["nets"] if n.split("/")[-1] in ("USB_D_P", "USB_D_N"))
    check(len(nets) == 2 and all(len(x) == 7 for x in b0["tracks"] if x[6] in nets), nets)
    length = lambda b, n: sum(math.hypot(x[2] - x[0], x[3] - x[1]) for x in b["tracks"] if x[6] == n)
    la = {n: length(b0, n) for n in nets}
    if abs(la[nets[0]] - la[nets[1]]) < 0.5:               # matched as routed: a jog in the outer half's long run parts them
        out = min(nets, key=lambda n: min(min(x[1], x[3]) for x in b0["tracks"] if x[6] == n))
        x0, y0, x1, y1, w, layer, _ = max((x for x in b0["tracks"] if x[6] == out and abs(x[1] - x[3]) < 1e-3), key=lambda x: abs(x[2] - x[0]))
        x0, x1 = sorted((x0, x1))
        m, up = (x0 + x1) / 2, 0.8
        pts = [(x0, y0), (m - 2, y0), (m - 2 + up, y0 - up), (m + 2 - up, y0 - up), (m + 2, y0), (x1, y0)]
        pts[2:4] = [(m - 2, y0 - up), (m + 2, y0 - up)]
        t.s.post(base + "/edit", {"label": "A jog", "ops": [{"op": "delete", "nets": [out], "kinds": ["track"], "region": [x0 - 0.05, y0 - 0.1, x1 + 0.05, y0 + 0.1]},
            {"op": "tracks", "items": [{"net": out, "layer": layer if isinstance(layer, str) else b0["copper"][layer], "a": list(a), "b": list(b), "w": w} for a, b in zip(pts, pts[1:])]}]})
        b0 = t.s.get(base)
        la = {n: length(b0, n) for n in nets}
    short_net, long_net = sorted(nets, key=la.get)
    skew0 = abs(la[nets[0]] - la[nets[1]])
    check(skew0 > 0.3, f"the demo's pair is already matched ({skew0:.3f} mm): nothing to tune")
    # a point on the short half's longest straight run, clear of every part (a click there picks the track, not a part)
    run = max((x for x in b0["tracks"] if x[6] == short_net), key=lambda x: math.hypot(x[2] - x[0], x[3] - x[1]))
    inside = lambda q: any(f["bbox"][0] - 0.3 <= q[0] <= f["bbox"][2] + 0.3 and f["bbox"][1] - 0.3 <= q[1] <= f["bbox"][3] + 0.3 for f in b0["footprints"])
    pts = [(run[0] + (run[2] - run[0]) * u, run[1] + (run[3] - run[1]) * u) for u in (0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8)]
    px, py = next((q for q in pts if not inside(q)), pts[0])
    try:
        await t.open_project("board")
        await t.page.wait(f"!!({BV} && {BV}.data && {BV}.netKinds && Object.keys({BV}.netKinds).length)", 30)
        await t.page.js(f"{BV}.setPanel('layers'); 1")
        await t.page.key("f", "KeyF", text="f")
        await settle(t.page)
        await board_click(t.page, px, py)
        await t.page.wait("document.querySelector('.selbar .pairtol')", 5)
        bar = await t.page.js("document.querySelector('.selbar .pairtol').textContent")
        check(bar == f"Skew {skew0:.2f} mm, allowed 10 mm (USB full speed)", bar)
        await t.page.click(".ltabs button[data-panel=copper]")
        await board_click(t.page, px, py)
        await t.page.wait("document.querySelector('.spotcard .pairtol')", 5)
        card = await t.page.js("document.querySelector('.spotcard .pairtol').innerText")
        check(f"USB_D_P {la[nets[1]]:.2f} mm · USB_D_N {la[nets[0]]:.2f} mm" in card and f"Skew {skew0:.2f} mm, allowed 10 mm (USB full speed)" in card, card)
        await t.shot("board-pair-skew")
        await t.page.js(f"{BV}.setSpot(null); {BV}.setPanel('layers'); 1")
        await t.page.click(".tbtn.editbtn")
        await t.page.key("t", "KeyT", text="t")
        await board_click(t.page, px, py)
        await t.page.wait("document.querySelector('.epop input.einp')", 5)
        pop = await t.page.js("document.querySelector('.epop .pairtol').innerText")
        check(f"{round(skew0, 3):g} of 10 mm allowed (USB full speed)" in pop.replace("\n", " "), pop)
        want = await t.page.js("document.querySelector('.epop input.einp').value")
        check(want == f"{la[long_net]:.2f}", f"the popup offers {want}, the other half is {la[long_net]:.3f} mm")
        await t.shot("board-pair-tune")
        await t.page.js("[...document.querySelectorAll('.epop button')].find((b) => b.textContent === 'Tune it').click(); 1")
        for _ in range(60):
            b1 = t.s.get(base)
            if length(b1, short_net) > la[short_net] + 0.3:
                break
            await asyncio.sleep(0.25)
        skew1 = abs(length(b1, nets[0]) - length(b1, nets[1]))
        check(skew1 <= 0.15, f"after tuning {short_net.split('/')[-1]}: skew {skew1:.3f} mm (was {skew0:.3f})")
        await t.page.wait(f"{BV}.pairInfo({json.dumps(short_net)}).skew < 0.15", 10)
    finally:
        for _ in range(5):
            if not t.s.get(base + "/history")["undo"]:
                break
            t.s.post(base + "/undo")


@test
async def second_opinion_card(t):
    """A second opinion's concerns show under the run in the chat; Ask Claude about these puts them in the message
    box for the user to send (or not)."""
    await t.open_project("board")
    await t.page.wait(f"!!({BV} && {BV}.ws && {BV}.ws.chat)", 30)
    await t.page.js(f"""(() => {{ const ws = {BV}.ws; ws.ev.emit("agent.review", {{ turn: "T1", state: "running" }});
        ws.ev.emit("agent.review", {{ turn: "T1", state: "done", cost: 0.03, concerns: [{{ what: "R8 raised to 10k", why: "the I2C rise time at 400 kHz", where: "R8" }}] }}); return 1; }})()""")
    await t.page.wait("document.querySelector('.review2.card2 .r2-list li')", 5)
    check(await t.page.js("document.querySelectorAll('.review2').length") == 1, "the reading line was not replaced by the verdict")
    await t.page.js("document.querySelector('.review2 .r2-acts .btn').click(); 1")
    val = await t.page.js("document.querySelector('.composer textarea').value")
    check("R8 raised to 10k (R8): the I2C rise time" in val, val)
    await t.shot("second-opinion")
    await t.page.js("document.querySelector('.composer textarea').value = ''; 1")


@test
async def simulation_under_docs_and_in_signoff(t):
    """A simulation Claude kept (docs/sim) is listed under Docs > Simulations with its verdict: the plot, the pass
    criterion's PASS line, each probe's values and the netlist; the sign-off page's evidence opens it."""
    root = t.s.demo["root"]
    cfgp = os.path.join(root, "tracewright.json")
    before = open(cfgp).read()
    d = os.path.join(root, "docs", "sim")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "sense-filter.cir"), "w") as f:
        f.write("lowpass\nV1 in 0 AC 1\nR1 in out 1k\nC1 out 0 100n\n.ac dec 50 10 1meg\n.end\n")
    with open(os.path.join(d, "sense-filter.json"), "w") as f:
        json.dump({"name": "sense-filter", "title": "Battery sense RC filter", "probes": ["v(out)"], "requirement": "r1",
                   "criteria": {"probe": "v(out)", "corner": {"min": 1000, "max": 2000}}}, f)
    cfg = json.loads(before)
    cfg["evidence"] = [{"req": "r1", "kind": "sim", "label": "Battery sense RC filter", "ref": "docs/sim/sense-filter.cir", "status": "open"}]
    with open(cfgp, "w") as f:
        json.dump(cfg, f, indent=1)
    os.makedirs(os.path.join(root, ".tracewright"), exist_ok=True)
    with open(os.path.join(root, ".tracewright", "canvas.json"), "w") as f:
        json.dump({"requirements": {"items": [{"label": "Battery sense", "value": "filtered, corner 1 to 2 kHz"}]}}, f)
    try:
        info = t.s.post(f"api/projects/{t.pid}/sims/sense-filter", {"action": "run"})
        check(info["status"] == "ok" and info["check"].startswith("PASS: v(out) -3 dB at 15"), info)
        await t.open_project()
        await t.place("project", "docs")
        await t.page.wait("[...document.querySelectorAll('.flist .listhead b')].some((b) => b.textContent === 'Simulations')", 10)
        await t.page.js("[...document.querySelectorAll('.flist .fitem')].find((e) => e.textContent.includes('Battery sense RC filter')).click(); 1")
        await t.page.wait("document.querySelector('.sim-plot') && document.querySelector('.sim-plot').complete && document.querySelector('.sim-plot').naturalWidth > 0", 10)
        await t.page.wait("document.querySelector('.sim-net') && document.querySelector('.sim-net').textContent.includes('.ac dec')", 10)
        got = await t.page.js("""(() => ({ verdict: document.querySelector('.sim-verdict.ok') && document.querySelector('.sim-verdict.ok').innerText,
          tag: document.querySelector('.sim-tag').innerText, rows: [...document.querySelectorAll('.sim-tab tbody tr')].map((r) => r.innerText) }))()""")
        check(got["verdict"] and got["verdict"].startswith("PASS: v(out) -3 dB at 15") and got["tag"].strip() == "Passes", got)
        check(len(got["rows"]) == 1 and "v(out)" in got["rows"][0] and "kHz" in got["rows"][0], got["rows"])
        await t.shot("simulation")
        # the sign-off page: the evidence followed the run, and opens it
        await t.place("checks", "signoff")
        await t.page.wait("[...document.querySelectorAll('.so-evr.link')].some((e) => e.textContent.includes('docs/sim/'))", 10)
        ev = await t.page.js("[...document.querySelectorAll('.so-ev')].map((e) => e.innerText).join(' | ')")
        check("Simulation" in ev and "Battery sense RC filter (PASS: v(out) -3 dB at 15" in ev, ev)
        await t.page.js("[...document.querySelectorAll('.so-evr.link')].find((e) => e.textContent.includes('docs/sim/')).click(); 1")
        await t.page.wait("document.querySelector('.view.on .sim-title') && document.querySelector('.view.on .sim-title').innerText.includes('Battery sense RC filter')", 10)
    finally:
        with open(cfgp, "w") as f:
            f.write(before)
        os.remove(os.path.join(root, ".tracewright", "canvas.json"))
        shutil.rmtree(d, ignore_errors=True)


@test
async def schematic_edits_from_the_card_and_labels(t):
    """A part's card has Edit: the value changed there is written into the schematic; a net label clicked on the
    sheet renames the net; ⌘Z in the schematic view undoes it."""
    root = t.s.demo["root"]
    hw = os.path.join(root, "hardware", "demo")
    files = {f: open(os.path.join(hw, f)).read() for f in os.listdir(hw) if f.endswith(".kicad_sch")}
    try:
        await t.open_project("board")
        await t.page.wait(f"!!({BV} && {BV}.ws)", 30)
        await t.page.js(f"{BV}.ws.show('schematic'); 1")
        SV = f"{BV}.ws.views.schematic"
        await t.page.wait(f"{SV} && {SV}.sheets && {SV}.sheets.length > 0", 20)
        mcu = await t.page.js(f"{SV}.sheets.find((s) => s.file === 'mcu.kicad_sch').name_path")
        await t.page.js(f"{SV}.showSheet({json.dumps(mcu)}); {SV}.toggle('R8'); 1")
        await t.page.wait("[...document.querySelectorAll('.inspector .in-acts button')].some((b) => b.textContent.includes('Edit'))", 15)
        await t.page.js("[...document.querySelectorAll('.inspector .in-acts button')].find((b) => b.textContent.includes('Edit')).click(); 1")
        await t.page.wait("document.querySelector('.modal.pe input')", 5)
        await t.shot("part-edit")
        await t.page.js("""(() => { const i = document.querySelector('.modal.pe input'); i.value = '3.3k'; i.dispatchEvent(new Event('input')); 
          [...document.querySelectorAll('.modal.pe .modal-foot button')].find((b) => b.textContent === 'Save').click(); return 1; })()""")
        # a new value with the old LCSC code: said first, saved on the second press
        await t.page.wait("document.querySelector('.modal.pe .pe-warn') && document.querySelector('.modal.pe .pe-warn').style.display !== 'none'", 5)
        warn = await t.page.js("document.querySelector('.modal.pe .pe-warn').textContent")
        check("C25900 is the part for 4.7k" in warn, warn)
        await t.page.js("[...document.querySelectorAll('.modal.pe .modal-foot button')].find((b) => b.textContent === 'Save anyway').click(); 1")
        await t.page.wait("!document.querySelector('.modal.pe')", 10)
        for _ in range(50):
            if '(property "Value" "3.3k"' in open(os.path.join(hw, "mcu.kicad_sch")).read():
                break
            await asyncio.sleep(0.2)
        check('(property "Value" "3.3k"' in open(os.path.join(hw, "mcu.kicad_sch")).read(), "the value was not written")
        await t.page.wait("document.querySelector('.inspector .in-title') && document.querySelector('.inspector .in-title').textContent.includes('3.3k')", 15)
        # a label on the sheet: rename its net
        await t.page.wait(f"{SV}.cur === {json.dumps(mcu)} && document.querySelector('.sch-label[data-text=\"I2C_SDA\"]')", 15)
        await t.page.js("document.querySelector('.sch-label[data-text=\"I2C_SDA\"]').dispatchEvent(new MouseEvent('click', { bubbles: true })); 1")
        await t.page.wait("document.querySelector('.rn-pop input')", 5)
        await t.shot("rename-net")
        await t.page.js("""(() => { const i = document.querySelector('.rn-pop input'); i.value = 'SDA';
          [...document.querySelectorAll('.rn-pop button')].find((b) => b.textContent === 'Rename').click(); return 1; })()""")
        for _ in range(80):
            if open(os.path.join(hw, "mcu.kicad_sch")).read().count('(label "SDA"') == 2:
                break
            await asyncio.sleep(0.25)
        check(open(os.path.join(hw, "mcu.kicad_sch")).read().count('(label "SDA"') == 2, "the net was not renamed")
        await t.page.wait(f"{SV}.history && {SV}.history.undo >= 2 && !document.querySelector('.rn-pop')", 10)
        # ⌘Z in the schematic view
        await t.page.js("document.activeElement && document.activeElement.blur && document.activeElement.blur(); document.dispatchEvent(new KeyboardEvent('keydown', { key: 'z', metaKey: true, bubbles: true })); 1")
        for _ in range(60):
            if open(os.path.join(hw, "mcu.kicad_sch")).read().count('(label "I2C_SDA"') == 2:
                break
            await asyncio.sleep(0.25)
        check(open(os.path.join(hw, "mcu.kicad_sch")).read().count('(label "I2C_SDA"') == 2, "⌘Z did not undo the rename")
        await t.page.wait(f"{SV}.history && {SV}.history.redo === 1", 10)
        await t.shot("schematic-edited")
    finally:
        for f, txt in files.items():
            with open(os.path.join(hw, f), "w") as fh:
                fh.write(txt)


@test
async def expired_sign_in_card(t):
    """A conversation where Claude's sign-in had expired: each failed turn shows how to sign in again instead of the
    CLI's error as Claude's words, and the last one offers to send the message again."""
    root = t.s.demo["root"]
    d = os.path.join(root, ".tracewright", "sessions")
    os.makedirs(d, exist_ok=True)
    said = "Failed to authenticate: OAuth session expired and could not be refreshed"
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    ask = "Are the orientations of the THT connectors right on JLC's 3D render?"
    recs = [{"kind": "user", "text": "Hello", "turn": "t1", "t": 1.0}, {"kind": "assistant", "text": said, "turn": "t1", "t": 1.1},
            {"kind": "done", "turn": "t1", "cost": 0.0, "is_error": True, "subtype": "success", "t": 1.2},
            {"kind": "user", "text": ask, "turn": "t2", "t": 2.0}, {"kind": "assistant", "text": said, "turn": "t2", "t": 2.1},
            {"kind": "done", "turn": "t2", "cost": 0.0, "is_error": True, "subtype": "success", "t": 2.2}]
    idx = os.path.join(d, "index.json")
    before = open(idx).read() if os.path.exists(idx) else None
    with open(os.path.join(d, "signin0test1.jsonl"), "w") as f:
        f.write("\n".join(json.dumps(r) for r in recs) + "\n")
    with open(idx, "w") as f:
        json.dump([{"sid": "signin0test1", "title": "JLC question", "created": now, "updated": now, "turns": 2, "cost": 0.0}], f)
    try:
        await t.open_project("board")
        await t.page.wait("document.querySelectorAll('.signin').length === 2", 15)
        got = await t.page.js("""(() => ({ cards: [...document.querySelectorAll('.signin')].map((c) => c.innerText),
          again: [...document.querySelectorAll('.signin')].map((c) => [...c.querySelectorAll('button')].some((b) => b.textContent.includes('Send again'))),
          claude: [...document.querySelectorAll('.msgs')].map((m) => m.innerText).join(' ') }))()""")
        check(all("sign in again" in c and "/login" in c and "OAuth session expired" in c for c in got["cards"]), got["cards"])
        check(got["again"] == [False, True], got["again"])
        check(got["claude"].count(said) == 2, "the error should appear only inside the two cards")
        await t.shot("signin-card")
    finally:
        os.remove(os.path.join(d, "signin0test1.jsonl"))
        if before is None:
            os.remove(idx)
        else:
            with open(idx, "w") as f:
                f.write(before)


@test
async def floorplan_solve_and_names(t):
    """A floorplan written badly -- a 2x20 header standing 51 mm into a 40 mm board, blocks on top of each other --
    is solved by the Solve button: the header lies along its edge, nothing is drawn red, and the connectors' names
    never overprint each other; Undo puts it back."""
    root = t.s.demo["root"]
    cfgp = os.path.join(root, "tracewright.json")
    before = open(cfgp).read()
    cfg = json.loads(before)
    cfg["start"] = {"mode": "guided", "phase": "ready"}
    with open(cfgp, "w") as f:
        json.dump(cfg, f, indent=1)
    bad = {"board": {"w": 40, "h": 65, "radius": 1.5},
           "holes": [{"id": f"H{i}", "x": x, "y": y, "d": 2.7} for i, (x, y) in enumerate([(3, 3), (37, 3), (3, 62), (37, 62)])],
           "items": [{"id": "usbc", "label": "USB-C", "ref": "J1", "kind": "connector", "edge": "top", "at": 20, "w": 8.94, "h": 7.35},
                     {"id": "swd", "label": "SWD JST-SH", "ref": "J2", "kind": "connector", "edge": "top", "at": 13, "w": 5.8, "h": 4.3},
                     {"id": "uart", "label": "UART JST-SH", "ref": "J3", "kind": "connector", "edge": "top", "at": 27, "w": 5.8, "h": 4.3},
                     {"id": "hdrL", "label": "GPIO 2x20 left", "ref": "J5", "kind": "connector", "edge": "left", "at": 33, "w": 5.08, "h": 50.8},
                     {"id": "mcu", "label": "RT1176 BGA-289", "kind": "mcu", "x": 20, "y": 24, "w": 16, "h": 16},
                     {"id": "phy", "label": "Ethernet PHY", "kind": "io", "x": 20, "y": 28, "w": 14, "h": 9}], "keepouts": []}
    os.makedirs(os.path.join(root, ".tracewright"), exist_ok=True)
    cvp = os.path.join(root, ".tracewright", "canvas.json")
    with open(cvp, "w") as f:
        json.dump({"floorplan": bad}, f)                   # as Claude might once have written it: not solved
    try:
        await t.page.goto(t.s.url + f"#/p/{t.pid}")
        await plan_step(t.page, "floorplan", "document.querySelector('.fp-svg .fp-board') && document.querySelector('.fp-solve')")
        await asyncio.sleep(0.8)
        check(await t.page.js("document.querySelectorAll('.fp-item.bad').length") >= 2, "the bad plan should show red")
        await t.page.js("document.querySelector('.fp-solve').click(); 1")
        await t.page.wait("document.querySelectorAll('.fp-item.bad').length === 0", 10)
        fp = t.s.get(f"api/projects/{t.pid}/canvas")["floorplan"]
        hdr = next(i for i in fp["items"] if i["id"] == "hdrL")
        check(hdr["rot"] == 90, hdr)
        await t.page.wait("document.querySelector('.fp-solved') && document.querySelector('.fp-solved').textContent.includes('J5 GPIO 2x20 left turned')", 5)
        clash = await t.page.js("""(() => { const b = [...document.querySelectorAll('.fp-cls text')].map((x) => x.getBBox());
          for (let i = 0; i < b.length; i++) for (let j = i + 1; j < b.length; j++) {
            const p = b[i], q = b[j];
            if (p.x < q.x + q.width && q.x < p.x + p.width && p.y < q.y + q.height && q.y < p.y + p.height) return [i, j];
          } return null; })()""")
        check(clash is None, f"connector names overprint: {clash}")
        await t.shot("floorplan-solved")
        # Undo, from the toast
        await t.page.js("[...document.querySelectorAll('#toasts .t-act')].find((b) => b.textContent === 'Undo').click(); 1")
        await t.page.wait("document.querySelectorAll('.fp-item.bad').length >= 2", 10)
    finally:
        with open(cfgp, "w") as f:
            f.write(before)
        os.remove(cvp)


@test
async def header_shows_every_place_at_any_width(t):
    """With Claude at work (the longest header), all seven places can be clicked and the name read, from a wide window to a
    narrow one: the rest gives way a step at a time."""
    await t.open_project("overview")
    await t.page.js("""(() => { const r = document.querySelector('.runpill'); r.classList.add('on');
        r.innerHTML = '<span class="rp-dot"></span><span class="rp-t">Routing the supplies and the pairs</span><span class="rp-n">7 of 9</span><span class="rp-c">12:41</span><button class="rp-stop">x</button>'; return 1; })()""")
    seen = {}
    try:
        for w in (1720, 1440, 1280, 1100, 1000, 900):
            await t.page.call("Emulation.setDeviceMetricsOverride", width=w, height=700, deviceScaleFactor=1, mobile=False)
            await asyncio.sleep(0.4)
            seen[w] = await t.page.js("""(() => { const b = document.querySelector('.topbar').getBoundingClientRect(), hit = (e) => { const r = e.getBoundingClientRect(),
                x = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return e.contains(x) && r.right <= b.right; };
                return { places: [...document.querySelectorAll('.places .tab')].filter(hit).length, stop: hit(document.querySelector('.rp-stop')),
                    name: document.querySelector('.crumbs-top .ellipsis').clientWidth, step: +document.querySelector('.topbar').dataset.fit }; })()""")
    finally:
        await t.page.call("Emulation.clearDeviceMetricsOverride")
    check(all(v["places"] == 7 and v["stop"] and v["name"] >= 60 for v in seen.values()), json.dumps(seen))
    check(seen[1720]["step"] < seen[900]["step"], json.dumps(seen))


@test
async def empty_project_says_what_comes(t):
    """A project with nothing in it yet: each view says so in its own words, with nothing broken behind it (no blank sheet, no
    score for a parts list without parts, no button that cannot work)."""
    p = t.s.post("api/projects", {"name": "Nothing yet", "brief": ""})
    cfg = json.load(open(p["root"] + "/tracewright.json"))
    cfg["start"] = {"mode": "classic", "phase": "started"}
    json.dump(cfg, open(p["root"] + "/tracewright.json", "w"), indent=1)
    want = {"board": "No board yet", "schematic": "No schematic yet", "bom": "No parts yet", "outputs": "No board yet",
            "make": "Nothing to assemble yet", "bringup": "No board yet"}
    for v, text in want.items():
        await t.page.goto(t.s.url + f"#/p/{p['id']}/{v}")
        await t.page.wait(f"[...document.querySelectorAll('.view.on h3')].some((e) => e.innerText === {json.dumps(text)} && e.offsetWidth)", 20)
    check(not await t.page.js("[...document.querySelectorAll('.view.on button')].some((b) => /Generate|Start the layout/.test(b.innerText) && b.offsetWidth)"), "a button that cannot work")
    await t.shot("empty-project")
    await t.page.goto(t.s.url + f"#/p/{p['id']}/rules")
    await t.page.wait("document.querySelectorAll('.rrow').length > 5", 20)
    tall = await t.page.js("Math.max(...[...document.querySelectorAll('.rrow')].slice(0, 8).map((e) => e.offsetHeight))")
    check(tall < 64, f"a rule's row is {tall} px tall")


@test
async def open_in_kicad_up_front(t):
    """Open in KiCad is a clear button in the header (its menu: board, schematic, project, the live link). (Not clicked:
    it would start KiCad.)"""
    await t.open_project("overview")
    await t.page.wait("document.querySelector('.kicadsplit .kicadbtn')", 15)
    txt = await t.page.js("document.querySelector('.kicadsplit .kicadbtn').innerText")
    check("KiCad" in txt, txt)
    await t.page.js("document.querySelector('.kicadsplit .kicadmore').click(); 1")
    await t.page.wait("document.querySelector('.menu')", 5)
    items = await t.page.js("[...document.querySelectorAll('.menu .mi, .menu button, .menu div')].map((e) => e.innerText).join(' | ')")
    check("Board (PCB Editor)" in items and "Schematic (Schematic Editor)" in items, items)
    await t.page.key("Escape")
    await t.shot("open-in-kicad")


@test
async def setup_card_says_what_cannot_work(t):
    """The guided start's canvas leads with what cannot work as set (and what is tight), each with its fix; Start asks
    before going ahead with it unresolved."""
    root = t.s.demo["root"]
    cfgp = os.path.join(root, "tracewright.json")
    before = open(cfgp).read()
    cfg = json.loads(before)
    cfg["start"] = {"mode": "guided", "phase": "ready"}
    cfg["constraints"] = {"layers": 2, "max_height_mm": 5}
    with open(cfgp, "w") as f:
        json.dump(cfg, f, indent=1)
    os.makedirs(os.path.join(root, ".tracewright"), exist_ok=True)
    cvp = os.path.join(root, ".tracewright", "canvas.json")
    with open(cvp, "w") as f:
        json.dump({"plan": {"summary": "A small breakout.", "steps": ["Schematic", "Layout"]},
                   "parts": {"items": [{"role": "MCU", "mpn": "MIMXRT1176DVMAA", "package": "BGA-289 0.8 mm", "qty": 1},
                                       {"role": "GPIO", "mpn": "2x20 pin header", "package": "2.54 mm", "qty": 1}]},
                   "floorplan": {"board": {"w": 40, "h": 40}, "holes": [], "keepouts": [],
                                 "items": [{"id": "long", "label": "2x40 header", "ref": "J9", "edge": "top", "at": 20, "w": 80, "h": 5.08}]}}, f)
    try:
        await t.page.goto(t.s.url + f"#/p/{t.pid}")
        await t.page.wait("document.querySelector('.gd-feas.bad') && document.querySelectorAll('.gd-feas .gd-fz').length >= 3", 20)
        rows = await t.page.js("[...document.querySelectorAll('.gd-fz')].map((r) => r.innerText)")
        check(any("J9 2x40 header does not fit" in r for r in rows) and any("6 layers" in r for r in rows) and any("height limit is 5 mm" in r for r in rows), rows)
        check(all(len(r.splitlines()) >= 3 for r in rows), "each row: what, why, the fix")
        await t.shot("setup-cannot-work")
        await t.page.js("[...document.querySelectorAll('.gd-start button')].find((b) => b.textContent.includes('Start design')).click(); 1")
        await t.page.wait("[...document.querySelectorAll('.modal .btn')].some((b) => b.textContent === 'Start anyway')", 5)
        await t.page.js("[...document.querySelectorAll('.modal .btn')].find((b) => b.textContent === 'Cancel').click(); 1")
    finally:
        with open(cfgp, "w") as f:
            f.write(before)
        os.remove(cvp)


@test
async def design_notes_beside_parts(t):
    """A design note (the reasoning, kept off the sheet) shows as a marker beside its part on the schematic: hover
    shows it, a click opens it; the toolbar hides them; the part's card lists it."""
    root = t.s.demo["root"]
    path = os.path.join(root, "hardware", "demo", "design-notes.json")
    with open(path, "w") as f:
        json.dump({"notes": [{"id": "n1", "anchor": {"ref": "R4"}, "short": "Reset pull-up", "by": "claude",
                              "why": "Holds the ATtiny85 out of reset when nothing drives RESET; the programmer pulls it low."}]}, f)
    try:
        await t.open_project("board")
        await t.page.wait(f"!!({BV} && {BV}.ws)", 30)
        await t.page.js(f"{BV}.ws.show('schematic'); 1")
        SV = f"{BV}.ws.views.schematic"
        await t.page.wait(f"{SV} && {SV}.sheets && {SV}.sheets.length > 0", 20)
        mcu = await t.page.js(f"{SV}.sheets.find((s) => s.symbols.some((y) => y.ref === 'R4')).name_path")
        await t.page.js(f"{SV}.showSheet({json.dumps(mcu)}); 1")
        await t.page.wait("document.querySelector('.sch-note')", 10)
        await t.page.js("document.querySelector('.sch-note').dispatchEvent(new MouseEvent('click', { bubbles: true })); 1")
        await t.page.wait("document.querySelector('.snote-pop') && document.querySelector('.snote-pop').innerText.includes('Holds the ATtiny85')", 5)
        await t.shot("design-note")
        await t.page.key("Escape")
        await t.page.js(f"{SV}.toggleNotes(); 1")
        check(await t.page.js("document.querySelectorAll('.sch-note').length") == 0, "the toggle does not hide the notes")
        await t.page.js(f"{SV}.toggleNotes(); {SV}.toggle('R4'); 1")
        await t.page.wait("document.querySelector('.inspector .in-note') && document.querySelector('.inspector .in-note').innerText.includes('Holds the ATtiny85')", 15)
    finally:
        os.remove(path)


@test
async def placement_panel_why_and_constraints(t):
    """The board's Placement tab: the score and its parts, the stages, why the picked part is where it is, and a
    constraint set from it (listed as yours, dropped with its x)."""
    root = t.s.demo["root"]
    path = os.path.join(root, "hardware", "demo", "placement-plan.json")
    with open(path, "w") as f:
        json.dump({"stages": {"fixed": "2026-10-07T10:00:00"}, "constraints": [],
                   "parts": {"C4": {"why": "Beside U2 pin 8 (VCC), its GND via next to it", "stage": "support", "by": "claude"}}}, f)
    try:
        await t.open_project("board")
        await t.page.wait(f"!!({BV} && {BV}.ws)", 30)
        await t.page.js(f"localStorage.setItem('tw.layers.collapsed', '0'); {BV}.setPanel('placement'); 1")
        await t.page.wait("document.querySelector('.pl-score b') && /\\d/.test(document.querySelector('.pl-score b').textContent)", 20)
        parts = await t.page.js("[...document.querySelectorAll('.pl-part .pl-n')].map((e) => e.textContent)")
        check("Short connections" in parts and "Decoupling at the pins" in parts, parts)
        await t.page.js(f"{BV}.probe(['C4'], 'test'); {BV}.updateSel(); 1")
        await t.page.wait("document.querySelector('.pl-why .pl-t') && document.querySelector('.pl-why .pl-t').textContent.includes('Beside U2 pin 8')", 10)
        await t.shot("placement-panel")
        await t.page.js("[...document.querySelectorAll('.pl-add button')].find((b) => b.textContent === 'At the edge').click(); 1")
        await t.page.wait("[...document.querySelectorAll('.pl-c')].some((c) => c.textContent.includes('C4 at the board edge') && c.textContent.includes('you'))", 10)
        await t.page.js("[...document.querySelectorAll('.pl-c')].find((c) => c.textContent.includes('C4 at the board edge')).querySelector('button').click(); 1")
        await t.page.wait("![...document.querySelectorAll('.pl-c')].some((c) => c.textContent.includes('C4 at the board edge'))", 10)
    finally:
        os.remove(path)
        await t.page.js(f"{BV}.setPanel('layers'); 1")


@test
async def routing_panel_room_and_pairs(t):
    """The board's Routing tab reads whether the board can be routed in its room (the demo: routable, with its busiest
    line) and lists each pair with its skew against the budget the checks hold it to (the demo's USB pair: full speed,
    10 mm); a pair's row puts it in the spotlight."""
    await t.open_project("board")
    await t.page.wait(f"!!({BV} && {BV}.ws)", 30)
    await t.page.js(f"localStorage.setItem('tw.layers.collapsed', '0'); {BV}.setPanel('routing'); 1")
    await t.page.wait("document.querySelector('.dn-rb') && document.querySelector('.pr-row')", 30)
    rb = await t.page.js("document.querySelector('.dn-rb').innerText")
    check("Room to route" in rb and "Routable" in rb and "busiest line" in rb, rb)
    row = await t.page.js("document.querySelector('.pr-row').innerText")
    check("USB_D_P / USB_D_N" in row and "of 10 mm" in row, row)
    await t.shot("routing-room-and-pairs")
    await t.page.js("document.querySelector('.pr-row').click(); 1")
    await t.page.wait(f"{BV}.panel === 'copper' && {BV}.spot && {BV}.spot.endsWith('USB_D_P')", 10)
    await t.page.js(f"{BV}.setPanel('layers'); 1")


@test
async def routing_panel_ways_to_route(t):
    """Board > Routing > Ways to route: copies of the board routed several ways, each row with its open nets, vias,
    length and a picture of its copper, the best marked; Use this takes one (one undo step)."""
    try:
        await t.open_project("board")
        await t.page.wait(f"!!({BV} && {BV}.ws)", 30)
        await t.page.js(f"localStorage.setItem('tw.layers.collapsed', '0'); {BV}.setPanel('routing'); 1")
        await t.page.wait("[...document.querySelectorAll('.pl-h')].some((x) => x.textContent.includes('Ways to route'))", 30)
        await t.page.js("[...document.querySelectorAll('.pl-h')].find((x) => x.textContent.includes('Ways to route'))"
                        ".querySelector('button').click(); 1")
        await t.page.wait("document.querySelectorAll('.cand').length >= 2 && !document.querySelector('.pl-h button[disabled]')", 400)
        rows = await t.page.js("[...document.querySelectorAll('.cand')].map((c) => c.innerText)")
        check(any("Planned" in r for r in rows) and any("vias" in r for r in rows), rows)
        check(await t.page.js("!!document.querySelector('.cand.best')"), "no best way marked")
        check(await t.page.js("[...document.querySelectorAll('.cand-pic')].every((i) => i.complete && i.naturalWidth > 0)"), "pictures")
        await t.shot("routing-ways")
        await t.page.js("document.querySelector('.cand.best button').click(); 1")
        await t.page.wait("[...document.querySelectorAll('.toast')].some((x) => x.textContent.includes('routing (Undo puts it back)'))", 30)
    finally:
        await t.page.js(f"{BV} && {BV}.setPanel('layers'); 1")


@test
async def routing_panel_modes_and_reasons(t):
    """The board's Routing tab: the router preset, the nets grouped by who routes them, each with its reason and rules;
    a net set to hand routing moves to that group with "set by you", and goes back with "As the rule says"."""
    pick = lambda net, v: (f"(() => {{ const s = [...document.querySelectorAll('.rt-net')].find((r) => r.dataset.net === '{net}').querySelector('select'); "
                           f"s.value = '{v}'; s.dispatchEvent(new Event('change')); return 1; }})()")
    row = lambda net: f"[...document.querySelectorAll('.rt-net')].find((r) => r.dataset.net === '{net}')"
    try:
        await t.open_project("board")
        await t.page.wait(f"!!({BV} && {BV}.ws)", 30)
        await t.page.js(f"localStorage.setItem('tw.layers.collapsed', '0'); {BV}.setPanel('routing'); 1")
        await t.page.wait("document.querySelector('.rt-preset') && document.querySelectorAll('.rt-net').length > 3", 20)
        groups = await t.page.js("[...document.querySelectorAll('.rt-gh')].map((g) => g.dataset.mode)")
        check(groups == ["guided", "auto"], groups)
        usb = await t.page.js(f"{row('USB_D_P')}.innerText")
        check("Differential pair with USB_D_N" in usb and "routed together" in usb, usb)
        check(await t.page.js("document.querySelector('.rt-preset').value") == "balanced", "preset")
        await t.page.js(pick("I2C_SDA", "hand"))
        await t.page.wait(f"document.querySelector('.rt-gh[data-mode=hand]') && {row('I2C_SDA')} && "
                          f"{row('I2C_SDA')}.innerText.includes('Set by you')", 10)
        await t.shot("routing-panel")
        await t.page.js(f"{row('I2C_SDA')}.querySelector('.rt-name').click(); 1")
        await t.page.wait(f"{BV}.panel === 'copper' && {BV}.spot && {BV}.spot.endsWith('I2C_SDA')", 10)
        await t.page.js(f"{BV}.setPanel('routing'); 1")
        await t.page.wait(f"{row('I2C_SDA')} && {row('I2C_SDA')}.querySelector('option[value=rule]')", 10)
        await t.page.js(pick("I2C_SDA", "rule"))
        await t.page.wait("!document.querySelector('.rt-gh[data-mode=hand]')", 10)
        # the time limit: a set number of minutes, then back to the board's size
        limit = "[...document.querySelectorAll('.rt-head')].find((h) => h.textContent.includes('Time limit')).querySelector('select')"
        check((await t.page.js(f"{limit}.options[0].textContent")).startswith("Automatic ("), "time limit")
        await t.page.js(f"(() => {{ const s = {limit}; s.value = '10'; s.dispatchEvent(new Event('change')); return 1; }})()")
        await t.page.wait("[...document.querySelectorAll('.toast')].some((x) => x.textContent.includes('after 10 min'))", 10)
        await t.page.wait(f"!!document.querySelector('.rt-net') && {limit}.value === '10'", 10)
        await t.page.js(f"(() => {{ const s = {limit}; s.value = ''; s.dispatchEvent(new Event('change')); return 1; }})()")
        await t.page.wait("[...document.querySelectorAll('.toast')].some((x) => x.textContent.includes(\"board's size\"))", 10)
    finally:
        await t.page.js(f"{BV} && {BV}.setPanel('layers'); 1")


@test
async def routing_left_open_offers_design_changes(t):
    """A route that left a net open: the Routing tab lists what would get it routed, cheapest first, each with what it
    costs; Ask Claude writes the change into the chat box for the user to send, and sends nothing itself."""
    import glob, re as _re
    root = t.s.demo["root"]
    pcb = glob.glob(os.path.join(root, "hardware", "*", "*.kicad_pcb"))[0]
    keep = open(pcb, encoding="utf-8").read()
    rep = os.path.join(root, "build", "route-report.json")
    had = open(rep).read() if os.path.exists(rep) else None
    try:
        # I2C_SDA's tracks taken up and a report saying the route left it open
        cut = _re.sub(r"\t\(segment\n(?:\t\t[^\n]*\n)*?\t\t\(net \"/MCU/I2C_SDA\"\)\n(?:\t\t[^\n]*\n)*?\t\)\n", "", keep)
        check(cut != keep, "no I2C_SDA tracks to take up")
        open(pcb, "w", encoding="utf-8").write(cut)
        os.makedirs(os.path.dirname(rep), exist_ok=True)
        json.dump({"at": "2026-10-27 04:00", "nets": {}, "summary": {"nets": 12, "failed": {"/MCU/I2C_SDA": "(120.0, 118.0) no room"}}},
                  open(rep, "w"))
        await t.open_project("board")
        await t.page.wait(f"!!({BV} && {BV}.ws)", 30)
        await t.page.js(f"localStorage.setItem('tw.layers.collapsed', '0'); {BV}.routing = null; {BV}.setPanel('routing'); 1")
        await t.page.wait("!!document.querySelector('.rd-card .rd-row')", 30)
        head = await t.page.js("document.querySelector('.rd-card .rt-line b').textContent")
        check("1 net left open" in head, head)
        rows = await t.page.js("[...document.querySelectorAll('.rd-card .rd-row')].map((r) => r.dataset.change)")
        check("open" in rows, rows)
        await t.shot("design-changes")
        await t.page.js("document.querySelector('.rd-card .rd-row[data-change=open] button').click(); 1")
        await t.page.wait("[...document.querySelectorAll('textarea')].some((x) => x.value.includes('Route I2C_SDA on its own'))", 10)
    finally:
        open(pcb, "w", encoding="utf-8").write(keep)
        if had is None:
            if os.path.exists(rep):
                os.remove(rep)
        else:
            open(rep, "w").write(had)
        await t.page.js("document.querySelectorAll('textarea').forEach((x) => { x.value = ''; }); 1")
        await t.page.js(f"{BV} && ({BV}.routing = null, {BV}.setPanel('layers')); 1")


@test
async def routing_space_regions_and_hdi(t):
    """The board's routing space: the overlay and its legend, and hovering an empty spot says whether a track fits there
    and why not. A region drawn on the board (a keep-out) is listed with its rule and removed again. HDI is offered in
    the Routing tab with what it costs, and turned off again."""
    root = t.s.demo["root"]
    try:
        await t.open_project("board")
        await t.page.wait(f"!!({BV} && {BV}.ws && {BV}.data)", 30)
        await t.page.js(f"localStorage.setItem('tw.layers.collapsed', '0'); {BV}.setPanel('layers'); 1")
        await t.page.js("[...document.querySelectorAll('.lrow')].find((r) => r.textContent.includes('Routing space')).click(); 1")
        await t.page.wait("document.querySelector('.sp-legend') && document.querySelector('.sp-sub')", 30)
        sub = await t.page.js("document.querySelector('.sp-sub').textContent")
        check("connections to route" in sub or "connection to route" in sub, sub)
        # hover a spot on the board: inside U2's pin 1 (no track of another net) and an open spot
        await t.page.js(f"(() => {{ const b = {BV}, f = b.byRef.U2, p = f.pads.find((q) => String(q.n) === '1'); "
                        f"const [x, y] = [p.x, p.y]; const [px, py] = b.toScreen(x, y); b.whyAt(px, py, x, y); return 1; }})()")
        await t.page.wait(f"{BV}.tip.style.display === 'block' && {BV}.tip.textContent.includes('no track')", 15)
        tip = await t.page.js(f"{BV}.tip.textContent")
        check("U2 pin 1" in tip, tip)
        await t.shot("routing-space")
        await t.page.js(f"[...document.querySelectorAll('.lrow')].find((r) => r.textContent.includes('Routing space')).click(); 1")
        # a region: drawn, set, listed, removed
        await t.page.js(f"{BV}.setPanel('routing'); 1")
        await t.page.wait("[...document.querySelectorAll('.pl-h')].some((x) => x.textContent.includes('Regions (0)'))", 20)
        await t.page.js(f"{BV}.regionDone([140, 101], [149, 108]); 1")
        await t.page.wait("document.querySelector('.modal input')", 10)
        await t.page.js("(() => { const i = document.querySelector('.modal input'); i.value = 'Antenna'; "
                        "[...document.querySelectorAll('.modal button')].find((b) => b.textContent === 'Set the region').click(); return 1; })()")
        await t.page.wait("[...document.querySelectorAll('.pl-c[data-region]')].some((r) => r.textContent.includes('Antenna: no tracks or vias'))", 40)
        await t.shot("routing-regions")
        await t.page.js("document.querySelector('.pl-c[data-region=\"Antenna\"] button').click(); 1")
        await t.page.wait("[...document.querySelectorAll('.pl-h')].some((x) => x.textContent.includes('Regions (0)'))", 40)
        # HDI: offered with its cost, on, then off
        await t.page.js(f"{BV}.turnOnHdi(); 1")
        await t.page.wait("document.querySelector('.modal') && document.querySelector('.modal').textContent.includes('costs noticeably more')", 10)
        await t.page.js("[...document.querySelectorAll('.modal button')].find((b) => b.textContent === 'Turn on').click(); 1")
        await t.page.wait("document.querySelector('.dn-hdi') && document.querySelector('.dn-hdi').textContent.includes('HDI on')", 20)
        check(await t.page.js("document.querySelectorAll('.dn-opt input').length") == 3, "the HDI options")
        await t.page.js("[...document.querySelectorAll('.dn-hdi button')].find((b) => b.textContent === 'Turn off').click(); 1")
        await t.page.wait("!document.querySelector('.dn-hdi')", 20)
    finally:
        cfgp = os.path.join(root, "tracewright.json")
        try:
            cfg = json.load(open(cfgp))
            cfg.pop("hdi", None)
            cfg.pop("regions", None)
            json.dump(cfg, open(cfgp, "w"), indent=2)
        except (OSError, ValueError):
            pass
        await t.page.js(f"{BV} && {BV}.setPanel('layers'); 1")


@test
async def simulate_the_board_as_laid_out(t):
    """The Simulate place: a rail's voltage drop over the copper with its legend and loads, a net's return current, the
    board's heat from a part given its power, a net's edge and impedance (a waveform and the route's pieces), a rail's
    impedance against its target, and a block of the schematic run in ngspice -- each from its Run button."""
    root = t.s.demo["root"]
    sim_dir = os.path.join(root, "docs", "sim")
    before = set(os.listdir(sim_dir)) if os.path.isdir(sim_dir) else set()
    run = "document.querySelector('.sm-run').click(); 1"
    try:
        await t.open_project()
        await t.place("simulate")
        await t.page.wait("document.querySelector('.sm-tabs button[data-sim=drop]')", 20)
        await t.page.js("document.querySelector('.sm-tabs button[data-sim=drop]').click(); 1")
        await t.page.wait("document.querySelector('.sm-run')", 20)
        await t.page.js(run)
        await t.page.wait("document.querySelector('.sm-lines') && document.querySelector('.sm-legend .sm-bar')", 60)
        lines = await t.page.js("document.querySelector('.sm-lines').innerText")
        check("largest drop" in lines.lower() and " mV " in lines, lines)
        check(await t.page.js("document.querySelectorAll('.sm-table tr').length") >= 2, "the loads table")
        await t.shot("simulate-drop")
        # return paths
        await t.page.js("document.querySelector('.sm-tabs button[data-sim=return]').click(); 1")
        await t.page.wait("document.querySelector('.sm-run')", 10)
        await t.page.js("(() => { const s = document.querySelector('.sm-ctl select'); s.value = [...s.options].find((o) => o.value === 'USB_D_P').value; s.dispatchEvent(new Event('change')); return 1; })()")
        await t.page.js(run)
        await t.page.wait("document.querySelector('.sm-lines') && document.querySelector('.sm-lines').innerText.includes(' over GND')", 60)
        await t.shot("simulate-return")
        # heat: U1 at half a watt
        await t.page.js("document.querySelector('.sm-tabs button[data-sim=heat]').click(); 1")
        await t.page.wait("document.querySelector('.sm-src button')", 10)
        await t.page.js("[...document.querySelectorAll('.sm-src button')].pop().click(); 1")
        await t.page.js("(() => { const r = [...document.querySelectorAll('.sm-srow')].pop(), i = r.querySelectorAll('input'); "
                        "i[0].value = 'U1'; i[0].dispatchEvent(new Event('input')); i[1].value = '0.5'; i[1].dispatchEvent(new Event('input')); return 1; })()")
        await t.page.js(run)
        await t.page.wait("document.querySelector('.sm-lines') && document.querySelector('.sm-lines').innerText.includes('U1: 0.5 W')", 60)
        check(await t.page.js("!!document.querySelector('.sm-legend .sm-bar')"), "the temperature legend")
        await t.shot("simulate-heat")
        # signals: USB_D_P's edge
        await t.page.js("document.querySelector('.sm-tabs button[data-sim=signal]').click(); 1")
        await t.page.wait("document.querySelector('.sm-run')", 10)
        await t.page.js("(() => { const s = document.querySelector('.sm-ctl select'); s.value = 'USB_D_P'; s.dispatchEvent(new Event('change')); return 1; })()")
        await t.page.js(run)
        await t.page.wait("document.querySelector('.sm-svg svg') && document.querySelector('.sm-lines').innerText.includes('overshoot')", 90)
        check(await t.page.js("document.querySelectorAll('.sm-table tr').length") >= 2, "the impedance table")
        await t.shot("simulate-signal")
        # power delivery
        await t.page.js("document.querySelector('.sm-tabs button[data-sim=pdn]').click(); 1")
        await t.page.wait("document.querySelector('.sm-run')", 10)
        await t.page.js(run)
        await t.page.wait("document.querySelector('.sm-svg svg') && document.querySelector('.sm-lines').innerText.includes('target')", 60)
        await t.shot("simulate-pdn")
        # a block of the schematic: R8 pulling I2C_SDA up into 100 pF
        await t.page.js("document.querySelector('.sm-tabs button[data-sim=circuit]').click(); 1")
        await t.page.wait("document.querySelector('.sm-run')", 10)
        await t.page.js("(() => { const f = [...document.querySelectorAll('.sm-ctl input')]; const set = (k, v) => { f[k].value = v; f[k].dispatchEvent(new Event('input')); }; "
                        "set(0, 'R8'); set(1, '+3V3'); set(2, '3.3'); set(3, 'I2C_SDA 100p'); set(4, 'I2C_SDA'); set(5, '3u'); return 1; })()")
        await t.page.js(run)
        await t.page.wait("[...document.querySelectorAll('.sim-card')].some((c) => c.innerText.includes('R8'))", 90)
        await t.shot("simulate-circuit")
    finally:
        if os.path.isdir(sim_dir):
            for f in set(os.listdir(sim_dir)) - before:
                os.remove(os.path.join(sim_dir, f))


@test
async def make_view_gets_the_board_built(t):
    """Parts > Make: the BOM's health with its score, the test points, a fab drawing made and listed, a panel made and
    shown, the enclosure checked, and a block saved to the library and removed again."""
    root = t.s.demo["root"]
    cfg_path = os.path.join(root, "tracewright.json")
    cfg0 = open(cfg_path).read()
    try:
        await t.open_project()
        await t.place("bench", "make")
        await t.page.wait("document.querySelector('.mk-score b') && document.querySelector('[data-sec=tp] table')", 60)
        check(await t.page.js("/\\d/.test(document.querySelector('.mk-score b').textContent)"), "a BOM score")
        tp = await t.page.js("document.querySelector('[data-sec=tp] table').innerText")
        check("GND" in tp and "through-hole pin J1" in tp, tp)
        await t.page.js("[...document.querySelectorAll('[data-sec=draw] button')].find((b) => b.textContent.includes('Fab drawing')).click(); 1")
        await t.page.wait("[...document.querySelectorAll('[data-sec=draw] .mk-file a')].some((a) => a.textContent.includes('fab-drawing.pdf'))", 60)
        await t.page.js("[...document.querySelectorAll('[data-sec=panel] button')].find((b) => b.textContent.includes('Make the panel')).click(); 1")
        await t.page.wait("document.querySelector('.mk-panel') && document.querySelector('[data-sec=panel] .sm-lines')", 90)
        await t.page.wait("document.querySelector('.mk-panel').naturalWidth > 0", 20)
        await t.shot("make-panel")
        await t.page.js("(() => { const i = [...document.querySelectorAll('[data-sec=enc] input')]; const set = (k, v) => { i[k].value = v; i[k].dispatchEvent(new Event('input')); }; "
                        "set(0, '56'); set(1, '41'); set(2, '15'); return 1; })()")
        await t.page.js("[...document.querySelectorAll('[data-sec=enc] button')].find((b) => b.textContent.includes('Check the fit')).click(); 1")
        await t.page.wait("document.querySelector('[data-sec=enc] .sm-lines') && document.querySelector('[data-sec=enc] .sm-lines').innerText.includes('fits')", 60)
        # a block
        await t.page.js("(() => { const i = [...document.querySelectorAll('[data-sec=blocks] input')]; i[0].value = '3.3 V LDO'; i[1].value = 'U1, C1, C2, C3'; "
                        "[...document.querySelectorAll('[data-sec=blocks] button')].find((b) => b.textContent.includes('Save as a block')).click(); return 1; })()")
        await t.page.wait("document.querySelector('.mk-block') && document.querySelector('.mk-block').innerText.includes('3.3 V LDO')", 60)
        await t.shot("make-blocks")
        await t.page.js("document.querySelector('.mk-block .tbtn').click(); 1")
        await t.page.wait("document.querySelector('.modal')", 10)
        await t.page.js("[...document.querySelectorAll('.modal button')].find((b) => b.textContent === 'Remove').click(); 1")
        await t.page.wait("!document.querySelector('.mk-block')", 20)
    finally:
        open(cfg_path, "w").write(cfg0)
        for sub in ("panel", "enclosure"):
            shutil.rmtree(os.path.join(root, "build", sub), ignore_errors=True)


CONTRAST_JS = """(sel) => { const lum = (c) => { const m = c.match(/[\\d.]+/g).map(Number); const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  return 0.2126 * f(m[0]) + 0.7152 * f(m[1]) + 0.0722 * f(m[2]); };
  const bg = (el) => { while (el) { const c = getComputedStyle(el).backgroundColor; const a = (c.match(/[\\d.]+/g) || []).map(Number); if (a.length === 3 || (a.length === 4 && a[3] > 0.5)) return c; el = el.parentElement; } return 'rgb(255,255,255)'; };
  const out = []; for (const el of document.querySelectorAll(sel)) { if (!el.offsetParent || !el.textContent.trim()) continue;
    const a = lum(getComputedStyle(el).color), b = lum(bg(el)); const r = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05); out.push([el.textContent.trim().slice(0, 30), +r.toFixed(2)]); }
  return out; }"""


@test
async def new_views_read_in_the_light_theme(t):
    """Simulate, Make and the board's Routing tab in the light theme: every piece of text stands out from what is
    behind it (WCAG contrast 4.5:1 for body text)."""
    await t.page.js("localStorage.setItem('tw.theme', 'light'); location.reload(); 1")
    await asyncio.sleep(1.0)
    try:
        await t.open_project()
        await t.page.wait("document.documentElement.dataset.theme === 'light' || document.body.classList.contains('light') || "
                          "getComputedStyle(document.body).backgroundColor.match(/\\d+/g).map(Number).reduce((a, b) => a + b, 0) > 600", 15)
        await t.place("simulate")
        await t.page.wait("document.querySelector('.sm-tabs button[data-sim=drop]')", 20)
        await t.page.js("document.querySelector('.sm-tabs button[data-sim=drop]').click(); 1")
        await t.page.wait("document.querySelector('.sm-run')", 20)
        await t.page.js("document.querySelector('.sm-run').click(); 1")
        await t.page.wait("document.querySelector('.sm-lines')", 60)
        low = [x for x in await t.page.js(f"({CONTRAST_JS})('.sm-lines div, .sm-tabs button, .sm-note, .sm-table td, .sm-f span')") if x[1] < 4.5]
        n = len(await t.page.js(f"({CONTRAST_JS})('.sm-lines div, .sm-tabs button')"))
        check(n >= 5 and not low, f"Simulate, low contrast: {low[:5]} (of {n})")
        await t.shot("light-simulate")
        await t.place("bench", "make")
        await t.page.wait("document.querySelector('.mk-score b')", 60)
        low = [x for x in await t.page.js(f"({CONTRAST_JS})('.mk-h h3, .mk-sub, .mk-lines div, .sm-table td, .pl-empty')") if x[1] < 4.5]
        check(not low, f"Make, low contrast: {low[:5]}")
        await t.shot("light-make")
        await t.place("design", "board")
        await t.page.wait(f"!!({BV} && {BV}.data)", 30)
        await t.page.js(f"localStorage.setItem('tw.layers.collapsed', '0'); {BV}.setPanel('routing'); 1")
        await t.page.wait("document.querySelectorAll('.rt-net').length > 3", 20)
        low = [x for x in await t.page.js(f"({CONTRAST_JS})('.rt-name, .rt-reason, .rt-why, .pl-h')") if x[1] < 4.5]
        check(not low, f"Routing, low contrast: {low[:5]}")
        await t.shot("light-routing")
    finally:
        await t.page.js("localStorage.setItem('tw.theme', 'dark'); const c = document.querySelector('.viewer canvas'); "
                        "c && c.__view && c.__view.setPanel('layers'); 1")


# ------------------------------------------------------------------ running
async def run(args):
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    part, parts = (int(x) for x in args.shard.split("/"))
    chosen = [f for i, f in enumerate(TESTS) if i % parts == part - 1 and (not args.k or any(k in f.__name__ for k in args.k.split(",")))]
    print(f"{len(chosen)} browser tests, Chrome: {find_chrome()}")
    server = Server()
    version = server.get("api/info")["version"]           # "what's new" already seen
    failed = []
    try:
        async with Chrome() as browser:
            for fn in chosen:
                page = await browser.page()
                await page.goto(server.url)
                await page.js("localStorage.setItem('tw.toured.local', '1'); localStorage.setItem('tw.theme', 'dark'); "
                              f"localStorage.setItem('tw.seenVersion', {json.dumps(version)}); localStorage.setItem('tw.updateSeen', '99'); 1")
                t0 = time.time()
                try:
                    await fn(Ctx(server, page, out))
                    errs = [e for e in page.errors if "favicon" not in e]
                    if errs:
                        raise AssertionError("console errors: " + " | ".join(errs[:5]))
                    print(f"  ok    {fn.__name__}  ({time.time() - t0:.1f}s)", flush=True)
                except Exception as e:
                    failed.append(fn.__name__)
                    print(f"  FAIL  {fn.__name__}: {e}", flush=True)
                    if not isinstance(e, AssertionError):
                        traceback.print_exc()
                    try:
                        await page.shot(os.path.join(out, fn.__name__ + "-FAILED.png"))
                    except Exception:
                        pass
                await page.close()
    finally:
        server.stop()
    print(f"{len(chosen) - len(failed)} passed, {len(failed)} failed" + (f": {', '.join(failed)}" if failed else "") + f"  (screenshots: {out})")
    if SCREENS["failed"]:
        print("screens that changed:\n  " + "\n  ".join(SCREENS["failed"]))
    return 1 if failed or SCREENS["failed"] else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-k", help="only tests whose name contains one of these (comma separated)")
    ap.add_argument("--out", default=os.path.join(tempfile.gettempdir(), "tracewright-ui"))
    ap.add_argument("--shard", default="1/1", help="2/3: every third test, from the second (parts can run side by side: each has its own server)")
    ap.add_argument("--screens", choices=["compare", "update"], help="compare the stable views with tests/screens (or update them)")
    a = ap.parse_args()
    SCREENS["mode"] = a.screens
    if not find_chrome():
        print("no Chrome found: set TW_CHROME to run the browser tests")
        sys.exit(0)
    sys.exit(asyncio.run(run(a)))
