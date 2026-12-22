// The floorplan: the board to scale before the schematic exists -- the outline and its size, the mounting
// holes, each connector on its edge, the main blocks where they go, keep-outs -- drawn from the canvas's
// floorplan section (canvas.py). Everything can be dragged: blocks, keep-outs and holes anywhere on the board,
// connectors along the edges (onto another edge too), the board's corner to resize it. A click selects: R turns
// it a quarter (a connector: along its edge or across it), F puts it on the other side of the board, L locks it
// (Claude keeps it where it is), the arrow keys nudge it (Shift: 5 mm). Top / Bottom / Both shows one side or both;
// what sits on the bottom is drawn dashed, seen through the board from the top. Solve packs everything inside the board without overlaps (fpsolve.py). Each change is saved and told to Claude (PATCH .../canvas/floorplan). Millimetres
// from the board's top-left corner, y down.
import { h, api, toast } from "./util.js";
import { icon } from "./icons.js";

const NS = "http://www.w3.org/2000/svg";
const enc = encodeURIComponent;
const snap = (v, q = 0.5) => Math.round(v / q) * q;
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const fmt = (v) => (Math.round(v * 10) / 10).toString();

function el(tag, attrs = {}, ...kids) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null) e.setAttribute(k, v);
  for (const k of kids) if (k != null) e.appendChild(typeof k === "string" ? document.createTextNode(k) : k);
  return e;
}

// how long a connector is along its edge: w, or h when it is turned (rot 90: its other side lies along the edge)
const turned = (it) => (it.rot || 0) % 180 === 90;
export const alongOf = (it) => (turned(it) ? it.h || 6 : it.w || 8);
const connName = (it) => { const n = [it.ref, it.label].filter(Boolean).join(" "); return n.length > 26 ? n.slice(0, 25) + "…" : n; };
// a name's width in the drawing, measured in the label's own font (.fp-cl: 600 11px)
let measureCtx = null;
const ROW = 17;                                       // between rows of names: a name's box is about 16 px tall
const nameW = (t) => {
  if (!measureCtx) {
    measureCtx = document.createElement("canvas").getContext("2d");
    measureCtx.font = `600 ${12 * (parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--ts")) || 1)}px ${getComputedStyle(document.body).fontFamily || "sans-serif"}`;
  }
  return measureCtx.measureText(t).width + 6;
};
// how many rows the names on a top or bottom edge need at a scale (connLabels lays them out the same way)
function labelRows(conns, edge, W, H, S) {
  const rows = [];
  for (const it of conns.filter((c) => c.edge === edge).sort((a, b) => connectorRect(a, W, H)[0] - connectorRect(b, W, H)[0])) {
    const r = connectorRect(it, W, H), cx = (r[0] + r[2] / 2) * S, w = nameW(connName(it));
    let row = rows.findIndex((end) => cx - w / 2 > end + 6);
    if (row < 0) { row = rows.length; rows.push(-1e9); }
    rows[row] = cx + w / 2;
  }
  return Math.max(1, rows.length);
}
// a connector's rectangle on the board: along its edge, into the board, its outer side flush with the edge
export function connectorRect(it, W, H) {
  const w = alongOf(it), d = turned(it) ? it.w || 8 : it.h || 6, at = it.at ?? (it.edge === "left" || it.edge === "right" ? H / 2 : W / 2);
  if (it.edge === "left") return [0, at - w / 2, d, w];
  if (it.edge === "right") return [W - d, at - w / 2, d, w];
  if (it.edge === "top") return [at - w / 2, 0, w, d];
  return [at - w / 2, H - d, w, d];
}
// a block's (or keep-out's) rectangle, turned a quarter when its rotation says so
function blockRect(it) {
  const q = (it.rot || 0) % 180 === 90, w = q ? it.h : it.w, hh = q ? it.w : it.h;
  return [it.x - w / 2, it.y - hh / 2, w, hh];
}
// text in lines of at most n characters, at most k lines (the last one cut with an ellipsis when it must be)
function wrap(text, n, k) {
  const out = [];
  let cur = "";
  for (const w of String(text).split(/\s+/)) {
    if (!cur) cur = w;
    else if ((cur + " " + w).length <= n) cur += " " + w;
    else { out.push(cur); cur = w; }
  }
  if (cur) out.push(cur);
  const lines = out.map((l) => (l.length > n ? l.slice(0, n - 1) + "…" : l));
  if (lines.length > k) { lines.length = k; lines[k - 1] = lines[k - 1].slice(0, Math.max(1, n - 1)) + "…"; }
  return lines;
}
function overlaps(a, b) { return a[0] < b[0] + b[2] - 0.01 && b[0] < a[0] + a[2] - 0.01 && a[1] < b[1] + b[3] - 0.01 && b[1] < a[1] + a[3] - 0.01; }
const sideOf = (it) => (it.side === "bottom" ? "bottom" : "top");

export class FloorplanView {
  // opts: {pid, editable, maxSize: [a, b] | null, width, maxHeight}
  constructor(fp, opts = {}) {
    this.opts = { editable: true, width: 520, maxHeight: 330, ...opts };
    this.el = h("div.fp", { tabindex: "-1" });
    this.el.__fp = this;                             // for debugging from the console, and the browser tests
    this.tip = h("div.fp-tip", { style: { display: "none" } });
    this.bar = h("div.fp-bar", { style: { display: "none" } });
    this.el.append(this.tip, this.bar);
    this.links = opts.links || [];                   // [[id, id]]: what is joined to what, drawn as thin lines
    this.showLinks = localStorage.getItem("tw.fp.links") !== "0";
    this.undone = []; this.redo = [];
    this.panel = opts.panel ? h("div.fp-panel") : null;
    if (this.opts.editable && this.opts.pid) {
      this.solveBtn = h("button.btn.sm.fp-solve", { onclick: () => this.solve(), "data-tip": "Fit everything on the board without overlaps. What you placed or locked stays" },
        icon("layout-grid", 13), "Fit everything");
      this.el.appendChild(this.solveBtn);
    }
    this.view = "both";                               // which side is shown: top | bottom | both
    this.sides = h("div.fp-sides");
    this.el.appendChild(this.sides);
    this.caption = h("div.fp-solved", { style: { display: "none" } });
    this.el.appendChild(this.caption);
    this.selId = null;
    this.proposal = null; this.take = new Set();          // Claude's suggested layout, and the moves the user would take
    this.el.addEventListener("keydown", (e) => this.key(e));
    this.set(fp);
  }

  // Claude's suggestion, drawn as ghosts: {moves: [{id, x, y | edge, at, rot, why}]}; onTake(set) when the user
  // picks a ghost in or out
  setProposal(pr, onTake) {
    const ids = ((pr && pr.moves) || []).map((m) => m.id);
    const same = this.proposal && JSON.stringify(this.proposal.moves) === JSON.stringify(pr && pr.moves);
    this.proposal = pr && pr.moves && pr.moves.length ? pr : null;
    if (!same) this.take = new Set(ids);
    this.onTake = onTake || null;
    this.draw();
  }

