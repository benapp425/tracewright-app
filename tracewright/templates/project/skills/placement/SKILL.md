---
name: placement
description: Place the footprints on the board with intent - outline and mounting first, then connectors, the processor, power stages and decoupling - live, in visible steps the user can steer. Use when laying out or rearranging parts.
---
# Placement

Place in four stages and say why for every part. Each `place` call carries the stage (fixed: connectors, holes and
what the floorplan fixed; main: the main chips; support: their decoupling, crystals, pull-ups and filters; rest) and
a `why` on every move: one plain line the user reads when they pick the part ("2 mm from U3 pin 7, GND via beside
it", "at the left edge: the cable comes in there"). Mark a stage done (`done: true`); if the user asked to check
each stage, the tool tells you to stop and wait. Keep the user's constraints (Placement panel: a part near a pin,
parts together, a part away from others, at an edge, on a side) and add your own where they matter (`constraints`).
`board` what=placement shows the score and its parts (short connections, few crossings, decoupling at the pins,
connectors at the edge, constraints kept, hot parts apart): read it after each stage and fix what scores low.

1. The stack-up first (`stackup`): decide the copper layers from the design -- 2 for simple, slow boards; 4 once
   there is anything fast, a fine-pitch part to fan out or EMC to meet; 6 or more for several fast interfaces or a
   BGA with many rows -- which are signal layers (and their routing direction) and which are planes (and their
   nets), and say why in a sentence. Within the agreed layer count; changing it is the user's call.
   `sync_board` (update the board from the schematic) makes the board with that many layers; new parts appear
   parked right of the board. `stackup` apply once the outline is drawn puts the build and the plane pours on.
2. Outline and mounting holes (ask the user about size and shape if it is not in the requirements). With a
   floorplan from a guided start (`./tw floorplan`), `./tw floorplan apply` does this and step 3's positions:
   the outline, each block's area on Dwgs.User, the connectors and holes where the user agreed or dragged them.
3. Connectors on the edges where their cables go, facing out (check the footprint's "PCB edge" mark). Place
   each block's parts inside its floorplan area, on the side the floorplan gives it (a block or connector "on the
   bottom side" goes on B: `side: B` in `place`); `placement.floorplan` checks connectors and holes against it.
4. The processor / main IC, then power stages: switcher, inductor and input capacitors in the tightest loop;
   regulator input and output capacitors at their pins.
5. Decoupling capacitors at the supply pins they serve, with a short ground return; on the same side, except under a
   BGA, where there is no room on top: its small capacitors (2.2 uF and less) go on the bottom, each beside the via
   of the ball it serves (after `fanout`), and its bulk capacitors around it on top. The schematic records which pin a
   capacitor drawn aside serves ("near U1 pin P12" on the sheet, a `near` constraint, `side` B for a BGA's small ones):
   keep those. Parts on both sides make the assembly two-sided (it costs more); if the requirements say top only,
   keep everything on top and say what that costs the BGA.
6. Crystals right at their pins; sensitive analog away from switch nodes; RF parts per their keep-outs.
7. Everything else by signal flow; refs readable, polarity marks visible.

The placement solver (`arrange`) does steps 4 to 7 for you in about ten seconds once the connectors, holes and stack-up
are in place: the main chips where their connections pull them (inside their floorplan blocks), each decoupling
capacitor, pull-up and series part at the pin it serves, small parts in rows, nothing overlapping, the channels between
the chips left open for their tracks. It works best the way a layout is shared out: you place what carries intent (the
power stage, the hot loop, the chips that must face a connector) and lay down the rules, the solver places the many small
parts round them. Give it the rules first -- `place` constraints (near a pin, together, away, at an edge, on a side) for
what matters to this design: the protection at its connector, a crystal near its pins, a divider at its feedback pin --
and it tells you each one it could not keep, with the distance it reached: make room there, or place those by hand. A
rule names the pin it is about (`U3.7`), not only the part. Then look at what it did (`render`, `board` what=placement)
and move by hand (`place`) what you would place differently; say why. `arrange` with propose shows its result as ghosts
when the user wants to choose. Use it instead of working out coordinates part by part: it is better at geometry than
reasoning about it, and running it again after a change costs seconds.

Once the parts are placed and before routing, `pins` (kind gpio) checks the microcontroller's lines: signals that need
only a plain GPIO (LEDs, buttons, chip selects, enables, interrupts; on ESP32 and nRF52 also UART, SPI, I2C and PWM)
moved to the pins that face their parts, so the lines leave the chip in the order their parts sit. When it finds
crossings to remove, apply it (the schematic is drawn on the new pins, the board follows) and tell the user each move:
their firmware's pin map changes (docs/pin-plan.md, firmware/pins.h). Ask first if they already wrote firmware.

Work a functional group at a time with `place` (it animates live in KiCad and in the app), say what the group
is and why it sits there, and `show` / `annotate` when you want the user's opinion. After each group run
`run_checks` with `pcb.placement`, `placement.escape` (every pad has room for a track to leave it),
`power.decoupling` and `power.regulators` (plus `power.switcher` for a
converter's hot loop and `pcb.esd` for protection at the connectors), and `render` the board to look at it.
