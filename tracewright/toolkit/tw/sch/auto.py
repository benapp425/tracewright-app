"""Schematics laid out by rule: say what connects, and the sheet is drawn the way an engineer draws it.

    from tw.sch import Design, Part, stock
    from tw.sch.auto import Page
    d = Design("Sensor node", title="Sensor node", company="...")
    pw = d.sheet("Power", "power.kicad_sch", "USB-C input and 3.3 V", paper="A4")
    p = Page(d, pw, base=100, catalog=CAT)
    g = p.group("3.3 V REGULATOR")
    u = g.part("LDO", "U")                          # the group's main part
    g.decouple(u, "3", ["C10u"], "+5V")             # capacitors at the pin, the rail on its wire
    g.decouple(u, "2", ["C22u", "C100n"], "+3V3")
    g.power(u, "1", "GND")
    p.layout()                                      # places the groups, draws their blocks
    d.write("hardware/node")                        # labels resolved across sheets, then written

Each group is a titled block. Its first part sits at its origin; each later part goes to the right of
what is drawn. What hangs off a part's pins is asked for in any order and drawn in the order a person
would draw it: short in-line stubs, labels and series parts first, near the pins; then what hangs
down (pull-downs, decoupling, ground) from the lowest pin up, so an upper line reaches further out
and nothing crosses; then what stands up (pull-ups, supplies) from the top pin down. Every candidate
position is checked against everything drawn (bodies, fields, wires, labels, notes) and against
itself, and the first clear one is taken. Supplies point up and ground down.

A signal leaving its group carries a label (nobody runs a wire across the sheet); a signal on more
than one sheet gets a global label, which tw.sch.finish() redraws in the project's schematic style
(sheet pins when hierarchical). What the pages were asked to connect is saved next to the sheets
(.tracewright-nets.json) and finish() checks KiCad's netlist against it.
"""
import copy, math, re
from . import compose, kisch, wires
from .kisch import snap, rot_vec
from .. import font
from .builder import stock, power as power_symbol

P = 2.54
COLUMNS_AREA = 1.25    # a page in columns of signal flow when it takes no more room than this times the rows' layout
GROUNDS = ("GND", "AGND", "DGND", "PGND", "GNDA", "GNDD", "VSS", "EARTH", "CHASSIS")
UP, DOWN, LEFT, RIGHT = (0, -1), (0, 1), (-1, 0), (1, 0)


SWITCH_NODE = re.compile(r"^(V?SW|LX|PH|PHASE|BST|BOOT|CB)(\d*$|\d*_)|_(SW|LX|PH|BST)\d*$", re.I)


def is_switch_node(name):
    """A converter's switch node or its bootstrap: it carries the supply's current (and is declared so for its width), but
    it is a wire to the inductor, never a rail with a supply symbol."""
    return bool(SWITCH_NODE.search(name.rsplit("/", 1)[-1]))


def is_ground(rail):
    r = str(rail).upper()
    return r in GROUNDS or r.startswith("GND") or r.endswith("_GND")


def _is_connector(ref):
    letters = "".join(c for c in ref if c.isalpha()).upper()
    return letters in ("J", "P", "CN", "X", "XS", "XP")


def _dir_name(d):
    return {RIGHT: "right", LEFT: "left", UP: "up", DOWN: "down"}[d]


def _rot_of(d):
    """Label rotation reading away from the pin."""
    return {RIGHT: 0, LEFT: 180, UP: 90, DOWN: 270}[d]


def _add(p, d, k):
    return (snap(p[0] + d[0] * k), snap(p[1] + d[1] * k))


def _hit(a, b, gap=0.0):
    e = gap - 1e-6                                 # boxes that only touch do not hit (69.85 - 2.54 is 67.30999...)
    return a[0] < b[2] + e and b[0] < a[2] + e and a[1] < b[3] + e and b[1] < a[3] + e


BALL = re.compile(r"^[A-Z]{1,2}\d{1,2}$")


def _is_bga(inst):
    """Pins named as balls (A1, P12, AA3): a BGA, whose small capacitors go on the bottom, under it."""
    nums = {str(q["number"]) for q in inst.lib.pins}
    return len(nums) >= 16 and all(BALL.match(n) for n in nums)


def _farads(v):
    """A capacitor's value in farads ("100n", "2u2", "10u 25V"), or None."""
    m = re.match(r"\s*(\d+(?:\.\d+)?)\s*([pnuµ])(\d*)", str(v or ""))
    if not m:
        return None
    x = float(m.group(1) + ("." + m.group(3) if m.group(3) and "." not in m.group(1) else ""))
    return x * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6}[m.group(2)]


_PLAN = None


def _pin_plan():
    """{ref: {pin the script names: pin it is drawn on}} from the project's design/pin-plan.json (tw.pinplan), once."""
    global _PLAN
    if _PLAN is None:
        try:
            from .. import env, pinplan
            _PLAN = pinplan.load(env.project().root)
        except Exception:
            _PLAN = {}
    return _PLAN


def _rail_tag(rq):
    """How a net label is written: "global" for a supply drawn as a label by choice, "rail?" for one drawn as a label for
    lack of room (local if its symbol is on the sheet anyway), None for a signal (global only when it crosses sheets)."""
    r = rq.get("rail")
    return "rail?" if r == "fallback" else "global" if r else None


def _snap_up(v):
    """The grid point at or after v."""
    return snap(math.ceil(round(v / kisch.GRID, 6)) * kisch.GRID)


def _seg_box(a, b):
    return (min(a[0], b[0]) - 0.15, min(a[1], b[1]) - 0.15, max(a[0], b[0]) + 0.15, max(a[1], b[1]) + 0.15)


_CROSS = set()      # nets labelled on another sheet already (their labels are flagged, centred on the wire), set per group


def _label_box(name, pt, d, flag=None):
    """The page area a label covers, as KiCad draws the kind it will be: a global (or hierarchical) label's flag is
    centred on its wire (its text 1.15 mm up, its outline 0.95 mm down as the plot reads it); a local label's text sits
    above its wire, about 1.55 mm up. flag None: by the net (_CROSS). The flag's 2.5 mm used for every label made
    neighbouring pins 2.54 mm apart collide (every other label jogged); a centred box for a local label missed its
    text's top (a value just above it overlapped on the plot)."""
    if flag is None:                                # a label whose kind is not known yet: room for either
        flag = True if name in _CROSS else "either"
    w = font.ink_width(name) + (0.4 if flag is False else 3.4)
    x, y = pt
    h0, h1 = {True: (1.15, 0.95), False: (1.5, 0.0), "either": (1.55, 0.95)}[flag]
    if d == RIGHT:
        return (x, y - h0, x + w, y + h1)
    if d == LEFT:
        return (x - w, y - h0, x, y + h1)
    if d == UP:
        return (x - h0, y - w, x + h1, y)
    return (x - h0, y, x + h1, y + w)


def _text_box(s, at, size=1.27):
    lines = str(s).split("\n")
    a, z = font.ink(s, size)                       # the strokes, from the anchor
    h = len(lines) * size * 1.65
    return (at[0] + a, at[1] - size * 0.3, at[0] + z, at[1] + h)


def _core(b):
    """A label's box as the same kind as its neighbours: labels that touch are written as one kind (Page.emit), so
    two of them never meet as a local label's text above a global label's flag."""
    if abs((b[3] - b[1]) - 2.5) < 0.01:                 # either kind, sideways: the local text's top above the flag's
        return (b[0], b[1] + 0.4, b[2], b[3])
    if abs((b[2] - b[0]) - 2.5) < 0.01:                 # standing
        return (b[0] + 0.4, b[1], b[2], b[3])
    return b


def _near(a, ka, b, kb, gap):
    """Do two drawn things come within `gap`? Texts side by side need a space between them: 0.3 mm read as one run of
    text ("FB201PWR_FLAG", two notes as one line); above each other 0.3 mm is the line spacing."""
    if ka == kb == "label":
        return _hit(_core(a), _core(b), gap)
    if ka == kb == "text":
        rows = min(a[3], b[3]) - max(a[1], b[1])             # on one line: they share at least half a line's height
        if rows >= 0.5 * min(a[3] - a[1], b[3] - b[1]):
            return _hit((a[0] - 0.7, a[1], a[2] + 0.7, a[3]), b, gap)
    return _hit(a, b, gap)


def _gap(k1, k2):
    if "vlane" in (k1, k2):                        # a top or bottom pin's supply, kept for it: no name or body on it
        other = k2 if k1 == "vlane" else k1
        return {"text": 0.0, "label": 0.0, "body": 0.0}.get(other, -99.0)
    if "halo" in (k1, k2):                         # a margin that only text and labels must keep
        other = k2 if k1 == "halo" else k1
        return 0.0 if other in ("text", "label") else -99.0
    if "room" in (k1, k2):                         # kept for a bus drawn later
        return -99.0
    if k1 == "wire" and k2 == "wire":
        return -0.05                               # wires may touch only where they are meant to
    if k1 == k2 == "label":
        return 0.05                                # labels on neighbouring pins, a grid step apart
    if {k1, k2} == {"label", "text"}:
        return 0.1                                 # both boxes hold their text's ink: a hair apart is apart
    if "text" in (k1, k2) or "label" in (k1, k2):
        return 0.3
    return 0.9


