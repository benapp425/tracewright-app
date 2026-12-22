"""Data sheet cards: what a designer needs from a part's data sheet on one card -- what it is, its limits, what it needs
round it, what catches people out -- each line with the page it comes from.

A card is read from the PDF by Claude (the app's Claude while it designs, or a helper started from the part's card in
the app), then checked here: every number is looked for in the text of the page it cites, and one that is not there is
marked, so a slip shows. Cards are kept with the project (docs/datasheets/<part>.card.json) and, by exact part number,
for other projects on this computer.

    save(project, card, mpn, lcsc)      -> (the card as kept, [lines whose number is not on the page cited])
    find(project, mpn, lcsc)            -> the card, or None
    make(app, rt, ref)                  a helper reads the saved PDF and saves the card
"""
import json, os, re, time

from . import config, models

KINDS = ("absolute", "operating", "typical")
SYSTEM = """You read one electronic part's data sheet and write its card for a circuit designer. Open the PDF you are given, a few
pages at a time: the first page, the pin table, the absolute maximum and recommended operating conditions, the
electrical characteristics, the application section, the layout section.

Reply with JSON only, no other text:
{"what": "one line: what the part is, with its key figure",
 "limits": [{"name", "min", "typ", "max", "unit", "kind": "absolute" | "operating" | "typical", "page"}],
 "needs": [{"text", "page"}], "traps": [{"text", "page"}], "circuit_page": n, "layout_page": n}

limits: the 6 to 12 figures a designer checks a circuit against (supply range, output current, dropout, logic levels,
quiescent current, thermal resistance, temperature), numbers only in min, typ and max, null where the data sheet gives
none. needs: what the part must have round it to work (capacitors with their value and type, pull-ups, a sequence, a
layout rule), 3 to 8 short lines. traps: what catches people out (a pin that must not float, a package with another
pinout, a mode at power-up), 0 to 5 lines. page: the page of the PDF file, counted from 1, not the number printed on
it. Copy each number as the page has it, in its unit. Leave out what you did not read."""


def _global(mpn):
    from tw import datasheets
    k = datasheets.key_for(mpn=mpn)
    return os.path.join(str(config.data_dir()), "cards", k.upper() + ".json") if k else None


def _num(v):
    if v in (None, "", "-", "\u2014"):
        return None
    try:
        return float(str(v).replace(",", "").replace("\u2212", "-").lstrip("\u00b1+"))
    except ValueError:
        return None


def clean(card):
    line = lambda v, n: re.sub(r"\s+", " ", str(v or "")).strip()[:n]

    def page(v):
        try:
            return max(1, int(v)) if v not in (None, "") else None
        except (TypeError, ValueError):
            return None
    out = {"what": line(card.get("what"), 200), "limits": [], "needs": [], "traps": [], "circuit_page": page(card.get("circuit_page")),
           "layout_page": page(card.get("layout_page"))}
    for r in (card.get("limits") or [])[:16]:
        if not isinstance(r, dict) or not line(r.get("name"), 80):
            continue
        v = {k: _num(r.get(k)) for k in ("min", "typ", "max")}
        if all(x is None for x in v.values()):
            continue
        out["limits"].append({"name": line(r["name"], 80), **v, "unit": line(r.get("unit"), 12), "page": page(r.get("page")),
                              "kind": r.get("kind") if r.get("kind") in KINDS else "operating"})
    for k, n in (("needs", 10), ("traps", 6)):
        for r in (card.get(k) or [])[:n]:
            t = line(r.get("text") if isinstance(r, dict) else r, 260)
            if t:
                out[k].append({"text": t, "page": page(r.get("page")) if isinstance(r, dict) else None})
    if not out["what"] or not (out["limits"] or out["needs"]):
        raise ValueError("a card needs what (one line on the part) and limits or needs, each with its page")
    return out


