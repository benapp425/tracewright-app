"""The agent's design tools (an in-process MCP server). Each tool acts on the project, tells the UI
what happened through the project's event hub, and returns a short text (or an image) to the agent.
Board edits go live into KiCad when it has the board open (tw.pcb.client), else into the file."""
import os, io, re, json, base64, asyncio, time, traceback, math, threading
from claude_agent_sdk import tool, create_sdk_mcp_server

from tw import env as twenv, geom
from tw.board import Board
from tw.pcb import client as pcb
from tw import live as twlive
from . import knowledge, history

TOOL_NAMES = []
# minutes a tool call may take before it is cut off and Claude told so ("" for the rest): a route ends by its own limit
# (at most 30 min) and the rest by theirs; these only make sure nothing holds a turn forever
TOOL_LIMIT_MIN = {"": 15, "route": 45, "outputs": 30, "run_checks": 20, "make": 30, "board_sim": 20, "simulate": 15,
                  "arrange": 20, "breakout": 20, "pins": 20, "parts": 10, "kicad": 10}
FIND_PROPS = {"ask": {"type": "string", "enum": ["near", "gap", "region", "copper", "path", "via_spots", "changes"]},
              "of": {"type": "string"}, "to": {"type": "string"}, "radius": {"type": "number"},
              "box": {"type": "array", "items": {"type": "number"}}, "net": {"type": "string"}, "layer": {"type": "string"},
              "kinds": {"type": "array", "items": {"type": "string", "enum": ["part", "pad", "track", "via", "zone", "text", "hole"]}},
              "narrower": {"type": "number"}, "wider": {"type": "number"}, "d": {"type": "number"}, "drill": {"type": "number"},
              "clearance": {"type": "number"}, "since": {"type": "string"}, "limit": {"type": "integer"}}
AGENDA_STATUS = ("todo", "active", "done", "skipped")


def _text(s, error=False):
    return {"content": [{"type": "text", "text": s}], **({"is_error": True} if error else {})}


def _json(obj, limit=24000):
    s = json.dumps(obj, indent=1, default=str)
    if len(s) > limit:
        s = s[:limit] + f"\n... ({len(s) - limit} more characters; narrow the query)"
    return s


def _board_at(p, since=None):
    """The board as it was at a history commit (default: the last checkpoint)."""
    import tempfile
    rel = os.path.relpath(p.tw.pcb, p.root)
    text = history.show_file(p.root, since or "HEAD", rel)
    if not text:
        raise ValueError(f"no board in the history at {since or 'the last checkpoint'}")
    with tempfile.NamedTemporaryFile("w", suffix=".kicad_pcb", delete=False, encoding="utf-8") as f:
        f.write(text)
    try:
        return Board.load(f.name)
    finally:
        os.remove(f.name)


def _img(png_bytes, caption):
    return {"content": [{"type": "text", "text": caption},
                        {"type": "image", "data": base64.b64encode(png_bytes).decode(), "mimeType": "image/png"}]}


def build(rt, app):
    """The MCP server config for one project runtime. The SDK sends every key but `instance` to the
    Claude CLI as JSON, so nothing else may go in it."""
    return create_sdk_mcp_server("tw", version="0.1.0", tools=tool_list(rt, app))


def subset(rt, app, names):
    """A server with only some of the tools: for the look-up helpers and the reviewer, which may not change anything."""
    return create_sdk_mcp_server("tw", version="0.1.0", tools=[t for t in tool_list(rt, app) if t.name in names])