  set(fp) {
    if (this.drag) { this.pendingFp = fp; return; }             // a drag is under way: draw it once it is dropped
    this.fp = JSON.parse(JSON.stringify(fp));
    (this.fp.keepouts || []).forEach((k, i) => { if (!k.id) k.id = `K${i + 1}`; });     // saved before keep-outs had ids
    if (this.selId && !this.find(this.selId)) this.selId = null;
    this.draw();
  }

  async solve() {
    const before = JSON.parse(JSON.stringify(this.fp));
    this.solveBtn.disabled = true;
    try {
      const r = await api(`/api/projects/${enc(this.opts.pid)}/canvas/floorplan/solve`, { body: {} });
      this.set(r.floorplan);
      const lines = r.report.lines || [];
      const unfit = r.report.unfit.length;                 // what moved is written under the plan
      toast(unfit ? `${unfit} still ${unfit === 1 ? "does" : "do"} not fit` : lines.length ? "Floorplan solved" : "Already clear: nothing overlaps", unfit ? "warn" : "ok", lines.length ? 9000 : 3000,
        lines.length ? { label: "Undo", run: async () => { const u = await api(`/api/projects/${enc(this.opts.pid)}/canvas/floorplan/solve`, { body: { restore: before } }); this.set(u.floorplan); } } : null);
    } catch (e) { toast(e.message, "error"); }
    finally { this.solveBtn.disabled = false; }
  }

  resize(width, height) {
    if (Math.abs(width - this.opts.width) <= 12 && (!height || Math.abs(height - this.opts.maxHeight) <= 12)) return;
    this.opts.width = width; if (height) this.opts.maxHeight = height;
    this.draw();
  }

  // everything that can be picked, by id
  find(id) {
    const fp = this.fp;
    for (const it of fp.items || []) if (it.id === id) return { kind: it.edge ? "conn" : "blk", it };
    for (const it of fp.holes || []) if (it.id === id) return { kind: "hole", it };
    for (const it of fp.keepouts || []) if (it.id === id) return { kind: "ko", it };
    return null;
  }

  draw() {
    const fp = this.fp, { width, maxHeight } = this.opts;
    const W = fp.board.w, H = fp.board.h;
    const edgeConns = (fp.items || []).filter((it) => it.edge);
    const sideW = (e) => Math.max(0, ...edgeConns.filter((c) => c.edge === e).map((c) => nameW(connName(c))));
    // while something is dragged the drawing keeps its place, whichever edge the names move to
    const held = this.drag && this.drag.what.kind !== "board" ? this.frame : null;
    const ML = held ? held.ML : Math.max(34, sideW("left") + 16), MR = held ? held.MR : Math.max(44, sideW("right") + 40);
    const S0 = Math.max(1, (width - ML - MR) / W);
    const MT = held ? held.MT : 30 + ROW * (labelRows(edgeConns, "top", W, H, S0) - 1), MB = held ? held.MB : 34 + (edgeConns.some((c) => c.edge === "bottom") ? ROW * labelRows(edgeConns, "bottom", W, H, S0) : 0);
    const S = this.S = held ? held.S : this.fixedS || Math.max(1, Math.min((width - ML - MR) / W, (maxHeight - MT - MB) / H));
    this.ox = ML; this.oy = MT;
    this.frame = { ML, MR, MT, MB, S };
    const vw = W * S + ML + MR, vh = H * S + MT + MB;
    const X = (x) => this.ox + x * S, Y = (y) => this.oy + y * S;
    const svg = this.svg = el("svg", { viewBox: `0 0 ${vw} ${vh}`, width: vw, height: vh, class: "fp-svg" });
    if (this.fixedS && this.renderK) {                // sizing the board: the drawing keeps its scale and its place
      Object.assign(svg.style, { width: vw * this.renderK + "px", maxWidth: "none", height: vh * this.renderK + "px", margin: "0",
        position: "absolute", left: this.renderAt[0] + (this.renderAt[2] - ML) * this.renderK + "px", top: this.renderAt[1] + (this.renderAt[3] - MT) * this.renderK + "px" });
    }
    // the grid, every 5 mm
    const grid = el("g", { class: "fp-grid" });
    for (let x = 5; x < W; x += 5) grid.appendChild(el("line", { x1: X(x), y1: Y(0), x2: X(x), y2: Y(H), class: x % 10 ? "" : "m" }));
    for (let y = 5; y < H; y += 5) grid.appendChild(el("line", { x1: X(0), y1: Y(y), x2: X(W), y2: Y(y), class: y % 10 ? "" : "m" }));
    // the largest board the requirements allow, when they set one (in the board's own orientation)
    const mx = this.opts.maxSize;
    if (mx && mx.length === 2) {
      const [a, b] = (W >= H) === (mx[0] >= mx[1]) ? mx : [mx[1], mx[0]];
      svg.appendChild(el("rect", { x: X(0), y: Y(0), width: a * S, height: b * S, class: "fp-max" + (W > a + 0.01 || H > b + 0.01 ? " over" : "") }));
      svg.appendChild(el("text", { x: X(a) - 4, y: Y(b) - 5, class: "fp-maxl" }, `largest allowed ${fmt(a)} × ${fmt(b)}`));
    }
    const r = Math.min(fp.board.radius || 0, W / 2, H / 2) * S;
    const boardRect = el("rect", { x: X(0), y: Y(0), width: W * S, height: H * S, rx: r, class: "fp-board" });
    boardRect.addEventListener("pointerdown", (e) => { if (e.button === 0 && !this.drag) this.select(null); });
    svg.appendChild(boardRect);
    svg.appendChild(grid);
    // dimensions
    const dy = Y(H) + MB - 12, hx = X(W) + MR - 12;      // past any connector's name on that side
    const wt = nameW(`${fmt(W)} mm`) / 2 + 6, ht = nameW(`${fmt(H)} mm`) / 2 + 6;
    const dim = (d) => svg.appendChild(el("path", { d, class: "fp-dl" }));
    if (W * S > wt * 2 + 16) dim(`M${X(0)} ${dy - 5}v10M${X(0)} ${dy}H${X(W / 2) - wt}M${X(W / 2) + wt} ${dy}H${X(W)}M${X(W)} ${dy - 5}v10`);
    if (H * S > ht * 2 + 16) dim(`M${hx - 5} ${Y(0)}h10M${hx} ${Y(0)}V${Y(H / 2) - ht}M${hx} ${Y(H / 2) + ht}V${Y(H)}M${hx - 5} ${Y(H)}h10`);
    svg.appendChild(el("text", { x: X(W / 2), y: dy + 4, class: "fp-dim" }, `${fmt(W)} mm`));
    svg.appendChild(el("text", { x: hx, y: Y(H / 2) + 4, class: "fp-dim v", transform: `rotate(90 ${hx} ${Y(H / 2)})` }, `${fmt(H)} mm`));
    // keep-outs first (areas), then blocks largest first so a small one is never buried, connectors, holes on top
    for (const k of fp.keepouts || []) svg.appendChild(this.keepout(k));
    const rects = [];
    const area = (it) => it.w * it.h;
    const blocks = (fp.items || []).filter((it) => !it.edge).sort((a, b) => area(b) - area(a));
    const conns = (fp.items || []).filter((it) => it.edge);
    for (const it of blocks) rects.push([it, blockRect(it)]);
    for (const it of conns) rects.push([it, connectorRect(it, W, H)]);
    const bad = new Set();
    for (let i = 0; i < rects.length; i++) {
      const [ia, ra] = rects[i];
      if (ra[0] < -0.01 || ra[1] < -0.01 || ra[0] + ra[2] > W + 0.01 || ra[1] + ra[3] > H + 0.01) bad.add(ia.id);
      for (let j = i + 1; j < rects.length; j++) {
        if (sideOf(ia) !== sideOf(rects[j][0])) continue;          // one on top, one on the bottom: no clash
        if (overlaps(ra, rects[j][1])) { bad.add(ia.id); bad.add(rects[j][0].id); }
      }
    }
    this.bad = bad;
    if (this.showLinks && this.links.length) svg.appendChild(this.linkLines(W, H));
    for (const [it, rc] of rects) svg.appendChild(this.item(it, rc, bad.has(it.id)));
    if (this.guides) for (const [v, x] of this.guides) svg.appendChild(v ? el("line", { x1: X(x), y1: Y(0) - 8, x2: X(x), y2: Y(H) + 8, class: "fp-guide" })
      : el("line", { x1: X(0) - 8, y1: Y(x), x2: X(W) + 8, y2: Y(x), class: "fp-guide" }));
    svg.appendChild(this.connLabels(conns, W, H));
    svg.appendChild(this.smallNames(rects));
    for (const ho of fp.holes || []) svg.appendChild(this.hole(ho));
    if (this.proposal) svg.appendChild(this.ghosts(W, H));
    // the corner handle: drag to size the board
    if (this.opts.editable) {
      const hd = el("rect", { x: X(W) - 5, y: Y(H) - 5, width: 10, height: 10, rx: 2, class: "fp-corner" });
      hd.appendChild(el("title", {}, "Drag to size the board"));
      this.dragBy(hd, { kind: "board" });
      svg.appendChild(hd);
    }
    const old = this.el.querySelector("svg.fp-svg");
    if (old) old.replaceWith(svg); else this.el.insertBefore(svg, this.tip);
    this.el.classList.toggle("editable", !!this.opts.editable);
    const said = (fp.solved && fp.solved.lines) || [];
    this.caption.textContent = said.length ? "Solved: " + said.join(" · ") : "";
    this.caption.style.display = said.length ? "" : "none";
    this.renderBar();
    this.renderSides();
    if (this.panel && !this.drag) this.renderPanel();
  }

