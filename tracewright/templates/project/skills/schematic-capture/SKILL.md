---
name: schematic-capture
description: Draw or change the schematic - generate it with tw.sch for new designs, or edit the existing sheets in place - to professional conventions (functional blocks, left-to-right flow, notes, filled title blocks, theme colours only) and readability checks. Use for any schematic work.
---
# Schematic capture

**Start each chip from its data sheet's typical application.** Save its data sheet (`parts` action datasheet), ask
where the typical application circuit and the layout example are (`parts` action pages), look at them (show: the pages;
read: a pin table as text), and draw
the chip's circuit from them: the same parts in the same places, with this design's values worked out (output
divider, inductor, input and output capacitance, soft-start) and the page cited in the part's `why=`. Depart from it
only for a reason, and say the reason there. The layout example is what `place` and `arrange` keep to later.

**New design** -- write `design/schematic.py` and let `tw.sch.auto` lay the sheets out (worked example:
`tools/tw/examples/auto_demo.py`). `./tw api sch` prints every drawing call with its arguments, `./tw api sch decouple` one
in full: no need to read the engine's source. Say what connects, grouped by function; place no coordinates:
- `p = Page(d, sheet, base=100, catalog=CAT)`; `g = p.group("3.3 V REGULATOR")` (one titled block per function);
  `u = g.part("LDO", "U", ref="U1")` -- the group's main part; later parts go to its right. A single-row
  connector faces its circuit by itself (`face="auto"`: mirrored so its pins point right when it opens the group,
  left when it follows other parts; pin 1 stays on top) -- no need to rotate connectors by hand.
- On a part's pins: `g.power(u, pins, "+3V3", flag=False)` (supplies up, ground down; sideways at connectors;
  several pins of one rail on the same side share a bar and one symbol),
  `g.decouple(u, pin, ["C100n", "C10u"], "+3V3")`, `g.pull(u, pin, "R10k", "+3V3" or "GND", net="RESET")`,
  `g.series(u, pin, "R22", "USB_D_P", before="MCU_D_P")`, `g.indicator(u, pin, "R1k", "LED_G")`,
  `g.crystal(u, "XI", "XO", "Y16M", ["C18p", "C18p"])`, `g.net(u, pins, "I2C_SDA")`, `g.nc(u, pins)`,
  a buck converter's whole output, drawn as its data sheet does (inductor, output capacitors, divider wired back to the
  feedback pin, bootstrap capacitor): `g.switcher(u, "SW", "FB", "+3V3", "L4u7", ["C22u", "C22u"], ("R100k", "R22k"),
  boot=("BST", "C100n"), current=2)`; `diode="D_SS34"` for one without its own low side.
- Alone in a group: `g.led("+3V3", "R1k", "LED_R")`; a divider: `g.divider("VBAT", "VBAT_SENSE", "R100k", "R33k",
  cap="C100n", kind="analog")` (rail, resistor, the tap labelled, resistor, ground; the filter capacitor beside);
  a signal through two-pin parts, on one line: `g.chain("SNS_N", "R470", "AMP_INN", "R10k", "AMP_OUT",
  taps={"AMP_OUT": [("TP", None)]})` -- filters, feedback, sense lines, an LED (`g.chain("LED_RUN", "R1k", "LED_RUN_A",
  "LED_G", "GND")`), matching networks: use it rather than placing the parts one by one. Two parts side by side between
  the same nets are one step, a list: `g.chain("RF_A", ["L2n5", "C3p0"], "RF_B")`. In the same group as the connector or
  chip whose net it starts or ends in, a chain runs straight on from that pin, so put a filter in its connector's group.
  A part between two pins of one chip (a converter's inductor, a pair's termination) stands at them:
  `g.across(u, "9", "7", "L15u", ("RADIO_DCC", "RADIO_VREG"), taps={"RADIO_VREG": [("C470n", "GND")]})`; half a bridge: `g.bridge_leg("NMOS", "NMOS", "GATE_UH",
  "GATE_UL", "PHASE_U", "+24V", shunt="SHUNT", sense=("SNS_U_P", "SNS_U_N"), caps=["C10u"])`;
  notes: `g.note("C2 22u keeps the LDO stable.", near="C2")`.
- Notes come in two layers. On the sheet: one plain line an engineer reads at a glance, beside the part it is about:
  `g.note("Boot straps: IO2, IO8 high", near=r202, why="IO2 must be high at reset (ESP32-C3 data sheet ch. 4); IO8 ...")`.
  Sheets people draw carry a handful of notes (a median of three or four per sheet across 184 measured): keep to the
  few a builder must see on the sheet and put the rest in `why=`.
  The reasoning, numbers and data sheet references go in `why=` (or `g.why(part, text)` alone): the design notes,
  kept off the sheet, shown in the app beside the part. No paragraphs and no chapter references on the sheet. For a
  schematic that is not script-drawn, the `notes` tool adds them.
- A part KiCad has no symbol or footprint for: `library` action make with its LCSC code puts both in the project's library
  "parts" (compare the pins and pads with the data sheet), then `stock("parts", "<name>")` in the catalog.
- A stock module symbol with every GPIO down one side (ESP32-C3-WROOM-02) crowds its LEDs, buttons and pull-ups out
  of their pins: draw it with `make_ic` from the data sheet's pin table instead, pins grouped by function on both sides
  with gaps (None) between the pins that carry parts.
- Give each plain GPIO job (an LED, a button, a chip select, an enable, an interrupt) a pin on the side of the chip
  that will face its part on the board, and declare the ones that may move: `g.net(u, pin, "LED_R", swap="gpio")`
  (`swap="no"` keeps one where it is). After placement `pins` moves them to the pins that face their parts; boot
  straps, debug, crystal, USB and ADC pins never move.