def tool_list(rt, app):
    """The Tracewright tools for one project runtime (SdkMcpTool: .name, .handler)."""
    p = rt.p
    hub = rt.hub

    def proj():
        p.reload()
        return p.tw

    async def run(fn, *a, **kw):
        return await asyncio.to_thread(fn, *a, **kw)

    def wrap(fn, name=""):
        limit = TOOL_LIMIT_MIN.get(name, TOOL_LIMIT_MIN[""])

        async def inner(args):
            try:
                return await asyncio.wait_for(fn(args or {}), timeout=limit * 60)
            except asyncio.TimeoutError:                 # every tool ends: none may hold the turn forever
                hub.emit("tool.timeout", tool=name, minutes=limit)
                return _text(f"{name} did not finish in {limit} min and was cut off; what it did is not known. Read the "
                             "board or schematic again before acting on it. Tell the user it stopped, then try a smaller "
                             "piece (fewer nets or parts) or another way.", error=True)
            except Exception as e:
                traceback.print_exc()
                return _text(f"{type(e).__name__}: {e}", error=True)
        inner.__name__ = fn.__name__
        return inner

    tools = []

    def reg(name, desc, schema):
        def deco(fn):
            t = tool(name, desc, schema)(wrap(fn, name))
            tools.append(t)
            TOOL_NAMES.append(name)
            return t
        return deco

    # ------------------------------------------------------------------ status
    @reg("status", "The whole picture: stages, board summary, last check verdict, KiCad link, the user's recent "
         "edits and selection. Call at the start of work and whenever unsure.", {"type": "object", "properties": {}})
    async def status(args):
        tw = proj()
        out = {"project": p.name, "folder": p.root, "kind": p.cfg.get("kind"), "stages": [
            f"{s['title']}: {s['status']}" + (f" ({s['note']})" if s["note"] else "") for s in p.stages()]}
        if tw.has_pcb():
            b = await run(rt.board)
            out["board"] = b.summary()
            unplaced = [f.ref for f in b.fp_list if b.outline and not b.on_board(f)]
            out["board"]["unplaced"] = unplaced[:40]
            drc = os.path.join(tw.build, "drc.json")
            if os.path.exists(drc) and os.path.getmtime(drc) >= os.path.getmtime(tw.pcb) - 1:
                d = json.load(open(drc))
                out["board"]["drc"] = {"violations": len(d.get("violations", [])), "unrouted": len(d.get("unconnected_items", [])),
                                       "parity": len(d.get("schematic_parity", []))}
            else:
                out["board"]["drc"] = "stale or not run: run_checks with only ['drc'] for routing completeness"
        else:
            out["board"] = "no board yet (sync_board creates it from the schematic)"
        out["schematic"] = [f"{s['name_path']} ({s['file']}, {len(s['symbols'])} symbols)" for s in
                            (await run(rt.schematic_json) or {}).get("sheets", [])] if tw.has_sch() else "no schematic yet"
        cs = p.checks_summary()
        out["checks"] = cs or "not run yet"
        k = twenv.kicad()
        out["kicad"] = {"version": k.get("version"), "cli": k.get("cli")}      # installed KiCad (the link may be off)
        out["kicad_link"] = rt.live
        out["user_edits_pending"] = list(rt.user_changes)
        out["selection"] = rt.selection
        from . import scaffold
        out["toolkit"] = {"version": p.cfg.get("toolkit"), "matches_app": not scaffold.toolkit_outdated(p.root)}
        return _text(_json(out))

    # ------------------------------------------------------------------ board queries
    @reg("design", "The design in one read, compact: every part (value, part number and LCSC code, footprint, sheet, "
         "where it is on the board, not fitted) and every net (its kind -- a supply's voltage and current, a pair's partner "
         "-- and its pins). Read it first instead of querying part by part. ref: one part with every pin's name and net; "
         "net: one net with every pin.",
         {"type": "object", "properties": {"ref": {"type": "string"}, "net": {"type": "string"}}})
    async def design_q(args):
        from tw import design
        tw = proj()
        if not tw.has_sch():
            return _text("There is no schematic yet.", error=True)
        return _text(await run(design.text, tw, args.get("ref") or None, args.get("net") or None))

    @reg("notes", "Design notes: the reasoning behind a part, one of its pins, or a net, kept off the sheet. The app shows "
         "each beside what it explains (the user hovers it), and the user adds their own. The sheet keeps one plain line "
         "an engineer reads at a glance; the why, the numbers and the source go here. action: list (ref?: one part's) | "
         "add (ref, pin?, or net; why; short?: the sheet's line it goes with) | remove (id). The schematic script's own "
         "(g.note(..., why=...), g.why(...)) are rewritten each time it runs.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["list", "add", "remove"]}, "ref": {"type": "string"},
                                           "pin": {"type": "string"}, "net": {"type": "string"}, "why": {"type": "string"},
                                           "short": {"type": "string"}, "id": {"type": "string"}}, "required": ["action"]})
    async def notes_t(args):
        from tw.sch import notes as dn
        tw = proj()
        a = args["action"]
        if a == "list":
            ns = await run(dn.for_ref, tw, args["ref"]) if args.get("ref") else await run(dn.load, tw)
            if not ns:
                return _text("no design notes" + (f" on {args['ref']}" if args.get("ref") else ""))
            where = lambda x: x.get("ref", "") + (f" pin {x['pin']}" if x.get("pin") else "") if x.get("ref") else "net " + x.get("net", "")
            return _text("\n".join(f"{n['id']} [{n.get('by')}] {where(n['anchor'])}: {n.get('short') + ' -- ' if n.get('short') else ''}{n['why']}"
                                   for n in ns))
        if a == "remove":
            try:
                await run(dn.remove, tw, args.get("id") or "")
            except KeyError:
                return _text(f"no note {args.get('id')}", error=True)
            hub.emit("schematic.notes")
            return _text(f"removed {args.get('id')}")
        anchor = {"net": args["net"]} if args.get("net") else {"ref": args.get("ref"), "pin": args.get("pin")}
        if len(str(args.get("why") or "").strip()) < 8:
            return _text("why: the reasoning, in a sentence or two", error=True)
        try:
            n = await run(dn.add, tw, anchor, args["why"], args.get("short") or "", "", "claude")
        except ValueError as e:
            return _text(str(e), error=True)
        hub.emit("schematic.notes")
        return _text(f"noted {n['id']} on {n['anchor']}")

    @reg("board", "Query the board. what: summary | placement (the placement score and its parts, the constraints kept or "
         "broken, the stages, parts with no reason) | routing (the routing plan: each net auto, guided or hand, why, its "
         "rules, the router preset and how each net went last time) | escape (each BGA and fine-pitch part: tracks "
         "between its pads, whether a via fits between its balls, rings per layer, signal layers needed, whether it "
         "needs HDI) | footprints (ref, value, footprint, x, y, rot, side) | footprint (one "
         "ref: pads with nets and positions) | pads (what to draw copper to, for many at once: refs and/or nets -> each pad's "
         "net, centre, size as it lies on the board, layer; region narrows it) | nets (net -> pads) | net (one or more nets: "
         "pads, tracks, vias, length) | "
         "outline | unrouted (from the last DRC) | zones. Coordinates in mm (KiCad axes, y down). When KiCad has the "
         "board open, positions include its unsaved edits.",
         {"type": "object", "properties": {"what": {"type": "string"}, "ref": {"type": "string"},
                                           "net": {"type": "string"},
                                           "refs": {"type": "array", "items": {"type": "string"}},
                                           "nets": {"type": "array", "items": {"type": "string"}},
                                           "region": {"type": "array", "items": {"type": "number"}}},
          "required": ["what"]})
    async def board_q(args):
        tw = proj()
        if not tw.has_pcb():
            return _text("There is no board yet. Use sync_board to create it from the schematic.", error=True)
        b = await run(rt.board)
        w = args.get("what", "summary")
        live = rt._live_place if rt.live.get("board_open") else None
        region = args.get("region")

        def inreg(x, y):
            return not region or (region[0] <= x <= region[2] and region[1] <= y <= region[3])
        if w == "summary":
            return _text(_json(b.summary()))
        if w == "placement":                          # the score, the constraints, the reasons: what the user sees
            from tw import placeplan
            from tw.checks.context import Context
            plan = await run(placeplan.load, tw)
            nl, grounds = None, set()
            if tw.has_sch():
                ctx = Context(tw, offline=True)
                nl, grounds = await run(lambda: ctx.netlist), await run(ctx.ground_nets)
            sc = await run(placeplan.score, b, nl, plan, grounds)
            ev = placeplan.evaluate(b, plan)
            lines = [f"placement score {sc['total']}"] + [f"  {p_['name']}: {p_['score']} ({p_['detail']})" for p_ in sc["parts"]]
            lines += [f"constraint {'KEPT' if e['ok'] else 'BROKEN' if e['ok'] is False else '?'} [{e['constraint'].get('by')}]: {e['text']}" for e in ev]
            lines += [f"stage {k}: {'done' if plan['stages'].get(k) else 'not yet'}" for k in placeplan.STAGES]
            missing = sorted(f.ref for f in b.fp_list if f.ref not in plan["parts"] and not f.ref.startswith(("#", "H", "MH", "FID")))
            if missing:
                lines.append(f"no reason recorded for {len(missing)} parts: {', '.join(missing[:30])}")
            return _text("\n".join(lines))
        if w == "escape":                             # how the dense parts get their pins out
            from tw import escape as esc, hdi as hdimod
            plans = await run(esc.plan, tw, b)
            if not plans:
                return _text("no ball-grid or fine-pitch parts on the board")
            out = [hdimod.describe(tw.cfg)]
            for pl in plans:
                out += pl["lines"]
                if pl.get("method") and pl["kind"] == "array" and pl["method"] != "top":
                    out.append(f"  fan it out: fanout ref={pl['ref']} (method {pl['method']})")
            return _text("\n".join(out))
        if w == "routing":                            # who routes each net, as the user sees it in Board > Routing
            from tw import routeplan
            if not tw.has_sch():
                return _text("no schematic: no nets to plan", error=True)
            plan = await run(routeplan.classify, tw)
            try:
                rep = json.load(open(os.path.join(tw.build, "route-report.json"))).get("nets") or {}
            except (OSError, ValueError):
                rep = {}
            pre = routeplan.preset(tw)
            lines = [f"router preset: {routeplan.PRESETS[pre]['label']} ({routeplan.PRESETS[pre]['why']})"]
            for mode, title in (("hand", "HAND (the router leaves these; route them with copper, keeping the rules)"),
                                ("guided", "GUIDED (routed first, keeping their rules)")):
                rows = [(n, m) for n, m in sorted(plan.items()) if m["mode"] == mode]
                if rows:
                    lines.append(title)
                    for n, m in rows:
                        r = rep.get(n) or {}
                        last = f"; last route: {r['status']}" + (f", {r['note']}" if r.get("note") else "") if r.get("status") else ""
                        lines.append(f"  {n.rsplit('/', 1)[-1]}: {m['why']}" + (f" [{', '.join(m['rules'])}]" if m["rules"] else "") + last)
            auto = sorted(n.rsplit("/", 1)[-1] for n, m in plan.items() if m["mode"] == "auto")
            if auto:
                lines.append(f"AUTO ({len(auto)}): {', '.join(auto[:60])}{' ...' if len(auto) > 60 else ''}")
            return _text("\n".join(lines))
        if w == "footprints":
            rows = []
            for f in b.fp_list:
                x, y, r, sd = f.x, f.y, f.angle, f.side
                if live and f.ref in live:
                    x, y, r, sd = live[f.ref]["x"], live[f.ref]["y"], live[f.ref]["rot"], live[f.ref]["side"]
                if inreg(x, y):
                    bb = f.bbox()
                    rows.append(f"{f.ref:<7} {f.value[:18]:<18} {f.lib_id.split(':')[-1][:34]:<34} x={x:.2f} y={y:.2f} "
                                f"rot={r:g} {sd} size={bb[2] - bb[0]:.1f}x{bb[3] - bb[1]:.1f}")
            return _text("\n".join(rows) or "no footprints in that region")
        if w == "footprint":
            f = b.footprints.get(args.get("ref", ""))
            if not f:
                return _text(f"no footprint {args.get('ref')}", error=True)
            pads = [f"pad {pd.num}: {pd.net or '-'} at ({pd.x:.3f}, {pd.y:.3f}) {pd.shape} {pd.w:.2f}x{pd.h:.2f} "
                    f"{'/'.join(l for l in pd.layers if l.endswith('.Cu'))}" for pd in f.pads]
            cy = f.courtyard()
            return _text(f"{f.ref} {f.value} {f.lib_id} at ({f.x:.3f}, {f.y:.3f}) rot {f.angle:g} side {f.side}"
                         f"{' locked' if f.locked else ''}\nbbox {tuple(round(v, 2) for v in f.bbox())}"
                         f"{' courtyard ' + str(tuple(round(v, 2) for v in geom.bbox(cy[0]))) if cy else ''}\n" + "\n".join(pads))
        if w == "nets":
            np_ = b.net_pads()
            return _text("\n".join(f"{n}: " + " ".join(f"{q.ref}.{q.num}" for q in ps) for n, ps in sorted(np_.items())))
        def nets_named():
            """The nets asked for by full or short name, a trailing * for all that begin so; and the names not found."""
            asked = [str(n) for n in [args.get("net")] + list(args.get("nets") or []) if n]
            got, missing = [], []
            for a in asked:
                hit = [n for n in b.nets if n in (a, "/" + a) or n.rsplit("/", 1)[-1] == a
                       or (a.endswith("*") and (n.startswith(a[:-1]) or n.rsplit("/", 1)[-1].startswith(a[:-1])))]
                got += [n for n in hit if n not in got]
                if not hit:
                    missing.append(a)
            return got, missing
        if w == "pads":
            refs = {str(r) for r in [args.get("ref")] + list(args.get("refs") or []) if r}
            got, missing = nets_named()
            missing += sorted(refs - set(b.footprints))
            if not refs and not got and not region:
                return _text("pads: name refs, nets or a region" + (f"; not on the board: {', '.join(missing)}" if missing else ""), error=True)
            rows = []
            for q in b.pads():
                if (refs or got) and q.ref not in refs and q.net not in got or not inreg(q.x, q.y):
                    continue
                pts = [pt for pl in (q.polys or [q.poly]) for pt in pl]
                wd, ht = (max(x for x, _ in pts) - min(x for x, _ in pts), max(y for _, y in pts) - min(y for _, y in pts)) if pts else (0, 0)
                lay = "all" if q.drill else "B" if "B.Cu" in q.layers else "F"
                rows.append((q.net or "-", f"{q.ref}.{q.num} ({q.x:.3f}, {q.y:.3f}) {wd:.2f} x {ht:.2f} {lay}" + (f" drill {q.drill:g}" if q.drill else "")))
            by = {}
            for n, t in rows[:400]:
                by.setdefault(n, []).append(t)
            return _text("\n".join(f"{n}: " + "; ".join(v) for n, v in sorted(by.items())) +
                         (f"\n... {len(rows) - 400} more: narrow it with refs, nets or region" if len(rows) > 400 else "") +
                         (f"\nnot on the board: {', '.join(missing)}" if missing else ""))
        if w == "net":
            full, missing = nets_named()
            if not full:
                return _text(f"no net {', '.join(missing)}", error=True)
            out = []
            for n in full[:40]:
                pads = [f"{q.ref}.{q.num}({q.x:.2f},{q.y:.2f})" for q in b.pads() if q.net == n]
                tr = [t for t in b.tracks if t.net == n]
                vi = [v for v in b.vias if v.net == n]
                out.append(f"{n}: {len(pads)} pads {' '.join(pads)}\n{len(tr)} tracks, {sum(t.length() for t in tr):.1f} mm, "
                           f"widths {sorted({round(t.w, 3) for t in tr})}, layers {sorted({t.layer for t in tr})}; {len(vi)} vias")
            return _text("\n".join(out) + (f"\nno net {', '.join(missing)}" if missing else ""))
        if w == "outline":
            return _text(_json({"bbox": b.bbox(), "size": b.size(), "loops": [[(round(x, 2), round(y, 2)) for x, y in l][:64]
                                                                            for l in b.outline], "open_pieces": len(b.outline_open)}))
        if w == "zones":
            return _text("\n".join(f"{'rule area' if z.is_rule_area else 'zone'} '{z.name}' net={z.net or '-'} layers={z.layers} "
                                   f"priority={z.priority} keepout={z.keepout}" for z in b.zones) or "no zones")
        if w == "unrouted":
            f = os.path.join(tw.build, "drc.json")
            if not os.path.exists(f):
                return _text("no DRC yet: run_checks with only ['drc']")
            d = json.load(open(f))
            rows = [" to ".join(i.get("description", "")[:60] for i in u.get("items", [])[:2]) for u in d.get("unconnected_items", [])]
            return _text(f"{len(rows)} unrouted (DRC {d.get('date', '')}):\n" + "\n".join(rows[:200]))
        return _text(f"unknown 'what': {w}", error=True)

    @reg("find", "Where things are and how far apart, from the copper itself. Use it instead of writing a script that reads "
         "the board. ask: near (of, radius: everything within that distance, nearest first) | gap (of, to: the smallest "
         "distance between two things) | region (box) | copper (net, layer, narrower, wider: its tracks and vias) | path "
         "(of, to: two pins; length, narrowest piece, vias, resistance) | via_spots (of, net, radius, d, drill, clearance: "
         "where a via fits) | changes (since: a commit from the history; default the last checkpoint). A place is a part "
         "(U3), a pin (U3.4), a net (GND), edge, or a point (\"12.5,30\"). near, region and copper take kinds, layer, net and "
         "limit. Several questions can go in one call as `questions`. Distances are mm, copper edge to copper edge on the "
         "layers both share.",
         {"type": "object", "properties": {**FIND_PROPS, "questions": {"type": "array", "items": {"type": "object", "properties": FIND_PROPS}}}})
    async def find_q(args):
        from tw import find
        tw = proj()
        if not tw.has_pcb():
            return _text("There is no board yet.", error=True)
        b = await run(rt.board)
        qs = args.get("questions") or [args]
        out, bad = [], 0
        for q in qs[:20]:
            try:
                old = await run(_board_at, p, q.get("since")) if q.get("ask") == "changes" else None
                a = await run(find.answer, b, q, old)
            except ValueError as e:
                a, bad = str(e), bad + 1
            out.append((f"{q.get('ask')} {q.get('of') or q.get('net') or q.get('box') or ''}".strip() + ":\n" if len(qs) > 1 else "") + a)
        return _text("\n\n".join(out)[:30000], error=bad == len(qs))

    # ------------------------------------------------------------------ helpers
    if (app.settings.get("lookup_model") or "off") != "off":
        @reg("research", "Hand look-ups to helpers on a cheaper model: part numbers and alternatives, stock and prices, values, "
             "limits and pinouts from data sheets, application notes. questions: up to 8, each complete in itself (the "
             "helper sees nothing else: name the part, the package and what the answer is for). They run at the same time "
             "and answer briefly with their sources. Ask everything you need for a step in one call. Check a pinout or a "
             "limit the design depends on against the page they cite.",
             {"type": "object", "properties": {"questions": {"type": "array", "items": {"type": "string"}}}, "required": ["questions"]})
        async def research_t(args):
            from . import research
            rows = await research.ask(app, rt, args.get("questions") or [])
            if not rows:
                return _text("questions: what to look up", error=True)
            rt.helper_cost += sum(r["cost"] for r in rows)
            return _text("\n\n".join(f"## {r['q']}\n" + (f"No answer: {r['error']}" if r.get("error") else r["a"] + ("\n(from earlier look-ups)" if r.get("cached") else ""))
                                     for r in rows), error=all(r.get("error") for r in rows))

    @reg("design_review", "An independent review of the whole design by a second Claude that has not seen your reasoning: it "
         "opens the files and the data sheets and looks for what is wrong. action: run (at verification, once the checks "
         "are clean, and before the release; it takes a few minutes; focus: something to look at hard) | list (its findings "
         "and how each stands) | answer (id, how: fixed | declined, text: what you changed, or why it is right as it is). "
         "Answer every finding; the user reads them on the Sign-off page.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["run", "list", "answer"]}, "focus": {"type": "string"},
                                           "id": {"type": "string"}, "how": {"type": "string", "enum": ["fixed", "declined"]},
                                           "text": {"type": "string"}}, "required": ["action"]})
    async def design_review_t(args):
        from . import reviewer
        a = args["action"]
        if a == "answer":
            try:
                f = await run(reviewer.answer, p, args.get("id") or "", args.get("how") or "", args.get("text") or "")
            except ValueError as e:
                return _text(str(e), error=True)
            hub.emit("design.review", **reviewer.load(p))
            return _text(f"{f['id']} {f['state']}")
        if a == "run":
            d = await reviewer.design_review(app, rt, args.get("focus") or "")
            rt.helper_cost += d.get("cost") or 0.0
        return _text(reviewer.as_text(reviewer.load(p)))

    # ------------------------------------------------------------------ pointing at things
    @reg("show", "Point at parts, nets or places on the user's screen (the board or schematic view highlights them and "
         "zooms there; KiCad selects them when the board is open). Use it whenever you talk about specific parts.",
         {"type": "object", "properties": {
             "refs": {"type": "array", "items": {"type": "string"}}, "nets": {"type": "array", "items": {"type": "string"}},
             "points": {"type": "array", "items": {"type": "object"}}, "region": {"type": "array", "items": {"type": "number"}},
             "note": {"type": "string"}, "view": {"type": "string", "enum": ["board", "schematic"]},
             "select_in_kicad": {"type": "boolean"}}})
    async def show(args):
        refs, nets = args.get("refs") or [], args.get("nets") or []
        hub.emit("highlight", refs=refs, nets=nets, points=args.get("points") or [], region=args.get("region"),
                 note=args.get("note", ""), view=args.get("view", "board"))
        n = 0
        if (refs or nets) and args.get("select_in_kicad", True) and rt.live.get("board_open"):
            link = await run(twlive.link_for, p.tw.pcb)
            if link:
                try:
                    n = await run(link.highlight, refs, nets)
                except Exception as e:
                    return _text(f"shown in the app; KiCad selection failed: {e}")
        return _text("shown" + (f"; {n} items selected in KiCad" if n else ""))

    @reg("annotate", "Pin notes on the board view (proposals, questions, issues) at board coordinates; they stay until "
         "cleared. items: [{x, y, text, kind: note|proposal|issue}]",
         {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "object"}},
                                           "clear": {"type": "boolean"}}})
    async def annotate(args):
        path = os.path.join(p.state_dir(), "annotations.json")
        cur = [] if args.get("clear") or not os.path.exists(path) else json.load(open(path))
        for it in args.get("items") or []:
            cur.append({"x": float(it["x"]), "y": float(it["y"]), "text": str(it.get("text", "")),
                        "kind": it.get("kind", "note"), "t": time.time()})
        json.dump(cur, open(path, "w"), indent=1)
        hub.emit("annotations", items=cur)
        return _text(f"{len(cur)} annotations on the board")

    @reg("review", "The user's review flags: comments they left on the board, schematic or 3D view, or picked from the "
         "checks, each a request (do it) or a question (your opinion), some with marks they drew (a route sketch, an "
         "area, an arrow), each a thread. action: list (status: active (default: open or sent to you) | open | sent | done "
         "| declined | answered | all) | reply (id, text: what you changed, or your answer and reasons, outcome: done (you "
         "made the change) | declined (you disagree: nothing changed, say why) | answered (a question that needed no "
         "change)) | add (text, view: board | schematic, x, y, sheet, refs: flag something for the user to look at). "
         "Reply to every flag you were sent once you have dealt with it; the user sees each turn green (done), red "
         "(declined) or blue (answered).",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["list", "reply", "resolve", "add"]},
                                           "id": {"type": "string"}, "outcome": {"type": "string", "enum": ["done", "declined", "answered"]},
                                           "status": {"type": "string"}, "note": {"type": "string"},
                                           "text": {"type": "string"}, "view": {"type": "string"}, "x": {"type": "number"},
                                           "y": {"type": "number"}, "sheet": {"type": "string"},
                                           "refs": {"type": "array", "items": {"type": "string"}}},
          "required": ["action"]})
    async def review_t(args):
        from .review import Review, OLD
        r = Review(p)
        a = args["action"]
        if a == "list":
            fl = r.flags(args.get("status") or "active")
            return _text("\n\n".join(Review.describe(f) + f"\n  status: {f['status']}" for f in fl) or "no flags with that status")
        if a in ("reply", "resolve"):
            outcome = args.get("outcome") or OLD.get(args.get("status"), args.get("status")) or "done"
            text = (args.get("text") or args.get("note") or "").strip()
            if len(text) < 3:
                return _text("text: what you changed, or your answer and why", error=True)
            try:
                f = r.reply(args.get("id", ""), text, who="claude", outcome=outcome)
            except KeyError:
                return _text(f"no flag {args.get('id')}: list them first", error=True)
            except ValueError as e:
                return _text(str(e), error=True)
            hub.emit("review.changed", flags=r.flags())
            left = len(r.flags("active"))
            return _text(f"{f['id']} {outcome}" + (f"; {left} flag(s) still open or sent" if left else "; no flags left"))
        where = {"x": args.get("x"), "y": args.get("y"), "sheet": args.get("sheet"), "refs": args.get("refs")}
        f = r.add(args.get("view") or "board", args.get("text", ""), where, source="claude")
        hub.emit("review.changed", flags=r.flags())
        return _text(f"added {f['id']} for the user")

    # ------------------------------------------------------------------ editing the board
    async def _apply(ops, what, pace=None):
        tw = proj()
        rt.mark_self(10)
        pace = app.settings.get("live_pace_s") if pace is None else pace
        link = await run(twlive.link_for, tw.pcb) if rt.live.get("board_open") else None
        if link and all(o.get("op") in pcb.LIVE_OPS for o in ops):
            res = await run(link.apply, ops, None, pace if any(o.get("op") == "move" for o in ops) else 0.0)
            res["via"] = "live"
            if res.get("ok"):
                await run(link.save)
        else:
            res = await run(pcb.apply, tw, ops)
        rt.mark_self(4)
        moves = [c for c in res.get("changes", []) if c.get("kind") == "move"]
        if moves:
            hub.emit("board.moves", moves=moves, via=res.get("via"))
        hub.emit("board.edit", what=what, via=res.get("via"), ok=res.get("ok"))
        return res

    @reg("place", "Move footprints: moves [{ref, x, y, rot?, side?: F|B, locked?, why}] (mm, KiCad axes, rot CCW degrees). "
         "why: one plain line the user reads when they pick the part (\"2 mm from U3 pin 7, GND via beside it\"). Place in "
         "stages: fixed (connectors, holes, what the floorplan fixed), main (the main chips), support (their decoupling, "
         "crystals, pull-ups), rest -- stage: the one these moves belong to; done: true when that stage is finished. "
         "constraints: [{kind: near (ref, to: U3 or U3.7, max_mm) | together (refs, max_mm) | away (ref, from: [refs], "
         "min_mm) | edge (ref, edge: left|right|top|bottom|any) | side (ref, side: F|B), why}] to keep from now on; the "
         "user sets theirs in the app, and a move that breaks one is reported. Shown animated in the app and, with the "
         "board open in KiCad, applied live as one undo step. Returns overlaps and off-board parts among the moved ones. "
         "Locked parts are refused: the user's stay where they are; one you locked yourself, unlock first (copper, op "
         "lock). propose: true when the user asked you to suggest placement: nothing moves; the moves (each with why) are "
         "drawn as ghosts for them to take; replies: [{note: its number, text, outcome: followed | declined}], one per "
         "note; summary.",
         {"type": "object", "properties": {"moves": {"type": "array", "items": {"type": "object"}}, "propose": {"type": "boolean"},
                                           "stage": {"type": "string", "enum": ["fixed", "main", "support", "rest"]}, "done": {"type": "boolean"},
                                           "constraints": {"type": "array", "items": {"type": "object"}},
                                           "replies": {"type": "array", "items": {"type": "object"}}, "summary": {"type": "string"}},
          "required": ["moves"]})
    async def place(args):
        from tw import placeplan
        moves = args.get("moves") or []
        b0 = await run(rt.board)
        tw_ = proj()
        for c in args.get("constraints") or []:
            try:
                await run(placeplan.add_constraint, tw_, c, "claude")
            except ValueError as e:
                return _text(f"constraint: {e}", error=True)
        if args.get("propose"):                          # a suggestion for the user: nothing moves
            from . import boardedit
            try:
                d = await run(boardedit.propose, p, b0, moves, args.get("replies"), args.get("summary") or "")
            except ValueError as e:
                return _text(str(e), error=True)
            hub.emit("board.proposal", proposal=d)
            missing = [i + 1 for i in range(len(d.get("notes") or [])) if not any(r["note"] == i + 1 for r in d.get("replies") or [])]
            return _text(f"suggested {len(d['moves'])} moves for the user to take" +
                         (f"; reply to note{'s' if len(missing) > 1 else ''} {', '.join(map(str, missing))} too" if missing else ""))
        locked = sorted(m.get("ref") for m in moves if b0 is not None and m.get("ref") in b0.footprints and b0.footprints[m["ref"]].locked)
        if locked:                                       # the user's: never touched (ask them, or leave it)
            return _text(f"{', '.join(locked)} {'is' if len(locked) == 1 else 'are'} locked: leave {'it' if len(locked) == 1 else 'them'} where "
                         "they are (the user's), or unlock first if you locked it yourself", error=True)
        ops = [dict(op="move", **{k: v for k, v in m.items() if k in ("ref", "x", "y", "rot", "side", "locked")}) for m in moves]
        res = await _apply(ops, f"placed {len(ops)} parts")
        if not res.get("ok"):
            return _text(f"placement failed: {_json(res.get('results', res))}", error=True)
        b = await run(rt.board)
        moved = {m["ref"] for m in moves}
        notes = []
        from tw.checks.placement import _polys_overlap
        for f in b.fp_list:
            if f.ref in moved and b.outline and not b.on_board(f):
                notes.append(f"{f.ref} is outside the board outline")
        cys = [(f, l) for f in b.fp_list for l in f.courtyard()]
        for f, l in cys:
            if f.ref not in moved:
                continue
            bf = geom.bbox(l)
            for g, m in cys:
                if g is f or g.side != f.side or not geom.bbox_overlap(bf, geom.bbox(m)):
                    continue
                if _polys_overlap(l, m):
                    notes.append(f"{f.ref} courtyard overlaps {g.ref}")
        whys = {m["ref"]: m.get("why") for m in moves if m.get("ref") and m.get("why")}
        if whys:
            await run(placeplan.set_why, tw_, whys, args.get("stage"), "claude")
        plan = await run(placeplan.load, tw_)
        broken = [e["text"] for e in placeplan.evaluate(b, plan) if e["ok"] is False and
                  (moved & set([e["constraint"].get("ref")] + list(e["constraint"].get("refs") or []) + list(e["constraint"].get("from") or [])))]
        unexplained = sorted(r for r in moved if r not in plan["parts"])
        tail = ""
        if broken:
            tail += "\nBreaks a constraint (fix it, or tell the user why it cannot be kept): " + "; ".join(broken)
        if unexplained:
            tail += f"\nNo reason given for {', '.join(unexplained[:10])}: add why to each move (the user reads it)."
        if args.get("done") and args.get("stage"):
            await run(placeplan.mark_stage, tw_, args["stage"])
            hub.emit("placement.changed")
            if app.settings.get("placement_stop_stages"):
                tail += (f"\nThe {args['stage']} stage is done. The user asked to check each placement stage: stop here, say in "
                         "two or three lines what you placed and why, and wait for their OK before the next stage.")
        hub.emit("placement.changed")
        return _text(f"placed {len(ops)} parts ({res.get('via')})" + ("; " + "; ".join(sorted(set(notes))) if notes else
                                                                      "; no courtyard overlaps among them") + tail)

    @reg("arrange", "The placement solver places the parts for you: the main chips where their connections pull them (inside "
         "their floorplan blocks), each decoupling capacitor, pull-up or series part at the chip pin it serves (the "
         "placement plan's near constraints first), then every part moved, turned and swapped until the connections are "
         "short, the rules kept and the channels between the chips open, nothing overlapping, small parts in rows. It takes "
         "about ten seconds. Good for the small parts of a whole board at once, after you have placed the main ones. Locked parts, connectors, holes and the "
         "fixed stage stay where they are. Set the rules first (place with constraints: near, together, away, edge, side): "
         "the solver keeps them. refs: only these parts; keep: refs to leave as they are; propose: true draws the result as "
         "ghosts for the user to take (nothing moves); routable (default on boards of four or more layers): the result "
         "is checked against the route plan, and parts where the channels overflow get more room and are placed again. "
         "Returns the moves and the placement score before and after.",
         {"type": "object", "properties": {"refs": {"type": "array", "items": {"type": "string"}},
                                           "keep": {"type": "array", "items": {"type": "string"}},
                                           "propose": {"type": "boolean"}, "routable": {"type": "boolean"}}})
    async def arrange(args):
        from tw import place as placemod, placeplan
        tw_ = proj()

        def scored():
            import glob as _g
            from tw.netlist import Netlist
            b_ = Board.load(tw_.pcb)
            f = sorted(_g.glob(os.path.join(tw_.build, "*.net")))
            try:
                nl = Netlist.load(f[0]) if f else None
            except Exception:
                nl = None
            return placeplan.score(b_, nl, placeplan.load(tw_)).get("total")
        before = await run(scored)
        b_now = await run(rt.board)
        routable = args.get("routable", b_now is not None and len(b_now.copper) >= 4)
        r = await run(placemod.arrange_routable if routable else placemod.arrange, tw_, args.get("refs"), args.get("keep") or ())
        moves = r["moves"]
        if not moves:
            return _text("The solver keeps the placement as it is: nothing it can reach is shorter.")
        if args.get("propose"):
            from . import boardedit
            b0 = await run(rt.board)
            try:
                d = await run(boardedit.propose, p, b0, [{k: v for k, v in m.items() if k != "op"} for m in moves], None,
                              f"The placement solver: {len(moves)} parts, connections {r['cost_before']:.0f} -> "
                              f"{r['cost_after']:.0f} mm")
            except ValueError as e:
                return _text(str(e), error=True)
            hub.emit("board.proposal", proposal=d)
            return _text(f"suggested {len(moves)} moves for the user to take (connections {r['cost_before']:.0f} -> "
                         f"{r['cost_after']:.0f} mm by the solver's measure)")
        ops = [{k: v for k, v in m.items() if k != "why"} for m in moves]
        b_before = await run(rt.board)
        back = [{"op": "move", "ref": f.ref, "x": f.x, "y": f.y, "rot": f.angle} for f in (b_before.fp_list if b_before else [])
                if f.ref in {m["ref"] for m in moves}]
        res = await _apply(ops, f"placed {len(ops)} parts")
        if not res.get("ok"):
            return _text(f"placement failed: {_json(res.get('results', res))}", error=True)
        after = await run(scored)
        if before is not None and after is not None and after < before:      # never worse than it was: put it back
            await _apply(back, "placement put back")
            return _text(f"The solver's placement scored {after}, below the board as it was ({before}): every part is back "
                         "where it was. Place by hand where the score's parts say it falls short (board what=placement).")
        await run(placeplan.set_why, tw_, {m["ref"]: m["why"] for m in moves}, None, "solver")
        hub.emit("placement.changed")
        po = r.get("plan_over")
        return _text(f"placed {len(moves)} parts ({r['parts']['main']} main, {r['parts']['support']} support, "
                     f"{r['parts']['fixed']} left as they were); placement score {before} -> {after}"
                     + (f"; the route plan finds {po:.0f} tracks more than the channels hold" if po else
                        "; the route plan fits every channel" if po == 0 else "")
                     + (f". Rules it could not keep: {'; '.join(r['rules'][:12])}" if r.get("rules") else "; every rule kept")
                     + ". Look at the board and move what you would place otherwise (place); then route.")

    async def _tune():
        """Every pair and length group brought within its budget by meanders, in words."""
        from tw.route import tune
        rt.mark_self(20)
        r = await run(lambda: tune.tune(proj(), log=lambda m: None))
        rt.mark_self(4)
        hub.emit("board.changed", version=-1, source="tracewright")
        return ("tuned " + "; ".join(f"{'/'.join(n.rsplit('/', 1)[-1] for n in x['nets'])} +{x['added_mm']:g} mm" for x in r["tuned"])
                if r["tuned"] else "nothing to tune: every pair and length group is within its budget" if not r["left"] else "nothing tuned") + \
            ("; still short: " + "; ".join(x["why"] for x in r["left"]) if r["left"] else "")

    async def _stitch(net):
        """Fill, vias into the net's loose pour islands, and what is left loose, in words."""
        from tw.pcb import stitch
        from tw.board import Board
        tw = proj()
        rt.mark_self(20)
        vias = await run(lambda: stitch.repair(tw, net))
        b = await run(Board.load, tw.pcb)
        full = next((n for n in b.nets if n == net or n.rsplit("/", 1)[-1] == net), None)
        if full is None:
            return f"stitch: no net {net}"
        left = await run(lambda: stitch.stray(b, full))
        rt.mark_self(4)
        hub.emit("board.changed", version=-1, source="tracewright")
        return (f"{net}: {len(vias)} stitching via{'s' if len(vias) != 1 else ''} added" +
                (" at " + ", ".join(f"({v['x']:.2f}, {v['y']:.2f})" for v in vias[:12]) if vias else "") +
                (f"; still loose, no room for a via: " + ", ".join(f"{l} at ({x}, {y})" for l, (x, y) in left[:10]) if left else
                 "; no loose island left"))

    @reg("copper", "Board operations, in mm: ops, a list of {op: tracks, items: [{net, layer, a: [x, y], b: [x, y], w}]} | "
         "{op: vias, items: [{net, x, y, d, drill}]} | {op: delete, nets?: [...], kinds?: [track, via], region?: [x0, y0, x1, y1], "
         "uuids?: [...]} (nets and region together: those nets' tracks with both ends in the region) | {op: track_set, uuid, a?, b?, w?, layer?} | {op: via_set, uuid, x?, y?, d?, "
         "drill?} | {op: zone, net, layers, polygon: [[x, y], ...], name?, priority?, clearance?} | {op: zone_set, uuid, polygon?, ...} | "
         "{op: rule_area, name, layers, polygon, no_tracks?, no_vias?, no_pour?} | {op: outline, rect: [x0, y0, x1, y1], radius?} or "
         "{polygon} | {op: cutout, polygon} or {op: cutout, slot: {a, b, w}} (an internal cut-out or milled slot; remove: true takes "
         "it away) | {op: text, text, x, y, layer, size?} | {op: lock, refs, locked} | {op: value, ref, value} | {op: fill} | "
         "{op: stitch, net?} (fills the pours, then a via in every loose island of the net's pour that has room for one; GND "
         "unless named) | {op: tune} (meanders: every pair within its skew budget, every length group, checks.length_groups or a "
         "skew rule of the board, within its tolerance; pairs are lengthened as pairs; run it again after moving copper). "
         "board what=net lists a net's tracks with their uuids. Tracks, vias and deletes go live into KiCad when it has the "
         "board open; the others save KiCad's copy, edit the file and reload it.",
         {"type": "object", "properties": {"ops": {"type": "array", "items": {"type": "object"}}}, "required": ["ops"]})
    async def copper(args):
        ops = args.get("ops") or []
        sew = [str(o.get("net") or "GND") for o in ops if o.get("op") == "stitch"]
        match = any(o.get("op") == "tune" for o in ops)
        ops = [o for o in ops if o.get("op") not in ("stitch", "tune")]
        said = []

        async def after():                                # what works on the finished copper, once the rest is laid
            if match:
                said.append(await _tune())
            for net in sew:
                said.append(await _stitch(net))
        if (sew or match) and not ops:
            await after()
            return _text("; ".join(said))
        res = await _apply(ops, f"{len(ops)} board operations")
        if res.get("ok"):
            await after()
        bad = [r for r in res.get("results", []) if not r.get("ok")]
        took = [r.get("result") for r in res.get("results", []) if r.get("op") == "delete" and r.get("ok")]
        return _text(f"{'done' if res.get('ok') else 'FAILED'} via {res.get('via')}: " +
                     ("; ".join(f"{r['op']}: {r.get('error')}" for r in bad) if bad else f"{len(ops)} ops applied") +
                     ("; deleted " + ", ".join(f"{n} item{'s' if n != 1 else ''}" for n in took if isinstance(n, int)) +
                      " (check that is all you meant)" if any(isinstance(n, int) and n for n in took) else "") +
                     ("; " + "; ".join(said) if said else ""),
                     error=not res.get("ok"))

    @reg("sync_board", "Update the board from the schematic (KiCad's 'Update PCB from Schematic', headless): new parts "
         "are added parked right of the board, changed footprints swapped in place, nets updated; placement and "
         "routing kept. Creates the board if there is none. remove_extra deletes footprints no longer in the schematic.",
         {"type": "object", "properties": {"remove_extra": {"type": "boolean"}}})
    async def sync_board(args):
        tw = proj()
        rt.mark_self(20)
        res = await run(pcb.sync, tw, bool(args.get("remove_extra")))
        rt.mark_self(4)
        hub.emit("board.changed", version=-1, source="tracewright")
        return _text(_json(res), error=not res.get("ok"))

    @reg("stackup", "The board's copper layers, 2 to 12: which are signal layers (and the direction each is routed in) "
         "and which are planes (and their nets), on the fab's standard build. Decide it from the design: 2 layers for "
         "simple, slow boards; 4 (signal, GND, supply, signal) once there is anything fast (USB, Ethernet, fast SPI, "
         "MIPI), a fine-pitch QFN/BGA to fan out, or EMC to meet; 6 or more for several fast interfaces, a BGA with "
         "many rows or many supplies (board what=escape says how many signal layers each BGA needs). With HDI on "
         "(the user's choice), microvias land on the layer under each outer one: make it a signal layer. Every signal layer next to a plane (its return path and impedance); two signal "
         "layers side by side routed crosswise (x and y); a ground plane under every fast layer. The router routes on "
         "the signal layers only, each in its direction; planes are poured over the whole board. action: show (what the "
         "board has, the plan, the agreed limit, the builds) | plan (layers, preset?, roles?: per layer F.Cu first, "
         "signal | plane, planes?: {layer: net}, directions?: {layer: x | y | any}, why: one or two plain sentences "
         "for the user) | apply (the saved plan onto the board: layer count, plane layers, the build, the plane pours; "
         "again once the board has its outline). The agreed limit (the user's layer count) is not changed without "
         "asking the user.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["show", "plan", "apply"]},
                                           "layers": {"type": "integer"}, "preset": {"type": "string"},
                                           "roles": {"type": "array", "items": {"type": "string"}},
                                           "planes": {"type": "object"}, "directions": {"type": "object"},
                                           "why": {"type": "string"}},
          "required": ["action"]})
    async def stackup_t(args):
        from tw import stackup, constraints
        from tw.board import Board
        tw = proj()
        a = args["action"]
        limit = (constraints.get(p.cfg) or {}).get("layers")
        b = await run(Board.load, tw.pcb) if tw.has_pcb() else None
        nets = {}
        if b is not None:
            for pd in b.pads():
                if pd.net and not pd.net.startswith("unconnected-"):
                    nets[pd.net] = nets.get(pd.net, 0) + 1
        plan = stackup.get(p.cfg)
        if a == "show":
            lines = []
            if b is not None:
                kinds = {n: t for _, n, t, _ in b.layers}
                lines.append("board: " + ", ".join(f"{l} ({kinds.get(l, '?')})" for l in b.copper) + f", {b.thickness:g} mm")
            else:
                lines.append("no board yet")
            lines.append("agreed limit: " + (f"{limit} copper layers" if limit else "none set"))
            lines.append("plan: " + (stackup.describe(plan) if plan else "none (2 signal layers; inner layers, if any, are planes)"))
            from tw import hdi as hdimod
            lines.append(hdimod.describe(p.cfg) + ("" if hdimod.on(p.cfg) else " (the user turns it on; offer it when a part cannot escape without it: board what=escape)"))
            if plan and plan.get("why"):
                lines.append("why: " + plan["why"])
            if plan and b is not None and len(b.copper) != plan["layers"]:
                lines.append(f"the board has {len(b.copper)} copper layers: apply the plan")
            lines.append("builds: " + "; ".join(f"{k} ({v['title']})" for k, v in stackup.PRESETS.items()))
            n = plan["layers"] if plan else (limit or (len(b.copper) if b is not None else 4))
            if n in stackup.COUNTS:
                h = hdimod.get(p.cfg)
                lines.append(f"a starting point for {n}:\n" + stackup.describe(stackup.default_plan(n, nets, hdi=h["on"] and h["microvias"])))
            return _text("\n".join(lines))
        if a == "plan":
            why = (args.get("why") or "").strip()
            if len(why) < 12:
                return _text("why: one or two plain sentences for the user (what needs these layers)", error=True)
            want = {k: args[k] for k in ("layers", "preset", "roles", "planes", "directions") if args.get(k) is not None}
            want["why"] = why
            from tw import hdi as hdimod
            new, probs = stackup.validate(want, nets or None, limit, hdimod.get(p.cfg))
            errs = [t for s_, t in probs if s_ == "error"]
            if errs:
                return _text("not saved: " + "; ".join(errs), error=True)
            p.reload()
            p.cfg["stackup"] = new
            await run(p.save)
            hub.emit("project.changed", summary=p.summary())
            warns = [t for s_, t in probs if s_ == "warning"]
            return _text(stackup.describe(new) + ("\nwarnings: " + "; ".join(warns) if warns else "") +
                         "\nsaved; action apply puts it on the board")
        if not plan:
            return _text("no plan yet: action plan first", error=True)
        if b is None:
            return _text("no board yet: sync_board first (it is made with the plan's layer count)", error=True)
        from tw import hdi as hdimod
        plan, probs = stackup.validate(plan, nets or None, limit, hdimod.get(p.cfg))
        errs = [t for s_, t in probs if s_ == "error"]
        if errs:
            return _text("the plan does not hold: " + "; ".join(errs), error=True)
        rt.mark_self(60)
        res = await run(stackup.apply, tw, plan)
        rt.mark_self(4)
        hub.emit("board.changed", version=-1, source="tracewright")
        if not res.get("ok"):
            return _text(res.get("error") or "the stack-up did not apply", error=True)
        return _text("applied: " + "; ".join(res.get("did", [])))

    @reg("fanout", "Fan out a ball-grid part before routing: a via for every ball that needs one -- signal balls past the "
         "rings the top layer takes out, every power and ground ball (to its plane). method: dog-bone (a short stub to a "
         "via between four balls, the default when one fits), via-in-pad or microvia (HDI: only when the user has turned "
         "it on). Adds the neck-down area and plane patches under the part so DRC and the pours hold. Read board "
         "what=escape first; route afterwards (the router starts from the vias).",
         {"type": "object", "properties": {"ref": {"type": "string"}, "method": {"type": "string", "enum": ["dog-bone", "via-in-pad", "microvia"]}},
          "required": ["ref"]})
    async def fanout_tool(args):
        from tw import escape as esc
        tw = proj()
        if not tw.has_pcb():
            return _text("no board yet", error=True)
        try:
            ops, summ = await run(esc.fanout, tw, args["ref"], args.get("method"))
        except ValueError as e:
            return _text(str(e), error=True)
        if not ops:
            return _text(f"{args['ref']}: {summ.get('note', 'nothing to fan out')}")
        rt.mark_self(60)
        res = await run(pcb.apply, tw, ops)
        rt.mark_self(4)
        hub.emit("board.changed", version=-1, source="tracewright")
        if not res.get("ok"):
            return _text("the fan-out did not apply: " + "; ".join(r.get("error", "") for r in res.get("results", []) if not r.get("ok")), error=True)
        return _text(f"{summ['ref']}: {summ['vias']} vias ({summ['method']})" + (f", {summ['stubs']} stubs" if summ.get("stubs") else "")
                     + ". Next: route; run_checks drc and hdi.vias.")

    @reg("routability", "Can the board be routed in its room and layers, before routing it: each BGA's escape against the "
         "signal layers (with a spare layer, or tight), the crowded lines across the board (nets that must cross against "
         "the tracks that fit), the tracks' demand against the free area, and the route plan run on the board as it stands "
         "(where it asks more of a channel than fits, and the parts there). Says fine, tight or impossible, with fixes "
         "(more layers, a larger board, moved parts). Read it after placement, before breakout and route: a board short "
         "of room is fixed by placement, not by routing longer.",
         {"type": "object", "properties": {}})
    async def routability_tool(args):
        from tw import routability
        tw = proj()
        if not tw.has_pcb():
            return _text("no board yet", error=True)
        r = await run(lambda: routability.estimate(tw, deep=True))
        return _text(f"{r['verdict']}: " + "; ".join(r["lines"]) + ("\nfixes: " + "; ".join(r["fixes"]) if r["fixes"] else ""))

    @reg("breakout", "Bring the pins of every BGA and fine-pitch part out before routing (the way a person starts a dense "
         "board): a dog-bone via for each ball that needs one, then layer by layer, outer rings first, each signal ball's "
         "track out to the edge of the ball field -- its port, where route takes the net up; beside fine-pitch parts whose "
         "nets change layer (a connector on the bottom), a via for each pad in two staggered rows. make_room: first move "
         "the parts under a BGA (its bottom capacitors) a fraction of a mm so every ball has a via spot. refs: only these "
         "parts. Then route; escapes the route did not use are taken off again.",
         {"type": "object", "properties": {"refs": {"type": "array", "items": {"type": "string"}}, "make_room": {"type": "boolean"}}})
    async def breakout_tool(args):
        from tw import breakout
        tw = proj()
        if not tw.has_pcb():
            return _text("no board yet", error=True)
        rt.mark_self(120)
        lines = []
        if args.get("make_room"):
            mr = await run(breakout.make_room, tw, args.get("refs") or None, True, 0.8, lambda m: None)
            lines += [f"{x['ref']}: {x['with_a_spot_after']} of {x['balls_needing_vias']} balls with a via spot (was "
                      f"{x['with_a_spot_before']}), {len(mr['moves'])} parts under it moved" for x in mr["parts"]]
        rep = await run(breakout.run, proj(), args.get("refs") or None, True, lambda m: None)
        rt.mark_self(4)
        hub.emit("board.changed", version=-1, source="tracewright")
        for r in rep["parts"]:
            if r["kind"] == "array":
                lines.append(f"{r['ref']}: {r['escaped']} of {r['signals'] - r['under']} signal balls out ("
                             + ", ".join(f"{k} {v}" for k, v in r["by_layer"].items()) + f"), {r['vias']} vias"
                             + (f"; not out: {', '.join(x['pad'] + ' ' + x['net'].rsplit('/', 1)[-1] for x in sig_left[:12])}"
                                if (sig_left := [x for x in r["left"] if x.get("ring") is not None]) else "")
                             + (f"; NO VIA TO ITS PLANE (unconnected until there is room for one): "
                                f"{', '.join(x['pad'] + ' ' + x['net'].rsplit('/', 1)[-1] for x in pl_left[:16])}"
                                if (pl_left := [x for x in r["left"] if x.get("ring") is None]) else ""))
            else:
                lines.append(f"{r['ref']}: {r['vias']} vias beside {r['pads']} pads" + (f", {len(r['left'])} without room" if r["left"] else ""))
        if rep.get("error"):
            return _text("the breakout did not apply: " + rep["error"], error=True)
        return _text("\n".join(lines) + "\nNext: route (it takes each net up at its port); run_checks drc.")

    @reg("pins", "Pins chosen from the layout, so lines leave a chip in the order their parts sit instead of crossing. kind "
         "gpio (the default when the board has a microcontroller): signals that need only a plain GPIO (LEDs, buttons, chip "
         "selects, enables, interrupts; on ESP32 and nRF52 also UART, SPI, I2C and PWM, which the GPIO matrix routes anywhere) "
         "moved to the microcontroller pins that face their parts; boot straps, debug, crystal, USB, ADC and timer lines stay. "
         "Declare a net free to move with g.net(..., swap=\"gpio\") or keep one with swap=\"no\". kind connector: on a "
         "breakout board, free GPIO moved among a connector's pins to follow their escapes. action propose (default): the "
         "moves, crossings before and after; apply: the schematic drawn again on the new pins (design/pin-plan.json), the "
         "board updated, the moved nets' copper taken up, docs/pin-plan.md and firmware/pins.h. Apply GPIO moves yourself "
         "after placement, before routing, or when routing is tangled at a microcontroller -- say every move to the user "
         "(their firmware's pin map changes). Ask the user first when they wrote firmware already or the board is routed by "
         "hand. tracewright.json pinplan.fixed keeps nets or parts as they are.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["propose", "apply"]},
                                           "kind": {"type": "string", "enum": ["gpio", "connector"]}}})
    async def pins_tool(args):
        from tw import pinplan, gpioswap
        tw = proj()
        if not tw.has_pcb():
            return _text("no board yet", error=True)
        kind = args.get("kind")
        plan = None
        if kind != "connector":
            plan = await run(gpioswap.propose, tw, None, lambda m: None)
            if kind is None and not plan["chips"]:
                plan = None
        if plan is None:
            plan = await run(pinplan.propose, tw, None, lambda m: None)
        gpio = plan.get("kind") == "gpio"
        if args.get("action") != "apply" or not plan["moves"]:
            if gpio:
                kept = "; ".join(f"{c['ref']} keeps {', '.join(c['kept'][:8])}" for c in plan["chips"] if c.get("kept"))
                return _text("\n".join(plan["lines"][:40]) + (f"\nStaying put: {kept}" if kept else ""))
            ex = "; ".join(f"{m['net'].rsplit('/', 1)[-1]} {m['ref']}.{m['from']}->{m['to']}" for m in plan["moves"][:20])
            return _text(plan["lines"][0] + (f". First moves: {ex}" if ex else "") +
                         (". Ask the user before apply: it changes the schematic and the pin map." if plan["moves"] else ""))
        await run(history.snapshot, p.root, "Before moving pins (" + ("GPIO" if gpio else "pin plan") + ")")
        rt.mark_self(300)
        r = await run(gpioswap.apply if gpio else pinplan.apply, tw, plan)
        rt.mark_self(4)
        hub.emit("board.changed", version=-1, source="tracewright")
        hub.emit("schematic.changed", source="tracewright", files=[])
        if r.get("error"):
            return _text(r["error"], error=True)
        if gpio:
            return _text("\n".join(plan["lines"][:40]) + f"\nApplied: {r.get('schematic', '')}; board updated; "
                         f"{len(r.get('unrouted') or [])} moved nets unrouted (route them again); docs/pin-plan.md"
                         + (", firmware/pins.h" if r.get("firmware") else "") + ". Tell the user each move: their firmware's pin map changed.")
        return _text(f"{plan['lines'][0]}. Applied: design/pin-plan.json, docs/pin-plan.md, {r.get('schematic', '')}; board updated. "
                     "Update any pin table the design keeps (docs) from the plan; then breakout and route.")

    @reg("region", "Rules for one area of the board, kept by KiCad's DRC and the router: kind keepout (no tracks or "
         "vias: an antenna's clearance, under a crystal), novias (tracks pass, no vias), neck (finer tracks and spacing: "
         "under a dense connector; track and clearance in mm), spacing (more clearance between nets, no pour: high "
         "voltage; clearance in mm). polygon: [[x, y], ...] board mm; layers: copper layers (default all). action: list | "
         "add | remove (name). The user's regions are theirs: do not remove or redraw them unasked.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["list", "add", "remove"]}, "name": {"type": "string"},
                                           "kind": {"type": "string", "enum": ["keepout", "novias", "neck", "spacing"]},
                                           "polygon": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
                                           "layers": {"type": "array", "items": {"type": "string"}},
                                           "track": {"type": "number"}, "clearance": {"type": "number"}},
          "required": ["action"]})
    async def region_tool(args):
        from tw import regions
        tw = proj()
        if not tw.has_pcb():
            return _text("no board yet", error=True)
        a = args.get("action")
        b = await run(rt.board)
        if a == "list":
            rs = regions.listing(tw, b)
            return _text("\n".join(f"{r['text']} (by {r.get('by', 'user')})" + ("" if r.get("on_board") else " -- not on the board")
                                   for r in rs) or "no regions")
        try:
            if a == "remove":
                mine = next((r for r in tw.cfg.get("regions") or [] if r["name"] == args.get("name")), None)
                if mine and mine.get("by") == "user":
                    return _text(f"{mine['name']} is the user's region: ask them before removing it", error=True)
                ops = regions.remove(tw, args.get("name"))
            else:
                ops = regions.add(tw, args.get("name"), args.get("polygon"), args.get("kind"), args.get("layers"),
                                  args.get("track"), args.get("clearance"), by="claude", copper=b.copper)
        except KeyError:
            return _text(f"no region {args.get('name')}", error=True)
        except ValueError as e:
            return _text(str(e), error=True)
        rt.mark_self(30)
        res = await run(pcb.apply, tw, ops + [{"op": "fill"}])
        rt.mark_self(4)
        hub.emit("board.changed", version=-1, source="tracewright")
        hub.emit("routing.changed")
        if not res.get("ok"):
            return _text("the region did not apply: " + "; ".join(r.get("error", "") for r in res.get("results", []) if not r.get("ok")), error=True)
        return _text(("removed " + args["name"]) if a == "remove" else "set: " + regions.describe(
            next(r for r in tw.cfg.get("regions") or [] if r["name"] == regions._name_ok(args.get("name")))))

    @reg("routing_plan", "Change the routing plan the user sees in Board > Routing (board what=routing reads it). action "
         "mode: a net's mode -- auto (the router), guided (routed first with its rules), hand (left for the copper tool) "
         "or null (back to its rule); action layers: the layers the net is routed on (its pads keep a short escape on "
         "their own layer), [] for any. Respect the user's choices (marked set by you): change them only when asked.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["mode", "layers"]}, "net": {"type": "string"},
                                           "mode": {"type": ["string", "null"]}, "layers": {"type": "array", "items": {"type": "string"}}},
          "required": ["action", "net"]})
    async def routing_plan_tool(args):
        from tw import routeplan
        p.reload()
        try:
            if args["action"] == "mode":
                routeplan.set_mode(p, args["net"], args.get("mode"))
            else:
                b = await run(rt.board) if p.tw.has_pcb() else None
                routeplan.set_layers(p, args["net"], args.get("layers") or None, b.copper if b else None)
        except ValueError as e:
            return _text(str(e), error=True)
        hub.emit("routing.changed")
        return _text(f"{args['net']}: " + (f"mode {args.get('mode') or 'by its rule'}" if args["action"] == "mode"
                                          else "on " + (", ".join(args.get("layers") or []) or "any layer")))

    @reg("route", "Route nets with the grid router (human style: 0/45/90, few vias, supplies first; streamed live to the "
         "app and into KiCad when the board is open). nets: names (default: every unrouted net); clear: tear up those "
         "nets first; engine: grid | freerouting (the whole board only; no nets); finish (with freerouting): keep every "
         "track and via already there and route only what is still open -- the way to complete a dense board the grid "
         "router left nets open on; along: a review flag's id whose route sketch the nets should follow (the router keeps "
         "to the user's line where it can); minutes: the time limit (default: the project's, Board > Routing, else by the "
         "board's size, 5-30 min). A route always ends by its limit with what it has: the nets left open are named with "
         "what would help.",
         {"type": "object", "properties": {"nets": {"type": "array", "items": {"type": "string"}}, "clear": {"type": "boolean"},
                                           "engine": {"type": "string", "enum": ["grid", "freerouting"]},
                                           "finish": {"type": "boolean"}, "along": {"type": "string"},
                                           "minutes": {"type": "number"}}})
    async def route(args):
        from tw.route import driver
        tw = proj()
        nets = args.get("nets") or None
        engine = args.get("engine", "grid")
        if engine == "freerouting" and nets:
            return _text("Freerouting routes the whole board and replaces what is already routed; it cannot route "
                         "chosen nets. Route these with the grid router (engine grid), or call freerouting without nets "
                         "for a whole-board run.", error=True)
        sketch = None
        if args.get("along"):
            from .review import Review
            try:
                fl = Review(p).get(args["along"])
            except KeyError:
                return _text(f"no flag {args['along']}", error=True)
            sketch = [m for m in fl.get("marks") or [] if m["t"] in ("route", "pen", "arrow")]
            if not sketch:
                return _text(f"{fl['id']} has no route sketch", error=True)
            if not nets:
                return _text("along: name the nets to route along the sketch", error=True)
        link = await run(twlive.link_for, tw.pcb) if rt.live.get("board_open") else None
        mirror = LiveMirror(link) if link and engine == "grid" else None
        if link:
            await run(link.save)

        def progress(ev):
            hub.emit("route.progress", **{k: v for k, v in ev.items() if k in ("status", "net", "tracks", "vias", "done",
                                                                                "total", "where", "line", "pass", "unrouted")})
            if mirror:
                mirror.on(ev)
        rt.mark_self(600)
        stop = threading.Event()                       # the turn interrupted: the route ends too (and writes nothing)
        minutes = args.get("minutes") or None
        try:
            if engine == "freerouting" and args.get("finish"):
                from tw.route import freerouting
                res = await run(lambda: freerouting.route(tw, keep_routed=True, on_progress=progress,
                                                          log=lambda m: hub.emit("route.log", text=m)))
            elif engine == "freerouting":
                res = await run(driver.route, tw, nets=None, engine="freerouting", on_progress=progress, live=False)
            elif mirror:
                g = await run(lambda: driver.GridRoute(tw, nets=nets, clear=bool(args.get("clear")), on_progress=progress,
                                                       log=lambda m: hub.emit("route.log", text=m), sketch=sketch).setup())
                g.minutes, g.stop = minutes, stop
                if args.get("clear"):
                    await run(link.apply, [{"op": "delete", "nets": nets or [], "all": not nets, "kinds": ["track", "via"]}])
                summary, segs, vias = await run(g.run)
                await run(mirror.finish)
                # what the file path does after routing: neck-down areas + their DRC rule, pour islands
                if g.necks:
                    from tw.pcb import rules
                    from tw.route import drurules as _dr
                    _ncl = getattr(g, 'neck_rule_cl', g.neck_cl)
                    rules.ensure_rules(tw, dict([rules.neck_rule(_ncl, _dr.lower_areas(getattr(g, "dru", None) or [], _ncl))]),
                                       replace=True)
                    used = {(round(v[1], 3), round(v[2], 3)) for r in g.Rt.routes if not r.get("fixed") for v in r["vias"]}
                    nvia = getattr(g, "neck_via", None)
                    driver.neck_board_rules(tw, g.neck_w, g.neck_cl,        # the fan-out via allowed where it was used
                                            via=nvia if nvia and (round(nvia[0], 3), round(nvia[1], 3)) in used else None)
                    areas = [o for o in g.ops([], []) if o.get("op") == "rule_area"]
                    if areas:
                        await run(pcb.apply, tw, areas)
                from tw.pcb import stitch
                for net in g.planes:
                    if not g._net_ok(net):
                        continue
                    pr = g.B.profiles[g.net_class.get(net, "Default")]
                    for _ in range(2):
                        extra = await run(lambda: stitch.plan(Board.load(tw.pcb), net, pr.via_d, pr.via_drill))
                        if not extra:
                            break
                        await run(link.apply, [{"op": "vias", "items": extra}, {"op": "fill"}])
                        await run(link.save)
                        summary["island_vias"] = summary.get("island_vias", 0) + len(extra)
                left = await run(driver.islands_left, tw, [n for n in g.planes if g._net_ok(n)])
                if left:
                    summary["islands"] = left
                await run(link.save)
                if g.ports:                               # the breakout's escapes the route did not use
                    from tw import breakout
                    summary["unused_escapes"] = await run(breakout.prune, tw, list(summary.get("failed") or []))
                from tw.route import tune as tunemod      # pairs and length groups within their budgets
                try:
                    tr = await run(tunemod.tune, tw, True, lambda m: None)
                    summary["tuned"] = [n for x in tr["tuned"] for n in x["nets"]]
                    summary["not_tuned"] = tr["left"]
                except Exception:
                    pass
                summary["advice"] = driver.advice(tw, g, summary)
                await run(driver._report, tw, g, summary)
                res = {"summary": summary, "apply": {"via": "live", "ok": True}}
            else:
                res = await run(driver.route, tw, nets=nets, clear=bool(args.get("clear")), on_progress=progress, live=False,
                                log=lambda m: hub.emit("route.log", text=m), sketch=sketch, minutes=minutes, stop=stop)
        except asyncio.CancelledError:
            stop.set()
            raise
        finally:
            rt.mark_self(4)
        hub.emit("board.changed", version=-1, source="tracewright")
        s = res.get("summary", {})
        failed = s.get("failed") or {}
        txt = (f"{engine}: routed {s.get('routed', '?')} of {s.get('nets', '?')} nets, {s.get('tracks', '?')} segments, "
               f"{s.get('vias', '?')} vias, {s.get('length_mm', '?')} mm in {s.get('seconds', '?')} s"
               + (f"; stitching vias {s.get('stitching_vias')}" if s.get("stitching_vias") else "")
               + (f"\nFAILED: " + "; ".join(f"{n.rsplit('/', 1)[-1]} at {w}" for n, w in failed.items()) if failed else "")
               + (f"\nPOUR ISLANDS NOT JOINED (pads cut off from the rest of their net): "
                  + "; ".join(f"{n.rsplit('/', 1)[-1]} {', '.join(w)}" for n, w in s["islands"].items()) if s.get("islands") else "")
               + (f"\nLeft for hand routing (the routing plan, Design > Routing): {', '.join(n.rsplit('/', 1)[-1] for n in s['left_for_hand'])} "
                  "-- route each in the editor's way (copper tool), keeping its rules, or name it in nets to route it here"
                  if s.get("left_for_hand") else "")
               + (f" (preset {s['preset']})" if s.get("preset") and s["preset"] != "balanced" else "")
               + (f"\nFinished by Freerouting (everything routed before held fixed); still open: "
                  + (", ".join(n.rsplit('/', 1)[-1] for n in s["still_open"]) or "none") if s.get("finished_by") else "")
               + (f"\nTuned: {', '.join(n.rsplit('/', 1)[-1] for n in s['tuned'])}" if s.get("tuned") else "")
               + ("\nTracks moved over for nets that had no way: " + "; ".join(f"{n.rsplit('/', 1)[-1]} ({len(w)} moved)" for n, w in s["moved_for"].items()) if s.get("moved_for") else "")
               + ("\nLength still short: " + "; ".join(x["why"] for x in s["not_tuned"][:6]) if s.get("not_tuned") else "")
               + (f"\nPlanned first: {s['plan']['nets']} nets on {s['plan']['tiles'][0]} x {s['plan']['tiles'][1]} tiles of "
                  f"{s['plan']['tile_mm']} mm" + (f", {s['plan']['over_room']:.0f} tracks more than the channels hold, worst at "
                  + "; ".join(f"({h['at'][0]:.0f}, {h['at'][1]:.0f}) on {h['layer']}"
                              + (f" by {', '.join(h['parts'][:4])}" if h.get('parts') else "") for h in s['plan']['hotspots'][:3])
                  if s['plan'].get('over_room') else ", every channel within its room") if s.get("plan") else "")
               + (f"\nBuses routed side by side: " + "; ".join(f"{b['together']} of {len(b['nets'])} "
                  f"({', '.join(n.rsplit('/', 1)[-1] for n in b['nets'][:3])}...)" for b in s["buses"][:4]) if s.get("buses") else "")
               + (f"\n{s['tidied']} nets redrawn with fewer corners" if s.get("tidied") else "")
               + (f"\nNote: {s['outline']}" if s.get("outline") else "")
               + (f"\nStill contested when the negotiation ended (the board's bottlenecks: room, a layer, or another pin "
                  "there): " + "; ".join(f"{c['nets']} nets at ({c['at'][0]:.0f}, {c['at'][1]:.0f}) mm on {c['layer']}"
                                         for c in s["contested"][:6]) if failed and s.get("contested") else "")
               + ("\nNets are still open on a dense board: route with engine freerouting and finish true completes them "
                  "with what is routed held fixed." if failed and not s.get("finished_by") and engine == "grid" and
                  any("no path even on the fixed copper" not in str(w) for w in failed.values()) else "")
               + ("\nWhat would help:\n" + "\n".join(f"- {a}" for a in s["advice"]) if s.get("advice") else ""))
        if engine == "freerouting":
            txt = f"freerouting: {_json(s)}"
        if failed or s.get("still_open"):
            try:
                from tw import redesign
                rd = await run(redesign.changes, tw)
                if rd.get("open"):
                    hub.emit("route.redesign", open=rd["open"], stop=rd["stop"])
                    return _text(txt + "\n" + redesign.text(rd) + "\nDo not run the same route again unchanged: make "
                                 "the cheapest change that fits (free ones yourself, the rest with the user's OK), then route.")
            except Exception as e:
                txt += f"\n(design changes not read: {type(e).__name__}: {e})"
        return _text(txt + "\nNext: run_checks (drc, route.style, power.width, hs.pairs) and render the board.")

    @reg("silk", "Tidy the silkscreen: move reference designators that sit on pads, other silk or the board edge to "
         "the nearest clear spot around their part, smaller where that is what it takes (0.8 mm at least). refs: only these. "
         "hide: true also hides the names that have no clear spot (usual for the small passives of a dense board: the "
         "assembly drawing and the app name them); show: names to show again.", {"type": "object", "properties": {
             "refs": {"type": "array", "items": {"type": "string"}}, "hide": {"type": "boolean"},
             "show": {"type": "array", "items": {"type": "string"}}}})
    async def silk_t(args):
        from tw import silk
        proj()
        b = await run(rt.board)
        if args.get("show"):
            at = {fp.ref: t for fp in b.fp_list for t in fp.texts if t.kind == "reference"}
            back = [{"op": "ref_text", "ref": r, "x": at[r].x, "y": at[r].y, "visible": True} for r in args["show"] if r in at]
            if back:
                await _apply(back, "silk: names shown again", pace=0)
                b = await run(rt.board)
        ops, rep = await run(lambda: silk.tidy(b, refs=set(args["refs"]) if args.get("refs") else None, hide=bool(args.get("hide"))))
        if ops:
            await _apply(ops, "silk tidy", pace=0)
        return _text(f"{len(rep['kept'])} references clear, {len(rep['moved'])} moved" +
                     (f", {len(rep['hidden'])} hidden: {', '.join(rep['hidden'])}" if rep["hidden"] else "") +
                     (f", {len(rep['stuck'])} with no clear spot: {', '.join(rep['stuck'])} (move the part a little, or hide: true)"
                      if rep["stuck"] else ""))

    # ------------------------------------------------------------------ checks, images
    @reg("run_checks", "Run the design checks (ERC, DRC, readability, pinouts and packages against the real parts, voltage "
         "domains, BOM, placement, ESD placement, antenna keep-outs, power: widths, voltage drop, regulator capacitors and "
         "heat, switcher hot loops, pours and stitching, flyback, capacitor ratings, floating gates; signal integrity: "
         "return paths and return vias, crosstalk, stubs, pairs and impedance, length groups, noise near analog lines; "
         "routing quality, DFM, JLC CPL, boot straps, lessons). only: check ids or groups (default all); refresh: re-export everything. "
         "Results show in the Checks tab; returns the verdict and the findings. Each check has a time limit; one that "
         "could not verify reports it (never a pass). details: [check ids] -- nothing is run: every finding of those checks from "
         "the last run, in full, with its place, its hint and what the check looked at. open: true -- nothing is run: every error "
         "and warning of the last run still open (not waived), one line each with its key and place.",
         {"type": "object", "properties": {"only": {"type": "array", "items": {"type": "string"}}, "refresh": {"type": "boolean"}, "open": {"type": "boolean"},
                                           "details": {"type": "array", "items": {"type": "string"}}}})
    async def run_checks(args):
        import threading
        from tw.checks.runner import run_all, summary_text, details_text, open_text
        tw = proj()
        if args.get("open"):
            return _text(await run(open_text, tw))
        if args.get("details"):
            return _text(await run(details_text, tw, args["details"]))
        async with rt.checks_lock:                 # waits for a run started from the Checks tab
            stop = threading.Event()
            rt.checks_stop = stop
            hub.emit("checks.start", only=args.get("only"))

            def prog(c, r):
                rt.mark_self(30)
                hub.emit("checks.progress", id=c.id, title=c.title, status=r["status"], n=len(r["findings"]))
            try:
                res = await run(run_all, tw, only=args.get("only") or None, refresh=bool(args.get("refresh")),
                                progress=prog, stop=stop)
            except asyncio.CancelledError:          # the turn was interrupted: end the run too
                stop.set()
                hub.emit("checks.done", stopped=True)
                raise
            except Exception as e:
                hub.emit("checks.done", error=f"{type(e).__name__}: {e}")
                raise
            finally:
                rt.mark_self(4)
                if rt.checks_stop is stop:
                    rt.checks_stop = None
        hub.emit("checks.done", counts=res["counts"], stopped=bool(res.get("stopped")))
        return _text(summary_text(res, limit=40))

    @reg("render", "Look at your work: an image of the board (what: board; layers e.g. ['F.Cu']; region [x0,y0,x1,y1] mm; "
         "highlight refs) or of a schematic sheet (what: sheet; sheet '/Power/' or '/' for the root; region in page mm).",
         {"type": "object", "properties": {"what": {"type": "string", "enum": ["board", "sheet"]}, "sheet": {"type": "string"},
                                           "region": {"type": "array", "items": {"type": "number"}},
                                           "layers": {"type": "array", "items": {"type": "string"}},
                                           "highlight": {"type": "array", "items": {"type": "string"}}},
          "required": ["what"]})
    async def render(args):
        from tw import render as rnd
        tw = proj()
        region = tuple(args["region"]) if args.get("region") else None

        def make():
            if args.get("what") == "sheet":
                rt.ensure_svgs()
                f = os.path.join(tw.build, "render", "agent-sheet.png")
                rnd.sheet_png(tw, args.get("sheet") or "/", f, region=region)
                from PIL import Image
                im = Image.open(f)
            else:
                b = rt.board()
                im = rnd.board_image(b, layers=args.get("layers"), region=region, highlight=args.get("highlight") or (),
                                     max_px=1600)
            im.thumbnail((1600, 1600))
            buf = io.BytesIO()
            im.convert("RGB").save(buf, "PNG", optimize=True)
            return buf.getvalue(), im.size
        data, size = await run(make)
        return _img(data, f"{args.get('what')} {args.get('sheet') or ''} {size[0]}x{size[1]} px")

    # ------------------------------------------------------------------ parts, stages, lessons, history
    @reg("parts", "JLC / LCSC lookups (cached with the query date) and the project's data sheet library "
         "(docs/datasheets). action: search (query text: MPN or description; returns LCSC code, package, JLC stock, "
         "Basic/Extended, price; queries: a list of them, looked up together -- a design's whole set of resistors and capacitors "
         "(\"0402 100nF 16V X7R\", \"0402 10k 1%\") or LCSC codes to check -- the best few in stock for each, Basic first) | detail (query: an LCSC code; LCSC stock, parameters, data sheet link) | datasheet "
         "(query: an LCSC code; mpn: its part number) -- save its data sheet into the project | pins (mpn, query: its LCSC code if it has one, pins: {number: name} from the data sheet's pin table, "
         "source: the table and page) -- record the part's pinout as its data sheet gives it; the pinout check trusts "
         "it over the parts library's | pages (mpn or query: the part) -- its saved data sheet: on its own, where the typical "
         "application circuit and the layout example are; read: \"9-12\", those pages as text with the tables' columns kept; show: "
         "\"62\", up to 4 pages as pictures (box: [left, top, right, bottom] as fractions, for a closer look at part of one); find: "
         "[words], the lines that have them, with their pages. Look at the application circuit and the layout example before "
         "drawing the part's circuit or placing it | card "
         "(mpn, query: its LCSC code) -- the part's data sheet card: its limits, what it needs round it and what catches people "
         "out, with pages. Look here before opening a data sheet. Once you have read one for a chip, a module or a connector, "
         "save its card for the user and for later: card: {what, limits: [{name, min, typ, max, unit, kind: absolute | operating "
         "| typical, page}], needs: [{text, page}], traps: [{text, page}], circuit_page, layout_page}; page: the PDF's page, from 1. "
         "Each number is looked for on the page you give.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["search", "detail", "datasheet", "pins", "pages", "card"]},
                                           "query": {"type": "string"}, "n": {"type": "integer"}, "mpn": {"type": "string"},
                                           "queries": {"type": "array", "items": {"type": "string"}},
                                           "pins": {"type": "object"}, "source": {"type": "string"}, "card": {"type": "object"},
                                           "find": {"type": "array", "items": {"type": "string"}},
                                           "read": {"type": "string", "description": "pages: which to read as text, like \"9-12, 40\""},
                                           "show": {"type": "string", "description": "pages: which to see as pictures, like \"62\""},
                                           "box": {"type": "array", "items": {"type": "number"}}},
          "required": ["action"]})
    async def parts(args):
        from tw.jlc import Parts, LookupFailed
        from tw import datasheets
        P = Parts(p.root)
        if args["action"] == "card":
            from . import datacard
            mpn, code = args.get("mpn") or "", (args.get("query") or "").strip()
            if not args.get("card"):
                c = await run(datacard.find, p, mpn, code, mpn or code)
                return _text(datacard.as_text(c) if c else "no card for that part yet: read its data sheet (action datasheet, then pages), then save one")
            try:
                c, odd = await run(datacard.save, p, args["card"], mpn, code)
            except ValueError as e:
                return _text(str(e), error=True)
            hub.emit("datasheets")
            return _text("card saved" + (". Look at these again, and save it once more:\n- " + "\n- ".join(odd) if odd else
                                         "; every number is on the page you gave" if any(r.get("seen") for r in c["limits"]) else ""))
        if args["action"] == "pins":
            try:
                f = await run(datasheets.save_pins, p.tw, args.get("pins") or {}, args.get("source") or "", args.get("mpn") or "", args.get("query") or "")
            except ValueError as e:
                return _text(str(e), error=True)
            hub.emit("datasheets")
            return _text(f"saved the pin table: {f}. sch.pinout compares the symbol with it from the next checks run.")
        if args["action"] == "pages":
            f = await run(datasheets.pdf_for, p.tw, args.get("mpn") or "", args.get("query") or "", "")
            if not f:
                return _text("no data sheet saved for that part: save it first (action datasheet)", error=True)
            f = os.path.join(p.tw.root, f)
            if args.get("find"):
                hits = await run(datasheets.find_text, f, [str(w) for w in args["find"]][:8])
                return _text(f"{os.path.basename(f)}:\n" + "\n".join(hits) if hits else
                             f"{os.path.basename(f)}: none of those words (a scanned data sheet has no text: look at its pages with show)")
            if args.get("read") or args.get("show"):
                try:
                    last = await run(datasheets.page_count, f)
                except Exception as e:
                    return _text(f"{os.path.basename(f)} could not be opened: {e}", error=True)
                out = []
                if args.get("read"):
                    which = datasheets.page_numbers(args["read"], last)
                    out.append({"type": "text", "text": (await run(datasheets.page_text, f, which)) if which else f"no such page: it has {last}"})
                if args.get("show"):
                    which = datasheets.page_numbers(args["show"], last)
                    for k in which[:4]:
                        png = await run(datasheets.page_png, f, k, 170 if args.get("box") else 110, args.get("box"))
                        out += [{"type": "text", "text": f"page {k} of {last}"}, {"type": "image", "data": base64.b64encode(png).decode(), "mimeType": "image/png"}] \
                            if png else [{"type": "text", "text": f"page {k}: nothing on this computer can draw a PDF page; read it as text instead"}]
                    if len(which) > 4 or not which:
                        out.append({"type": "text", "text": f"no such page: it has {last}" if not which else "four pages at a time: ask for the rest next"})
                return {"content": out}
            found = await run(datasheets.find_pages, f)
            if not found:
                return _text(f"{os.path.basename(f)}: no page is headed as a typical application or a layout example; look "
                             "through its first pages and the application section")
            return _text(f"{os.path.basename(f)}: " + "; ".join(f"page {x['page']} ({x['kind']}): {x['line']}" for x in found)
                         + ". Look at them (show: the pages) and draw the circuit from the typical application, "
                         "with this design's values worked out and the page cited in the part's design note.")
        if args["action"] == "datasheet":
            code = (args.get("query") or "").strip().upper()
            try:
                d = await run(P.detail, code) if code else {}
            except LookupFailed as e:
                return _text(f"could not look {code} up: {e}", error=True)
            url = (d or {}).get("datasheet") or ""
            try:
                f = await run(datasheets.fetch, p.tw, url, args.get("mpn") or "", code)
            except (ValueError, OSError) as e:
                return _text(f"no data sheet saved for {code or args.get('mpn')}: {e}", error=True)
            hub.emit("datasheets")
            return _text(f"saved {f}. Its pages: action pages with read (text), show (pictures) or find (words).")
        row = lambda it: (f"{it.get('lcsc')}  {it.get('mpn')}  {it.get('brand')}  {it.get('package')}  JLC stock {it.get('jlc_stock')}  "
                          f"{it.get('lib')}  ${it.get('price_1')}  {(it.get('describe') or '')[:90]}")
        if args["action"] == "search" and args.get("queries"):
            qs = list(dict.fromkeys(str(q).strip() for q in args["queries"] if str(q).strip()))[:60]
            few, gate = int(args.get("n") or 3), asyncio.Semaphore(4)

            async def one(q):
                async with gate:
                    try:
                        return (await run(P.search, q, 25))["items"]
                    except Exception as e:                    # one that did not answer does not lose the rest
                        return f"could not look it up: {e}"
            got = await asyncio.gather(*(one(q) for q in qs))
            out = []
            for q, items in zip(qs, got):
                if isinstance(items, str):
                    out.append(f"{q}: {items}")
                    continue
                exact = [it for it in items if str(it.get("lcsc") or "").upper() == q.upper()]      # an LCSC code: that part, in stock or not
                best = exact or sorted((it for it in items if (it.get("jlc_stock") or 0) > 0),
                                       key=lambda it: 0 if str(it.get("lib")).lower().startswith("basic") else 1)[:few]
                out.append(f"{q}:\n" + ("\n".join("  " + row(it) for it in best) if best else "  nothing in stock at JLC"))
            return _text("\n".join(out))
        if not args.get("query"):
            return _text("query: what to look up", error=True)
        if args["action"] == "search":
            r = await run(P.search, args["query"], 25)
            rows = [row(it) for it in r["items"][:args.get("n", 12)]]
            return _text(f"JLC search '{args['query']}' (queried {r['_utc']}):\n" + ("\n".join(rows) or "no results"))
        r = await run(P.detail, args["query"])
        return _text(_json(r))

    @reg("stage", "Update the stage tracker the user sees. stage: brief | architecture | parts | schematic | board_setup | "
         "placement | routing | verification | release; status: todo | active | done | blocked | skipped; note: one line.",
         {"type": "object", "properties": {"stage": {"type": "string"}, "status": {"type": "string"}, "note": {"type": "string"}},
          "required": ["stage", "status"]})
    async def stage(args):
        from . import gates
        sid, status = args["stage"], args["status"]
        ids = [s["id"] for s in p.stages()]
        finishing = [sid] if status == "done" else []
        if status == "active" and sid in ids:              # moving on finishes the stage that was active before it
            cur = next((s["id"] for s in p.stages() if s["status"] == "active"), None)
            if cur and cur != sid and ids.index(cur) < ids.index(sid):
                finishing.append(cur)
        for f in finishing:
            ok, miss = await run(gates.gate, p, f)
            if not ok:
                title = next(s["title"] for s in p.stages() if s["id"] == f)
                return _text(f"{title} is not done yet: " + "; ".join(miss) + ". Finish it first (or, if it cannot be "
                             "done, say why and mark it blocked); the user can mark it done themselves.", error=True)
        st = p.set_stage(sid, status, args.get("note", ""))
        hub.emit("stages", stages=st)
        return _text("stages: " + ", ".join(f"{s['title']} {s['status']}" for s in st))

    @reg("waive", "Waive a check finding you have reviewed and cannot or should not fix, with the reason (required). "
         "action: propose (key: the finding's key from the checks, reason, title, source; or items: several of those at once, each with "
         "its own reason) | withdraw (key) | list. title: "
         "the decision in a few plain words, as the user reads it on the Sign-off page (\"J201 and J202 share a land "
         "pattern on purpose\"); source: where it is shown, if anywhere (\"SAM-M10Q integration manual s4.4 p.61\"). A "
         "warning or note waived no longer counts; an error you waive is only a proposal: it keeps counting until the user "
         "approves it on the Sign-off page, so say in the chat why you propose it.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["propose", "withdraw", "list"]},
                                           "key": {"type": "string"}, "reason": {"type": "string"}, "title": {"type": "string"},
                                           "source": {"type": "string"},
                                           "items": {"type": "array", "items": {"type": "object"}}}, "required": ["action"]})
    async def waive(args):
        from . import signoff
        a = args["action"]
        if a == "propose" and args.get("items"):
            got = [await waive_one({**x, "action": a}) for x in args["items"]]
            return _text("\n".join(g["content"][0]["text"] for g in got), error=all(g.get("isError") or g.get("is_error") for g in got))
        return await waive_one(args)

    async def waive_one(args):
        from . import signoff
        a = args["action"]
        if a == "list":
            items = await run(signoff.waivers, p)
            return _text("\n".join(f"{w['key']}: {w.get('reason') or '(no reason)'} [{w.get('by') or 'claude'}"
                                    f"{', approved' if w.get('approved') else ''}]" for w in items) or "no waivers")
        key = (args.get("key") or "").strip()
        if not key:
            return _text("key: the finding's key (run_checks, open: true lists them)", error=True)
        if a == "withdraw":
            w = next((x for x in signoff.waivers(p) if x["key"] == key), None)
            if not w:
                return _text(f"no waiver for {key}", error=True)
            if w.get("by") == "user" or w.get("approved"):
                return _text("the user approved or wrote that waiver: ask them before taking it back", error=True)
            await run(signoff.remove_waiver, p, key)
            hub.emit("waivers")
            return _text(f"withdrawn: {key}")
        reason = (args.get("reason") or "").strip()
        if len(reason) < 8:
            return _text("a waiver needs its reason: why this finding is acceptable on this board", error=True)
        found = None
        try:
            with open(os.path.join(p.tw.build, "checks.json")) as fh:
                res = json.load(fh)
            found = next((f for c in res.get("checks", []) for f in c.get("findings", []) if f.get("key") == key), None)
        except (OSError, ValueError):
            pass
        if not found:
            return _text(f"no finding {key} in the last checks run (run_checks, then use the key it reports)", error=True)
        await run(signoff.set_waiver, p, key, reason, "claude", found.get("severity", ""), found.get("message", ""),
                  args.get("title") or "", args.get("source") or "")
        hub.emit("waivers")
        if found.get("severity") == "error":
            return _text(f"proposed: {key}. It is an error, so it keeps counting until the user approves your waiver on "
                         "the Sign-off page; tell them in the chat why.")
        return _text(f"waived: {key} ({found.get('severity')}); it no longer counts from the next checks run. The user sees it on the Sign-off page.")

    @reg("evidence", "Record what shows a requirement is met, for the Sign-off page (Checks > Sign-off lists every "
         "requirement with its evidence). action: add (requirement: its id from the list, e.g. r3 or lim:max_size_mm, or "
         "its text; kind: check | calc | datasheet | sim | hardware; label: one line the user can read, e.g. \"LDL1117 at "
         "300 mA: 0.6 W, 41 °C rise in SOT-223, under its 125 °C limit\"; ref: a check id, a data sheet and page, a "
         "simulation file, or the bring-up step; status: ok | warn | fail | open) | remove (requirement, label: one entry, "
         "or all of the requirement's without it) | list (the requirements and what they have). hardware means only the "
         "built board can show it (status open; put the step in docs/bring-up.md). Record evidence as you verify, before "
         "the user signs off. The limits' evidence comes from the req.limits check by itself.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["add", "remove", "list"]},
                                           "requirement": {"type": "string"}, "kind": {"type": "string"},
                                           "label": {"type": "string"}, "ref": {"type": "string"}, "status": {"type": "string"}},
          "required": ["action"]})
    async def evidence_t(args):
        from . import signoff
        a = args["action"]
        if a == "list":
            st = await run(signoff.status, p)
            lines = []
            for r in st["requirements"]:
                ev = "; ".join(f"{e.get('kind')}: {e.get('label')} [{e.get('status')}]" for e in r["evidence"]) or "no evidence yet"
                lines.append(f"{r['id']}  {r['text']}{': ' + r['value'] if r['value'] else ''}  -> {ev}")
            return _text("\n".join(lines) or "no requirements found (the guided start's list, docs/requirements.md bullets, or limits)")
        req = (args.get("requirement") or "").strip()
        if not req:
            return _text("requirement: its id (r3, lim:max_size_mm) or its text, from action list", error=True)
        if a == "remove":
            n = await run(signoff.remove_evidence, p, req, args.get("label") or None)
            hub.emit("signoff")
            return _text(f"removed {n} entr{'y' if n == 1 else 'ies'}")
        label = (args.get("label") or "").strip()
        if len(label) < 4:
            return _text("label: one line saying what shows it (a number, a check, a page)", error=True)
        st = await run(signoff.status, p)
        if not any(r["id"] == req or r["text"].lower() == req.lower() or r["text"].lower().startswith(req.lower()) for r in st["requirements"]):
            return _text(f"no requirement {req}; action list shows them", error=True)
        e = await run(signoff.add_evidence, p, req, args.get("kind") or "note", label, args.get("ref") or "", args.get("status") or "ok")
        hub.emit("signoff")
        return _text(f"recorded for {req}: {e['kind']} [{e['status']}] {e['label']}")

    @reg("board_sim", "Simulate the board as laid out (the user sees the same in the Simulate tab). kind: drop (a "
         "supply net's voltage drop and current density from its source to its loads through the real copper; amps, "
         "loads {ref: amps}, source REF.PIN) | heat (the board's temperature from the parts that get warm; sources "
         "[{ref, watts}], ambient, air still|fan, refs: parts whose temperature you want) | return (where a net's return current runs in the plane under it, "
         "the gaps it must detour round and the loop that opens, its layer changes) | signal (a net's impedance along "
         "its route, its edge at the far end in ngspice and the series resistor that tames it, its neighbours' "
         "crosstalk; rise_ns, rs, series) | pdn (a rail's impedance against its target from its capacitors; ripple, "
         "step) | circuit (a block of the schematic in ngspice: refs, sources [{net, kind dc|step|pulse|sine, v, freq}], "
         "loads [{net, r|i}], extra [{kind C|R|L, net, to, value}], analysis {kind tran|ac|op, ...}, probes [nets], name).",
         {"type": "object", "properties": {"kind": {"type": "string", "enum": ["drop", "heat", "return", "signal", "pdn", "circuit"]},
                                           "net": {"type": "string"}, "amps": {"type": "number"}, "loads": {"type": "object"},
                                           "source": {"type": "string"}, "sources": {"type": "array", "items": {"type": "object"}},
                                           "ambient": {"type": "number"}, "air": {"type": "string"},
                                           "rise_ns": {"type": "number"}, "rs": {"type": "number"}, "series": {"type": "number"},
                                           "ripple": {"type": "number"}, "step": {"type": "number"},
                                           "refs": {"type": "array", "items": {"type": "string"}},
                                           "extra": {"type": "array", "items": {"type": "object"}},
                                           "analysis": {"type": "object"}, "probes": {"type": "array", "items": {"type": "string"}},
                                           "name": {"type": "string"}},
          "required": ["kind"]})
    async def board_sim(args):
        from tw.checks.context import Context
        from tw import fields, sigint, blocksim
        tw = proj()
        k = args["kind"]
        if k != "circuit" and not tw.has_pcb():
            return _text("no board yet", error=True)

        def work():
            if k == "circuit":
                info = blocksim.run(tw, args.get("name") or "block", args.get("refs") or [], args.get("sources") or [],
                                    args.get("loads") or [], args.get("extra") or [], args.get("analysis"), args.get("probes") or [])
                return (info.get("lines") or []) + (info.get("notes") or []) + ([info["error"]] if info.get("error") else [])
            ctx = Context(tw, offline=True)
            if k == "drop":
                r = fields.ir_drop(ctx, args.get("net") or "", args.get("amps"), args.get("loads"), args.get("source"))
                return r["lines"] + [f"  {x['ref']}: {x['drop_mv']} mV at {x['amps']} A" for x in r["loads"]]
            if k == "heat":
                src = args.get("sources")
                r = fields.heat(ctx, src if src else None, args.get("ambient"), args.get("air") or "still")
                want = set(args.get("refs") or [])
                parts = [x for x in r["parts"] if x["ref"] in want] + [x for x in r["parts"][:8] if x["ref"] not in want]
                return r["lines"] + (["the board under each part (hottest first):"] +
                                     [f"  {x['ref']}: {x['max_c']} °C" for x in parts] if parts else [])
            if k == "return":
                return sigint.return_paths(ctx, args.get("net") or "")["lines"]
            if k == "signal":
                r = sigint.reflections(ctx, args.get("net") or "", args.get("rise_ns"), args.get("rs") or 25.0, args.get("series"))
                imp = [f"  {p_['layer']} {p_['length']:.1f} mm: {p_['z0']:.0f} Ω ({p_['how']})" for p_ in r["route"]["pieces"]
                       if p_["kind"] == "track" and p_.get("z0")][:8]
                return r["lines"] + ["impedance along the route:"] + imp + sigint.crosstalk(ctx, args.get("net") or "", r["rise_ns"])["lines"][:4]
            return sigint.pdn(ctx, args.get("net") or "", args.get("ripple") or 0.05, args.get("step"))["lines"]
        try:
            lines = await run(work)
        except ValueError as e:
            return _text(str(e), error=True)
        if k == "circuit":
            hub.emit("sims.changed")
        return _text("\n".join(lines))

    @reg("blocks", "The user's block library: circuits built once and wanted again (a USB-C input, a buck, a crystal). "
         "action list | read (id: the parts with values and part numbers, the connections inside, the ports to join to "
         "this design's nets, the design notes, where the parts sat) | save (name, refs, description: these parts of this "
         "design as a block) | remove (id). To use a block: read it, draw its parts and connections into this design's "
         "schematic script with its ports on this design's nets, keep its notes, and place its parts as it says.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["list", "read", "save", "remove"]},
                                           "id": {"type": "string"}, "name": {"type": "string"}, "description": {"type": "string"},
                                           "refs": {"type": "array", "items": {"type": "string"}}},
          "required": ["action"]})
    async def blocks_tool(args):
        from . import blocks
        a = args["action"]
        try:
            if a == "list":
                its = blocks.items()
                return _text("\n".join(f"{b['id']}: {b['name']} ({b['parts']} parts; ports {', '.join(b['ports'])})"
                                       + (f" -- {b['description']}" if b.get("description") else "") for b in its) or "the library is empty")
            if a == "read":
                return _text(blocks.text(blocks.get(args.get("id"))))
            if a == "save":
                b = await run(blocks.save, p.reload(), args.get("refs") or [], args.get("name"), args.get("description") or "")
                return _text(f"saved {b['id']}: {len(b['parts'])} parts, ports {', '.join(x['name'] for x in b['ports'])}")
            blocks.remove(args.get("id"))
            return _text("removed")
        except KeyError:
            return _text(f"no block {args.get('id')}", error=True)
        except ValueError as e:
            return _text(str(e), error=True)

    @reg("make", "Get the board built: kind testpoints (the nets a person or fixture needs to touch and where: side F|B) | "
         "drawings (which fab: the fab drawing with outline, stack-up, drills and notes; which assembly: top and bottom "
         "assembly drawings) | panel (nx, ny, rail mm, rails tb|lr|all|none: a V-scored panel with rails, tooling holes, "
         "fiducials, its Gerbers) | enclosure (w, l, h: the box's inside in mm; standoff, gap, lid: will the board and its "
         "parts fit, the wall openings its connectors need, an OpenSCAD enclosure) | bom (the BOM's health).",
         {"type": "object", "properties": {"kind": {"type": "string", "enum": ["testpoints", "drawings", "panel", "enclosure", "bom"]},
                                           "side": {"type": "string"}, "which": {"type": "string"}, "nx": {"type": "integer"},
                                           "ny": {"type": "integer"}, "rail": {"type": "number"}, "rails": {"type": "string"},
                                           "w": {"type": "number"}, "l": {"type": "number"}, "h": {"type": "number"},
                                           "standoff": {"type": "number"}, "gap": {"type": "number"}, "lid": {"type": "number"}},
          "required": ["kind"]})
    async def make_tool(args):
        from tw.checks.context import Context
        tw = proj()
        k = args["kind"]
        if not tw.has_pcb() and k != "bom":
            return _text("no board yet", error=True)

        def work():
            if k == "bom":
                from . import bomhealth
                r = bomhealth.health(tw, rt.board() if tw.has_pcb() else None)
                bad = [x for x in r["rows"] if any(f["sev"] in ("error", "warning") for f in x["flags"])]
                return [f"BOM health {r['score']}"] + r["lines"] + [f"  {', '.join(x['refs'][:4])} {x['value']}: " + "; ".join(f["text"] for f in x["flags"]) for x in bad[:12]]
            if k == "testpoints":
                from tw import testpoints
                return testpoints.plan(Context(tw, offline=True), "F" if args.get("side") == "F" else "B")["lines"]
            if k == "drawings":
                from tw import drawings
                if args.get("which") == "assembly":
                    return [f"wrote {os.path.relpath(f, tw.root)}" for f in drawings.assembly(tw)]
                r = drawings.fab_drawing(tw)
                return [f"wrote {os.path.relpath(r['pdf'], tw.root)}"] + r["notes"]
            if k == "panel":
                from tw import panel
                r = panel.make(tw, args.get("nx", 2), args.get("ny", 2), float(args.get("rail", 5)), args.get("rails", "tb"))
                return r["lines"] + [f"wrote {os.path.relpath(r['zip'], tw.root)}"]
            from tw import enclosure
            box = {key: args[key] for key in ("w", "l", "h") if args.get(key)}
            if len(box) < 3:
                raise ValueError("the box's inside: w, l and h in mm")
            opts = {key: float(args[key]) for key in ("standoff", "gap", "lid") if args.get(key) is not None}
            return enclosure.fit(Context(tw, offline=True), box, **opts)["lines"]
        try:
            lines = await run(work)
        except ValueError as e:
            return _text(str(e), error=True)
        return _text("\n".join(lines))

    @reg("simulate", "Simulate a circuit with KiCad's ngspice to show a requirement holds: a filter's corner, a divider's "
         "or a sense amplifier's output, an RC delay, an LED's current, a regulator's start-up into its load. netlist: a "
         "SPICE netlist with its analysis (.op, .tran, .ac, .dc); probes: vectors to read (v(out), i(v1)); name: short, for "
         "docs/sim/<name>.cir/.json/.svg (kept, re-run with ./tw sim); check: {probe, at?: a time / frequency / sweep "
         "value, min?, max?, corner?: {min?, max?} for an AC probe's -3 dB point} -- the pass criterion; requirement and "
         "label: record the result as that requirement's evidence (kind sim). Use real part values and, for parts, "
         "their data sheet's model or a simple equivalent you say you used.",
         {"type": "object", "properties": {"netlist": {"type": "string"}, "probes": {"type": "array", "items": {"type": "string"}},
                                           "name": {"type": "string"}, "check": {"type": "object"}, "requirement": {"type": "string"},
                                           "label": {"type": "string"}}, "required": ["netlist", "probes", "name"]})
    async def simulate_t(args):
        from tw import sim
        from . import signoff
        import re as _re
        name = _re.sub(r"[^A-Za-z0-9_-]+", "-", args.get("name") or "sim").strip("-")[:40] or "sim"
        probes = [str(x) for x in args.get("probes") or []][:8]
        req = (args.get("requirement") or "").strip()
        proj()                                            # the config as it is on disk now
        if req:
            st = await run(signoff.status, p)
            if not any(r["id"] == req or r["text"].lower() == req.lower() or r["text"].lower().startswith(req.lower()) for r in st["requirements"]):
                return _text(f"no requirement {req}; evidence action list shows them", error=True)
        label = (args.get("label") or "").strip()
        info = await run(sim.simulate, os.path.join(p.root, "docs", "sim"), name, args["netlist"], probes, label or name,
                         args.get("check") or None, req)
        hub.emit("sims")
        if info.get("error"):
            return _text("the simulation failed: " + info["error"] + "\n" + "\n".join(info.get("log") or []), error=True)
        lines = list(info["lines"])
        if req and label:
            await run(signoff.add_evidence, p, req, "sim", label + (f" ({info['check']})" if info.get("check") else ""),
                      f"docs/sim/{name}.cir", info["status"])
            hub.emit("signoff")
            lines.append(f"recorded for {req} (docs/sim/{name}.cir)")
        return _text("\n".join(lines) + f"\nsaved docs/sim/{name}.cir (the netlist), .csv (the waveforms)"
                     + (", .svg (the plot)" if info.get("scale") else "") + "; the user sees it under Docs > Simulations")

    @reg("library", "My parts: parts the user saved from earlier projects because they were checked and right -- symbol, "
         "footprint, 3D model, pin table, the JLC pad map, the user's notes. Look here first when choosing a part. "
         "action: search (q: words of its part number, value, maker or package) | use (id: copies it into this project's own "
         "libraries; returns the symbol and footprint lib ids and the fields to put on the schematic symbol) | kicad -- KiCad's "
         "own libraries (and this project's), instead of listing or reading library files: with q and kind (symbol | footprint), "
         "every entry with all those words, like q \"terminal 5.08 1x03\"; with id (\"Lib:Name\"; several, comma between), a symbol's "
         "pins with their names, types and sides, or a footprint's pads, pitch, body and courtyard in mm | make -- a part KiCad has "
         "not: with code (its LCSC code; several, comma between), its symbol and footprint from JLC's own drawing of it, into the "
         "project's library \"parts\"; or with footprint {name, descr, body: [w, h], pads: [{n, x, y, w, h, shape?: rect | round | "
         "oval | circle, turn?, drill?: mm or [w, h], plated?}, or a row {n: 1, to: 8, x, y, step: [dx, dy], w, h}]}, one from the "
         "data sheet's land pattern (mm from the part's middle, y down). The outline, courtyard, pin-1 mark and a large pad's "
         "paste windows are drawn for you. Compare either with the data sheet before you use it. Saving to My parts is the "
         "user's: they do it from a part's card.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["search", "use", "kicad", "make"]}, "q": {"type": "string"},
                                           "code": {"type": "string"}, "footprint": {"type": "object"},
                                           "kind": {"type": "string", "enum": ["symbol", "footprint"]}, "n": {"type": "integer"},
                                           "id": {"type": "string"}}, "required": ["action"]})
    async def library_t(args):
        from . import library
        if args["action"] == "make":
            from tw import partmaker, kilib
            from tw.jlc import LookupFailed
            fp = args.get("footprint")
            if not fp and not args.get("code"):
                return _text("code: an LCSC code, or footprint: {name, pads, body}", error=True)
            out, bad = [], 0
            for code in ([c for c in re.split(r"[\s,]+", args["code"]) if c][:8] if args.get("code") else [None]):
                try:
                    r = await run(partmaker.from_jlc, p.tw, code) if code else \
                        await run(partmaker.draw_footprint, p.tw, fp.get("name") or "", fp.get("pads"), fp.get("body"), fp.get("descr") or "", fp.get("tags") or "")
                except (partmaker.NotDrawn, LookupFailed, KeyError, TypeError, ValueError) as e:
                    out.append(f"{code or fp.get('name') or 'footprint'}: not made: {e}")
                    bad += 1
                    continue
                if code:
                    out.append(f"{code}: symbol {r.get('symbol') or 'none'}, footprint {r['footprint']}; " + "; ".join(f"{k} {v}" for k, v in r["fields"].items()))
                for lib_id in (r["footprint"], r.get("symbol") or ""):
                    if lib_id.startswith("parts:"):
                        out.append(kilib.as_text(await run(kilib.footprint if lib_id == r["footprint"] else kilib.symbol, p.tw, lib_id)))
                out += [f"  look at: {n}" for n in r["notes"]]
            hub.emit("files")
            return _text("\n".join(out), error=bool(bad) and bad == len(out))
        if args["action"] == "kicad":
            from tw import kilib
            if args.get("id"):
                out = []
                for lib_id in [x.strip() for x in re.split(r"[,\n]\s*(?=[\w.+-]+:)", args["id"]) if x.strip()][:6]:
                    for look in ((kilib.symbol, kilib.footprint) if args.get("kind") != "footprint" else (kilib.footprint,)):
                        try:
                            out.append(kilib.as_text(await run(look, p.tw, lib_id)))
                            break
                        except (KeyError, OSError):
                            continue
                    else:
                        out.append(f"{lib_id}: not in the libraries; search for it with q")
                return _text("\n".join(out))
            if not args.get("q"):
                return _text("q: words to look for, or id: the entry to read", error=True)
            out = []
            for kind in ([args["kind"]] if args.get("kind") else ["symbol", "footprint"]):
                rows, total = await run(kilib.find, p.tw, args["q"], kind, args.get("n") or (25 if args.get("kind") else 12))
                out += [f"{total} {kind}{'' if total == 1 else 's'}" + (f", the closest {len(rows)}" if total > len(rows) else "") + (":" if rows else "")]
                out += [f"  {x['id']}{'  ' + x['what'] if x['what'] else ''}" for x in rows]
            return _text("\n".join(out))
        if args["action"] == "search":
            found = await run(library.search, args.get("q") or "")
            if not found:
                return _text("nothing in the user's library matches" + (f" '{args.get('q')}'" if args.get("q") else ""))
            return _text("\n".join(f"{x['id']}: {x['name']} ({x.get('value') or ''}) {x.get('footprint_id') or ''}"
                                   f"{' LCSC ' + x['lcsc'] if x.get('lcsc') else ''}{' -- ' + x['notes'] if x.get('notes') else ''}"
                                   f" [from {x['from']['project']} {x['from']['ref']}, {x['saved']}]" for x in found[:30]))
        try:
            r = await run(library.use, p, args.get("id") or "")
        except KeyError:
            return _text(f"no {args.get('id')} in the library: search first", error=True)
        return _text(_json(r))

    @reg("nets", "The net model: what each net is. The checks, the router's net classes and the user's net list read it, "
         "so declare what names can't say: every supply's voltage and the current it carries, heavy-current lines (an "
         "e-match or motor output: kind signal with its current), each pair's partner and impedance, RF lines' "
         "impedance. action: list (kind?: power | ground | pair | clock | fast | rf | analog | signal) | get (net) | "
         "declare (items: [{net, kind?, voltage? V, current? A, pair?, iface?, impedance? ohm, class?, note?}]; a field "
         "set to null is removed) | classes (apply?: true writes the net classes the declarations call for into the "
         "KiCad project; without it, a preview). Use this rather than editing net classes by hand.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["list", "get", "declare", "classes"]},
                                           "kind": {"type": "string"}, "net": {"type": "string"}, "apply": {"type": "boolean"},
                                           "items": {"type": "array", "items": {"type": "object"}}},
          "required": ["action"]})
    async def nets(args):
        from tw import netmodel
        tw = proj()
        act = args.get("action", "list")
        if act == "declare":
            done, errs = [], []
            for it in args.get("items") or []:
                it = dict(it or {})
                net = str(it.pop("net", "") or "").strip()
                if not net:
                    errs.append("an item without a net")
                    continue
                try:
                    rec = await run(netmodel.declare, tw, net, **{k: v for k, v in it.items() if k in netmodel.FIELDS})
                    done.append(f"{net}: {json.dumps(rec)}")
                except ValueError as e:
                    errs.append(f"{net}: {e}")
            p.reload()
            hub.emit("nets.changed")
            m = await run(netmodel.for_project, proj())
            unused = [k for k, _ in m.unused_keys()]
            txt = "declared:\n" + "\n".join(done) if done else "nothing declared"
            if errs:
                txt += "\nnot declared: " + "; ".join(errs)
            if unused:
                txt += "\nno net has these names (check the spelling): " + ", ".join(unused)
            return _text(txt, error=bool(errs) and not done)
        m = await run(netmodel.for_project, tw)
        if act == "get":
            r = m.get(args.get("net") or "")
            return _text(_json(r) if r else f"no net named {args.get('net')!r}", error=not r)
        if act == "classes":
            from tw.board import Board
            from tw.pro import ProjectSettings
            board = await run(Board.load, tw.pcb) if tw.has_pcb() else None
            classes, assign = await run(netmodel.suggest_classes, m, board, pro=ProjectSettings.load(tw.pro) if tw.pro else None)
            if not classes and not assign:
                return _text("no net needs its own class yet (declare currents, or impedances for pairs and RF lines)")
            lines = [f"{name}: {_json(spec)} <- {', '.join(sorted(n for n, c in assign.items() if c == name))}"
                     for name, spec in classes.items()]
            if args.get("apply"):
                if not tw.pro:
                    return _text("no KiCad project file yet", error=True)
                rt.mark_self(10)
                changed = await run(netmodel.apply_classes, tw.pro, classes, assign)
                hub.emit("rules.changed")
                lines.append("written: " + (", ".join(changed) if changed else "nothing changed"))
            else:
                lines.append("(preview; apply: true writes them)")
            return _text("\n".join(lines))
        kind = args.get("kind")
        rows = []
        for n, r in sorted(m.records.items()):
            if kind and r["kind"] != kind:
                continue
            decl = sorted({v for k, v in r["source"].items() if v != "inferred"})
            rows.append({**{k: v for k, v in r.items() if k != "source"}, "net": netmodel.short(n),
                         "declared": decl or None})
        return _text(m.summary() + "\n" + _json(rows[:400]))

    @reg("agenda", "Your agenda for the user's current request, shown to them as a live checklist above the chat. "
         "Call it before you start any request that takes more than two steps, with 3-8 concrete steps in order; "
         "then call it again with the whole list whenever you start a step (status active), finish one (done, and "
         "note: the result in a few words), or the plan changes (add steps; a dropped one is skipped). One step "
         "active at a time. Write steps in the user's terms ('Route the 5 V supply', not 'call route').",
         {"type": "object", "properties": {
             "title": {"type": "string", "description": "the goal, in a few words"},
             "items": {"type": "array", "items": {"type": "object", "properties": {
                 "text": {"type": "string"}, "status": {"type": "string", "enum": list(AGENDA_STATUS)},
                 "note": {"type": "string"}}, "required": ["text", "status"]}}},
          "required": ["items"]})
    async def agenda(args):
        items = []
        for it in args.get("items") or []:
            text = str((it or {}).get("text") or "").strip()
            if text:
                st = it.get("status") if it.get("status") in AGENDA_STATUS else "todo"
                items.append({"text": text[:160], "status": st, **({"note": str(it["note"])[:240]} if it.get("note") else {})})
        if not items:
            return _text("the agenda needs at least one step", error=True)
        ag = {"title": str(args.get("title") or "").strip()[:90], "items": items, "t": time.time()}
        rt.agenda = ag
        mgr = app.agents.get(p.id)
        sess = mgr.session if mgr else None
        if sess:
            turn = mgr.turn["tid"] if mgr.turn else None
            sess.append({"kind": "agenda", **ag, "turn": turn})
            sess.meta["agenda"] = ag
            mgr._save_meta(sess.meta)
        hub.emit("agent.agenda", sid=sess.sid if sess else None, agenda=ag)
        done = sum(i["status"] in ("done", "skipped") for i in items)
        now = next((i["text"] for i in items if i["status"] == "active"), None)
        return _text(f"agenda: {done}/{len(items)} done" + (f"; now: {now}" if now else ""))

    # ------------------------------------------------------------------ the guided start's canvas
    def _canvas_changed(cv):
        from . import canvas as cvs
        hub.emit("canvas.update", canvas=cvs.enrich(p.root, cv))
        codes = [c for c in cvs.missing_codes(p.root, cv) if c not in (cv.get("pending") or [])]
        if codes:                                 # look the new parts up, then draw them again with stock and price
            cvs.set_pending(p.root, codes, True)

            def look():
                try:
                    from . import bom as bomlib
                    bomlib.lookup(p.tw, codes, budget=60.0)
                finally:
                    cvs.set_pending(p.root, codes, False)
                    hub.emit("canvas.update", canvas=cvs.enrich(p.root, cvs.load(p.root)))
            threading.Thread(target=look, daemon=True).start()

    @reg("canvas", "The live canvas beside the chat during a guided start: what you have worked out so far, drawn for "
         "the user as you go. Replace one section at a time. requirements: {items: [{label, value}]} -- the key "
         "specs (power in, rails and currents, interfaces, size, quantity, how it is built). diagram: {blocks: [{id, "
         "label, kind: power|mcu|sensor|connector|io|rf|memory|display|motor|audio|other, note}], links: [{from, to, "
         "label, kind: power|signal|bus}]} -- the block diagram. connectors: {items: [{name, type, ref, edge: "
         "left|right|top|bottom, pins: [{n, signal}]}], board: {w, h}} -- every connector with its pinout and the "
         "board edge it sits on. floorplan: {board: {w, h, radius}, holes: [{id, ref, x, y, d}], items: [{id, label, "
         "ref, kind, w, h, note, side?: top|bottom, and either edge: left|right|top|bottom with at (mm along that edge: from "
         "the top for left/right, from the left for top/bottom) and w along the edge, h into the board (rot 90 swaps them) "
         "for a connector, or x, y (its centre) for a block}], keepouts: [{label, "
         "x, y, w, h}], note} -- the board to scale before the schematic exists: mm from the top-left corner, y down, "
         "sizes the real footprints' (a block: the area its parts will need). The user can drag anything on it; what "
         "they moved, sized, added or removed stays so (moved, sized, added, gone) -- ask before changing it. Use the same "
         "id for a thing in the diagram and on the floorplan: the app draws the diagram's links between them on the "
         "board. parts: {items: [{role, mpn, lcsc, package, "
         "qty, why}]} -- the key parts (with LCSC codes; the app shows their stock and price). proposal: when the user "
         "asks you to suggest a layout -- {moves: [{id, x, y (a block, hole or keep-out) | edge, at (a connector), rot?, "
         "why: a few words}], replies: [{note: its number, text, outcome: followed | declined}], summary} -- drawn as "
         "ghosts for them to accept all, some or none; reply to every note they gave; locked items cannot move. Without data: the "
         "section as it stands, nothing changed.",
         {"type": "object", "properties": {"section": {"type": "string", "enum": ["requirements", "diagram", "connectors", "floorplan", "parts", "proposal"]},
                                           "data": {"type": "object"}}, "required": ["section"]})
    async def canvas_tool(args):
        from . import canvas as cvs
        if not args.get("data") and args["section"] in cvs.SECTIONS:
            # asked to see it: a section is never emptied by accident
            sec = (await run(cvs.load, p.root)).get(args["section"])
            return _text(_json(sec) if sec else f"{args['section']}: nothing there yet")
        if args["section"] == "proposal":
            try:
                cv = await run(cvs.propose, p.root, args.get("data") or {})
            except ValueError as e:
                return _text(str(e), error=True)
            _canvas_changed(cv)
            pr = cv.get("proposal") or {}
            missing = [i + 1 for i in range(len(pr.get("notes") or [])) if not any(r["note"] == i + 1 for r in pr.get("replies") or [])]
            return _text(f"suggested {len(pr.get('moves') or [])} moves for the user to accept" +
                         (f"; reply to note{'s' if len(missing) > 1 else ''} {', '.join(map(str, missing))} too" if missing else ""))
        cv = await run(cvs.update, p.root, args["section"], args.get("data") or {})
        _canvas_changed(cv)
        sec = cv.get(args["section"]) or {}
        n = len(sec.get("items") or sec.get("blocks") or [])
        kept = [o.get("ref") or o.get("label") or o["id"] for o in (sec.get("items") or []) + (sec.get("holes") or [])
                if args["section"] == "floorplan" and o.get("moved")]
        solved = (sec.get("solved") or {}).get("lines") or [] if args["section"] == "floorplan" else []
        from . import feasible
        new = await run(cvs.untold, p.root, await run(feasible.check, p.root, cv))
        said = ("\nChecked against the user's picks -- tell the user now, plainly, with the fix (or change your plan):\n- " +
                "\n- ".join(feasible.lines(new)) if new else "")
        return _text(f"canvas {args['section']} updated ({n} item{'s' if n != 1 else ''})" + said +
                     (f"; kept as the user has them: {', '.join(kept)}" if kept else "") +
                     (f"; left off, because the user removed them: {', '.join(sec['gone'])}" if sec.get("gone") else "") +
                     ("\nThe floorplan solver (not the user) checked it -- blocks inside the board and apart, connectors on "
                      "their edges:\n- " + "\n- ".join(solved) +
                      "\nTell the user about anything that does not fit, and what would." if solved else ""))

    @reg("ready_to_start", "Guided start: the intake is done. Call it once the requirements are settled and written to "
         "docs/requirements.md and the canvas is filled in: summary (two sentences: what you will build) and steps (the "
         "plan, 4-8 steps in the user's terms). The user then sees a Start button; stop and wait -- the design begins "
         "when they press it.",
         {"type": "object", "properties": {"summary": {"type": "string"}, "steps": {"type": "array", "items": {"type": "string"}}},
          "required": ["summary", "steps"]})
    async def ready_to_start(args):
        from . import canvas as cvs
        if not cvs.start_of(p.cfg):
            return _text("this project has no guided start: carry on in the chat", error=True)
        cv = await run(cvs.update, p.root, "plan", {"summary": args.get("summary"), "steps": args.get("steps")})
        await run(p.set_start_phase, "ready")
        _canvas_changed(cv)
        hub.emit("project.start", phase="ready")
        return _text("The Start card is showing. Stop here and wait: the user starts the design with the Start button "
                     "(or keeps talking to change the plan -- then call ready_to_start again).")

    @reg("bringup", "Testing the built board, step by step, with the user at the bench. action: write (steps: the plan, in the order "
         "to do it, unpowered checks first, then power with a current limit, each rail, then each interface; intro: one or two "
         "lines; it replaces docs/bring-up.md) | results (what each step expected and what the user measured; board: which one, "
         "else the current one) | diagnose (step: the key of a step that failed, steps: the next measurements that tell the "
         "possible causes apart, most likely first, at most five; the app shows them to the user after that step and sends "
         "you the readings). A step: {do: what to do, in one or two sentences for someone holding the probe, section, caution: "
         "what could be damaged, readings: [{what, net, at: where to put the probe (a test point or a pin: TP3, C210.1), min, "
         "max, unit}]}. Give limits that a good board meets and a faulty one does not; name an easy place to touch.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["write", "results", "diagnose"]}, "intro": {"type": "string"},
                                           "steps": {"type": "array", "items": {"type": "object"}}, "step": {"type": "string"},
                                           "board": {"type": "string"}}, "required": ["action"]})
    async def bringup_tool(args):
        from . import bringup
        a = args["action"]
        try:
            if a == "write":
                n = await run(bringup.write, p.root, args.get("steps") or [], args.get("intro") or "")
                hub.emit("bringup")
                return _text(f"wrote docs/bring-up.md: {n} steps. The user works through them under Project > Bring-up.")
            if a == "diagnose":
                n = await run(bringup.diagnose, p.root, args.get("board") or bringup.load(p.root)["current"], args.get("step") or "", args.get("steps") or [])
                hub.emit("bringup", step=args.get("step"))
                return _text(f"{n} measurements added after that step: the user takes them and you are told the readings. Stop here.")
        except ValueError as e:
            return _text(str(e), error=True)
        return _text(await run(bringup.as_text, p.root, args.get("board")))

    @reg("revision", "The change list of the board's next revision (Project > Revisions): what was wrong with the board that was "
         "built, and what changes. action: list | add (text: a problem you found that belongs on it) | update (id, status: done "
         "| not_needed | open, cause: why it went wrong, change: what you changed, refs: the parts touched). On a revision, make "
         "the smallest change that cures each cause and leave the rest of the board as it is -- it is known to work: do not "
         "redraw, re-place or re-route what no item asks for. Close every item with its cause and its change.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["list", "add", "update"]}, "id": {"type": "string"},
                                           "text": {"type": "string"}, "status": {"type": "string", "enum": ["done", "not_needed", "open"]},
                                           "cause": {"type": "string"}, "change": {"type": "string"},
                                           "refs": {"type": "array", "items": {"type": "string"}}}, "required": ["action"]})
    async def revision_tool(args):
        from . import respin
        try:
            if args["action"] == "add":
                ids = await run(respin.add, p, [{"text": args.get("text") or "", "source": "claude"}])
                hub.emit("revisions")
                return _text(f"added as {ids[0]}")
            if args["action"] == "update":
                it = await run(lambda: respin.update(p, args.get("id") or "", **{k: args[k] for k in ("status", "cause", "change", "refs") if k in args}))
                hub.emit("revisions")
                return _text(f"{it['id']} is {it['status'].replace('_', ' ')}")
        except ValueError as e:
            return _text(str(e), error=True)
        return _text(await run(respin.as_text, p))

    @reg("lessons", "The knowledge base of lessons from real boards. action: search (query) | get (id) | add (title, body, "
         "tags: record a trap you just hit so every future project knows) | list.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["search", "get", "add", "list"]},
                                           "query": {"type": "string"}, "id": {"type": "string"}, "title": {"type": "string"},
                                           "body": {"type": "string"}, "tags": {"type": "array", "items": {"type": "string"}}},
          "required": ["action"]})
    async def lessons(args):
        a = args["action"]
        if a == "list":
            return _text(knowledge.index_text())
        if a == "get":
            l = knowledge.get(args.get("id", ""))
            return _text(f"# {l['title']}\n{l['body']}")
        if a == "search":
            ls = knowledge.search(args.get("query", ""))
            return _text("\n\n".join(f"## {l['id']}: {l['title']}\n{l['body'][:1500]}" for l in ls) or "nothing found")
        l = knowledge.add(args.get("title", "untitled"), args.get("body", ""), args.get("tags") or [],
                          source=f"{p.name}, {time.strftime('%Y-%m-%d')}")
        app.hubs_emit_all("lessons.changed", id=l["id"])
        return _text(f"recorded lesson {l['id']}")

    @reg("snapshot", "Checkpoint the project in its history (git), e.g. before a large change. message: what state this is.",
         {"type": "object", "properties": {"message": {"type": "string"}}, "required": ["message"]})
    async def snapshot(args):
        h = await run(history.snapshot, p.root, args["message"])
        hub.emit("history.snapshot", hash=h, message=args["message"])
        return _text(f"checkpoint {h}" if h else "nothing changed since the last checkpoint")

    @reg("kicad", "The KiCad live link. action: status | open (open the project in KiCad) | save (save KiCad's copy of the "
         "board and schematic) | reload (make KiCad re-read the files after you edited them) | selection.",
         {"type": "object", "properties": {"action": {"type": "string", "enum": ["status", "open", "save", "reload", "selection"]}},
          "required": ["action"]})
    async def kicad_t(args):
        a = args["action"]
        tw = proj()
        if a == "status":
            return _text(_json(await run(twlive.status)))
        if a == "open":
            await run(app.open_in_kicad, p, "project")
            return _text("asked KiCad to open the project (the user may need to enable the API: Preferences > Plugins)")
        if a == "selection":
            return _text(_json(rt.selection))
        link = await run(twlive.link_for, tw.pcb)
        sch = await run(twlive.sch_link_for, tw.hw)
        done = []
        for l, name in ((link, "board"), (sch, "schematic")):
            if l is None:
                continue
            try:
                await run(getattr(l, a))
                done.append(name)
            except Exception as e:
                done.append(f"{name} failed: {e}")
        return _text(f"{a}: " + (", ".join(done) if done else "nothing open in KiCad (or the API is off)"))

    @reg("outputs", "Generate the fab and documentation outputs and the release zip (Gerbers, drill, BOM, CPL fitted to "
         "JLC's footprints, PDFs, STEP, renders). renders: include the 3D renders (slower).",
         {"type": "object", "properties": {"renders": {"type": "boolean"}}})
    async def outputs(args):
        from tw.outputs import Outputs
        tw = proj()
        rt.mark_self(600)
        try:
            o = Outputs(tw)
            z = await run(o.all, bool(args.get("renders", True)))
        finally:
            rt.mark_self(4)
        hub.emit("outputs.done", release=os.path.relpath(z, p.root))
        return _text("\n".join(o.log) + f"\nrelease: {os.path.relpath(z, p.root)}")

    return tools


