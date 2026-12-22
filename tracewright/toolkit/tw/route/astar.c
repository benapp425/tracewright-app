/* Octilinear multi-layer grid A* for tools/route/router.py (loaded with ctypes).
 *
 * State = (layer, cell, arrival direction); direction 8 = "none" (a source, or just arrived by via).
 * Same cost model as the Python reference in router.py:
 *   step 10 orthogonal / DG diagonal, x the layer's factor, x xc[layer] for moves not along x and x yc[layer] for
 *   moves not along y (a layer routed along x or y: 1 = no preference),
 *   + cell cost (congestion / history, per layer) scaled by the step length,
 *   bends: 45 deg -> bend45, 90 deg -> bend90, sharper turns forbidden,
 *   via: via_cost (+ cell cost of the landing cell) to any other layer; needs lv[cell] (legal on every layer) and
 *   a legal cell on the layer it lands on,
 *   diagonal moves may not cut a corner (both orthogonal neighbours legal).
 * The estimate: the true cost to the nearest target with bends left out, worked out backwards from the targets as far as
 * the search asks for it (estimate(), below). Nothing here is shared between calls but each thread's own heaps, so
 * searches may run side by side.
 * Build: cc -O3 -shared -fPIC -o libastar.so astar.c
 */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

/* diagonal step cost: 19 (vs 14.1 for the true length) keeps long runs orthogonal with 45-degree
 * corners and jogs, the way boards are drawn by hand */
#define DG 19.0f

typedef struct { float f; float g; int32_t s; } item_t;

/* The open list, a heap with four children a node (shallower than two, and the children share a cache line). One per
 * thread: searches may run side by side. */
typedef struct { item_t *a; long n, cap; } heap_t;
static __thread heap_t HP = {NULL, 0, 0};

/* The estimate's open list, a radix heap: what comes out never gets smaller, so an entry only has to be sorted as finely as
 * it is near. Keys are half units of cost: a cell is taken at most a twentieth of a step out of order, which an estimate can
 * bear. No limit on how dear a path gets. */
typedef struct { uint32_t k; float g; int32_t s; } rad_t;
typedef struct { rad_t *a[33]; long n[33], cap[33]; uint32_t last; } radix_t;
static __thread radix_t RX;

static inline void rx_put(int b, rad_t e) {
    if (RX.n[b] == RX.cap[b]) {
        RX.cap[b] = RX.cap[b] ? RX.cap[b] * 2 : 1024;
        RX.a[b] = (rad_t *)realloc(RX.a[b], sizeof(rad_t) * RX.cap[b]);
    }
    RX.a[b][RX.n[b]++] = e;
}
static inline int rx_at(uint32_t k) { return k == RX.last ? 0 : 32 - __builtin_clz(k ^ RX.last); }
static void rx_start(void) { for (int b = 0; b < 33; b++) RX.n[b] = 0; RX.last = 0; }
static inline void rx_push(float f, float g, int32_t s) {
    rad_t e = {f < 2.1e9f ? (uint32_t)(f * 2.0f) : 4200000000u, g, s};
    if (e.k < RX.last) e.k = RX.last;
    rx_put(rx_at(e.k), e);
}
static inline int rx_pop(float *g, int32_t *s) {
    if (!RX.n[0]) {
        int b = 1;
        while (b < 33 && !RX.n[b]) b++;
        if (b == 33) return 0;
        const rad_t *a = RX.a[b]; const long n = RX.n[b];
        uint32_t m = a[0].k;
        for (long i = 1; i < n; i++) if (a[i].k < m) m = a[i].k;
        RX.last = m; RX.n[b] = 0;
        for (long i = 0; i < n; i++) rx_put(rx_at(a[i].k), a[i]);       /* all of them land in nearer buckets */
    }
    const rad_t e = RX.a[0][--RX.n[0]];
    *g = e.g; *s = e.s;
    return 1;
}

static inline void hpush_(heap_t *H, float f, float g, int32_t s) {
    if (H->n == H->cap) {
        H->cap = H->cap ? H->cap * 2 : (1 << 16);
        H->a = (item_t *)realloc(H->a, sizeof(item_t) * H->cap);
    }
    item_t *h = H->a;
    long i = H->n++;
    while (i > 0) {
        long p = (i - 1) >> 2;
        if (h[p].f <= f) break;
        h[i] = h[p];
        i = p;
    }
    h[i].f = f; h[i].g = g; h[i].s = s;
}

static inline item_t hpop_(heap_t *H) {
    item_t *h = H->a;
    item_t top = h[0];
    const long n = --H->n;
    const item_t last = h[n];
    long i = 0;
    for (;;) {
        long c = 4 * i + 1;
        if (c >= n) break;
        long e = c + 4 < n ? c + 4 : n, m = c;
        for (long k = c + 1; k < e; k++) if (h[k].f < h[m].f) m = k;
        if (h[m].f >= last.f) break;
        h[i] = h[m];
        i = m;
    }
    if (n > 0) h[i] = last;
    return top;
}

#define hpush(f, g, s) hpush_(&HP, f, g, s)
#define hpop() hpop_(&HP)

