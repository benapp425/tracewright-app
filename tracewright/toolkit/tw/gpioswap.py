"""GPIO pins chosen from the layout: a signal that needs only a plain GPIO -- an LED, a button, a chip select, an enable, an
interrupt -- moved to the pin of its microcontroller that faces the part it goes to, so the lines leave the chip in the
order their parts sit and do not cross. What a designer does once the board is placed, before routing.

    plan = propose(project)        {"chips", "moves": [{net, ref, from, to, from_name, to_name}], "swaps": {ref: {pin: pin}},
                                    "crossings_before", "crossings_after", "length_before", "length_after", "lines"}
    apply(project, plan)           as tw.pinplan: design/pin-plan.json (the schematic generator draws each net on its new
                                   pin), the schematic generated again, the board updated, the moved nets' copper taken
                                   up, docs/pin-plan.md and the firmware pin map

What may move, by chip family (the pin names on the symbol say which pins are GPIO):
  every family     a net declared swap="gpio" (g.net(u, pin, "LED_R", swap="gpio") or tracewright.json nets), or one
                   named for a plain GPIO job (LED, BTN, SW, CS, EN, INT, IRQ, RST, BUZZER ...), between GPIO pins
  ESP32, nRF52     also UART, SPI, I2C and PWM lines: the GPIO matrix routes those peripherals to any pin
Never: boot straps, debug (SWD, JTAG), crystal and USB pins, flash pins, ADC lines (only some pins have an ADC), timer and
fixed-function lines on STM32, AVR and RP2040, a net declared swap="no", or one in tracewright.json pinplan.fixed. BGA
chips are left to tw.pinplan (their escapes decide).

The cost is the crossings between the lines from each pin to the part it goes to (from just outside the pin, the way it
leaves the chip), then length, plus a little for every net moved: the fewest moves that untangle it.
"""
import collections, math, re

from . import geom

MM_PER_CROSSING = 25.0      # a crossing is worth this much length
MM_PER_MOVE = 1.5           # each moved net costs this: no moves for nothing

FAMILIES = [                # (name, value pattern, GPIO pin-name pattern, reserved pin names, matrix)
    ("ESP32-C3", r"ESP32-?C3", r"^(GPIO|IO)(\d+)$", {2, 8, 9, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21}, True),
    ("ESP32-S3", r"ESP32-?S3", r"^(GPIO|IO)(\d+)$", {0, 3, 19, 20, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 43, 44, 45, 46}, True),
    ("ESP32-S2", r"ESP32-?S2", r"^(GPIO|IO)(\d+)$", {0, 19, 20, 26, 27, 28, 29, 30, 31, 32, 45, 46}, True),
    ("ESP32", r"ESP32", r"^(GPIO|IO)(\d+)$", {0, 1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12, 15}, True),
    ("RP2040", r"RP2040|RP2350|PICO", r"^(GPIO|GP)(\d+)$", set(), False),
    ("nRF52", r"NRF5[23]", r"^P([01])\.(\d+)$", {"P0.00", "P0.01", "P0.09", "P0.10", "P0.18"}, True),
    ("STM32", r"STM32", r"^P([A-K])(\d{1,2})$", {"PA13", "PA14", "PA15", "PB3", "PB4", "PH0", "PH1", "PC14", "PC15", "PB2"}, False),
    ("AVR", r"ATTINY|ATMEGA|AVR", r"^P([A-F])(\d)$", {"PB5"}, False),
    ("MCU", r".", r"^(GPIO|IO|GP|P[A-K]|P\d\.)(\d+)$", set(), False),
]
INPUT_ONLY = {"ESP32": {34, 35, 36, 37, 38, 39}, "STM32": {"PC13"}}      # PC13: 3 mA at most, no faster than 2 MHz
PLAIN = re.compile(r"(^|_)(LED|LEDS?\d*|BTN|BUTTON|SW|KEY|CS|NCS|SS|NSS|CE|EN|ENABLE|PWR_EN|INT\d?|IRQ|DRDY|"
                   r"ALERT|READY|RDY|RST|RESET|GPIO\d*|IO\d+|STATUS|DET|DETECT|CD|WAKE|SHDN|SLEEP|STBY|STANDBY|FAULT|"
                   r"PGOOD|PG|DIR|MODE|SEL|FIRE|ARM|RELAY|LOAD)(_?N|_B|\d+)?($|_)", re.I)
PERIPH = re.compile(r"(^|_)(TX|RX|TXD|RXD|RTS|CTS|UART\d*|USART\d*|SCK|SCLK|MOSI|MISO|SDI|SDO|COPI|CIPO|SDA|SCL|I2C\d*|"
                    r"SPI\d*|PWM\d*|BUZZER|BUZZ|BEEP|FAN|HEATER|SERVO|MOTOR)($|_|\d)", re.I)   # timers on STM32: matrix only
