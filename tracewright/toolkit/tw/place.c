/* The placement solver's core (loaded with ctypes by tw/place.py): simulated annealing over the parts' places.
 *
 * What a placement costs, all in millimetres of wire or worth so many:
 *   - each net's half perimeter, times its weight;
 *   - terms: a part no further than d0 from a pin (k a millimetre beyond), no nearer than d0 to a part, a group no wider
 *     than d0;
 *   - parts that overlap, or come nearer than their gap; parts off the board or in a keep-out. Allowed at a price that
 *     rises to a wall: parts can pass through each other early on, which finds places that single legal steps do not;
 *   - full channels: on a grid of tiles, the tracks that would cross each tile (every net's spanning tree, each branch
 *     as its two L shapes, half a track each) against what the tile holds beside the parts that stand on it;
 *   - rows: a small part exactly in line with a like one beside it earns a little, twice at most along each way. With the
 *     small parts on a lattice this is what makes rows and columns of them, as a person lays them;
 *   - hold: a part that had a place already is only moved for a gain; a part named on a floorplan block stays in it.
 * Moves: a step, a quarter turn, two like (or two small) parts swapped, a jump to beside a pin the part is wired to, a
 * chip shifted or turned together with the small parts at its pins.
 * The same seed gives the same placement on any computer.
 * Build: cc -O3 -shared -fPIC -o libplace.so place.c */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

typedef struct {
    int n, np, nn, nt;
    double *x, *y; int *rot;                     /* the parts: centre, quarter turns from where they started */
    const uint8_t *flags;                        /* 1 movable, 2 on the back, 4 through-hole (both sides), 8 may turn */
    const uint8_t *row;                          /* [n] a small part, to stand in rows with its like */
    const float *box;                            /* [n][4][4] courtyard round the origin for each quarter turn */
    const float *grow;                           /* [n] room kept round it for its tracks */
    const int *anc;                              /* [n] the part it belongs to (they may stand close), or -1 */
    const float *hold;                           /* [n] a millimetre away from its first place costs this */
    const int *cls;                              /* [n] like parts share a number (swaps), or -1 */
    const int *pstart; const float *pxy; const int *pnet;      /* pads: [n+1], [np][4][2], [np] net or -1 */
    const int *nstart, *npads; const float *nw;                /* nets: [nn+1], their pads, their weight */
    const int *tkind, *tstart, *ta, *tb; const float *td0, *tk; /* terms: [nt], pairs of points [tstart[nt]] */
    const float *zone;                           /* [n][4] where the part's origin may be */
    double spacing;
    /* the ground: cells no part may stand on, a side each, as summed areas */
    int gx, gy; double gx0, gy0, gres; const int32_t *sumF, *sumB;
    /* the channels */
    int cx, cy; double cx0, cy0, ctile, cap, capin, kchan;
    /* working state */
    double *x0, *y0;
    int *ppart;                                  /* pad -> part */
    int *tos, *tol;                              /* part -> its terms */
    int *seen; int stamp;
    int *in;                                     /* part -> its place in the group being moved (1, 2, ...), or 0 */
    float *dem, *occ[2];
    double koverlap, krow, lattice;
    float *tree;                                 /* scratch for a net's points */
} P;

static inline uint64_t rnd64(uint64_t *s) { uint64_t z = (*s += 0x9E3779B97F4A7C15ULL);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL; z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL; return z ^ (z >> 31); }
static inline double rnd1(uint64_t *s) { return (double)(rnd64(s) >> 11) * (1.0 / 9007199254740992.0); }

static inline void point(const P *p, int k, double *x, double *y) {     /* a pad, or (k >= np) a part's centre */
    if (k >= p->np) { *x = p->x[k - p->np]; *y = p->y[k - p->np]; return; }
    const int a = p->ppart[k]; const float *q = p->pxy + (k * 4 + p->rot[a]) * 2;
    *x = p->x[a] + q[0]; *y = p->y[a] + q[1];
}

