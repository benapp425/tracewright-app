"""The cover page (the root sheet), composed the way an engineer opens a drawing set: the board's name and what it is,
then its block diagram -- the sheets as boxes, the one the others hang on in the middle, inputs and power on its left,
the rest on its right, joined by straight lines, each box saying what is on that sheet and its page -- and under it the
general notes and the mechanical parts. On the smallest paper that holds it, clear of the title block.

A script places its sheet symbols before it knows their pins, and says the board's name, the contents and the notes as
plain texts; this puts them in their places. It runs inside style.convert, before KiCad's netlist proof, so an
arrangement that changed a connection is never written. A cover with circuitry of its own wired to its sheets keeps its
drawing: its parts are only moved apart (_shelve).

    arrange(text) -> (text, report)        the root sheet's file, composed
    apply(project) -> report               the same for a project whose sheets are already as they should be
"""
import math, os, re
from .. import sexp, font

PAPERS = (("A4", 297.0, 210.0), ("A3", 420.0, 297.0), ("A2", 594.0, 420.0), ("A1", 841.0, 594.0))
MARGIN = 15.24                  # from the paper's edge to the first unit (the drawing sheet's frame is 10 mm in)
TITLE = (114.3, 40.64)          # the title block's corner, kept clear (width, height from the bottom right)
GAP_X, GAP_Y = 10.16, 7.62
PITCH = 2.54
SHIFT_HEADS = ("at", "start", "end", "xy", "center", "mid")


def _f(v):
    return float(v)


def _num(v):
    return round(float(v), 4)


def _snap(v, g=PITCH):
    return round(round(v / g) * g, 4)


def _shift(node, dx, dy):
    """Move a node and everything in it by (dx, dy): every at / start / end / xy / center / mid in it."""
    if not isinstance(node, list) or not node:
        return
    if node[0] in SHIFT_HEADS and len(node) >= 3:
        try:
            node[1], node[2] = _num(_f(node[1]) + dx), _num(_f(node[2]) + dy)
        except (TypeError, ValueError):
            pass
        return
    for sub in node[1:]:
        _shift(sub, dx, dy)


def _find(node, head):
    for sub in node[1:] if isinstance(node, list) else []:
        if isinstance(sub, list) and sub and sub[0] == head:
            return sub
    return None


def _findall(node, head):
    return [s for s in (node[1:] if isinstance(node, list) else []) if isinstance(s, list) and s and s[0] == head]


def _at(node):
    a = _find(node, "at")
    return (_f(a[1]), _f(a[2]), _f(a[3]) if len(a) > 3 else 0.0) if a else (0.0, 0.0, 0.0)


def _font(node):
    e = _find(node, "effects")
    fnt = _find(e, "font") if e else None
    s = _find(fnt, "size") if fnt else None
    try:
        return _f(s[1]) if s else 1.27
    except (TypeError, ValueError):
        return 1.27


def _justify(node):
    e = _find(node, "effects")
    j = _find(e, "justify") if e else None
    return [str(v) for v in j[1:]] if j else []


def _text_box(node):
    """A free text's page area, from its lines, size and justification."""
    x, y, r = _at(node)
    size = _font(node)
    lines = str(node[1]).split("\n")
    w = max(font.ink_width(l, size) for l in lines) if lines else 0.0
    h = len(lines) * size * 1.65
    j = _justify(node)
    if int(round(r)) % 180:
        w, h = h, w
    x0 = x if "left" in j else x - w if "right" in j else x - w / 2
    y0 = y if "top" in j else y - h if "bottom" in j else y - h / 2
    return (x0, y0, x0 + w, y0 + h)


def _label_box(node):
    kind = node[0]
    x, y, r = _at(node)
    size = _font(node)
    w = font.ink_width(str(node[1]), size) + (0.5 if kind == "label" else 3.0)
    r = int(round(r)) % 360
    if kind == "label":
        return {0: (x, y - 1.8, x + w, y), 180: (x - w, y - 1.8, x, y), 90: (x - 1.8, y - w, x, y), 270: (x - 1.8, y, x, y + w)}[r]
    h = 1.15
    return {0: (x, y - h, x + w, y + h), 180: (x - w, y - h, x, y + h), 90: (x - h, y - w, x + h, y), 270: (x - h, y, x + h, y + w)}[r]


def _union(boxes):
    boxes = [b for b in boxes if b]
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _pts(node):
    p = _find(node, "pts")
    return [(_f(xy[1]), _f(xy[2])) for xy in _findall(p, "xy")] if p else []


def _key(pt):
    return (round(pt[0], 2), round(pt[1], 2))


def arrange(text, rails=()):
    """The root sheet's file text, composed (see the module doc), and a short report. rails: the supplies to list, as
    rails() gives them."""
    done = _compose(text, rails)
    return done if done else _shelve(text)