NEVER = re.compile(r"USB|SWD|SWCLK|SWDIO|SWO|JTAG|(^|_)(TCK|TMS|TDI|TDO|AIN\d*|DAC\d*|CAN\w*|I2S\w*|MCO\d*|SD_\w+)($|_)|"
                   r"XTAL|OSC|XIN|XOUT|CLK_IN|BOOT|STRAP|ADC|ANALOG|SENSE|VBAT|QSPI|SDIO|AUDIO|ETH|RMII|MDIO|NFC", re.I)


def _short(n):
    return (n or "").rsplit("/", 1)[-1]


def family(value):
    v = (value or "").upper()
    for name, pat, pin_pat, reserved, matrix in FAMILIES:
        if re.search(pat, v):
            return {"name": name, "pin": re.compile(pin_pat), "reserved": reserved, "matrix": matrix}
    return None


def _pin_key(fam, pin_name):
    """The pin's GPIO identity ("PA5", 12, "P0.13"), or None when it is not a GPIO pin."""
    name = re.split(r"[/ ,(]", (pin_name or "").strip())[0].upper()
    m = fam["pin"].match(name)
    if not m:
        return None
    if fam["name"].startswith("ESP32") or fam["name"] == "RP2040":
        return int(m.group(2))
    return name


def _is_bga(fp):
    nums = {p.num for p in fp.pads}
    return len(nums) >= 16 and all(re.match(r"^[A-Z]{1,2}\d{1,2}$", n or "") for n in nums)


def movable(net, fam, kinds, declared, fixed):
    """Whether a net may change GPIO pin on a chip of this family, and why not."""
    s = _short(net)
    swap = (declared.get(net) or declared.get(s) or {}).get("swap")
    if s in fixed or net in fixed or swap == "no":
        return False, "kept by the design"
    if swap == "gpio":
        return True, "declared"
    if kinds.get(net) in ("power", "ground", "pair", "clock", "fast", "rf", "analog"):
        return False, kinds[net]
    if NEVER.search(s):
        return False, "a fixed function"
    if PLAIN.search(s):
        return True, "plain GPIO"
    if fam["matrix"] and PERIPH.search(s):
        return True, "GPIO matrix"
    return False, "not known to be a plain GPIO"


def _hungarian(cost):
    """Rows to columns at least cost (rows <= columns): [column of each row]."""
    n, m = len(cost), len(cost[0]) if cost else 0
    INF = float("inf")
    u, v, p, way = [0.0] * (n + 1), [0.0] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [INF] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], INF, 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    out = [None] * n
    for j in range(1, m + 1):
        if p[j]:
            out[p[j] - 1] = j - 1
    return out


def _names(project):
    """(ref, pad) -> the symbol pin's name, from KiCad's netlist (a board's pads do not always carry it)."""
    import os
    try:
        from .netlist import Netlist
        nl = Netlist.load(os.path.join(project.build, f"{project.stem}.net"))
        return {k: v.get("name", "") for k, v in nl.pin_info.items()}
    except Exception:
        return {}


def _chips(b, pname):
    """Microcontrollers on the board: (footprint, family)."""
    out = []
    for fp in b.fp_list:
        if not re.match(r"^(U|IC|MOD|M)\d", fp.ref or "") or len(fp.pads) < 8 or _is_bga(fp):
            continue
        fam = family(getattr(fp, "value", "") or "")
        if fam is None:
            continue
        gpio = sum(1 for p in fp.pads if _pin_key(fam, pname(fp, p)) is not None)
        if gpio >= 4 and (fam["name"] != "MCU" or gpio >= 8):
            out.append((fp, fam))
    return out


