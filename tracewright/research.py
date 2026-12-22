"""Look-ups by helpers on a cheaper model, several at once: part numbers and alternatives, stock and prices, values and
pinouts from data sheets, application notes. The designer asks its questions in one call and goes on with the answers;
the pages the helpers read never enter its own conversation.

Each answer is kept in the project (.tracewright/research.json), so the same question is not paid for twice.
A helper can search and read; it has no tool that changes the design."""
import asyncio, json, os, re, time

from . import models

AT_ONCE = 4
MAX_QUESTIONS = 8
MAX_TURNS = 24
KEEP_DAYS = 21                           # stock and prices move: older answers are asked again
LIMIT_S = 420

SYSTEM = """You look things up for an electronics design, so that the designer does not spend its own time on it: part
numbers and alternatives, stock and prices at JLC and LCSC (the parts tool), values, limits and pinouts from data
sheets, application notes.

Answer the one question you are given, in a few lines the designer can use directly: each fact with its number and
unit, and where it comes from (the data sheet with its page, the LCSC or JLC page, a web address). For a part, give its
exact part number, package and LCSC code. When a source says something the designer should know that they did not ask
about (not recommended for new designs, a different pinout in this package), add it in one line.

If you cannot find something, say so and say where you looked. Never fill a gap with a guess or with what you remember:
a wrong pin or limit ends up in copper."""


def _path(project):
    return os.path.join(project.state_dir(), "research.json")


def load(project):
    try:
        with open(_path(project), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def _key(q):
    return re.sub(r"\W+", " ", q.lower()).strip()


def known(project, question):
    k = _key(question)
    for r in reversed(load(project)):
        if _key(r["q"]) == k and time.time() - r.get("t", 0) < KEEP_DAYS * 86400:
            return r
    return None


def keep(project, rows):
    old = [r for r in load(project) if _key(r["q"]) not in {_key(x["q"]) for x in rows}]
    path = _path(project)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump((old + rows)[-300:], f, indent=1, ensure_ascii=False)
    os.replace(path + ".tmp", path)


async def _one(app, rt, question, server):
    from claude_agent_sdk import query, ClaudeAgentOptions, AssistantMessage, ResultMessage, TextBlock
    s = app.settings
    env = {"CLAUDE_AGENT_SDK_CLIENT_APP": "tracewright/research", "ENABLE_TOOL_SEARCH": "false"}
    key = (s.get("anthropic_api_key") or "").strip()
    if key:
        env["ANTHROPIC_API_KEY"] = key
    builtin = ["Read", "Grep", "Glob"] + (["WebSearch", "WebFetch"] if s.get("allow_web") else [])
    opts = ClaudeAgentOptions(cwd=rt.p.root, model=models.resolve(s.get("lookup_model")) or models.SONNET, system_prompt=SYSTEM,
                              tools=builtin, allowed_tools=builtin + ["mcp__tw__parts"], mcp_servers={"tw": server},
                              max_turns=MAX_TURNS, strict_mcp_config=True, setting_sources=[], env=env, effort="low", max_buffer_size=64 * 1024 * 1024)
    said, cost, err = "", 0.0, None
    async for m in query(prompt=question, options=opts):
        if isinstance(m, AssistantMessage) and not m.parent_tool_use_id:
            t = "".join(b.text for b in m.content if isinstance(b, TextBlock)).strip()
            said = t or said                               # the last thing it says is the answer
        elif isinstance(m, ResultMessage):
            cost = m.total_cost_usd or 0.0
            if m.is_error:
                err = m.result or m.subtype
    if not said:
        raise RuntimeError(err or "no answer")
    return said, cost


async def ask(app, rt, questions):
    """[{"q", "a", "cached"?, "error"?, "cost", "s"}] in the order asked."""
    from . import agent_tools
    gate = asyncio.Semaphore(AT_ONCE)
    done = [0]
    todo = [q.strip() for q in questions if str(q).strip()][:MAX_QUESTIONS]
    rt.hub.emit("research", state="running", done=0, total=len(todo), questions=todo)

    async def one(q):
        t0 = time.time()
        r = await asyncio.to_thread(known, rt.p, q)
        if r:
            out = {**r, "cached": True, "cost": 0.0}
        else:
            async with gate:
                try:
                    a, cost = await asyncio.wait_for(_one(app, rt, q, agent_tools.subset(rt, app, ("parts",))), LIMIT_S)
                    out = {"q": q, "a": a, "cost": round(cost, 4), "t": time.time(), "s": round(time.time() - t0, 1)}
                except asyncio.TimeoutError:
                    out = {"q": q, "a": "", "error": f"no answer in {LIMIT_S // 60} min", "cost": 0.0}
                except Exception as e:
                    app.log(f"look-up: {type(e).__name__}: {e}")
                    out = {"q": q, "a": "", "error": f"{type(e).__name__}: {e}"[:300], "cost": 0.0}
        done[0] += 1
        rt.hub.emit("research", state="running", done=done[0], total=len(todo), questions=todo)
        return out
    rows = await asyncio.gather(*(one(q) for q in todo))
    fresh = [r for r in rows if not r.get("cached") and not r.get("error")]
    if fresh:
        await asyncio.to_thread(keep, rt.p, fresh)
    rt.hub.emit("research", state="done", done=len(todo), total=len(todo), cost=round(sum(r["cost"] for r in rows), 4))
    return list(rows)