static double net_cost(const P *p, int n) {
    double x0 = 1e18, y0 = 1e18, x1 = -1e18, y1 = -1e18;
    for (int k = p->nstart[n]; k < p->nstart[n + 1]; k++) {
        double x, y; point(p, p->npads[k], &x, &y);
        if (x < x0) x0 = x;
        if (x > x1) x1 = x;
        if (y < y0) y0 = y;
        if (y > y1) y1 = y;
    }
    return p->nw[n] * ((x1 - x0) + (y1 - y0));
}

static double term_cost(const P *p, int t) {
    const int kind = p->tkind[t]; double best = kind == 2 ? 0 : 1e18;
    for (int k = p->tstart[t]; k < p->tstart[t + 1]; k++) {
        double ax, ay, bx, by; point(p, p->ta[k], &ax, &ay); point(p, p->tb[k], &bx, &by);
        const double d = (ax - bx) * (ax - bx) + (ay - by) * (ay - by);
        if (kind == 2 ? d > best : d < best) best = d;
    }
    const double d = sqrt(best), over = kind == 1 ? p->td0[t] - d : d - p->td0[t];
    return over > 0 ? p->tk[t] * over : 0;
}

static inline const float *boxof(const P *p, int i) { return p->box + (i * 4 + p->rot[i]) * 4; }
static inline double boxgap(const P *p, int i, int j) {
    if (p->anc[i] == j || p->anc[j] == i || (p->anc[i] >= 0 && p->anc[j] >= 0)) return p->spacing;
    return p->spacing + (p->grow[i] > p->grow[j] ? p->grow[i] : p->grow[j]);
}
static inline int sides(const P *p, int i) { return (p->flags[i] & 4) ? 3 : (p->flags[i] & 2) ? 2 : 1; }

/* part i against the others (of its group, only those after it: each pair counts once) and the ground */
static double clash_cost(const P *p, int i) {
    const float *b = boxof(p, i); const double x = p->x[i], y = p->y[i];
    const double ax0 = x + b[0], ay0 = y + b[1], ax1 = x + b[2], ay1 = y + b[3];
    const int si = sides(p, i), like = p->row[i];
    const double wx = b[2] - b[0], wy = b[3] - b[1];
    double c = 0; int rowx = 0, rowy = 0;
    for (int j = 0; j < p->n; j++) {
        if (j == i || (p->in[j] && p->in[j] < p->in[i])) continue;
        const float *q = boxof(p, j);
        if (like && p->row[j] && p->krow > 0) {               /* in line with a small part next to it, both turned alike */
            const double ex = fabs(p->x[j] - x), ey = fabs(p->y[j] - y);
            if ((ey < 0.02 && ex < wx + 1.0 && ex > 0.3 * wx) || (ex < 0.02 && ey < wy + 1.0 && ey > 0.3 * wy)) {
                const double qx = q[2] - q[0], qy = q[3] - q[1];
                if (fabs(qx - wx) < 0.35 && fabs(qy - wy) < 0.35) { if (ey < 0.02) rowx++; else rowy++; }
            }
        }
        const double ox = (ax1 < p->x[j] + q[2] ? ax1 : p->x[j] + q[2]) - (ax0 > p->x[j] + q[0] ? ax0 : p->x[j] + q[0]);
        if (ox < -4.0) continue;
        const double oy = (ay1 < p->y[j] + q[3] ? ay1 : p->y[j] + q[3]) - (ay0 > p->y[j] + q[1] ? ay0 : p->y[j] + q[1]);
        if (oy < -4.0 || !(si & sides(p, j))) continue;
        const double g = boxgap(p, i, j), px = ox + g, py = oy + g;
        if (px > 1e-6 && py > 1e-6) c += p->koverlap * (0.4 + (px < py ? px : py));
    }
    if (p->sumF) {
        int i0 = (int)floor((ax0 - p->gx0) / p->gres), i1 = (int)ceil((ax1 - p->gx0) / p->gres);
        int j0 = (int)floor((ay0 - p->gy0) / p->gres), j1 = (int)ceil((ay1 - p->gy0) / p->gres);
        const long all = (long)(i1 - i0) * (j1 - j0);
        if (i0 < 0) i0 = 0;
        if (j0 < 0) j0 = 0;
        if (i1 > p->gx) i1 = p->gx;
        if (j1 > p->gy) j1 = p->gy;
        long bad = all - (i1 > i0 && j1 > j0 ? (long)(i1 - i0) * (j1 - j0) : 0);
        if (i1 > i0 && j1 > j0) {
            const int W = p->gx + 1; long m = 0;
            for (int s = 0; s < 2; s++) if (si & (1 << s)) {
                const int32_t *S = s ? p->sumB : p->sumF;
                const long v = (long)S[j1 * W + i1] - S[j0 * W + i1] - S[j1 * W + i0] + S[j0 * W + i0];
                if (v > m) m = v;
            }
            bad += m;
        }
        if (bad > 0) c += p->koverlap * (0.6 + 6.0 * (double)bad / (double)all);
    }
    return c - p->krow * ((rowx > 2 ? 2 : rowx) + (rowy > 2 ? 2 : rowy));
}

