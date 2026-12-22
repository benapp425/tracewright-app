"""A second opinion on a run: a separate Claude, with no tools and only what the run left behind -- what the user
asked, what the designer said it did, what changed, what waits for the user's OK, and what the checks say -- reads it
as a reviewer would, and says what looks wrong or risky, or that it looks right. Its concerns go in the run's card
for the user to send on to the designer, or not. Off unless the user turns it on (Settings): it uses the plan too.

    await reviewer.review(settings, context)  ->  {"verdict": "fine" | "concerns", "concerns": [{what, why, where}],
                                                   "cost", "model"}

And the design review, before a release: a Claude that has not seen the designer's reasoning opens the schematic, the
board and the data sheets, and looks for what is wrong. It can read and measure but has no tool that changes the design.
Its findings are kept in .tracewright/design-review.json, each open until the designer fixes it or says why not.

    await reviewer.design_review(app, rt)     ->  the record load(project) returns from then on
"""
import json, os, re

from . import models

SYSTEM = """You review the work of an electronics design assistant on a KiCad project, as a careful senior engineer
would, from a short account of one run: what the user asked, what the assistant said it did, what changed in the
files, what is waiting for the user's approval, and what the design checks report now. You cannot open the files.

Say what looks wrong or risky in what was done: a change that does not do what was asked, one that breaks something
the checks or the account point to, a part or value that looks unsuitable, an approval the user should look at hard,
work claimed but not shown in the changes. Not style, not things that are fine, not guesses with nothing behind them.

Answer with JSON only, no prose around it:
{"verdict": "fine" | "concerns", "concerns": [{"what": "one line", "why": "one line: what points to it", "where": "a ref, a net, a sheet or a file"}]}
At most 4 concerns, the most important first; "fine" with an empty list when nothing stands out."""


def context(project, request, answer, changes, approvals=()):
    """The account of one run the reviewer reads (plain text, a few thousand characters at most)."""
    lines = ["What the user asked:", (request or "(a run the assistant carried on by itself)").strip()[:1500], "",
             "What the assistant said at the end:", (answer or "(nothing)").strip()[:2500], "", "What changed:"]
    ch = changes or {}
    b = ch.get("board") or {}
    if b and not b.get("error"):
        bits = [f"{k} {', '.join(b[k][:12])}" for k in ("added", "removed", "moved") if b.get(k)]
        if b.get("tracks"):
            bits.append(f"{b['tracks']:+d} track segments")
        if b.get("vias"):
            bits.append(f"{b['vias']:+d} vias")
        if b.get("routed"):
            bits.append("routed " + ", ".join(n.rsplit("/", 1)[-1] for n in b["routed"][:12]))
        if b.get("outline"):
            bits.append("the outline changed")
        lines.append("- board: " + ("; ".join(bits) or "edited"))
    s = ch.get("schematic") or {}
    if s and not s.get("error"):
        bits = [f"{k} {', '.join(s[k][:12])}" for k in ("added", "removed") if s.get(k)]
        bits += [f"{r} {a} -> {z}" for r, a, z in (s.get("values") or [])[:12]]
        lines.append("- schematic: " + ("; ".join(bits) or "edited"))
    if ch.get("docs"):
        lines.append("- documents: " + ", ".join(ch["docs"][:10]))
    if ch.get("other"):
        lines.append("- other files: " + ", ".join(ch["other"][:10]))
    if approvals:
        lines += ["", "Waiting for the user's approval:"] + [f"- {a['title']}" for a in approvals][:8]
    res = _checks(project)
    if res:
        lines += ["", res]
    return "\n".join(lines)[:9000]


def _checks(project):
    try:
        with open(os.path.join(project.tw.build, "checks.json")) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return ""
    out, n = [], {"error": 0, "warning": 0}
    for c in d.get("checks") or []:
        for f in c.get("findings") or []:
            sev = f.get("severity")
            if sev in n:
                n[sev] += 1
                if len(out) < 12:
                    out.append(f"- {sev}: {c.get('id')}: {str(f.get('message', ''))[:200]}")
    head = f"The design checks (last run {d.get('generated', '?')}): {n['error']} errors, {n['warning']} warnings"
    return head + (":\n" + "\n".join(out) if out else ".")


