"""The board as it will look, seen from above: solder mask over the copper, bare pads, silkscreen, the parts' bodies. Drawn
from the design's own geometry in well under a second, on a transparent ground, for project cards and the overview.

    im = portrait(Board.load("x.kicad_pcb"), width=1200)      # an RGBA PIL image"""
import re

from . import geom

MASK, MASK_CU, EDGE = (16, 66, 44), (24, 86, 57), (9, 40, 27)
GOLD, SILK, HOLE = (212, 178, 104), (232, 236, 233), (0, 0, 0, 0)
BODY = {"C": (150, 118, 84), "R": (30, 31, 35), "L": (62, 63, 68), "FB": (58, 58, 62), "D": (30, 31, 34), "LED": (238, 232, 206), "U": (25, 26, 29), "Q": (27, 28, 31),
        "Y": (176, 180, 187), "X": (176, 180, 187), "J": (44, 46, 51), "SW": (52, 54, 59), "BZ": (32, 33, 36), "K": (38, 40, 45), "F": (88, 104, 84), "T": (40, 42, 46)}
SS = 3                                               # drawn this much larger, then brought down: clean edges


def _shade(c, k):
    return tuple(max(0, min(255, int(v * k))) for v in c[:3])


def _body(f):
    """The part's body as polygons in board mm: its closed outline on the Fab layer, else the box of its pads."""
    lay = "F.Fab" if f.side == "F" else "B.Fab"
    loops = [s.polyline()[:-1] for s in f.shapes if s.layer == lay and s.kind in ("rect", "poly", "circle")]
    segs = [s.polyline() for s in f.shapes if s.layer == lay and s.kind in ("line", "arc")]
    if segs:
        loops += geom.chain_loops(segs, tol=0.05)[0]
    loops = [l for l in loops if len(l) >= 3]
    if loops:
        return [max(loops, key=lambda l: abs(geom.area(l)))]
    return []


