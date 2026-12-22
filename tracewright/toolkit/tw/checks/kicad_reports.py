"""KiCad's own checks: ERC, DRC (with zone refill) and schematic <-> board parity."""
import collections, re

from .. import geom

from . import check, Finding, examined, plural, NotApplicable

# DRC types that are style advice rather than defects (reported as info)
INFO_TYPES = {"lib_footprint_issues", "lib_footprint_mismatch", "footprint_symbol_field_mismatch",
              "silk_edge_clearance", "text_height", "text_thickness"}
WARN_TYPES = {"silk_over_copper", "silk_overlap", "courtyards_overlap", "missing_courtyard", "isolated_copper",
              "starved_thermal", "creepage", "solder_mask_bridge", "footprint_filters_mismatch"}


SILK_TYPES = {"silk_overlap": "printed outlines touch", "silk_over_copper": "its printed outline crosses bare copper (the fab clips it)",
              "silk_edge_clearance": "its printed outline runs to the board's edge (the fab clips it)"}
SILK_SHAPE = re.compile(r"^(?:Segment|Circle|Arc|Rectangle|Polygon|Bezier|Line|Curve)\b.*? of (\S+) on [FB]\.Silk")


def _printed(violations):
    """KiCad reports a printed outline line by line (two hatched capacitors side by side: 60 times). Outlines that touch
    each other, copper or the edge are one note for the parts; anything with text in it is a finding of its own, since
    text that is drawn over cannot be read. Returns (notes, the rest)."""
    notes, rest = collections.OrderedDict(), []
    for v in violations:
        t, items = v.get("type", ""), v.get("items", [])
        silk = [m.group(1) for m in (SILK_SHAPE.match(i.get("description", "")) for i in items) if m]
        other = [i for i in items if not SILK_SHAPE.match(i.get("description", "")) and "Silk" in i.get("description", "")]
        if t not in SILK_TYPES or not silk or other:
            rest.append(v)
            continue
        k = (t, tuple(sorted(set(silk))))
        notes.setdefault(k, [items[0], 0])[1] += 1
    return notes, rest


def pour_stops_at(board, v):
    """KiCad 10.0.9 reports a pour that ends exactly on the border of an area without pours as copper inside it, which is how
    KiCad itself fills it. True when every fill of that net, measured, stays out of the area (to 0.01 mm)."""
    m = re.search(r"keepout area '([^']+)'", v.get("description", ""))
    items = [i.get("description", "") for i in v.get("items", [])]
    if v.get("type") != "items_not_allowed" or not m or not items or not all(i.startswith("Zone ") for i in items):
        return False
    areas = [pl for z in board.zones if z.is_rule_area and z.name == m.group(1) for pl in z.outline]
    nets = {n for i in items for n in re.findall(r"\[([^\]]+)\]", i)}
    fills = [pl for z in board.zones if not z.is_rule_area and (z.net in nets or z.net.rsplit("/", 1)[-1] in nets) for ps in z.fills.values() for pl in ps]
    edge = lambda q, pl: min(geom.seg_point_dist(q, a, b) for a, b in zip(pl, list(pl[1:]) + [pl[0]]))
    deep = lambda q, pl: geom.inside(q, pl) and edge(q, pl) > 0.01
    return bool(areas and fills) and not any(deep(q, a) for f in fills for q in f for a in areas) and \
        not any(deep(q, f) for a in areas for q in a for f in fills)


def _where(item, extra=None):
    w = {}
    pos = item.get("pos")
    if pos:
        w["x"], w["y"] = pos.get("x"), pos.get("y")
    if item.get("uuid"):
        w["uuid"] = item["uuid"]
    if extra:
        w.update(extra)
    return w