  // ------------------------------------------------------------------ the side panel: the board, or what is picked
  renderPanel() {
    const act = document.activeElement;
    if (this.panel.contains(act) && act.tagName === "INPUT") { this.panelLater = true; return; }      // not under someone's typing
    const box = this.panel, f = this.selId ? this.find(this.selId) : null, fp = this.fp, ed = this.opts.editable;
    box.replaceChildren();
    const num = (label, value, on, attrs = {}) => {
      const i = h("input", { type: "number", step: "0.5", value: fmt(value), disabled: !ed || undefined, "aria-label": label, ...attrs,
        onkeydown: (e) => { e.stopPropagation(); if (e.key === "Enter") i.blur(); } });
      i.addEventListener("change", () => { const v = parseFloat(i.value); if (isFinite(v)) on(v); });
      i.addEventListener("blur", () => { if (this.panelLater) { this.panelLater = false; setTimeout(() => this.renderPanel(), 0); } });
      return h("label.fp-n", h("span", label), i, h("em", "mm"));
    };
    const sect = (title, ...kids) => h("section.fp-s", title ? h("h4", title) : null, ...kids);
    if (!f) {
      const b = fp.board;
      const size = (k, v) => { const w = k === "w" ? v : b.w, hh = k === "h" ? v : b.h; this.sizeBoard(clamp(w, 5, 500), clamp(hh, 5, 500)); };
      box.append(sect("Board", h("div.fp-row", num("Width", b.w, (v) => size("w", v)), num("Height", b.h, (v) => size("h", v))),
        h("div.fp-row", num("Corners", b.radius || 0, (v) => this.patch({ board: { w: b.w, h: b.h, radius: Math.max(0, v) } }), { min: 0 }), h("span.fp-n.none"))));
      if (ed) box.append(sect("Add", h("div.fp-add", [["connector", "Connector", "plug"], ["block", "Block", "microchip"], ["hole", "Hole", "circle"], ["keepout", "Keep-out", "circle-minus"]]
        .map(([k, t, ic]) => h("button.fp-addb", { onclick: () => this.add(k) }, icon(ic, 14), h("span", t))))));
      const row = (kind, it, name, note) => h("button.fp-li" + (this.bad.has(it.id) ? ".bad" : ""), { onclick: () => { this.select(it.id); this.el.focus({ preventScroll: true }); } },
        h("i." + kind), h("span.ellipsis", name), it.locked ? icon("lock", 11) : null, h("em", note));
      const conns = (fp.items || []).filter((i) => i.edge), blks = (fp.items || []).filter((i) => !i.edge);
      if (conns.length) box.append(sect("Connectors", conns.map((i) => row("conn", i, connName(i), i.edge))));
      if (blks.length) box.append(sect("Blocks", blks.map((i) => row(i.kind || "other", i, i.label || i.id, `${fmt(i.w)} × ${fmt(i.h)}`))));
      const rest = [...(fp.holes || []).map((i) => ["hole", i, i.ref || i.id, `${fmt(i.d)} mm`]), ...(fp.keepouts || []).map((i) => ["ko", i, i.label || "Keep-out", `${fmt(i.w)} × ${fmt(i.h)}`])];
      if (rest.length) box.append(sect("Holes and keep-outs", rest.map((a) => row(...a))));
      return;
    }
    const it = f.it, W = fp.board.w, H = fp.board.h;
    const name = h("input.fp-name", { value: it.label || it.ref || it.id, disabled: !ed || f.kind === "hole" || undefined, "aria-label": "Name",
      onkeydown: (e) => { e.stopPropagation(); if (e.key === "Enter") name.blur(); }, onchange: () => this.patch({ id: it.id, label: name.value.trim() }) });
    box.append(h("div.fp-ph", h("button.tbtn", { "data-tip": "Back to the board (Esc)", onclick: () => this.select(null) }, icon("arrow-left", 14)),
      f.kind === "hole" ? h("b", it.ref || "Hole") : name, it.ref && f.kind !== "hole" ? h("span.fp-ref", it.ref) : null));
    if (this.bad.has(it.id)) box.append(h("div.fp-warn", icon("triangle-alert", 13), "Overlaps something, or runs off the board"));
    if (f.kind === "hole") box.append(sect("Size", h("div.fp-row", num("Diameter", it.d, (v) => this.patch({ id: it.id, d: v }), { min: 1, max: 10 }), h("span.fp-n.none"))));
    else box.append(sect("Size", h("div.fp-row", num("Width", it.w, (v) => this.patch({ id: it.id, w: v, h: it.h }), { min: 0.5 }), num(f.kind === "conn" ? "Depth" : "Height", it.h, (v) => this.patch({ id: it.id, w: it.w, h: v }), { min: 0.5 }))));
    if (f.kind === "conn") {
      const span = it.edge === "left" || it.edge === "right" ? H : W;
      box.append(sect("Position", h("div.seg.fp-seg", ["left", "top", "right", "bottom"].map((e) => h("button" + (it.edge === e ? ".on" : ""), { disabled: !ed || undefined, onclick: () => {
        const sp = e === "left" || e === "right" ? H : W; this.patch({ id: it.id, edge: e, at: clamp(it.at / span * sp, 0, sp) }); } }, e[0].toUpperCase() + e.slice(1)))),
        h("div.fp-row", num("Along", it.at ?? span / 2, (v) => this.patch({ id: it.id, edge: it.edge, at: clamp(v, 0, span) })), h("span.fp-n.none"))));
    } else box.append(sect("Position", h("div.fp-row", num("X", it.x, (v) => this.patch({ id: it.id, x: clamp(v, 0, W), y: it.y })), num("Y", it.y, (v) => this.patch({ id: it.id, x: it.x, y: clamp(v, 0, H) })))));
    if (f.kind === "conn" || f.kind === "blk") box.append(sect("Side", h("div.seg.fp-seg", ["top", "bottom"].map((v) => h("button" + (sideOf(it) === v ? ".on" : ""), { disabled: !ed || undefined, onclick: () => { if (sideOf(it) !== v) this.flip(); } }, v === "top" ? "Top" : "Bottom")))));
    const pins = this.opts.pinsOf && f.kind === "conn" ? this.opts.pinsOf(it) : null;
    if (pins && pins.length) box.append(sect("Pins", h("div.fp-pins", pins.map((p, i) => h("div", h("em", String(p.n ?? i + 1)), h("span", p.signal || String(p)))))));
    if (it.note) box.append(h("p.fp-notes", it.note));
    if (ed) box.append(h("div.fp-acts",
      f.kind !== "hole" ? h("button.btn.sm", { onclick: () => this.rotate(), "data-tip": "Turn (R)" }, icon("rotate-cw", 13), "Turn") : null,
      h("button.btn.sm" + (it.locked ? ".on" : ""), { onclick: () => this.toggleLock(), "data-tip": it.locked ? "Claude may move it again (L)" : "Claude keeps it here (L)" }, icon(it.locked ? "lock" : "lock-open", 13), it.locked ? "Locked" : "Lock"),
      h("div.grow"), h("button.btn.sm.ghost.danger", { onclick: () => this.remove(), "data-tip": "Remove it (Delete)" }, icon("trash-2", 13))));
  }