/* ---- the channels. What a tile costs: the tracks beyond what it holds. */
static inline double tile_cost(const P *p, long t) {
    double f = 1.0 - p->occ[0][t], b = 1.0 - p->occ[1][t];
    if (f < 0) f = 0;
    if (b < 0) b = 0;
    const double over = p->dem[t] - (p->cap * (f + b) + p->capin);
    return over > 0 ? p->kchan * over : 0;
}
static inline double tile_dem(P *p, int i, int j, float d) {
    if (i < 0 || j < 0 || i >= p->cx || j >= p->cy) return 0;
    const long t = (long)j * p->cx + i; const double a = tile_cost(p, t);
    p->dem[t] += d;
    return tile_cost(p, t) - a;
}
static double leg(P *p, int i0, int j0, int i1, int j1, float d) {      /* along x, then along y, a corner counted once */
    double c = 0;
    const int si = i1 > i0 ? 1 : -1, sj = j1 > j0 ? 1 : -1;
    for (int i = i0; i != i1; i += si) c += tile_dem(p, i, j0, d);
    for (int j = j0; j != j1; j += sj) c += tile_dem(p, i1, j, d);
    return c + tile_dem(p, i1, j1, d);
}
static double net_demand(P *p, int n, float sign) {                    /* the net's spanning tree in or out of the tiles */
    const int s = p->nstart[n], k = p->nstart[n + 1] - s;
    float *q = p->tree, *best = q + 2 * k; int *from = (int *)(best + k);
    for (int a = 0; a < k; a++) { double x, y; point(p, p->npads[s + a], &x, &y); q[2 * a] = (float)x; q[2 * a + 1] = (float)y; best[a] = 1e18f; from[a] = 0; }
    double c = 0; int cur = 0; best[0] = -1;
    for (int m = 1; m < k; m++) {
        int nx = -1;
        for (int a = 0; a < k; a++) {
            if (best[a] < 0) continue;
            const float d = fabsf(q[2 * a] - q[2 * cur]) + fabsf(q[2 * a + 1] - q[2 * cur + 1]);
            if (d < best[a]) { best[a] = d; from[a] = cur; }
            if (nx < 0 || best[a] < best[nx]) nx = a;
        }
        const int f = from[nx];
        const int i0 = (int)floor((q[2 * f] - p->cx0) / p->ctile), j0 = (int)floor((q[2 * f + 1] - p->cy0) / p->ctile);
        const int i1 = (int)floor((q[2 * nx] - p->cx0) / p->ctile), j1 = (int)floor((q[2 * nx + 1] - p->cy0) / p->ctile);
        if (i0 != i1 || j0 != j1) {
            c += leg(p, i0, j0, i1, j1, 0.5f * sign);
            c += leg(p, i1, j1, i0, j0, 0.5f * sign);
        }
        best[nx] = -1; cur = nx;
    }
    return c;
}
static double part_cover(P *p, int i, float sign) {                    /* the part's courtyard on or off the tiles */
    const float *b = boxof(p, i); const double T = p->ctile;
    const double x0 = (p->x[i] + b[0] - p->cx0) / T, x1 = (p->x[i] + b[2] - p->cx0) / T;
    const double y0 = (p->y[i] + b[1] - p->cy0) / T, y1 = (p->y[i] + b[3] - p->cy0) / T;
    const float k = (p->flags[i] & 4) ? 0.6f : 1.0f; double c = 0;
    for (int j = (int)floor(y0); j < y1; j++) {
        if (j < 0 || j >= p->cy) continue;
        const double h = (y1 < j + 1 ? y1 : j + 1) - (y0 > j ? y0 : j);
        for (int a = (int)floor(x0); a < x1; a++) {
            if (a < 0 || a >= p->cx) continue;
            const double w = (x1 < a + 1 ? x1 : a + 1) - (x0 > a ? x0 : a);
            const long t = (long)j * p->cx + a; const double was = tile_cost(p, t);
            for (int s = 0; s < 2; s++) if (sides(p, i) & (1 << s)) p->occ[s][t] += (float)(sign * k * h * w);
            c += tile_cost(p, t) - was;
        }
    }
    return c;
}