static const int DX[8] = {1, 1, 0, -1, -1, -1, 0, 1};
static const int DY[8] = {0, 1, 1, 1, 0, -1, -1, -1};

/* Can a target be reached from the sources at all? Two floods over (layer, cell) by the search's moves, one from each
 * end, the smaller front first: they meet, or one of them runs dry (a walled-in pad is known at once, whichever end it
 * is at). Far cheaper than the search, which would visit every state to learn that there is no way. mark: [nl * WN],
 * zeroed; 1 = seen from the sources, 2 = from the targets. Returns 1, 0, or -1 (out of memory). */
static int reachable(int nx, long N, int nl, const uint8_t *lt, const uint8_t *lv, const int32_t *src, long nsrc,
                     const uint8_t *tmask, int ti0, int ti1, int tj0, int tj1, int wi0, int wi1, int wj0, int wj1,
                     int allow_vias, uint8_t *mark)
{
    const int ww = wi1 - wi0 + 1, wh = wj1 - wj0 + 1;
    const long WN = (long)ww * wh;
    typedef struct { int16_t l, i; int32_t j; } at_t;
    at_t *q[2]; long qh[2] = {0, 0}, qt[2] = {0, 0}, cap[2];
    for (int k = 0; k < 2; k++) {
        cap[k] = 1 << 14;
        q[k] = (at_t *)malloc(sizeof(at_t) * cap[k]);
        if (!q[k]) { if (k) free(q[0]); return -1; }
    }
    int res = 0;
#define SEE(k, L, J, I) do { long _v = (long)(L) * WN + (long)((J) - wj0) * ww + ((I) - wi0); \
        uint8_t _m = mark[_v]; \
        if (_m & (2 >> (k))) { res = 1; goto done; } \
        if (!_m) { mark[_v] = (uint8_t)(1 << (k)); \
            if (qt[k] == cap[k]) { cap[k] *= 2; at_t *_q = (at_t *)realloc(q[k], sizeof(at_t) * cap[k]); \
                if (!_q) { res = -1; goto done; } q[k] = _q; } \
            q[k][qt[k]].l = (int16_t)(L); q[k][qt[k]].i = (int16_t)(I); q[k][qt[k]].j = (J); qt[k]++; } } while (0)
    for (long k = 0; k < nsrc; k++) {
        int l = (int)(src[k] / N); long idx = src[k] % N;
        if (l < 0 || l >= nl) continue;
        int j = (int)(idx / nx), i = (int)(idx % nx);
        if (j < wj0 || j > wj1 || i < wi0 || i > wi1 || !lt[l * N + idx]) continue;
        SEE(0, l, j, i);
    }
    for (int l = 0; l < nl; l++)
        for (int j = tj0 > wj0 ? tj0 : wj0; j <= tj1 && j <= wj1; j++) {
            const uint8_t *tr = tmask + l * N + (long)j * nx, *lr = lt + l * N + (long)j * nx;
            for (int i = ti0 > wi0 ? ti0 : wi0; i <= ti1 && i <= wi1; i++) if (tr[i] && lr[i]) SEE(1, l, j, i);
        }
    for (;;) {
        long a = qt[0] - qh[0], b = qt[1] - qh[1];
        if (!a || !b) break;
        int k = b < a;
        long end = qt[k];                                /* one whole front at a time */
        while (qh[k] < end) {
            const int l = q[k][qh[k]].l, i = q[k][qh[k]].i, j = q[k][qh[k]].j;
            qh[k]++;
            const long idx = (long)j * nx + i;
            const uint8_t *c = lt + l * N + idx;
            const int e = i < wi1 && c[1], w = i > wi0 && c[-1], n = j < wj1 && c[nx], s = j > wj0 && c[-nx];
            if (e) SEE(k, l, j, i + 1);
            if (w) SEE(k, l, j, i - 1);
            if (n) SEE(k, l, j + 1, i);
            if (s) SEE(k, l, j - 1, i);
            /* a diagonal needs both cells beside it legal, so what it reaches is reached through them */
            if (allow_vias && lv[idx])
                for (int ol = 0; ol < nl; ol++) if (ol != l && lt[ol * N + idx]) SEE(k, ol, j, i);
        }
    }
done:
#undef SEE
    free(q[0]); free(q[1]);
    return res;
}

/* The estimate of the search: the true cost from a cell to the nearest target, bends left out. It is worked out
 * backwards from the targets, cell by cell and only as far as the search asks for it (it goes on where it stopped), so
 * walls, prices and vias on the way are all in it. The search itself then looks at little more than the path's own
 * surroundings; with the bare distance as its estimate it visits most of the window once prices are high. */
typedef struct {
    int nx, nl, ww, allow_vias, si0, si1, sj0, sj1, wi0, wi1, wj0, wj1;
    long N, WN;
    const uint8_t *lt, *lv;
    const float *cc, *vc;
    float (*sc)[8], via_cost, *g;
    uint8_t *mark;
    long cells;                                            /* how many cells it has worked out */
} rev_t;

#define M_FWD 4        /* mark bits: the search's states of the cell are set up */
#define M_REV 8        /* the estimate's cost of the cell is set up */
#define M_EST 16       /* ... and final */

