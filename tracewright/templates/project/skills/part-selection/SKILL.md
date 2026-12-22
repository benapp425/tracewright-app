---
name: part-selection
description: Choose parts that can be bought and assembled (JLC / LCSC), and verify each symbol and footprint against the manufacturer's documents. Use when picking or changing any part.
---
# Part selection and verification

1. Search: `parts search "<MPN or description>"`. Prefer JLC Basic parts, then Extended with stock of several
   hundred boards' worth. Note the query date shown: stock claims carry it.
2. Confirm the exact variant with `parts code C<lcsc>`: package (the SOIC-8 body width, the pad pitch), voltage
   and temperature ratings, and the data sheet link.
3. `parts` action card first: the part may have its data sheet card already (limits, what it needs round it, what
   catches people out, with pages). Otherwise get the data sheet (`parts` action datasheet) and, once you have read
   it, save the card: every number is looked for on the page you give, so copy them, and the next board starts from
   it. From the data sheet, take the pin table (`parts` action pages with read: "9-12") and the recommended land
   pattern (show: "72", a picture) -- page numbers go in docs/parts.md.
4. Footprint: look for it with `library` action kicad (q: "qfn 48 7x7 5.6"), then read its pads with id. KiCad stock if
   its dimensions match the land pattern (pitch, pad size, pin 1, numbering direction). Otherwise `library` action make:
   with the LCSC code, from JLC's own drawing of the part, or with `footprint`, from the land pattern's numbers. Either way
   compare it with the land pattern, and add the data sheet's layout keep-outs as rule areas in the footprint.
5. Symbol: KiCad stock if its pin numbers and names match the table; otherwise the one `make` drew, or `make_ic` from the
   table.
6. Write a project check (`design/checks/`) comparing the netlist pins to the data sheet table for each IC, with
   a planted-fault test.
7. Record in docs/parts.md: MPN, LCSC, stock (date), data sheet, symbol/footprint source, how verified.

If a document cannot be fetched, say so and mark the part unverified -- never fill in from memory.