def _shelve(text):
    """Sheets, blocks and texts moved apart, row by row, each as it was drawn: for a cover with circuitry of its own."""
    tree = sexp.parse(text)
    top = tree[1:]
    sheets = [n for n in top if isinstance(n, list) and n and n[0] == "sheet"]
    if not sheets:
        return text, {"arranged": False, "why": "no sheet symbols"}
    links = [n for n in top if isinstance(n, list) and n and n[0] in ("wire", "bus")]
    labels = [n for n in top if isinstance(n, list) and n and n[0] in ("label", "global_label", "hierarchical_label")]
    junctions = [n for n in top if isinstance(n, list) and n and n[0] in ("junction", "no_connect")]
    taken = set(map(id, sheets))

    # each sheet pin: its stub (a wire or bus from the pin), the label at the stub's end
    pin_at = {}
    for s in sheets:
        for p in _findall(s, "pin"):
            x, y, _ = _at(p)
            pin_at[_key((x, y))] = (s, p)
    units = []
    split = 0
    for s in sheets:
        units.append({"kind": "sheet", "node": s, "items": [s]})
    by_sheet = {id(u["node"]): u for u in units}
    for ln in list(links):
        pts = _pts(ln)
        if len(pts) != 2:
            continue
        a, b = _key(pts[0]), _key(pts[1])
        if a in pin_at and b in pin_at and pin_at[a][0] is not pin_at[b][0]:
            # a link between two sheets' pins: a labelled stub at each end instead, so each sheet moves on its own
            tree.remove(ln)
            links.remove(ln)
            for k in (a, b):
                s, p = pin_at[k]
                x0 = _f(_find(s, "at")[1])
                left = abs(k[0] - x0) < 0.01
                end = (k[0] - PITCH, k[1]) if left else (k[0] + PITCH, k[1])
                stub = [ln[0], ["pts", ["xy", k[0], k[1]], ["xy", end[0], end[1]]], ["stroke", ["width", 0], ["type", "default"]],
                        ["uuid", sexp.Q(_uuid_str())]]
                lab = ["label", sexp.Q(str(p[1])), ["at", end[0], end[1], 180 if left else 0],
                       ["effects", ["font", ["size", 1.27, 1.27]], ["justify", *(("right", "bottom") if left else ("left", "bottom"))]],
                       ["uuid", sexp.Q(_uuid_str())]]
                tree.extend([stub, lab])
                links.append(stub)
                labels.append(lab)
            split += 1
    top = tree[1:]                                       # the page as it is now (links split above)
    for ln in links:
        pts = _pts(ln)
        if len(pts) != 2:
            continue
        for i, k in enumerate((_key(pts[0]), _key(pts[1]))):
            if k in pin_at:
                u = by_sheet[id(pin_at[k][0])]
                other = _key(pts[1 - i])
                u["items"].append(ln)
                u.setdefault("stubs", []).append((pin_at[k][1], ln, other))
                taken.add(id(ln))
                for lb in labels:
                    if _key(_at(lb)[:2]) == other and id(lb) not in taken:
                        u["items"].append(lb)
                        taken.add(id(lb))
                for j in junctions:
                    if _key(_at(j)[:2]) in (k, other) and id(j) not in taken:
                        u["items"].append(j)
                        taken.add(id(j))

    # blocks: a rectangle and everything whose anchor lies inside it
    for r in [n for n in top if isinstance(n, list) and n and n[0] == "rectangle"]:
        st, en = _find(r, "start"), _find(r, "end")
        x0, y0, x1, y1 = min(_f(st[1]), _f(en[1])), min(_f(st[2]), _f(en[2])), max(_f(st[1]), _f(en[1])), max(_f(st[2]), _f(en[2]))
        items = [r]
        taken.add(id(r))
        for n in top:
            if not isinstance(n, list) or not n or id(n) in taken or n[0] in ("lib_symbols", "sheet_instances", "symbol_instances",
                                                                              "title_block", "paper", "bus_alias", "rectangle"):
                continue
            if n[0] in ("wire", "bus"):
                pts = _pts(n)
                inside = pts and all(x0 - 0.01 <= x <= x1 + 0.01 and y0 - 0.01 <= y <= y1 + 0.01 for x, y in pts)
            elif _find(n, "at"):
                x, y, _ = _at(n)
                inside = x0 - 0.01 <= x <= x1 + 0.01 and y0 - 0.01 <= y <= y1 + 0.01
            else:
                inside = False
            if inside:
                items.append(n)
                taken.add(id(n))
        units.append({"kind": "block", "items": items, "box": (x0, y0, x1, y1)})
    for n in top:
        if isinstance(n, list) and n and n[0] in ("text", "text_box") and id(n) not in taken:
            units.append({"kind": "text", "items": [n]})
            taken.add(id(n))
    rest = [n for n in top if isinstance(n, list) and n and id(n) not in taken and n[0] in ("symbol", "wire", "bus", "label",
                                                                                            "global_label", "hierarchical_label",
                                                                                            "junction", "no_connect")]
    if rest:
        units.append({"kind": "rest", "items": rest})

    # sheet symbols as big as their pins need; the pins evenly spaced down each side, stubs and labels with them
    for u in units:
        if u["kind"] != "sheet":
            continue
        s = u["node"]
        at, size = _find(s, "at"), _find(s, "size")
        x0, y0, w, h = _f(at[1]), _f(at[2]), _f(size[1]), _f(size[2])
        pins = _findall(s, "pin")
        left = sorted([p for p in pins if abs(_at(p)[0] - x0) < 0.01], key=lambda p: _at(p)[1])
        right = sorted([p for p in pins if abs(_at(p)[0] - (x0 + w)) < 0.01], key=lambda p: _at(p)[1])
        name = next((str(q[2]) for q in _findall(s, "property") if str(q[1]) in ("Sheetname", "Sheet name")), "")
        names_w = max([font.ink_width(str(p[1])) for p in left] or [0]) + max([font.ink_width(str(p[1])) for p in right] or [0])
        nw = _snap(max(25.4, names_w + 10.16, font.ink_width(name) + 2.54), PITCH)
        nh = _snap(max(12.7, (max(len(left), len(right)) + 1) * PITCH + PITCH), PITCH)
        stubs = {id(p): [] for p in pins}
        for p, ln, _ in u.get("stubs", []):
            stubs[id(p)].append(ln)
        attached = {}                                   # pin -> the items that move with it
        for p in pins:
            px, py, _ = _at(p)
            group = []
            for ln in stubs[id(p)]:
                group.append(ln)
                o = [pt for pt in _pts(ln) if _key(pt) != _key((px, py))]
                for it in u["items"]:
                    if it is not ln and it[0] in ("label", "global_label", "hierarchical_label", "junction") and o and \
                            _key(_at(it)[:2]) == _key(o[0]):
                        group.append(it)
            attached[id(p)] = group
        for side, lst in ((0, left), (1, right)):
            for i, p in enumerate(lst):
                px, py, _ = _at(p)
                nx = x0 if side == 0 else x0 + nw
                ny = y0 + PITCH * (i + 1)
                dx, dy = nx - px, ny - py
                if dx or dy:
                    _shift(p, dx, dy)
                    for it in attached[id(p)]:
                        _shift(it, dx, dy)
        size[1], size[2] = nw, nh
        for q in _findall(s, "property"):                # the name just above the box, the file just below it
            qa = _find(q, "at")
            if qa and str(q[1]) in ("Sheetname", "Sheet name"):
                qa[1], qa[2] = _num(x0), _num(y0 - 0.7112)
            elif qa and str(q[1]) in ("Sheetfile", "Sheet file"):
                qa[1], qa[2] = _num(x0), _num(y0 + nh + 0.7112)

    # each unit's page area
    for u in units:
        boxes = []
        for it in u["items"]:
            k = it[0]
            if k == "sheet":
                at, size = _find(it, "at"), _find(it, "size")
                x0, y0, w, h = _f(at[1]), _f(at[2]), _f(size[1]), _f(size[2])
                fw = max([font.ink_width(str(q[2])) for q in _findall(it, "property")] or [0])
                boxes.append((x0, y0 - 2.8, x0 + max(w, fw), y0 + h + 2.8))
            elif k in ("wire", "bus"):
                pts = _pts(it)
                if pts:
                    boxes.append((min(p[0] for p in pts), min(p[1] for p in pts) - 0.2, max(p[0] for p in pts), max(p[1] for p in pts) + 0.2))
            elif k in ("label", "global_label", "hierarchical_label"):
                boxes.append(_label_box(it))
            elif k == "text":
                boxes.append(_text_box(it))
            elif k == "rectangle":
                boxes.append(u.get("box"))
            elif k == "text_box":
                x, y, _ = _at(it)
                sz = _find(it, "size")
                boxes.append((x, y, x + _f(sz[1]), y + _f(sz[2])) if sz else None)
            elif k == "symbol":
                x, y, _ = _at(it)
                boxes.append((x - 2.54, y - 2.54, x + 2.54, y + 2.54))
                for q in _findall(it, "property"):
                    qa = _find(q, "at")
                    hidden = any(isinstance(e, list) and e and e[0] == "hide" and (len(e) < 2 or str(e[1]) == "yes")
                                 for e in (_find(q, "effects") or [])[1:]) or "hide" in [str(e) for e in (_find(q, "effects") or [])]
                    if qa and not hidden and str(q[2]):
                        tw = font.ink_width(str(q[2]))
                        boxes.append((_f(qa[1]) - tw / 2, _f(qa[2]) - 1.0, _f(qa[1]) + tw / 2, _f(qa[2]) + 1.0))
        u["area"] = _union(boxes)

    # order: the sheets in page order, then the blocks, then the texts (as they were, top to bottom, left to right)
    def page_no(s):
        m = re.search(r'\(page "?(\d+)"?\)', sexp.dumps(_find(s, "instances") or []))
        return int(m.group(1)) if m else 999
    sheet_units = sorted([u for u in units if u["kind"] == "sheet"], key=lambda u: page_no(u["node"]))
    others = sorted([u for u in units if u["kind"] != "sheet"], key=lambda u: (u["kind"] == "rest", round(u["area"][1] / 25.4), u["area"][0]))

    def pack(W, H):
        """Each unit's new top-left, row by row, or None if they do not fit on this paper."""
        tb = (W - MARGIN + 5.08 - TITLE[0], H - MARGIN + 5.08 - TITLE[1], W, H)
        spots = []
        for group in (sheet_units, others):
            x, y, row_h = MARGIN, (spots and max(sp[1] + u_["area"][3] - u_["area"][1] for sp, u_ in spots) + GAP_Y + 2.54) or MARGIN, 0
            for u in group:
                w, h = u["area"][2] - u["area"][0], u["area"][3] - u["area"][1]
                for _ in range(2):
                    over_title = x < tb[2] and x + w > tb[0] and y < tb[3] and y + h > tb[1]
                    if (x + w > W - MARGIN or over_title) and x > MARGIN:
                        x, y, row_h = MARGIN, y + row_h + GAP_Y, 0
                        continue
                    break
                if x + w > W - MARGIN or y + h > H - MARGIN or (x < tb[2] and x + w > tb[0] and y < tb[3] and y + h > tb[1]):
                    return None
                spots.append(((x, y), u))
                x += w + GAP_X
                row_h = max(row_h, h)
        return spots

    for paper, W, H in PAPERS:
        spots = pack(W, H)
        if spots:
            break
    else:
        return sexp.dumps(tree) + "\n", {"arranged": False, "why": "does not fit on A1", "split": split}
    for (x, y), u in spots:
        dx, dy = _snap(x - u["area"][0]), _snap(y - u["area"][1])
        for it in u["items"]:
            _shift(it, dx, dy)
    pn = _find(tree, "paper")
    if pn:
        pn[1] = sexp.Q(paper)
    return sexp.dumps(tree) + "\n", {"arranged": True, "paper": paper, "units": len(units), "split": split}


