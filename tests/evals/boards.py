#!/usr/bin/env python3
"""Whole boards, designed start to finish by the app's own Claude with nobody at the keyboard, and a record of what went
wrong on the way: every tool call that failed, what it tried again and again, how long each stage took, and how the
finished board stands (ERC, DRC, open nets, the app's checks).

  python tests/evals/boards.py NAME [--into DIR] [--minutes 240] [--model claude-opus-5-6]
  python tests/evals/boards.py --go-on NAME --into DIR      carry on with a run that stopped
  python tests/evals/boards.py --report NAME --into DIR     how it stands now

It uses your Claude plan or API key, and one of these is an hour or more of work. The workspace is a folder of its own
(--into); questions take the option Claude recommends, permission prompts are declined."""
import argparse, asyncio, collections, json, os, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BRIEFS = {
    "motor": ("Three-phase motor driver", 4,
              "A field-oriented motor controller for a 24 V, 10 A three-phase brushless motor. STM32G431 with its own op-amps for the "
              "phase currents, a DRV8323RS gate driver (SPI) with six 40 V MOSFETs, three low-side shunts with Kelvin sensing, bus "
              "voltage and board temperature measured, a hall / encoder connector, CAN FD, USB-C for configuration, SWD, two "
              "status LEDs. 24 V in on a screw terminal with reverse-polarity protection and bulk capacitance. 4 layers, about "
              "70 x 55 mm, assembled at JLC, 5 boards."),
    "node": ("Solar LoRa weather node", 4,
             "An outdoor weather node on a 6 V 2 W solar panel and one 18650 cell: ESP32-S3-MINI-1, an SX1262 LoRa radio at 915 MHz "
             "with its matching network and a u.FL connector, a CN3791 MPPT charger, a buck-boost 3.3 V supply that idles under "
             "30 uA, cell protection, BME280, inputs for an anemometer and a rain gauge (reed switches, protected), battery "
             "voltage measured, microSD card, USB-C for power and programming, two buttons. 4 layers, about 70 x 45 mm, assembled at JLC."),
    "daq": ("USB data acquisition board", 6,
            "An 8-channel, 24-bit simultaneous data acquisition board: ADS131M08 with a protected, filtered differential front end "
            "on each channel (screw terminals), a low-noise 1.2 V or 2.5 V reference, an STM32H743 in LQFP-100 that streams over "
            "USB high speed (USB3320 ULPI PHY) and 100 Mbit Ethernet (LAN8742A and a magjack), 32 MB of SDRAM or none if the pins "
            "do not allow both, separate analogue and digital supplies from USB-C 5 V, a sync input and output on SMA, microSD. "
            "6 layers, about 100 x 80 mm, assembled at JLC."),
    "tracker": ("Wearable tracker", 6,
                "A small wearable tracker: nRF52840 (the QFN-73 chip itself, not a module) with a chip antenna and matching, a "
                "MAX-M10S GPS with its own chip antenna, LSM6DSO32 and BMP390 sensors on I2C / SPI, 64 Mbit QSPI flash, a "
                "BQ25185 charger with a 200 mAh cell, a 1.8 V buck supply, one button, a RGB LED, a vibration motor driver, USB-C, "
                "Tag-Connect for SWD. 32 x 26 mm, parts on both sides if needed, 6 layers, assembled at JLC."),
}
NEXT = ("Carry on from where the design stands until it is ready to order: every stage done, the checks clean or each finding "
        "answered, the fab files made. Nobody is at the keyboard: take your recommended option where you would ask.")