def propose(project, board=None, log=print):
    from .board import Board
    b = board or Board.load(project.pcb)
    cfg = getattr(project, "cfg", None) or {}
    fixed = set((cfg.get("pinplan") or {}).get("fixed") or [])
    try:
        from . import netmodel
        recs = netmodel.for_project(project).records
    except Exception:
        recs = {}
    kinds = {n: (r or {}).get("kind") for n, r in recs.items()}
    declared = {n: r or {} for n, r in recs.items()}
    pads_of = collections.defaultdict(list)
    for fp in b.fp_list:
        for p in fp.pads:
            if p.net and not p.net.startswith("unconnected-"):
                pads_of[p.net].append((fp, p))
    chips, moves, swaps, kept = [], [], {}, []
    tot = {"cb": 0, "ca": 0, "lb": 0.0, "la": 0.0}
    names = _names(project)
    pname = lambda fp, p: p.pinfunction or names.get((fp.ref, p.num), "")
    from .pinplan import _units
    units = _units(project)                               # a chip drawn in several units: a net stays in its own
    for fp, fam in _chips(b, pname):
        if fp.ref in fixed:
            continue
        cx = sum(p.x for p in fp.pads) / len(fp.pads)
        cy = sum(p.y for p in fp.pads) / len(fp.pads)

        def exit_of(p):                                   # just outside the pin, the way its line leaves the chip
            dx, dy = p.x - cx, p.y - cy
            if abs(dx) >= abs(dy):
                return (p.x + math.copysign(1.0, dx), p.y)
            return (p.x, p.y + math.copysign(1.0, dy))

        def far_of(net):                                  # the nearest part the net goes to, off this chip
            others = [(f, q) for f, q in pads_of.get(net, []) if f is not fp]
            if not others:
                return None
            f, q = min(others, key=lambda fq: geom.dist((fq[1].x, fq[1].y), (cx, cy)))
            return (q.x, q.y)
        slots, nets_here, fixed_lines, why_not = {}, {}, [], {}
        for p in fp.pads:
            key = _pin_key(fam, pname(fp, p))
            net = p.net if p.net and not p.net.startswith("unconnected-") else None
            reserved = key is None or key in fam["reserved"]
            if net:
                same = [q for f, q in pads_of[net] if f is fp]
                ok, why = movable(net, fam, kinds, declared, fixed) if len(same) == 1 and not reserved else (False, "reserved pin")
                far = far_of(net)
                if ok and far is not None:
                    nets_here[net] = p.num
                    slots[p.num] = p
                    continue
                if kinds.get(net) not in ("power", "ground") and not re.match(r"^\+|^-|GND|^V(CC|DD|SS)", _short(net), re.I):
                    why_not[_short(net)] = why
                if far is not None and kinds.get(net) not in ("power", "ground"):
                    fixed_lines.append((exit_of(p), far))
            elif not reserved:
                slots[p.num] = p                          # a free GPIO pin: a net may move onto it
        if len(nets_here) < 2 and not (nets_here and len(slots) > len(nets_here)):
            continue
        nets = sorted(nets_here)
        pins = sorted(slots, key=lambda n: (len(n), n))
        far = {n: far_of(n) for n in nets}
        inputs_only = INPUT_ONLY.get(fam["name"], set())

        unit = lambda pin: units.get(fp.ref, {}).get(str(pin), 1)

        def allowed(net, pin):
            if unit(pin) != unit(nets_here[net]):
                return False
            k = _pin_key(fam, pname(fp, slots[pin]))
            if k in inputs_only and not re.search(r"BTN|BUTTON|SW|KEY|INT|IRQ|DRDY|ALERT|DET|CD|RDY|READY|PG|FAULT", _short(net), re.I):
                return False
            return True

        def line(net, pin):
            return (exit_of(slots[pin]), far[net])

        def cost(assign):                                 # assign: net -> pin
            ls = [line(n, q) for n, q in assign.items()]
            cross = 0
            for i in range(len(ls)):
                for j in range(i + 1, len(ls)):
                    cross += geom.segments_cross(ls[i][0], ls[i][1], ls[j][0], ls[j][1])
                for a, c in fixed_lines:
                    cross += geom.segments_cross(ls[i][0], ls[i][1], a, c)
            length = sum(geom.dist(a, c) for a, c in ls)
            moved = sum(1 for n, q in assign.items() if q != nets_here[n])
            return cross, length, cross * MM_PER_CROSSING + length + moved * MM_PER_MOVE

        def improve(assign):
            best = cost(assign)[2]
            for _ in range(20):
                changed = False
                for n in nets:
                    for q in pins:
                        if q == assign[n] or not allowed(n, q):
                            continue
                        holder = next((m for m, r in assign.items() if r == q), None)
                        if holder is not None and not allowed(holder, assign[n]):
                            continue
                        trial = dict(assign)
                        trial[n] = q
                        if holder is not None:
                            trial[holder] = assign[n]
                        c = cost(trial)[2]
                        if c < best - 1e-6:
                            assign, best, changed = trial, c, True
                if not changed:
                    break
            return assign
        cur = dict(nets_here)
        c0 = cost(cur)
        cands = [improve(dict(cur))]
        big = 1e6
        mat = [[geom.dist(exit_of(slots[q]), far[n]) if allowed(n, q) else big for q in pins] for n in nets]
        cols = _hungarian(mat)
        if None not in cols:
            cands.append(improve({n: pins[c] for n, c in zip(nets, cols)}))
        best = min(cands, key=lambda a: cost(a)[2])
        c1 = cost(best)
        if c1[0] > c0[0] or (c1[0] == c0[0] and c1[1] > c0[1] - 1.0):
            best, c1 = cur, c0                            # nothing worth a change
        tot["cb"] += c0[0]; tot["ca"] += c1[0]; tot["lb"] += c0[1]; tot["la"] += c1[1]
        mv = [{"net": n, "ref": fp.ref, "from": nets_here[n], "to": best[n],
               "from_name": pname(fp, slots[nets_here[n]]), "to_name": pname(fp, slots[best[n]])}
              for n in nets if best[n] != nets_here[n]]
        moves += mv
        if mv:                                            # a permutation of the pins involved, free ones included
            before = {q: n for n, q in nets_here.items()}
            after = {q: n for n, q in best.items()}
            involved = sorted(set(before) | set(after), key=lambda n: (len(n), n))
            perm = {}
            for n in nets:
                if nets_here[n] != best[n]:
                    perm[nets_here[n]] = best[n]
            freed = [q for q in involved if q in before and q not in after]      # a net left it: free now
            taken = [q for q in involved if q in after and q not in before]      # a free pin a net took
            for a, c in zip(sorted(taken, key=unit), sorted(freed, key=unit)):                 # what the script drew on the free pin (its no-connect) moves
                perm[a] = c
            swaps[fp.ref] = perm
        chips.append({"ref": fp.ref, "family": fam["name"], "movable": len(nets), "free_pins": len(slots) - len(nets),
                      "crossings": [c0[0], c1[0]], "length": [round(c0[1], 1), round(c1[1], 1)],
                      "kept": sorted(f"{k} ({v})" for k, v in why_not.items())[:12]})
    if not chips:
        lines = ["no microcontroller with GPIO lines that may move (its value names the family: STM32, ESP32, RP2040, nRF52, "
                 "ATtiny; BGA parts go through the breakout pin plan)"]
    elif not moves:
        lines = [f"the GPIO lines already leave {', '.join(c['ref'] for c in chips)} in the order their parts sit: "
                 f"{tot['cb']} crossings, nothing to move"]
    else:
        lines = [f"{len(moves)} GPIO line{'s' if len(moves) > 1 else ''} to move on {', '.join(sorted({m['ref'] for m in moves}))}: "
                 f"{tot['cb']} crossings before, {tot['ca']} after; {tot['lb']:.0f} mm of lines before, {tot['la']:.0f} mm after"]
        lines += [f"{_short(m['net'])}: {m['ref']} pin {m['from']} ({m['from_name']}) -> pin {m['to']} ({m['to_name']})" for m in moves]
    log(lines[0])
    import os
    can = os.path.exists(os.path.join(project.root, "design", "schematic.py"))   # drawn from a script: redrawn on the new pins
    return {"kind": "gpio", "can_apply": can, "chips": chips, "moves": moves, "swaps": swaps, "crossings_before": tot["cb"],
            "crossings_after": tot["ca"], "length_before": round(tot["lb"], 1), "length_after": round(tot["la"], 1), "lines": lines}


