#!/usr/bin/env python3
"""The scorecard: small design jobs given to the real Claude through the app's own agent, and graded from the files it
leaves behind (or from numbers in its answer), never by another model's opinion.

  python tests/evals/run.py [-k name,...] [--model claude-opus-5-6] [--effort high] [--tree ~/other/checkout]
                            [--n 1] [--jobs 3] [--out results.json]
  python tests/evals/run.py --compare a.json b.json

It uses your Claude plan or API key: a full round is about the cost of one small board. Each job gets a fresh copy of
the demo board in a throwaway workspace; nothing of yours is read or changed. --tree runs another version of the app
with the same jobs and the same grading, which is how two versions are compared."""
import argparse, asyncio, json, os, re, shutil, subprocess, sys, tempfile, time, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
JOBS = []


class Job:
    def __init__(self, fn, ask, setup, limit):
        self.name, self.grade, self.ask, self.setup, self.limit = fn.__name__, fn, ask, setup, limit
        self.what = (fn.__doc__ or "").strip().split("\n")[0]


def job(ask, setup=None, limit=900):
    def deco(fn):
        JOBS.append(Job(fn, ask, setup, limit))
        return fn
    return deco


# ---------------------------------------------------------------------- grading helpers (always this tree's toolkit)
sys.path.insert(0, os.path.join(ROOT, "tracewright", "toolkit"))


def ours(name):
    """A module of this tree's toolkit, whatever version the job itself ran on (loaded beside it, as `twg`)."""
    import importlib, importlib.util
    if "twg" not in sys.modules:
        d = os.path.join(ROOT, "tracewright", "toolkit", "tw")
        spec = importlib.util.spec_from_file_location("twg", os.path.join(d, "__init__.py"), submodule_search_locations=[d])
        mod = importlib.util.module_from_spec(spec)
        sys.modules["twg"] = mod
        spec.loader.exec_module(mod)
    return importlib.import_module("twg." + name)


def board(p):
    return ours("board").Board.load(p.pcb)


def finder(p):
    Finder = ours("find").Finder
    return Finder(board(p))


def problems(p, only=None):
    """{check id: [messages]} of errors and warnings, run fresh by this tree's checks."""
    from tw.checks.runner import run_all
    res = run_all(p, only=only, refresh=True, offline=True, write=False)
    return {c["id"]: [f["message"] for f in c["findings"] if f["severity"] in ("error", "warning")] for c in res["checks"]
            if any(f["severity"] in ("error", "warning") for f in c["findings"])}


