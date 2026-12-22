"""The board's own design rules (.kicad_dru) that the router keeps while it routes, so KiCad's DRC finds nothing it
could have known: a net class's clearance to other nets ("CSI pairs 0.2 mm from everything else") and named areas
where tracks or vias are not allowed, for every net or for some ("only GND under the GNSS module", "no vias on the
antenna lines near it").

    rules = load(project)                   the parsed rules (tw.dru), [] without a rules file
    class_clearances(rules)  -> {class: mm}
    area_bans(rules)         -> [{"area": pattern, "track": bool, "via": bool, "only": [net patterns] | None,
                                  "except": [net patterns], "classes": [classes] | None, "rule": name}]

A condition is read only when every term in it is understood (a class, a net name or pattern, an area, whether the
pair is coupled); a rule with anything else is left to KiCad's DRC rather than guessed at. Rules that relax a clearance
inside an area are left out too: the router keeps the stricter one there, which DRC accepts.
"""
import fnmatch, os, re

TERM_CLASS = re.compile(r"^A\.NetClass\s*==\s*'([^']+)'$")
TERM_NAME_EQ = re.compile(r"^A\.NetName\s*==\s*'([^']+)'$")
TERM_NAME_NE = re.compile(r"^A\.NetName\s*!=\s*'([^']+)'$")
TERM_AREA = re.compile(r"^A\.(?:intersectsArea|insideArea|enclosedByArea)\('([^']+)'\)$")
TERM_TRACK = re.compile(r"^A\.Type\s*==\s*'Track'$")
TERM_UNCOUPLED = re.compile(r"^!\s*AB\.isCoupledDiffPair\(\)$")


def load(project):
    from .. import dru
    pcb = getattr(project, "pcb", None)
    if not pcb:
        return []
    path = os.path.splitext(pcb)[0] + ".kicad_dru"
    try:
        text = open(path, encoding="utf-8").read()
    except OSError:
        return []
    rules, problems = dru.check(text)
    if any(p["severity"] == "error" for p in problems):   # KiCad ignores a file with an error in it: so does the router
        return []
    return rules


def _split(expr, op):
    """Top-level terms of expr joined by op ('&&' or '||'), parentheses kept together; None when unbalanced."""
    out, depth, cur, i = [], 0, "", 0
    q = False
    while i < len(expr):
        c = expr[i]
        if c == "'":
            q = not q
        elif not q and c == "(":
            depth += 1
        elif not q and c == ")":
            depth -= 1
        if not q and depth == 0 and expr.startswith(op, i):
            out.append(cur.strip())
            cur, i = "", i + len(op)
            continue
        cur += c
        i += 1
    if depth != 0 or q:
        return None
    out.append(cur.strip())
    return out


def _unwrap(t):
    t = t.strip()
    while t.startswith("(") and t.endswith(")") and _split(t[1:-1], "&&") is not None:
        t = t[1:-1].strip()
    return t


def parse(cond, tracks=False):
    """{"classes", "only", "except", "areas", "uncoupled"} from a condition, or None when a term is not understood.
    tracks: a rule about tracks is being read, so "A.Type == 'Track'" says nothing more."""
    out = {"classes": [], "only": [], "except": [], "areas": [], "uncoupled": False}
    terms = _split(cond or "", "&&")
    if not terms or terms == [""]:
        return out
    for t in terms:
        t = _unwrap(t)
        if tracks and TERM_TRACK.match(t):
            continue
        m = TERM_CLASS.match(t)
        if m:
            out["classes"].append(m.group(1))
            continue
        m = TERM_NAME_NE.match(t)
        if m:
            out["except"].append(m.group(1))
            continue
        m = TERM_AREA.match(t)
        if m:
            out["areas"].append(m.group(1))
            continue
        if TERM_UNCOUPLED.match(t):
            out["uncoupled"] = True
            continue
        ors = _split(t, "||")
        names = [TERM_NAME_EQ.match(_unwrap(x)) for x in ors or []]
        if ors and all(names):
            out["only"] += [n.group(1) for n in names]
            continue
        return None
    return out


def _mm(v):
    from .. import dru
    try:
        return dru.to_mm(v)
    except Exception:
        return None


def class_clearances(rules):
    """A class's clearance to other nets, where a rule raises it everywhere on the board."""
    out = {}
    for r in rules:
        if r.get("layer"):
            continue
        c = parse(r.get("condition"))
        if not c or c["areas"] or c["only"] or c["except"] or len(c["classes"]) != 1:
            continue
        for k in r["constraints"]:
            if k["type"] == "clearance" and k.get("min"):
                mm = _mm(k["min"])
                if mm:
                    out[c["classes"][0]] = max(out.get(c["classes"][0], 0.0), mm)
    return out