def apply(project, plan, log=print):
    """The moves made: the pin plan saved and the schematic drawn with it (tw.pinplan.apply), the moved nets' old copper
    taken up (it would join the wrong pins), the firmware pin map written again. A schematic that is not generated from a
    script cannot be redrawn: the plan is saved and the moves said, for the user to make."""
    import os
    from . import pinplan
    if not plan.get("moves"):
        return {"saved": False, "moves": 0}
    script = os.path.join(project.root, "design", "schematic.py")
    if not os.path.exists(script):
        return {"saved": False, "moves": len(plan["moves"]), "error": "the schematic is not drawn by design/schematic.py: "
                "move these nets on the sheets by hand -- " + "; ".join(plan["lines"][1:])}
    nets = sorted({m["net"] for m in plan["moves"]})
    out = pinplan.apply(project, dict(plan, why="GPIO moved to the pins that face the parts they go to (tw.gpioswap)",
                                      intro="GPIO moved to the microcontroller pins that face the parts they go to: "
                                            "the firmware's pin map follows (firmware/pins.h)."), log=log)
    if out.get("error"):
        return out
    if project.has_pcb():                                 # copper on a moved net now joins the wrong pins
        from .pcb import client
        client.apply(project, [{"op": "delete", "nets": nets, "kinds": ["track", "via"]}])
    if os.path.exists(os.path.join(project.root, "firmware", "pins.h")):
        try:                                              # the firmware's pin map, written again from the new schematic
            from . import firmware
            from .netlist import Netlist
            firmware.write(project, Netlist.load(os.path.join(project.build, f"{project.stem}.net")))
            out["firmware"] = "firmware/pins.h"
        except Exception as e:
            out["firmware_error"] = f"{type(e).__name__}: {e}"[:200]
    out["unrouted"] = nets
    return out