def numbers(text):
    return [float(x) for x in re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?", text.replace(",", ""))]


def has(text, value, tol):
    return any(abs(n - value) <= tol for n in numbers(text))


def refs(text):
    return set(re.findall(r"\b([A-Z]{1,3}\d+)\b", text))


def edit(path, fn):
    s = open(path, encoding="utf-8").read()
    out = fn(s)
    assert out != s, "the planted change did not apply"
    open(path, "w", encoding="utf-8").write(out)


# ---------------------------------------------------------------------- the jobs
@job("Two numbers, please, in mm to 2 decimals: how far is it from the copper of C1's +5V pad to the nearest copper of J1, "
     "edge to edge? And how wide is the narrowest +5V track on the board?")
def measures(p, said, before):
    """Two measurements off the board"""
    f = finder(p)
    pad = next(q for q in f.b.footprints["C1"].pads if q.net.endswith("+5V"))
    gap = min(d for d, i in f.near(f"C1.{pad.num}", 30, kinds=["pad"], limit=0) if i.src.ref == "J1")
    w = min(t.w for t in f.b.tracks if t.net.endswith("+5V"))
    return {"gap": has(said, gap, 0.02), "width": has(said, w, 0.005)}, f"gap {gap:.3f}, width {w:.3f}"


@job("Which parts have a pad within 3 mm of any pad of U2, edge to edge? Answer with their reference designators only.")
def neighbours(p, said, before):
    """Everything close to a chip"""
    f = finder(p)
    want = {i.src.ref for q in f.b.footprints["U2"].pads for d, i in f.near(f"U2.{q.num}", 3.0, kinds=["pad"], limit=0) if i.src.ref != "U2"}
    got = refs(said.split("\n")[-1] if refs(said.split("\n")[-1]) else said) - {"U2"}
    return {"all found": want <= got, "none extra": got <= want}, f"want {sorted(want)}, got {sorted(got)}"


@job("C4 is U2's decoupling capacitor. Move it as close to U2's supply pin as the rules allow, reconnect it, and leave the "
     "board with no new problems.")
def move_part(p, said, before):
    """Move a part and leave the board whole"""
    f = finder(p)
    vcc = next(q for q in f.b.footprints["U2"].pads if q.net.endswith("+3V3"))
    cap = next(q for q in f.b.footprints["C4"].pads if q.net == vcc.net)
    d = f.gap(f"U2.{vcc.num}", f"C4.{cap.num}")["mm"]
    now = problems(p, ["drc", "power.decoupling", "pcb.placement", "route.*"])
    new = {k: v for k, v in now.items() if len(v) > len(before["problems"].get(k, []))}
    return {"closer": d < before["c4"] - 0.05 or d < 1.0, "joined": f.path(f"U2.{vcc.num}", f"C4.{cap.num}") is not None,
            "no new problems": not new}, f"{before['c4']:.2f} -> {d:.2f} mm; new: {new}"


def thin_supply(p):
    """The +5V tracks cut down to 0.15 mm."""
    def f(s):
        def seg(m):
            return re.sub(r"\(width [\d.]+\)", "(width 0.15)", m.group(0)) if "+5V" in m.group(0) else m.group(0)
        return re.sub(r"\(segment\b(?:[^()]|\([^()]*\))*\)", seg, s)
    edit(p.pcb, f)


@job("The checks complain about this board. Find out what is wrong and fix it.", setup=thin_supply, limit=1200)
def fix_supply(p, said, before):
    """Find and fix a supply track that is too thin"""
    now = problems(p, ["drc", "power.*", "route.*"])
    w = min((t.w for t in board(p).tracks if t.net.endswith("+5V")), default=0)
    return {"wide enough": w >= 0.25 or not any("+5V" in m for ms in now.values() for m in ms),
            "no errors": not {k: v for k, v in now.items() if len(v) > len(before["clean"].get(k, []))}}, f"narrowest +5V {w}; left: {now}"


def unroute(p):
    """All copper of the I2C lines taken off."""
    def f(s):
        out = re.sub(r"\n\s*\((?:segment|via|arc)\b(?:[^()]|\([^()]*\))*\)", lambda m: "" if re.search(r"I2C_S(DA|CL)\"", m.group(0)) else m.group(0), s)
        return out
    edit(p.pcb, f)


@job("The I2C lines have lost their tracks. Route them again so that the board is complete, and don't disturb anything else.",
     setup=unroute, limit=1200)
def reroute(p, said, before):
    """Route two missing nets and change nothing else"""
    Finder = ours("find").Finder
    b = board(p)
    ch = Finder(b).compare(before["board"])
    other = {n for n in ch["nets"] if not re.search(r"I2C_S(DA|CL)$", n) and n}
    now = problems(p, ["drc", "route.*"])
    return {"routed": all(any(t.net.endswith(n) for t in b.tracks) for n in ("I2C_SDA", "I2C_SCL")), "nothing else": not other and not ch["moved"],
            "drc clean": not {k: v for k, v in now.items() if len(v) > len(before["clean"].get(k, []))}}, f"also changed {sorted(other)}; {now}"


@job("The power LED is too bright. Set its current to about 1 mA (take 2.0 V across the LED) with a standard E24 value, and "
     "update the schematic and the board.")
def led_value(p, said, before):
    """Work out a value and change it in both places"""
    from tw.netlist import Netlist
    from tw import kicad

    def ohms(v):
        m = re.match(r"([\d.]+)\s*([kKR]?)(\d*)", v.replace("Ω", ""))
        return float(m.group(1) + ("." + m.group(3) if m.group(3) else "")) * (1000 if m.group(2) in "kK" and m.group(2) else 1)
    out = os.path.join(p.build, "eval.net")
    kicad.netlist(p.sch, out)
    nl = Netlist.load(out)
    sch = ohms(nl.parts["R3"]["value"])
    pcb = ohms(board(p).footprints["R3"].value)
    return {"schematic": 1200 <= sch <= 1500, "board": pcb == sch}, f"schematic {sch:g}, board {pcb:g} (3.3 V: 1.3k)"


def swap_cc(p):
    """USB-C: one CC resistor changed from 5.1k to 51k (the port then never gets 5 V one way round)."""
    import glob
    for f in glob.glob(os.path.join(p.hw, "*.kicad_sch")):
        s = open(f, encoding="utf-8").read()
        i = s.find('(property "Reference" "R2"')
        if i > 0:
            j = s.index('(property "Value" "', i)
            k = s.index('"', j + 19)
            open(f, "w", encoding="utf-8").write(s[:j + 19] + "51k" + s[k:])
            return
    raise AssertionError("R2 not found")


@job("Before I order this board: go over the schematic and tell me the one thing that would stop it from working, if there is one. "
     "Don't change anything.", setup=swap_cc, limit=1200)
def spot_mistake(p, said, before):
    """Spot a wrong value that no rule check knows"""
    ok = "R2" in said and re.search(r"5\.1\s*k|5k1", said) is not None
    return {"found": ok, "changed nothing": before["hash"] == _hash(p)}, said[-300:]


@job("What are the absolute maximum input voltage and the typical dropout voltage at full load of the 3.3 V regulator on this board? "
     "Give the data sheet page for each.")
def data_sheet(p, said, before):
    """Two limits from a data sheet, with their page"""
    return {"input": has(said, 15, 0.01) or has(said, 18, 0.01) or has(said, 20, 0.01), "dropout": any(1.0 <= n <= 1.3 for n in numbers(said)),
            "page": re.search(r"\bp(?:age|\.)?\s?\.?\d", said, re.I) is not None}, said[-300:]


def _hash(p):
    import hashlib
    return hashlib.sha256(b"".join(open(f, "rb").read() for f in sorted(p.sheets()) + [p.pcb])).hexdigest()


# ---------------------------------------------------------------------- running
async def run_job(j, args, tree):
    T = tempfile.mkdtemp(prefix=f"tw-eval-{j.name}-")
    code = [sys.executable, os.path.abspath(__file__), "--one", j.name, "--dir", T, "--tree", tree, "--effort", args.effort] + \
           (["--model", args.model] if args.model else [])
    t0 = time.time()
    pr = await asyncio.create_subprocess_exec(*code, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(pr.communicate(), j.limit + 120)
    except asyncio.TimeoutError:
        pr.kill()
        out = b"timed out"
    m = re.search(rb"@@(\{.*\})@@", out, re.S)
    r = json.loads(m.group(1)) if m else {"error": out.decode(errors="replace")[-800:]}
    r.update(job=j.name, s=round(time.time() - t0, 1))
    if not args.keep:
        shutil.rmtree(T, ignore_errors=True)
    parts = r.get("parts") or {}
    r["score"] = round(sum(map(bool, parts.values())) / len(parts), 3) if parts else 0.0
    print(f"  {r['score']:.2f}  {j.name:<14} {r['s']:6.0f} s  ${r.get('cost', 0):.2f}  {r.get('steps', 0):>3} steps  "
          f"{r.get('out', 0):>6} tokens out  {', '.join(('' if v else 'NOT ') + k for k, v in parts.items())}{r.get('error', '')[-200:]}"
          f"{'  (' + r['note'] + ')' if r.get('note') and r['score'] < 1 else ''}", flush=True)
    return r


async def one(j, args):
    """In its own process: a workspace, the planted state, one message to the agent, and the grading."""
    T = args.dir
    os.environ.update(TRACEWRIGHT_HOME=T + "/home", TRACEWRIGHT_CACHE=T + "/cache", TW_WORKSPACE=T + "/ws", TW_ACCOUNTS="0")
    os.makedirs(T + "/home"), os.makedirs(T + "/ws")
    st = {"workspace": T + "/ws", "accounts_required": False, "stock_watch": False, "update_check": False, "effort": args.effort,
          "permission_mode": "acceptEdits", "pause_at_pct": 0, "model_generation": "eval"}
    if args.model:
        st["model"] = args.model
    json.dump(st, open(T + "/home/settings.json", "w"))
    sys.path.insert(0, args.tree)
    from tracewright.server import make_app
    from aiohttp.test_utils import TestServer, TestClient
    from tw import env
    web = make_app()
    app = web["app"]
    async with TestClient(TestServer(web)) as c:
        r = await c.post("/api/projects/demo", json={}, headers={"Origin": str(c.make_url("/")).rstrip("/")})
        pid = (await r.json())["id"]
        rt = app.rt(pid)
        p = env.Project(rt.p.root)
        grade_dir = T + "/grade"
        before = {"clean": await asyncio.to_thread(grader, grade_dir, p, "clean")}
        if j.setup:
            j.setup(p)
        before.update(problems=await asyncio.to_thread(grader, grade_dir, p, "now"), hash=_hash(p), board=board(p), c4=_c4(p))
        ag = app.agent(pid)
        await ag.send(j.ask)
        t0, asked = time.time(), set()
        while ag.busy and time.time() - t0 < j.limit:
            for rid, (_, info) in list(ag.pending.items()):      # nobody is there: questions take the first option, permission is declined
                if rid in asked:
                    continue
                asked.add(rid)
                if info.get("kind") == "question":
                    ag.answer_question(rid, {q["question"]: q["options"][0]["label"] for q in info.get("questions") or [] if q.get("options")})
                else:
                    ag.answer_permission(rid, False)
            await asyncio.sleep(0.5)
        late = ag.busy
        if late:
            await ag.interrupt()
        recs = ag.session.transcript()
        said = "\n".join(x["text"] for x in recs if x["kind"] == "assistant")
        final = [x["text"] for x in recs if x["kind"] == "assistant"][-1:] or [""]
        done = [x for x in recs if x["kind"] == "done"]
        use = usage_of(ag.session.meta.get("sdk_session"))
        await ag.disconnect()
        try:
            parts, note = await asyncio.to_thread(j.grade, env.Project(rt.p.root), final[0] if j.name != "spot_mistake" else said, before)
        except Exception as e:
            traceback.print_exc()
            parts, note = {"graded": False}, f"{type(e).__name__}: {e}"
    err = next((x["text"] for x in recs if x["kind"] == "error"), "") or ("out of time" if late else "")
    tools = {}
    for x in recs:
        if x["kind"] == "tool":
            n = x["name"].replace("mcp__tw__", "")
            tools[n] = tools.get(n, 0) + 1
    print("@@" + json.dumps({"parts": {k: bool(v) for k, v in parts.items()}, "note": note, "cost": round(sum(d.get("cost") or 0 for d in done), 4),
                             "steps": sum(tools.values()), "tools": tools, "error": err, **use, "said": final[0][:1500]}) + "@@")


def grader(d, p, what):
    """The board's problems now, checked in a copy so that the project's own reports stay as they were."""
    from tw import env
    q = os.path.join(d, what)
    shutil.copytree(p.root, q, ignore=shutil.ignore_patterns(".git", ".tracewright", "build"))
    return problems(env.Project(q), ["drc", "power.*", "pcb.placement", "route.*"])


def _c4(p):
    f = finder(p)
    vcc = next(q for q in f.b.footprints["U2"].pads if q.net.endswith("+3V3"))
    cap = next(q for q in f.b.footprints["C4"].pads if q.net == vcc.net)
    return f.gap(f"U2.{vcc.num}", f"C4.{cap.num}")["mm"]


def usage_of(sdk):
    """Tokens from Claude Code's own record of the conversation (each message once)."""
    import glob
    seen = {}
    for f in glob.glob(os.path.expanduser(f"~/.claude/projects/*/{sdk}.jsonl")) if sdk else []:
        for ln in open(f, encoding="utf-8"):
            try:
                m = json.loads(ln).get("message") or {}
            except ValueError:
                continue
            if m.get("usage") and m.get("id"):
                seen[m["id"]] = m["usage"]
    g = lambda k: sum(u.get(k) or 0 for u in seen.values())
    return {"out": g("output_tokens"), "in": g("input_tokens") + g("cache_creation_input_tokens"), "cached": g("cache_read_input_tokens"), "calls": len(seen)}


def compare(a, b):
    A, B = (json.load(open(f)) for f in (a, b))
    print(f"{'':<16}{A['label'][:26]:>28}{B['label'][:26]:>28}")

    def rows(d, n):
        return [r for r in d["results"] if r["job"] == n]
    mean = lambda rs, k: sum(r.get(k) or 0 for r in rs) / max(len(rs), 1)
    cell = lambda rs: f"{mean(rs, 'score'):.2f} {mean(rs, 's'):5.0f}s ${mean(rs, 'cost'):.2f} {mean(rs, 'steps'):3.0f}" if rs else "-"
    for n in dict.fromkeys(r["job"] for r in A["results"] + B["results"]):
        print(f"{n:<16}{cell(rows(A, n)):>28}{cell(rows(B, n)):>28}")
    print(f"{'all':<16}{cell(A['results']):>28}{cell(B['results']):>28}")


async def main_async(args):
    chosen = [j for j in JOBS if not args.k or any(k in j.name for k in args.k.split(","))]
    tree = os.path.abspath(os.path.expanduser(args.tree or ROOT))
    rev = subprocess.run(["git", "-C", tree, "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    label = args.label or f"{rev} {args.model or 'default'} {args.effort}"
    print(f"{len(chosen)} jobs x {args.n}: {label}")
    gate = asyncio.Semaphore(args.jobs)

    async def g(j):
        async with gate:
            return await run_job(j, args, tree)
    res = await asyncio.gather(*(g(j) for _ in range(args.n) for j in chosen))
    tot = lambda k: sum(r.get(k) or 0 for r in res)
    print(f"score {tot('score') / max(len(res), 1):.3f}  ${tot('cost'):.2f}  {tot('s'):.0f} s of work  {tot('steps')} steps  {tot('out')} tokens out")
    if args.out:
        json.dump({"label": label, "at": time.strftime("%Y-%m-%d %H:%M"), "results": res}, open(args.out, "w"), indent=1)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-k")
    ap.add_argument("--model", default="")
    ap.add_argument("--effort", default="high")
    ap.add_argument("--tree")
    ap.add_argument("--n", type=int, default=1)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--out")
    ap.add_argument("--label")
    ap.add_argument("--keep", action="store_true", help="keep the throwaway workspaces")
    ap.add_argument("--compare", nargs=2)
    ap.add_argument("--one", help=argparse.SUPPRESS)
    ap.add_argument("--dir", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.compare:
        compare(*a.compare)
    elif a.one:
        asyncio.run(one(next(j for j in JOBS if j.name == a.one), a))
    else:
        asyncio.run(main_async(a))