static inline float box_h(int j, int i, int i0, int i1, int j0, int j1) {     /* octilinear distance to a box of cells */
    const int dx = i < i0 ? i0 - i : (i > i1 ? i - i1 : 0), dy = j < j0 ? j0 - j : (j > j1 ? j - j1 : 0);
    const int mx = dx > dy ? dx : dy, mn = dx > dy ? dy : dx;
    return 10.0f * mx + (DG - 10.0f) * mn;
}
#define rev_h(R, j, i) box_h(j, i, (R)->si0, (R)->si1, (R)->sj0, (R)->sj1)

static float estimate(rev_t *R, long want) {
    if (R->mark[want] & M_EST) return R->g[want];
    const int nx = R->nx, ww = R->ww, nl = R->nl;
    const long N = R->N, WN = R->WN;
    float g; int32_t sv;
    while (rx_pop(&g, &sv)) {
        const uint32_t v = (uint32_t)sv;
        if ((R->mark[v] & M_EST) || g > R->g[v]) continue;
        R->mark[v] |= M_EST;
        R->cells++;
        const uint32_t l = v / (uint32_t)WN, w = v - l * (uint32_t)WN, wj = w / (uint32_t)ww;
        const int j = (int)wj + R->wj0, i = (int)(w - wj * (uint32_t)ww) + R->wi0;
        const long idx = (long)j * nx + i;
        const uint8_t *ltl = R->lt + l * N + idx;
        const float c0 = R->cc ? R->cc[l * N + idx] : 0.0f;       /* the price of coming into this cell */
        for (int d = 0; d < 8; d++) {
            const int ni = i + DX[d], nj = j + DY[d];
            if (nj < R->wj0 || nj > R->wj1 || ni < R->wi0 || ni > R->wi1) continue;
            if (!ltl[DX[d] + (long)DY[d] * nx]) continue;
            if ((d & 1) && !(ltl[DX[d]] && ltl[(long)DY[d] * nx])) continue;
            const long nv = (long)v + DX[d] + (long)DY[d] * ww;
            if (R->mark[nv] & M_EST) continue;
            const float ng = g + R->sc[l][d] + c0 * ((d & 1) ? DG * 0.1f : 1.0f);
            if (!(R->mark[nv] & M_REV) || ng < R->g[nv]) {
                R->mark[nv] |= M_REV; R->g[nv] = ng;
                rx_push(ng + rev_h(R, nj, ni), ng, (int32_t)nv);
            }
        }
        if (R->allow_vias && R->lv[idx]) {
            const float ng = g + R->via_cost + c0 + (R->vc ? R->vc[idx] : 0.0f);
            for (int ol = 0; ol < nl; ol++) {
                const long nv = (long)ol * WN + w;
                if (ol == (int)l || !R->lt[ol * N + idx] || (R->mark[nv] & M_EST)) continue;
                if (!(R->mark[nv] & M_REV) || ng < R->g[nv]) {
                    R->mark[nv] |= M_REV; R->g[nv] = ng;
                    rx_push(ng + rev_h(R, j, i), ng, (int32_t)nv);
                }
            }
        }
        if ((long)v == want) return R->g[v];
    }
    return 1e30f;                                          /* no way from there */
}

/* Returns the path length (cells, written to out as l*N+idx from source to target) or -1 / -2 (expansion
 * limit). out must hold out_cap entries. Window [wj0, wj1] x [wi0, wi1] (inclusive) bounds the search. */
