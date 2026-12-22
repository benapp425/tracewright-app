"""KiCad's own symbol and footprint libraries, searched and read without opening a library file by hand: the stock ones,
the user's global ones and the project's.

    find(project, "terminal block 5.08 3", "footprint")   [{"id": "TerminalBlock_Phoenix:...", "what": ...}]
    symbol(project, "MCU_ST_STM32G4:STM32G431RBTx")        {"id", "what", "datasheet", "footprints", "pins": [...]}
    footprint(project, "Package_DFN_QFN:QFN-48-...")       {"id", "what", "pads", "pitch", "size", "groups": [...], ...}
"""
import collections, json, math, os, re, tempfile

from .libtable import LibTables

SYM = re.compile(r'^\t\(symbol "((?:[^"\\]|\\.)+)"(.*?)(?=^\t\(symbol "|^\)|\Z)', re.S | re.M)
PROP = {k: re.compile(r'^\t\t\(property "' + k + r'" "((?:[^"\\]|\\.)*)"', re.M) for k in ("Description", "ki_keywords")}
_index = {}


def _symbols(lib, path):
    """[(name, description and keywords)] of one symbol library, remembered between runs (by its date and size)."""
    st = os.stat(path)
    key = f"{path}|{int(st.st_mtime)}|{st.st_size}"
    if key in _index:
        return _index[key]
    tmp = os.path.join(tempfile.gettempdir(), "tracewright-kilib", re.sub(r"\W+", "_", key)[-180:] + ".json")
    try:
        rows = json.load(open(tmp, encoding="utf-8"))
    except (OSError, ValueError):
        text, rows = open(path, encoding="utf-8", errors="replace").read(), []
        for m in SYM.finditer(text):
            if len(m.group(1)) > 0:
                got = [r.search(m.group(2)) for r in PROP.values()]
                rows.append([m.group(1), " | ".join(g.group(1) for g in got if g and g.group(1))])
        try:
            os.makedirs(os.path.dirname(tmp), exist_ok=True)
            json.dump(rows, open(tmp, "w", encoding="utf-8"))
        except OSError:
            pass
    _index[key] = rows
    return rows


def find(project, words, kind="footprint", n=30):
    """Every library entry that has all the words (in its library's name, its own, its description), the closest first."""
    t = LibTables(project.hw)
    want = [w for w in re.split(r"[\s,]+", (words or "").lower()) if w]
    out = []
    if kind == "symbol":
        rows = ((lib, name, what) for lib, f in t.sym.items() if os.path.isfile(f) for name, what in _symbols(lib, f))
    else:
        rows = ((lib, f[:-10], "") for lib, d in t.fp.items() if os.path.isdir(d) for f in os.listdir(d) if f.endswith(".kicad_mod"))
    for lib, name, what in rows:
        low, nm = f"{lib}:{name} {what}".lower(), name.lower()
        if not all(w in low for w in want):
            continue
        score = sum((3 if nm == w else 2 if nm.startswith(w) else 1.5 if re.search(r"(?<![a-z0-9.])" + re.escape(w) + r"(?![a-z0-9.])", nm)
                     else 1 if w in nm else 0) for w in want)
        out.append((-score, len(name), {"id": f"{lib}:{name}", "what": what[:140]}))
    out.sort(key=lambda x: (x[0], x[1], x[2]["id"]))
    return [x[2] for x in out[:n]], len(out)


def symbol(project, lib_id):
    """One symbol's pins as its library has them, by number."""
    from .sch import kisch
    from .sexp import findall
    f = LibTables(project.hw).symbol_file(lib_id)
    if not f:
        raise KeyError(lib_id)
    s = kisch.load_stock(os.path.abspath(f), lib_id.split(":", 1)[1])
    props = {str(p[1]): str(p[2]) for p in findall(s.tree, "property") if len(p) > 2}
    side = lambda p: {0: "left", 180: "right", 90: "bottom", 270: "top"}.get(int(p["rot"]) % 360, "")
    num = lambda p: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", p["number"]) if x != ""]
    pins = sorted(s.pins, key=lambda p: [(isinstance(x, str), x) for x in num(p)])
    return {"id": lib_id, "what": props.get("Description", ""), "datasheet": props.get("Datasheet", ""), "footprint": props.get("Footprint", ""),
            "footprints": props.get("ki_fp_filters", ""), "units": len(s.units),
            "pins": [{"n": p["number"], "name": p["name"], "type": str(p["type"]), "side": side(p), **({"unit": p["unit"]} if len(s.units) > 1 else {}),
                      **({"hidden": True} if p["hidden"] else {})} for p in pins]}