/* what a group of parts takes part in: nets, terms, hold, clashes */
static double local_cost(P *p, const int *g, int m) {
    double c = 0; const int st = ++p->stamp;
    for (int q = 0; q < m; q++) {
        const int i = g[q];
        for (int k = p->pstart[i]; k < p->pstart[i + 1]; k++) {
            const int n = p->pnet[k];
            if (n >= 0 && p->seen[n] != st) { p->seen[n] = st; c += net_cost(p, n); }
        }
        for (int k = p->tos[i]; k < p->tos[i + 1]; k++) {
            const int t = p->tol[k];
            if (p->seen[p->nn + t] != st) { p->seen[p->nn + t] = st; c += term_cost(p, t); }
        }
        if (p->hold[i] > 0) c += p->hold[i] * (fabs(p->x[i] - p->x0[i]) + fabs(p->y[i] - p->y0[i]));
        const float *z = p->zone + 4 * i;
        const double ox = p->x[i] < z[0] ? z[0] - p->x[i] : p->x[i] > z[2] ? p->x[i] - z[2] : 0;
        const double oy = p->y[i] < z[1] ? z[1] - p->y[i] : p->y[i] > z[3] ? p->y[i] - z[3] : 0;
        c += 20.0 * (ox + oy);
        c += clash_cost(p, i);
    }
    return c;
}
static double channels(P *p, const int *g, int m, float sign) {
    double c = 0; const int st = ++p->stamp;
    if (p->kchan <= 0) return 0;
    for (int q = 0; q < m; q++) {
        const int i = g[q];
        for (int k = p->pstart[i]; k < p->pstart[i + 1]; k++) {
            const int n = p->pnet[k];
            if (n >= 0 && p->seen[n] != st) { p->seen[n] = st; c += net_demand(p, n, sign); }
        }
        c += part_cover(p, i, sign);
    }
    return c;
}

#define MOST 48        /* parts moved together at most: a chip and the small ones at its pins */

