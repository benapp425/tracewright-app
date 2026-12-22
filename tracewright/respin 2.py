"""The next revision of a board that has been built: what was wrong with this one, what changes, and why.

A revision is a list of changes, kept with the project in docs/revisions.json. Items come from the user, from bring-up
steps that failed on the bench (bringup.faults), from the independent review's open findings and from Claude; Claude works
through them, and each ends with its cause, what was changed and the parts it touched. Starting a revision keeps a
checkpoint of the board that was built (its "base"), so the page can show the board then and now; finishing one writes
docs/changes-rev-B.md, the list to send with the order.

    state(project)                      {"current": "B", "open": {...} | None, "past": [...], "suggest": [...]}
    start(project, rev, items)          the new revision, its base checkpoint taken, the title blocks at the new letter
    add / update / remove / finish      one item, or the whole revision
"""
import json, os, re, time

from . import history

STATUSES = ("open", "done", "not_needed")
SOURCES = {"you": "You", "bench": "Bench", "review": "Review", "claude": "Claude"}


def _path(root):
    return os.path.join(root, "docs", "revisions.json")


def load(root):
    try:
        with open(_path(root), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d.setdefault("revisions", [])
    return d


def _save(root, d):
    os.makedirs(os.path.dirname(_path(root)), exist_ok=True)
    tmp = _path(root) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1, ensure_ascii=False)
    os.replace(tmp, _path(root))


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------------- the letter in the title blocks
def _design_files(project):
    tw = project.tw
    out = [tw.pcb] if tw.pcb and os.path.exists(tw.pcb) else []
    d = os.path.dirname(tw.sch) if tw.sch else None
    if d and os.path.isdir(d):
        out += [os.path.join(d, f) for f in sorted(os.listdir(d)) if f.endswith(".kicad_sch") and not f.startswith((".", "~", "_autosave"))]
    return out


def rev_of(project):
    """The revision the title blocks carry ("A" when they carry none)."""
    for f in reversed(_design_files(project)):
        try:
            with open(f, encoding="utf-8") as fh:
                m = re.search(r'\(title_block\b.{0,1500}?\(rev\s+"([^"]*)"\)', fh.read(200000), re.S)
        except OSError:
            continue
        if m and m.group(1).strip():
            return m.group(1).strip()
    return "A"


def next_rev(rev):
    """A -> B, Z -> AA, 1 -> 2, 1.0 -> 1.1, v2 -> v3."""
    m = re.search(r"(\d+)(\D*)$", rev)
    if m:
        return rev[:m.start()] + str(int(m.group(1)) + 1) + m.group(2)
    if not rev or not rev[-1].isalpha():
        return "B"
    if rev[-1] in "zZ":
        return (rev[:-1] or "") + ("AA" if rev[-1] == "Z" else "aa")
    return rev[:-1] + chr(ord(rev[-1]) + 1)


def set_rev(project, rev):
    """The new letter in every title block; the design script's too, so a redraw keeps it. Returns the files changed."""
    q = rev.replace("\\", "").replace('"', "")
    changed = []
    for f in _design_files(project):
        lock = os.path.join(os.path.dirname(f), f"~{os.path.basename(f)}.lck")
        if os.path.exists(lock):
            raise ValueError(f"{os.path.basename(f)} is open in KiCad: save and close it there first")
    for f in _design_files(project):
        with open(f, encoding="utf-8") as fh:
            t = fh.read()
        m = re.search(r"\(title_block\b", t)
        if not m:                                          # a board without one gets one, after its paper size
            m2 = re.search(r'\(paper\s+"[^"]*"[^)]*\)', t[:4000])
            if m2 and f.endswith(".kicad_pcb"):
                with open(f + ".tmp", "w", encoding="utf-8") as fh:
                    fh.write(t[:m2.end()] + f'\n\t(title_block\n\t\t(rev "{q}")\n\t)' + t[m2.end():])
                os.replace(f + ".tmp", f)
                changed.append(os.path.relpath(f, project.root))
            continue
        depth, end = 0, None
        for i in range(m.start(), len(t)):
            depth += (t[i] == "(") - (t[i] == ")")
            if depth == 0:
                end = i
                break
        if end is None:
            continue
        block = t[m.start():end + 1]
        new = re.sub(r'\(rev\s+"[^"]*"\)', f'(rev "{q}")', block, count=1) if re.search(r'\(rev\s+"', block) else block[:-1] + f' (rev "{q}"))'
        if new != block:
            with open(f + ".tmp", "w", encoding="utf-8") as fh:
                fh.write(t[:m.start()] + new + t[end + 1:])
            os.replace(f + ".tmp", f)
            changed.append(os.path.relpath(f, project.root))
    script = os.path.join(project.root, "design", "schematic.py")
    if os.path.exists(script):
        with open(script, encoding="utf-8") as fh:
            t = fh.read()
        new = re.sub(r"""(\brev\s*=\s*)(["'])[^"']*\2""", lambda m: f"{m.group(1)}{m.group(2)}{q}{m.group(2)}", t)
        if new != t:
            with open(script, "w", encoding="utf-8") as fh:
                fh.write(new)
            changed.append("design/schematic.py")
    return changed


