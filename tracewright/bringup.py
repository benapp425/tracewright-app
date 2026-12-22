"""Bring-up at the bench: docs/bring-up.md (the plan Claude writes) as steps you work through with the board in front
of you, one at a time. A step says what to do and what to measure: where the plan names a value ("V3V3 = 3.30 V ± 2 %",
"current < 150 mA", "> 1 kΩ", "≈ 4.5 V") the reading you type is kept and judged against it. Results are kept per
board (the serial you give each one) in .tracewright/bringup.json, never in the plan itself.

Claude writes the plan with the bringup tool: write() keeps it as docs/bring-up.json (each step's readings with their
net, where to put the probe, and the limits) and as docs/bring-up.md to read and print. A plan written by hand, or
edited since, is read from the .md. When a reading is out of range, Claude adds the measurements that find the fault
(diagnose()): they show after that step, for that board only."""
import os, re, json, time, hashlib

UNITS = {"V": "V", "mV": "V", "A": "A", "mA": "A", "µA": "A", "uA": "A", "Ω": "Ω", "kΩ": "Ω", "MΩ": "Ω", "ohm": "Ω",
         "°C": "°C", "Hz": "Hz", "kHz": "Hz", "MHz": "Hz", "W": "W", "mW": "W", "ms": "s", "s": "s", "%": "%"}
SCALE = {"mV": 1e-3, "mA": 1e-3, "µA": 1e-6, "uA": 1e-6, "kΩ": 1e3, "MΩ": 1e6, "kHz": 1e3, "MHz": 1e6, "mW": 1e-3, "ms": 1e-3}
# what a typed reading may carry: a unit (148 mA), a bare prefix in the step's unit (4.7k), or nothing (the
# unit the plan wrote). web/js/bringup.js reads them the same way.
PREFIX = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "k": 1e3, "M": 1e6, "G": 1e9}
BASES = ("V", "A", "Ω", "Hz", "W", "s", "F", "H", "°C", "%", "dB", "dBm", "ppm", "rpm", "lx", "Pa", "bar")
SAID = {"c": "°C", "degc": "°C", "deg c": "°C", "celsius": "°C", "percent": "%", "dbm": "dBm", "db": "dB", "lux": "lx"}      # as people type them
NUM = r"(\d+(?:\.\d+)?)\s*(mV|V|mA|µA|uA|A|kΩ|MΩ|Ω|°C|kHz|MHz|Hz|mW|W|ms|s)"
EXPECT = [
    ("range", re.compile(r"=\s*" + NUM + r"\s*(?:±|\+/?-)\s*(\d+(?:\.\d+)?)\s*(%|mV|V|mA|A)?")),
    ("max", re.compile(r"<\s*" + NUM)),
    ("min", re.compile(r">\s*" + NUM)),
    ("approx", re.compile(r"(?:≈|~|\babout\s)\s*" + NUM)),
    ("equal", re.compile(r"(?<![<>≈±])=\s*" + NUM + r"(?!\s*(?:±|\+/?-))")),
]


def _si(v, unit):
    return float(v) * SCALE.get(unit, 1.0)


def expectations(text):
    """What a step expects to read: [{kind: range|max|min|approx|equal, lo, hi, unit, label}]"""
    out, seen = [], set()
    for kind, rx in EXPECT:
        for m in rx.finditer(text):
            if m.start() in seen:
                continue
            seen.add(m.start())
            unit = m.group(2)
            base = UNITS.get(unit, unit)
            v = _si(m.group(1), unit)
            if kind == "range":
                tol = float(m.group(3))
                tu = m.group(4) or "%"
                d = v * tol / 100 if tu == "%" else _si(tol, tu)
                lo, hi = v - d, v + d
            elif kind == "max":
                lo, hi = None, v
            elif kind == "min":
                lo, hi = v, None
            elif kind == "approx":
                lo, hi = v * 0.9, v * 1.1
            else:
                lo, hi = v * 0.97, v * 1.03
            out.append({"kind": kind, "lo": lo, "hi": hi, "unit": base, "shown": unit, "label": m.group(0).strip(), "at": m.start()})
    out.sort(key=lambda e: e["at"])
    return out[:4]