long astar(int nx, int ny, int nl,
           const uint8_t *lt,          /* [nl][N] legal track cells */
           const uint8_t *lv,          /* [N] legal via cells (every layer) */
           const float *cc,            /* [nl][N] extra cell cost or NULL */
           const float *vc,            /* [N] extra cost of a via at the cell, or NULL */
           const int32_t *src, long nsrc,
           const uint8_t *tmask,       /* [nl][N] target cells */
           int ti0, int ti1, int tj0, int tj1,   /* target bounding box */
           int wi0, int wi1, int wj0, int wj1,
           float bend45, float bend90, float via_cost,
           const float *lfac,          /* [nl] the layer's cost factor */
           const float *xc,            /* [nl] factor for moves not along x */
           const float *yc,            /* [nl] factor for moves not along y */
           float hweight, int allow_vias, long max_expand,
           int32_t *out, long out_cap)
{
    if (nl < 1 || nl > 16) return -3;
    const long N = (long)nx * ny;
    const int ww = wi1 - wi0 + 1, wh = wj1 - wj0 + 1;
    const long WN = (long)ww * wh;
    /* the nine states of a cell are set up when the search first gets there (mark), so a search costs what it visits,
     * not what its window holds */
    float (*g)[9] = (float (*)[9])malloc(sizeof(float) * 9 * nl * WN);
    uint8_t (*came)[9] = (uint8_t (*)[9])malloc((size_t)9 * nl * WN);
    float *rg = (float *)malloc(sizeof(float) * nl * WN);
    uint8_t *mark = (uint8_t *)calloc((size_t)nl * WN, 1);
    long n = -1;
    if (!g || !came || !rg || !mark) { n = -3; goto end; }
    {
        int r = reachable(nx, N, nl, lt, lv, src, nsrc, tmask, ti0, ti1, tj0, tj1, wi0, wi1, wj0, wj1, allow_vias, mark);
        if (r <= 0) { n = r < 0 ? -3 : -1; goto end; }
    }
    HP.n = 0;
    rx_start();
    long off[8], woff[8];
    for (int d = 0; d < 8; d++) { off[d] = DX[d] + (long)DY[d] * nx; woff[d] = DX[d] + (long)DY[d] * ww; }
    float sc[16][8], lh[16];                               /* a layer's steps; the via still needed to reach a target */
    for (int l = 0; l < nl; l++) {
        int any = 0;
        for (int j = tj0; j <= tj1 && !any; j++)
            for (int i = ti0; i <= ti1; i++) if (tmask[l * N + (long)j * nx + i]) { any = 1; break; }
        lh[l] = (any || !allow_vias) ? 0.0f : via_cost;
        for (int d = 0; d < 8; d++) {
            float c = ((d & 1) ? DG : 10.0f) * lfac[l];
            if (d != 0 && d != 4) c *= xc[l];                     /* a layer routed along x */
            if (d != 2 && d != 6) c *= yc[l];                     /* a layer routed along y */
            sc[l][d] = c;
        }
    }
    const float turn[8] = {0, bend45, bend90, 0, 0, 0, bend90, bend45};
    rev_t R = {nx, nl, ww, allow_vias, nx, -1, ny, -1, wi0, wi1, wj0, wj1, N, WN, lt, lv, cc, vc, sc, via_cost, rg, mark, 0};
/* until the estimate has got to a cell: the bare distance to the targets' box, and the via it needs on a layer without one */
#define GUESS(lw, j, i, l) ((mark[lw] & M_EST) ? rg[lw] : box_h(j, i, ti0, ti1, tj0, tj1) + lh[l])
#define TOUCH(lw) do { if (!(mark[lw] & M_FWD)) { mark[lw] |= M_FWD; for (int _k = 0; _k < 9; _k++) g[lw][_k] = 1e30f; } } while (0)

    for (long k = 0; k < nsrc; k++) {                      /* the sources' box, for the estimate's own search */
        int l = (int)(src[k] / N); long idx = src[k] % N;
        if (l < 0 || l >= nl || !lt[l * N + idx]) continue;
        int j = (int)(idx / nx), i = (int)(idx % nx);
        if (j < wj0 || j > wj1 || i < wi0 || i > wi1) continue;
        if (i < R.si0) R.si0 = i;
        if (i > R.si1) R.si1 = i;
        if (j < R.sj0) R.sj0 = j;
        if (j > R.sj1) R.sj1 = j;
    }
    for (int l = 0; l < nl; l++)
        for (int j = tj0 > wj0 ? tj0 : wj0; j <= tj1 && j <= wj1; j++)
            for (int i = ti0 > wi0 ? ti0 : wi0; i <= ti1 && i <= wi1; i++) {
                const long at = l * N + (long)j * nx + i;
                if (!tmask[at] || !lt[at]) continue;
                const long v = (long)l * WN + (long)(j - wj0) * ww + (i - wi0);
                mark[v] |= M_REV; rg[v] = 0;
                rx_push(rev_h(&R, j, i), 0, (int32_t)v);
            }
    /* Where prices differ from cell to cell, the very cheapest path can take a look at every state there is, and one a few
     * per cent dearer a thousandth of that. So it is asked for exactly as far as that stays cheap, then with a heavier
     * estimate; the estimate worked out so far serves each try. */
    const float tries[3] = {hweight, hweight > 1.3f ? hweight : 1.3f, hweight > 2.0f ? hweight : 2.0f};
    long expanded = 0, all = 0, found = -1;
    const uint32_t uWN = (uint32_t)WN, uww = (uint32_t)ww;
    for (int go = 0; go < 3 && found < 0; go++) {
    const float hw = tries[go];
    if (go) {
        HP.n = 0;
        for (long k = 0; k < nl * WN; k++) mark[k] &= (uint8_t)~M_FWD;
    }
    all += expanded; expanded = 0;
    for (long k = 0; k < nsrc; k++) {
        int l = (int)(src[k] / N); long idx = src[k] % N;
        if (l < 0 || l >= nl) continue;
        int j = (int)(idx / nx), i = (int)(idx % nx);
        if (j < wj0 || j > wj1 || i < wi0 || i > wi1) continue;
        if (!lt[l * N + idx]) continue;
        long lw = (long)l * WN + (long)(j - wj0) * ww + (i - wi0);
        TOUCH(lw);
        if (g[lw][8] > 0) {
            g[lw][8] = 0; came[lw][8] = 15;
            hpush(hw * GUESS(lw, j, i, l), 0, (int32_t)(lw * 9 + 8));
        }
    }
    while (HP.n > 0) {
        const item_t it = hpop();
        const uint32_t s = (uint32_t)it.s, lw = s / 9;
        const int d = (int)(s - lw * 9);
        if (it.g > g[lw][d]) continue;
        if (!(mark[lw] & M_EST)) {                         /* queued on the bare distance: now the real estimate */
            const float h = estimate(&R, lw);
            if (h < 1e29f) hpush(it.g + hw * h, it.g, it.s);
            continue;
        }
        const uint32_t l = lw / uWN, w = lw - l * uWN, wj = w / uww;
        const int j = (int)wj + wj0, i = (int)(w - wj * uww) + wi0;
        const long idx = (long)j * nx + i;
        if (tmask[l * N + idx]) { found = s; break; }
        if (all + ++expanded > max_expand) break;
        if (go < 2 ? expanded > 30000 + R.cells / 4 : expanded > 2 * R.cells + 20000) break;     /* the last: only a turn */
        const uint8_t *ltl = lt + l * N + idx;
        const float *ccl = cc ? cc + l * N + idx : NULL;
        const float gs = it.g;
        const int n0 = d == 8 ? 0 : d + 6, n1 = d == 8 ? 8 : d + 11;     /* 90 degrees either side of the way it came */
        for (int q = n0; q < n1; q++) {
            const int nd = q & 7;
            const int ni = i + DX[nd], nj = j + DY[nd];
            if (nj < wj0 || nj > wj1 || ni < wi0 || ni > wi1) continue;
            const long o = off[nd];
            if (!ltl[o]) continue;
            if ((nd & 1) && !(ltl[DX[nd]] && ltl[(long)DY[nd] * nx])) continue;
            float ng = gs + sc[l][nd];
            if (ccl) ng += ccl[o] * ((nd & 1) ? DG * 0.1f : 1.0f);
            if (d != 8) ng += turn[(nd - d + 8) & 7];
            const long nw = (long)lw + woff[nd];
            TOUCH(nw);
            if (ng < g[nw][nd]) {
                g[nw][nd] = ng; came[nw][nd] = (uint8_t)d;
                hpush(ng + hw * GUESS(nw, nj, ni, l), ng, (int32_t)(nw * 9 + nd));
            }
        }
        if (allow_vias && lv[idx]) {
            for (int ol = 0; ol < nl; ol++) {
                if (ol == (int)l || !lt[ol * N + idx]) continue;
                const long nw = (long)ol * WN + w;
                float ng = gs + via_cost + (cc ? cc[ol * N + idx] : 0.0f) + (vc ? vc[idx] : 0.0f);
                TOUCH(nw);
                if (ng < g[nw][8]) {
                    g[nw][8] = ng; came[nw][8] = (uint8_t)(16 + l * 9 + d);
                    hpush(ng + hw * GUESS(nw, j, i, ol), ng, (int32_t)(nw * 9 + 8));
                }
            }
        }
    }
    if (HP.n == 0) break;                                  /* everything looked at: no way */
    }
    if (found >= 0) {
        /* walk back: came = previous direction (same layer, cell - off[d]), 16 + pl * 9 + pd = via from layer pl */
        long lw = found / 9; int d = (int)(found % 9);
        n = 0;
        while (1) {
            int l = (int)(lw / WN);
            long w = lw % WN;
            if (n >= out_cap) { n = -4; break; }
            out[n++] = (int32_t)(l * N + (w / ww + wj0) * nx + (w % ww + wi0));
            uint8_t c = came[lw][d];
            if (c == 15) break;
            if (c >= 16) {            /* arrived by via: predecessor on layer pl, same cell */
                int v = c - 16;
                lw = (long)(v / 9) * WN + w; d = v % 9;
            } else {                  /* arrived moving in direction d from the cell before, there with direction c */
                lw -= woff[d]; d = c;
            }
        }
        if (n > 0) {                  /* reverse to source -> target */
            for (long a = 0, b = n - 1; a < b; a++, b--) { int32_t t = out[a]; out[a] = out[b]; out[b] = t; }
        }
    } else if (all + expanded > max_expand) {
        n = -2;
    }
end:
    free(g); free(came); free(rg); free(mark);
    return n;
}