def _uuid_str():
    import uuid
    return str(uuid.uuid4())


# ----------------------------------------------------------------------------- the composed cover
BOX_W, HUB_W = 58.42, 63.5                   # a sheet's box; the middle one
CHANNEL = 20.32                              # between the columns of the diagram
OUTER = 30.48                                # beside a box with labelled stubs on its outer side
ROW_GAP = 15.24                              # between boxes of a column (the next one's name sits in it)
NOTES_W, RAILS_W = 96.52, 88.9               # the columns under the diagram
TEXT_LINE = 2.0955                           # KiCad's line pitch at 1.27 mm
INPUT_WORDS = re.compile(r"USB|POWER|BATT|SUPPLY|INPUT|MAINS|CHARG|SOLAR|DEBUG|SWD|JTAG|PROG|SENSOR|BUTTON|ENCODER", re.I)
HUB_WORDS = re.compile(r"MCU|CPU|SOC|FPGA|PROCESSOR|CONTROL|MAIN|MODULE|ESP32|STM32|RP2040|NRF|RT\d", re.I)


def _wrap(text, width, size=1.27):
    out, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if cur and font.ink_width(t, size) > width:
            out.append(cur)
            cur = w
        else:
            cur = t
    return out + [cur] if cur else out


# what a composed text is, written in its id, so that a cover composed again (a script run twice, KiCad's own save between)
# is read back into its parts instead of being drawn over
MARK = "c07e4000-"
FURNITURE, ABOUT, SAYS, NOTES, NUMBERS = "1", "2", "3", "4", "5"