def parse(md):
    """[{title, items: [{key, text, expects}]}] from the plan's '## ' sections and its steps: '- [ ]' items,
    or top-level numbered ones ('1. ...'); a step's indented continuation lines belong to it. The first
    section collects steps before any heading."""
    sections, cur, item = [], None, None
    for line in md.splitlines():
        if line.startswith("## "):
            cur = {"title": line[3:].strip(), "items": []}
            sections.append(cur)
            item = None
            continue
        m = re.match(r"^\s*[-*]\s+\[([ xX])\]\s+(.*)$", line) or re.match(r"^ ?\d{1,3}[.)]()\s+(.*)$", line)
        if m:
            if cur is None:
                cur = {"title": "Steps", "items": []}
                sections.append(cur)
            item = {"text": m.group(2).strip(), "was": (m.group(1) or "").lower() == "x"}
            cur["items"].append(item)
            continue
        if item is not None and line.startswith((" ", "\t")) and line.strip():
            item["text"] += " " + line.strip()
        else:
            item = None
    for s in sections:
        for it in s["items"]:
            it["key"] = hashlib.sha1(re.sub(r"\s+", " ", it["text"]).encode()).hexdigest()[:12]
            it["expects"] = expectations(it["text"])
    return [s for s in sections if s["items"]]


def _unit(u):
    """'mV' -> ('V', 1e-3), 'Ω' -> ('Ω', 1), a bare prefix 'k' -> (None, 1e3); None when it is not a unit."""
    u = re.sub(r"(?i)ohms?$", "Ω", u)
    u = SAID.get(u.lower(), u)
    m = re.fullmatch(r"(.*[VA])\s*(pp|p-p|pk|rms|dc|ac)", u, re.I)           # mVpp, Vrms: volts, said how
    if m:
        u = m.group(1)
    if u in BASES:
        return u, 1.0
    if len(u) > 1 and u[0] in PREFIX and u[1:] in BASES:
        return u[1:], PREFIX[u[0]]
    if u in PREFIX:
        return None, PREFIX[u]
    return None


def reading(text, unit, shown=None):
    """A typed reading in the step's base unit: "3.29 V", "148mA", "4.7k" (in the step's unit) or a bare
    "148" (in the unit the plan wrote, `shown`). None when it does not parse or is in another unit."""
    m = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*([a-zA-Zµ°Ω%-]*)\s*$", text or "")
    if not m:
        return None
    x, u = float(m.group(1)), m.group(2)
    if not u:
        return x * ((_unit(shown) or (None, 1.0))[1] if shown else 1.0)
    got = _unit(u)
    if got is None or (got[0] is not None and got[0] != unit):
        return None
    return x * got[1]


def judge(expects, text, i=0):
    """'pass' | 'fail' | None (no expectation, or a reading that does not parse), for the step's i-th reading."""
    if len(expects or []) <= i or not (text or "").strip():
        return None
    e = expects[i]
    v = reading(text, e["unit"], e.get("shown"))
    if v is None:
        return None
    ok = (e["lo"] is None or v >= e["lo"] - 1e-12) and (e["hi"] is None or v <= e["hi"] + 1e-12)
    return "pass" if ok else "fail"


def values(r):
    """A step's readings, as typed: [text for each value it asks for]."""
    v = r.get("values")
    return list(v) if isinstance(v, list) else [r["value"]] if r.get("value") else []


def verdict(step, r):
    """'fail' when a reading is out of range or the user said it did not work, 'pass' when done, else None."""
    if r.get("ok") is False or any(judge(step["expects"], v, i) == "fail" for i, v in enumerate(values(r))):
        return "fail"
    return "pass" if r.get("done") else None


# ---------------------------------------------------------------------- the plan, as Claude writes it
MD, JS = os.path.join("docs", "bring-up.md"), os.path.join("docs", "bring-up.json")


def _key(text):
    return hashlib.sha1(re.sub(r"\s+", " ", text).encode()).hexdigest()[:12]


def _limit(e):
    """One reading's limits from {net, at, min, max, unit, what}: in base units, with a label to read."""
    unit = str(e.get("unit") or "V").strip()
    got = _unit(unit)
    if got is None or got[0] is None:
        raise ValueError(f"unit {unit!r}: one of {', '.join(sorted(BASES, key=len))} (with a prefix: mV, mA, kΩ)")
    lo, hi = (None if e.get(k) is None else float(e[k]) for k in ("min", "max"))
    if lo is None and hi is None:
        raise ValueError("each reading needs min, max or both")
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    f = lambda v: f"{v:g}"
    label = f"{f(lo)} to {f(hi)} {unit}" if lo is not None and hi is not None else f"under {f(hi)} {unit}" if hi is not None else f"over {f(lo)} {unit}"
    return {"kind": "range" if lo is not None and hi is not None else "max" if hi is not None else "min",
            "lo": None if lo is None else lo * got[1], "hi": None if hi is None else hi * got[1], "unit": got[0], "shown": unit,
            "label": label, "what": str(e.get("what") or e.get("net") or "").strip()[:60], "net": str(e.get("net") or "").strip()[:80],
            "at": str(e.get("at") or "").strip()[:40]}