/* ---------------------------------------------------------------- the route plan's search (tw/route/plan.py)
 * A coarse grid of tiles per layer. Steps cost what the plan's negotiation says: ce = step east from (i, j), cn = step
 * north (+y) from (i, j), the same both ways; a negative cost is no step. A via changes to any other layer inside a tile
 * at cv (negative: no via there). A bend costs `bend`. The estimate is hmin times the tile distance to the targets' box.
 * Returns the path length (written to out as l*N + idx, source to target), -1 no path, -3 out of memory. */
long gr_search(int nx, int ny, int nl, const float *ce, const float *cn, const float *cv,
               const int32_t *src, long nsrc, const uint8_t *tmask, int ti0, int ti1, int tj0, int tj1,
               float bend, float hmin, int32_t *out, long out_cap)
{
    const long N = (long)nx * ny;
    const long S = (long)nl * N * 5;
    float *g = (float *)malloc(sizeof(float) * S);
    int32_t *came = (int32_t *)malloc(sizeof(int32_t) * S);
    if (!g || !came) { free(g); free(came); return -3; }
    for (long k = 0; k < S; k++) g[k] = 1e30f;
    HP.n = 0;
    static const int GX[4] = {1, 0, -1, 0}, GY[4] = {0, 1, 0, -1};
#define GH(idx) ({ int _j = (int)((idx) / nx), _i = (int)((idx) % nx); \
        int _dx = (_i < ti0) ? ti0 - _i : ((_i > ti1) ? _i - ti1 : 0); \
        int _dy = (_j < tj0) ? tj0 - _j : ((_j > tj1) ? _j - tj1 : 0); \
        hmin * (float)(_dx + _dy); })
    for (long k = 0; k < nsrc; k++) {
        long v = src[k];
        if (v < 0 || v >= (long)nl * N) continue;
        long s = v * 5 + 4;
        if (g[s] > 0) { g[s] = 0; came[s] = -1; hpush(GH(v % N), 0, (int32_t)s); }
    }
    long found = -1;
    while (HP.n > 0) {
        item_t it = hpop();
        long s = it.s;
        if (it.g > g[s]) continue;
        int d = (int)(s % 5);
        long v = s / 5;
        int l = (int)(v / N);
        long idx = v % N;
        if (tmask[v]) { found = s; break; }
        int j = (int)(idx / nx), i = (int)(idx % nx);
        for (int nd = 0; nd < 4; nd++) {
            if (d != 4 && ((nd + 2) & 3) == d) continue;          /* no turning back */
            int ni = i + GX[nd], nj = j + GY[nd];
            if (ni < 0 || nj < 0 || ni >= nx || nj >= ny) continue;
            float c;
            if (nd == 0) c = ce[l * N + idx];
            else if (nd == 2) c = ce[l * N + idx - 1];
            else if (nd == 1) c = cn[l * N + idx];
            else c = cn[l * N + idx - nx];
            if (c < 0) continue;
            if (d != 4 && d != nd) c += bend;
            long nidx = (long)nj * nx + ni;
            long ns = ((long)l * N + nidx) * 5 + nd;
            float ng = it.g + c;
            if (ng < g[ns]) { g[ns] = ng; came[ns] = (int32_t)s; hpush(ng + GH(nidx), ng, (int32_t)ns); }
        }
        float vc = cv[idx];
        if (vc >= 0) {
            for (int ol = 0; ol < nl; ol++) {
                if (ol == l) continue;
                long ns = ((long)ol * N + idx) * 5 + 4;
                float ng = it.g + vc;
                if (ng < g[ns]) { g[ns] = ng; came[ns] = (int32_t)s; hpush(ng + GH(idx), ng, (int32_t)ns); }
            }
        }
    }
    long n = -1;
    if (found >= 0) {
        n = 0;
        long s = found;
        while (s >= 0) {
            if (n >= out_cap) { n = -4; break; }
            out[n++] = (int32_t)(s / 5);
            s = came[s];
        }
        if (n > 0)
            for (long a = 0, b = n - 1; a < b; a++, b--) { int32_t t = out[a]; out[a] = out[b]; out[b] = t; }
    }
    free(g); free(came);
    return n;
}