def _marked(role, name=""):
    import uuid, zlib
    return f"{MARK}{role}{zlib.crc32(name.encode()) & 0xfff:03x}{str(uuid.uuid4())[13:]}"


def _was(node):
    """(role, name's code) of a text this module wrote, else None."""
    u = str((_find(node, "uuid") or ["", ""])[1])
    return (u[9], u[10:13]) if u.startswith(MARK) and len(u) == 36 else None


def _text(s, x, y, size=1.27, bold=False, just="left top", role=FURNITURE, name=""):
    f = ["font", ["size", size, size]] + ([["bold", "yes"]] if bold else [])
    return ["text", sexp.Q(s), ["exclude_from_sim", "no"], ["at", _num(x), _num(y), 0],
            ["effects", f, ["justify", *just.split()]], ["uuid", sexp.Q(_marked(role, name))]]


def _line(name, a, b):
    return ["bus" if name.startswith("{") else "wire", ["pts", ["xy", _num(a[0]), _num(a[1])], ["xy", _num(b[0]), _num(b[1])]],
            ["stroke", ["width", 0], ["type", "default"]], ["uuid", sexp.Q(_uuid_str())]]


def _name_on(name, x, y, left):
    """A label on a line at (x, y): over the line, reading away from the box on its right (left) or left side."""
    return ["label", sexp.Q(name), ["at", _num(x), _num(y), 180 if left else 0],
            ["effects", ["font", ["size", 1.27, 1.27]], ["justify", *(("right", "bottom") if left else ("left", "bottom"))]],
            ["uuid", sexp.Q(_uuid_str())]]


def _prop(sheet, *names):
    return next((q for q in _findall(sheet, "property") if str(q[1]) in names), None)


class _Box:
    """One sheet on the diagram: its symbol, name, page, what it holds, and its pins by name."""

    def __init__(self, node):
        self.node = node
        q = _prop(node, "Sheetname", "Sheet name")
        self.name = str(q[2]) if q else ""
        m = re.search(r'\(page "?([^")]+)"?\)', sexp.dumps(_find(node, "instances") or []))
        self.page = m.group(1) if m else ""
        self.pins = {str(p[1]): p for p in _findall(node, "pin")}
        self.about, self.side, self.y, self.h, self.x, self.w = "", None, 0.0, 0.0, 0.0, BOX_W
        self.right, self.left = [], []           # pin names, top to bottom

    def order(self):
        return (int(self.page) if self.page.isdigit() else 999, self.name)

    def words(self):
        """What the sheet holds, wrapped: (lines, how far in, how far down) -- between its pin names, or under them
        when they leave too little room."""
        wide = lambda ns: max([font.ink_width(n) + 3.81 for n in ns if n] or [0])
        a, b = wide(self.left), wide(self.right)
        room = self.w - 5.08 - a - b
        if room >= 24.0:
            return _wrap(self.about, room), 2.54 + a, 2.0
        last = max([i + 1 for ns in (self.left, self.right) for i, n in enumerate(ns) if n] or [0])
        return _wrap(self.about, self.w - 5.08), 2.54, last * PITCH + 2.0

    def need(self):
        """The least height that holds the pins and the words."""
        n = max(len(self.right), len(self.left))
        lines, _, down = self.words()
        return _snap_up(max((n + 1) * PITCH, down + len(lines) * TEXT_LINE + 2.54, 12.7))


def _snap_up(v, g=PITCH):
    return round(math.ceil(v / g - 1e-6) * g, 4)


def _said(top, names=(), board=""):
    """What stands on the cover, written by the script or by an earlier composing: (texts to replace, {sheet: what it holds},
    notes, what the board is, other texts). names: the sheets'."""
    gone, contents, notes, says, other = [], {}, [], [], []
    codes, rows, nums = {_marked(ABOUT, n)[10:13]: n for n in names}, [], []
    for n in top:
        if not (isinstance(n, list) and n and n[0] == "text"):
            continue
        was = _was(n)
        if was:
            gone.append(n)
            raw = str(n[1]).replace("\\n", "\n")
            if was[0] == ABOUT and was[1] in codes:
                contents[codes[was[1]]] = " ".join(raw.split())
            elif was[0] == SAYS:
                says.append(" ".join(raw.split()))
            elif was[0] == NOTES:
                rows = raw.split("\n")
            elif was[0] == NUMBERS:
                nums = raw.split("\n")
            continue
        t = str(n[1]).replace("\\n", "\n").strip()
        if board and t == board:
            gone.append(n)
            continue
        head = t.split("\n", 1)[0].strip().rstrip(":").upper()
        body = t.split("\n")[1:]
        if head in ("CONTENTS", "SHEETS", "SHEET INDEX"):
            for ln in body:
                m = re.match(r"\s*\d+\s+(.+?):\s+(.*)", ln)
                if m:
                    contents[m.group(1).strip()] = m.group(2).strip()
            gone.append(n)
        elif head in ("NOTES", "GENERAL NOTES"):
            for ln in body:
                m = re.match(r"\s*\d+[.)]\s+(.*)", ln)
                if m:
                    notes.append(m.group(1).strip())
                elif ln.strip() and notes:
                    notes[-1] += " " + ln.strip()
                elif ln.strip():
                    notes.append(ln.strip())
            gone.append(n)
        else:
            other.append(n)
    if rows and not notes:
        for k, ln in enumerate(rows):
            if not notes or k < len(nums) and nums[k].strip():
                notes.append(ln.strip())
            else:
                notes[-1] += " " + ln.strip()
    return gone, contents, notes, says, other