class Group:
    """One function on a sheet, drawn in its own coordinates and placed by the page."""

    def __init__(self, page, title):
        self.page, self.title = page, title
        self.ops = []                    # what to draw, in the group's coordinates
        self.boxes = []                  # (kind, box, owner): what is drawn
        self.parts = {}                  # ref -> probe (kisch.Inst, not yet on a sheet)
        self.pending = []                # pin patterns asked for, drawn at the next flush
        self.later = []                  # chains and notes, drawn after the pin patterns
        self.rails = {}                  # rail -> wire segments drawn on it in this block (a later pin of it joins them)

    # ------------------------------------------------------------------ geometry
    def _cat(self, key):
        return self.page.cat[key] if isinstance(key, str) else key

    def _probe(self, key, ref, at, rot=0, unit=1, value=None, fields=None, **flags):
        cat = self._cat(key)
        f = {k: v for k, v in cat.fields.items() if v}
        f.update(fields or {})
        inst = kisch.Inst(self.page.sheet, cat.symbol, ref, value or cat.value, (snap(at[0]), snap(at[1])), rot, unit, f,
                          None, cat.footprint, False, True, True, None)
        inst.ref_at = inst.val_at = None
        inst.hide_value = False
        inst.mirror = flags.get("mirror")
        inst.fields_left = flags.get("fields_left", False)
        inst.fields_above = flags.get("fields_above", False)
        inst.fields_below = flags.get("fields_below", False)
        return inst

    def _two(self, key, ref, p1, direction, value=None, **flags):
        """A two-pin part with pin 1 on p1 and pin 2 toward `direction`."""
        cat = self._cat(key)
        want = {"down": DOWN, "up": UP, "right": RIGHT, "left": LEFT}[direction]
        a = [q for q in cat.symbol.pins if q["number"] == "1"][0]
        b = [q for q in cat.symbol.pins if q["number"] == "2"][0]
        for rot in (0, 90, 180, 270):
            ax, ay = rot_vec(a["x"], -a["y"], rot)
            bx, by = rot_vec(b["x"], -b["y"], rot)
            dx, dy = bx - ax, by - ay
            n = math.hypot(dx, dy)
            if abs(dx / n - want[0]) < 1e-6 and abs(dy / n - want[1]) < 1e-6:
                return self._probe(key, ref, (p1[0] - ax, p1[1] - ay), rot, value=value, **flags)
        raise ValueError(f"{ref}: no rotation puts pin 2 {direction} of pin 1")

    def _part_items(self, inst):
        return [("body", inst.bbox(), inst.ref)] + [("text", b, inst.ref) for b in inst.field_boxes()]

    def _wire_items(self, pts, owner=None):
        """Thin boxes along a wire. Only its first segment, the one leaving the owner's pin, may touch the
        owner's body."""
        out = []
        for i, (a, b) in enumerate(zip(pts, pts[1:])):
            out.append(("wire", (min(a[0], b[0]) - 0.15, min(a[1], b[1]) - 0.15, max(a[0], b[0]) + 0.15,
                                 max(a[1], b[1]) + 0.15), owner if i == 0 else None))
        return out

    def _power_items(self, rail, pt, rot=0):
        lib = stock("power", "PWR_FLAG") if rail == "PWR_FLAG" else power_symbol(rail)
        probe = kisch.Inst(self.page.sheet, lib, "#PWR?", rail, pt, rot, 1, {}, None, "", False, False, False, None)
        probe.ref_at = probe.val_at = None
        probe.hide_value = probe.fields_left = probe.fields_above = probe.fields_below = False
        body, owner = probe.bbox(), "#" + rail + str(pt)
        text = probe.field_boxes()[0] if probe.field_boxes() else body
        out = [("body", body, owner), ("text", text, owner)]
        if int(rot) % 180 == 90:          # turned sideways its bars and name fill the pin pitch: the next pin's text keeps
            out.append(("halo", (body[0], body[1] - 0.4, body[2], body[3] + 0.4), owner))           # off them (a label
            out.append(("halo", (text[0], text[1] - 0.4, text[2], text[3] + 0.4), owner))           # 0.2 mm off looks joined)
        return out

    def _clear(self, items, anchor=None):
        """Would these items land on each other, or on anything drawn? A wire may leave the anchor's body
        (it starts at a pin) and touch the parts of its own pattern where it meets their pins. The candidate is
        checked against itself first: when that fails (self.why_not[0] == "self"), no other place can help."""
        if not self._self_clear(items):
            return False
        for kind, box, owner in items:
            for k2, b2, o2 in self.boxes:
                if k2 == "body" and o2 == anchor:
                    if kind == "wire" and owner == anchor:            # the segment leaving the anchor's pin
                        continue
                    if kind == "body":                                # a symbol on the anchor's pin may meet it
                        if _hit(box, b2, -1.0):
                            self.why_not = (kind, owner, k2, o2)
                            return False
                        continue
                if _near(box, kind, b2, k2, _gap(kind, k2)):
                    self.why_not = (kind, owner, k2, o2)
                    return False
        return True

    def _self_clear(self, items):
        """Do these items (one drawing) keep clear of each other? Texts clear, bodies may meet at pins."""
        for i, (k1, b1, o1) in enumerate(items):
            for k2, b2, o2 in items[i + 1:]:
                if "wire" in (k1, k2):
                    if ("text" in (k1, k2)) and _hit(b1, b2, 0.3):
                        self.why_not = ("self", k1, o1, k2, o2)
                        return False
                    continue
                if o1 == o2 and o1 is not None:
                    continue
                if _near(b1, k1, b2, k2, -1.0 if k1 == k2 == "body" else _gap(k1, k2)):
                    self.why_not = ("self", k1, o1, k2, o2)
                    return False
        return True

    def _take(self, items):
        self.boxes += items

    def _connect(self, net, ref, pin):
        self.page.nets.setdefault(net, set()).add((ref, str(pin)))

    def bbox(self):
        bs = [b for _, b, _ in self.boxes]
        if not bs:
            return (0, 0, 0, 0)
        return (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))

    # ------------------------------------------------------------------ parts
    def part(self, key, prefix, ref=None, value=None, rot=0, unit=1, fields=None, gap=15.24, face="auto"):
        """Place a part: the group's first at its origin, each later one to the right of what is drawn
        (its pin patterns included), clear of everything. face: which way a single-row connector's pins point
        -- "auto" toward the circuit (right when it is the group's first part, left when it comes after
        others), "left", "right", or None to leave the symbol as it is drawn. The symbol is mirrored, not
        turned, so pin 1 stays at the top."""
        self.flush()
        ref = self.page.ref(prefix, ref)
        mirror = self._facing(key, ref, rot, unit, value, fields, face)
        if not self.parts:
            inst = self._probe(key, ref, (0, 0), rot, unit, value, fields, mirror=mirror)
        else:
            probe = self._probe(key, ref, (0, 0), rot, unit, value, fields, mirror=mirror)
            prev = self.parts.get(self.main[-1]) if getattr(self, "main", None) else None
            inst = None
            if prev is not None and prev.lib is probe.lib and prev.unit == unit and prev.rot == rot and \
                    getattr(prev, "mirror", None) == mirror and \
                    len([q for q in probe.lib.pins if q["unit"] in (0, unit)]) >= 3:   # (holes, a series pair: a row)
                # a run of like parts (channels, servo headers):
                inst = self._below(prev, probe, key, ref, rot, unit, value, fields, mirror, gap)   # one under the other
            x = snap(self.bbox()[2] + gap - probe.bbox()[0])
            for k in range(80 if inst is None else 0):
                cand = self._probe(key, ref, (snap(x + k * P), 0), rot, unit, value, fields, mirror=mirror)
                if self._clear(self._part_items(cand)):
                    inst = cand
                    break
            inst = inst or self._probe(key, ref, (x, 0), rot, unit, value, fields, mirror=mirror)
        self._fields_clear_of_pins(inst)
        self.parts[ref] = inst
        self.__dict__.setdefault("main", []).append(ref)          # the block's own parts (not support parts)
        self.ops.append(("part", inst))
        self._take(self._part_items(inst))
        return inst

    def _below(self, prev, probe, key, ref, rot, unit, value, fields, mirror, gap):
        """The next of a run of like parts under the one before, in its column, below everything drawn round it (its
        pins' patterns reach out to either side), the way a person draws repeated channels. None when there is no room."""
        px0, _, px1, _ = prev.bbox()
        reach = 30.0
        col = [b for _, b, _ in self.boxes if b[2] > px0 - reach and b[0] < px1 + reach]
        bottom = max(b[3] for b in col) if col else prev.bbox()[3]
        y = _snap_up(bottom + gap / 3 - probe.bbox()[1])
        for k in range(40):
            cand = self._probe(key, ref, (prev.at[0], snap(y + k * P)), rot, unit, value, fields, mirror=mirror)
            if self._clear(self._part_items(cand)):
                return cand
        return None

    def _facing(self, key, ref, rot, unit, value, fields, face):
        """'y' when a connector must be mirrored to face the way asked (see part), else None."""
        if face is None or not _is_connector(ref) or int(rot) % 360 != 0:
            return None
        probe = self._probe(key, ref, (0, 0), rot, unit, value, fields)
        dirs = {probe.pin_dir(p["number"]) for p in probe.lib.pins if p["unit"] in (0, unit)}
        if len(dirs) != 1 or next(iter(dirs)) not in (LEFT, RIGHT):
            return None                                           # two rows, or pins on several sides: as drawn
        want = RIGHT if face == "right" or (face == "auto" and not self.parts) else LEFT
        return "y" if next(iter(dirs)) != want else None

    def _fields_clear_of_pins(self, inst):
        """Reference and value above the body, moved right of the top pins when they would sit over them
        (a wire from a top pin must not run through the part's own name)."""
        tops = [inst.pin(p["number"])[0] for p in inst.lib.pins if p["unit"] in (0, inst.unit)
                and inst.pin_dir(p["number"]) == UP]
        if not tops:
            return
        boxes = inst.field_boxes()
        if not any(b[0] - 0.8 <= x <= b[2] + 0.8 for x in tops for b in boxes):
            return
        bx0, by0, bx1, by1 = inst.bbox()
        x = snap(max(tops) + 1.27)                            # the usual height, right of the top pins' wires
        inst.ref_at, inst.val_at = (x, snap(by0 - 5.08), "left"), (x, snap(by0 - 2.54), "left")

    # ------------------------------------------------------------------ pin patterns (asked for, drawn at flush)
    def _ask(self, kind, inst, pin, **kw):
        perm = _pin_plan().get(inst.ref)                 # the layout's pin plan (tw.pinplan): this pin's net goes elsewhere
        if perm:
            pin = perm.get(str(pin), str(pin))
            if kw.get("pins"):
                kw["pins"] = [perm.get(str(p), str(p)) for p in kw["pins"]]
        self.pending.append({"kind": kind, "inst": inst, "pin": str(pin), **kw})

    def nc(self, inst, pins):
        for pin in ([pins] if isinstance(pins, (str, int)) else pins):
            self._ask("nc", inst, pin)

    def power(self, inst, pins, rail, flag=False, voltage=None, current=None):
        """A rail at each pin: supplies point up, ground down, on a short stub where the pin does not
        already point that way. flag: a PWR_FLAG where the rail enters the board (connectors). voltage /
        current: what the rail is and carries (the net model: checks, net classes, the app's net list)."""
        if voltage is not None or current is not None:
            self.page.d.net(rail, kind="ground" if is_ground(rail) else "power", voltage=voltage, current=current)
        pins = [pins] if isinstance(pins, (str, int)) else list(pins)
        want = DOWN if is_ground(rail) else UP
        dirs = {inst.pin_dir(p) for p in pins}
        side = len(dirs) == 1 and next(iter(dirs))[1] == 0 and not _is_connector(inst.ref)
        if len(pins) >= 2 and not flag and (all(inst.pin_dir(p) == want for p in pins) or side) and \
                not (self.page.conv.get("supplies") == "labels" and not is_ground(rail)):
            self._ask("power_bar", inst, pins[0], pins=[str(p) for p in pins], rail=rail)      # one symbol on a bar
            return
        for pin in pins:
            self._ask("power", inst, pin, rail=rail, flag=flag)

    def divider(self, top, mid, rkey_top, rkey_bottom, bottom="GND", refs=(None, None), cap=None, cap_ref=None, **attrs):
        """A resistor divider, top to bottom: the `top` rail, a resistor, the tap (a short wire to the `mid` net's
        label), a resistor, and `bottom`. cap: a filter capacitor from the tap to `bottom`, beside the lower
        resistor. attrs: what the mid net is (kind="analog" ...; see tw.netmodel). Drawn after the pin
        patterns; returns the references."""
        refs = (self.page.ref("R", refs[0]), self.page.ref("R", refs[1]))
        cap_ref = self.page.ref("C", cap_ref) if cap else None
        if attrs:
            self.page.d.net(mid, **attrs)
        self.later.append(("divider", top, mid, rkey_top, rkey_bottom, bottom, refs, cap, cap_ref))
        return refs + ((cap_ref,) if cap else ())

    def net(self, inst, pins, name, **attrs):
        """A short stub and a label; several pins of one net are joined and labelled once. attrs: what the
        net is (kind="clock", current=2, pair="USB_D_N", impedance=90 ...; see tw.netmodel)."""
        if attrs:
            self.page.d.net(name, **attrs)
        pins = [pins] if isinstance(pins, (str, int)) else list(pins)
        sides = {}
        for p in pins:                                   # pins facing different ways (a flow-through ESD part's 1 and 6):
            sides.setdefault(inst.pin_dir(p), []).append(str(p))   # each side its own label, never a wire across the body
        for ps in sides.values():
            self._ask("net", inst, ps[0], name=name, pins=ps)

    def decouple(self, inst, pin, caps, rail, refs=None):
        """Capacitors at a power pin, where they are placed: a wire from the pin to the rail symbol, the
        capacitors hanging off it beside the pin, smallest nearest, each to ground. A part with many supply pins (a BGA,
        four or more decoupled pins) has its capacitors in rows beside it instead, one row for each rail (conventions
        `decoupling`: "auto")."""
        refs = [self.page.ref("C", r) for r in refs] if refs else [self.page.ref("C") for _ in caps]
        self.page.n_decouple[inst.ref] = self.page.n_decouple.get(inst.ref, 0) + 1
        self._ask("decouple", inst, pin, caps=list(caps), rail=rail, refs=refs)
        return refs

    def pull(self, inst, pin, key, to, net=None, ref=None, cap=None, cap_ref=None, gnd="GND"):
        """A pull-up (to a rail) or pull-down (to ground) on the pin's line; the line carries `net`'s label
        beyond it. cap: a capacitor from the same line to ground, drawn with it at the pin (an enable's RC delay,
        a reset's filter): pull(u, "EN", "R10k", "+3V3", net="EN", cap="C1u"). Returns the resistor's reference,
        or (resistor, capacitor) with a cap."""
        ref = self.page.ref("R", ref)
        cap_ref = self.page.ref("C", cap_ref) if cap else None
        self._ask("pull", inst, pin, key=key, to=to, net=net, ref=ref, cap=cap, cap_ref=cap_ref, gnd=gnd)
        return (ref, cap_ref) if cap else ref

    def series(self, inst, pin, key, net, ref=None, before=None):
        """A part in line with the pin (series resistor, ferrite): a stub, the part along the pin's
        direction, then `net`'s label. `before` names the pin's side of the part."""
        ref = self.page.ref("R", ref)
        self._ask("series", inst, pin, key=key, net=net, ref=ref, before=before)
        return ref

    def indicator(self, inst, pin, rkey, dkey, refs=(None, None), gnd="GND"):
        """An LED driven from a pin: the pin, a series resistor and the LED in line, then ground."""
        refs = (self.page.ref("R", refs[0]), self.page.ref("D", refs[1]))
        self._ask("indicator", inst, pin, rkey=rkey, dkey=dkey, refs=refs, gnd=gnd)
        return refs

    def crystal(self, inst, pin_a, pin_b, ykey, caps, ref=None, cap_refs=None, gnd="GND"):
        """A crystal on two oscillator pins of one side, with its load capacitors to ground: the crystal
        stands between the two lines, each capacitor runs out from its end of the crystal to ground."""
        ref = self.page.ref("Y", ref)
        cap_refs = [self.page.ref("C", r) for r in cap_refs] if cap_refs else [self.page.ref("C"), self.page.ref("C")]
        self._ask("crystal", inst, pin_a, pins=[str(pin_a), str(pin_b)], ykey=ykey, caps=list(caps), ref=ref,
                  cap_refs=cap_refs, gnd=gnd)
        return ref, cap_refs

    def across(self, inst, pin_a, pin_b, key, nets, taps=None, refs=None):
        """A two-pin part drawn standing across two pins on one side of a chip: a converter's inductor from its switch pin to
        its regulator pin, a termination between the two lines of a pair, a capacitor between two filter pins. nets: the two
        pins' net names, as (name at pin_a, name at pin_b); both lines run on past the part to their names, where chains and
        other pins of the block join them. taps: what hangs from a line to ground past the part, as in chain:
        g.across(u, "9", "7", "L15u", ("RADIO_DCC", "RADIO_VREG"), taps={"RADIO_VREG": [("C470n", "GND")]}).
        Returns the references: the part, then the taps."""
        nets = [str(n) for n in nets]
        hang = [(n, k, to) for n, lst in (taps or {}).items() for k, to in lst]
        for n, k, to in hang:
            if n not in nets or not is_ground(str(to)):
                raise ValueError(f"across: {k} from {n} to {to}: a tap hangs from {nets[0]} or {nets[1]} to ground")
        given = list(refs or [])
        out = [self.page.ref(self._prefix(k), given.pop(0) if given else None) for k in [key] + [k for _, k, _ in hang]]
        self._ask("across", inst, pin_a, pins=[str(pin_a), str(pin_b)], key=key, nets=nets, hang=hang, refs=out)
        return out

    def led(self, rail, rkey, dkey, refs=(None, None), gnd="GND"):
        """A supply, a series resistor and an LED to ground, top to bottom (drawn after the pin patterns)."""
        refs = (self.page.ref("R", refs[0]), self.page.ref("D", refs[1]))
        self.later.append(("led", rail, rkey, dkey, refs, gnd))
        return refs

    def _prefix(self, key):
        """The reference letter of a catalog part, from its symbol (R, C, D, Q, TP ...)."""
        from ..sexp import findall
        r = next((str(q[2]) for q in findall(self._cat(key).symbol.tree, "property") if str(q[1]) == "Reference"), "U")
        return re.sub(r"[^A-Za-z]", "", r) or "U"

    def chain(self, *steps, taps=None, refs=None):
        """A signal's way through two-pin parts, drawn left to right on one line: net, part, net, part, net --
        chain("SNS_N", "R470", "AMP_INN", "R10k", "AMP_OUT"). A supply or ground at an end is its symbol
        (chain("LED_RUN", "R1k", "LED_RUN_A", "LED_G", "GND")). taps: what hangs from a net on the way, {net: [(part, to), ...]}:
        to a supply it stands up, to ground it hangs down, a test point (part, None) sits on the line, another net gets its
        label: taps={"AMP_INP": [("R20k", "+3V3A"), ("R20k", "GND")], "AMP_OUT": [("TP", None)]}. Diodes and LEDs point from the
        start to the end, conduct from a supply and block to ground; "~" before the part turns it round. For filters, feedback,
        LEDs, sense lines, matching networks. Parts side by side between the same two nets go in one step as a list, drawn one
        above the other: chain("RF_A", ["L2n5", "C3p0"], "RF_B"). A chain that starts or ends in the net of a pin drawn in the
        same block runs straight on from that pin (a connector's line through its fuse, the filter in front of an antenna).
        Returns the references: those in line, in order, then the taps."""
        nets, keys = list(steps[0::2]), [list(k) if isinstance(k, (list, tuple)) else [k] for k in steps[1::2]]
        if len(steps) % 2 == 0 or len(steps) < 3:
            raise ValueError("chain: net, part, net (, part, net ...)")
        hang = [(n, k, to) for n, lst in (taps or {}).items() for k, to in lst]
        odd = [n for n, _, _ in hang if n not in nets]
        if odd:
            raise ValueError(f"chain: taps on {odd[0]}, which is not in the chain ({', '.join(nets)})")
        given = list(refs or [])
        out = []
        for k in [k for ks in keys for k in ks] + [k for _, k, _ in hang]:
            out.append(self.page.ref(self._prefix(k.lstrip("~") if isinstance(k, str) else k), given.pop(0) if given else None))
        self.later.append(("chain", nets, keys, hang, out))
        return out

    def bridge_leg(self, high, low, gate_high, gate_low, out, bus, bottom="GND", shunt=None, sense=None, caps=(), refs=None):
        """Half a bridge, top to bottom as everyone draws it: the bus, the high-side MOSFET, the phase (`out`, labelled to the
        right), the low-side MOSFET, a shunt if there is one, ground. high, low: MOSFETs (pins named G, D, S). gate_high,
        gate_low: their nets. shunt: a two-pin resistor, or a four-pin one drawn standing (Device:R_Shunt) with sense=(net at
        its top, net at its bottom). caps: capacitors from the bus to ground beside it. bottom: ground, or the net the low side
        ends in. Returns the references: high, low, the shunt, the capacitors."""
        given = list(refs or [])
        names = [self.page.ref(self._prefix(k), given.pop(0) if given else None) for k in [high, low] + ([shunt] if shunt else []) + list(caps)]
        self.later.append(("leg", high, low, gate_high, gate_low, out, bus, bottom, shunt, sense, list(caps), names))
        return names

    def switcher(self, inst, sw, fb, out, inductor, caps, divider=None, boot=None, diode=None, sw_net=None, fb_net=None, current=None, refs=None):
        """A buck converter's output as data sheets draw it: from the switch pin (`sw`) straight through the inductor to the
        output and its supply symbol, the output capacitors hanging from it, the feedback divider standing at the output with
        its middle wired back underneath to the feedback pin (`fb`). divider: (top, bottom) resistors; None: the pin senses the
        output itself (a fixed-voltage part). boot: (pin, capacitor) from the bootstrap pin to the switch line. diode: the
        catch diode of a converter without its own low side. current: amps, for the switch line's width. The supply side is
        g.decouple(u, vin, [...], "+5V") as for any chip. g.switcher(u, "2", "5", "+3V3", "L1u", ["C22u"], ("R100k", "R22k")).
        Returns the references: the inductor, the capacitors, the divider's two, the bootstrap capacitor, the diode."""
        clean = re.sub(r"\W+", "", str(out).lstrip("+").replace(".", "V")) or "OUT"
        sw_net, fb_net = sw_net or f"SW_{clean}", (fb_net or f"FB_{clean}") if divider else out
        given = list(refs or [])
        keys = [inductor] + list(caps) + list(divider or ()) + ([boot[1]] if boot else []) + ([diode] if diode else [])
        names = [self.page.ref(self._prefix(k), given.pop(0) if given else None) for k in keys]
        if current:
            self.page.d.net(sw_net, kind="power", current=current)
        self._ask("switcher", inst, sw, pins=[sw, fb] + ([boot[0]] if boot else []), fb=str(fb), out=out, inductor=inductor, caps=list(caps),
                  divider=divider, boot=boot, diode=diode, sw_net=sw_net, fb_net=fb_net, refs=names)
        return names

    def note(self, text, near=None, why=None, pin=None):
        """A short note on the sheet, beside what it explains -- near: the part (or its reference; pin: one of its pins)
        -- in plain words an engineer reads at a glance: "Boot straps: IO2, IO8 high", "Vout = 0.8 V x (1 + R1/R2)".
        why: the reasoning, numbers and source, kept off the sheet in the design notes (the app shows it on hover)."""
        self.later.append(("note", text, near.ref if hasattr(near, "ref") else near, why, pin))

    def why(self, near, text, pin=None):
        """The reasoning behind a part, pin or net ("net:EN"), kept off the sheet in the design notes."""
        from .notes import anchor_of
        a = anchor_of(near, pin)
        if a:
            self.page.design_notes.append({"anchor": a, "short": "", "why": str(text), "sheet": self.page.sheet.filename})

    # ------------------------------------------------------------------ drawing the patterns
    def _order(self, rq):
        p = rq["inst"].pin(rq["pin"])
        d = rq["inst"].pin_dir(rq["pin"])
        kind = rq["kind"]
        side = {RIGHT: 0, LEFT: 1, UP: 2, DOWN: 3}[d]
        if kind == "nc":
            return (0, 0, 0)
        if kind == "switcher":                             # it reaches furthest and has one way to be drawn
            return (0, 1, 0)
        if kind in ("crystal", "indicator", "across"):
            return (1, side, p[1] if d[1] == 0 else p[0])
        if kind == "power_bar":
            return (2, side, p[0])
        sideways_ok = kind == "power" and d[1] == 0 and _is_connector(rq["inst"].ref)
        hangs = not sideways_ok and (kind == "decouple" or (kind == "pull" and is_ground(rq["to"])) or
                                     (kind == "power" and is_ground(rq["rail"]) and d != DOWN))
        stands = not sideways_ok and ((kind == "pull" and not is_ground(rq["to"])) or
                                      (kind == "power" and not is_ground(rq["rail"]) and d != UP))
        if not hangs and not stands:
            return (1, side, p[1] if d[1] == 0 else p[0])
        if d[1] != 0:
            return (2, side, p[0])
        return (2 if hangs else 3, side, -p[1] if hangs else p[1])

    def _cross(self):
        """Which nets already have labels on another sheet of the design: theirs will be flagged."""
        _CROSS.clear()
        here = self.page.sheet.filename
        for pg in getattr(self.page.d, "pages", []):
            if pg.sheet.filename != here:
                for g in pg.groups:
                    _CROSS.update(op[1] for op in g.ops if op[0] == "label" and (len(op) < 5 or op[4] != "rail?"))
        _CROSS.update(self.page.d.__dict__.get("_global_rails", ()))

    def flush(self):
        """Draw what was asked for, in order. Every pin still waiting keeps its way out (a short stub's
        worth, reserved) so an earlier pattern cannot wall it in. When a pattern still found no room and was
        drawn aside, the group is drawn again with that pin's whole way out kept clear from the start (its
        label's, its part's or its supply symbol's worth), and the drawing with the fewest patterns aside is kept."""
        self._cross()
        todo, self.pending = self.pending, []
        series = {(id(rq["inst"]), rq["pin"]): rq for rq in todo if rq["kind"] == "series"}
        merged = []
        for rq in todo:                                   # a gate resistor and its pull-down: one drawing
            sq = series.get((id(rq["inst"]), rq["pin"])) if rq["kind"] == "pull" else None
            if sq is not None and "pull" not in sq and rq.get("net") in (None, sq.get("before")) or \
                    (sq is not None and "pull" not in sq and sq.get("before") is None):
                sq["pull"] = rq
                continue
            merged.append(rq)
        for i, rq in enumerate(merged):                    # a big part's decoupling goes in rows: its pin is a supply pin
            if rq["kind"] == "decouple" and self._row_mode(rq["inst"]):
                self._connect(rq["rail"], rq["inst"].ref, rq["pin"])
                for r in rq["refs"]:
                    self._connect(rq["rail"], r, "1")
                    self._connect("GND", r, "2")
                self._queue_row(rq)
                merged[i] = {"kind": "power", "inst": rq["inst"], "pin": rq["pin"], "rail": rq["rail"], "flag": False}
        merged = self._bars(merged)
        todo = sorted(merged, key=self._order)
        start, best, lanes = self._state(), None, set()
        for attempt in range(3):
            if attempt:
                self._restore(start)
            n0 = len(self.page.crowded)
            self._draw_all(todo, lanes)
            aside = self.page.crowded[n0:]
            if best is None or len(aside) < best[0]:
                best = (len(aside), self._state())
            stuck = {m.groups() for m in (re.match(r"(\S+) pin (\S+):", c) for c in aside) if m}
            if not aside or stuck <= lanes:
                break
            lanes |= stuck
        if attempt:
            self._restore(best[1])

    def _bars(self, todo):
        """Supply pins of one rail on one side of a part, asked for one by one: one bar request, drawn as one."""
        if self.page.conv.get("supplies") == "labels":
            return todo
        groups = {}
        for rq in todo:
            if rq["kind"] not in ("power", "power_bar") or rq.get("flag") or _is_connector(rq["inst"].ref):
                continue
            d = rq["inst"].pin_dir(rq["pin"])
            if d[1] == 0 or d == (DOWN if is_ground(rq["rail"]) else UP):
                groups.setdefault((id(rq["inst"]), rq["rail"], d), []).append(rq)
        out, done = [], set()
        for rq in todo:
            key = None
            if rq["kind"] in ("power", "power_bar") and not rq.get("flag") and not _is_connector(rq["inst"].ref):
                key = (id(rq["inst"]), rq["rail"], rq["inst"].pin_dir(rq["pin"]))
            g = groups.get(key) if key else None
            if not g or len(g) < 2 and g[0]["kind"] == "power":
                out.append(rq)
                continue
            if key in done:
                continue
            done.add(key)
            pins = list(dict.fromkeys(p for r in g for p in (r.get("pins") or [r["pin"]])))
            out.append({"kind": "power_bar", "inst": rq["inst"], "pin": pins[0], "pins": pins, "rail": rq["rail"]})
        return out

    def _draw_all(self, todo, lanes):
        keep = {}
        for rq in todo:
            if rq["kind"] == "nc":
                continue
            for pin in rq.get("pins") or [rq["pin"]]:
                p, d = rq["inst"].pin(pin), rq["inst"].pin_dir(pin)
                keep[(rq["inst"].ref, pin)] = [("wire", _seg_box(p, _add(p, d, P)), ("exit", rq["inst"].ref, pin))] + \
                    (self._lane(rq, pin, p, d) if (rq["inst"].ref, pin) in lanes else [])
        self.boxes += [b for bs in keep.values() for b in bs]
        for rq in todo:
            mine = [b for pin in rq.get("pins") or [rq["pin"]] for b in keep.get((rq["inst"].ref, pin), [])]
            self.boxes = [b for b in self.boxes if b not in mine]
            getattr(self, "_draw_" + rq["kind"])(rq)
        self.boxes = [b for b in self.boxes if not (isinstance(b[2], tuple) and b[2][0] in ("exit", "lane"))]

    @staticmethod
    def _lane(rq, pin, p, d):
        """A pin's whole way out: a sideways pin's line as far as its pattern reaches drawn straight (a label's stub
        and text, a series part and its label, an LED's resistor and LED), held as a wire so nothing crosses it or
        sits on it; a top or bottom pin's supply symbol, as wide as its name."""
        kind, tag = rq["kind"], ("lane", rq["inst"].ref, pin)
        label = lambda n: font.ink_width(str(n)) + 3.4 if n else 0
        if d[1] == 0 or kind == "net":
            if kind == "series":
                lead = math.ceil((font.ink_width(rq["before"]) + 2 * P) / P) * P if rq.get("before") else P
                L = lead + 7.62 + P + label(rq.get("net"))
            else:
                L = {"net": P + label(rq.get("name")), "indicator": 3 * P + 2 * 7.62,
                     "pull": 3 * P + label(rq.get("net")),
                     "crystal": P + label(f"{rq['inst'].ref}_{pin}")}.get(kind, 2 * P)    # its label when drawn aside
            return [("wire", _seg_box(_add(p, d, P), _add(p, d, max(2 * P, L))), tag)]
        half = max(1.3, font.ink_width(str(rq.get("rail") or "")) / 2 + 0.3)
        f = _add(p, d, 3 * P if kind == "decouple" else 2 * P)
        return [("vlane", (min(p[0], f[0]) - half, min(p[1], f[1]), max(p[0], f[0]) + half, max(p[1], f[1])), tag)]

    def _state(self):
        return (list(self.ops), list(self.boxes), dict(self.parts), {k: set(v) for k, v in self.page.nets.items()},
                list(self.page.crowded), copy.deepcopy(self.__dict__.get("marks", {})), copy.deepcopy(self.later),
                list(self.page.near), {k: list(v) for k, v in self.rails.items()})

    def _restore(self, st):
        self.ops, self.boxes, self.parts = list(st[0]), list(st[1]), dict(st[2])
        self.page.nets.clear()
        self.page.nets.update({k: set(v) for k, v in st[3].items()})
        self.page.crowded[:] = st[4]
        self.__dict__["marks"] = copy.deepcopy(st[5])
        self.later[:] = copy.deepcopy(st[6])              # what an attempt queued for later goes with it
        self.page.near[:] = st[7]
        self.rails = {k: list(v) for k, v in st[8].items()}

    def _commit(self, ops, items, rail=None):
        for op in ops:
            if op[0] == "part":
                self.parts[op[1].ref] = op[1]
            elif op[0] == "wire" and rail:                 # the rail's own wire: a later pin of it may join it
                self.rails.setdefault(rail, []).extend(zip(op[1], op[1][1:]))
        self.ops += ops
        self._take(items)

    def _join_rail(self, inst, pin, rail):
        """A pin on a rail that already has a wire in this block (a neighbour's decoupling, a supply stub): a short wire
        over to it with a dot where they meet, the way a person ties EN to VIN, instead of a second symbol. True when
        drawn."""
        segs = self.rails.get(rail) or []
        if not segs:
            return False
        p, d = inst.pin(pin), inst.pin_dir(pin)
        eps = 1e-6
        tries = []
        for a, b in segs:
            flat = abs(a[1] - b[1]) < eps
            if not flat and abs(a[0] - b[0]) > eps:
                continue
            for k in range(0, 5):
                e = _add(p, d, k * P) if k else p
                if flat:
                    y = a[1]
                    m = (e[0], y)
                    if d[1] == 0 and (k == 0 or abs(e[1] - y) < eps):
                        continue                              # a sideways pin along the wire: it would lie on it
                    if d[1] != 0 and (k or (y - p[1]) * d[1] <= 0):
                        continue                              # an upright pin reaches it straight, outward only
                    if not (min(a[0], b[0]) - eps <= m[0] <= max(a[0], b[0]) + eps):
                        continue
                else:
                    x = a[0]
                    m = (x, e[1])
                    if d[0] == 0 and (k == 0 or abs(e[0] - x) < eps):
                        continue
                    if d[0] != 0 and (k or (x - p[0]) * d[0] <= 0):
                        continue
                    if not (min(a[1], b[1]) - eps <= m[1] <= max(a[1], b[1]) + eps):
                        continue
                m = (snap(m[0]), snap(m[1]))
                path = [p] + ([e] if k else []) + [m]
                L = sum(abs(q[0] - r[0]) + abs(q[1] - r[1]) for q, r in zip(path, path[1:]))
                if L < eps or L > 6 * P:
                    continue
                tries.append((L, path, (a, b)))
        for L, path, seg in sorted(tries, key=lambda t: t[0]):
            items = self._wire_items(path, inst.ref)
            saved = self.boxes
            self.boxes = [bx for bx in self.boxes if not (bx[0] == "wire" and bx[1] == _seg_box(*seg))]
            ok = self._clear(items, anchor=inst.ref)
            self.boxes = saved
            if ok:
                self._commit([("wire", path), ("junction", path[-1])], items, rail=rail)
                return True
        return False

    def _draw_nc(self, rq):
        x, y = rq["inst"].pin(rq["pin"])
        self.ops.append(("nc", (x, y)))
        self.boxes.append(("body", (x - 0.8, y - 0.8, x + 0.8, y + 0.8), rq["inst"].ref))   # its X: notes and labels keep off

    def _draw_power(self, rq):
        inst, pin, rail, flag = rq["inst"], rq["pin"], rq["rail"], rq["flag"]
        if self.page.conv.get("supplies") == "labels" and not is_ground(rail):
            self._draw_net({"inst": inst, "pin": pin, "name": rail, "pins": [pin], "rail": True})
            return
        self._connect(rail, inst.ref, pin)
        p, d = inst.pin(pin), inst.pin_dir(pin)
        if not flag and not _is_connector(inst.ref) and self._join_rail(inst, pin, rail):
            return
        want = DOWN if is_ground(rail) else UP
        side_rot = None
        if d[1] == 0 and _is_connector(inst.ref):                  # at a connector pin the symbol points out
            side_rot = (270 if d == LEFT else 90) if is_ground(rail) else (90 if d == LEFT else 270)
        tries = []
        if side_rot is not None and not flag:                      # upright where the pins around leave room, as drawn
            tries += [([p, _add(p, d, L)], 0) for L in (P, 2 * P)]   # by hand; sideways only where they do not
        for L in ((2 * P, 3 * P, 4 * P, 5 * P, 6 * P, 7 * P, 8 * P) if flag else (0.0, P, 2 * P, 3 * P, 4 * P, 5 * P, 6 * P)):
            if d == want:
                tries.append(([p, _add(p, d, L)] if L else [p], 0))
            elif d[1] == 0:
                if side_rot is not None:
                    tries.append(([p, _add(p, d, L or P)], side_rot))
                tries.append(([p, _add(p, d, L or P)], 0))
            else:                                                  # pointing the wrong way: out, over, the symbol
                a = _add(p, d, P)
                for side in (RIGHT, LEFT):
                    tries.append(([p, a, _add(a, side, 2 * P + L)], 0))
        for pts, rot in tries:
            end = pts[-1]
            base = self._power_items(rail, end, rot) + (self._wire_items(pts, inst.ref) if len(pts) > 1 else [])
            spots = [None]
            if flag and len(pts) > 1:                              # the flag on the stub, clear of the part and the rail
                L = abs(end[0] - p[0]) + abs(end[1] - p[1])
                vert = abs(end[0] - p[0]) < 1e-6                   # on an upright stub the flag stands sideways, off it
                spots = [(_add(p, d, k * P), frot) for k in range(max(1, int(round(L / P)) - 2), 0, -1)
                         for frot in ((90, 270) if vert else (0,))]
            for spot in spots:
                fpt, frot = spot if spot else (None, 0)
                items = base + (self._power_items("PWR_FLAG", fpt, frot) if fpt else [])
                if self._clear(items, anchor=inst.ref):
                    ops = ([("wire", pts)] if len(pts) > 1 else []) + [("power", rail, end, rot)]
                    if fpt:
                        ops.append(("flag", fpt, frot))
                    self._commit(ops, items, rail=rail)
                    return
        # global where it must be: a local label joins the supply only on a sheet that has its symbol too (VIN_5V was
        # cut off); local where the sheet has it (GND on a connector: a global label's flag ran into the next pin's label)
        self._draw_net({"inst": inst, "pin": pin, "name": rail, "pins": [pin], "rail": "fallback"}, record=False)
        self.page.crowded.append(f"{inst.ref} pin {pin}: {rail} as a label (no room for its symbol) {getattr(self, 'why_not', '')}")

    def _draw_power_bar(self, rq):
        """Several pins of one rail on one side: a stub from each, a bar joining them, one rail symbol on it
        (pins that do not line up, or no room: a symbol at each)."""
        inst, rail, pins = rq["inst"], rq["rail"], rq["pins"]
        d = inst.pin_dir(pins[0])
        at = {}                                          # stacked pins (one point in the symbol) are joined there
        for p in pins:
            at.setdefault(tuple(round(c, 3) for c in inst.pin(p)), p)
        if len(at) == 1:                                 # all on one point: one symbol (a bar of no length left the
            self._draw_power({"inst": inst, "pin": pins[0], "rail": rail, "flag": False})   # symbol on nothing)
            for pin in pins[1:]:
                self._connect(rail, inst.ref, pin)
            return
        if d[1] == 0 and self._draw_side_bar(inst, rail, pins, [inst.pin(p) for p in at.values()], d):
            return
        pts = sorted((inst.pin(p) for p in at.values()), key=lambda q: q[0])
        if d[1] == 0 or len({round(q[1], 3) for q in pts}) != 1:
            for pin in pins:
                self._draw_power({"inst": inst, "pin": pin, "rail": rail, "flag": False})
            return
        for L in (P, 2 * P, 3 * P):
            ends = [_add(q, d, L) for q in pts]
            # the symbol on the bar between the middle two stubs, never on a stub's end (four wires would meet)
            k = (len(ends) - 1) // 2
            mid_x = snap((ends[k][0] + ends[k + 1][0]) / 2)
            if any(abs(mid_x - e[0]) < 1e-6 for e in ends):
                mid_x = snap(ends[k][0] + 1.27)
            sym = (mid_x, ends[0][1])
            stubs = [[q, e] for q, e in zip(pts, ends)]
            bar = [ends[0], ends[-1]]
            items = [it for s_ in stubs for it in self._wire_items(s_, inst.ref)] + self._wire_items(bar)
            items += self._power_items(rail, sym, 0)
            if self._clear(items, anchor=inst.ref):
                ops = [("wire", s_) for s_ in stubs] + [("wire", bar), ("power", rail, sym, 0)]
                joins = {tuple(e) for e in ends[1:-1]}                     # stubs meeting the bar mid-way: T joints
                if mid_x not in (ends[0][0], ends[-1][0]):
                    joins.add(sym)
                ops += [("junction", j) for j in sorted(joins)]
                self._commit(ops, items, rail=rail)
                for pin in pins:
                    self._connect(rail, inst.ref, pin)
                return
        for pin in pins:
            self._draw_power({"inst": inst, "pin": pin, "rail": rail, "flag": False})

    def _draw_side_bar(self, inst, rail, pins, pts, d):
        """Supply pins down one side of a chip: a stub from each to a bar running down beside them, the rail's symbol at
        the bar's top (ground: its bottom), the way a reference design ties a chip's VDD pins together. True when drawn."""
        pts = sorted(pts, key=lambda q: q[1])
        if len({round(q[0], 3) for q in pts}) != 1:
            return False
        up = not is_ground(rail)
        for L in (P, 2 * P, 3 * P):
            bx = snap(pts[0][0] + d[0] * L)
            ends = [(bx, q[1]) for q in pts]
            tip = (bx, snap(ends[0][1] - P)) if up else (bx, snap(ends[-1][1] + P))
            bar = [tip, ends[-1]] if up else [ends[0], tip]
            stubs = [[q, e] for q, e in zip(pts, ends)]
            items = [it for s_ in stubs for it in self._wire_items(s_, inst.ref)] + self._wire_items(bar)
            items += self._power_items(rail, tip, 0)
            if self._clear(items, anchor=inst.ref):
                corner = ends[-1] if up else ends[0]               # the far stub turns into the bar: no dot there
                ops = [("wire", s_) for s_ in stubs] + [("wire", bar), ("power", rail, tip, 0)]
                ops += [("junction", e) for e in ends if e != corner]
                self._commit(ops, items, rail=rail)
                for pin in pins:
                    self._connect(rail, inst.ref, pin)
                return True
        return False

    def _mark(self, name, pt, d, owner, boxes):
        """Remember where a net's label was drawn in this group, so a later pin of the net can be wired to it."""
        self.__dict__.setdefault("marks", {}).setdefault(name, []).append({"pt": pt, "d": d, "owner": owner, "boxes": boxes})

    def _wire_to_mark(self, inst, pin, name, reach=40.0):
        """A pin whose net is already labelled in this group, on another part: a short orthogonal wire to that
        label's end, the way a person joins neighbours, when it runs clear of everything (and not over the
        label). True when drawn."""
        marks = (self.__dict__.get("marks") or {}).get(name) or []
        p, d = inst.pin(pin), inst.pin_dir(pin)
        marks = sorted((m for m in marks if m["owner"] != inst.ref),
                       key=lambda m: abs(m["pt"][0] - p[0]) + abs(m["pt"][1] - p[1]))
        for m in marks:
            mx, my = m["pt"]
            if abs(mx - p[0]) + abs(my - p[1]) > reach:
                continue
            md = m["d"]
            if d == (-md[0], -md[1]) and abs((p[1] - my) if md[1] == 0 else (p[0] - mx)) < 1e-6 and \
                    ((mx - p[0]) * d[0] + (my - p[1]) * d[1]) >= font.ink_width(name) + P:       # face to face on one line: straight
                items = self._wire_items([p, (mx, my)], inst.ref)                                # on, under the name
                saved = self.boxes
                self.boxes = [b for b in self.boxes if b not in m["boxes"]]
                ok = self._clear(items, anchor=inst.ref)
                self.boxes = saved
                if ok:
                    self._commit([("wire", [p, (mx, my)])], items)
                    m["joined"] = m.get("joined", 0) + 1
                    self.__dict__.setdefault("nodes", set()).add((name, m["pt"]))
                    return True
            # the label's own text, less the bit where the wire meets it
            lab = [b for b in m["boxes"] if b[0] == "label"]
            keep = [b for b in m["boxes"] if b[0] != "label"]
            shrunk = [("label", (bx[0] + 0.6 * max(md[0], 0), bx[1] + 0.6 * max(md[1], 0), bx[2] + 0.6 * min(md[0], 0),
                                 bx[3] + 0.6 * min(md[1], 0)), None) for _, bx, _ in lab]
            for L in (P, 2 * P, 3 * P):
                e = _add(p, d, L)
                paths = [[p, e, (mx, my)]] if abs(e[0] - mx) < 1e-6 or abs(e[1] - my) < 1e-6 else \
                    [[p, e, (mx, e[1]), (mx, my)], [p, e, (e[0], my), (mx, my)]]
                for path in paths:
                    pts = [path[0]]
                    for q in path[1:]:
                        if q != pts[-1]:
                            pts.append((snap(q[0]), snap(q[1])))
                    if len(pts) < 2:
                        continue
                    last = (pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1])
                    if last[0] * md[0] + last[1] * md[1] < 0:     # coming in from the label's side: it would run over it
                        continue
                    items = self._wire_items(pts, inst.ref)
                    saved = self.boxes
                    self.boxes = [b for b in self.boxes if b not in m["boxes"]] + shrunk
                    ok = self._clear(items, anchor=inst.ref)
                    self.boxes = saved
                    if ok:
                        self._commit([("wire", pts)], items)
                        m["joined"] = m.get("joined", 0) + 1
                        if m["joined"] == 2:                    # three wires meet at the label: a dot
                            self.ops.append(("junction", m["pt"]))
                        return True
        return False

    def _draw_net(self, rq, record=True):
        inst, name, pins = rq["inst"], rq["name"], rq["pins"]
        if rq.get("rail") is True:                         # a supply drawn as a label by choice: a global label
            _CROSS.add(name)
            self.page.d.__dict__.setdefault("_global_rails", set()).add(name)
        if record:
            for pin in pins:
                self._connect(name, inst.ref, pin)
        d = inst.pin_dir(pins[0])
        pts = [inst.pin(pin) for pin in pins]
        if record and len(pins) == 1 and not rq.get("rail") and self._wire_to_mark(inst, pins[0], name):
            return
        for L in ((2 * P, P, 3 * P, 4 * P, 6 * P, 8 * P) if len(pins) == 1 else (P, 2 * P, 3 * P, 4 * P, 6 * P, 8 * P)):
            if len(pins) == 1:                             # a label at the end of a 5 mm stub, a column down the side
                end = _add(pts[0], d, L)
                ops = [("wire", [pts[0], end]), ("label", name, end, d) + (_rail_tag(rq),)]
                items = self._wire_items([pts[0], end], inst.ref) + [("label", _label_box(name, end, d), None)]
            else:                                                  # stubs to a common line, joined, one label beyond
                reach = max(q[0] * d[0] + q[1] * d[1] for q in pts) + L
                ends = [((reach * d[0]) if d[0] else q[0], (reach * d[1]) if d[1] else q[1]) for q in pts]
                ends = [(snap(e[0]), snap(e[1])) for e in ends]
                ops, items = [], []
                for q, e in zip(pts, ends):
                    ops.append(("wire", [q, e]))
                    items += self._wire_items([q, e], inst.ref)
                ends.sort()
                ops.append(("wire", [ends[0], ends[-1]]))
                items += self._wire_items([ends[0], ends[-1]], inst.ref)
                ops += [("junction", e) for e in ends[1:-1]]
                mid = ends[0] if d[1] == 0 else ends[0]
                out = _add(mid, d, P)
                ops += [("junction", mid), ("wire", [mid, out]), ("label", name, out, d)]
                items += self._wire_items([mid, out], inst.ref) + [("label", _label_box(name, out, d), None)]
            if self._clear(items, anchor=inst.ref):
                self._commit(ops, items)
                if record and not rq.get("rail"):
                    lab = [op for op in ops if op[0] == "label"][-1]
                    self._mark(name, lab[2], lab[3], inst.ref, [it for it in items if it[0] == "label"] +
                               [it for it in items if it[0] == "wire"][-1:])
                return
        if len(pins) == 1:                                  # longer stubs first: past what crowds the pin
            for L in (10 * P, 12 * P, 16 * P, 20 * P):
                end = _add(pts[0], d, L)
                ops = [("wire", [pts[0], end]), ("label", name, end, d) + (_rail_tag(rq),)]
                items = self._wire_items([pts[0], end], inst.ref) + [("label", _label_box(name, end, d), None)]
                if self._clear(items, anchor=inst.ref):
                    self._commit(ops, items)
                    return
        if len(pins) == 1 and d[1] == 0:                   # out, down (or up) to a clear row, then the label
            p = pts[0]
            for vdir in (DOWN, UP):
                for a in (P, 2 * P, 3 * P, 4 * P, 5 * P, 7 * P, 9 * P):
                    for b in range(1, 20):
                        c2 = _add(_add(p, d, a), vdir, b * P)
                        for L in (P, 2 * P, 3 * P, 5 * P):
                            path = [p, _add(p, d, a), c2, _add(c2, d, L)]
                            items = self._wire_items(path, inst.ref) + [("label", _label_box(name, path[-1], d), None)]
                            if self._clear(items, anchor=inst.ref):
                                self._commit([("wire", path), ("label", name, path[-1], d) + (_rail_tag(rq),)], items)
                                return
        # nowhere clear: each pin carries the label itself (no wire, so it cannot touch another net)
        for q in pts:
            self._commit([("label", name, q, d)], [("label", _label_box(name, q, d), None)])
        self.page.crowded.append(f"{inst.ref} pin {pins[0]}: {name} label on the pin (crowded)")

    def _draw_decouple(self, rq):
        inst, pin, caps, rail, refs = rq["inst"], rq["pin"], rq["caps"], rq["rail"], rq["refs"]
        self._connect(rail, inst.ref, pin)
        for r in refs:
            self._connect(rail, r, "1")
            self._connect("GND", r, "2")
        p, d = inst.pin(pin), inst.pin_dir(pin)
        if self._row_mode(inst):                                   # together, beside the part: one row for each rail
            self._queue_row(rq)
            self._draw_power({"inst": inst, "pin": pin, "rail": rail, "flag": False})
            return
        for pitch in (7.62, 10.16, 12.7, 15.24):
            if d[0] == 0:
                cands = ((reach, side) for reach in range(2, 13) for side in (LEFT, RIGHT))
                plans = (self._decouple_v(inst, p, d, r * P, side, caps, rail, refs, pitch) for r, side in cands)
            else:
                plans = (self._decouple_h(inst, p, d, r * P, caps, rail, refs, pitch) for r in range(2, 17))
            for ops, items in plans:
                if self._clear(items, anchor=inst.ref):
                    self._commit(ops, items, rail=rail)
                    if _is_bga(inst):                              # at the ball on the sheet, under the BGA on the board
                        self._keep_near(inst, [pin], refs, 3.0, caps)
                    return
        # no room at the pin: the rail at the pin, the capacitors on it aside, joined by the rail's name
        self._draw_power({"inst": inst, "pin": pin, "rail": rail, "flag": False})
        self._aside_caps(caps, refs, rail, f"near {inst.ref} pin {pin}")
        self._keep_near(inst, [pin], refs, 3.0, caps)
        if self.page.conv.get("decoupling") == "at_pin":             # by part ("auto"), a row beside it is a way it draws
            self.page.crowded.append(f"{inst.ref} pin {pin}: decoupling drawn beside the part")

    def _row_mode(self, inst):
        mode = self.page.conv.get("decoupling")
        if mode == "auto":                                         # rows only where the pins are too many to draw at
            mode = "row" if _is_bga(inst) or self.page.n_decouple.get(inst.ref, 0) >= 4 else "at_pin"
        return mode == "row"

    def _queue_row(self, rq):
        """A pin's capacitors into its part's row for the rail, drawn after the group's own parts."""
        inst, pin, caps, rail, refs = rq["inst"], rq["pin"], rq["caps"], rq["rail"], rq["refs"]
        row = next((it for it in self.later if it[0] == "caps" and it[4] == inst.ref and it[3] == rail), None)
        if row:
            row[1].extend(caps)
            row[2].extend(refs)
            row[5].extend([str(pin)] * len(caps))
        else:
            self.later.append(("caps", list(caps), list(refs), rail, inst.ref, [str(pin)] * len(caps)))
        self._keep_near(inst, [pin], refs, 3.0, caps)

    def _cap_down(self, key, ref, top):
        c = self._two(key, ref, top, "down")
        g = c.pin("2")
        return c, [("part", c), ("power", "GND", g, 0)], self._part_items(c) + self._power_items("GND", g)

    def _decouple_v(self, inst, p, d, reach, side, caps, rail, refs, pitch):
        yb = _add(p, d, reach)
        end = _add(yb, side, pitch * len(caps))
        if d == UP:
            top = _add(p, d, reach + 2 * P)
            ops = [("wire", [p, top]), ("power", rail, top, 0), ("wire", [yb, end]), ("junction", yb)]
            items = self._wire_items([p, top], inst.ref) + self._power_items(rail, top, 0)
        else:                                  # a supply pin facing down: the rail's symbol at the far end, pointing up
            tip = _add(end, side, P)
            ops = [("wire", [p, yb]), ("wire", [yb, tip]), ("power", rail, tip, 0)]
            items = self._wire_items([p, yb], inst.ref) + self._power_items(rail, tip, 0)
            end = tip
        items += self._wire_items([yb, end], inst.ref)
        for i, key in enumerate(caps):
            x = _add(yb, side, pitch * (i + 1))
            c, o, it = self._cap_down(key, refs[i], x)
            ops += o
            items += it
            if i < len(caps) - 1 or d != UP:
                ops.append(("junction", x))
        return ops, items

    def _decouple_h(self, inst, p, d, reach, caps, rail, refs, pitch):
        end = _add(p, d, reach + pitch * (len(caps) - 1))
        tip = _add(end, d, P)
        ops = [("wire", [p, tip])]
        items = self._wire_items([p, tip], inst.ref)
        for i, key in enumerate(caps):
            x = _add(p, d, reach + pitch * i)
            c, o, it = self._cap_down(key, refs[i], x)
            ops += o + [("junction", x)]
            items += it
        ops.append(("power", rail, tip, 0))
        items += self._power_items(rail, tip)
        return ops, items

    def _draw_pull(self, rq):
        inst, pin, key, to, net, ref = rq["inst"], rq["pin"], rq["key"], rq["to"], rq["net"], rq["ref"]
        cap, cap_ref, gnd = rq.get("cap"), rq.get("cap_ref"), rq.get("gnd") or "GND"
        p, d = inst.pin(pin), inst.pin_dir(pin)
        down = is_ground(to)
        name = net or f"{inst.ref}_{pin}"
        self._connect(name, inst.ref, pin)
        for reach in [k * P for k in range(2, 17)]:
          for stub in (0.0, P):                            # the supply right on the part's pin, or a short wire away
            for tail, roomy in [(k * P, True) for k in ((1, 2, 3, 4, 5) if not cap else (3, 4, 5, 6))] + \
                    [(k * P, False) for k in ((1, 2) if not cap else (3, 4))]:
                t = _add(p, d, reach)
                end = _add(t, d, tail)
                sides = [None] if d[1] == 0 else [RIGHT, LEFT]
                if cap and d[1] != 0:
                    sides = []                             # an RC on a vertical pin: drawn below, beside the part
                for side in sides:
                    if d[1] == 0:
                        r = self._two(key, ref, t, "down") if down else self._two(key, ref, (t[0], snap(t[1] - 7.62)), "down")
                        joint, railp = ("1", "2") if down else ("2", "1")
                        extra = []
                    else:
                        r = self._two(key, ref, _add(t, side, P), _dir_name(side))
                        joint, railp = "1", "2"
                        extra = [[t, r.pin("1")]]
                    rp = r.pin(railp)
                    sym = _add(rp, ((DOWN if down else UP) if d[1] == 0 else side), stub) if stub else rp
                    if stub:
                        extra = extra + [[rp, sym]]
                    ops = [("wire", [p, end])] + [("wire", w) for w in extra] + [("junction", t), ("part", r), ("power", to, sym, 0)]
                    items = self._wire_items([p, end], inst.ref) + self._part_items(r) + self._power_items(to, sym)
                    for w in extra:
                        items += self._wire_items(w, ref)
                    if cap:                                # the capacitor from the same line down to ground, a step on
                        ct = _add(t, d, P) if not down else _add(t, d, 2 * P)    # (two T's, never a four-way joint)
                        c = self._two(cap, cap_ref, ct, "down")
                        ops += [("part", c), ("power", gnd, c.pin("2"), 0)] + ([("junction", ct)] if ct != t else [])
                        items += self._part_items(c) + self._power_items(gnd, c.pin("2"))
                    if net:
                        lb = _label_box(name, end, d)
                        if roomy and any(_hit(lb, b, 0.7) for k, b, _ in items if k == "text"):
                            continue                       # the name clear of the part's value, not just off its ink
                        ops.append(("label", name, end, d))
                        items.append(("label", lb, None))
                    elif roomy and tail > 2 * P:
                        continue
                    if self._clear(items, anchor=inst.ref):
                        self._commit(ops, items)
                        self._connect(name, ref, joint)
                        self._connect(to, ref, railp)
                        if cap:
                            self._connect(name, cap_ref, "1")
                            self._connect(gnd, cap_ref, "2")
                        return
        if not cap and d[1] == 0 and self._dogleg_pull(inst, p, d, key, ref, to, net, name):
            return
        # no room on the line: its label at the pin, the resistor aside with the same label (and its capacitor)
        self._draw_net({"inst": inst, "pin": pin, "name": name, "pins": [pin]}, record=False)
        self._aside_pull(key, ref, to, name, f"near {inst.ref} pin {pin}")
        if cap:
            self._aside_rc_cap(cap, cap_ref, name, gnd, f"near {inst.ref} pin {pin}")
        self._keep_near(inst, [pin], [ref] + ([cap_ref] if cap else []), 5.0)
        self.page.crowded.append(f"{inst.ref} pin {pin}: {ref}{' and ' + cap_ref if cap else ''} drawn beside the part {getattr(self, 'why_not', '')}")

    def _aside_rc_cap(self, key, ref, name, gnd, where=None):
        """An RC's capacitor where there was no room at the pin: from a label of the line down to ground."""
        def make(x, y):
            lab = (x, y)                                      # the line's label, a short wire down to the capacitor
            c = self._two(key, ref, _add(lab, DOWN, P), "down")
            ops = [("label", name, lab, UP), ("wire", [lab, c.pin("1")]), ("part", c), ("power", gnd, c.pin("2"), 0)]
            items = ([("label", _label_box(name, lab, UP), None)] + self._wire_items([lab, c.pin("1")], ref) + self._part_items(c)
                     + self._power_items(gnd, c.pin("2")))
            return ops, items
        self._commit(*self._free_spot(self._beside(make, where), stack="rc"))
        self._connect(name, ref, "1")
        self._connect(gnd, ref, "2")

    def _dogleg_pull(self, inst, p, d, key, ref, to, net, name):
        """Out a little, down (or up) past the other pins' lines, then out to the resistor: the escape a
        person draws for the bottom (or top) pin of a busy side."""
        down = is_ground(to)
        for vdir in (DOWN, UP):
            for a in (P, 2 * P, 3 * P, 4 * P):
                for b in range(1, 10):
                    for reach in range(2, 17):
                        c1 = _add(p, d, a)
                        c2 = _add(c1, vdir, b * P)
                        t = _add(c2, d, reach * P)
                        r = self._two(key, ref, t, "down") if down else self._two(key, ref, (t[0], snap(t[1] - 7.62)), "down")
                        texts = [bx for k, bx, _ in self._part_items(r) if k == "text"]
                        end = next((e for e in (_add(t, d, k * P) for k in range(1, 6)) if not net or
                                    not any(_hit(_label_box(name, e, d), bx, 0.7) for bx in texts)), _add(t, d, P))
                        joint, railp = ("1", "2") if down else ("2", "1")
                        rp = r.pin(railp)
                        path = [p, c1, c2, end]
                        ops = [("wire", path), ("junction", t), ("part", r), ("power", to, rp, 0)]
                        items = self._wire_items(path, inst.ref) + self._part_items(r) + self._power_items(to, rp)
                        if net:
                            ops.append(("label", name, end, d))
                            items.append(("label", _label_box(name, end, d), None))
                        if self._clear(items, anchor=inst.ref):
                            self._commit(ops, items)
                            self._connect(name, ref, joint)
                            self._connect(to, ref, railp)
                            return True
        return False

    def _dogleg_series(self, inst, p, d, key, ref, net, before):
        """Out, down (or up) to a clear row, then out through the part: how a person clears a busy row."""
        for vdir in (DOWN, UP):
            for a in (P, 2 * P, 3 * P, 4 * P, 5 * P):
                for b in range(1, 10):
                    for lead in range(2, 13):
                        c1 = _add(p, d, a)
                        c2 = _add(c1, vdir, b * P)
                        s0 = _add(c2, d, lead * P)
                        r = self._two(key, ref, s0, _dir_name(d))
                        end = _add(r.pin("2"), d, P)
                        path = [p, c1, c2, s0]
                        ops = [("wire", path), ("part", r), ("wire", [r.pin("2"), end]), ("label", net, end, d)]
                        items = self._wire_items(path, inst.ref) + self._part_items(r) + self._wire_items([r.pin("2"), end], ref)
                        items.append(("label", _label_box(net, end, d), None))
                        if before:
                            lp = _add(c2, d, 1.27)
                            if lead * P < font.ink_width(before) + 2.54:
                                continue
                            ops.append(("llabel", before, lp, d))
                            items.append(("label", _label_box(before, lp, d, flag=False), None))
                        if self._clear(items, anchor=inst.ref):
                            self._commit(ops, items)
                            return True
        return False

    def _draw_series(self, rq):
        pq = rq.get("pull")
        if pq is not None:
            if self._draw_series_pull(rq, pq):
                return
            rest = dict(rq)
            rest.pop("pull")
            self._draw_series(rest)
            self._draw_pull(pq)
            return
        inst, pin, key, net, ref, before = rq["inst"], rq["pin"], rq["key"], rq["net"], rq["ref"], rq["before"]
        p, d = inst.pin(pin), inst.pin_dir(pin)
        near = before or f"{inst.ref}_{pin}"
        self._connect(near, inst.ref, pin)
        self._connect(near, ref, "1")
        self._connect(net, ref, "2")
        leads = sorted({math.ceil(((font.ink_width(before) + 2 * P) if before else P) / P) * P} | {k * P for k in range(1, 17)})
        if before:
            leads = [l for l in leads if l >= math.ceil((font.ink_width(before) + 2 * P) / P) * P]
        for lead in leads:
            a = _add(p, d, lead)
            r = self._two(key, ref, a, _dir_name(d))
            b = r.pin("2")
            end = _add(b, d, P)
            ops = [("wire", [p, a]), ("part", r), ("wire", [b, end]), ("label", net, end, d)]
            items = self._wire_items([p, a], inst.ref) + self._part_items(r) + self._wire_items([b, end], ref)
            items.append(("label", _label_box(net, end, d), None))
            if before:
                lp = _add(p, d, 1.27)
                ops.append(("llabel", before, lp, d))
                items.append(("label", _label_box(before, lp, d, flag=False), None))
            if self._clear(items, anchor=inst.ref):
                self._commit(ops, items)
                return
        if d[1] == 0 and self._dogleg_series(inst, p, d, key, ref, net, before):
            return
        # no room in line: the pin's side labelled, the part aside between the two labels
        self._draw_net({"inst": inst, "pin": pin, "name": near, "pins": [pin]}, record=False)
        self._aside_series(key, ref, near, net, f"near {inst.ref} pin {pin}")
        self._keep_near(inst, [pin], [ref], 5.0)
        self.page.crowded.append(f"{inst.ref} pin {pin}: {ref} drawn beside the part {getattr(self, 'why_not', '')}")

    def _draw_series_pull(self, rq, pq):
        """A part in line with the pin and a pull on the same line, the way a gate is drawn: the pin, a
        junction with the pull-down (or pull-up) hanging from it, then the series part and its net."""
        inst, pin, key, net, ref = rq["inst"], rq["pin"], rq["key"], rq["net"], rq["ref"]
        before = rq["before"] or pq.get("net")
        pkey, pref, to = pq["key"], pq["ref"], pq["to"]
        p, d = inst.pin(pin), inst.pin_dir(pin)
        down = is_ground(to)
        near = before or f"{inst.ref}_{pin}"
        first = math.ceil(((font.ink_width(before) + 2 * P) if before else 2 * P) / P) * P
        for reach in [first + k * P for k in range(0, 10)]:
            t = _add(p, d, reach)
            for lead in (2 * P, 3 * P, 4 * P):
                a = _add(t, d, lead)
                r = self._two(key, ref, a, _dir_name(d))
                b = r.pin("2")
                end = _add(b, d, P)
                sides = [None] if d[1] == 0 else [RIGHT, LEFT]
                for side in sides:
                    if d[1] == 0:                           # a horizontal line: the pull hangs below (or stands above)
                        q = self._two(pkey, pref, t, "down") if down else self._two(pkey, pref, (t[0], snap(t[1] - 7.62)), "down")
                        joint, railp = ("1", "2") if down else ("2", "1")
                        extra = []
                    else:                                   # a vertical line: the pull goes out sideways
                        q = self._two(pkey, pref, _add(t, side, P), _dir_name(side))
                        joint, railp = "1", "2"
                        extra = [[t, q.pin("1")]]
                    rp = q.pin(railp)
                    ops = [("wire", [p, a]), ("junction", t), ("part", r), ("wire", [b, end]), ("label", net, end, d),
                           ("part", q), ("power", to, rp, 0)] + [("wire", w) for w in extra]
                    items = self._wire_items([p, a], inst.ref) + self._part_items(r) + self._wire_items([b, end], ref)
                    items.append(("label", _label_box(net, end, d), None))
                    items += self._part_items(q) + self._power_items(to, rp)
                    for w in extra:
                        items += self._wire_items(w, pref)
                    if before:
                        lp = _add(p, d, 1.27)
                        ops.append(("llabel", before, lp, d))
                        items.append(("label", _label_box(before, lp, d, flag=False), None))
                    if self._clear(items, anchor=inst.ref):
                        self._commit(ops, items)
                        self._connect(near, inst.ref, pin)
                        self._connect(near, ref, "1")
                        self._connect(net, ref, "2")
                        self._connect(near, pref, joint)
                        self._connect(to, pref, railp)
                        return True
        return False

    def _indicator_chain(self, rq, start, d):
        """The resistor and the LED in line from `start` along d, anode toward the resistor, then ground."""
        rref, dref = rq["refs"]
        r = self._two(rq["rkey"], rref, start, _dir_name(d))
        anode = _add(r.pin("2"), d, P)
        led = self._two(rq["dkey"], dref, _add(anode, d, 7.62), _dir_name((-d[0], -d[1])))
        k = led.pin("1")
        end = _add(k, d, P)
        ops = [("part", r), ("wire", [r.pin("2"), led.pin("2")]), ("part", led), ("wire", [k, end]), ("power", rq["gnd"], end, 0)]
        items = self._part_items(r) + self._wire_items([r.pin("2"), led.pin("2")], rref)
        items += self._part_items(led) + self._wire_items([k, end], dref) + self._power_items(rq["gnd"], end)
        return ops, items

    def _draw_indicator(self, rq):
        inst, pin, (rref, dref), gnd = rq["inst"], rq["pin"], rq["refs"], rq["gnd"]
        p, d = inst.pin(pin), inst.pin_dir(pin)
        a_net, k_net = f"{inst.ref}_{pin}", f"{rref}_{dref}"
        self._connect(a_net, inst.ref, pin)
        self._connect(a_net, rref, "1")
        self._connect(k_net, rref, "2")
        self._connect(k_net, dref, "2")
        self._connect(gnd, dref, "1")
        if d[1] != 0:
            self.page.crowded.append(f"{inst.ref} pin {pin}: indicator needs a sideways pin")
        paths = [[p, _add(p, d, lead * P)] for lead in range(1, 14)]
        if d[1] == 0:                          # out, down (or up) to a clear row, then out through the pair
            paths += [[p, c1, c2, _add(c2, d, lead * P)] for vdir in (DOWN, UP) for a in (P, 2 * P, 3 * P, 4 * P, 5 * P)
                      for c1 in [_add(p, d, a)] for b in range(1, 10) for c2 in [_add(c1, vdir, b * P)] for lead in range(2, 13)]
        for path in paths:
            ops, items = self._indicator_chain(rq, path[-1], d)
            if self._clear(self._wire_items(path, inst.ref) + items, anchor=inst.ref):
                self._commit([("wire", path)] + ops, self._wire_items(path, inst.ref) + items)
                return
        # no room in line: the pin labelled, the resistor and LED aside from the same label
        self._draw_net({"inst": inst, "pin": pin, "name": a_net, "pins": [pin]}, record=False)

        def make(x, y):
            a, s0 = (x, y), _add((x, y), RIGHT, P)
            ops, items = self._indicator_chain(rq, s0, RIGHT)
            return ([("wire", [a, s0]), ("label", a_net, a, LEFT)] + ops,
                    self._wire_items([a, s0], rref) + [("label", _label_box(a_net, a, LEFT), None)] + items)
        self._commit(*self._free_spot(self._beside(make, f"near {inst.ref} pin {pin}"), stack="indicator"))
        self.page.crowded.append(f"{inst.ref} pin {pin}: indicator drawn beside the part")

    def _crystal_plan(self, rq, top, bot, d, reach, owner):
        """The crystal standing between the two lines `reach` pitches out along d, each load capacitor out from its
        end to ground: (ops, items)."""
        ref, (c1, c2), gnd = rq["ref"], rq["cap_refs"], rq["gnd"]
        x = snap(max(top[0] * d[0], bot[0] * d[0]) * d[0] + d[0] * reach * P)
        mid = snap((top[1] + bot[1]) / 2)
        ytop, ybot = snap(mid - 3.81), snap(mid + 3.81)
        y = self._two(rq["ykey"], ref, (x, ytop), "down")
        nt, nb = y.pin("1"), y.pin("2")
        xj = snap(x - d[0] * 2 * P)                      # the lines jog before the crystal, then meet its pins
        ops = [("wire", [top, (xj, top[1]), (xj, nt[1]), nt]) if top[1] != nt[1] else ("wire", [top, nt]),
               ("wire", [bot, (xj, bot[1]), (xj, nb[1]), nb]) if bot[1] != nb[1] else ("wire", [bot, nb]), ("part", y)]
        lines = self._wire_items(ops[0][1], owner) + self._wire_items(ops[1][1], owner)
        caps = []
        for node, cref, key, where in ((nt, c1, rq["caps"][0], "fields_above"), (nb, c2, rq["caps"][1], "fields_below")):
            c = self._two(key, cref, _add(node, d, P), _dir_name(d), **{where: True})
            g = _add(c.pin("2"), d, P)
            ops += [("wire", [node, c.pin("1")]), ("junction", node), ("part", c), ("wire", [c.pin("2"), g]), ("power", gnd, g, 0)]
            caps += self._wire_items([node, c.pin("1")], ref) + self._part_items(c) + self._wire_items([c.pin("2"), g], cref)
            caps += self._power_items(gnd, g)
        # name above, value below, centred; when one reaches a capacitor's text (a long value: "24MHz 8pF"), it starts
        # at the crystal and runs away from the capacitors
        edge, away = snap(x + d[0] * 2.54), ("left" if d[0] < 0 else "right")
        above, below = snap(ytop - 3.81), snap(ybot + 3.81)
        lower, higher = snap(below + 2 * P), snap(above - 2 * P)            # past the capacitors' own text
        for y.ref_at, y.val_at in (((x, above, None), (x, below, None)), ((x, above, None), (edge, below, away)),
                                   ((edge, above, away), (edge, below, away)), ((x, above, None), (x, lower, None)),
                                   ((x, higher, None), (x, lower, None)), ((edge, higher, away), (edge, lower, away))):
            items = lines + self._part_items(y) + caps
            if self._self_clear(items):
                break
        return ops, items

    def _draw_crystal(self, rq):
        inst, (pa, pb), gnd = rq["inst"], rq["pins"], rq["gnd"]
        a, b = inst.pin(pa), inst.pin(pb)
        d = inst.pin_dir(pa)
        if d[1] != 0 or inst.pin_dir(pb) != d:
            self.page.crowded.append(f"{inst.ref}: crystal pins must be on one side")
            return
        top, bot = (a, b) if a[1] < b[1] else (b, a)
        tpin, bpin = (pa, pb) if a[1] < b[1] else (pb, pa)
        tn, bn = f"{inst.ref}_{tpin}", f"{inst.ref}_{bpin}"
        ref, (c1, c2) = rq["ref"], rq["cap_refs"]
        for n, r_, q in ((tn, inst.ref, tpin), (bn, inst.ref, bpin), (tn, ref, "1"), (bn, ref, "2"), (tn, c1, "1"), (bn, c2, "1"),
                         (gnd, c1, "2"), (gnd, c2, "2")):
            self._connect(n, r_, q)
        for reach in range(3, 16):
            ops, items = self._crystal_plan(rq, top, bot, d, reach, inst.ref)
            if self._clear(items, anchor=inst.ref):
                self._commit(ops, items)
                return
        # no room beside the pins: each pin labelled, the crystal and its capacitors aside between the two labels
        self._draw_net({"inst": inst, "pin": tpin, "name": tn, "pins": [tpin]}, record=False)
        self._draw_net({"inst": inst, "pin": bpin, "name": bn, "pins": [bpin]}, record=False)

        def make(x, y):
            t, b_ = (x, y), (x, snap(y + 7.62))
            ops, items = self._crystal_plan(rq, t, b_, RIGHT, 3, None)
            return (ops + [("label", tn, t, LEFT), ("label", bn, b_, LEFT)],
                    items + [("label", _label_box(tn, t, LEFT), None), ("label", _label_box(bn, b_, LEFT), None)])
        self._commit(*self._free_spot(self._beside(make, f"near {inst.ref} pins {tpin}, {bpin}")))
        self._keep_near(inst, [tpin, bpin], [ref, c1, c2], 5.0)
        self.page.crowded.append(f"{inst.ref}: crystal drawn beside the part {getattr(self, 'why_not', '')}")

    def _draw_across(self, rq):
        inst, (pa, pb), key, ref = rq["inst"], rq["pins"], rq["key"], rq["refs"][0]
        d = inst.pin_dir(pa)
        name = dict(zip((pa, pb), rq["nets"]))
        if inst.pin(pa)[1] > inst.pin(pb)[1]:
            pa, pb = pb, pa
        top, bot = inst.pin(pa), inst.pin(pb)
        hang = {pin: [(k, to, r) for (n, k, to), r in zip(rq["hang"], rq["refs"][1:]) if n == name[pin]] for pin in (pa, pb)}
        for pin, own in ((pa, "1"), (pb, "2")):
            self._connect(name[pin], inst.ref, pin)
            self._connect(name[pin], ref, own)
            for k, to, r in hang[pin]:
                self._connect(name[pin], r, "1")
                self._connect(to, r, "2")

        def plan(reach, step, shift):
            x = snap(top[0] + d[0] * reach * P)
            L = abs(self._two(key, ref, (0, 0), "down").pin("2")[1])
            span = snap(L + P)                                               # room for its two texts between the lines
            fits = bot[1] - top[1] >= span                                   # the lines stay where they are when it fits between
            ya = top[1] if fits else snap((top[1] + bot[1]) / 2 - span / 2 + shift * P)
            yb = bot[1] if fits else snap(ya + span)
            part = self._two(key, ref, (x, snap(ya + (yb - ya - L) / 2)), "down")
            side = part.bbox()[2] + 0.8 if d[0] > 0 else part.bbox()[0] - 0.8
            cy, way = (ya + yb) / 2, "left" if d[0] > 0 else "right"
            part.ref_at, part.val_at = (side, snap(cy) - 1.27, way), (side, snap(cy) + 1.27, way)
            ops, items = [("part", part)], self._part_items(part)
            beyond = x                                                       # the upper line's taps start past the lower line's name
            for pin, at, y, q in ((pb, bot, yb, part.pin("2")), (pa, top, ya, part.pin("1"))):
                xj = snap(x - d[0] * 2 * P)                                  # past the neighbours' names, then apart
                xs = [snap(beyond + d[0] * (2 + i * step) * P) for i in range(len(hang[pin]))]
                e = ((xs[-1] if xs else x) + d[0] * P, y)
                e = (snap(e[0]), y)
                path = [at, (xj, at[1]), (xj, y), e] if y != at[1] else [at, e]
                ops += [("wire", path), ("label", name[pin], e, d), ("junction", (x, y))]
                box = _label_box(name[pin], e, d)
                items += self._wire_items(path, inst.ref) + [("label", box, None)]
                if q != (x, y):
                    ops.append(("wire", [(x, y), q]))
                    items += self._wire_items([(x, y), q], ref)
                for (k, to, r), tx in zip(hang[pin], xs):
                    c = self._two(k, r, (tx, snap(y + P)), "down")
                    ops += [("wire", [(tx, y), c.pin("1")]), ("part", c), ("junction", (tx, y)), ("power", to, c.pin("2"), 0)]
                    items += self._wire_items([(tx, y), c.pin("1")], r) + self._part_items(c) + self._power_items(to, c.pin("2"))
                if pin == pb:
                    ends = [box] + [i[1] for i in items if hang[pb]]
                    beyond = max(b[2] for b in ends) if d[0] > 0 else min(b[0] for b in ends)
                    beyond = _snap_up(beyond) if d[0] > 0 else -_snap_up(-beyond)
            return ops, items
        if d[1] == 0 and inst.pin_dir(pb) == d:
            # wider when a value reaches the next capacitor; up or down a little when a neighbour's part is in the way
            for step, shift, reach in [(s, k, r) for s in (5, 6, 7) for k in (0, 1, -1, 2, -2, 3, -3, 5, -5) for r in range(3, 14)]:
                ops, items = plan(reach, step, shift)
                if not self._clear(items, anchor=inst.ref):
                    continue
                self._commit(ops, items)
                for op in [op for op in ops if op[0] == "label"]:
                    box = _label_box(op[1], op[2], op[3])
                    self._mark(op[1], op[2], op[3], inst.ref, [i for i in items if i[0] == "label" and i[1] == box])
                return
        for pin in (pa, pb):                                                 # no room there: named at the pins, the part aside
            self._draw_net({"inst": inst, "pin": pin, "name": name[pin], "pins": [pin]}, record=False)
        where = f"near {inst.ref} pins {pa}, {pb}"
        if rq["hang"]:                                                       # with its capacitors, as one line
            self.later.append(("chain", [name[pa], name[pb]], [[key]], rq["hang"], rq["refs"]))
        else:
            self._aside_series(key, ref, name[pa], name[pb], where=where)
        self._keep_near(inst, [pa, pb], [ref], 5.0)
        self.page.crowded.append(f"{inst.ref}: {ref} across pins {pa} and {pb} drawn beside the part {getattr(self, 'why_not', '')}")

    # ------------------------------------------------------------------ parts drawn aside (a label at each end)
    def _beside(self, make, where):
        """A drawing set aside from the pin it serves, with a line under it saying which pin ("near U1 pin P12"):
        joined to the pin only by a net's name, nothing else on the sheet says where its parts belong."""
        if not where:
            return make

        def made(x, y):
            ops, items = make(x, y)
            at = (snap(min(b[0] for _, b, _ in items)), _snap_up(max(b[3] for _, b, _ in items) + 1.27))
            return ops + [("text", where, at)], items + [("text", _text_box(where, at), None)]
        return made

    def _keep_near(self, inst, pins, refs, max_mm, caps=None):
        """The layout keeps parts drawn aside at their pin (a placement constraint, rewritten each run). Under a BGA the
        small capacitors (2.2 uF and less) go on the bottom, beside their ball's via: there is no room on top. Beside
        another small part (a thermistor's filter, a divider's capacitor) the sheet's neighbours need not be the board's."""
        if re.match(r"^(R|RT|TH|RV|C|L|FB|F|D|LED)\d", inst.ref):
            return
        bga = _is_bga(inst)
        bottom = bga and _project_limit("assembly_sides") != "top only"
        for i, r in enumerate(refs):
            where = ", ".join(str(p) for p in pins)
            self.page.near.append({"kind": "near", "ref": r, "to": f"{inst.ref}.{pins[0]}", "max_mm": max_mm,
                                   "why": (f"under {inst.ref} (BGA), beside ball {where}'s via" if bga else
                                           f"drawn beside {inst.ref} on the schematic, for pin {where}")})
            f = _farads(self._cat(caps[i]).value) if bottom and caps and i < len(caps) else None
            if f is not None and f <= 2.2e-6:
                self.page.near.append({"kind": "side", "ref": r, "side": "B",
                                       "why": f"decoupling for {inst.ref} ball {where}: on the bottom, under the BGA"})

    WIDE = 240.0        # mm: drawings set aside go right of the block's parts until it is this wide, then on shelves below

    def _free_spot(self, make, strict=False, stack=None):
        """stack: drawings of one kind set aside (LEDs, buttons, pull-ups) go one under the other, the way a person
        draws a column of them, when there is room under the last one."""
        calls = []

        def rec(x, y):
            calls.append((x, y))
            return make(x, y)
        got = self._stacked(rec, stack) if stack else None
        if got is None:
            got = self._free_spot_any(rec, strict)
        if got is not None and stack and calls:          # the next of its kind goes under this one
            x, y = calls[-1]
            items = got[1]
            top = min(b[1] for _, b, _ in items) - y
            self.__dict__.setdefault("_stack", {})[stack] = (x, _snap_up(max(b[3] for _, b, _ in items) - top + P))
        return got

    def _stacked(self, make, stack):
        last = self.__dict__.get("_stack", {}).get(stack)
        if not last:
            return None
        x, y0 = last
        for k in range(0, 12):
            ops, items = make(x, snap(y0 + k * P))
            if self._clear(items):
                return ops, items
        return None

    def _free_spot_any(self, make, strict=False):
        """Where make(x, y) -> (ops, items) is clear: right of what is drawn, at the top, while the block stays within
        WIDE (or its parts' own width); then the first gap on the shelves below, right of the parts, top to bottom and
        left to right; then below everything. A BGA's supplies, each with its capacitors aside, used to run off the
        paper in one row (660 mm). None when the drawing lands on itself and `strict`: no place can help."""
        bb = self.bbox()
        ops, items = make(0.0, 0.0)
        if not self._self_clear(items):
            return None if strict else make(snap(bb[2] + 12.7), snap(bb[1]))
        u = (min(b[0] for _, b, _ in items), min(b[1] for _, b, _ in items),       # its reach from (x, y)
             max(b[2] for _, b, _ in items), max(b[3] for _, b, _ in items))
        parts = [self.parts[r].bbox() for r in getattr(self, "main", []) if r in self.parts]
        px1 = max(b[2] for b in parts) if parts else bb[0]
        right = bb[0] + max(self.WIDE, px1 - bb[0] + 40.0, u[2] - u[0] + 20.0)
        top = snap(bb[1] + 2 * P)
        for col in range(0, 120):                                   # right of everything, at the top
            x = snap(bb[2] + 7.62 + col * P)
            if x + u[2] > right:
                break
            ops, items = make(x, top)
            if self._clear(items):
                return ops, items
        g, boxes = 0.9, [b for _, b, _ in self.boxes]               # 0.9: the widest gap two kinds must keep
        y = snap(bb[1] - u[1])
        while y + u[1] <= bb[3]:                                    # shelves: each row's first gap right of the parts
            lo, hi = y + u[1] - g, y + u[3] + g
            spans = sorted((b[0] - g, b[2] + g) for b in boxes if b[1] < hi and b[3] > lo)
            x = _snap_up(px1 + 7.62 - u[0])
            while True:
                for a, b_ in spans:
                    if b_ <= x + u[0]:
                        continue
                    if a >= x + u[2]:
                        break
                    x = _snap_up(b_ - u[0])
                if x + u[2] > right:
                    break
                ops, items = make(x, y)
                if self._clear(items):
                    return ops, items
                x = snap(x + P)                                     # a hair too close after all: on along the row
            y = snap(y + P)
        for col in range(0, 120):                                   # below everything
            ops, items = make(snap(bb[0] + col * 2 * P), snap(bb[3] + 5.08 - u[1]))
            if self._clear(items):
                return ops, items
        return None if strict else make(snap(bb[2] + 12.7), snap(bb[1]))

    def _aside_pull(self, key, ref, to, name, where=None):
        down = is_ground(to)

        def make(x, y):
            top = (x, y)
            r = self._two(key, ref, _add(top, DOWN, P), "down")
            ops = [("part", r), ("wire", [top, r.pin("1")])]
            items = self._part_items(r) + self._wire_items([top, r.pin("1")], ref)
            if down:                                          # the net's label on top, ground below
                ops += [("label", name, top, UP), ("power", to, r.pin("2"), 0)]
                items += [("label", _label_box(name, top, UP), None)] + self._power_items(to, r.pin("2"))
            else:                                             # the rail on top, the net's label below
                bot = _add(r.pin("2"), DOWN, P)
                ops = [("part", r), ("power", to, r.pin("1"), 0), ("wire", [r.pin("2"), bot]), ("label", name, bot, DOWN)]
                items = self._part_items(r) + self._power_items(to, r.pin("1")) + self._wire_items([r.pin("2"), bot], ref)
                items.append(("label", _label_box(name, bot, DOWN), None))
            return ops, items
        self._commit(*self._free_spot(self._beside(make, where), stack=f"pull:{to}"))
        self._connect(name, ref, "1" if down else "2")
        self._connect(to, ref, "2" if down else "1")

    def _aside_series(self, key, ref, near, net, where=None):
        def make(x, y):
            a = (x, y)
            r = self._two(key, ref, _add(a, RIGHT, P), "right")
            b = _add(r.pin("2"), RIGHT, P)
            ops = [("wire", [a, r.pin("1")]), ("part", r), ("wire", [r.pin("2"), b]), ("label", near, a, LEFT), ("label", net, b, RIGHT)]
            items = self._wire_items([a, r.pin("1")], ref) + self._part_items(r) + self._wire_items([r.pin("2"), b], ref)
            items += [("label", _label_box(near, a, LEFT), None), ("label", _label_box(net, b, RIGHT), None)]
            return ops, items
        self._commit(*self._free_spot(self._beside(make, where), stack="series"))

    ROW_CAPS = 8        # capacitors in one row; more go in the rows under it

    def _aside_caps(self, caps, refs, rail, where=None):
        """A row of capacitors set aside, the way a reference design draws a chip's decoupling: the rail's symbol at
        the left of a supply wire, the capacitors hanging from it, a ground wire under them to one ground symbol (each
        capacitor its own ground symbol when their lengths differ). One capacitor stands alone, rail above, ground below."""
        def plan(pitch):
            def make(x, y):
                top = (x, y)
                if len(caps) == 1:
                    c = self._two(caps[0], refs[0], top, "down")
                    g = c.pin("2")
                    return ([("part", c), ("power", rail, top, 0), ("power", "GND", g, 0)],
                            self._part_items(c) + self._power_items(rail, top) + self._power_items("GND", g))
                end = _add(top, RIGHT, pitch * len(caps))
                ops = [("power", rail, top, 0), ("wire", [top, end])]
                items = self._power_items(rail, top) + self._wire_items([top, end])
                made = [self._two(key, refs[i], _add(top, RIGHT, pitch * (i + 1)), "down") for i, key in enumerate(caps)]
                for i, c in enumerate(made):
                    ops += [("part", c)] + ([("junction", _add(top, RIGHT, pitch * (i + 1)))] if i < len(caps) - 1 else [])
                    items += self._part_items(c)
                ys = {round(c.pin("2")[1], 3) for c in made}
                if len(ys) == 1:                                       # one ground wire, one symbol at its left end
                    gl = (top[0], made[0].pin("2")[1])
                    ops += [("wire", [gl, made[-1].pin("2")]), ("power", "GND", gl, 0)]
                    ops += [("junction", c.pin("2")) for c in made[:-1]]
                    items += self._wire_items([gl, made[-1].pin("2")]) + self._power_items("GND", gl)
                else:
                    for c in made:
                        ops.append(("power", "GND", c.pin("2"), 0))
                        items += self._power_items("GND", c.pin("2"))
                return ops, items
            return make
        for pitch in (7.62, 10.16, 12.7, 15.24):           # wider when a value ("10u 25V") reaches the next capacitor
            got = self._free_spot(self._beside(plan(pitch), where), strict=True)
            if got:
                self._commit(*got)
                return
        self._commit(*self._free_spot(self._beside(plan(15.24), where)))

    # ------------------------------------------------------------------ chains and notes
    def finish(self):
        self.flush()
        self._cross()
        for item in self.later:
            if item[0] == "led":
                self._draw_led(*item[1:])
            elif item[0] == "divider":
                self._draw_divider(*item[1:])
            elif item[0] == "chain":
                self._draw_chain(*item[1:])
            elif item[0] == "leg":
                self._draw_leg(*item[1:])
        for item in self.later:                           # decoupling rows set aside: once the group's parts have their places
            if item[0] == "caps":
                _, caps, refs, rail, ref, pins = item
                for k in range(0, len(caps), self.ROW_CAPS):     # a long row in rows of eight, each naming its pins
                    mine = sorted(dict.fromkeys(pins[k:k + self.ROW_CAPS]),
                                  key=lambda n: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", n)])
                    where = f"near {ref} pin{'s' if len(mine) > 1 else ''} {', '.join(mine)}"
                    self._aside_caps(caps[k:k + self.ROW_CAPS], refs[k:k + self.ROW_CAPS], rail, where)
        for item in self.later:
            if item[0] == "note":
                self._draw_note(*item[1:])
        self.later = []

    def _draw_led(self, rail, rkey, dkey, refs, gnd):
        rref, dref = refs
        bb = self.bbox()
        x0 = snap(bb[2] + 10.16) if self.boxes else 0
        for k in range(60):
            top = (snap(x0 + k * P), snap(bb[1] + 5.08) if self.boxes else 0)
            r = self._two(rkey, rref, top, "down")
            cath = (top[0], snap(r.pin("2")[1] + 7.62 + 2 * P))
            led = self._two(dkey, dref, cath, "up")
            ops = [("part", r), ("part", led), ("wire", [r.pin("2"), led.pin("2")]), ("power", rail, top, 0),
                   ("power", gnd, led.pin("1"), 0)]
            items = self._part_items(r) + self._part_items(led) + self._wire_items([r.pin("2"), led.pin("2")])
            items += self._power_items(rail, top) + self._power_items(gnd, led.pin("1"))
            if self._clear(items):
                self._commit(ops, items)
                self._connect(rail, rref, "1")
                self._connect(f"{rref}_{dref}", rref, "2")
                self._connect(f"{rref}_{dref}", dref, "2")
                self._connect(gnd, dref, "1")
                return
        raise RuntimeError(f"no room for {rref} and {dref}")

    def _is_rail(self, name):
        if is_ground(name) or name.startswith("+") or re.match(r"^(V(CC|DD|BUS|BAT|IN|SYS|M)\w*|\w+_V(BUS|IN|BAT|CC|DD))$", name):
            return True
        return not is_switch_node(name) and (getattr(self.page.d, "net_attrs", None) or {}).get(name, {}).get("kind") == "power"

    def _one(self, key, ref, at):
        """A one-pin part (a test point) with its pin on `at`."""
        a = self._probe(key, ref, (0, 0))
        q = a.pin(str(a.lib.pins[0]["number"]))
        inst = self._probe(key, ref, (at[0] - q[0], at[1] - q[1]))
        x = inst.bbox()[2] + 0.8                                 # its texts beside it, off the line it stands on
        inst.ref_at, inst.val_at = (x, at[1] - 4.45, "left"), (x, at[1] - 2.2, "left")
        return inst

    def _line_part(self, key, ref, a, way, turned=False):
        """A two-pin part from point a on toward `way`: (inst, number of the pin at a, the other's, where the other is).
        way "right": in line; "up" / "down": hanging from a. Diodes: see chain(). turned: the chain is read from its other
        end, each part still with the pins it was asked for with."""
        turn = turned != (isinstance(key, str) and key.startswith("~"))
        key = key.lstrip("~") if isinstance(key, str) else key
        led = self._prefix(key) in ("D", "LED") and "LED" in str(self._cat(key).symbol.name).upper()
        diode = self._prefix(key) in ("D", "LED", "CR", "ZD")
        far_first = diode and (way == "right" or way == "down" and led or way == "up" and not led)     # pin 1 (the cathode) at the far end
        if turn:
            far_first = not far_first
        t = self._two(key, ref, (0, 0), "right")
        L = abs(t.pin("2")[0] - t.pin("1")[0])
        d = {"right": RIGHT, "up": UP, "down": DOWN}[way]
        b = _add(a, d, L)
        back = {"right": "left", "up": "down", "down": "up"}[way]
        inst = self._two(key, ref, b, back) if far_first else self._two(key, ref, a, way)
        return inst, ("2", "1") if far_first else ("1", "2"), b

    def _joint(self, nets, keys):
        """Where a chain can run on from a line that already ends in this block: (which end, its mark), nearest first."""
        found = []
        marks = self.__dict__.get("marks") or {}
        for end, net, d in ((0, nets[0], RIGHT), (-1, nets[-1], LEFT)):
            found += [(end, m) for m in marks.get(net, []) if m["d"] == d and not self._is_rail(net)]
        return found

    def _draw_chain(self, nets, keys, hang, refs):
        joints, turned = self._joint(nets, keys), False
        # a connector drawn facing right whose net the chain ends in: the same chain read from the connector on
        plain = lambda k: isinstance(k, str) and not k.startswith("~") and self._prefix(k) in ("R", "C", "L", "FB", "F")
        if not joints and all(plain(k) for ks in keys for k in ks) and not self._is_rail(nets[-1]) and self._joint(nets[::-1], keys):
            count = [len(ks) for ks in keys]
            at = [sum(count[:i]) for i in range(len(count))]
            line = [refs[a:a + c] for a, c in zip(at, count)]
            refs = [r for rs in line[::-1] for r in rs] + refs[sum(count):]
            nets, keys, turned = nets[::-1], keys[::-1], True
            joints = [j for j in self._joint(nets, keys) if j[0] == 0]
        beside, irefs, rest = [], [], list(refs)               # the parts in line, and those drawn over them
        for ks in keys:
            irefs.append(rest[0])
            beside.append(list(zip(ks[1:], rest[1:len(ks)])))
            rest = rest[len(ks):]
        trefs, keys = rest, [ks[0] for ks in keys]
        bare = lambda k: k.lstrip("~") if isinstance(k, str) else k
        single = {r: len({str(q["number"]) for q in self._cat(bare(k)).symbol.pins}) == 1 for (_, k, _), r in zip(hang, trefs)}
        links = []

        def make(x0, y0, pad=0, joined=None):
            ops, items, x = [], [], x0
            del links[:]
            for i, net in enumerate(nets):
                first, last, rail = i == 0, i == len(nets) - 1, self._is_rail(net)
                on = joined is not None and (first and joined == 0 or last and joined == -1)      # its name is there already
                a = (snap(x), snap(y0))
                mine = [(k, to, r) for (n, k, to), r in zip(hang, trefs) if n == net]
                ups = [t for t in mine if t[1] is None or not is_ground(t[1]) and (self._is_rail(t[1]) or t[1] not in nets)]
                downs = [t for t in mine if t not in ups]
                name = not rail and not first and not last
                if first and not rail and not on:
                    ops.append(("label", net, a, LEFT))
                    items.append(("label", _label_box(net, a, LEFT), None))
                if name:                                      # its name lies on the line
                    at = _add(a, RIGHT, P)
                    ops.append(("label", net, at, RIGHT))
                    items.append(("label", _label_box(net, at, RIGHT, flag=False), "name:" + net))
                    nodes.append((net, at))
                past = P + font.ink_width(net) + P if name or first and on else P if (first or rail) else 0.0
                xs = [x + max(past, P)] if ups else []
                for t in ups[1:]:
                    xs.append(xs[-1] + (5 + pad) * P)
                xd = [x + (2 if not first else 1) * P] if downs else []
                for t in downs[1:]:
                    xd.append(xd[-1] + (5 + pad) * P)
                end = max([x + past] + [_snap_up(v + P + pad * P) for v in xs[-1:] + xd[-1:]] + ([x + 2 * P] if not (first or last) else [x + P]))
                b = (_snap_up(end), a[1])
                for (k, to, r), tx, way in [(t, v, "up") for t, v in zip(ups, xs)] + [(t, v, "down") for t, v in zip(downs, xd)]:
                    q = (_snap_up(tx), a[1])
                    if single[r]:
                        inst = self._one(bare(k), r, q)
                        pin = str(inst.lib.pins[0]["number"])
                        links.append((net, r, pin))
                        ops += [("part", inst)] + ([("junction", q)] if a[0] < q[0] < b[0] else [])
                        items += [("body", inst.bbox(), r)] + [("text", t_, r) for t_ in inst.field_boxes()]
                        continue
                    s0 = _add(q, UP if way == "up" else DOWN, P)
                    inst, (near, far), e = self._line_part(k, r, s0, way)
                    links.append((net, r, near))
                    links.append((to, r, far))
                    ops += [("wire", [q, s0]), ("part", inst)] + ([("junction", q)] if a[0] < q[0] < b[0] or len(mine) > 1 else [])
                    items += self._wire_items([q, s0], r) + self._part_items(inst)
                    if self._is_rail(to):
                        ops.append(("power", to, e, 0))
                        items += self._power_items(to, e)
                    else:
                        dd = UP if way == "up" else DOWN
                        ops.append(("label", to, e, dd))
                        items.append(("label", _label_box(to, e, dd), None))
                if last and rail and not mine:
                    b = _add(a, RIGHT, P)
                if last and on:                               # the line runs on under the name to where the pin's ends
                    b = (_snap_up((b[0] if mine else a[0]) + font.ink_width(net) + 2 * P), a[1])
                    ends.append(b[0])
                if b != a:
                    ops.append(("wire", [a, b]))
                    items += self._wire_items([a, b], irefs[i - 1] if i else None)
                if rail and (first or last):
                    at = a if first else b
                    ops.append(("power", net, at, 0))
                    items += self._power_items(net, at)
                elif last and not on:
                    ops.append(("label", net, b, RIGHT))
                    items.append(("label", _label_box(net, b, RIGHT), None))
                elif rail:                                    # a supply on the way: its symbol stands on the line
                    ops += [("power", net, _add(a, RIGHT, P), 0), ("junction", _add(a, RIGHT, P))]
                    items += self._power_items(net, _add(a, RIGHT, P))
                if not last:
                    inst, (near, far), e = self._line_part(keys[i], irefs[i], b, "right", turned)
                    links.append((net, irefs[i], near))
                    links.append((nets[i + 1], irefs[i], far))
                    ops.append(("part", inst))
                    items += self._part_items(inst)
                    for j, (k, r) in enumerate(beside[i]):    # over it, between the same two points
                        up = (4 + pad) * P * (j + 1)
                        c, d_ = _add(b, UP, up), _add(e, UP, up)
                        second, (near, far), e2 = self._line_part(k, r, c, "right", turned)
                        links.append((net, r, near))
                        links.append((nets[i + 1], r, far))
                        left, right = [b, c], [e, d_] + ([e2] if e2[0] != d_[0] else [])
                        ops += [("wire", left), ("wire", right), ("part", second), ("junction", b), ("junction", e)]
                        items += self._part_items(second) + self._wire_items(left, r) + self._wire_items(right, r)
                    x = e[0]
            return ops, items

        nodes, ends = [], []
        for pad in range(0, 7):                              # wider between the taps until nothing in it lands on the rest
            del nodes[:]
            if self._self_clear(make(0.0, 0.0, pad)[1]):
                break

        def placed(x, y):
            del nodes[:]
            return make(x, y, pad)
        joint = None
        for end, m in joints:                                # straight on from a pin's line
            x, y = m["pt"]
            if end == -1:
                del ends[:]
                make(0.0, 0.0, pad, end)
                x = snap(x - ends[-1])
            del nodes[:]
            ops, items = make(x, y, pad, end)
            saved = self.boxes
            self.boxes = [b for b in self.boxes if b not in m["boxes"]]
            ok = self._clear(items, anchor=m["owner"])
            self.boxes = saved
            if ok:
                joint = (end, m)
                break
        if joint:
            end, m = joint
            m["joined"] = m.get("joined", 0) + 1
            if m["joined"] == 2:
                ops.append(("junction", m["pt"]))
            nodes.append((nets[end], m["pt"]))
        elif self.boxes:
            ops, items = self._free_spot(placed, stack="chain")
        else:
            ops, items = placed(0.0, 0.0)                    # the next chain goes under it, its start below this one's
            low, high = max(b[3] for _, b, _ in items), min(b[1] for _, b, _ in items)
            self.__dict__.setdefault("_stack", {})["chain"] = (0.0, _snap_up(low - high + P))
        self._commit(ops, items)
        self.__dict__.setdefault("nodes", set()).update(nodes)
        for net, r, pin in links:
            self._connect(net, r, pin)
        for net in (nets[0], nets[-1]):                      # a later line may join its ends
            for op, it in ((o, i) for o in ops if o[0] == "label" and o[1] == net for i in items if i[0] == "label" and i[1] == _label_box(net, o[2], o[3])):
                self._mark(net, op[2], op[3], refs[0], [it])

    def _draw_leg(self, high, low, gh, gl, out, bus, bottom, shunt, sense, caps, refs):
        rh, rl = refs[:2]
        rs, rc = (refs[2] if shunt else None), refs[2 + bool(shunt):]
        pins = lambda inst, name: [str(q["number"]) for q in inst.lib.pins if q["name"].upper().split("/")[0] == name]
        links = []

        def make(x0, y0):
            del links[:]
            ops, items = [], []
            q = self._probe(high, rh, (0, 0))
            for need in "GDS":
                if not pins(q, need):
                    raise ValueError(f"{rh}: no pin named {need}: bridge_leg needs MOSFET symbols with G, D and S")
            dh, sh = q.pin(pins(q, "D")[0]), q.pin(pins(q, "S")[0])
            if q.pin_dir(pins(q, "D")[0]) != UP or q.pin_dir(pins(q, "S")[0]) != DOWN:
                raise ValueError(f"{rh}: its drain is not on top: use an N-channel symbol as KiCad draws it")
            top = (snap(x0), snap(y0))
            head = _add(top, DOWN, 2 * P)                                        # the bus runs down to the drain
            def beside(inst, left=False):                                       # its texts beside the body, off the lines
                b = inst.bbox()
                x, y = (b[0] - 0.8) if left else (b[2] + 0.8), (b[1] + b[3]) / 2
                inst.ref_at, inst.val_at = (x, y - 1.27, "right" if left else "left"), (x, y + 1.27, "right" if left else "left")
                return inst
            at = lambda key, ref, drain: beside(self._probe(key, ref, (drain[0] - dh[0], drain[1] - dh[1])))
            hi = at(high, rh, head)
            mid1 = hi.pin(pins(hi, "S")[0])
            mid2 = _add(mid1, DOWN, 4 * P)
            lo = at(low, rl, mid2)
            foot = lo.pin(pins(lo, "S")[0])
            ops += [("power", bus, top, 0), ("wire", [top, head]), ("part", hi), ("wire", [mid1, mid2]), ("part", lo)]
            items += self._power_items(bus, top) + self._wire_items([top, head], rh) + self._part_items(hi) + self._wire_items([mid1, mid2], rh) + self._part_items(lo)
            node = _add(mid1, DOWN, 2 * P)
            tail = _add(node, RIGHT, 6 * P)
            ops += [("junction", node), ("wire", [node, tail]), ("label", out, tail, RIGHT)]
            items += self._wire_items([node, tail]) + [("label", _label_box(out, tail, RIGHT), None)]
            for inst, ref, net in ((hi, rh, gh), (lo, rl, gl)):
                g = inst.pin(pins(inst, "G")[0])
                d = inst.pin_dir(pins(inst, "G")[0])
                e = _add(g, d, 2 * P)
                ops += [("wire", [g, e]), ("label", net, e, d)]
                items += self._wire_items([g, e], ref) + [("label", _label_box(net, e, d), None)]
                links.append((net, ref, pins(inst, "G")[0]))
            links.extend((bus, rh, n) for n in pins(hi, "D"))
            links.extend((out, rh, n) for n in pins(hi, "S"))
            links.extend((out, rl, n) for n in pins(lo, "D"))
            end = foot
            low_net = bottom
            if shunt:
                low_net = f"{out}_LS"
                r = self._probe(shunt, rs, (0, 0))
                nums = [str(q["number"]) for q in r.lib.pins]
                tops = [n for n in nums if r.pin_dir(n) == UP]
                bots = [n for n in nums if r.pin_dir(n) == DOWN]
                if len(tops) != 1 or len(bots) != 1:
                    raise ValueError(f"{rs}: the shunt's current pins must be at its top and bottom (Device:R, Device:R_Shunt)")
                j = _add(foot, DOWN, 2 * P)
                a = r.pin(tops[0])
                r = beside(self._probe(shunt, rs, (j[0] - a[0], j[1] - a[1])), left=True)
                ops += [("wire", [foot, j]), ("part", r)]
                items += self._wire_items([foot, j], rl) + self._part_items(r)
                links.append((low_net, rs, tops[0]))
                links.append((bottom, rs, bots[0]))
                side = sorted((n for n in nums if n not in (tops[0], bots[0])), key=lambda n: r.pin(n)[1])
                if len(side) >= 2 and sense:
                    for n, net in zip(side, sense):
                        g, d = r.pin(n), r.pin_dir(n)
                        e = _add(g, d, 2 * P)
                        ops += [("wire", [g, e]), ("label", net, e, d)]
                        items += self._wire_items([g, e], rs) + [("label", _label_box(net, e, d), None)]
                        links.append((net, rs, n))
                elif sense:
                    raise ValueError(f"{rs}: sense lines need a four-pin shunt (Device:R_Shunt): on a two-pin one they are the same nets")
                at_ = _add(foot, DOWN, P)
                ops.append(("llabel", low_net, at_, LEFT))
                items.append(("label", _label_box(low_net, at_, LEFT, flag=False), None))
                end = r.pin(bots[0])
            links.extend((low_net, rl, n) for n in pins(lo, "S"))
            if self._is_rail(bottom):
                ops.append(("power", bottom, end, 0))
                items += self._power_items(bottom, end)
            else:
                e = _add(end, DOWN, P)
                ops += [("wire", [end, e]), ("label", bottom, e, DOWN)]
                items += self._wire_items([end, e], rs or rl) + [("label", _label_box(bottom, e, DOWN), None)]
            bar = _add(top, DOWN, P)                                              # the capacitors hang from the bus, on the left
            last = bar
            g = hi.pin(pins(hi, "G")[0])
            past = max(0.0, bar[0] - (g[0] - 2 * P - font.ink_width(gh) - 3.4)) if caps else 0.0        # left of the gate's name
            for i, (k, ref) in enumerate(zip(caps, rc)):
                u = _add(bar, LEFT, _snap_up(past + P) + 6 * i * P)
                c = self._two(k, ref, _add(u, DOWN, P), "down", fields_left=True)
                ops += [("wire", [last, u]), ("wire", [u, c.pin("1")]), ("part", c), ("power", "GND", c.pin("2"), 0), ("junction", last)]
                items += self._wire_items([last, u]) + self._wire_items([u, c.pin("1")], ref) + self._part_items(c) + self._power_items("GND", c.pin("2"))
                links.append((bus, ref, "1"))
                links.append(("GND", ref, "2"))
                last = u
            return ops, items

        if self.boxes:
            ops, items = self._free_spot(make)
        else:
            ops, items = make(0.0, 0.0)
        self._commit(ops, items)
        for net, r, pin in links:
            self._connect(net, r, pin)

    def _draw_switcher(self, rq):
        inst, sw, fb, out, refs = rq["inst"], rq["pin"], rq["fb"], rq["out"], list(rq["refs"])
        caps, divider, boot, diode = rq["caps"], rq["divider"], rq["boot"], rq["diode"]
        rl, rc = refs[0], refs[1:1 + len(caps)]
        rest = refs[1 + len(caps):]
        rd = [rest.pop(0) for _ in divider or ()]
        rb = rest.pop(0) if boot else None
        rx = rest.pop(0) if diode else None
        for net, ref, pin in [(rq["sw_net"], inst.ref, sw), (rq["fb_net"], inst.ref, fb), (rq["sw_net"], rl, "1"), (out, rl, "2")] + \
                [(out, c, "1") for c in rc] + [("GND", c, "2") for c in rc] + \
                ([(out, rd[0], "1"), (rq["fb_net"], rd[0], "2"), (rq["fb_net"], rd[1], "1"), ("GND", rd[1], "2")] if divider else []) + \
                ([(f"{rb}_BST", inst.ref, boot[0]), (f"{rb}_BST", rb, "1"), (rq["sw_net"], rb, "2")] if boot else []) + \
                ([(rq["sw_net"], rx, "1"), ("GND", rx, "2")] if diode else []):
            self._connect(net, ref, pin)
        p, f, d = inst.pin(sw), inst.pin(fb), inst.pin_dir(sw)
        b = inst.pin(boot[0]) if boot else None
        way = "right" if d == RIGHT else "left"
        plain = d[1] == 0 and inst.pin_dir(fb) == d and f[1] > p[1] and (not b or inst.pin_dir(boot[0]) == d and b[1] < p[1])
        w = font.ink_width(rq["sw_net"])
        rail = self._is_rail(out)

        def make(lead, gap, drop):
            ops, items = [], []
            on = lambda q, n: _add(q, d, n * P)

            def wire(*pts, owner=None, name=None):
                pts = [q for k, q in enumerate(pts) if not k or q != pts[k - 1]]
                if len(pts) > 1:
                    ops.append(("wire", list(pts)))
                    items.extend(self._wire_items(pts, owner))

            def down(key, ref, top, pin="1"):
                c = self._line_part(key, ref, top, "down")[0] if pin is None else self._two(key, ref, top, "down")
                ops.append(("part", c))
                items.extend(self._part_items(c))
                end = max((c.pin("1"), c.pin("2")), key=lambda q: q[1])
                return c, end

            def ground(at):
                ops.append(("power", "GND", at, 0))
                items.extend(self._power_items("GND", at))
            x = 0                                                                # how many grid steps out from the switch pin
            if boot:
                y = p[1] - (3 + drop) * P
                up = [b, on(b, 1), (on(b, 1)[0], y), (on(b, 2)[0], y)]
                c = self._two(boot[1], rb, up[-1], way)
                far = c.pin("2")
                j = (on(far, 1)[0], p[1])
                wire(*up, owner=inst.ref)
                ops.append(("part", c))
                items.extend(self._part_items(c))
                wire(far, (j[0], y), j)
                ops.append(("junction", j))
                x = round(abs(j[0] - p[0]) / P)
            under = 0                                                            # the wire back runs under the diode's ground
            if diode:
                x += 4 if not boot else 2
                under = 5
                j = on(p, x)
                s0 = _add(j, DOWN, P)
                wire(j, s0)
                _, end = down(diode, rx, s0, None)
                ground(end)
                ops.append(("junction", j))
            a = on(p, max(lead + math.ceil((w + P) / P), x + 1 + (math.ceil((w + P) / P) if boot or diode else 0)))
            tag = on(p, x + 1)                                                   # the switch line's name lies on it
            ops.append(("llabel", rq["sw_net"], tag, RIGHT if way == "right" else LEFT))
            items.append(("label", _label_box(rq["sw_net"], tag, RIGHT if way == "right" else LEFT, flag=False), "name:" + rq["sw_net"]))
            wire(p, a, owner=inst.ref)
            L = self._two(rq["inductor"], rl, a, way)
            ops.append(("part", L))
            items.extend(self._part_items(L))
            v = L.pin("2")
            q = on(v, 2)                                                         # the divider first: its wire back passes under nothing
            if divider:
                t0 = _add(q, DOWN, (1 + under) * P)
                wire(q, t0)
                _, m = down(divider[0], rd[0], t0)
                node = _add(m, DOWN, P)
                m2 = _add(node, DOWN, P)
                wire(m, m2)
                _, g = down(divider[1], rd[1], m2)
                ground(g)
                ops += [("junction", node)] + ([("junction", q)] if caps or rail else [])
            else:
                node = (q[0], max(f[1], p[1] + (3 + drop + (5 if diode else 0)) * P))
                wire(q, node)
                ops.append(("junction", q))
            back = on(f, 2)
            wire(f, back, (back[0], node[1]), node, owner=inst.ref)
            if divider:
                t = _add((back[0], node[1]), d, P)
                ops.append(("llabel", rq["fb_net"], t, RIGHT if way == "right" else LEFT))
                items.append(("label", _label_box(rq["fb_net"], t, RIGHT if way == "right" else LEFT, flag=False), "name:" + rq["fb_net"]))
            last = q
            for k, (key, ref) in enumerate(zip(caps, rc)):
                last = on(q, gap * (k + 1))
                c0 = _add(last, DOWN, P)
                wire(last, c0)
                _, g = down(key, ref, c0)
                ground(g)
                ops.append(("junction", last))
            end = on(last, 1 if rail else 2)
            wire(v, end)
            if rail:
                ops.append(("power", out, end, 0))
                items.extend(self._power_items(out, end))
            else:
                ops.append(("label", out, end, d))
                items.append(("label", _label_box(out, end, d), None))
            return ops, items
        if plain:
            for drop in (0, 1, 2):
                for lead in (2, 3, 4, 6, 8):
                    for gap in (5, 6, 7, 8):
                        ops, items = make(lead, gap, drop)
                        if self._clear(items, anchor=inst.ref):
                            self._commit(ops, items)
                            return
        # its pins are not where that drawing needs them (feedback over the switch pin, or on another side): the same parts, by name
        for net, pin in [(rq["sw_net"], sw), (rq["fb_net"], fb)] + ([(f"{rb}_BST", boot[0])] if boot else []):
            if pin == fb and not divider and rail:
                self._draw_power({"kind": "power", "inst": inst, "pin": fb, "rail": out, "flag": False})
            else:
                self._draw_net({"inst": inst, "name": net, "pins": [pin]})
        taps = {out: [(k, "GND") for k in caps]}
        if diode:
            taps[rq["sw_net"]] = [(diode, "GND")]
        self.later.append(("chain", [rq["sw_net"], out], [[rq["inductor"]]], [(n, k, to) for n, lst in taps.items() for k, to in lst],
                           [rl] + [r for n, lst in taps.items() for r in (rc if n == out else [rx])]))
        if boot:
            self.later.append(("chain", [f"{rb}_BST", rq["sw_net"]], [[boot[1]]], [], [rb]))
        if divider:
            self.later.append(("divider", out, rq["fb_net"], divider[0], divider[1], "GND", tuple(rd), None, None))

    def lift_names(self, global_nets):
        """Names that lie on a line (chain) and turn out to leave the sheet: moved to the end of a short stub, where a flag has
        its place."""
        for name, pt in sorted(self.__dict__.get("nodes", ())):
            if name not in global_nets:
                continue
            op = next((o for o in self.ops if o[0] == "label" and o[1] == name and o[2] == pt), None)
            if op is None:
                continue
            old = [b for b in self.boxes if b[0] == "label" and _hit(b[1], _label_box(name, pt, op[3]), -0.2) and abs((b[1][3] - b[1][1]) - 1.5) < 1.2]
            for d in (UP, DOWN):
                done = False
                for L in (P, 2 * P, 3 * P, 5 * P):
                    e = _add(pt, d, L)
                    items = self._wire_items([pt, e]) + [("label", _label_box(name, e, d, flag=True), None)]
                    saved, self.boxes = self.boxes, [b for b in self.boxes if b not in old and not (b[0] == "wire" and _hit(b[1], (pt[0], pt[1], pt[0], pt[1]), 0.1))]
                    ok = self._clear(items)
                    self.boxes = saved
                    if ok:
                        self.ops = [("label", name, e, d) if o is op else o for o in self.ops] + [("wire", [pt, e]), ("junction", pt)]
                        self.boxes = [b for b in self.boxes if b not in old] + items
                        done = True
                        break
                if done:
                    break

    def _draw_divider(self, top_rail, mid, rkt, rkb, bottom, refs, cap, cap_ref):
        """top rail / R / tap -> label / R / bottom, top to bottom; the filter cap from the tap, beside."""
        r1ref, r2ref = refs
        own = {r1ref, r2ref, cap_ref}
        served = sorted((r, p) for r, p in self.page.nets.get(mid, set()) if r not in own and not re.match(r"(R|C|L|FB)\d", r))
        chip = self.parts.get(served[0][0]) if len(served) == 1 else None
        where = f"near {served[0][0]} pin {served[0][1]}" if chip else None     # which pin the tap feeds, said beside it
        if chip and self._divider_at_pin(chip, served[0][1], top_rail, mid, rkt, rkb, bottom, refs, cap, cap_ref):
            self._keep_near(chip, [served[0][1]], [r for r in (r1ref, r2ref, cap_ref) if r], 5.0)
            self._connect(top_rail, r1ref, "1")
            for ref, pin in ((r1ref, "2"), (r2ref, "1")) + (((cap_ref, "1"),) if cap else ()):
                self._connect(mid, ref, pin)
            self._connect(bottom, r2ref, "2")
            if cap:
                self._connect(bottom, cap_ref, "2")
            return
        bb = self.bbox()
        x0 = snap(bb[2] + 10.16) if self.boxes else 0
        for k in range(60):
            top = (snap(x0 + k * P), snap(bb[1] + 5.08) if self.boxes else 0)
            r1 = self._two(rkt, r1ref, top, "down", fields_left=True)       # names on the left, the tap goes right
            tap = _add(r1.pin("2"), DOWN, P)
            r2 = self._two(rkb, r2ref, _add(tap, DOWN, P), "down", fields_left=True)
            ops = [("part", r1), ("part", r2), ("power", top_rail, top, 0), ("wire", [r1.pin("2"), tap]), ("wire", [tap, r2.pin("1")]),
                   ("power", bottom, r2.pin("2"), 0), ("junction", tap)]
            items = self._part_items(r1) + self._part_items(r2) + self._power_items(top_rail, top) + self._power_items(bottom, r2.pin("2"))
            items += self._wire_items([r1.pin("2"), tap]) + self._wire_items([tap, r2.pin("1")])
            if cap:
                q = _add(tap, RIGHT, 3 * P)
                c = self._two(cap, cap_ref, _add(q, DOWN, P), "down")
                end = _add(q, RIGHT, 3 * P)
                ops += [("wire", [tap, q]), ("wire", [q, c.pin("1")]), ("wire", [q, end]), ("junction", q), ("part", c),
                        ("power", bottom, c.pin("2"), 0), ("label", mid, end, RIGHT)]
                items += self._wire_items([tap, q]) + self._wire_items([q, c.pin("1")]) + self._wire_items([q, end]) + self._part_items(c)
                items += self._power_items(bottom, c.pin("2")) + [("label", _label_box(mid, end, RIGHT), None)]
            else:
                end = _add(tap, RIGHT, 4 * P)
                ops += [("wire", [tap, end]), ("label", mid, end, RIGHT)]
                items += self._wire_items([tap, end]) + [("label", _label_box(mid, end, RIGHT), None)]
            if where:
                ops, items = self._beside(lambda _x, _y, o=ops, i=items: (o, i), where)(0, 0)
            if self._clear(items):
                self._commit(ops, items)
                if chip:
                    self._keep_near(chip, [served[0][1]], [r for r in (r1ref, r2ref, cap_ref) if r], 5.0)
                self._connect(top_rail, r1ref, "1")
                for ref, pin in ((r1ref, "2"), (r2ref, "1")) + (((cap_ref, "1"),) if cap else ()):
                    self._connect(mid, ref, pin)
                self._connect(bottom, r2ref, "2")
                if cap:
                    self._connect(bottom, cap_ref, "2")
                return
        raise RuntimeError(f"no room for the divider {r1ref} / {r2ref}")

    def room_for_buses(self, global_nets):
        """Names of other sheets' nets one under the other beside a part travel as a bus (style.convert): the block keeps
        room for it, its slanted entries and its name."""
        cols = {}
        for op in self.ops:
            if op[0] == "label" and op[1] in global_nets and op[3][1] == 0:
                cols.setdefault((op[2][0], op[3][0]), []).append(op)
        for (x, d), ops in cols.items():
            if len(ops) >= 4:
                reach = max(font.ink_width(o[1]) for o in ops) + 3 * P + 22.0
                ys = [o[2][1] for o in ops]
                self.boxes.append(("room", (min(x, x + d * reach), min(ys) - P, max(x, x + d * reach), max(ys)), None))

    def join_labels(self, global_nets, reach=50.8):
        """Labels of one net in this block that a short clear wire can join instead: the wire, with one of the labels
        left on it to name the net -- a reader follows a line more easily than a name. Nets that leave the sheet keep
        their labels; so do supplies and labels drawn where there was no room."""
        labs = {}
        for op in self.ops:
            if op[0] == "label" and (len(op) < 5 or op[4] is None) and op[1] not in global_nets and not is_ground(op[1]):
                labs.setdefault(op[1], []).append(op)
        joined = 0
        for name, live in labs.items():
            if not 2 <= len(live) <= 6:
                continue
            while len(live) >= 2:
                pairs = sorted(((a, b) for i, a in enumerate(live) for b in live[i + 1:]),
                               key=lambda ab: abs(ab[0][2][0] - ab[1][2][0]) + abs(ab[0][2][1] - ab[1][2][1]))
                done = next((ab for a, b in pairs for ab in ((a, b), (b, a)) if self._join_pair(*ab, reach=reach)), None)
                if not done:
                    break
                live = [x for x in live if x is not done[0] and x is not done[1]]   # the kept one is a plain label now
                joined += 1
        return joined

    def _join_pair(self, a, b, reach):
        pa, da, pb, db = a[2], a[3], b[2], b[3]
        if abs(pa[0] - pb[0]) + abs(pa[1] - pb[1]) > reach:
            return False
        ax = 0 if da[1] == 0 else 1                           # the axis a's line leaves along
        clear_a = font.ink_width(a[1]) + 1.27                   # a's label stays: the line runs straight under it first
        paths = []
        if (da[1] == 0) == (db[1] == 0):                      # both sideways (or both upright): straight, Z or C
            for k in range(-12, 13 + int(abs(pb[ax] - pa[ax]) / P)):
                m = snap(min(pa[ax], pb[ax]) + k * P)
                if (m - pa[ax]) * da[ax] < P - 1e-6 and abs(pa[1 - ax] - pb[1 - ax]) > 1e-6:
                    continue
                if (m - pa[ax]) * da[ax] <= 0 or (m - pb[ax]) * db[ax] < -1e-6:
                    continue
                if abs(pa[1 - ax] - pb[1 - ax]) < 1e-6:       # on one line: straight, facing each other
                    if da[ax] == -db[ax] and (pb[ax] - pa[ax]) * da[ax] > 0:
                        paths.append([pa, pb])
                    continue
                if (m - pb[ax]) * db[ax] < P - 1e-6 or (m - pa[ax]) * da[ax] < clear_a:
                    continue
                q1 = (m, pa[1]) if ax == 0 else (pa[0], m)
                q2 = (m, pb[1]) if ax == 0 else (pb[0], m)
                paths.append([pa, q1, q2, pb])
        else:                                                 # one sideways, one upright: an L
            q = (pb[0], pa[1]) if ax == 0 else (pa[0], pb[1])
            if (q[ax] - pa[ax]) * da[ax] >= clear_a and (q[1 - ax] - pb[1 - ax]) * db[1 - ax] > 0:
                paths.append([pa, q, pb])
        if not paths:
            return False
        length = lambda pts: sum(abs(u[0] - v[0]) + abs(u[1] - v[1]) for u, v in zip(pts, pts[1:]))
        paths = sorted({tuple(x) for x in paths}, key=lambda pts: (length(pts), len(pts)))
        near = lambda bx, q: bx[0] - 0.2 <= q[0] <= bx[2] + 0.2 and bx[1] - 0.2 <= q[1] <= bx[3] + 0.2
        mine = lambda q, d: [bx for bx in self.boxes if (bx[0] == "label" and near(bx[1], (q[0] + d[0] * 0.6, q[1] + d[1] * 0.6)))
                             or (bx[0] == "wire" and near(bx[1], q))]
        drop_a, drop_b = mine(pa, da), mine(pb, db)
        lab_b = [bx for bx in drop_b if bx[0] == "label"]
        saved = self.boxes
        self.boxes = [bx for bx in saved if bx not in drop_a and bx not in drop_b]
        for pts in paths:
            pts = list(pts)
            items = self._wire_items(pts)
            if length(pts) <= reach and self._clear(items):
                self.boxes = [bx for bx in saved if bx not in lab_b] + items
                # the label left on the wire stays a plain one: a global label's flag would sit on the line
                self.ops = [("llabel", a[1], a[2], a[3]) if op is a else op for op in self.ops if op is not b] + [("wire", pts)]
                return True
        self.boxes = saved
        return False

    def _divider_at_pin(self, chip, pin, top_rail, mid, rkt, rkb, bottom, refs, cap, cap_ref):
        """The divider standing at the pin it feeds, the way a regulator's feedback is drawn: the pin's line runs out
        to the tap, the top resistor up to the rail, the bottom one down to ground, the net's label on the line (the
        label the pin had moves onto it). True when drawn."""
        p, d = chip.pin(pin), chip.pin_dir(pin)
        if d[1] != 0:
            return False
        mark = next((m for m in (self.__dict__.get("marks") or {}).get(mid, []) if m["owner"] == chip.ref
                     and abs(m["pt"][1] - p[1]) < 1e-6), None)
        start = mark["pt"] if mark else p
        old = mark["boxes"] if mark else []
        lab_at = mark["pt"] if mark else _add(p, d, P)
        lead = math.ceil((font.ink_width(mid) + 2.0) / P) * P
        r1ref, r2ref = refs
        probe = self._two(rkt, r1ref, (0, 0), "down")
        h1 = probe.pin("2")[1] - probe.pin("1")[1]
        far = d == LEFT
        saved = self.boxes
        self.boxes = [b for b in self.boxes if b not in old]          # the pin's label and stub: checked again below
        found = None
        for k in range(0, 14):
            tap = (snap(lab_at[0] + d[0] * (lead + k * P)), p[1])
            top = (tap[0], snap(tap[1] - P - h1))
            r1 = self._two(rkt, r1ref, top, "down", fields_left=far)
            r2 = self._two(rkb, r2ref, _add(tap, DOWN, P), "down", fields_left=far)
            run = [start, tap]
            ops = [("wire", run), ("label", mid, lab_at, d), ("part", r1), ("part", r2), ("power", top_rail, top, 0),
                   ("wire", [r1.pin("2"), tap]), ("wire", [tap, r2.pin("1")]), ("power", bottom, r2.pin("2"), 0),
                   ("junction", tap)]
            items = self._wire_items(run, chip.ref if start == p else None) + [("label", _label_box(mid, lab_at, d), None)]
            items += self._part_items(r1) + self._part_items(r2) + self._power_items(top_rail, top)
            items += self._power_items(bottom, r2.pin("2")) + self._wire_items([r1.pin("2"), tap]) + self._wire_items([tap, r2.pin("1")])
            if cap:                                           # the filter capacitor beside the bottom resistor, off the tap
                q = _add(tap, d, 3 * P)
                c = self._two(cap, cap_ref, _add(q, DOWN, P), "down", fields_left=far)
                ops += [("wire", [tap, q]), ("wire", [q, c.pin("1")]), ("part", c), ("power", bottom, c.pin("2"), 0)]
                items += self._wire_items([tap, q]) + self._wire_items([q, c.pin("1")]) + self._part_items(c)
                items += self._power_items(bottom, c.pin("2"))
            if self._clear(items, anchor=chip.ref):
                found = (ops, items)
                break
        self.boxes = [b for b in saved if not (mark and b[0] == "label" and b in old)] if found else saved
        if not found:
            return False
        if mark:                                              # its label is on the line now
            self.ops = [op for op in self.ops if not (op[0] == "label" and op[1] == mid and op[2] == mark["pt"])]
            self.__dict__["marks"][mid] = [m for m in self.__dict__["marks"][mid] if m is not mark]
        self._commit(*found)
        return True

    def _draw_note(self, text, near, why=None, pin=None):
        from .notes import anchor_of
        lines = str(text).split("\n")
        if not near:
            self.page.note_issues.append(f"note with no part to sit beside: \u201c{lines[0][:50]}\u201d (give it near=)")
        if max(len(l) for l in lines) > 72 or len(lines) > 2:
            self.page.note_issues.append(f"long note: \u201c{lines[0][:50]}...\u201d -- one plain line on the sheet; the reasoning in why=")
        if why and near:
            a = anchor_of(near, pin)
            if a:
                self.page.design_notes.append({"anchor": a, "short": str(text), "why": str(why), "sheet": self.page.sheet.filename})
        inst = self.parts.get(near) if isinstance(near, str) else None
        if inst is not None and pin is not None:            # beside one pin: the note sits at the pin's end
            try:
                px, py = inst.pin(str(pin))
                x0, y0, x1, y1 = px - 1.27, py - 1.27, px + 1.27, py + 1.27
            except Exception:
                x0, y0, x1, y1 = inst.bbox()
        else:
            x0, y0, x1, y1 = inst.bbox() if inst else self.bbox()
        tb = _text_box(text, (0, 0))
        w, h = tb[2] - tb[0], tb[3] - tb[1]
        # under the part first, then in the open beside or over it -- but never so that the note alone makes the block wider
        gx0, gy0, gx1, gy1 = self.bbox()
        spots = [(x0, y1 + 3.81), (x1 + 3.81, y0), (x0 - w - 3.81, y0), (x0, y0 - h - 3.81)]
        spots += [(x0 + dx, y1 + 3.81 + k * P) for k in range(1, 16) for dx in (0, -w / 2, x1 - x0 - w)]
        spots += [(x1 + 3.81 + k * P, y0 + dy) for k in range(1, 16) for dy in (0, P * 2)]
        room = max(gx1, gx0 + w)
        spots = [s for s in spots if s[0] + w <= room + 0.01 and s[0] >= gx0 - 0.01] + \
                [(gx, gy1 + 3.81 + k * P) for k in range(0, 3) for gx in (x0, gx0)] + spots
        for sx, sy in spots:
            at = (snap(sx), snap(sy))
            box = _text_box(text, at)
            if self._clear([("text", box, None)]):
                self._commit([("text", text, at)], [("text", box, None)])
                return
        # nowhere beside it: under everything the group has drawn, which is always clear
        gx0, gy0, gx1, gy1 = self.bbox()
        for sx in (x0, gx0):
            for k in range(0, 40):
                at = (snap(sx), snap(gy1 + 3.81 + k * P))
                box = _text_box(text, at)
                if self._clear([("text", box, None)]):
                    self._commit([("text", text, at)], [("text", box, None)])
                    self.page.crowded.append(f"note near {near}: below the group")
                    return
        at = (snap(gx0), snap(gy1 + 3.81 + 40 * P))
        self._commit([("text", text, at)], [("text", _text_box(text, at), None)])
        self.page.crowded.append(f"note near {near}: crowded")


def _project_limit(key):
    """A design limit of the project the script runs in (tracewright.json constraints), or None."""
    try:
        from .. import env, constraints
        return constraints.get(env.project().cfg).get(key)
    except Exception:
        return None


def _project_conventions():
    """The schematic conventions of the project the script runs in (tracewright.json), or the defaults."""
    from . import conventions
    try:
        from .. import env
        cfg = env.project().cfg
    except Exception:
        cfg = {}
    c = conventions.get(cfg)
    c["_chosen_paper"] = "paper" in conventions.chosen(cfg)
    return c


class Page:
    """One sheet laid out by rule: groups of parts and patterns, placed in reading order."""

    SIZES = {"A4": (297, 210), "A3": (420, 297), "A2": (594, 420)}

    def __init__(self, design, sheet, base=100, catalog=None, conventions=None):
        self.d, self.sheet, self.base = design, sheet, base
        self.cat = catalog or {}
        self.conv = conventions if conventions is not None else _project_conventions()
        if self.conv.get("paper") and self.conv.get("_chosen_paper"):
            sheet.paper = self.conv["paper"]
        self.groups = []
        self.nets = {}                   # net -> {(ref, pin)}: what the drawing must connect
        self.crowded = []
        self.design_notes = []           # the reasoning behind parts, pins and nets, kept off the sheet (notes.py)
        self.near = []                   # parts drawn aside, kept at their pin in the layout (placeplan)
        self.note_issues = []            # notes too long, or with no part to sit beside: told to Claude by finish()
        self.n_decouple = {}             # ref -> decoupled pins asked for: many go in rows (conventions decoupling "auto")
        self._n = {}
        self.placed = None
        if not hasattr(design, "pages"):
            design.pages = []
        design.pages.append(self)

    def ref(self, prefix, given=None):
        """A part's reference: the one the script gave (kept, so numbering passes it by), else the next free one.
        Numbering once handed out D101 to an LED while the script had named a diode D101: KiCad took them for one
        part and joined their nets (VSYS to GND)."""
        taken = self.d.__dict__.setdefault("_refs", set())
        if given:
            taken.add(given)
            return given
        while True:
            if self.conv.get("designators") == "sequential":       # R1, R2, ... across the whole design
                seq = self.d.__dict__.setdefault("_seq", {})
                seq[prefix] = seq.get(prefix, 0) + 1
                ref = f"{prefix}{seq[prefix]}"
            else:
                self._n[prefix] = self._n.get(prefix, 0) + 1
                ref = f"{prefix}{self.base + self._n[prefix]}"
            if ref not in taken:
                taken.add(ref)
                return ref

    def group(self, title):
        g = Group(self, title)
        self.groups.append(g)
        return g

    def layout(self, margin=15.24, gap=7.62, quiet=False):
        """Place the groups on the sheet in the order the signals flow, each in its titled block: in rows that fill the
        page, the blocks of a row as tall as each other (compose.page), clear of the title block in the corner, on the
        smallest sheet that holds them."""
        import time as _time
        t0 = _time.time()
        for g in self.groups:
            g.finish()
        pads = (5.08, 8.89, 5.08, 5.08)              # left, top (the title), right, bottom
        dims = []
        for g in self.groups:
            x0, y0, x1, y1 = g.bbox()
            w = max(x1 - x0 + pads[0] + pads[2], len(g.title) * 2.0 * 0.95 + 10.16)
            dims.append((x0, y0, w, y1 - y0 + pads[1] + pads[3], x1 - x0))
        cols = self._flow_columns() if self.conv.get("layout", "flow") == "flow" else None
        self.flow_columns = cols is not None
        flat = [i for c in cols for i in c] if cols else list(range(len(dims)))       # signal flow: what comes in first
        extra = lambda g: {op[1].ref.rstrip("0123456789") for op in g.ops if op[0] == "part"} <= {"TP", "H", "MH", "FID"}
        flat.sort(key=lambda i: extra(self.groups[i]))                                # test points and holes after the circuits
        self.placed, got = [], None
        for paper in ("A4", "A3", "A2"):                 # the smallest sheet that holds it
            W, H = self.SIZES[paper]
            got = compose.page([(dims[i][2], dims[i][3]) for i in flat], W, H, margin, gap) if dims else {"rects": []}
            if got:
                self.sheet.paper = paper
                break
        if got:
            rects = [None] * len(dims)
            for i, r in zip(flat, got["rects"]):
                rects[i] = r
        else:                                           # too much for A2 as well: rows, running off the bottom
            W, H = self.SIZES["A2"]
            rects, x, y, row_h = [], margin, margin, 0
            for (_, _, w, h, _) in dims:
                if x + w > W - margin and x > margin:
                    x, y, row_h = margin, y + row_h + gap, 0
                rects.append((x, y, x + w, y + h))
                x += w + gap
                row_h = max(row_h, h)
            self.sheet.paper = "A2"
        for g, (gx0, gy0, w, h, cw), (x0, y0, x1, y1) in zip(self.groups, dims, rects):
            x0, y0, x1, y1 = snap(x0), snap(y0), snap(x1), snap(y1)
            ch = h - pads[1] - pads[3]
            ox = x0 + (x1 - x0 - cw) / 2 - gx0              # the drawing in the middle of its block, under the title
            oy = y0 + pads[1] + (y1 - y0 - pads[1] - pads[3] - ch) / 2 - gy0
            ox, oy = round(ox / P) * P, round(oy / P) * P
            self.placed.append((g, (ox, oy), (x0, y0, x1, y1)))
        from . import progress
        how = f" in {got['rows']} row{'s' if got['rows'] != 1 else ''}" if got and got.get("rows") else ""
        if not quiet:
          progress(f"laid out {self.sheet.filename}: {_time.time() - t0:.1f} s, {len(self.crowded)} crowded spots, "
                 f"{self.sheet.paper}{how}")
        return self

    IN_WORDS = re.compile(r"USB|POWER|BATT|\bDC\b|JACK|VIN|INPUT|CHARG|SOLAR|DEBUG|SWD|JTAG|PROG|UART|CONSOLE|SUPPLY IN"
                          r"|MAINS|ANTENNA|SENSOR IN", re.I)

    def _flow_columns(self):
        """The page's groups in columns of signal flow, or None when there is none to show: a group with an input
        connector (power, USB, battery, debug) in the first column, a group with another connector in the last, and each
        group between them in the column of its distance (in shared signals) from an input; in a column, ordered to cross
        as few of the links to the column before as can be."""
        import collections
        n = len(self.groups)
        if n < 3:
            return None
        gi_of = {}
        conn = collections.defaultdict(list)
        for i, g in enumerate(self.groups):
            for op in g.ops:
                if op[0] == "part":
                    gi_of[op[1].ref] = i
                    if _is_connector(op[1].ref):
                        conn[i].append(op[1])
        rails = {op[1] for g in self.groups for op in g.ops if op[0] == "power"}
        rail_groups = collections.defaultdict(set)      # a supply links the groups it runs between too (weakly)
        for i, g in enumerate(self.groups):
            for op in g.ops:
                if op[0] == "power" and not is_ground(op[1]):
                    rail_groups[op[1]].add(i)
        adj = collections.defaultdict(collections.Counter)
        for net, pins in self.nets.items():
            if net in rails or is_ground(net):
                continue
            gs = {gi_of[r] for r, _ in pins if r in gi_of}
            for a in gs:
                for b in gs:
                    if a != b:
                        adj[a][b] += 3
        for rail, gs in rail_groups.items():
            if len(gs) < 2 or len(gs) > max(3, n // 2 + 1):     # a supply every group takes says nothing about flow
                continue
            for a in gs:
                for b in gs:
                    if a != b:
                        adj[a][b] += 1
        if not adj:
            return None
        kind = {}
        for i, g in enumerate(self.groups):
            if conn.get(i):
                words = g.title + " " + " ".join(str(getattr(c, "value", "") or "") for c in conn[i])
                kind[i] = "in" if self.IN_WORDS.search(words) else "out"
            else:
                kind[i] = "core"
        sources = [i for i in range(n) if kind[i] == "in"] or [min(range(n), key=lambda i: -sum(adj[i].values()))]
        level = {i: 0 for i in sources}
        q = list(sources)
        while q:
            a = q.pop(0)
            for b in adj[a]:
                if b not in level and kind[b] != "out":
                    level[b] = level[a] + 1
                    q.append(b)
        core_max = max([level.get(i, 0) for i in range(n) if kind[i] != "out"] or [0])
        for i in range(n):
            if kind[i] == "out":
                level[i] = core_max + 1
            elif i not in level:                        # tied to nothing on the page: beside the inputs
                level[i] = min(1, core_max)
        ncol = max(level.values()) + 1
        if ncol < 2:
            return None
        cols = [[i for i in range(n) if level[i] == c] for c in range(ncol)]
        cols = [c for c in cols if c]
        for _ in range(2):                              # barycentres against the column before
            for k in range(1, len(cols)):
                pos = {g: j for j, g in enumerate(cols[k - 1])}
                def bary(g):
                    w = [(pos[o], c) for o, c in adj[g].items() if o in pos]
                    return sum(p * c for p, c in w) / sum(c for _, c in w) if w else len(pos) / 2
                cols[k].sort(key=bary)
        return cols

    @staticmethod
    def _pack_columns(dims, cols, W, H, margin, gap, title=(115.0, 38.0)):
        """Top-left positions for the blocks in columns (each column's blocks one under the other, top first), or None
        when a column runs off the sheet or into the title block."""
        right, bottom = W - margin, H - margin
        tb = (right - title[0], bottom - title[1], right, bottom)
        spots = [None] * len(dims)
        x = margin
        for col in cols:
            cw = max(dims[i][2] for i in col)
            y = margin
            for i in col:
                w, h = dims[i][2], dims[i][3]
                bx = x + (cw - w) / 2
                if bx + w > right + 1e-6 or y + h > bottom + 1e-6:
                    return None
                if bx < tb[2] and bx + w > tb[0] and y < tb[3] and y + h > tb[1]:
                    return None
                spots[i] = (bx, y)
                y += h + gap
            x += cw + gap
        return spots

    @staticmethod
    def _pack(dims, W, H, margin, gap, title=(115.0, 38.0)):
        """Top-left positions for blocks (w, h) in order on a W x H sheet, or None when they do not fit."""
        right, bottom = W - margin, H - margin
        tb = (right - title[0], bottom - title[1], right, bottom)        # KiCad's title block, bottom right
        placed = []

        def free(x, y, w, h):
            if x < margin - 1e-6 or y < margin - 1e-6 or x + w > right + 1e-6 or y + h > bottom + 1e-6:
                return False
            if x < tb[2] and x + w > tb[0] and y < tb[3] and y + h > tb[1]:
                return False
            return all(x + w + gap <= bx0 + 1e-6 or bx1 + gap <= x + 1e-6 or y + h + gap <= by0 + 1e-6 or by1 + gap <= y + 1e-6
                       for bx0, by0, bx1, by1 in placed)
        out = []
        for (_, _, w, h, _) in dims:
            cands = {(margin, margin)}
            for bx0, by0, bx1, by1 in placed:
                cands |= {(bx1 + gap, by0), (bx0, by1 + gap), (margin, by1 + gap), (bx1 + gap, margin)}
            best = None
            for x, y in sorted(cands, key=lambda c: (round(c[1], 3), round(c[0], 3))):
                if free(x, y, w, h):
                    best = (x, y)
                    break
            if best is None:
                return None
            out.append(best)
            placed.append((best[0], best[1], best[0] + w, best[1] + h))
        return out

    def _label_kinds(self, global_nets, supplies_here):
        """Global or local for every label on the sheet, one kind for labels that touch: a local label's text sits
        above its wire and a global label's flag is centred on its wire, so the two on neighbouring pins overlap. The
        layout kept room for either kind where a net's sheets were not known yet; here, if any label in a touching
        group must be global, the group is (a global label named once is harmless: KiCad's ERC does not flag it)."""
        labs = []
        for gi, (g, (ox, oy), _) in enumerate(self.placed):
            for oi, op in enumerate(g.ops):
                if op[0] == "label":
                    b = _label_box(op[1], (op[2][0] + ox, op[2][1] + oy), op[3], flag="either")
                    labs.append(((gi, oi), _label_kind(op, global_nets, supplies_here), b))
        parent = list(range(len(labs)))

        def root(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        order = sorted(range(len(labs)), key=lambda i: labs[i][2][0])
        for a_, i in enumerate(order):                     # sweep in x: only boxes that reach each other
            bi = labs[i][2]
            for j in order[a_ + 1:]:
                bj = labs[j][2]
                if bj[0] > bi[2] + 0.05:
                    break
                if _hit(bi, bj, 0.05):
                    parent[root(i)] = root(j)
        glob = {}
        for i, (_, g_, _) in enumerate(labs):
            glob[root(i)] = glob.get(root(i), False) or g_
        return {k: glob[root(i)] for i, (k, _, _) in enumerate(labs)}

    def emit(self, global_nets):
        supplies_here = {op[1] for g in self.groups for op in g.ops if op[0] == "power"}       # rails with a symbol on this sheet
        """Draw the laid-out groups onto the sheet (called by Design.write, once the whole design is known)."""
        if self.placed is None:
            self.layout()
        sh = self.sheet
        for g in self.groups:                             # names a line can replace, now the sheets' nets are known
            g.lift_names(global_nets)
            wires.tidy(g)
            g.join_labels(global_nets)
            wires.wire_nets(g, global_nets)
            wires.tidy(g)
            if self.conv.get("bundles", "bus") == "bus":
                g.room_for_buses(global_nets)
        self.layout(quiet=True)                             # the blocks grew with their lines
        final = self._label_kinds(global_nets, supplies_here)
        for gi, (g, (ox, oy), (x0, y0, x1, y1)) in enumerate(self.placed):
            sh.block(x0, y0, x1, y1, g.title)
            mv = lambda p, ox=ox, oy=oy: (snap(p[0] + ox), snap(p[1] + oy))
            for oi, op in enumerate(g.ops):
                kind = op[0]
                if kind == "part":
                    inst = op[1]
                    ra = (mv(inst.ref_at[:2]) + tuple(inst.ref_at[2:])) if inst.ref_at else None
                    va = (mv(inst.val_at[:2]) + tuple(inst.val_at[2:])) if inst.val_at else None
                    sh.add(inst.lib, inst.ref, inst.value, mv(inst.at), rot=inst.rot, unit=inst.unit,
                           footprint=inst.footprint, fields=inst.fields, fields_left=inst.fields_left,
                           fields_above=inst.fields_above, fields_below=inst.fields_below, ref_at=ra, val_at=va,
                           mirror=getattr(inst, "mirror", None))
                elif kind == "wire":
                    sh.wire(*[mv(p) for p in op[1]])
                elif kind == "junction":
                    sh.junction(mv(op[1]))
                elif kind == "nc":
                    sh.nc(mv(op[1]))
                elif kind == "power":
                    _, rail, pt, rot = op
                    sh.power(power_symbol(rail), mv(pt), rot=rot, value=rail)
                elif kind == "flag":
                    sh.power(stock("power", "PWR_FLAG"), mv(op[1]), rot=op[2] if len(op) > 2 else 0)
                    sh.junction(mv(op[1]))
                elif kind == "label":
                    name, pt, d = op[1], op[2], op[3]
                    if final[(gi, oi)]:
                        q = mv(pt)
                        sh.items.append(["global_label", kisch.Q(name), ["shape", "bidirectional"], ["at", q[0], q[1], _rot_of(d)],
                                         ["fields_autoplaced", "yes"],
                                         kisch.effects(justify="left" if _rot_of(d) in (0, 90) else "right"),
                                         ["uuid", kisch.Q(kisch.uid())]])
                    else:
                        sh.label(name, mv(pt), _rot_of(d))
                elif kind == "llabel":
                    _, name, pt, d = op
                    sh.label(name, mv(pt), _rot_of(d))
                elif kind == "text":
                    sh.text(op[1], mv(op[2]), size=1.27)


def _label_kind(op, global_nets, supplies_here):
    tag = op[4] if len(op) > 4 else None
    if tag == "rail?":
        return op[1] not in supplies_here
    return op[1] in global_nets or tag == "global"


def resolve(design):
    """Nets named on more than one sheet: they get global labels."""
    where = {}
    for pg in getattr(design, "pages", []):
        for g in pg.groups:
            for op in g.ops:
                if op[0] == "label" and (len(op) < 5 or op[4] != "rail?"):   # a supply's label: local if its symbol is there
                    where.setdefault(op[1], set()).add(pg.sheet.filename)
    return {n for n, s in where.items() if len(s) > 1}


def intended(design):
    """Every connection the pages asked for: {net: [[ref, pin], ...]}."""
    nets = {}
    for pg in getattr(design, "pages", []):
        for n, pins in pg.nets.items():
            nets.setdefault(n, set()).update(pins)
    return {n: sorted([list(p) for p in pins]) for n, pins in nets.items()}


def check_netlist(netlist, want):
    """What KiCad's netlist does differently from what was asked: pins missing, a net split in two,
    two nets joined."""
    problems, of = [], {}
    for name, pins in want.items():
        nets = set()
        for r, p in pins:
            n = netlist.pin.get((r, str(p)))
            if n is None:
                problems.append(f"{r}.{p} ({name}) is not in the netlist")
            else:
                nets.add(n)
        if len(nets) > 1:
            problems.append(f"{name} is split in {len(nets)} nets")
        for n in nets:
            of.setdefault(n, set()).add(name)
    for n, names in of.items():
        if len(names) > 1:
            problems.append(f"{', '.join(sorted(names))} are joined")
    return problems