def clean_steps(steps):
    """The steps as given to write() or diagnose(): [{do, caution?, section?, readings: [{what, net, at, min, max, unit}]}]."""
    out = []
    for i, s in enumerate(steps or []):
        if not isinstance(s, dict) or not str(s.get("do") or "").strip():
            raise ValueError(f"step {i + 1}: do says what to do")
        try:
            ex = [_limit(e) for e in (s.get("readings") or [])[:6]]
        except ValueError as x:
            raise ValueError(f"step {i + 1}: {x}")
        do = re.sub(r"\s+", " ", str(s["do"])).strip()[:600]
        out.append({"text": do, "caution": re.sub(r"\s+", " ", str(s.get("caution") or "")).strip()[:240], "expects": ex,
                    "section": str(s.get("section") or "").strip()[:60], "key": _key(do + "|" + ";".join(e["net"] + e["label"] for e in ex))})
    if not out:
        raise ValueError("no steps")
    return out


def write(root, steps, intro=""):
    """Claude's plan, kept as data and written out to read. Returns the number of steps."""
    steps = clean_steps(steps)
    md, last = ["# Bring-up", ""] + ([intro.strip(), ""] if intro.strip() else []), None
    for s in steps:
        if (s["section"] or "Steps") != last:
            last = s["section"] or "Steps"
            md += [f"## {last}", ""]
        md.append(f"- [ ] {s['text']}")
        if s["caution"]:
            md.append(f"  Careful: {s['caution']}")
        for e in s["expects"]:
            md.append(f"  {e['what'] or 'Reading'}{' at ' + e['at'] if e['at'] else ''}: {e['label']}")
    text = "\n".join(md) + "\n"
    os.makedirs(os.path.join(root, "docs"), exist_ok=True)
    with open(os.path.join(root, MD), "w", encoding="utf-8") as f:
        f.write(text)
    with open(os.path.join(root, JS), "w", encoding="utf-8") as f:
        json.dump({"md": hashlib.sha1(text.encode()).hexdigest(), "steps": steps}, f, indent=1, ensure_ascii=False)
    return len(steps)


def plan(root):
    """The sections and steps in force: Claude's data while the .md is as it wrote it, else the .md read as text."""
    try:
        text = open(os.path.join(root, MD), encoding="utf-8").read()
    except OSError:
        return None
    try:
        d = json.load(open(os.path.join(root, JS), encoding="utf-8"))
        if d.get("md") == hashlib.sha1(text.encode()).hexdigest():
            out = []
            for s in d["steps"]:
                title = s.get("section") or "Steps"
                if not out or out[-1]["title"] != title:
                    out.append({"title": title, "items": []})
                out[-1]["items"].append(s)
            return out
    except (OSError, ValueError, KeyError):
        pass
    return parse(text)


# ---------------------------------------------------------------------- results
def _state_path(root):
    return os.path.join(root, ".tracewright", "bringup.json")


def load(root):
    try:
        with open(_state_path(root)) as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d.setdefault("boards", {"1": {}})
    d.setdefault("current", next(iter(d["boards"])))
    return d


def save(root, d):
    os.makedirs(os.path.dirname(_state_path(root)), exist_ok=True)
    tmp = _state_path(root) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, _state_path(root))


def _with_extra(sections, board):
    """The plan with a board's own fault-finding steps put after the step they are for."""
    extra = board.get("_extra") or {}
    if not extra:
        return sections
    out = []
    for s in sections:
        items = []
        for it in s["items"]:
            items.append(it)
            items += [dict(x, for_=it["key"]) for x in extra.get(it["key"]) or []]
        out.append({**s, "items": items})
    return out


def state(root):
    sections = plan(root)
    if sections is None:
        return {"exists": False}
    d = load(root)
    board = d["boards"].get(d["current"], {})
    sections = _with_extra(sections, board)
    steps = [it for s in sections for it in s["items"]]
    get = lambda it: board.get(it["key"]) or {}
    return {"exists": True, "path": MD, "sections": sections, "boards": sorted(d["boards"], key=lambda s: (len(s), s)),
            "current": d["current"], "results": {k: v for k, v in board.items() if not k.startswith("_")}, "total": len(steps),
            "done": sum(1 for it in steps if get(it).get("done")), "fails": sum(1 for it in steps if verdict(it, get(it)) == "fail"),
            "steps": bool(steps)}


