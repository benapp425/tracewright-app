"""When a board will not route: what in the design is in the way, and the changes that would get it routed, cheapest
first -- the way a designer reads a failed route before trying again, instead of running the same route again.

    r = changes(project, board=None)
        {"open": n, "nets": total, "attempt": k, "stop": bool, "changes": [change], "lines": [...]}
    record(project, summary)      after each route: one try counted in build/redesign.json (reset once all is routed)

A change: {"id", "title", "detail", "cost": "free" | "time" | "board" | "fab", "stage", "do": {"tool", "args"},
"auto": the app can make it in one click, "ask": it costs money or changes the product -- the user decides}.

  pins     GPIO moved to the pins that face their parts (tw.gpioswap): free; the firmware's pin map changes
  time     a longer time limit, when the route stopped at it
  open     the open nets routed again on their own, with the time to themselves
  walled   a pad closed in by a keepout, a copper drawing or another part's pads: the part moved, or the rule changed
  room     the parts at a crowded spot given more room (placed again with the route plan's check)
  layers   two more signal layers: a step in the board's price
  hdi      vias in the pads under a ball grid: a fab option that costs noticeably more (tw.hdi asks the user)
  size     a larger board, when the whole board is short of room for its tracks

After three tries that did not route it, "stop" is set: no more retries are offered, and what is open and what it would
take go to the user to decide.
"""
import json, os, re, time

TRIES = 3


def _short(n):
    return (n or "").rsplit("/", 1)[-1]


def _state_path(project):
    return os.path.join(project.build, "redesign.json")


def _state(project):
    try:
        with open(_state_path(project)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"attempts": []}


def record(project, summary, nets=None):
    """One route counted: how many nets it left open and how it ended (a route of chosen nets counts only for them: each
    net's failures are kept, so routing the same few again and again also comes to a stop). A route that left nothing
    open clears its nets' counts; one of the whole board routed in full starts everything again."""
    st = _state(project)
    failed = {_short(n) for n in (summary.get("failed") or {})}
    fails = st.setdefault("net_fails", {})
    for n in failed:
        fails[n] = fails.get(n, 0) + 1
    for n in (nets or []):                               # asked for and routed this time: its count starts again
        if _short(n) not in failed:
            fails.pop(_short(n), None)
    if not failed and not nets:
        st = {"attempts": [], "net_fails": {}, "routed_at": time.strftime("%Y-%m-%d %H:%M")}
    elif failed and not nets:
        st["attempts"] = (st.get("attempts") or [])[-9:] + [{"at": time.strftime("%Y-%m-%d %H:%M"), "open": len(failed),
                                                               "halted": summary.get("halted")}]
    try:
        os.makedirs(project.build, exist_ok=True)
        with open(_state_path(project), "w") as f:
            json.dump(st, f, indent=1)
    except OSError:
        pass
    return st


def made(project, change_id):
    """A change the user or Claude made: noted on the last try, so the next one is read against it."""
    st = _state(project)
    if st.get("attempts"):
        st["attempts"][-1].setdefault("changes", []).append(change_id)
        with open(_state_path(project), "w") as f:
            json.dump(st, f, indent=1)