  sizeBoard(w, hh) {
    const b = this.fp.board;
    const holes = (this.fp.holes || []).map((o) => ({ id: o.id, x: clamp(o.x > b.w / 2 ? w - (b.w - o.x) : o.x, o.d / 2, w - o.d / 2), y: clamp(o.y > b.h / 2 ? hh - (b.h - o.y) : o.y, o.d / 2, hh - o.d / 2) }));
    return this.patch({ board: { w, h: hh }, holes });
  }

  // one change, saved; the plan as it was before is kept for Undo
  async patch(body) {
    if (!this.opts.pid) return;
    const was = JSON.stringify(this.fp);
    try {
      const r = await api(`/api/projects/${enc(this.opts.pid)}/canvas/floorplan`, { method: "PATCH", body });
      this.kept(was);
      if (r.floorplan) this.set(r.floorplan);
      return r.floorplan;
    } catch (e) { toast(e.message, "error"); this.draw(); }
  }

  kept(was) { this.undone.push(was); if (this.undone.length > 40) this.undone.shift(); this.redo = []; }

  async step(from, to) {
    const was = from.pop();
    if (!was) return;
    to.push(JSON.stringify(this.fp));
    try { const r = await api(`/api/projects/${enc(this.opts.pid)}/canvas/floorplan/solve`, { body: { restore: JSON.parse(was) } }); this.set(r.floorplan); }
    catch (e) { toast(e.message, "error"); }
  }
  undo() { return this.step(this.undone, this.redo); }
  again() { return this.step(this.redo, this.undone); }

  async add(kind) {
    const ids = new Set([...(this.fp.items || []), ...(this.fp.holes || []), ...(this.fp.keepouts || [])].map((o) => o.id));
    const fp = await this.patch({ add: { kind } });
    const made = fp && [...(fp.items || []), ...(fp.holes || []), ...(fp.keepouts || [])].find((o) => !ids.has(o.id));
    if (made) { this.select(made.id); this.el.focus({ preventScroll: true }); }
  }

  async remove() {
    const id = this.selId;
    if (!id) return;
    this.selId = null;
    await this.patch({ remove: id });
    toast("Removed", "ok", 5000, { label: "Undo", run: () => this.undo() });
  }

  // lines between things that are joined, by the block diagram: short lines mean short tracks
  linkLines(W, H) {
    const g = el("g", { class: "fp-links" }), S = this.S;
    const mid = (id) => {
      const f = this.find(id);
      if (!f || f.kind === "hole" || f.kind === "ko") return null;
      const r = f.kind === "conn" ? connectorRect(f.it, W, H) : blockRect(f.it);
      return [r[0] + r[2] / 2, r[1] + r[3] / 2];
    };
    for (const [a, b, kind] of this.links) {
      const p = mid(a), q = mid(b);
      if (p && q) g.appendChild(el("line", { x1: this.ox + p[0] * S, y1: this.oy + p[1] * S, x2: this.ox + q[0] * S, y2: this.oy + q[1] * S,
        class: (kind || "") + (this.selId && (a === this.selId || b === this.selId) ? " on" : "") }));
    }
    return g;
  }

  // Top / Bottom / Both: which side of the board is shown (what is on the other side drawn faint)
  renderSides() {
    const nb = (this.fp.items || []).filter((it) => sideOf(it) === "bottom").length;
    this.sides.replaceChildren();
    if (!this.opts.editable && !nb) { this.sides.style.display = "none"; return; }
    this.sides.style.display = "";
    for (const [v, t, tip] of [["top", "Top", "The top side (the bottom side faint)"], ["bottom", "Bottom", "The bottom side, seen through the board from the top"],
      ["both", "Both", "Both sides: the bottom dashed"]]) {
      this.sides.appendChild(h("button.fp-side" + (this.view === v ? ".on" : ""), { "data-tip": tip, onclick: () => { this.view = v; this.draw(); } },
        t + (v === "bottom" && nb ? ` ${nb}` : "")));
    }
  }