- Decoupling is drawn by part (conventions `decoupling`: "auto"): at the pin for a part with a few supply pins, the
  capacitors on the wire from the pin to the rail; one row per rail beside a part with many (a BGA, four or more
  decoupled pins). A divider whose tap feeds a pin of the same block stands at that pin. Supply pins down one side
  share one bar and symbol.
- Draw support parts at the pin they serve: `g.pull(u, "EN", "R10k", "+3V3", net="EN", cap="C1u")` for an RC on an
  enable, `decouple` for supply pins, `series` for line parts. Give every connector pin's net its signal's name, and
  every sheet its title.
- `p.layout()` per page lays the blocks out by signal flow -- a block with an input connector (power, USB, battery,
  debug) on the left, a block with an output connector on the right, the rest in between by what they share -- in
  columns when that takes no more room than rows (conventions `layout`: "rows" turns it off). finish() scores how each
  sheet reads (`readability`: crossings, corners, crowded labels, page fill, flow): fix what a sheet loses points for.
- `p.layout()` per page, then `d.write(hw)` and `tw.sch.finish(project)`: it reports `connections` ("as asked", or
  what KiCad's netlist does differently -- fix those before anything else), `crowded` (patterns drawn aside
  because there was no room at the pin: give the group more room or split it) and `plot` (the sheets as KiCad
  plots them: every place text overlaps text, a wire, a symbol or a block border, read from the strokes -- fix each
  one, it is what the user will see), `notes` (notes to rewrite: too long, or not beside a part) and `critic` (notes
  far from their parts, support parts drawn away from their pin, connector pins without names, sheets without titles). The engine sizes text with KiCad's own glyph widths (tw.font), so what it
  places clear is clear on the plot. Signals leaving a group get labels; signals on several sheets get global
  labels, redrawn in the project's style. In the hierarchical style, four or more signals between the same sheets
  travel as one bus ({GPIO_SD}: one pin and one line on the cover page, the signals named on each sheet), and the
  cover page is laid out again around its sheets' pins; leave the sheet symbols' places and sizes to it.
- Decoupling rows (a part with many supply pins) name the pins they serve under them ("near U1 pins P12, R4"), and
  the layout is asked to keep those parts at those pins (a BGA's small capacitors on the bottom).
- Run it with `./tw schematic`, in the foreground: under a minute even for a big BGA. It prints each sheet as it is
  laid out, then finish's steps, and ends with "Schematic done ..." (report in build/schematic-report.json) or
  "Schematic failed ...". Do not run it in the background or watch it with monitors.

For what the patterns cannot draw, the low-level builder (`tools/tw/examples/demo_board.py`):
- A `catalog()` of `Part(symbol, footprint, value, MPN, manufacturer, LCSC, datasheet)`; stock symbols with
  `stock("Device", "R")`; new ICs with `make_ic(...)` from the data sheet's pin table (name every pin exactly as
  the data sheet does; stacked pins hidden on the visible one).
- Follow the lesson `schematic-conventions`: a cover sheet (`Design(..., title=, company=)`, `d.contents`,
  `notes`), one sheet per function (`d.sheet(..., description=)`), each function in a `block(x1, y1, x2, y2,
  "TITLE")` -- thin, unfilled, no colours. Signal flow left to right; supplies up, ground down.
- Parts where they act: `pin_cap(ic, pin, caps, rail)` for decoupling at the pin, `pull(point, R, rail)` for
  pull-ups on a line, `inline(ic, pin, R)` for series parts, `pin_lab` stubs with labels on busy pins,
  hierarchical labels between sheets. Dashed `zone`s + caption around hot loops, switch nodes, crystals, pairs.
  If the project's schematic style is flat, draw it this way anyway: `finish` redraws the sheets flat.
- Notes next to the parts they explain (`note`): the formula for a value, the current, the rating margin, the
  layout constraint -- a line or two, written like an engineer's markup. The cover: the board's name, one line on
  what it is, `d.contents`, a short numbered `notes` list, revisions. Never: tool instructions, explanations of
  how labels work, part counts, text inside sheet symbols, review checklists or firmware requirements (docs/).
- Run `./tw schematic` (the script ends with `tw.sch.finish(project)`: upgrade + the project's style + ERC + netlist), then
  `run_checks` with `sch.*` (incl. `sch.style`, `sch.text` for the notes, and `sch.pinout`: every symbol's pins
  against the real part's pinout), `bom.*` (incl.
  `bom.package`, and `bom.code`: each order code is the part drawn), `power.domains` (parts on different rails wired together), `power.regulators`,
  `power.thermal` (declare the rails' currents), `power.decoupling`, `lessons.*`. Look at every sheet with `render`.

**Existing schematic** -- change it in place: `tw.sch.edit.set_fields` for fields (values, MPN, LCSC),
`set_flags` for DNP, `rename_net` for a net's name, or make the edit in KiCad live. The user edits the same way from
the app (a part's card, a label on the sheet): their edits arrive in your next turn's context -- fold them into
design/schematic.py before you run it again, or the script puts the old values back. Take a `snapshot` first. If KiCad has the schematic open, save it there before editing
the file and reload it after (the `kicad` tool does both). `./tw style` shows how the sheets are joined;
`./tw style flat` or `./tw style hierarchical` redraws them the other way, proved against KiCad's netlist.

Rules: 1.27 mm grid; 3.81 mm pins for 2-digit numbers next to no-connect flags, 5.08 mm for 3 digits; never let
two wires of different nets share a line; one name per rail; PWR_FLAG where a rail enters; every placed part
has Value, Footprint, MPN, Manufacturer, LCSC.