@check("erc", "KiCad electrical rules (ERC)", "KiCad", needs=("erc",))
def erc(ctx):
    """Every ERC violation KiCad reports, at its sheet and position. ERC warnings stay warnings."""
    out = []
    for sh in ctx.erc.get("sheets", []):
        for v in sh.get("violations", []):
            sev = "error" if v.get("severity") == "error" else "warning"
            items = v.get("items", [])
            desc = "; ".join(i.get("description", "") for i in items[:2])
            msg = f"{v.get('description', v.get('type'))}" + (f" -- {desc}" if desc else "")
            out.append(Finding("erc", sev, msg, _where(items[0] if items else {}, {"sheet": sh.get("path", "/"),
                                                                                  "type": v.get("type")}),
                               key=f"erc:{v.get('type')}:{desc}"))
    examined(ctx, plural(len(ctx.erc.get("sheets", [])), "sheet"))
    return out


@check("drc", "KiCad design rules (DRC) + schematic parity", "KiCad", needs=("drc",))
def drc(ctx):
    """DRC violations, unrouted connections and schematic/board differences, as KiCad reports them.
    The custom rules file (.kicad_dru) is read first: KiCad silently ignores the whole file when one
    rule in it has a mistake, so a clean DRC could come from rules that never applied."""
    import os
    from .. import dru as twdru
    out = []
    path = os.path.splitext(ctx.p.pcb)[0] + ".kicad_dru" if ctx.p.pcb else None
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            text = f.read()
        if text.strip():
            _, problems = twdru.check(text)
            errs = [p for p in problems if p["severity"] == "error"]
            if errs:
                p = errs[0]
                out.append(Finding("drc", "error", f"custom rules (.kicad_dru) line {p['line']}: {p['message']} -- KiCad ignores the "
                                   "whole file, so none of its rules apply", {"type": "rules"},
                                   hint="Fix it in the Rules tab (it checks the file with KiCad before saving).", key="drc:dru"))
            else:
                ok, why = twdru.kicad_accepts(ctx.p.pcb, text)
                if not ok:
                    out.append(Finding("drc", "error", f"custom rules (.kicad_dru): {why}", {"type": "rules"},
                                       hint="Open the Rules tab: it shows the file with its problems.", key="drc:dru"))
    d = ctx.drc
    notes, rest = _printed(d.get("violations", []))
    for (t, refs), (item, n) in notes.items():
        out.append(Finding("drc", "info", f"{' and '.join(refs)}: {SILK_TYPES[t]}" + (f", {n} lines" if n > 1 else ""),
                           _where(item, {"type": t, "ref": refs[0]}), key=f"drc:{t}:{':'.join(refs)}"))
    for v in rest:
        t = v.get("type", "")
        if t == "items_not_allowed" and ctx.available("pcb") and pour_stops_at(ctx.board, v):
            continue
        sev = "info" if t in INFO_TYPES else ("warning" if t in WARN_TYPES or v.get("severity") == "warning" else "error")
        items = v.get("items", [])
        desc = "; ".join(i.get("description", "")[:80] for i in items[:2])
        out.append(Finding("drc", sev, f"{v.get('description', t)} -- {desc}", _where(items[0] if items else {}, {"type": t}),
                           key=f"drc:{t}:{desc}"))
    for v in d.get("unconnected_items", []):
        items = v.get("items", [])
        desc = " to ".join(i.get("description", "")[:60] for i in items[:2])
        out.append(Finding("drc", "error", f"unrouted: {desc}", _where(items[0] if items else {}, {"type": "unconnected"}),
                           key=f"drc:unconnected:{desc}"))
    for v in d.get("schematic_parity", []):
        items = v.get("items", [])
        desc = "; ".join(i.get("description", "")[:80] for i in items[:2])
        out.append(Finding("drc", "error", f"schematic/board mismatch: {v.get('description', '')} {desc}".strip(),
                           _where(items[0] if items else {}, {"type": "parity"}),
                           hint="Update the board from the schematic (Tools > Update PCB, or ./tw sync).",
                           key=f"drc:parity:{v.get('description', '')}:{desc}"))
    examined(ctx, plural(len(ctx.board.nets), "net") + ", " + plural(len(ctx.board.fp_list), "footprint"))
    return out