def parse(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("no JSON in the answer")
    d = json.loads(m.group(0))
    concerns = [{k: str(c.get(k) or "").strip()[:300] for k in ("what", "why", "where")}
                for c in d.get("concerns") or [] if isinstance(c, dict) and str(c.get("what") or "").strip()][:4]
    return {"verdict": "concerns" if concerns else "fine", "concerns": concerns}


async def review(settings, text):
    from claude_agent_sdk import query, ClaudeAgentOptions, AssistantMessage, ResultMessage, TextBlock
    which = settings.get("second_opinion") or "off"
    model = models.resolve(which)
    env = {"CLAUDE_AGENT_SDK_CLIENT_APP": "tracewright/reviewer"}
    key = (settings.get("anthropic_api_key") or "").strip()
    if key:
        env["ANTHROPIC_API_KEY"] = key
    opts = ClaudeAgentOptions(model=model, system_prompt=SYSTEM, tools=[], max_turns=1, strict_mcp_config=True, setting_sources=[], env=env)
    out, cost, err = "", None, None
    async for m in query(prompt=text, options=opts):
        if isinstance(m, AssistantMessage):
            out += "".join(b.text for b in m.content if isinstance(b, TextBlock))
        elif isinstance(m, ResultMessage):
            cost = m.total_cost_usd
            if m.is_error:
                err = m.result or m.subtype
    if not out.strip():
        raise RuntimeError(err or "no answer")
    d = parse(out)
    d.update(cost=round(cost or 0.0, 4), model=which)
    return d


# ---------------------------------------------------------------------- the design review
READ_TOOLS = ("design", "board", "find", "render", "notes", "parts")
REVIEW_TURNS = 80
REVIEW_LIMIT_S = 1500
SEVERITIES = ("error", "warning", "question")

DESIGN_SYSTEM = """You are the independent reviewer of a printed circuit board that is about to be ordered. Another engineer
designed it. You have not seen their reasoning, and that is the point: a mistake they convinced themselves of is one you
can still see. Once the boards are made, a wrong pin costs weeks.

Start with `design` for the whole netlist, then go circuit by circuit. The app's own rule checks (ERC, DRC, clearances,
stock) have been run, so spend your time on what needs a person with the data sheet open:

- Every IC and module: each pin's net against the data sheet's pin table, in the package that is fitted. Supplies and
  grounds on every supply pin, enables and resets at a defined level, boot straps, unused inputs.
- Values: feedback dividers, current limits, crystal load capacitors, pull-ups, filters, gate resistors, LED currents.
  Work out the number and compare it.
- Limits: the highest voltage and current each part sees against its ratings, a regulator's headroom and heat, logic
  levels between parts on different supplies.
- Connectors: pin 1 and the pin order against what plugs in, and cables that swap pairs.
- What the requirements (docs/requirements.md) ask for that the design does not do.
- Layout, where it decides whether the circuit works: regulator loops, crystals, antennas, sense lines, thermal pads.

Data sheets are in docs/datasheets (the `parts` tool saves one that is missing). docs/decisions.md says what was chosen on
purpose; a stated reason does not make a wrong value right.

Report only what you can show. Before you report something, try to prove yourself wrong: open the page, do the sum, look
at the net again. No style, no general advice, nothing you only suspect without saying that it is a question. A design with
nothing wrong is a good answer.

End with JSON only, in this form:
{"summary": "two or three sentences: what you checked and how it stands",
 "checked": ["U1 pin table", "buck feedback", ...],
 "findings": [{"severity": "error" | "warning" | "question", "title": "one line", "why": "what shows it, with the numbers",
               "where": "a part, pin or net", "source": "data sheet and page, if there is one", "fix": "one line"}]}
error: the board would not work, or a part would be damaged. warning: it may fail or misbehave. question: only the user or
the designer can settle it. At most 12, the most important first."""


def _file(project):
    return os.path.join(project.state_dir(), "design-review.json")


def load(project):
    """The last design review: {"findings", "summary", "checked", "at", "model", "cost", "stale"}, or findings None when
    there was none. stale: the design changed after it."""
    try:
        with open(_file(project), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {"findings": None}
    from . import signoff
    d["stale"] = d.get("hash") != signoff.design_hash(project)
    return d


def _save(project, d):
    d = {k: v for k, v in d.items() if k != "stale"}
    with open(_file(project) + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1, ensure_ascii=False)
    os.replace(_file(project) + ".tmp", _file(project))


def answer(project, fid, how, text):
    d = load(project)
    f = next((x for x in d.get("findings") or [] if x["id"] == fid), None)
    if f is None:
        raise ValueError(f"no finding {fid}: " + (", ".join(x["id"] for x in d.get("findings") or []) or "there is no review yet"))
    if how not in ("fixed", "declined"):
        raise ValueError("how: fixed or declined")
    if len(text.strip()) < 8:
        raise ValueError("text: what you changed, or why it is right as it is")
    f["state"], f["answer"] = how, text.strip()[:800]
    _save(project, d)
    return f


def as_text(d):
    if d.get("findings") is None:
        return "No design review yet."
    L = [d.get("summary") or ""]
    if d.get("stale"):
        L.append("The design has changed since this review.")
    for f in d["findings"]:
        L.append(f"{f['id']} [{f['state']}] {f['severity']}: {f['title']}" + (f" ({f['where']})" if f.get("where") else "") +
                 f"\n   {f.get('why', '')}" + (f"\n   source: {f['source']}" if f.get("source") else "") +
                 (f"\n   suggested: {f['fix']}" if f.get("fix") else "") + (f"\n   answer: {f['answer']}" if f.get("answer") else ""))
    if not d["findings"]:
        L.append("Nothing found.")
    return "\n".join(x for x in L if x)


def parse_design(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("the reviewer gave no findings in the form asked for")
    d = json.loads(m.group(0))
    out = []
    for f in d.get("findings") or []:
        if isinstance(f, dict) and str(f.get("title") or "").strip():
            sev = f.get("severity") if f.get("severity") in SEVERITIES else "warning"
            out.append({"id": f"d{len(out) + 1}", "severity": sev, "state": "open",
                        **{k: str(f.get(k) or "").strip()[:900] for k in ("title", "why", "where", "source", "fix")}})
    return {"summary": str(d.get("summary") or "").strip()[:1200], "checked": [str(x)[:120] for x in d.get("checked") or []][:60],
            "findings": out[:12]}


async def design_review(app, rt, focus=""):
    """Run the review and keep it. The reviewer's steps go to the app as they happen ("design.review")."""
    import asyncio, time
    from claude_agent_sdk import query, ClaudeAgentOptions, AssistantMessage, ResultMessage, TextBlock, ToolUseBlock
    from . import agent_tools, signoff
    s, p, hub = app.settings, rt.p, rt.hub
    h = await asyncio.to_thread(signoff.design_hash, p)
    env = {"CLAUDE_AGENT_SDK_CLIENT_APP": "tracewright/design-review", "ENABLE_TOOL_SEARCH": "false"}
    key = (s.get("anthropic_api_key") or "").strip()
    if key:
        env["ANTHROPIC_API_KEY"] = key
    builtin = ["Read", "Grep", "Glob"] + (["WebSearch", "WebFetch"] if s.get("allow_web") else [])
    opts = ClaudeAgentOptions(cwd=p.root, model=models.resolve(s.get("model")), system_prompt=DESIGN_SYSTEM, tools=builtin,
                              allowed_tools=builtin + [f"mcp__tw__{n}" for n in READ_TOOLS],
                              mcp_servers={"tw": agent_tools.subset(rt, app, READ_TOOLS)}, max_turns=REVIEW_TURNS,
                              strict_mcp_config=True, setting_sources=[], env=env, effort="high", max_buffer_size=64 * 1024 * 1024)
    ask = f"Review the board in {p.root}." + (f" Look especially hard at: {focus}" if focus.strip() else "")
    hub.emit("design.review", state="running", steps=0)
    said, cost, err, steps, t0 = "", 0.0, None, 0, time.time()

    async def go():
        nonlocal said, cost, err, steps
        async for m in query(prompt=ask, options=opts):
            if isinstance(m, AssistantMessage) and not m.parent_tool_use_id:
                for b in m.content:
                    if isinstance(b, TextBlock) and b.text.strip():
                        said = b.text
                    elif isinstance(b, ToolUseBlock):
                        steps += 1
                        hub.emit("design.review", state="running", steps=steps, tool=b.name.replace("mcp__tw__", ""),
                                 input={k: str(v)[:120] for k, v in list((b.input or {}).items())[:3]})
            elif isinstance(m, ResultMessage):
                cost = m.total_cost_usd or 0.0
                if m.is_error:
                    err = m.result or m.subtype
    try:
        await asyncio.wait_for(go(), REVIEW_LIMIT_S)
        d = parse_design(said) if said else None
        if d is None:
            raise RuntimeError(err or "no answer")
    except asyncio.TimeoutError:
        hub.emit("design.review", state="failed", error="The review took too long and was stopped.")
        raise RuntimeError(f"the review did not finish in {REVIEW_LIMIT_S // 60} min")
    except Exception as e:
        hub.emit("design.review", state="failed", error=str(e)[:200])
        raise
    d.update(at=time.strftime("%Y-%m-%dT%H:%M:%S"), hash=h, cost=round(cost, 4), steps=steps, seconds=round(time.time() - t0),
             model=models.resolve(s.get("model")) or "default", focus=focus.strip()[:300])
    await asyncio.to_thread(_save, p, d)
    hub.emit("design.review", state="done", **load(p))
    return d