def portrait(b, width=1200, height=None, side="F", margin=0.04):
    from PIL import Image, ImageDraw, ImageFilter
    if not b.outline:
        x0, y0, x1, y1 = b.bbox()
        loops = [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]]
    else:
        loops = b.outline
    x0, y0, x1, y1 = geom.bbox(loops[0])
    height = height or int(width * 0.625)
    s = min(width * (1 - 2 * margin) / max(x1 - x0, 1e-3), height * (1 - 2 * margin) / max(y1 - y0, 1e-3)) * SS
    W, H = width * SS, height * SS
    ox, oy = (W - (x1 - x0) * s) / 2, (H - (y1 - y0) * s) / 2
    back = side == "B"

    def P(p):
        x = (x1 - p[0]) if back else (p[0] - x0)
        return (ox + x * s, oy + (p[1] - y0) * s)
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    cu = "B.Cu" if back else "F.Cu"

    def poly(pts, fill):
        if len(pts) >= 3:
            d.polygon([P(p) for p in pts], fill=fill)

    def line(pts, w, fill):
        q = [P(p) for p in pts]
        lw = max(1, int(round(w * s)))
        d.line(q, fill=fill, width=lw, joint="curve")
        if lw > 3:
            r = lw / 2
            for x, y in (q[0], q[-1]):
                d.ellipse([x - r, y - r, x + r, y + r], fill=fill)

    def disc(c, r, fill):
        x, y = P(c)
        d.ellipse([x - r * s, y - r * s, x + r * s, y + r * s], fill=fill)
    poly(loops[0], MASK)
    for z in b.zones:                                       # copper shows through the mask as a lighter green
        if not z.is_rule_area:
            for pl in z.fills.get(cu) or []:
                poly(pl, MASK_CU)
    for t in b.tracks:
        if t.layer == cu:
            line(geom.arc_points(t.a, t.mid, t.b) if t.mid else [t.a, t.b], t.w, _shade(MASK_CU, 1.13))
    for v in b.vias:
        disc((v.x, v.y), v.d / 2, _shade(MASK_CU, 1.3))
    q = [P(p) for p in loops[0]]
    d.line(q + [q[0], q[1]], fill=EDGE, width=max(2, int(0.18 * s)), joint="curve")
    mine = [f for f in b.fp_list if f.side == side or any(p.drill for p in f.pads)]
    for f in mine:
        for p in f.pads:
            if cu in p.layers:
                for pl in p.polys:
                    poly(pl, GOLD)
    silk = "B.Silk" if back else "F.Silk"
    for f in b.fp_list:
        for sh in f.shapes:
            if sh.layer.startswith(silk):
                line(sh.polyline(), max(sh.width, 0.12), SILK)
                if sh.fill and sh.kind in ("poly", "rect", "circle"):
                    poly(sh.polyline(), SILK)
    for sh in b.shapes:
        if sh.layer.startswith(silk):
            line(sh.polyline(), max(sh.width, 0.12), SILK)
    bodies = []
    for f in b.fp_list:
        m = re.match(r"[A-Z]+", f.ref or "")
        kind = m.group(0) if m else ""
        if f.side != side or f.dnp or kind in ("H", "MH", "TP", "FID", "G", "JP", "") or "exclude_from_bom" in f.attrs and not f.models:
            continue
        kind = "Y" if kind == "C" and re.search(r"CP_|Elec|Polarized", f.lib_id) else kind      # an aluminium can
        kind = "LED" if kind == "D" and re.search(r"LED", f.lib_id, re.I) else kind
        for pl in _body(f):
            bodies.append((abs(geom.area(pl)), pl, BODY.get(kind, BODY.get(kind[:1], (36, 38, 42))), f, kind))
    if bodies:                                              # a soft shadow first, then the bodies, large ones below
        sh = Image.new("L", (W, H), 0)
        ds = ImageDraw.Draw(sh)
        off = max(1.0, 0.18 * s)
        for _, pl, _, _, _ in bodies:
            ds.polygon([(x + off * 0.6, y + off) for x, y in (P(p) for p in pl)], fill=120)
        sh = sh.filter(ImageFilter.GaussianBlur(max(1.0, 0.16 * s)))
        dark = Image.new("RGBA", (W, H), (0, 0, 0, 255))
        dark.putalpha(sh)
        cut = Image.new("L", (W, H), 0)
        ImageDraw.Draw(cut).polygon([P(p) for p in loops[0]], fill=255)
        im = Image.composite(Image.alpha_composite(im, dark), im, cut)
        d = ImageDraw.Draw(im)
        for _, pl, col, f, kind in sorted(bodies, key=lambda x: -x[0]):
            q = [P(p) for p in pl]
            d.polygon(q, fill=col)
            d.line(q + [q[0], q[1]], fill=_shade(col, 1.45), width=max(1, int(0.05 * s)), joint="curve")
            if kind in ("U", "Q") and f.pads and len(f.pads) > 4:      # pin 1's dot
                p1 = f.pad("1") or f.pads[0]
                cx, cy = sum(p[0] for p in pl) / len(pl), sum(p[1] for p in pl) / len(pl)
                k = 0.62
                bx = geom.bbox(pl)
                r = min(bx[2] - bx[0], bx[3] - bx[1]) * 0.05
                px = min(max(p1.x, bx[0]), bx[2])
                py = min(max(p1.y, bx[1]), bx[3])
                disc((cx + (px - cx) * k, cy + (py - cy) * k), max(r, 0.12), _shade(col, 2.4))
    for f in mine:                                          # through-hole pins stand proud of their bodies; holes go right through
        for p in f.pads:
            if p.drill:
                r = min(p.drill_w or p.drill, p.drill_h or p.drill) / 2
                if p.net or p.num:
                    disc((p.x, p.y), r, _shade(GOLD, 0.62) if any(x[3] is f for x in bodies) else (22, 24, 26))
                else:
                    disc((p.x, p.y), max(p.drill_w, p.drill_h) / 2, HOLE)
    for l in loops[1:]:
        poly(l, HOLE)
    for v in b.vias:
        if v.drill * s > 3:
            disc((v.x, v.y), v.drill / 2 * 0.8, _shade(MASK, 0.5))
    return im.resize((width, height), Image.LANCZOS)