/* stats (out): wire, terms, clashes, channels, moves taken, moves tried */
long tw_place(int n, double *x, double *y, int *rot, const uint8_t *flags, const uint8_t *row, const float *box, const float *grow, const int *anc,
              const float *hold, const int *cls, const int *pstart, const float *pxy, int nn, const int *pnet,
              const int *nstart, const int *npads, const float *nw,
              int nt, const int *tkind, const float *td0, const float *tk, const int *tstart, const int *ta, const int *tb,
              const float *zone, double spacing, int gx, int gy, double gx0, double gy0, double gres, const int32_t *sumF, const int32_t *sumB,
              int cx, int cy, double cx0, double cy0, double ctile, double cap, double capin, double kchan,
              double krow, double lattice, long iters, uint64_t seed, double T0, double T1, double step0, double wall, const volatile int *stop, double *stats)
{
    P S; P *p = &S; memset(p, 0, sizeof S);
    p->n = n; p->np = pstart[n]; p->nn = nn; p->nt = nt; p->x = x; p->y = y; p->rot = rot; p->flags = flags; p->row = row; p->box = box;
    p->grow = grow; p->anc = anc; p->hold = hold; p->cls = cls; p->pstart = pstart; p->pxy = pxy; p->pnet = pnet;
    p->nstart = nstart; p->npads = npads; p->nw = nw; p->tkind = tkind; p->td0 = td0; p->tk = tk; p->tstart = tstart;
    p->ta = ta; p->tb = tb; p->zone = zone; p->spacing = spacing; p->gx = gx; p->gy = gy; p->gx0 = gx0; p->gy0 = gy0; p->gres = gres;
    p->sumF = sumF; p->sumB = sumB; p->cx = cx; p->cy = cy; p->cx0 = cx0; p->cy0 = cy0; p->ctile = ctile; p->cap = cap;
    p->capin = capin; p->kchan = kchan; p->krow = krow; p->lattice = lattice;
    const long CT = (long)cx * cy;
    int most = 2;
    for (int k = 0; k < nn; k++) if (nstart[k + 1] - nstart[k] > most) most = nstart[k + 1] - nstart[k];
    p->x0 = malloc(sizeof(double) * (n + 1)); p->y0 = malloc(sizeof(double) * (n + 1));
    p->ppart = malloc(sizeof(int) * (p->np + 1)); p->in = calloc(n + 1, sizeof(int)); p->seen = calloc(nn + nt + 1, sizeof(int));
    p->tos = calloc(n + 2, sizeof(int)); p->tol = malloc(sizeof(int) * (2 * (size_t)tstart[nt] + 1));
    p->dem = calloc(CT + 1, sizeof(float)); p->occ[0] = calloc(CT + 1, sizeof(float)); p->occ[1] = calloc(CT + 1, sizeof(float));
    p->tree = malloc(sizeof(float) * 4 * (size_t)(most + 2));
    int *mov = malloc(sizeof(int) * (n + 1)), *last = malloc(sizeof(int) * (n + 1)), nm = 0;
    long taken = 0, it = 0;
    if (!p->x0 || !p->y0 || !p->ppart || !p->in || !p->seen || !p->tos || !p->tol || !p->dem || !p->occ[0] || !p->occ[1] || !p->tree || !mov || !last)
        { it = -3; goto end; }
    memcpy(p->x0, x, sizeof(double) * n); memcpy(p->y0, y, sizeof(double) * n);
    for (int i = 0; i < n; i++) { for (int k = pstart[i]; k < pstart[i + 1]; k++) p->ppart[k] = i; if (flags[i] & 1) mov[nm++] = i; }
    /* part -> terms (each once) */
    for (int pass = 0; pass < 2; pass++) {
        for (int i = 0; i < n; i++) last[i] = -1;
        for (int t = 0; t < nt; t++)
            for (int k = tstart[t]; k < tstart[t + 1]; k++)
                for (int e = 0; e < 2; e++) {
                    const int q = e ? tb[k] : ta[k], i = q >= p->np ? q - p->np : p->ppart[q];
                    if (last[i] == t) continue;
                    last[i] = t;
                    if (!pass) p->tos[i + 2]++; else p->tol[p->tos[i + 1]++] = t;
                }
        if (!pass) for (int i = 0; i < n; i++) p->tos[i + 2] += p->tos[i + 1];
    }
    if (kchan > 0) { for (int k = 0; k < nn; k++) net_demand(p, k, 1); for (int i = 0; i < n; i++) part_cover(p, i, 1); }
    /* chip -> the movable parts that belong to it */
    int *sat = calloc(n + 2, sizeof(int)), *sats = malloc(sizeof(int) * (n + 1));
    if (!sat || !sats) { free(sat); free(sats); it = -3; goto end; }
    for (int i = 0; i < n; i++) if (anc[i] >= 0 && (flags[i] & 1)) sat[anc[i] + 1]++;
    for (int i = 0; i < n; i++) sat[i + 1] += sat[i];
    { int *at = calloc(n + 1, sizeof(int)); if (at) for (int i = 0; i < n; i++) if (anc[i] >= 0 && (flags[i] & 1)) { sats[sat[anc[i]] + at[anc[i]]++] = i; } free(at); }
    double reach = step0; long tr = 0, ac = 0;
    for (it = 0; it < iters && nm; it++) {
        if ((it & 1023) == 0) {
            if (stop && *stop) break;
            const double f = (double)it / iters;
            p->koverlap = wall * pow(300.0 / wall, f < 0.8 ? f / 0.8 : 1.0);  /* `wall` mm of wire at first, 300 at the end */
            if (tr > 500) { reach *= 0.56 + (double)ac / tr; if (reach < 0.15) reach = 0.15; if (reach > 40) reach = 40; tr = ac = 0; }
        }
        const double f = (double)it / iters, T = f > 0.95 ? 1e-9 : T0 * pow(T1 / T0, f);
        const int a = mov[(int)(rnd1(&seed) * nm)];
        const double kind = rnd1(&seed);
        int g[MOST], m = 1, step = 0; double ox[MOST], oy[MOST], nx[MOST], ny[MOST]; int orot[MOST], nrot[MOST];
        g[0] = a; nx[0] = x[a]; ny[0] = y[a]; nrot[0] = rot[a];
        if (kind < 0.12) {                                                /* two like parts change places */
            int b = -1;
            for (int q = 0; q < 4 && b < 0; q++) {                        /* (or any two small ones) */
                const int c = mov[(int)(rnd1(&seed) * nm)];
                if (c != a && (cls[c] == cls[a] || (row[a] && row[c]))) b = c;
            }
            if (b < 0) continue;
            g[1] = b; m = 2;
            nx[0] = x[b]; ny[0] = y[b]; if (flags[a] & 8) nrot[0] = rot[b];
            nx[1] = x[a]; ny[1] = y[a]; nrot[1] = (flags[b] & 8) ? rot[a] : rot[b];
        } else if (kind < 0.27) {
            if (!(flags[a] & 8)) continue;
            nrot[0] = (rot[a] + 1 + (int)(rnd1(&seed) * 3)) & 3;
        } else if (kind < 0.37) {                                         /* to beside something it is tied to */
            const int k0 = pstart[a], kn = pstart[a + 1] - k0, tn = p->tos[a + 1] - p->tos[a];
            double tx, ty;
            if (tn && rnd1(&seed) < 0.6) {
                const int t = p->tol[p->tos[a] + (int)(rnd1(&seed) * tn)], q = tstart[t] + (int)(rnd1(&seed) * (tstart[t + 1] - tstart[t]));
                const int ka = ta[q], pa = ka >= p->np ? ka - p->np : p->ppart[ka];
                point(p, pa == a ? tb[q] : ka, &tx, &ty);
            } else {
                if (!kn) continue;
                const int e = pnet[k0 + (int)(rnd1(&seed) * kn)];
                if (e < 0) continue;
                const int o = npads[nstart[e] + (int)(rnd1(&seed) * (nstart[e + 1] - nstart[e]))];
                if (p->ppart[o] == a) continue;
                point(p, o, &tx, &ty);
            }
            nx[0] = tx + (rnd1(&seed) - 0.5) * 6; ny[0] = ty + (rnd1(&seed) - 0.5) * 6;
        } else if (kind < 0.45 && sat[a + 1] > sat[a]) {                  /* a chip with the small parts at its pins */
            for (int k = sat[a]; k < sat[a + 1] && m < MOST; k++) g[m++] = sats[k];
            const double far = reach * 3 + 2, dx = (rnd1(&seed) - 0.5) * 2 * far, dy = (rnd1(&seed) - 0.5) * 2 * far;
            const int turn = rnd1(&seed) < 0.3 ? 1 + (int)(rnd1(&seed) * 3) : 0;
            for (int q = 0; q < m; q++) {
                const int i = g[q]; double u = x[i] - x[a], v = y[i] - y[a];
                for (int k = 0; k < turn; k++) { const double w = u; u = v; v = -w; }      /* as a part turns: x -> -y on the board */
                nx[q] = x[a] + u + (turn ? 0 : dx); ny[q] = y[a] + v + (turn ? 0 : dy); nrot[q] = (rot[i] + turn) & 3;
            }
        } else {
            step = 1;
            nx[0] += (rnd1(&seed) - 0.5) * 2 * reach; ny[0] += (rnd1(&seed) - 0.5) * 2 * reach;
            if (rnd1(&seed) < 0.3) { if (rnd1(&seed) < 0.5) nx[0] = x[a]; else ny[0] = y[a]; }     /* straight along one way */
        }
        if (m == 1 && row[a] && nrot[0] == rot[a]) { nx[0] = round(nx[0] / lattice) * lattice; ny[0] = round(ny[0] / lattice) * lattice; }
        for (int q = 0; q < m; q++) { const int i = g[q]; ox[q] = x[i]; oy[q] = y[i]; orot[q] = rot[i]; p->in[i] = q + 1; }
#define THERE do { for (int q = 0; q < m; q++) { const int i = g[q]; x[i] = nx[q]; y[i] = ny[q]; rot[i] = nrot[q]; } } while (0)
#define BACK do { for (int q = 0; q < m; q++) { const int i = g[q]; x[i] = ox[q]; y[i] = oy[q]; rot[i] = orot[q]; } } while (0)
        /* the wire, the rules and the overlaps first: most moves are plainly worse and need no count of the channels */
        double d = -local_cost(p, g, m);
        THERE;
        d += local_cost(p, g, m);
        tr += step;
        const double u = rnd1(&seed), room = -T * log(u + 1e-300);        /* taken when d is no more than this */
        int take = d <= room;
        if (p->kchan > 0 && d <= room + 25.0 * p->kchan) {
            BACK; d += channels(p, g, m, -1);
            THERE; d += channels(p, g, m, 1);
            take = d <= room;
            if (!take) { channels(p, g, m, -1); BACK; channels(p, g, m, 1); }
        } else { if (p->kchan > 0) take = 0; if (!take) BACK; }
        for (int q = 0; q < m; q++) p->in[g[q]] = 0;
        if (take) { taken++; ac += step; }
    }
    free(sat); free(sats);
    if (stats) {
        double w = 0, t = 0, c = 0, h = 0;
        p->koverlap = 1; p->krow = 0;
        for (int k = 0; k < nn; k++) w += net_cost(p, k);
        for (int k = 0; k < nt; k++) t += term_cost(p, k);
        for (int i = 0; i < n; i++) if (flags[i] & 1) c += clash_cost(p, i);
        if (kchan > 0) for (long k = 0; k < CT; k++) h += tile_cost(p, k);
        stats[0] = w; stats[1] = t; stats[2] = c; stats[3] = h; stats[4] = (double)taken; stats[5] = (double)it;
    }
end:
    free(p->x0); free(p->y0); free(p->ppart); free(p->in); free(p->seen); free(p->tos); free(p->tol); free(p->dem); free(p->occ[0]); free(p->occ[1]);
    free(p->tree); free(mov); free(last);
    return it;
}