async def drive(name, args):
    T = os.path.abspath(args.into)
    os.environ.update(TRACEWRIGHT_HOME=T + "/home", TW_WORKSPACE=T + "/ws", TW_ACCOUNTS="0")
    os.makedirs(T + "/home", exist_ok=True), os.makedirs(T + "/ws", exist_ok=True)
    st = {"workspace": T + "/ws", "accounts_required": False, "stock_watch": False, "update_check": False, "permission_mode": "acceptEdits",
          "pause_at_pct": args.pause_at}
    if args.model:
        st["model"] = args.model
    if not os.path.exists(T + "/home/settings.json"):
        json.dump(st, open(T + "/home/settings.json", "w"))
    sys.path.insert(0, ROOT)
    sys.path.insert(0, os.path.join(ROOT, "tracewright", "toolkit"))
    from tracewright.server import make_app
    from aiohttp.test_utils import TestServer, TestClient
    web = make_app()
    app = web["app"]
    title, layers, brief = BRIEFS[name]
    log = open(f"{T}/{name}.log", "a", buffering=1)
    say = lambda *a: (print(time.strftime("%H:%M:%S"), *a, flush=True), print(time.strftime("%H:%M:%S"), *a, file=log))
    async with TestClient(TestServer(web)) as c:
        hd = {"Origin": str(c.make_url("/")).rstrip("/")}
        have = [p for p in await (await c.get("/api/projects")).json() if p["name"] == title]
        if have:
            pid = have[0]["id"]
        else:
            r = await (await c.post("/api/projects", headers=hd, json={"name": title, "brief": brief, "layers": layers, "fab_house": "jlcpcb", "assembly": True,
                                                                       "start": True, "run_mode": "autonomous", "workflow": "guided"})).json()
            pid = r["id"]
        rt, ag = app.rt(pid), app.agent(pid)
        say(f"{title}: {rt.p.root}")
        if have:
            await ag.send(NEXT)
        t0, asked, seen, idle, nudges, waited = time.time(), set(), 0, 0, 0, 0.0
        while time.time() - t0 < args.minutes * 60:
            await asyncio.sleep(2)
            for rid, (_, info) in list(ag.pending.items()):
                if rid in asked:
                    continue
                asked.add(rid)
                if info.get("kind") == "question":
                    qs = info.get("questions") or []
                    ans = {q["question"]: q["options"][0]["label"] for q in qs if q.get("options")}
                    say("asked:", "; ".join(f"{k} -> {v}" for k, v in ans.items()))
                    ag.answer_question(rid, ans)
                else:
                    say("declined:", json.dumps(info)[:300])
                    ag.answer_permission(rid, False)
            recs = ag.session.transcript() if ag.session else []
            for x in recs[seen:]:
                if x["kind"] == "assistant":
                    say("  ", x["text"][:300].replace("\n", " "))
                elif x["kind"] == "tool":
                    say("  >", x["name"].replace("mcp__tw__", ""), json.dumps(x.get("input"))[:200])
                elif x["kind"] == "error" or (x["kind"] == "tool_result" and x.get("is_error")):
                    say("  ERROR", str(x.get("text"))[:300].replace("\n", " "))
            seen = len(recs)
            if ag.busy:
                idle = 0
                continue
            idle += 1
            if idle < 4:
                continue
            said = next((x["text"] for x in reversed(recs) if x["kind"] == "assistant"), "")
            if "hit your" in said and "limit" in said and time.time() - waited > 600:
                say("waiting for the plan's limit to reset")      # tried again every ten minutes; the wait does not count
                waited = time.time()
                await asyncio.sleep(600)
                t0 += 600
                await ag.send(NEXT)
                idle = 0
                continue
            phase = rt.p.reload().start_phase()
            if phase == "ready":
                say("START")
                await c.post(f"/api/projects/{pid}/start", headers=hd, json={})
            else:
                stages = {s["id"]: s["status"] for s in rt.p.stages()}
                last = stages.pop("release", None)            # blocked with all else done: only the user's sign-off is left
                if last == "done" or nudges >= args.nudges or last == "blocked" and all(v == "done" for v in stages.values()):
                    break
                nudges += 1
                say(f"nudge {nudges}: {stages}")
                await ag.send(NEXT if phase not in ("intake",) else "Take your recommended option for anything still open, and call ready_to_start.")
            idle = 0
        if ag.busy:
            await ag.interrupt()
        await ag.disconnect()
        say(f"stopped after {(time.time() - t0) / 60:.0f} min")
        report(T, name, rt.p.root, recs)


def report(T, name, root, recs=None):
    sys.path.insert(0, os.path.join(ROOT, "tracewright", "toolkit"))
    from tw import env
    from tw.checks.runner import run_all
    if recs is None:
        d = os.path.join(root, ".tracewright", "sessions")
        recs = []
        for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if f.endswith(".jsonl"):
                recs += [json.loads(l) for l in open(os.path.join(d, f), encoding="utf-8") if l.strip()]
    out = {"board": name, "root": root}
    tools, bad, again = collections.Counter(), [], collections.Counter()
    for x in recs:
        if x.get("kind") == "tool":
            n = x["name"].replace("mcp__tw__", "")
            tools[n] += 1
            again[n + json.dumps(x.get("input"), sort_keys=True)[:300]] += 1
        elif x.get("kind") == "tool_result" and x.get("is_error"):
            bad.append(str(x.get("text") or x.get("content"))[:400])
    out["tools"], out["failed_calls"], out["said_again"] = dict(tools.most_common()), bad, {k[:160]: v for k, v in again.items() if v >= 4}
    done = [x for x in recs if x.get("kind") == "done"]
    out["turns"], out["claude_minutes"] = len(done), round(sum(x.get("duration_ms") or 0 for x in done) / 60000)
    try:
        res = run_all(env.Project(root), refresh=True, offline=True, write=False)
        out["checks"] = {c["id"]: [f["message"][:200] for f in c["findings"] if f["severity"] in ("error", "warning")][:6] for c in res["checks"]
                         if any(f["severity"] in ("error", "warning") for f in c["findings"])}
    except Exception as e:
        out["checks_error"] = f"{type(e).__name__}: {e}"
    with open(f"{T}/{name}.report.json", "w") as f:
        json.dump(out, f, indent=1)
    print(json.dumps(out, indent=1)[:6000])


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name", choices=sorted(BRIEFS))
    ap.add_argument("--into", default=os.path.expanduser("~/tracewright-boards"))
    ap.add_argument("--minutes", type=float, default=240)
    ap.add_argument("--nudges", type=int, default=6, help="how many times to say carry on when it stops before the end")
    ap.add_argument("--pause-at", type=int, default=92, help="stop starting work at this share of the plan's limit (%%)")
    ap.add_argument("--model")
    ap.add_argument("--go-on", action="store_true")
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    if a.report:
        ws = os.path.join(a.into, "ws")
        title = BRIEFS[a.name][0]
        root = next(os.path.join(ws, d) for d in os.listdir(ws) if os.path.exists(os.path.join(ws, d, "tracewright.json"))
                    and json.load(open(os.path.join(ws, d, "tracewright.json"))).get("name") == title)
        report(a.into, a.name, root)
    else:
        asyncio.run(drive(a.name, a))