  // the suggested layout: each move's outline where it would go, an arrow from where it is, its number
  ghosts(W, H) {
    const S = this.S, X = (x) => this.ox + x * S, Y = (y) => this.oy + y * S;
    const g = el("g", { class: "fp-ghosts" });
    this.proposal.moves.forEach((m, i) => {
      const f = this.find(m.id);
      if (!f) return;
      const it = f.it, on = this.take.has(m.id);
      const cur = f.kind === "conn" ? connectorRect(it, W, H) : f.kind === "hole" ? [it.x - it.d / 2, it.y - it.d / 2, it.d, it.d] : blockRect(it);
      const nxt = { ...it, ...m };
      const to = f.kind === "conn" ? connectorRect(nxt, W, H) : f.kind === "hole" ? [nxt.x - it.d / 2, nxt.y - it.d / 2, it.d, it.d] : blockRect(nxt);
      const c0 = [cur[0] + cur[2] / 2, cur[1] + cur[3] / 2], c1 = [to[0] + to[2] / 2, to[1] + to[3] / 2];
      if (Math.hypot(c1[0] - c0[0], c1[1] - c0[1]) > 0.3) g.appendChild(el("line", { x1: X(c0[0]), y1: Y(c0[1]), x2: X(c1[0]), y2: Y(c1[1]), class: "fp-garrow" + (on ? " on" : "") }));
      const shape = f.kind === "hole" ? el("circle", { cx: X(c1[0]), cy: Y(c1[1]), r: it.d / 2 * S, class: "fp-ghost" + (on ? " on" : "") })
        : el("rect", { x: X(to[0]), y: Y(to[1]), width: to[2] * S, height: to[3] * S, rx: 3, class: "fp-ghost" + (on ? " on" : "") });
      shape.appendChild(el("title", {}, `${it.ref || it.label || it.id}: ${m.why || "suggested"}${on ? "" : " (left out)"}`));
      if (this.opts.editable) shape.addEventListener("click", (e) => { e.stopPropagation(); this.toggleTake(m.id); });
      g.appendChild(shape);
      const n = el("text", { x: X(c1[0]), y: Y(c1[1]) + 4, class: "fp-gnum" + (on ? " on" : "") }, String(i + 1));
      if (this.opts.editable) n.addEventListener("click", (e) => { e.stopPropagation(); this.toggleTake(m.id); });
      g.appendChild(n);
    });
    return g;
  }

  toggleTake(id) {
    if (this.take.has(id)) this.take.delete(id); else this.take.add(id);
    this.draw();
    if (this.onTake) this.onTake(this.take);
  }

  // the name and state each item carries in its tooltip
  lockMark(it, x, y) {
    if (!it.locked) return null;
    const g = el("g", { class: "fp-lock", transform: `translate(${x - 11} ${y + 2})` },
      el("rect", { width: 9, height: 7, x: 0, y: 4, rx: 1.5 }), el("path", { d: "M2 4V2.6a2.5 2.5 0 0 1 5 0V4", fill: "none" }));
    return g;
  }

  item(it, [x, y, w, hh], bad) {
    const S = this.S, X = (v) => this.ox + v * S, Y = (v) => this.oy + v * S;
    const off = this.view !== "both" && sideOf(it) !== this.view;
    const cls = "fp-item " + (it.edge ? "conn" : "blk " + (it.kind || "other")) + (bad ? " bad" : "") + (it.moved ? " moved" : "") +
      (it.id === this.selId ? " sel" : "") + (it.locked ? " locked" : "") + (sideOf(it) === "bottom" ? " bottom" : "") + (off ? " off" : "");
    const g = el("g", { class: cls, "data-id": it.id });
    g.appendChild(el("rect", { x: X(x), y: Y(y), width: w * S, height: hh * S, rx: it.edge ? 1.5 : 4 }));
    const name = it.edge ? [it.ref, it.label].filter(Boolean).join(" ") : it.label || it.id;
    if (it.edge) {
      // the opening: a heavier stroke on the board edge it faces
      const W = this.fp.board.w, H = this.fp.board.h;
      const seg = it.edge === "left" ? [0, y, 0, y + hh] : it.edge === "right" ? [W, y, W, y + hh] : it.edge === "top" ? [x, 0, x + w, 0] : [x, H, x + w, H];
      g.appendChild(el("line", { x1: X(seg[0]), y1: Y(seg[1]), x2: X(seg[2]), y2: Y(seg[3]), class: "fp-mouth" }));
      g.appendChild(this.pins(it, [x, y, w, hh]));
    } else {
      const fits = this.named(it, w, hh);
      if (fits) {                                     // the name wrapped onto as many lines as the block has room for
        const lines = wrap(name, Math.max(3, Math.floor((w * S - 6) / 6.6)), Math.max(1, Math.floor((hh * S - 6) / 13)));
        const noteRoom = it.note && hh * S > 34 + 13 * (lines.length - 1);
        const top = Y(y + hh / 2) + 4 - (lines.length - 1) * 6.5 - (noteRoom ? 6 : 0);
        lines.forEach((ln, i) => g.appendChild(el("text", { x: X(x + w / 2), y: top + i * 13, class: "fp-bl" }, ln)));
        if (noteRoom) g.appendChild(el("text", { x: X(x + w / 2), y: top + lines.length * 13, class: "fp-bn" }, it.note.slice(0, Math.max(4, Math.floor(w * S / 5.6)))));
      }
    }
    const lk = this.lockMark(it, X(x + w), Y(y));
    if (lk) g.appendChild(lk);
    g.appendChild(el("title", {}, `${name}${it.note ? " — " + it.note : ""}\n${fmt(it.w)} × ${fmt(it.h)} mm${it.rot ? `, turned ${it.rot}°` : ""}` +
      `${sideOf(it) === "bottom" ? "\nOn the bottom side" : ""}` +
      `${it.locked ? "\nLocked: Claude keeps it here" : it.moved ? "\nPlaced by you" : ""}${bad ? "\nOverlaps something or runs off the board" : ""}`));
    if (this.opts.editable && !off) this.dragBy(g, { kind: it.edge ? "conn" : "blk", it });
    return g;
  }

  // whether a block has the room for its name inside, whole
  named(it, w, hh) {
    const longest = Math.max(...String(it.label || it.id).split(/\s+/).map((t) => t.length));
    return w * this.S > 34 && hh * this.S > 16 && longest * 6.6 <= w * this.S + 4;
  }

  // a connector's pads along its inner side: as many as it has pins, where the pinout is known
  pins(it, [x, y, w, hh]) {
    const S = this.S, side = it.edge === "left" || it.edge === "right", len = side ? hh : w, dep = side ? w : hh;
    const known = this.opts.pinsOf && this.opts.pinsOf(it), g = el("g", { class: "fp-pins-m" });
    let n = known && known.length ? known.length : Math.round(len / 2.54);
    const rows = n > 8 && n % 2 === 0 && dep > 3.5 ? 2 : 1;
    n = Math.max(1, Math.min(Math.ceil(n / rows), Math.floor(len * S / 5)));
    const p = Math.min(len * 0.86 / n, 2.54), sz = Math.max(1.6, Math.min(p * 0.5, 1) * S);
    for (let r = 0; r < rows; r++) for (let i = 0; i < n; i++) {
      const a = len / 2 + (i - (n - 1) / 2) * p, d = dep - Math.min(1.1, dep * 0.25) - r * Math.min(2.54, dep * 0.35);
      const [cx, cy] = it.edge === "left" ? [x + d, y + a] : it.edge === "right" ? [x + w - d, y + a] : it.edge === "top" ? [x + a, y + d] : [x + a, y + hh - d];
      g.appendChild(el("rect", { x: this.ox + cx * S - sz / 2, y: this.oy + cy * S - sz / 2, width: sz, height: sz, rx: sz * 0.2 }));
    }
    return g;
  }

