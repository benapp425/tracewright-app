"""How a page's blocks sit on the sheet: in rows, read like text, each row's blocks as tall as each other and the rows as
wide as the page -- the way an engineer fills a sheet, not a scatter of boxes of every size.

    page(sizes, W, H) -> {"rects": [(x0, y0, x1, y1), ...], "score"} or None when they do not fit

sizes: (width, height) of each block with its margins, in reading order. A short block goes under the short one before
it when the two are no taller than their row. The title block in the corner is kept clear."""
import itertools, math

STRETCH = 1.45                               # how much wider than it needs a block may be drawn
TITLE = (115.0, 38.0)
MANY = 11                                    # more blocks than this: rows filled one after the other


def _rows(cells_of, n):
    """Every way to break n blocks into rows, as lists of (first, past the last)."""
    if n <= MANY:
        for k in range(n):
            for cuts in itertools.combinations(range(1, n), k):
                yield list(zip((0,) + cuts, cuts + (n,)))


def _row(sizes, a, b, gap):
    """Blocks a..b side by side: (width, height, [cells]), a cell being blocks one above the other."""
    H = max(h for _, h in sizes[a:b])
    cells = []
    for i in range(a, b):
        w, h = sizes[i]
        if cells:
            c = cells[-1]
            if c["h"] + gap + h <= H + 0.01 and max(w, c["w"]) <= 1.9 * min(w, c["w"]):
                c["items"].append(i)
                c["h"] += gap + h
                c["w"] = max(c["w"], w)
                continue
        cells.append({"items": [i], "w": w, "h": h})
    return sum(c["w"] for c in cells) + gap * (len(cells) - 1), H, cells


def page(sizes, W, H, margin=15.24, gap=7.62, title=TITLE, shuffle=True):
    n = len(sizes)
    wide, low = W - 2 * margin, H - margin
    tb = (W - margin - title[0] - gap, low - title[1] - gap)            # a row that reaches below this keeps left of it
    cache = {}

    def row(a, b):
        if (a, b) not in cache:
            cache[(a, b)] = _row(sizes, a, b, gap)
        return cache[(a, b)]

    def fits(rows):
        y, out = margin, []
        for a, b in rows:
            w, h, cells = row(a, b)
            room = wide if y + h <= tb[1] + 0.01 else tb[0] - margin
            if w > room + 0.01 or y + h > low + 0.01:
                return None
            out.append((y, w, h, room, cells))
            y += h + gap
        return out
    best = None
    if n <= MANY:
        for rows in _rows(None, n):
            got = fits(rows)
            if not got:
                continue
            bad = 0.0
            for k, (y, w, h, room, cells) in enumerate(got):
                slack = max(0.0, room - w * STRETCH) / room
                last = k == len(got) - 1
                bad += (0.35 if last else 1.0) * slack * slack
                area = sum(sizes[i][0] * sizes[i][1] for c in cells for i in c["items"])
                bad += 0.35 * (1 - area / (w * h)) ** 2                  # blocks of very different heights side by side
            used = got[-1][0] + got[-1][2] - margin
            bad += 0.05 * len(got) + 0.15 * used / (low - margin)
            if best is None or bad < best[0]:
                best = (bad, got)
    else:
        rows, a = [], 0
        while a < n:
            b = a + 1
            while b < n and row(a, b + 1)[0] <= wide:
                b += 1
            rows.append((a, b))
            a = b
        got = fits(rows)
        while got is None and len(rows) > 1:             # the last row runs into the title block: one block fewer in it
            a, b = rows[-1]
            if b - a < 2:
                break
            rows[-1:] = [(a, a + 1), (a + 1, b)] if len(rows) == 1 else [(a, b - 1), (b - 1, b)]
            got = fits(rows)
            break
        best = (1.0, got) if got else None
    if best is None:
        return None
    if shuffle and 3 <= n <= 8:                           # a small block moved where it fills a gap, when that pays
        order, got = list(range(n)), best[0]
        for _ in range(4):
            tries = []
            for i in range(n):
                for j in range(n):
                    if i != j:
                        o = [q for q in order if q != order[i]]
                        o.insert(j, order[i])
                        r = page([sizes[q] for q in o], W, H, margin, gap, title, shuffle=False)
                        if r:
                            tries.append((r["score"] + 0.05 * abs(i - j) * (sizes[order[i]][0] * sizes[order[i]][1]) ** 0.5 / 60, o, r))
            if not tries:
                break
            t = min(tries, key=lambda q: q[0])
            if t[0] > got - 0.03:
                break
            got, order = t[2]["score"], t[1]
            keep = t[2]
        if order != list(range(n)):
            rects = [None] * n
            for k, q in enumerate(order):
                rects[q] = keep["rects"][k]
            return {**keep, "rects": rects}
    rects = [None] * n
    for y, w, h, room, cells in best[1]:
        spare = room - w
        full = sum(c["w"] for c in cells)
        k = min(STRETCH, 1 + spare / full)
        x = margin
        for c in cells:
            cw = c["w"] * k
            extra = (h - c["h"]) / len(c["items"])
            cy = y
            for i in c["items"]:
                ih = sizes[i][1] + extra
                # a small block beside a tall one keeps a size of its own: a big empty frame says something is missing
                rects[i] = (x, cy, x + cw, cy + (ih if sizes[i][1] > 0.45 * ih else 1.35 * sizes[i][1]))
                cy += ih + gap
            x += cw + gap
    return {"rects": rects, "score": best[0], "rows": len(best[1])}
