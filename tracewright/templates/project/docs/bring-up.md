# {{name}}: bring-up plan

What only the built board can show, in the order to test it. Bench, Bring-up takes you through it one step at a time and
judges what you measure.

## 1. Before power
- [ ] Visual inspection: polarity marks, part orientation, no solder bridges.
- [ ] No shorts between each supply rail and GND (a multimeter's resistance range).

## 2. First power
- [ ] A current-limited bench supply; note the idle current.
- [ ] Each rail at its nominal voltage; nothing gets hot.

## 3. Interfaces
- [ ] Each interface, one at a time.