def _title(tree):
    tb = _find(tree, "title_block")
    get = lambda k: str((_find(tb, k) or [k, ""])[1]) if tb else ""
    name = re.sub(r"\s*[-\u2013\u2014:]\s*(cover|root|top( level)?|block diagram)\s*$", "", get("title"), flags=re.I).strip()
    comment = next((str(c[2]) for c in _findall(tb, "comment") if len(c) > 2 and str(c[1]) == "1"), "") if tb else ""
    return name, comment


def _compose(text, rails=()):
    tree = sexp.parse(text)
    top = tree[1:]
    sheets = [_Box(n) for n in top if isinstance(n, list) and n and n[0] == "sheet"]
    if not sheets:
        return text, {"arranged": False, "why": "no sheet symbols"}
    sheets.sort(key=_Box.order)
    links = [n for n in top if isinstance(n, list) and n and n[0] in ("wire", "bus")]
    labels = [n for n in top if isinstance(n, list) and n and n[0] in ("label", "global_label", "hierarchical_label")]
    ends = {_key(_at(p)[:2]) for b in sheets for p in b.pins.values()}

    # the lines and labels at the sheets' pins are drawn anew; anything else on them means the cover has a circuit of its own
    at_pins, reach = [], set(ends)
    grew = True
    while grew:
        grew = False
        for ln in links:
            pts = [_key(p) for p in _pts(ln)]
            if not any(ln is x for x in at_pins) and any(p in reach for p in pts):
                at_pins.append(ln)
                reach |= set(pts)
                grew = True
    names_at = [lb for lb in labels if _key(_at(lb)[:2]) in reach]
    for n in top:
        if isinstance(n, list) and n and n[0] == "symbol":
            lib = str((_find(n, "lib_id") or ["", ""])[1])
            if "MountingHole" in lib and "Pad" not in lib or _find(n, "on_board") is None:
                continue
            x, y, _ = _at(n)
            if any(abs(x - q[0]) < 12.7 and abs(y - q[1]) < 12.7 for q in reach - ends):
                return None                              # a part beside a line from a sheet: too close to call
    for lb in names_at:                                  # a pin tied to a net of another name: the drawing says more than its pins
        p = next((b.pins[str(lb[1])] for b in sheets if str(lb[1]) in b.pins), None)
        if p is None or lb[0] != "label":
            return None
    if any(n[0] in ("junction", "no_connect", "bus_entry") and _key(_at(n)[:2]) in reach for n in top if isinstance(n, list) and n):
        return None

    board, comment = _title(tree)
    gone, contents, notes, says, other = _said(top, [b.name for b in sheets], board)
    for b in sheets:
        a = contents.get(b.name, "")
        b.about = a[:1].upper() + a[1:]
    for n in list(other):                                # a block's title from before: MECHANICAL has its own heading
        if str(n[1]).strip().upper().rstrip(":") in ("MECHANICAL", "MOUNTING", "MOUNTING HOLES", "BLOCK DIAGRAM"):
            gone.append(n)
            other.remove(n)

    # ---- who sits where: the sheet most of the others are joined to in the middle
    of = {}
    for b in sheets:
        for n in b.pins:
            of.setdefault(n, []).append(b)
    joined = {id(b): {id(o) for n in b.pins for o in of[n] if o is not b} for b in sheets}
    hub = None
    if any(joined.values()):
        hub = max(sheets, key=lambda b: (len(joined[id(b)]), bool(HUB_WORDS.search(b.name)), len(b.pins), -b.order()[0]))
        if len(sheets) == 2:                             # a pair reads left to right
            hub = next((b for b in sheets if HUB_WORDS.search(b.name)), sheets[-1])
    left, right, alone = [], [], []
    for b in sheets:
        if b is hub:
            continue
        if hub and id(hub) in joined[id(b)]:
            (left if INPUT_WORDS.search(b.name) and not re.search(r"SENSORS", b.name, re.I) else right).append(b)
        else:
            alone.append(b)
    if hub and not left and len(right) > 2:
        left, right = right[:len(right) // 2], right[len(right) // 2:]
    if hub and not right and len(left) > 2:
        left, right = left[:len(left) // 2], left[len(left) // 2:]
    for b in alone:                                      # joined to nothing here (only supplies): power on the left
        (left if INPUT_WORDS.search(b.name) or len(left) <= len(right) else right).append(b)
    left.sort(key=_Box.order)
    right.sort(key=_Box.order)

    drawn = []                                           # what is added to the page
    straight, stub = [], []                              # (name, box) joined to the middle by a line; the rest by name

    if hub:
        used = set()
        for side, col in (("left", left), ("right", right)):
            for b in col:
                mine = sorted(b.pins, key=lambda n: (not n.startswith("{"), list(b.pins).index(n)))
                on = [n for n in mine if n in hub.pins and n not in used]
                used |= set(on)
                off = [n for n in mine if n not in on]
                b.side = side
                straight += [(n, b) for n in on]
                stub += [(n, b) for n in off]
                if side == "left":
                    b.right, b.left = on, off
                else:
                    b.left, b.right = on, off
        rest = [n for n in hub.pins if n not in used]     # the middle one's pins nobody took a line to
        stub += [(n, hub) for n in rest]
    else:
        rest = []

    many = {n for n, bs in of.items() if len(bs) > 2}

    def size(paper_h):
        """The boxes' heights and places down each column; returns the diagram's height."""
        tops = 0.0
        for side, col in (("left", left), ("right", right)):
            y = 0.0
            for b in col:
                b.h = b.need()
                b.y = y
                y += b.h + ROW_GAP
            tops = max(tops, y - ROW_GAP if col else 0.0)
        if hub:
            hub.left, hub.right = [], []
            for side, col in (("left", left), ("right", right)):       # the middle one's pins level with the boxes' own
                rows = {}
                for b in col:
                    for i, n in enumerate(b.right if side == "left" else b.left):
                        rows[round((b.y + PITCH * (i + 1)) / PITCH)] = n
                extra = rest if side == ("left" if len(left) and not len(right) else "right") else []
                k = max(rows, default=0) + 1
                for n in extra:
                    rows[k] = n
                    k += 1
                setattr(hub, side, [rows.get(i) for i in range(1, max(rows, default=0) + 1)])
            hub.y = 0.0
            hub.h = _snap_up(max(hub.need(), tops))
            tops = max(tops, hub.h)
        return tops

    def layout(box_w, hub_w, channel):
        """(width, height, room left of the diagram for its outer stubs) at these widths."""
        for b in sheets:
            b.w = hub_w if b is hub else box_w
        if not hub:
            return None
        ol = OUTER if any(n for b in left for n in b.left) else 0.0
        cols = ([box_w] if left else []) + [hub_w] + ([box_w] if right else [])
        out = (OUTER if any(n for b in right for n in b.right) else 0.0) + (OUTER if rest and not right else 0)
        return sum(cols) + channel * (len(cols) - 1) + ol + out, size(0), ol

    if not hub:                                          # sheets that share only supplies: cards in page order
        for b in sheets:
            b.w = BOX_W
        per = min((2, 3), key=lambda k: (-(-len(sheets) // k) * k - len(sheets), -k)) if len(sheets) > 1 else 1      # full rows
        if len(sheets) > 9:
            per = 4
        width = per * BOX_W + (per - 1) * 12.7
        dh, y = 0.0, 0.0
        for i in range(0, len(sheets), per):
            row = sheets[i:i + per]
            h = max(max(b.need() for b in row), 17.78)
            for k, b in enumerate(row):
                b.x, b.y, b.h = k * (BOX_W + 12.7), y, h
            y += h + ROW_GAP
        cards = (width, y - ROW_GAP, 0.0)

    # ---- the board's name and what it is
    for n in list(other):
        t = " ".join(str(n[1]).replace("\\n", " ").split())
        x, y, _ = _at(n)
        near = [m for m in top if isinstance(m, list) and m and m[0] == "symbol" and abs(_at(m)[0] - x) < 90 and abs(_at(m)[1] - y) < 25]
        if not says and not near and (not board or len(t) > 25):
            t = re.sub(r"^" + re.escape(board) + r"\s*[:\u2013\u2014-]+\s*", "", t, flags=re.I) if board else t
            says.append(t[:1].upper() + t[1:])
            gone.append(n)
            other.remove(n)
    if not says and comment:
        says.append(comment)

    # ---- the parts on the cover (mounting holes, fiducials): in a row of their own
    parts = [n for n in top if isinstance(n, list) and n and n[0] == "symbol"]
    rects = [n for n in top if isinstance(n, list) and n and n[0] == "rectangle"]
    keep = [n for n in top if isinstance(n, list) and n and n[0] in ("wire", "bus", "label", "global_label", "junction", "no_connect")
            and not any(n is x for x in at_pins + names_at)]
    if keep:                                             # parts wired to one another: that block keeps its drawing
        return None

    for paper, W, H, box_w, channel in [(p, w, h, bw, ch) for p, w, h in PAPERS for bw, ch in ((BOX_W, CHANNEL), (50.8, 15.24))]:
        x0, y0 = MARGIN, MARGIN
        width, dh, outer_l = layout(box_w, box_w + HUB_W - BOX_W, channel) or cards
        head = 6.35 + (len(_wrap(says[0], min(W * 0.62, 190.0), 1.8)) * 3.0 if says else 0) + 10.16
        dy = _snap(y0 + head)
        foot = _snap(dy + dh + 15.24)
        usable = W - 2 * MARGIN
        words = [w for n in notes for w in _wrap(n, NOTES_W - 5.08)]
        nh = (len(words) + 2) * TEXT_LINE if notes else 0.0
        rh = (len(rails) + 3) * TEXT_LINE if rails else 0.0
        ph = 22.86 if parts else 0.0
        # notes on the left, supplies beside them, the mechanical parts beside those when there is room or under the notes
        wide = (NOTES_W + 7.62 if notes else 0) + (RAILS_W + 7.62 if rails else 0)
        beside = wide + len(parts) * 15.24 <= usable and foot + ph <= H - TITLE[1] - 5.08
        low = foot + (max(nh, rh, ph) if beside or not parts else max(nh + 7.62 + ph, rh))
        clear = wide > usable - TITLE[0] + 10.16 and foot + max(rh, 0) > H - TITLE[1] - 5.08
        if width <= usable and low <= H - MARGIN + 2.54 and not clear and dy + dh <= H - TITLE[1] - 5.08:
            break
    else:
        return None

    shift = _snap(MARGIN + max(0.0, (usable - width) / 2))
    if hub:
        x = shift + outer_l
        if left:
            for b in left:
                b.x = x
            x += box_w + channel
        hub.x = x
        x += hub.w + channel
        for b in right:
            b.x = x
    else:
        for b in sheets:
            b.x += shift
    for b in sheets:
        b.x, b.y = _snap(b.x), _snap(b.y + dy)

    # ---- the boxes
    where = {}
    for b in sheets:
        _place(b)
        for side, lst in (("left", b.left), ("right", b.right)):
            for i, n in enumerate(lst):
                if n is None:
                    continue
                p = b.pins[n]
                px, py = b.x + (b.w if side == "right" else 0.0), b.y + PITCH * (i + 1)
                a = _find(p, "at")
                a[1:] = [_num(px), _num(py), 0 if side == "right" else 180]
                j = _find(_find(p, "effects") or [], "justify")
                if j is not None:
                    j[1:] = ["right" if side == "right" else "left"]
                where[(id(b), n)] = (px, py, side)
        lines, right_by, down = b.words()
        if lines:
            drawn.append(_text("\n".join(lines), b.x + right_by, b.y + down, role=ABOUT, name=b.name))
        if b.page:
            drawn.append(_text(b.page, b.x + b.w, b.y - 1.016, 1.5, just="right bottom"))
    for n, b in straight:
        a, c = where[(id(b), n)], where[(id(hub), n)]
        p, q = sorted([(a[0], a[1]), (c[0], c[1])])
        drawn.append(_line(n, p, q))
        if n in many:                                    # it goes on to a third sheet: named on the line, joined by name there
            drawn.append(_name_on(n, p[0] + 1.27, p[1], False))
    for n, b in stub:
        px, py, side = where[(id(b), n)]
        ex = px + (PITCH if side == "right" else -PITCH)
        drawn.append(_line(n, (px, py), (ex, py)))
        drawn.append(_name_on(n, ex, py, side == "left"))

    # ---- the words
    if board:
        drawn.append(_text(board, MARGIN, y0, 4.0, True))
    if says:
        drawn.append(_text("\n".join(_wrap(says[0], min(W * 0.62, 190.0), 1.8)), MARGIN, y0 + 7.62, 1.8, role=SAYS))
    x = MARGIN
    if notes:
        drawn.append(_text("NOTES", x, foot, 1.8, True))
        rows, nums = [], []
        for i, n in enumerate(notes, 1):
            w = _wrap(n, 92.0)
            rows += w
            nums += [f"{i}."] + [""] * (len(w) - 1)
        drawn.append(_text("\n".join(nums), x, foot + 3.81, role=NUMBERS))
        drawn.append(_text("\n".join(rows), x + 5.08, foot + 3.81, role=NOTES))
        x += NOTES_W + 7.62
    if rails:
        drawn.append(_text("SUPPLIES", x, foot, 1.8, True))
        for k, (dx, head_) in enumerate(((0, "Rail"), (27.94, "Volts"), (43.18, "From"))):
            drawn.append(_text("\n".join([head_] + [r[k] for r in rails]), x + dx, foot + 3.81))
        x += RAILS_W + 7.62
    mech = [n for n in other]
    if parts:
        if not beside:
            x, foot = MARGIN, _snap(foot + nh + 7.62)
        drawn.append(_text("MECHANICAL", x, foot, 1.8, True))
        for i, n in enumerate(sorted(parts, key=lambda n: _natural(_ref(n)))):
            ox, oy, _ = _at(n)
            _shift(n, _snap(x + 5.08 + i * 15.24 - ox), _snap(foot + 12.7 - oy))
        for n in mech[:1]:
            nx, ny, _ = _at(n)
            box = _text_box(n)
            _shift(n, _num(x - box[0]), _num(foot + 17.78 - box[1]))
    for n in at_pins + names_at + gone + rects:
        for i, m in enumerate(tree):
            if m is n:
                del tree[i]
                break
    i = next((k for k, m in enumerate(tree) if isinstance(m, list) and m and m[0] in ("sheet_instances", "embedded_fonts")), len(tree))
    tree[i:i] = drawn
    pn = _find(tree, "paper")
    if pn:
        pn[1:] = [sexp.Q(paper)]
    return sexp.dumps(tree) + "\n", {"arranged": True, "composed": True, "paper": paper, "units": len(sheets),
                                     "hub": hub.name if hub else None, "lines": len(straight), "named": len(stub)}


def _ref(sym):
    q = _prop(sym, "Reference")
    return str(q[2]) if q else ""


def _natural(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def _place(b):
    """The sheet symbol where the diagram wants it: its name over it, its file name not shown (the page number is)."""
    at, size = _find(b.node, "at"), _find(b.node, "size")
    at[1:3] = [_num(b.x), _num(b.y)]
    size[1:3] = [_num(b.w), _num(b.h)]
    for q in _findall(b.node, "property"):
        a, e = _find(q, "at"), _find(q, "effects")
        if str(q[1]) in ("Sheetname", "Sheet name"):
            a[1:] = [_num(b.x), _num(b.y - 1.016), 0]
            e[1:] = [["font", ["size", 2, 2], ["bold", "yes"]], ["justify", "left", "bottom"]]
        elif str(q[1]) in ("Sheetfile", "Sheet file"):
            a[1:] = [_num(b.x), _num(b.y + b.h + 0.7112), 0]
            e[1:] = [["font", ["size", 1.27, 1.27]], ["justify", "left", "top"], ["hide", "yes"]]


def rails(project, net=None, limit=12):
    """The supplies as the netlist has them: [(rail, volts, what feeds it)], from the input to the last regulator."""
    from ..checks.context import Context
    from ..checks.power import rail_voltages, _diode_ends
    ctx = Context(project, offline=True)
    nl, grounds = ctx.netlist, ctx.ground_nets()
    from .auto import is_switch_node
    names, volts = {n for n in ctx.power_nets() if not is_switch_node(n)}, rail_voltages(ctx)
    nodes = {}
    for full, ps in nl.nets.items():
        nodes.setdefault(nl.short(full), []).extend(ps)
    val = lambda r: re.split(r"[ (]", str(nl.parts.get(r, {}).get("value") or "").strip())[0]
    say = lambda r: f"{r} {val(r)}".strip()
    letters = lambda r: r.rstrip("0123456789").upper()
    out, prime = {}, set()                                # prime: rails a regulator or a connector feeds
    first = [n for n in names if len(nodes.get(n) or []) >= 2 and n not in grounds]
    for rail in first + first:                            # (twice: a ferrite's side is known once its other side's feed is)
        ps = nodes[rail]
        src, up = None, None
        for r, p in ps:                                   # a regulator's output pin
            if nl.pin_type(r, p) == "power_out" and r[:1] in "UI":
                ins = [nl.short(nl.pin[(r, q)]) for q in nl.pins_of(r) if nl.pin_type(r, q) == "power_in" and (r, q) in nl.pin]
                up = next((n for n in ins if n in names and n not in grounds and n != rail), None)
                src = say(r)
                break
        if not src:
            for r, p in ps:                               # through an inductor from a switching regulator
                if letters(r) == "L" and len(nl.pins_of(r)) == 2:
                    other = next((nl.pin.get((r, q)) for q in nl.pins_of(r) if q != p), None)
                    ic = next((q for q, _ in nl.nets.get(other, []) if q[:1] in "UI"), None) if other and nl.short(other) not in names else None
                    if ic:
                        ins = [nl.short(nl.pin[(ic, q)]) for q in nl.pins_of(ic) if nl.pin_type(ic, q) == "power_in" and (ic, q) in nl.pin]
                        up = next((n for n in ins if n in names and n not in grounds and n != rail), None)
                        src = say(ic)
                        break
        if not src:                                       # a connector, a battery; else a diode, switch or fuse from another rail
            con = sorted({r for r, _ in ps if letters(r) in ("J", "BT", "P", "CN", "X")}, key=_natural)
            outside = lambda n: any(letters(r) in ("J", "BT", "P", "CN", "X") for r, _ in nodes.get(n) or [])
            through = []
            for r, p in ps:
                others = [nl.short(nl.pin[(r, q)]) for q in nl.pins_of(r) if (r, q) in nl.pin and nl.short(nl.pin[(r, q)]) != rail]
                other = next((o for o in others if o not in grounds and (o in names or outside(o))), None)
                if not other:
                    continue
                if letters(r) == "D" and len(nl.pins_of(r)) == 2:
                    ends = _diode_ends(nl, r)
                    if ends and ends[0] != "bidir" and nl.short(str(ends[0])) == rail:
                        through.append((r, other))
                elif letters(r) in ("Q", "F", "FB", "SW", "JP"):
                    through.append((r, other))
            plug = con and any(rail_is_input(nl.pin_name(r, p)) for r, p in ps if r in con)
            both = lambda r, o: letters(r) in ("FB", "F", "JP") and rail not in prime and o not in prime and not rail.startswith(o)
            through = [(r, o) for r, o in through if not both(r, o) or len(nodes.get(o) or []) > len(ps)]
            if through and not (con and rail_is_input(rail)) and not plug:
                src = ", ".join(f"{r} from {o}" for r, o in sorted(set(through))[:2])
                up = through[0][1]
            elif con and (rail_is_input(rail) or plug):
                src = say(con[0])                         # by its name, or the connector's pin says so (USB's VBUS)
        if src and " from " not in src:
            prime.add(rail)
        if src:
            if not [r for r, _ in ps if letters(r) not in ("C", "TP") and not src.startswith(r + " ")]:
                continue                                  # a chip's own regulator with its capacitor: nothing hangs on it
            v = volts.get(rail)
            if v and "," in src and any(volts.get(o) is None for _, o in through):
                v = None                                  # one of its two feeds has no voltage known
            out[rail] = (f"{v:g}" if v else "", src + (f" from {up}" if up and " from " not in src else ""), up)
    order, seen = [], set()

    def add(r):                                           # a rail after the one that feeds it
        if r in seen or r not in out:
            return
        seen.add(r)
        if out[r][2]:
            add(out[r][2])
        order.append(r)
    for r in sorted(out, key=lambda r: (-(float(out[r][0] or 0)), r)):
        add(r)
    fit = lambda s, w: s if font.ink_width(s) <= w else s[:max(4, int(len(s) * w / font.ink_width(s)) - 1)] + "..."
    return [(fit(r, 26.0), out[r][0], fit(out[r][1], RAILS_W - 43.0)) for r in order[:limit]]


def rail_is_input(name):
    return bool(re.search(r"VBUS|BAT|VIN|INPUT|MAINS|^\+?(12|24|48)V", name, re.I))


def apply(project, rows=()):
    """Compose the cover of a project whose hierarchy is drawn already (or whose sheets share only supplies). Written only
    when KiCad reads the same connections from it."""
    from .. import kicad
    from ..netlist import Netlist
    with open(project.sch, encoding="utf-8") as f:
        old = f.read()
    new, rep = arrange(old, rows)
    if not rep.get("arranged") or new == old:
        return rep
    net = lambda: {frozenset(v) for v in _nets(Netlist.load(f)).values()}
    f = os.path.join(project.build, f"{project.stem}.cover.net")
    os.makedirs(project.build, exist_ok=True)
    kicad.netlist(project.sch, f)
    before = net()
    try:
        with open(project.sch, "w", encoding="utf-8") as fh:
            fh.write(new)
        kicad.netlist(project.sch, f)
        same = net() == before
    except Exception:
        same = False
    if not same:
        with open(project.sch, "w", encoding="utf-8") as fh:
            fh.write(old)
        return {"arranged": False, "why": "the composed page read differently in KiCad, so the drawing was left as it was"}
    try:
        os.remove(f)
    except OSError:
        pass
    return rep


def _nets(nl):
    out = {}
    for pin, net in nl.pin.items():
        out.setdefault(net, set()).add(pin)
    return out