def _pages(pdf):
    """The text of each page, lazily: page number -> text."""
    from pypdf import PdfReader
    rd = PdfReader(pdf)
    seen = {}

    def text(n):
        if n not in seen:
            try:
                raw = (rd.pages[n - 1].extract_text() or "").replace("\u2212", "-").replace("\u2013", "-") if 1 <= n <= len(rd.pages) else None
                # as written, then without its spaces: a table's "1.1 1.3" is two numbers, a loose font's "5 . 5" is one
                seen[n] = None if raw is None else re.sub(r"\s+", " ", raw) + "\n" + re.sub(r"\s+", "", raw)
            except Exception:
                seen[n] = ""
        return seen[n]
    return text, len(rd.pages)


def _on_page(text, v):
    """Is the number v written there: 5.5, 5.50, .5, 1,000?"""
    s = f"{abs(v):.6f}".rstrip("0").rstrip(".")
    forms = {s, s.lstrip("0") if s.startswith("0.") else s}
    if v == int(v):
        forms |= {f"{int(abs(v)):,}", f"{int(abs(v))}.0"}
    return any(re.search(r"(?<![\d.])" + re.escape(f) + (r"0*" if "." in f else "") + r"(?!\d|\.\d)", text) for f in forms)


def check(card, pdf):
    """Mark each limit seen: True, False (its page has text, and a number is not in it), None (a page of pictures, no page
    given). Returns the lines to look at again."""
    try:
        text, n = _pages(pdf)
    except Exception:
        return []
    odd = []
    for r in card["limits"]:
        r["seen"] = None
        t = text(r["page"]) if r["page"] else None
        if t is None and r["page"]:
            odd.append(f"{r['name']}: there is no page {r['page']} (the file has {n})")
            r["seen"] = False
        elif t and len(t) > 400:
            there = lambda v: any(_on_page(t, v * k) for k in (1, 1e3, 1e-3, 1e6))        # 0.8 A, written 800 mA
            miss = [f"{r[k]:g}" for k in ("min", "typ", "max") if r[k] is not None and not there(r[k])]
            r["seen"] = not miss
            if miss:
                odd.append(f"{r['name']}: {', '.join(miss)} {r['unit']} is not in the text of page {r['page']}")
    for k in ("circuit_page", "layout_page"):
        if card[k] and card[k] > n:
            card[k] = None
    return odd