/* ---------------------------------------------------------------- the board's raster (tw/route/router.py, Board)
 * One stamp: the cells near a piece of copper, for every profile and layer at once. */

/* distance from (x, y) to the copper: a segment (g = ax, ay, bx, by, half width), a disc (g = cx, cy, r) or a polygon
 * (g = its points, ng of them; 0 inside) */
static void row_dist(int kind, const double *g, long ng, double y, double x0, double res, int i0, int i1, double *d)
{
    if (kind == 0) {
        const double ax = g[0], ay = g[1], dx = g[2] - g[0], dy = g[3] - g[1], h = g[4], L2 = dx * dx + dy * dy;
        for (int i = i0; i < i1; i++) {
            const double px = x0 + i * res - ax, py = y - ay;
            double t = L2 > 0 ? (px * dx + py * dy) / L2 : 0;
            t = t < 0 ? 0 : t > 1 ? 1 : t;
            const double u = px - t * dx, v = py - t * dy, e = sqrt(u * u + v * v) - h;
            d[i - i0] = e > 0 ? e : 0;
        }
    } else if (kind == 1) {
        for (int i = i0; i < i1; i++) {
            const double u = x0 + i * res - g[0], v = y - g[1], e = sqrt(u * u + v * v) - g[2];
            d[i - i0] = e > 0 ? e : 0;
        }
    } else {
        for (int i = i0; i < i1; i++) d[i - i0] = 1e300;
        for (long k = 0; k < ng; k++) {
            const double *a = g + 2 * k, *b = g + 2 * ((k + 1) % ng);
            const double dx = b[0] - a[0], dy = b[1] - a[1], L2 = dx * dx + dy * dy, py = y - a[1];
            for (int i = i0; i < i1; i++) {
                const double px = x0 + i * res - a[0];
                double t = L2 > 0 ? (px * dx + py * dy) / L2 : 0;
                t = t < 0 ? 0 : t > 1 ? 1 : t;
                const double u = px - t * dx, v = py - t * dy, e = u * u + v * v;
                if (e < d[i - i0]) d[i - i0] = e;
            }
        }
        for (int i = i0; i < i1; i++) d[i - i0] = sqrt(d[i - i0]);
        for (long k = 0; k < ng; k++) {                               /* inside (even-odd): touching */
            const double *a = g + 2 * k, *b = g + 2 * ((k + 1) % ng);
            if ((a[1] > y) == (b[1] > y)) continue;
            const double xc = a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1]);
            for (int i = i0; i < i1; i++) if (x0 + i * res < xc) d[i - i0] = -1 - d[i - i0];      /* flips: < 0 when odd */
        }
        for (int i = i0; i < i1; i++) if (d[i - i0] < 0) d[i - i0] = 0;
    }
}

