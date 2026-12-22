---
name: revision
description: Make the next revision of a board that has been built - fix what was wrong with it and nothing else, each change listed with its cause. Use when a revision is open (Bench > Revisions) or the user reports a problem with a built board.
---
# The next revision

The board that was built works except for what is on the list. Every part you leave alone stays proven.

1. `revision` action list: the changes asked for, and where each came from (the user, a bench reading out of range,
   the independent review). `bringup` action results has the readings. If a board is misbehaving and the cause is not
   known yet, find it before changing anything: `bringup` action diagnose adds the measurements that tell the likely
   causes apart, and the user takes them.
2. One item at a time. Find the cause in the schematic, the layout or the data sheet, with the numbers that show it (a
   divider worked out, a thermal rise, a pin compared with the pin table). A symptom explained by a guess stays open.
3. Make the smallest change that cures it: a value, a footprint, one net, one part. Change the schematic first, then
   bring the board up to date with it. Move and re-route only what the change touches (`route` with nets); never
   `clear` the board, redraw the sheets or run the placement again.
4. Check that item: the check, calculation or simulation that shows the cause is gone. Then close it (action update):
   cause in one sentence, change in one sentence, the parts touched. Nothing to change after all: not_needed, with why.
5. A problem you notice on the way goes on the list (action add); tell the user, and fix it only if it is as serious as
   the ones they asked for.
6. When the list is closed: `run_checks` with everything, look at what changed since the built board (Bench >
   Revisions shows it), update docs/decisions.md and the bring-up plan, and remake the outputs. Say in a few lines what
   changed and what the first new board must show.
