"""What a new conversation should know about a project that is already under way: the agreed requirements, the decisions
and why, what was looked up, how the checks stand, and where the last conversation stopped. Read from the project's own
files each time, so it is never a second copy that can disagree with them.

It goes in front of the first message of a conversation, and again after Claude Code shortens a long one."""
import json, os, re

LIMITS = {"requirements": 2600, "decisions": 4200, "research": 900}


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def _filled(text):
    """A document without its headings that hold nothing yet (the templates start as headings alone)."""
    out, held = [], []
    for ln in text.splitlines():
        s = ln.strip()
        if not s or re.fullmatch(r"_.*_", s) or s.startswith(("One entry per decision",)):
            continue
        if s.startswith("#"):
            depth = len(s) - len(s.lstrip("#"))
            held = [h for h in held if len(h) - len(h.lstrip("#")) < depth] + [s]
            continue
        out += held + [ln.rstrip()]
        held = []
    return out


def _first(lines, limit):
    out, n = [], 0
    for ln in lines:
        n += len(ln) + 1
        if n > limit:
            return "\n".join(out) + "\n(more in the file)"
        out.append(ln)
    return "\n".join(out)


def _last(lines, limit):
    """The newest entries, whole: decisions are added at the end of the file."""
    n, i = 0, len(lines)
    while i > 0 and n + len(lines[i - 1]) + 1 <= limit:
        i -= 1
        n += len(lines[i]) + 1
    if i == 0:
        return "\n".join(lines)
    while i < len(lines) and not re.match(r"(#+ |[-*] |\d+\. )", lines[i]):
        i += 1                                             # start at an entry, not in the middle of one
    return "(earlier ones in the file)\n" + "\n".join(lines[i:])


def _checks(project):
    try:
        with open(os.path.join(project.tw.build, "checks.json")) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return ""
    c = d.get("counts") or {}
    newest = max([os.path.getmtime(f) for f in ([project.tw.pcb] if project.tw.pcb and os.path.exists(project.tw.pcb) else []) + list(project.tw.sheets())] or [0])
    stale = newest > os.path.getmtime(os.path.join(project.tw.build, "checks.json")) + 2
    return (f"{c.get('error', 0)} errors, {c.get('warning', 0)} warnings on {str(d.get('generated', '?')).replace('T', ' ')}" +
            ("; the design has changed since" if stale else ""))


def _earlier(index, sid, sessions_dir):
    """The last conversation before this one: its title and how it ended."""
    rows = sorted((m for m in index if m.get("sid") != sid and m.get("turns")), key=lambda m: str(m.get("updated")), reverse=True)
    for m in rows[:1]:
        last = ""
        for ln in _read(os.path.join(sessions_dir, f"{m['sid']}.jsonl")).splitlines():
            if '"kind": "assistant"' in ln:
                try:
                    last = json.loads(ln).get("text") or last
                except ValueError:
                    pass
        if last:
            return f"\"{m.get('title') or 'untitled'}\" ended with:\n{last.strip()[-1500:]}"
    return ""


def brief(project, index=(), sid=None):
    """The project so far, as text; "" for a project with nothing written yet."""
    docs = os.path.join(project.root, "docs")
    parts = []
    req = _filled(_read(os.path.join(docs, "requirements.md")))
    if req:
        parts.append(("Requirements (docs/requirements.md)", _first(req, LIMITS["requirements"])))
    dec = _filled(_read(os.path.join(docs, "decisions.md")))
    if dec:
        parts.append(("Decisions (docs/decisions.md)", _last(dec, LIMITS["decisions"])))
    from . import research
    asked = [r["q"] for r in research.load(project)][-14:]
    if asked:
        parts.append(("Already looked up (the research tool returns these at no cost)", _first([f"- {q}" for q in asked], LIMITS["research"])))
    stages = [s for s in project.stages() if s["status"] not in ("todo", "skipped")]
    if stages:
        parts.append(("Stages", ", ".join(f"{s['title']} {s['status']}" + (f" ({s['note']})" if s.get("note") else "") for s in stages)))
    ch = _checks(project)
    if ch:
        parts.append(("Checks", ch))
    was = _earlier(index, sid, project.state_dir("sessions"))
    if was:
        parts.append(("The last conversation", was))
    if not parts:
        return ""
    return "The project so far, from its own files:\n\n" + "\n\n".join(f"## {t}\n{b}" for t, b in parts)