def save(project, card, mpn="", lcsc="", made_by="claude"):
    from tw import datasheets
    k = datasheets.key_for(mpn=mpn, lcsc=lcsc)
    if not k:
        raise ValueError("mpn or an LCSC code names the card")
    c = clean(card)
    pdf = datasheets.pdf_for(project.tw, mpn, lcsc, "")
    odd = check(c, os.path.join(project.root, pdf)) if pdf else []
    c |= {"mpn": mpn, "lcsc": (lcsc or "").upper(), "pdf": pdf, "made": time.strftime("%Y-%m-%dT%H:%M:%S"), "by": made_by}
    os.makedirs(datasheets.folder(project.tw), exist_ok=True)
    f = os.path.join(datasheets.folder(project.tw), k + ".card.json")
    with open(f + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(c, fh, indent=1, ensure_ascii=False)
    os.replace(f + ".tmp", f)
    g = _global(mpn) if mpn and not odd else None                       # only a card whose numbers all check out goes round
    if g:
        try:
            os.makedirs(os.path.dirname(g), exist_ok=True)
            with open(g, "w", encoding="utf-8") as fh:
                json.dump({**c, "pdf": None}, fh, indent=1, ensure_ascii=False)
        except OSError:
            pass
    return c, odd


def find(project, mpn="", lcsc="", value=""):
    from tw import datasheets
    for k in dict.fromkeys(x for x in (datasheets.key_for(mpn=mpn), datasheets.key_for(lcsc=lcsc), datasheets.key_for(value=value)) if x):
        try:
            with open(os.path.join(datasheets.folder(project.tw), k + ".card.json"), encoding="utf-8") as f:
                c = json.load(f)
        except (OSError, ValueError):
            continue
        c["pdf"] = datasheets.pdf_for(project.tw, mpn, lcsc, value) or c.get("pdf")
        return c
    g = _global(mpn) if mpn else None
    try:
        with open(g or "", encoding="utf-8") as f:
            return {**json.load(f), "pdf": datasheets.pdf_for(project.tw, mpn, lcsc, value), "from": "another project"}
    except (OSError, ValueError):
        return None


def as_text(c):
    rng = lambda r: ", ".join(f"{k} {r[k]:g}" for k in ("min", "typ", "max") if r[k] is not None) + f" {r['unit']}"
    p = lambda r: f" (p. {r['page']}{', not found there' if r.get('seen') is False else ''})" if r.get("page") else ""
    L = [f"{c.get('mpn') or c.get('lcsc')}: {c['what']}"]
    L += [f"- {r['name']} [{r['kind']}]: {rng(r)}{p(r)}" for r in c["limits"]]
    L += ["Needs:"] + [f"- {r['text']}{p(r)}" for r in c["needs"]] if c["needs"] else []
    L += ["Watch for:"] + [f"- {r['text']}{p(r)}" for r in c["traps"]] if c["traps"] else []
    L += [f"{n}: page {c[k]}" for n, k in (("Typical circuit", "circuit_page"), ("Layout", "layout_page")) if c.get(k)]
    return "\n".join(L)


def one_page(pdf, n):
    """Page n of a PDF as a PDF of its own (bytes): what a card's page links open, whatever the viewer."""
    import io
    from pypdf import PdfReader, PdfWriter
    rd = PdfReader(pdf)
    if not 1 <= n <= len(rd.pages):
        raise ValueError(f"the file has {len(rd.pages)} pages")
    w = PdfWriter()
    w.add_page(rd.pages[n - 1])
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


LIMIT_S = 480


async def make(app, rt, info):
    """A helper reads the part's saved PDF and the card is kept. info: partinfo.part_info's. Returns (card, odd)."""
    import asyncio
    from claude_agent_sdk import query, ClaudeAgentOptions, AssistantMessage, ResultMessage, TextBlock
    pdf = info.get("datasheet_saved")
    if not pdf:
        raise ValueError("save its data sheet first")
    s = app.settings
    env = {"CLAUDE_AGENT_SDK_CLIENT_APP": "tracewright/datacard", "ENABLE_TOOL_SEARCH": "false"}
    key = (s.get("anthropic_api_key") or "").strip()
    if key:
        env["ANTHROPIC_API_KEY"] = key
    opts = ClaudeAgentOptions(cwd=rt.p.root, model=models.resolve(s.get("lookup_model")) or models.SONNET, system_prompt=SYSTEM, tools=["Read"],
                              allowed_tools=["Read"], max_turns=24, strict_mcp_config=True, setting_sources=[], env=env, effort="low",
                              max_buffer_size=64 * 1024 * 1024)
    said, err = "", None

    async def go():
        nonlocal said, err
        async for m in query(prompt=f"The part: {info.get('mpn') or info.get('value')} {info.get('manufacturer') or ''}, package {info.get('footprint', '').split(':')[-1]}. "
                                    f"Its data sheet: {pdf}", options=opts):
            if isinstance(m, AssistantMessage) and not m.parent_tool_use_id:
                said = "".join(b.text for b in m.content if isinstance(b, TextBlock)).strip() or said
            elif isinstance(m, ResultMessage):
                rt.helper_cost = getattr(rt, "helper_cost", 0.0) + (m.total_cost_usd or 0.0)
                if m.is_error:
                    err = m.result or m.subtype
    await asyncio.wait_for(go(), LIMIT_S)
    m = re.search(r"\{.*\}", said, re.S)
    if not m:
        raise RuntimeError(err or "the data sheet gave no card")
    return await asyncio.to_thread(save, rt.p, json.loads(m.group(0)), info.get("mpn") or "", info.get("lcsc") or "", "helper")