class LiveMirror:
    """Mirrors the grid router's progress into the open KiCad board: each routed net appears as it is
    found (one undo step per net), ripped nets disappear, the pours are refilled at the end."""

    def __init__(self, link):
        self.link = link
        self.items = {}          # net -> created items

    def on(self, ev):
        st, net = ev.get("status"), ev.get("net")
        try:
            if st in ("routed", "escape", "stitch") and (ev.get("tracks") or ev.get("vias")):
                objs = [self.link._track(t) for t in ev.get("tracks", [])] + [self.link._via(v) for v in ev.get("vias", [])]
                c = self.link.b.begin_commit()
                created = self.link.b.create_items(objs)
                self.link.b.push_commit(c, f"Tracewright: route {net.rsplit('/', 1)[-1]}")
                self.items.setdefault(net, []).extend(created)
            elif st == "ripped":
                self._remove(net)
        except Exception:
            traceback.print_exc()

    def _remove(self, net):
        its = self.items.pop(net, [])
        if its:
            c = self.link.b.begin_commit()
            self.link.b.remove_items(its)
            self.link.b.push_commit(c, f"Tracewright: rip up {net.rsplit('/', 1)[-1]}")

    def finish(self):
        try:
            self.link.refill()
        except Exception:
            pass
        self.link.save()