static inline void mark_row(int32_t *c, const double *d, int n, double thr, int32_t code)
{   /* free -> code, another net's -> nobody's (-2); a negative code takes the cell whatever it held */
    if (code < 0) { for (int i = 0; i < n; i++) if (d[i] < thr) c[i] = code; return; }
    for (int i = 0; i < n; i++) if (d[i] < thr) c[i] = c[i] == -1 ? code : (c[i] >= 0 && c[i] != code) ? -2 : c[i];
}

/* TA, VA: [np][nl][ny][nx] who may put a track's, a via's centre there. tthr, vthr: [np] nearer than this it may not be
 * (tthr NULL: vias only); layers: bits. */
void gr_stamp(int32_t *TA, int32_t *VA, int np, int nl, int ny, int nx, double x0, double y0, double res,
              int kind, const double *g, long ng, int j0, int j1, int i0, int i1,
              const double *tthr, const double *vthr, uint32_t layers, int32_t code, int32_t vcode)
{
    if (i1 <= i0 || j1 <= j0) return;
    const long N = (long)nx * ny; const int n = i1 - i0;
    double *d = (double *)malloc(sizeof(double) * n), top = 0;
    if (!d) return;
    for (int p = 0; p < np; p++) { if (tthr && tthr[p] > top) top = tthr[p]; if (vthr[p] > top) top = vthr[p]; }
    for (int j = j0; j < j1; j++) {
        row_dist(kind, g, ng, y0 + j * res, x0, res, i0, i1, d);
        int a = 0, b = n;                                             /* the part of the row anything reaches */
        while (a < b && d[a] >= top) a++;
        while (b > a && d[b - 1] >= top) b--;
        if (a == b) continue;
        const long at = (long)j * nx + i0 + a;
        for (int p = 0; p < np; p++)
            for (int l = 0; l < nl; l++) {
                if (!(layers >> l & 1)) continue;
                const long o = ((long)p * nl + l) * N + at;
                if (tthr) mark_row(TA + o, d + a, b - a, tthr[p], code);
                mark_row(VA + o, d + a, b - a, vthr[p], vcode);
            }
    }
    free(d);
}

/* A negotiation's claim counts: one more (or less) claim on every cell near a piece of copper, for tracks on its layers
 * (dt) and for vias (dv, or its hole within rh of (hx, hy)). */
void gr_claim(uint16_t *ot, uint16_t *ov, int nl, int ny, int nx, double x0, double y0, double res,
              int kind, const double *g, int j0, int j1, int i0, int i1, double dt, double dv, double rh,
              uint32_t layers, int sign)
{
    if (i1 <= i0 || j1 <= j0) return;
    const long N = (long)nx * ny; const int n = i1 - i0;
    double *d = (double *)malloc(sizeof(double) * n);
    if (!d) return;
    const uint16_t s = (uint16_t)sign;
    for (int j = j0; j < j1; j++) {
        const long at = (long)j * nx + i0;
        row_dist(kind, g, 0, y0 + j * res, x0, res, i0, i1, d);
        for (int l = 0; l < nl; l++) if (layers >> l & 1) {
            uint16_t *c = ot + l * N + at;
            for (int i = 0; i < n; i++) c[i] = (uint16_t)(c[i] + (d[i] < dt ? s : 0));
        }
        uint16_t *c = ov + at;
        if (kind == 1 && rh > 0) {
            const double v = y0 + j * res - g[1];
            for (int i = 0; i < n; i++) {
                const double u = x0 + (i0 + i) * res - g[0];
                c[i] = (uint16_t)(c[i] + ((d[i] < dv || u * u + v * v < rh * rh) ? s : 0));
            }
        } else for (int i = 0; i < n; i++) c[i] = (uint16_t)(c[i] + (d[i] < dv ? s : 0));
    }
    free(d);
}

/* Where a net may run, in the window: lt [nl][N] for its tracks, lv [N] for its vias (legal on every layer). T, V: its
 * profile's rasters [nl][N]; Tn, Vn: the neck profile's, for the cells of `neck` (or NULL); via_ok, no_via: [N] or NULL. */
