"""A project at a glance, for the Overview tab: where the design is, the numbers that matter (checks,
board, parts, cost), what to do next, and what happened lately. Read from what the app already
keeps (the board, the BOM cache, the last check run, the history, the conversations) without running
anything slow."""
import os
from . import history


def _board_stats(rt):
    tw = rt.p.tw
    if not tw.has_pcb():
        return None
    b = rt.board()
    if b is None:
        return None
    s = b.summary()
    placed = [f for f in b.fp_list if f.pads and (not b.outline or b.on_board(f))]
    pads_on = {}
    for p in b.pads():
        if p.net and not p.net.startswith("unconnected-"):
            pads_on[p.net] = pads_on.get(p.net, 0) + 1
    signal = {n for n, k in pads_on.items() if k >= 2}          # nets that need copper between pads
    unrouted = rt._unrouted()
    if unrouted is not None:                                   # a fresh DRC knows what is still open
        routed = max(0, len(signal) - len(unrouted))
    else:                                                      # else: copper on the net, tracks or a pour
        routed = len(({t.net for t in b.tracks if t.net} | {z.net for z in b.zones if z.net and not z.is_rule_area}) & signal)
    return {"w": s["size_mm"][0], "h": s["size_mm"][1], "layers": s["copper_layers"], "parts": s["footprints"], "placed": len(placed),
            "off_board": len(s.get("off_board") or []), "tracks": s["tracks"], "vias": s["vias"], "nets": len(signal),
            "routed": routed, "unrouted": None if unrouted is None else len(unrouted), "outline": s["outline_closed"]}


def _bom(rt):
    from . import bom as bomlib
    tw = rt.p.tw
    if not tw.has_sch():
        return None
    try:
        d = bomlib.bom_data(tw, rt.board() if tw.has_pcb() else None)
    except Exception:
        return None
    return None if d.get("empty") else d.get("totals")


AUTOMATIC = ("Before updating the toolkit", "Before: ")          # housekeeping checkpoints: in History, not in Recent activity


def _activity(rt, app, n=6):
    out = []
    for c in [c for c in history.log(rt.p.root, 3 * n) if not c["message"].startswith(AUTOMATIC)][:n]:
        out.append({"kind": "checkpoint", "when": c["date"], "text": c["message"], "by": "claude" if c["message"].startswith(("Claude", "Before")) else "you"})
    a = app.agents.get(rt.p.id)
    idx = a.index() if a else _sessions_index(rt)
    for s in idx[:3]:
        out.append({"kind": "conversation", "when": s.get("updated"), "text": s.get("title") or "Conversation", "turns": s.get("turns", 0), "sid": s["sid"]})
    out.sort(key=lambda x: str(x.get("when") or ""), reverse=True)
    return out[:n]