  // a block too small to hold its name: the name beside it, on the first side that is clear
  smallNames(rects) {
    const S = this.S, g = el("g", { class: "fp-small" }), taken = rects.map(([, r]) => r);
    for (const ho of this.fp.holes || []) taken.push([ho.x - ho.d / 2 - 1, ho.y - ho.d / 2 - 1, ho.d + 2, ho.d + 2]);
    for (const [it, [x, y, w, hh]] of rects) {
      if (it.edge || this.named(it, w, hh)) continue;
      const t = it.label || it.id, tw = nameW(t) / S, th = 13 / S, cx = x + w / 2, cy = y + hh / 2;
      const spots = [[cx - tw / 2, y + hh + 2 / S], [cx - tw / 2, y - th - 2 / S], [x + w + 3 / S, cy - th / 2], [x - tw - 3 / S, cy - th / 2]];
      const at = spots.find(([a, b]) => a >= 0 && b >= 0 && a + tw <= this.fp.board.w && b + th <= this.fp.board.h && !taken.some((r) => overlaps([a, b, tw, th], r)));
      if (!at) {
        if (w * S > 34 && hh * S > 16) g.appendChild(el("text", { x: this.ox + cx * S, y: this.oy + cy * S + 4, class: "fp-bl" }, wrap(t, Math.max(3, Math.floor((w * S - 6) / 6.6)), 1)[0]));
        continue;
      }
      taken.push([at[0], at[1], tw, th]);
      g.appendChild(el("text", { x: this.ox + (at[0] + tw / 2) * S, y: this.oy + at[1] * S + 10.5, class: "fp-bl" }, t));
    }
    return g;
  }

  // The connectors' names outside the board, per edge: in rows (top and bottom) or stacked (the sides) so no two
  // overprint; a name moved off its connector gets a leader line back to it.
  connLabels(conns, W, H) {
    const S = this.S, X = (v) => this.ox + v * S, Y = (v) => this.oy + v * S;
    const g = el("g", { class: "fp-cls" });
    const textW = nameW, name = connName;
    for (const edge of ["top", "bottom", "left", "right"]) {
      const cs = conns.filter((it) => it.edge === edge).map((it) => { const r = connectorRect(it, W, H); return { it, r, t: name(it) }; });
      if (!cs.length) continue;
      if (edge === "top" || edge === "bottom") {
        cs.sort((a, b) => a.r[0] - b.r[0]);
        const rows = [];                                   // the right end of the last name in each row
        for (const c of cs) {
          const cx = X(c.r[0] + c.r[2] / 2), w = textW(c.t);
          let row = rows.findIndex((end) => cx - w / 2 > end + 6);
          if (row < 0) { row = rows.length; rows.push(-1e9); }
          rows[row] = cx + w / 2;
          const y = edge === "top" ? Y(0) - 8 - row * ROW : Y(H) + 15 + row * ROW;
          if (row) g.appendChild(el("line", { x1: cx, y1: edge === "top" ? Y(0) : Y(H), x2: cx, y2: edge === "top" ? y + 3 : y - 10, class: "fp-lead" }));
          g.appendChild(el("text", { x: cx, y, class: "fp-cl", "text-anchor": "middle" }, c.t));
        }
      } else {
        cs.sort((a, b) => a.r[1] - b.r[1]);
        let last = -1e9;
        for (const c of cs) {
          const want = Y(c.r[1] + c.r[3] / 2) + 4, y = Math.max(want, last + ROW);
          last = y;
          const x = edge === "left" ? X(0) - 8 : X(W) + 8;
          if (y - want > 2) g.appendChild(el("line", { x1: edge === "left" ? X(0) : X(W), y1: want - 4, x2: x, y2: y - 4, class: "fp-lead" }));
          g.appendChild(el("text", { x, y, class: "fp-cl", "text-anchor": edge === "left" ? "end" : "start" }, c.t));
        }
      }
    }
    return g;
  }

  keepout(k) {
    const S = this.S, X = (v) => this.ox + v * S, Y = (v) => this.oy + v * S;
    const [x, y, w, hh] = blockRect(k);
    const g = el("g", { class: "fp-ko" + (k.id === this.selId ? " sel" : "") + (k.locked ? " locked" : ""), "data-id": k.id },
      el("rect", { x: X(x), y: Y(y), width: w * S, height: hh * S }));
    if (k.label && w * S > 40) g.appendChild(el("text", { x: X(x + w / 2), y: Y(y + hh / 2) + 4 }, k.label));
    const lk = this.lockMark(k, X(x + w), Y(y));
    if (lk) g.appendChild(lk);
    g.appendChild(el("title", {}, `Keep-out${k.label ? ": " + k.label : ""}\n${fmt(w)} × ${fmt(hh)} mm${k.locked ? "\nLocked: Claude keeps it here" : ""}`));
    if (this.opts.editable) this.dragBy(g, { kind: "ko", it: k });
    return g;
  }

  hole(ho) {
    const S = this.S, X = (v) => this.ox + v * S, Y = (v) => this.oy + v * S;
    const g = el("g", { class: "fp-hole" + (ho.moved ? " moved" : "") + (ho.id === this.selId ? " sel" : "") + (ho.locked ? " locked" : ""), "data-id": ho.id },
      el("circle", { cx: X(ho.x), cy: Y(ho.y), r: (ho.d / 2 + 1) * S, class: "ring" }),
      el("circle", { cx: X(ho.x), cy: Y(ho.y), r: (ho.d / 2) * S }));
    const lk = this.lockMark(ho, X(ho.x + ho.d / 2 + 1) + 4, Y(ho.y - ho.d / 2 - 1) - 4);
    if (lk) g.appendChild(lk);
    g.appendChild(el("title", {}, `${ho.ref || "Hole"}: ${fmt(ho.d)} mm at ${fmt(ho.x)}, ${fmt(ho.y)}${ho.locked ? "\nLocked: Claude keeps it here" : ""}`));
    if (this.opts.editable) this.dragBy(g, { kind: "hole", it: ho });
    return g;
  }

  // ------------------------------------------------------------------ selection: turn, lock, nudge
  select(id) {
    if (this.selId === id) return;
    this.selId = id;
    this.draw();
  }