# ---------------------------------------------------------------------- what could go on the list
def suggestions(project):
    """What the bench and the review found that is on no list yet: [{"source", "text", "key"}]."""
    from . import bringup, reviewer
    have = {it.get("key") for r in load(project.root)["revisions"] for it in r["items"] if it.get("key")}
    out = []
    try:
        for f in bringup.faults(project.root):
            key = f"bench:{f['board']}:{f['step']}"
            out.append({"source": "bench", "key": key, "text": f"Board {f['board']}: {f['text']}" + (f" ({f['note']})" if f["note"] else "")})
    except Exception:
        pass
    try:
        for f in (reviewer.load(project).get("findings") or []):
            if f.get("state") == "open":
                out.append({"source": "review", "key": f"review:{f['id']}:{f['title'][:40]}", "text": f["title"] + (f" ({f['where']})" if f.get("where") else "")})
    except Exception:
        pass
    return [s for s in out if s["key"] not in have]


# ---------------------------------------------------------------------- the list
def _item(n, it):
    text = re.sub(r"\s+", " ", str(it.get("text") if isinstance(it, dict) else it)).strip()[:600]
    if not text:
        return None
    src = it.get("source") if isinstance(it, dict) else "you"
    out = {"id": f"c{n}", "text": text, "source": src if src in SOURCES else "you", "status": "open", "added": _now()}
    if isinstance(it, dict) and it.get("key"):
        out["key"] = str(it["key"])[:120]
    return out


def current(d):
    return next((r for r in reversed(d["revisions"]) if r["state"] == "open"), None)


def state(project):
    d = load(project.root)
    op = current(d)
    return {"current": op["rev"] if op else rev_of(project), "next": next_rev(rev_of(project)), "open": op,
            "past": [r for r in reversed(d["revisions"]) if r["state"] != "open"], "suggest": suggestions(project), "sources": SOURCES}


def start(project, rev, items):
    d = load(project.root)
    if current(d):
        raise ValueError(f"rev {current(d)['rev']} is still open: finish it first")
    was = rev_of(project)
    rev = re.sub(r"[^\w.\- ]", "", str(rev or "")).strip()[:12] or next_rev(was)
    if rev == was:
        raise ValueError(f"the board is rev {was} already: the new one needs another name")
    if any(r["rev"] == rev for r in d["revisions"]):
        raise ValueError(f"there was a rev {rev} already")
    base = history.snapshot(project.root, f"Rev {was} as built", allow_empty=True)
    if not base:
        from . import turns
        base = turns.head(project.root)
    files = set_rev(project, rev)
    its = [x for x in (_item(i + 1, it) for i, it in enumerate(items or [])) if x]
    d["revisions"].append({"rev": rev, "from": was, "base": base, "started": _now(), "state": "open", "items": its})
    _save(project.root, d)
    history.snapshot(project.root, f"Rev {rev} started")
    return {"rev": rev, "from": was, "base": base, "files": files}


def _open(d):
    r = current(d)
    if r is None:
        raise ValueError("no revision is open: start one first")
    return r