void gr_legal(const int32_t *T, const int32_t *V, const int32_t *Tn, const int32_t *Vn, const uint8_t *neck,
              const uint8_t *via_ok, const uint8_t *no_via, int nl, int ny, int nx, int32_t code,
              int j0, int j1, int i0, int i1, uint8_t *lt, uint8_t *lv)
{
    const long N = (long)nx * ny; const int n = i1 - i0;
    if (n <= 0) return;
    for (int j = j0; j < j1; j++) {
        const long at = (long)j * nx + i0;
        uint8_t *v = lv + at;
        const uint8_t *k = Tn ? neck + at : NULL;
        for (int i = 0; i < n; i++) v[i] = (via_ok ? via_ok[at + i] != 0 : 1) & (no_via ? no_via[at + i] == 0 : 1);
        for (int l = 0; l < nl; l++) {
            const int32_t *t = T + l * N + at, *u = V + l * N + at;
            uint8_t *o = lt + l * N + at;
            for (int i = 0; i < n; i++) { o[i] = (t[i] == -1) | (t[i] == code); }
            if (!k) { for (int i = 0; i < n; i++) v[i] &= (u[i] == -1) | (u[i] == code); continue; }
            const int32_t *tn = Tn + l * N + at, *un = Vn + l * N + at;
            for (int i = 0; i < n; i++) {
                if (k[i]) o[i] = (tn[i] == -1) | (tn[i] == code);
                v[i] &= k[i] ? ((un[i] == -1) | (un[i] == code)) : ((u[i] == -1) | (u[i] == code));
            }
        }
    }
}

/* ---------------------------------------------------------------- a cell path pulled tight (Router._pull_tight)
 * Runs of the path replaced by the fewest straight or 45-degree pieces that stay on legal cells, no corner sharper than
 * a right angle. lt: [N] legal cells of the layer; pts: n cells (j, i); out: room for 4 * n cells. Returns how many. */
typedef struct { int j, i; } cell_t;

static int seg_ok(const uint8_t *lt, int nx, cell_t a, cell_t b)
{
    const int dj = b.j - a.j, di = b.i - a.i, aj = abs(dj), ai = abs(di), n = aj > ai ? aj : ai;
    if (!n) return 1;
    if (dj && di && aj != ai) return 0;
    const int sj = (dj > 0) - (dj < 0), si = (di > 0) - (di < 0);
    const long step = (long)sj * nx + si;
    const uint8_t *c = lt + (long)a.j * nx + a.i;
    if (sj && si) {
        for (int k = 0; k < n; k++, c += step) if (!c[0] || !c[si] || !c[(long)sj * nx]) return 0;
        return c[0] != 0;
    }
    for (int k = 0; k <= n; k++, c += step) if (!*c) return 0;
    return 1;
}

static int dogleg(const uint8_t *lt, int nx, cell_t a, cell_t b, int chamfer, cell_t *w)      /* the corners between, or -1 */
{
    const int dj = b.j - a.j, di = b.i - a.i, aj = abs(dj), ai = abs(di);
    if (!dj || !di || aj == ai) return seg_ok(lt, nx, a, b) ? 0 : -1;
    const int sj = dj > 0 ? 1 : -1, si = di > 0 ? 1 : -1, m = aj < ai ? aj : ai, c = chamfer < m ? chamfer : m;
    if (m > chamfer)
        for (int h = 1; h >= 0; h--) {
            const cell_t p = h ? (cell_t){a.j, b.i - si * c} : (cell_t){b.j - sj * c, a.i};
            const cell_t q = h ? (cell_t){a.j + sj * c, b.i} : (cell_t){b.j, a.i + si * c};
            if (seg_ok(lt, nx, a, p) && seg_ok(lt, nx, p, q) && seg_ok(lt, nx, q, b)) { w[0] = p; w[1] = q; return 2; }
        }
    const cell_t two[2] = {{b.j - sj * m, b.i - si * m}, {a.j + sj * m, a.i + si * m}};        /* straight first, diagonal first */
    for (int k = 0; k < 2; k++)
        if (seg_ok(lt, nx, a, two[k]) && seg_ok(lt, nx, two[k], b)) { w[0] = two[k]; return 1; }
    return -1;
}

long gr_pull(const uint8_t *lt, int nx, const int32_t *pts, long n, int chamfer, int32_t *out)
{
    const cell_t *p = (const cell_t *)pts; cell_t *o = (cell_t *)out;
    long m = 0, i = 0;
    if (n <= 0) return 0;
    o[m++] = p[0];
    while (i < n - 1) {
        cell_t w[2]; int k = 0; long j;
        for (j = n - 1; j > i; j--) {
            k = dogleg(lt, nx, p[i], p[j], chamfer, w);
            if (k < 0) continue;
            if (m >= 2) {                                             /* the corner it makes with the piece before */
                const cell_t u = o[m - 2], v = o[m - 1], x = k ? w[0] : p[j];
                if ((long)(u.j - v.j) * (x.j - v.j) + (long)(u.i - v.i) * (x.i - v.i) > 0) continue;
            }
            break;
        }
        if (j == i) { j = i + 1; k = 0; m--; o[m++] = p[i]; }         /* no way: one step along the path */
        for (int q = 0; q < k; q++) o[m++] = w[q];
        o[m++] = p[j];
        i = j;
    }
    long s = 1;                                                       /* points on a straight line taken out */
    for (long k = 1; k < m - 1; k++) {
        const cell_t a = o[s - 1], b = o[k], c = o[k + 1];
        if ((long)(b.j - a.j) * (c.i - b.i) == (long)(b.i - a.i) * (c.j - b.j)) continue;
        o[s++] = b;
    }
    if (m > 1) o[s++] = o[m - 1];
    return s;
}