def _report(project):
    try:
        with open(os.path.join(project.build, "route-report.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def changes(project, board=None, gpio=True):
    from .board import Board
    from .ratsnest import ratsnest
    b = board or Board.load(project.pcb)
    rep = _report(project)
    summ = rep.get("summary") or {}
    open_nets = sorted({l[-1] for l in ratsnest(b)})
    total = summ.get("nets") or len({p.net for f in b.fp_list for p in f.pads if p.net and not p.net.startswith("unconnected-")})
    st = _state(project)
    tries = st.get("attempts") or []
    out = {"open": len(open_nets), "nets": total, "attempt": len(tries), "stop": False, "changes": [], "lines": [],
           "open_nets": [_short(n) for n in open_nets[:40]]}
    if not open_nets:
        out["lines"].append("every net is routed")
        return out
    ch = out["changes"]
    failed = {(_short(k)): v for k, v in (summ.get("failed") or {}).items()}

    # pins: free, and often the whole answer at a microcontroller
    if gpio:
        try:
            from . import gpioswap
            pl = gpioswap.propose(project, b, log=lambda m: None)
            if pl["moves"] and pl["crossings_before"] - pl["crossings_after"] >= 2:
                refs = ", ".join(sorted({m["ref"] for m in pl["moves"]}))
                ch.append({"id": "pins", "title": f"Move {len(pl['moves'])} GPIO line{'s' if len(pl['moves']) > 1 else ''} on {refs}",
                           "detail": f"to the pins that face their parts: {pl['crossings_before']} crossings at the chip down to "
                                     f"{pl['crossings_after']}. The firmware's pin map changes" +
                                     (" (docs/pin-plan.md lists each move)." if pl.get("can_apply") else
                                      "; the schematic is not drawn from a script, so the moves are made on its sheets."),
                           "cost": "free", "stage": "pins", "do": {"tool": "pins", "args": {"kind": "gpio", "action": "apply"}},
                           "auto": bool(pl.get("can_apply")), "ask": False, "moves": [f"{_short(m['net'])}: pin {m['from']} ({m['from_name']}) -> "
                                                                 f"{m['to']} ({m['to_name']})" for m in pl["moves"][:24]]})
        except Exception:
            pass
    # time: it stopped at its limit
    if summ.get("halted") == "time":
        lim = float(summ["limit_min"]) if summ.get("limit_min") is not None else 10.0
        new = int(min(120, max(lim * 2, lim + 10)))
        ch.append({"id": "time", "title": f"Give it {new} minutes", "detail": f"it stopped at its {lim:g} min limit with "
                   f"{len(open_nets)} nets open: more time lets it untangle them (Board > Routing > Time limit).",
                   "cost": "time", "stage": "routing", "do": {"tool": "route", "args": {"minutes": new}}, "auto": True, "ask": False})
    # walled in: a pad no route can leave
    walled = [(n, w) for n, w in failed.items() if "no path even on the fixed copper" in str(w)]
    for n, w in walled[:3]:
        m = re.match(r"\(([-\d.]+), ([-\d.]+)\)", str(w))
        at = f" at ({float(m.group(1)):.1f}, {float(m.group(2)):.1f}) mm" if m else ""
        ch.append({"id": f"walled:{n}", "title": f"Free {n}'s pad{at}", "detail": "even with every other route gone it has "
                   "no way out: a keepout, a copper drawing or a part's pads close it in. Move the part, or change the rule there.",
                   "cost": "free", "stage": "placement", "do": {"tool": "place", "args": {}}, "auto": False, "ask": False})
    # room: crowded spots from the route plan
    plan = summ.get("plan") or {}
    spots = [h for h in plan.get("hotspots") or [] if h.get("parts")] if plan.get("over_room") else []
    refs, places = [], []
    for h in spots[:6]:                                   # connectors stay at their edge: the parts round them move
        refs += [r for r in h["parts"][:5] if r not in refs and not re.match(r"^(J|P|CN|X|H|MH|TP)\d", r)]
        if not any(abs(h["at"][0] - q["at"][0]) + abs(h["at"][1] - q["at"][1]) < 6 for q in places):
            places.append(h)
    if refs:
        where = "; ".join(f"({h['at'][0]:.0f}, {h['at'][1]:.0f}) mm on {h['layer']}" for h in places[:3])
        ch.append({"id": "room", "title": f"Give {', '.join(refs[:6])} more room", "detail": f"the tracks there need more "
                   f"room than the parts leave ({where}): placed again with the route plan's check, they spread or turn so "
                   "their pins face where the nets go.", "cost": "free", "stage": "placement",
                   "do": {"tool": "arrange", "args": {"refs": refs[:12], "routable": True}}, "auto": False, "ask": False})
    # open nets on their own, while there is something to gain from it
    if len(open_nets) <= max(12, 0.25 * (total or 0)) and not out["stop"]:
        ch.append({"id": "open", "title": f"Route the {len(open_nets)} open nets on their own" if len(open_nets) > 1 else
                   f"Route {_short(open_nets[0])} on its own",
                   "detail": f"with the time to {'themselves' if len(open_nets) > 1 else 'itself'}, keeping everything routed so far.",
                   "cost": "time", "stage": "routing",
                   "do": {"tool": "route", "args": {"nets": out["open_nets"][:40]}}, "auto": True, "ask": False})
    # what costs money: layers, HDI, size
    try:
        from . import routability
        ra = routability.estimate(project, b)
    except Exception:
        ra = {}
    nl = (ra.get("demand") or {}).get("signal_layers") or len(getattr(b, "copper", []) or [])
    copper = len(getattr(b, "copper", []) or [])
    dem = (ra.get("demand") or {}).get("use") or 0
    # short of room: the estimate says so, or a route left many nets open where the plan found channels full
    short_of_room = ra.get("verdict") in ("tight", "impossible") or (
        len(failed) >= max(3, 0.05 * (total or 0)) and (dem >= 0.3 or bool(spots) or bool(summ.get("contested"))))
    if short_of_room and copper and copper < 8:
        ch.append({"id": "layers", "title": f"{copper + 2} copper layers instead of {copper}",
                   "detail": ("the inner pair carries ground and power, so both outer layers are free for signals"
                              if copper == 2 else "two more signal layers beside a ground plane")
                   + f" (now {nl} signal layer{'s' if nl != 1 else ''}, the tracks need about {round(100 * dem)}% of the "
                   "free area). A step in the board's price at the fab.", "cost": "board", "stage": "stack-up",
                   "do": {"tool": "stackup", "args": {"layers": copper + 2}}, "auto": False, "ask": True})
    esc = [e for e in ra.get("escapes") or [] if e.get("need", 0) > e.get("have", 0)]
    try:
        from . import hdi
        hdi_on = hdi.on(getattr(project, "cfg", None) or {})
    except Exception:
        hdi_on = False
    if esc and not hdi_on:
        ch.append({"id": "hdi", "title": "Vias in the pads under " + ", ".join(e["ref"] for e in esc[:3]),
                   "detail": f"{esc[0]['ref']} needs {esc[0]['need']} signal layers to get its balls out and has {esc[0]['have']}: "
                             "filled vias in its pads (HDI) free the room between them. It costs noticeably more and fewer fabs make it.",
                   "cost": "fab", "stage": "fab", "do": {"tool": "stackup", "args": {"hdi": True}}, "auto": False, "ask": True})
    if dem > 0.7:
        grow = min(60, round(100 * (dem / 0.55 - 1)))
        ch.append({"id": "size", "title": f"A board about {grow}% larger", "detail": f"the tracks need {round(100 * dem)}% of the "
                   "free area on every signal layer; a router finishes below about 55%. Larger along the crowded side.",
                   "cost": "board", "stage": "board", "do": {"tool": "copper", "args": {"op": "outline"}}, "auto": False, "ask": True})
    # three tries that did not route it: no more retries; the user decides
    last = [a["open"] for a in tries[-TRIES:]]
    stuck = sorted(n for n, k in (st.get("net_fails") or {}).items() if k >= TRIES and n in out["open_nets"])
    if len(tries) >= TRIES and (len(last) < 2 or min(last) >= last[0] * 0.8):
        out["stop"] = True
        ch[:] = [c for c in ch if c["id"] not in ("open", "time")]
        out["lines"].append(f"{len(tries)} tries have not routed it ({', '.join(str(n) for n in last)} nets open): "
                            "what is left needs a change to the design, not another try.")
    elif stuck:
        out["stop"] = True
        ch[:] = [c for c in ch if c["id"] not in ("open", "time")]
        out["lines"].append(f"{', '.join(stuck[:6])} failed {TRIES} times or more: routing {'them' if len(stuck) > 1 else 'it'} "
                            "again will not help; the design must change where they fail.")
    order = {"free": 0, "time": 1, "board": 2, "fab": 3}
    rank = {"pins": 0, "walled": 1, "room": 2, "time": 3, "open": 4, "layers": 5, "size": 6, "hdi": 7}
    ch.sort(key=lambda c: (order[c["cost"]], rank.get(c["id"].split(":")[0], 9)))
    out["lines"].insert(0, f"{len(open_nets)} of {total} nets open" + (f" after {len(tries)} tr{'ies' if len(tries) != 1 else 'y'}"
                                                                        if tries else ""))
    return out


def text(r):
    """The changes as lines for Claude: cheapest first, which to make yourself and which to ask about."""
    if not r.get("open"):
        return "Every net is routed."
    lines = ["Design changes that would get it routed (cheapest first):"]
    for c in r["changes"]:
        how = "ask the user first" if c["ask"] else "make it yourself" if c["cost"] in ("free", "time") else ""
        lines.append(f"- {c['title']}: {c['detail']}" + (f" [{how}]" if how else ""))
        for m in (c.get("moves") or [])[:8]:
            lines.append(f"    {m}")
    if r.get("stop"):
        lines.append("Stop retrying: " + r["lines"][-1] + " Tell the user what is open and the changes above, and let them choose.")
    return "\n".join(lines)