def add(project, items):
    d = load(project.root)
    r = _open(d)
    n = max([int(re.sub(r"\D", "", it["id"]) or 0) for it in r["items"]] or [0])
    new = [x for x in (_item(n + i + 1, it) for i, it in enumerate(items or [])) if x]
    if not new:
        raise ValueError("say what to change")
    r["items"] += new
    _save(project.root, d)
    return [x["id"] for x in new]


def update(project, iid, **kw):
    """text (the user), or status, cause, change, refs (Claude, when it is dealt with)."""
    d = load(project.root)
    r = _open(d)
    it = next((x for x in r["items"] if x["id"] == iid), None)
    if it is None:
        raise ValueError(f"no change {iid}: " + (", ".join(x["id"] for x in r["items"]) or "the list is empty"))
    st = kw.get("status")
    if st is not None:
        if st not in STATUSES:
            raise ValueError("status: open, done or not_needed")
        if st == "done" and not (kw.get("change") or it.get("change")):
            raise ValueError("done needs change: what was changed")
        if st == "not_needed" and not (kw.get("cause") or it.get("cause")):
            raise ValueError("not_needed needs cause: why nothing changes")
        it["status"] = st
        it["closed"] = _now() if st != "open" else None
    for k, n in (("text", 600), ("cause", 800), ("change", 800)):
        if kw.get(k):
            it[k] = re.sub(r"\s+", " ", str(kw[k])).strip()[:n]
    if isinstance(kw.get("refs"), list):
        it["refs"] = [str(x)[:12] for x in kw["refs"]][:24]
    _save(project.root, d)
    return it


def remove(project, iid):
    d = load(project.root)
    r = _open(d)
    r["items"] = [x for x in r["items"] if x["id"] != iid]
    _save(project.root, d)


def finish(project):
    d = load(project.root)
    r = _open(d)
    left = [x for x in r["items"] if x["status"] == "open"]
    if left:
        raise ValueError(f"{len(left)} change{'s are' if len(left) != 1 else ' is'} still open")
    r["state"], r["finished"] = "done", _now()
    _save(project.root, d)
    f = os.path.join(project.root, "docs", f"changes-rev-{re.sub(r'[^A-Za-z0-9.-]', '-', r['rev'])}.md")
    with open(f, "w", encoding="utf-8") as fh:
        fh.write(as_markdown(r))
    history.snapshot(project.root, f"Rev {r['rev']}: {len(r['items'])} changes from rev {r['from']}")
    return {"rev": r["rev"], "path": os.path.relpath(f, project.root)}


def as_markdown(r):
    L = [f"# Changes in rev {r['rev']}", "", f"From rev {r['from']}, {r['started'][:10]}" + (f" to {r['finished'][:10]}" if r.get("finished") else "") + ".", ""]
    for i, it in enumerate(r["items"]):
        L += [f"## {i + 1}. {it['text']}", ""]
        L += [f"Found by: {SOURCES.get(it['source'], it['source'])}", ""] if it["source"] != "you" else []
        if it.get("cause"):
            L += [f"Cause: {it['cause']}" if it["status"] != "not_needed" else f"No change: {it['cause']}", ""]
        if it.get("change"):
            L += [f"Change: {it['change']}", ""]
        if it.get("refs"):
            L += [f"Parts: {', '.join(it['refs'])}", ""]
        if it["status"] == "open":
            L += ["Not done yet.", ""]
    return "\n".join(L).rstrip() + "\n"


def as_text(project):
    """For Claude."""
    st = state(project)
    r = st["open"]
    if not r:
        return f"The board is rev {st['current']}; no revision is open." + ("\nNot on a list yet:\n- " + "\n- ".join(s["text"] for s in st["suggest"]) if st["suggest"] else "")
    L = [f"Rev {r['rev']} (from rev {r['from']}, as built at checkpoint {r['base']}):"]
    for it in r["items"]:
        L.append(f"[{it['id']}] {it['status'].replace('_', ' ')} ({SOURCES[it['source']]}): {it['text']}" + "".join(f"\n    {k}: {it[k]}" for k in ("cause", "change") if it.get(k)))
    return "\n".join(L)