def footprint(project, lib_id):
    """One footprint in numbers: its pads by size, the pitch, the row spacing, the body and courtyard."""
    from .sexp import parse, find as f1, findall, value
    f = LibTables(project.hw).footprint_file(lib_id)
    if not f:
        raise KeyError(lib_id)
    t = parse(open(f, encoding="utf-8").read())
    pads = []
    for p in findall(t, "pad"):
        at, size, drill = f1(p, "at"), f1(p, "size"), f1(p, "drill")
        nums = [float(x) for x in (drill[1:] if drill else []) if re.match(r"^-?[\d.]+$", str(x))]
        a = float(at[3]) if len(at) > 3 else 0.0
        w, h = float(size[1]), float(size[2])
        if int(round(a)) % 180 == 90:
            w, h = h, w
        pads.append({"n": str(p[1]), "kind": str(p[2]), "x": float(at[1]), "y": float(at[2]), "w": w, "h": h, "drill": max(nums) if nums else None})
    by = collections.OrderedDict()
    for p in pads:
        by.setdefault((p["kind"], round(p["w"], 3), round(p["h"], 3), p["drill"]), []).append(p)
    num = [p for p in pads if p["n"]]
    near = sorted(min((math.hypot(p["x"] - q["x"], p["y"] - q["y"]) for q in num if q is not p and q["n"] != p["n"]), default=0.0) for p in num)
    box = lambda pts: [round(max(x for x, _ in pts) - min(x for x, _ in pts), 3), round(max(y for _, y in pts) - min(y for _, y in pts), 3)] if pts else None

    def drawn(layer):
        pts = []
        for g in t:
            if isinstance(g, list) and str(g[0]).startswith("fp_") and str(value(g, "layer", "")) == layer:
                for k in ("start", "end", "mid", "center"):
                    q = f1(g, k)
                    if q:
                        pts.append((float(q[1]), float(q[2])))
                if f1(g, "pts"):
                    pts += [(float(q[1]), float(q[2])) for q in findall(f1(g, "pts"), "xy")]
        return box(pts)
    d = f1(t, "descr")
    models = [os.path.basename(str(m[1])) for m in findall(t, "model")]
    return {"id": lib_id, "what": str(d[1]) if d else "", "pads": len(num), "numbers": sorted({p["n"] for p in num}, key=lambda s: (len(s), s)),
            "pitch": round(near[len(near) // 2], 3) if len(near) > 1 else None,
            "span": box([(p["x"] + s * p["w"] / 2, p["y"] + s * p["h"] / 2) for p in pads for s in (-1, 1)]),
            "body": drawn("F.Fab"), "courtyard": drawn("F.CrtYd"), "model": models[0] if models else "",
            "groups": [{"kind": k, "w": w, "h": h, "drill": dr, "pads": [q["n"] for q in ps], "at": [[round(q["x"], 3), round(q["y"], 3)] for q in ps[:4]]}
                       for (k, w, h, dr), ps in by.items()]}


def as_text(x):
    """A symbol or footprint in a few lines."""
    if "pins" in x:
        out = [f"{x['id']}: {x['what']}"]
        out += [f"  footprint {x['footprint']}"] if x["footprint"] else [f"  footprints like {x['footprints']}"] if x["footprints"] else []
        out += [f"  data sheet {x['datasheet']}"] if x["datasheet"] and x["datasheet"] != "~" else []
        seen = collections.OrderedDict()
        for p in x["pins"]:                                 # the pins of one name together, as a supply's are
            seen.setdefault((p["name"], p["type"], p["side"], p.get("unit")), []).append(p["n"] + ("(hidden)" if p.get("hidden") else ""))
        out.append(f"  {len(x['pins'])} pins: number name [type, side]")
        out += [f"  {','.join(ns)} {name} [{ty}, {side}" + (f", unit {u}]" if u else "]") for (name, ty, side, u), ns in seen.items()]
        return "\n".join(out)
    dim = lambda b: f"{b[0]:g} x {b[1]:g} mm" if b else "not drawn"
    out = [f"{x['id']}: {x['what']}", f"  {x['pads']} pads" + (f", pitch {x['pitch']:g} mm" if x["pitch"] else "") + f", {dim(x['span'])} over the pads, "
           f"body {dim(x['body'])}, courtyard {dim(x['courtyard'])}" + (f", 3D model {x['model']}" if x["model"] else ", no 3D model")]
    for g in x["groups"]:
        names = [f"{len(g['pads'])} without a number"] if not any(g["pads"]) else g["pads"] if len(g["pads"]) <= 12 else g["pads"][:4] + ["..."] + g["pads"][-2:]
        hole = f", hole {g['drill']:g} mm" if g["drill"] else ""
        at = ", ".join(f"({a:g}, {b:g})" for a, b in g["at"][:3])
        out.append(f"  {g['w']:g} x {g['h']:g} mm {g['kind']}{hole}: {', '.join(n or 'unnumbered' for n in names)} (first at {at})")
    return "\n".join(out)