def _sessions_index(rt):
    import json
    try:
        with open(os.path.join(rt.p.state_dir("sessions"), "index.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def check_count():
    """How many design checks run by default (the number the app quotes)."""
    try:
        from tw.checks import load_all
        return len([c for c in load_all() if c.default and not c.id.startswith("project.")])
    except Exception:
        return 0


def next_steps(p, board, bom, checks, sourcing, stock=None):
    """Up to four things to do now, most useful first: {title, detail, action: {kind: chat | tab | command, ...}}."""
    tw = p.tw
    out = []
    ask = lambda text: {"kind": "chat", "text": text}
    if not tw.has_sch() or (not tw.has_pcb() and bom is not None and not bom.get("parts")):    # (a new project's sheet is empty)
        out.append({"icon": "sparkles", "title": "Start the design", "detail": "Claude asks what it needs to know, then writes the requirements.",
                    "action": ask("Start the design from the brief: ask me only what changes the design, then write docs/requirements.md.")})
        return out
    if not tw.has_pcb():
        out.append({"icon": "circuit-board", "title": "Create the board", "detail": "From the schematic, with a proposed outline.",
                    "action": ask("Create the board from the schematic (sync_board), then propose an outline, mounting holes and connector positions before placing anything.")})
    elif board:
        loose = board["parts"] - board["placed"]
        if loose > 0:
            out.append({"icon": "move", "title": f"Place {loose} part{'s' if loose != 1 else ''}", "detail": "Not on the board yet.",
                        "action": ask("Place the parts that are not on the board yet, in functional groups, one group at a time, explaining each step.")})
        left = (board["nets"] - board["routed"]) if board["nets"] else 0
        if board["unrouted"]:
            out.append({"icon": "route", "title": f"Route {board['unrouted']} open connection{'s' if board['unrouted'] != 1 else ''}", "detail": "Found by the last DRC.",
                        "action": ask("Route the unrouted connections: supplies first, then signals, and run the routing checks afterwards.")})
        elif left > 0 and board["tracks"] == 0:
            out.append({"icon": "route", "title": "Route the board", "detail": f"{board['nets']} nets, no copper yet.",
                        "action": ask("Route the board: supplies first, then pairs, then signals. Stream it and run the routing checks afterwards.")})
    c = (checks or {}).get("counts") or {}
    if not checks:
        out.append({"icon": "list-checks", "title": "Run checks", "detail": f"{check_count()} design, fab and assembly checks.", "action": {"kind": "command", "name": "run-checks"}})
    elif checks.get("stale"):
        out.append({"icon": "list-checks", "title": "Run the checks again", "detail": "The design changed after the last run.",
                    "action": {"kind": "command", "name": "run-checks"}})
    elif c.get("error"):
        out.append({"icon": "circle-x", "title": f"Fix {c['error']} check error{'s' if c['error'] != 1 else ''}", "detail": "Errors block ordering.",
                    "action": ask("Explain the check errors, most important first, and fix what you can.")})
    elif c.get("warning"):
        out.append({"icon": "triangle-alert", "title": f"Review {c['warning']} warning{'s' if c['warning'] != 1 else ''}", "detail": "Fix or waive each before ordering.",
                    "action": {"kind": "tab", "tab": "checks"}})
    if bom and sourcing == "jlc" and bom.get("no_lcsc"):
        out.append({"icon": "microchip", "title": f"Find LCSC codes for {bom['no_lcsc']} part{'s' if bom['no_lcsc'] != 1 else ''}", "detail": "Needed for JLC assembly.",
                    "action": ask("Find in-stock LCSC codes (JLC Basic parts where possible) for every assembled part that has none, and add them to the schematic.")})
    if stock and (stock.get("out") or stock.get("gone")):
        n = stock.get("out", 0) + stock.get("gone", 0)
        out.append({"icon": "package", "title": f"{n} part{'s' if n != 1 else ''} short for {stock['boards']} boards",
                    "detail": "Out of stock or discontinued: find stand-ins in the BOM.", "action": {"kind": "tab", "tab": "bom"}})
    if checks and not checks.get("stale") and not c.get("error") and tw.has_pcb():
        from . import signoff
        so = signoff.current(p)
        if so and so["valid"]:
            out.append({"icon": "shopping-cart", "title": "Order the board", "detail": "Generate the files and send them to the fab.", "action": {"kind": "tab", "tab": "outputs"}})
        else:
            out.append({"icon": "badge-check", "title": "Sign the design off" if not so else "Sign it off again",
                        "detail": "Approve or reject the waivers, then sign off: ordering needs it." if not so else "The design changed after the sign-off.",
                        "action": {"kind": "tab", "tab": "signoff"}})
    return out[:4]


def _stock(rt):
    try:
        from . import stock
        if not rt.p.tw.has_sch():
            return None
        st = stock.status(rt.p.tw, rt.board() if rt.p.tw.has_pcb() else None)
        return {k: st[k] for k in ("boards", "out", "low", "gone")}
    except Exception:
        return None


def overview(app, rt):
    from . import order
    p = rt.p
    board = _board_stats(rt)
    bom = _bom(rt)
    checks = p.checks_summary()
    sourcing = order.mode(p.tw)
    est = None
    if board and bom:
        try:
            est = order.estimate(order.specs(rt.board()), bom, sourcing, 5)["total"]
        except Exception:
            est = None
    return {"project": p.summary(), "board": board, "bom": bom, "checks": checks, "sourcing": sourcing, "estimate": est,
            "estimate_parts": bool(bom and bom.get("cost") is not None),
            "next": next_steps(p, board, bom, checks, sourcing, _stock(rt)), "activity": _activity(rt, app), "check_count": check_count(),
            "has_sch": p.tw.has_sch(), "has_pcb": p.tw.has_pcb(), "picture": _picture(p)}


def _picture(p):
    """What the board's picture was drawn from (its address changes only when the board does)."""
    try:
        return str(os.stat(p.tw.pcb).st_mtime_ns) if p.tw.has_pcb() else ""
    except OSError:
        return ""