  // the bar over the selected item: turn it, lock it
  renderBar() {
    const bar = this.bar, f = this.selId && this.opts.editable && !this.panel ? this.find(this.selId) : null;      // the side panel has the same
    bar.replaceChildren();
    if (!f) { bar.style.display = "none"; return; }
    const it = f.it;
    if (f.kind !== "hole") bar.appendChild(h("button.fp-bb", { "data-tip": f.kind === "conn" ? "Turn: along the edge or across it (R). Drag it to another edge" : "Turn a quarter (R)", onclick: () => this.rotate() }, icon("rotate-cw", 14)));
    if (f.kind === "blk" || f.kind === "conn") bar.appendChild(h("button.fp-bb" + (sideOf(it) === "bottom" ? ".on" : ""),
      { "data-tip": sideOf(it) === "bottom" ? "On the bottom side: put it on top (F)" : "Put it on the bottom side (F)", onclick: () => this.flip() },
      icon("flip-horizontal-2", 14)));
    bar.appendChild(h("button.fp-bb" + (it.locked ? ".on" : ""), { "data-tip": it.locked ? "Unlock (L)" : "Lock: Claude keeps it here (L)", onclick: () => this.toggleLock() },
      icon(it.locked ? "lock" : "lock-open", 14)));
    bar.style.display = "";
    const node = this.svg.querySelector(`[data-id="${CSS.escape(it.id)}"]`);
    if (!node) { bar.style.display = "none"; return; }
    requestAnimationFrame(() => {                     // above the item, inside the drawing
      if (!node.isConnected) return;
      const nr = node.getBoundingClientRect(), er = this.el.getBoundingClientRect();
      bar.style.left = Math.max(0, nr.left - er.left + nr.width / 2 - bar.offsetWidth / 2) + "px";
      bar.style.top = Math.max(0, nr.top - er.top - bar.offsetHeight - 6) + "px";
    });
  }

  key(e) {
    if (!this.opts.editable) return;
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") { e.preventDefault(); e.stopPropagation(); e.shiftKey ? this.again() : this.undo(); return; }
    if (!this.selId || e.metaKey || e.ctrlKey || e.altKey) return;
    const f = this.find(this.selId);
    if (!f) return;
    const k = e.key;
    if (k === "r" || k === "R") this.rotate();
    else if (k === "f" || k === "F") this.flip();
    else if (k === "l" || k === "L") this.toggleLock();
    else if (k === "Escape") this.select(null);
    else if (k === "Delete" || k === "Backspace") this.remove();
    else if (k.startsWith("Arrow")) {
      const step = e.shiftKey ? 5 : 0.5;
      const dx = k === "ArrowLeft" ? -step : k === "ArrowRight" ? step : 0, dy = k === "ArrowUp" ? -step : k === "ArrowDown" ? step : 0;
      this.nudge(f, dx, dy);
    } else return;
    e.preventDefault(); e.stopPropagation();
  }

  rotate() {
    const f = this.find(this.selId);
    if (!f || f.kind === "hole") return;
    const it = f.it, W = this.fp.board.w, H = this.fp.board.h;
    const start = { ...it };
    if (f.kind === "conn") {                          // a connector turns in place: along its edge, or across it
      const span = it.edge === "left" || it.edge === "right" ? H : W;
      it.rot = turned(it) ? 0 : 90;
      const a = alongOf(it);
      it.at = clamp(it.at ?? span / 2, Math.min(a / 2, span / 2), Math.max(span - a / 2, span / 2));
      this.save({ id: it.id, rot: it.rot }, it, start);
    } else {
      it.rot = ((it.rot || 0) + 90) % 360;
      this.save({ id: it.id, x: it.x, y: it.y, rot: it.rot }, it, start);
    }
    it.moved = true;
    this.draw();
  }

  // onto the other side of the board (a block or a connector); the view follows it so it stays in sight
  flip() {
    const f = this.find(this.selId);
    if (!f || (f.kind !== "blk" && f.kind !== "conn")) return;
    const start = { ...f.it };
    f.it.side = sideOf(f.it) === "bottom" ? "top" : "bottom";
    f.it.moved = true;
    if (this.view !== "both") this.view = f.it.side;
    this.draw();
    this.save({ id: f.it.id, side: f.it.side }, f.it, start);
  }

  toggleLock() {
    const f = this.find(this.selId);
    if (!f) return;
    const start = { ...f.it };
    f.it.locked = !f.it.locked;
    this.draw();
    this.save({ id: f.it.id, locked: f.it.locked }, f.it, start);
  }

  nudge(f, dx, dy) {
    const it = f.it, W = this.fp.board.w, H = this.fp.board.h;
    const start = this.nudgeStart && this.nudgeStart.id === it.id ? this.nudgeStart.v : { ...it };
    this.nudgeStart = { id: it.id, v: start };
    if (f.kind === "conn") {
      const along = it.edge === "left" || it.edge === "right" ? dy : dx, span = it.edge === "left" || it.edge === "right" ? H : W;
      it.at = clamp(snap((it.at ?? span / 2) + along), Math.min(alongOf(it) / 2, span / 2), Math.max(span - alongOf(it) / 2, span / 2));
    } else {
      const m = f.kind === "hole" ? it.d / 2 : 0;
      it.x = clamp(snap(it.x + dx), m, W - m); it.y = clamp(snap(it.y + dy), m, H - m);
    }
    it.moved = true;
    this.draw();
    clearTimeout(this.nudgeT);                         // one save when the keys stop
    this.nudgeT = setTimeout(() => {
      this.nudgeStart = null;
      this.save(f.kind === "conn" ? { id: it.id, edge: it.edge, at: it.at } : { id: it.id, x: it.x, y: it.y, ...(it.rot != null && f.kind !== "hole" ? { rot: it.rot } : {}) }, it, start);
    }, 350);
  }

  async save(body, it, start) {
    if (!this.opts.pid) return;
    if (it && start) this.kept(this.before(it, start));
    try {
      const r = await api(`/api/projects/${enc(this.opts.pid)}/canvas/floorplan`, { method: "PATCH", body });
      if (r.floorplan) this.set(r.floorplan);
    } catch (e) {
      toast(e.message, "error");
      if (it && start) { Object.assign(it, start); this.draw(); }
    }
  }

  // ------------------------------------------------------------------ dragging
  // The pointer is followed on the document for the whole drag (each step redraws the plan, replacing the node
  // that was grabbed); while the board's corner is dragged the scale holds still. A press without a move selects.
  dragBy(node, what) {
    node.addEventListener("pointerdown", (e) => {
      if (e.button !== 0 || this.drag) return;
      e.preventDefault(); e.stopPropagation();
      this.el.focus({ preventScroll: true });
      const d = this.drag = { what, p0: this.toMM(e), moved: false, start: what.it ? { ...what.it } : { ...this.fp.board } };
      if (what.kind === "board") {
        this.fixedS = this.S;
        const r = this.svg.getBoundingClientRect();
        this.renderK = r.width / this.svg.viewBox.baseVal.width;
        const er = this.el.getBoundingClientRect();
        this.renderAt = [r.left - er.left, r.top - er.top, this.ox, this.oy];      // the board's own corner stays put
        this.el.style.minHeight = er.height + "px";
      }
      this.el.classList.add("dragging");
      const move = (ev) => {
        const p = this.toMM(ev), dx = p[0] - d.p0[0], dy = p[1] - d.p0[1];
        if (!d.moved && Math.hypot(dx * this.S, dy * this.S) < 3) return;
        d.moved = true;
        d.free = ev.altKey;
        if (what.it) this.selId = what.it.id;
        this.preview(d, p, dx, dy);
      };
      const up = () => {
        document.removeEventListener("pointermove", move);
        document.removeEventListener("pointerup", up);
        document.removeEventListener("pointercancel", up);
        this.drag = null; this.fixedS = null; this.renderK = null; this.el.style.minHeight = "";
        this.el.classList.remove("dragging");
        this.tip.style.display = "none";
        if (d.moved) this.drop(d);
        else if (what.it) this.selId = what.it.id;   // a click: select it
        if (this.pendingFp) { const f = this.pendingFp; this.pendingFp = null; this.set(f); } else this.draw();
      };
      document.addEventListener("pointermove", move);
      document.addEventListener("pointerup", up);
      document.addEventListener("pointercancel", up);
    });
  }