def pair_gap(rules, cls, gap):
    """The gap a class's pairs are to run at: a diff_pair_gap rule for the class (its opt, else its min), else `gap`; and
    no less than a clearance rule for the class that holds between the pair's own halves too. None: not known."""
    held = 0.0
    for r in rules:
        cond = r.get("condition") or ""
        if f"A.NetClass == '{cls}'" not in cond or "Area(" in cond.replace("!A.insideArea(", "").replace("!A.intersectsArea(", ""):
            continue
        for k in r["constraints"]:
            if k["type"] == "diff_pair_gap":
                gap = _mm(k.get("opt")) or _mm(k.get("min")) or gap
            elif k["type"] == "clearance" and k.get("min") and "isCoupledDiffPair" not in cond:
                held = max(held, _mm(k["min"]) or 0.0)
    return max(float(gap), held) if gap else None


def has_widest_gap(rules, cls):
    """Does a rule of the board say how far apart the class's pairs may run at most?"""
    return any(f"A.NetClass == '{cls}'" in (r.get("condition") or "") and
               any(k["type"] == "diff_pair_gap" and k.get("max") for k in r["constraints"]) for r in rules)


def min_widths(rules, nets, net_class):
    """{net: mm}: the least track width the board's rules allow a net everywhere ("Actuator trunk 2.5 mm"). The last rule
    that holds a net counts, as in KiCad; a rule for one area only is left out (it lets a track be narrower there)."""
    out = {}
    for r in rules:
        if r.get("layer"):
            continue
        least = [_mm(k["min"]) for k in r["constraints"] if k["type"] == "track_width" and k.get("min")]
        c = parse(r.get("condition"), tracks=True) if least and least[0] else None
        if not c or c["areas"] or c["uncoupled"]:
            continue
        for n in nets:
            if n and (not c["only"] or _match(n, c["only"])) and not _match(n, c["except"]) and \
                    (not c["classes"] or all(net_class.get(n, "Default") == k for k in c["classes"])):
                out[n] = least[0]
    return out


def lower_areas(rules, clearance):
    """The board's own areas whose rules allow less clearance than `clearance` everywhere in them."""
    out = []
    for r in rules:
        if r["name"] == "tw fine-pitch escape":
            continue
        c = parse(r.get("condition"))
        if not c or len(c["areas"]) != 1 or c["classes"] or c["only"] or c["except"] or c["uncoupled"]:
            continue
        for k in r["constraints"]:
            mm = _mm(k.get("min")) if k["type"] == "clearance" and k.get("min") else None
            if mm is not None and mm < clearance - 1e-9 and c["areas"][0] not in out:
                out.append(c["areas"][0])
    return out


def area_bans(rules):
    out = []
    for r in rules:
        c = parse(r.get("condition"))
        if not c or len(c["areas"]) != 1:
            continue
        for k in r["constraints"]:
            if k["type"] != "disallow":
                continue
            items = set(k.get("items") or [])
            track = "track" in items
            via = bool(items & {"via", "through_via", "blind_via", "micro_via", "buried_via"})
            if not (track or via):
                continue
            out.append({"area": c["areas"][0], "track": track, "via": via, "only": c["only"] or None,
                        "except": c["except"], "classes": c["classes"] or None, "rule": r["name"]})
    return out


def _match(net, pats):
    short = net.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(net, p) or fnmatch.fnmatchcase(short, p) for p in pats)


def apply_bans(dump, bans, nets, net_class):
    """The bans as rule areas the router stamps: each named area a ban speaks of, for the classes of the nets it
    holds (all of them when it holds every net). Returns how many areas were added."""
    added = 0
    for ban in bans:
        hit = [n for n in nets if (ban["only"] is None or _match(n, ban["only"])) and not _match(n, ban["except"])
               and (ban["classes"] is None or net_class.get(n, "Default") in ban["classes"])]
        if not hit:
            continue
        classes = None if len(hit) == len(nets) else sorted({net_class.get(n, "Default") for n in hit})
        for r in list(dump["rules"]):
            if r.get("name") and fnmatch.fnmatchcase(r["name"], ban["area"]):
                dump["rules"].append({**r, "no_tracks": ban["track"], "no_vias": ban["via"], "no_pour": False,
                                      "classes": classes, "dru": ban["rule"]})
                added += 1
    return added