def record(root, board, key, done=None, value=None, note=None, values_=None, ok=None):
    """One step's result: done, its readings (values_, in the order the step asks), ok (the user's word where there is
    nothing to measure: False is a fault), note."""
    d = load(root)
    b = d["boards"].setdefault(str(board), {})
    r = b.setdefault(key, {})
    if done is not None:
        r["done"] = bool(done)
    if value is not None:
        r["value"] = str(value)[:40]
        r.pop("values", None)
    if values_ is not None:
        r["values"] = [str(v if v is not None else "")[:40] for v in values_][:6]
        r["value"] = r["values"][0] if r["values"] else ""
    if ok is not None:
        r["ok"] = bool(ok)
    if note is not None:
        r["note"] = str(note)[:300]
    r["t"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    d["current"] = str(board)
    save(root, d)
    return r


def diagnose(root, board, key, steps):
    """The measurements that find a fault, after the step that failed, on that board only."""
    steps = clean_steps(steps)
    if not any(it["key"] == key for s in plan(root) or [] for it in s["items"]):
        raise ValueError(f"no step {key} in the plan")
    d = load(root)
    b = d["boards"].setdefault(str(board), {})
    have = b.setdefault("_extra", {}).setdefault(key, [])
    have += [s for s in steps if s["key"] not in {x["key"] for x in have}]
    save(root, d)
    return len(steps)


def as_text(root, board=None):
    """The plan and one board's results, for Claude."""
    st = state(root)
    if not st.get("exists"):
        return "no bring-up plan yet (action write)"
    d = load(root)
    board = str(board or d["current"])
    b = d["boards"].get(board) or {}
    L = [f"Board {board} (boards: {', '.join(st['boards'])})"]
    for s in _with_extra(plan(root), b):
        L.append(f"## {s['title']}")
        for it in s["items"]:
            r = b.get(it["key"]) or {}
            v = verdict(it, r)
            L.append(f"[{it['key']}] {'FAIL' if v == 'fail' else 'ok' if v == 'pass' else 'not done'}{' (fault finding)' if it.get('for_') else ''}: {it['text'][:220]}")
            got = values(r)
            for i, e in enumerate(it["expects"]):
                g = got[i] if i < len(got) and got[i] else None
                L.append(f"    {e.get('what') or e.get('net') or 'reading'}: expected {e['label']}, measured {g or 'nothing yet'}"
                         + (f" ({judge(it['expects'], g, i) or 'not a number'})" if g else ""))
            if r.get("note"):
                L.append(f"    note: {r['note']}")
    return "\n".join(L)


def faults(root):
    """What went wrong on any board, for the next revision: [{board, step, text, note, t}]."""
    d, sections = load(root), plan(root) or []
    out = []
    for serial, b in d["boards"].items():
        for s in sections:
            for it in s["items"]:
                r = b.get(it["key"]) or {}
                if verdict(it, r) != "fail":
                    continue
                got = values(r)
                bad = [f"{e.get('what') or e.get('net') or 'reading'} {got[i]}, expected {e['label']}" for i, e in enumerate(it["expects"])
                       if i < len(got) and judge(it["expects"], got[i], i) == "fail"]
                out.append({"board": serial, "step": it["key"], "text": it["text"][:140].rstrip(". ") + (f": {'; '.join(bad)}" if bad else ""),
                            "note": r.get("note", ""), "t": r.get("t", "")})
    return out


def add_board(root, serial):
    d = load(root)
    serial = str(serial).strip()[:20] or str(len(d["boards"]) + 1)
    d["boards"].setdefault(serial, {})
    d["current"] = serial
    save(root, d)
    return serial


def report(root):
    """The results as markdown, board by board (for the docs or to share)."""
    st = state(root)
    if not st.get("exists"):
        return ""
    d = load(root)
    lines = ["# Bring-up results", ""]
    sections = plan(root)
    for serial in st["boards"]:
        b = d["boards"].get(serial, {})
        mine = _with_extra(sections, b)
        n = sum(1 for s in mine for it in s["items"] if (b.get(it["key"]) or {}).get("done"))
        lines += [f"## Board {serial}: {n} of {sum(len(s['items']) for s in mine)} steps", "", "| Step | Done | Reading | Verdict | Note |", "|---|---|---|---|---|"]
        for s in mine:
            for it in s["items"]:
                r = b.get(it["key"]) or {}
                if not r:
                    continue
                got = [f"{e.get('what', '')} {g}".strip() for e, g in zip(it["expects"], values(r)) if g]
                v = verdict(it, r) if got or r.get("ok") is False else None
                lines.append(f"| {it['text'][:70]} | {'yes' if r.get('done') else ''} | {', '.join(got)} | {v or ''} | {r.get('note', '')} |")
        lines.append("")
    return "\n".join(lines)