  toMM(e) {
    const r = this.svg.getBoundingClientRect(), vb = this.svg.viewBox.baseVal;
    const sx = vb.width / (r.width || 1), sy = vb.height / (r.height || 1);
    return [((e.clientX - r.left) * sx - this.ox) / this.S, ((e.clientY - r.top) * sy - this.oy) / this.S];
  }

  // its middle or an edge in line with another thing's, or with the board's middle: it settles there, and a line shows
  // with what (hold Option to place it freely)
  align(it, kind, W, H, free) {
    this.guides = null;
    if (free) return;
    const near = 5 / this.S, out = [];
    const box = (o, k) => k === "hole" ? [o.x - o.d / 2, o.y - o.d / 2, o.d, o.d] : k === "conn" ? connectorRect(o, W, H) : blockRect(o);
    const others = [];
    for (const o of this.fp.items || []) if (o.id !== it.id) others.push(box(o, o.edge ? "conn" : "blk"));
    for (const o of this.fp.holes || []) if (o.id !== it.id) others.push(box(o, "hole"));
    for (const ax of [0, 1]) {
      const me = box(it, kind), at = [me[ax] + me[ax + 2] / 2, me[ax], me[ax] + me[ax + 2]];
      const lines = [[(ax ? H : W) / 2, 0]];
      for (const b of others) { const m = b[ax] + b[ax + 2] / 2; lines.push([m, 0], [b[ax], 1], [b[ax], 2], [b[ax] + b[ax + 2], 1], [b[ax] + b[ax + 2], 2]); }
      let best = null;
      for (const [v, i] of lines) { const d = v - at[i]; if (Math.abs(d) <= near && (!best || Math.abs(d) < Math.abs(best[0]) - 1e-6)) best = [d, v]; }
      if (best) { it[ax ? "y" : "x"] = Math.round((it[ax ? "y" : "x"] + best[0]) * 100) / 100; out.push([ax === 0, best[1]]); }
    }
    this.guides = out.length ? out : null;
  }

  // where the dragged thing would land, drawn as it goes
  preview(d, p, dx, dy) {
    const fp = this.fp, W = fp.board.w, H = fp.board.h, it = d.what.it;
    let label;
    if (d.what.kind === "board") {
      fp.board.w = clamp(snap(d.start.w + dx), 10, 500); fp.board.h = clamp(snap(d.start.h + dy), 10, 500);
      // holes keep their distance from their nearest corner (corner holes stay in the corners)
      d.holes = d.holes || (fp.holes || []).map((o) => ({ ...o }));
      for (const [o, was] of (fp.holes || []).map((o, i) => [o, d.holes[i]])) {
        o.x = clamp(was.x > d.start.w / 2 ? fp.board.w - (d.start.w - was.x) : was.x, o.d / 2, fp.board.w - o.d / 2);
        o.y = clamp(was.y > d.start.h / 2 ? fp.board.h - (d.start.h - was.y) : was.y, o.d / 2, fp.board.h - o.d / 2);
      }
      label = `${fmt(fp.board.w)} × ${fmt(fp.board.h)} mm`;
    } else if (d.what.kind === "conn") {
      const dist = { left: p[0], right: W - p[0], top: p[1], bottom: H - p[1] };      // the nearest edge, and how far along
      const edge = Object.entries(dist).sort((a, b) => a[1] - b[1])[0][0];
      const span = edge === "left" || edge === "right" ? H : W, along = edge === "left" || edge === "right" ? p[1] : p[0];
      it.edge = edge; it.at = clamp(snap(along), Math.min(alongOf(it) / 2, span / 2), Math.max(span - alongOf(it) / 2, span / 2));
      label = `${edge} edge · ${fmt(it.at)} mm`;
    } else {
      const m = d.what.kind === "hole" ? it.d / 2 : 0;
      it.x = clamp(snap(d.start.x + dx), m, W - m); it.y = clamp(snap(d.start.y + dy), m, H - m);
      this.align(it, d.what.kind, W, H, d.free);
      label = `x ${fmt(it.x)}  y ${fmt(it.y)} mm`;
    }
    this.draw();
    this.tip.textContent = label;
    this.tip.style.display = "";
    const r = this.svg.getBoundingClientRect(), vb = this.svg.viewBox.baseVal, er = this.el.getBoundingClientRect();
    this.tip.style.left = (r.left - er.left + (this.ox + p[0] * this.S) * r.width / vb.width + 12) + "px";
    this.tip.style.top = (r.top - er.top + (this.oy + p[1] * this.S) * r.height / vb.height - 28) + "px";
  }

  // the plan as it was before one thing changed
  before(it, start) {
    const was = JSON.parse(JSON.stringify(this.fp));
    for (const ls of ["items", "holes", "keepouts"]) for (const [i, o] of (was[ls] || []).entries()) if (o.id === it.id) was[ls][i] = { ...start };
    return JSON.stringify(was);
  }

  async drop(d) {
    this.guides = null;
    const it = d.what.it;
    if (this.opts.pid) this.kept(it ? this.before(it, d.start) : JSON.stringify({ ...this.fp, board: { ...this.fp.board, ...d.start }, holes: d.holes || this.fp.holes }));
    const body = d.what.kind === "board" ? { board: { w: this.fp.board.w, h: this.fp.board.h }, holes: (this.fp.holes || []).map((o) => ({ id: o.id, x: o.x, y: o.y })) }
      : d.what.kind === "conn" ? { id: it.id, edge: it.edge, at: it.at }
      : { id: it.id, x: it.x, y: it.y, ...(d.what.kind !== "hole" && it.rot != null ? { rot: it.rot } : {}) };
    if (it) it.moved = true;
    if (!this.opts.pid) return;
    try {
      const r = await api(`/api/projects/${enc(this.opts.pid)}/canvas/floorplan`, { method: "PATCH", body });
      if (r.floorplan) this.set(r.floorplan);
    } catch (e) {
      toast(e.message, "error");
      if (it) Object.assign(it, d.start); else Object.assign(this.fp.board, d.start);
      this.draw();
    }
  }
}
