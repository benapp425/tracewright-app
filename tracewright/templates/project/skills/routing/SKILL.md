---
name: routing
description: Route the board like a person - supplies first and wide, pairs coupled and matched, signals short - with the grid router net by net, Freerouting for dense jobs, and hand-laid copper for critical nets. Use for any routing work.
---
# Routing

1. Rules first: declare each supply's voltage and current, pairs' impedance and RF lines with the `nets` tool,
   then `nets` classes with apply (IPC-2221 widths for the currents, IPC-2141 widths and gaps for the
   impedances over this stack-up); clearances within the fab profile (`dfm.rules`).
2. Dense parts first. `routability` (or `./tw routability`) says whether the board can be routed in its room and
   layers: each BGA's escape (fine with a layer to spare; tight when it needs every signal layer), the crowded lines
   across the board, the demand against the free area. Tight or impossible: tell the user the fixes it gives (a
   signal layer more, a larger board, parts moved) before routing. `./tw escape` (board what=escape) has the detail.
   A via that does not fit, or layers the user will not add: ask the user about HDI before anything depends on it
   (vias in pads, microvias; say what it costs at the fab and why this part needs it). Through vias come first: a
   0.8 mm BGA fans out with dog-bones on six or eight layers (NXP's own boards do), so HDI is for what those cannot
   reach. Only the user turns it on (Board > Routing); a run that turns it on itself is held until they approve.
   On a breakout-style board (free GPIO brought out to connectors), `pins` proposes the pin plan: each free GPIO on
   the connector pin that lies the way it leaves the chip, so they run side by side instead of crossing. Show the
   user the moves and the crossings before and after; apply only with their OK (it changes the schematic and the
   pin map), then bring any pin table the design keeps up to date.
   Then `breakout` with make_room: the parts under each BGA moved off its via spots, a via for every ball that needs
   one, each signal ball's escape out to the edge of its ball field on its layer, and vias beside fine-pitch parts
   whose nets change layer. `route` then takes each net up at its port and negotiates the rest (nets may cross at a
   rising price until none share copper); escapes it did not use come off again. Its reply names the places that
   stayed contested: that is where the board needs room, a layer or another pin. On a dense board the grid router
   may leave nets open there: route them again (`route` nets ...),
   or let Freerouting finish them with everything already routed held fixed (`route` with engine freerouting and
   finish true; slow on a crowded board). Say which nets, if any, are still open.
   `./tw space` shows where the board is crowded; regions (`region`) keep tracks out of an area, forbid vias, allow
   finer tracks or demand more spacing.
3. Planes and pours: the stack-up's planes (`stackup` show; apply pours them), each signal layer next to one; on
   two layers, GND pours on both sides. The router routes on the signal layers only, each in its direction, and
   keeps a pair's second half on its partner's layers. Keepouts from the data sheets as rule areas.
4. The routing plan (`board` what="routing", the app's Board > Routing tab): every net is auto, guided (routed
   first, keeping its rules: pairs, crystals, clocks, switch nodes, heavy currents) or hand (RF feeds, current-sense
   pairs, high voltage; the router leaves these). The user can move a net between modes and pick the router's preset
   (Balanced, Dense, Few vias, Shortest); honour both. Route hand nets yourself (`copper`), keeping their rules, or
   name them in `route` nets if the user agrees. Critical copper by hand too: the hot loop, pairs at connectors. The
   layer plan (`routing_plan` action layers): pairs and fast lines on the layers beside a ground plane (the plan
   suggests them); the router keeps a planned net to its layers.
5. On a board with four or more routing layers, a breakout or more than 60 nets, `route` plans before it draws: every
   net gets a channel and layers on a grid of about a millimetre so that no channel is asked to hold more tracks than
   fit, then each net is drawn inside its channel, nets that collide sharing a price until they move apart. Its reply
   says where the plan asked more of a channel than it holds: that is where the board needs room. Signals running
   between the same two parts go as a bus, side by side at the track pitch; a last pass redraws each net with fewer
   corners. tracewright.json route.plan (true, false, "auto"), route.buses and route.tidy turn these off.
   What the router does by itself, so you need not: tracks end at pad centres, no wider than the pad they end on (a
   wide class narrows for the divider that senses it); the width narrows between fine-pitch pads only where it must;
   a net with a pour of its own is joined to the pour, and other nets go round or under it; each ground pad gets a
   via of its own down to the plane; wide tracks change layer through several vias. So give each heavy net its pour
   and its class before routing, and do not lay those stubs and vias by hand.
6. Supplies with `route --nets ...` (wide classes route first), then pairs, then the rest short-first. The grid
   router streams every net live; watch for nets it reports failed and give them room or route them by hand. Its
   reply names the nets left for hand routing; build/route-report.json has each net's length, vias and notes (a via
   on a line meant to have none).
   Every route ends by its time limit (Board > Routing > Time limit; automatic is 5 to 30 min by the board's size;
   `route` minutes for one run) with what it has: the nets left open, why, and "What would help" (the time limit,
   a pad walled in, too little room between named parts, too few layers). Do not run the same route again and
   again: act on that list (move the parts it names, give the area a layer, route the open nets alone or by hand,
   or a longer limit), and tell the user plainly what is still open and what it would take. A turn the user stops
   stops the route too, and nothing is written.
   A route that leaves nets open ends with "Design changes that would get it routed", cheapest first: GPIO moved
   to the pins that face their parts (`pins` kind gpio), a longer time limit, the open nets on their own, a pad freed,
   parts given room (`arrange` with refs), then what costs money -- two more layers, vias in pads (HDI), a larger
   board. Make the free ones yourself, one at a time, routing again after each; ask the user before anything that
   costs money or changes the product. The app shows the same list (Board > Routing). After three tries that do not
   route it the list says stop: tell the user what is open and what each change would take, and let them choose.
7. Freerouting (`route` with engine freerouting) for a dense remainder -- then review its result: it ignores
   style (angles, via count), and on a crowded BGA board it can stop with nothing routed.
8. Pairs and length groups are tuned after the route (meanders to within their budget; `./tw tune` again after
   hand edits). `fill`, then `run_checks`: `drc`, `route.style`, `route.quality` (detours, needless vias, dangling copper),
   `power.width` and `power.drop` (declare `checks.power_paths`), `power.pours` (islands, stitching), `hs.pairs`,
   `si.layer_change` (a ground via beside every fast signal via), `si.stubs`, `si.length_groups`, `si.noise`,
   `hdi.vias` and `hdi.fanout` on dense boards.
9. `render` the board and look at it the way a reviewer would.
