// The live board: a canvas view of the .kicad_pcb that follows every change -- Claude's placement
// (animated), the router (net by net), the user's moves in KiCad, highlights, notes and findings --
// with a layers panel, find, a measuring tool and the review flags.
import { h, clear, api, toast, btn, promptDialog, confirmDialog, modal } from "./util.js";
import { icon } from "./icons.js";
import { FlagLayer, FlagTool, flagEditor } from "./review.js";
import { FloorplanView } from "./floorplan.js";
import { BoardEditor } from "./boardedit.js";
import { trackLength } from "./boardgeom.js";

const COL = {
  "F.Cu": [240, 88, 80], "B.Cu": [88, 134, 246], "In1.Cu": [214, 170, 48], "In2.Cu": [70, 180, 100], "In3.Cu": [180, 100, 210],
  "In4.Cu": [60, 180, 180], "In5.Cu": [222, 128, 64], "In6.Cu": [120, 196, 226], "In7.Cu": [226, 118, 166], "In8.Cu": [150, 200, 90], pad: [214, 183, 106], padB: [140, 126, 92], via: [186, 192, 206], silkF: [226, 229, 234],
  silkB: [186, 150, 222], edge: [226, 202, 104], sel: [91, 155, 248], hl: [255, 226, 110], kicad: [67, 194, 131],
};
const rgba = (c, a = 1) => `rgba(${c[0]},${c[1]},${c[2]},${a})`;
const ease = (t) => t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;

// A net's kind in words, for tooltips and the spotlight card.
export function netKindText(t, short = (n) => n) {
  if (!t) return "";
  const amps = t.current != null ? `, ${t.current} A` : "";
  const src = t.declared && t.declared.length ? "" : " (from its name and pins)";
  const ohm = t.impedance ? `, ${t.impedance} Ω` : "";
  if (t.kind === "ground") return "Ground";
  if (t.kind === "power") return (t.voltage != null ? `Supply, ${t.voltage} V` : "Supply, voltage unknown") + amps + src;
  if (t.kind === "pair") return `Differential pair${t.iface ? ` (${({ usb: "USB", hdmi: "HDMI", mipi: "MIPI", eth: "Ethernet", lvds: "LVDS", pcie: "PCIe", sata: "SATA", clk: "clock", hs: "high speed" })[t.iface] || t.iface})` : ""}${t.pair ? ` with ${short(t.pair)}` : ""}${ohm}`;
  if (t.kind === "clock") return "Clock" + (t.iface ? ` (${t.iface.toUpperCase()})` : "");
  if (t.kind === "fast") return "Fast interface line";
  if (t.kind === "rf") return "RF line" + ohm;
  if (t.kind === "analog") return "Analog line";
  if (t.kind === "unconnected") return "Not connected";
  return "Signal" + (t.iface ? ` (${t.iface.toUpperCase()})` : "") + amps;
}

export class BoardView {
  constructor(el, ws) {
    this.el = el; this.ws = ws; this.pid = ws.pid;
    this.data = null; this.scale = 10; this.ox = 0; this.oy = 0; this.side = "F";
    this.vis = { "F.Cu": true, "B.Cu": true, inner: true, zones: true, silk: true, labels: true, unrouted: true, findings: true,
                 fab: false, courtyard: false, notes: true, vias: true, flags: true, netnames: true, space: false };
    this.sel = new Set(); this.selNet = null; this.kicadSel = new Set();
    this.hl = null; this.anim = {}; this.override = {}; this.live = []; this.notes = []; this.findings = [];
    this.tool = "select"; this.measure = null;
    // the copper inspector: copper coloured by net, one layer at a time, a net in the spotlight
    this.panel = localStorage.getItem("tw.board.panel") || "layers"; this.solo = null; this.spot = null; this.showIslands = true; this.netQ = "";
    this.build();
    this.load(true);
  }

  build() {
    this.canvas = h("canvas");
    this.canvas.__view = this;                         // for debugging from the console
    this.colors = COL;
    this.ed = new BoardEditor(this);                   // editing the board in the app (boardedit.js)
    this.ctx = this.canvas.getContext("2d");
    this.tip = h("div.vtip", { style: { display: "none" } });
    this.coords = h("div.coords", "");
    this.layerBox = h("div.hudbox.col.lpanel");
    this.selBar = h("div.selbar", { style: { display: "none" } });
    this.flash = h("div.flash", { style: { display: "none" } });
    this.banner = h("div.vbanner", { style: { display: "none" } });
    this.progress = h("div.hudbox", { style: { display: "none", padding: "0 10px", height: "32px", fontSize: "var(--fs-xs)", gap: "8px" } });
    this.measureEl = h("div.measure", { style: { display: "none" } });
    this.sideBtn = h("button.tbtn.sidebtn", { onclick: () => this.setSide(), "data-tip": "Flip board", "data-kbd": "b" }, icon("layers", 14), h("span", "Top"));
    this.findIn = h("input", { placeholder: "Find a part or net", spellcheck: false });
    this.findRes = h("div.findres", { style: { display: "none" } });
    const find = h("div.findbox", icon("search", 13), this.findIn, this.findRes);
    this.wireFind();
    this.toolBtns = {
      select: h("button.tbtn.on", { onclick: () => this.setTool("select"), "data-tip": "Select and pan" }, icon("mouse-pointer-2", 15)),
      measure: h("button.tbtn.opt2", { onclick: () => this.setTool(this.tool === "measure" ? "select" : "measure"), "data-tip": "Measure", "data-kbd": "m" }, icon("ruler", 15)),
      flag: h("button.tbtn", { onclick: () => this.flags.toggle(), "data-tip": "Flag an issue", "data-kbd": "c" }, icon("flag", 15)),
    };
    const tools = h("div.hudbox", this.sideBtn, h("div.tsep"), find, h("div.tsep"), this.toolBtns.select, this.toolBtns.measure, this.toolBtns.flag, this.ed.btn, h("div.tsep"),
      h("button.tbtn.opt2", { "data-tip": "Zoom out", onclick: () => this.zoomAt(this.w / 2, this.h / 2, 1 / 1.4) }, icon("zoom-out", 15)),
      h("button.tbtn.opt2", { "data-tip": "Zoom in", onclick: () => this.zoomAt(this.w / 2, this.h / 2, 1.4) }, icon("zoom-in", 15)),
      h("button.tbtn", { "data-tip": "Fit the board", "data-kbd": "f", onclick: () => this.fit(true) }, icon("scan", 15)), h("div.tsep"),
      h("button.tbtn.opt2", { "data-tip": "Timelapse", "data-kbd": "mod+shift+t", onclick: () => this.ws.timelapse() }, icon("play", 15)));
    this.bar = tools;                                  // shown in the workspace's toolbar
    this.hudTc = h("div.hud.tc");
    this.el.appendChild(h("div.viewer", this.canvas,
      h("div.hud.tl", this.layerBox), this.hudTc,
      h("div.hud.bl", h("div.hudbox", this.coords), this.progress),
      h("div.hud.br", this.selBar), this.tip, this.flash, this.banner, this.measureEl));
    this.viewer = this.el.firstChild;
    this.ed.mount();
    this.flagLayer = new FlagLayer(this.viewer, this.ws.review, {
      view: "board", project: (x, y) => this.data ? this.toScreen(x, y) : null, showDone: () => this.vis.flags !== false,
      onPin: (f, pin) => { this.flagLayer.mark(f.id); flagEditor(pin, this.ws, { flag: f, onDone: () => this.flagLayer.mark(null) }); } });
    this.flags = new FlagTool(this.ws, {
      view: "board", surface: this.canvas, layer: this.flagLayer, hud: this.hudTc, marks: true,
      toWorld: (px, py) => this.data ? this.toWorld(px, py) : null,
      context: (w) => this.context(w), snapshot: (w, marks) => this.snapshot(w, marks),
      onChange: (on) => { this.viewer.classList.toggle("tool-flag", on); this.toolBtns.flag.classList.toggle("on", on); if (on) { this.setTool("select", true); if (this.ed.on) this.ed.setTool("select"); } } });
    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(this.viewer);
    this.mouse();
    this.keys = (e) => {
      if (!this.el.classList.contains("on") || /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) return;
      if (document.querySelector(".modal-bg, .popover, .palette-bg")) return;
      if (this.ed.key(e)) { e.preventDefault(); e.stopPropagation(); return; }
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const k = e.key.toLowerCase();
      if (k === "f") this.fit(true);
      else if (k === "b") this.setSide();
      else if (k === "c") this.flags.toggle();
      else if (k === "m") this.setTool(this.tool === "measure" ? "select" : "measure");
      else if (e.key === "[" || e.key === "]") this.stepLayer(e.key === "]" ? 1 : -1);
      else if (k === "n") this.setPanel(this.panel === "copper" ? "layers" : "copper");
      else if (e.key === "Escape") {
        if (this.flags.active) this.flags.toggle(false);
        else if (this.tool !== "select") this.setTool("select");
        else if (this.spot) this.setSpot(null);
        else { this.sel.clear(); this.selNet = null; this.updateSel(); this.hl = null; this.dirty(); }
      } else return;
      e.preventDefault();
    };
    document.addEventListener("keydown", this.keys);
  }

  destroy() { document.removeEventListener("keydown", this.keys); this.ro.disconnect(); cancelAnimationFrame(this.raf); this.flagLayer.destroy(); }
  shown() {
    this.resize();
    if (this.stale) this.load();
    if (this.pendingFly && this.data) { this.pendingFly = false; setTimeout(() => this.flySel(), 30); }
  }

  // parts picked in another view (schematic, 3D, BOM): select them here too
  probe(refs, source, fly) {
    if (!this.data) { this.pendingSel = refs; return; }
    this.sel = new Set((refs || []).filter((r) => this.byRef[r]));
    this.selNet = null;
    this.renderSelBar();
    this.dirty();
    if (!this.sel.size) return;
    if (fly || this.el.classList.contains("on")) this.flySel(); else this.pendingFly = true;
  }

  flySel() {
    const box = this.selectionBox();
    if (!box) return;
    const cx = (box[0] + box[2]) / 2, cy = (box[1] + box[3]) / 2;
    const w = Math.max(box[2] - box[0], 14), hh = Math.max(box[3] - box[1], 10);
    this.flyTo([cx - w / 2, cy - hh / 2, cx + w / 2, cy + hh / 2], 420, 0.7);
  }
  focusFind() { this.findIn.focus(); this.findIn.select(); }

  setTool(t, quiet) {
    this.tool = t;
    for (const [k, b] of Object.entries(this.toolBtns)) if (k !== "flag") b.classList.toggle("on", k === t);
    this.viewer.classList.toggle("tool-measure", t === "measure" || t === "region");
    if (t === "region") toast("Drag a box over the area", "info", 2500);
    if (t !== "measure") { this.measure = null; this.measureEl.style.display = "none"; this.dirty(); }
    if (t !== "select" && !quiet && this.flags.active) this.flags.toggle(false);
  }

  async load(first) {
    let d;
    try { d = await api(`/api/projects/${encodeURIComponent(this.pid)}/board`); }
    catch (e) { toast("Board: " + e.message, "error"); return; }
    this.stale = false;
    this.space = null; this.whyCache = new Map();
    if (this.vis.space) this.loadSpace();
    this.viewer.classList.toggle("noboard", !!d.empty);
    if (d.empty) { this.data = null; this.empty = d; this.showBanner(); this.dirty(); this.flagLayer.update(); return; }
    this.banner.style.display = "none";
    const firstData = !this.data;
    this.data = d;
    this.override = {};
    this.live = [];
    this.prepare();
    this.ed.loaded();
    if (firstData && this.panel === "copper" && !this.solo) this.solo = this.copper[0];
    if (this.spot && !(d.nets || []).includes(this.spot)) this.spot = null;
    this.renderLayers();
    if (first || firstData) this.fit(false);
    this.showCoords(null);
    this.loadExtras();
    if (this.pendingSel) { const r = this.pendingSel; this.pendingSel = null; this.probe(r, "pending"); }
    this.dirty();
  }

  async loadExtras() {
    try { const a = await api(`/api/projects/${encodeURIComponent(this.pid)}/annotations`); this.notes = a || []; } catch {}
    try {                                                   // what kind each net is: tags and filters in the Copper panel
      const n = await api(`/api/projects/${encodeURIComponent(this.pid)}/nets`);
      this.netKinds = n.nets || {};
      if (this.panel === "copper") this.renderLayers();
    } catch {}
    try {
      const c = await api(`/api/projects/${encodeURIComponent(this.pid)}/checks`);
      this.findings = [];
      for (const ch of c.checks || []) for (const f of ch.findings || []) {
        const w = f.where || {};
        if (w.x !== undefined && w.x !== null && !w.sheet) this.findings.push({ x: w.x, y: w.y, sev: f.severity, msg: f.message });
      }
    } catch {}
    this.dirty();
  }

  reload(e) {
    if (!this.el.classList.contains("on")) { this.stale = true; return; }
    if (Object.keys(this.anim).length) { this.pendingReload = true; return; }
    clearTimeout(this.reloadT);
    this.reloadT = setTimeout(() => this.load(), 150);
  }

  // No board yet: the floorplan from the start when there is one (still draggable), else a plain note.
  async showBanner() {
    const seq = (this.bannerSeq = (this.bannerSeq || 0) + 1);
    const start = h("button.btn.primary", { onclick: () => this.ws.ask("Create the board from the schematic (sync_board), then lay it out as the floorplan says (./tw floorplan apply) or, without one, propose an outline, mounting holes and connector positions.") }, "Start the layout");
    let cv = null;
    try { cv = await api(`/api/projects/${encodeURIComponent(this.pid)}/canvas`); } catch (e) { /* no canvas */ }
    if (seq !== this.bannerSeq) return;
    clear(this.banner);
    this.banner.style.display = "flex";
    const fp = cv && cv.floorplan;
    if (fp && fp.board) {
      const v = new FloorplanView(fp, { pid: this.pid, editable: true, width: Math.max(360, Math.min(760, (this.w || 900) - 120)),
        maxHeight: Math.max(240, Math.min(440, (this.h || 700) - 230)), maxSize: (cv.constraints || {}).max_size_mm || null });
      this.banner.appendChild(h("div.vb-fp", h("h3", "No board yet: the floorplan"),
        h("p", "The board as agreed at the start. Drag to change it; Claude lays the board out from it."), v.el, start));
      return;
    }
    const drawn = this.empty && this.empty.parts > 0;         // the board is made from the schematic: nothing to start before it
    this.banner.appendChild(h("div", h("div.eicon", icon("circuit-board", 22)), h("h3", "No board yet"),
      h("p", drawn ? "Claude creates the board from the schematic." : "It is made from the schematic, once that is drawn."), drawn ? start : null));
  }

  // ------------------------------------------------------------------ geometry caches
  prepare() {
    const d = this.data;
    this.copper = d.copper || ["F.Cu", "B.Cu"];
    const byW = {};
    for (const t of d.tracks) {
      const [x1, y1, x2, y2, w, l] = t;
      const k = l + "|" + w;
      if (!byW[k]) byW[k] = { l, w, p: new Path2D() };
      const p = byW[k].p;
      p.moveTo(x1, y1);
      if (t.length > 7) p.lineTo(t[7], t[8]);
      p.lineTo(x2, y2);
    }
    this.trackPaths = Object.values(byW);
    this.zonePaths = {};
    this.rulePaths = [];
    for (const z of d.zones) {
      if (z.rule) {
        const p = new Path2D();
        for (const o of z.o) poly(p, o);
        this.rulePaths.push({ p, z });
        continue;
      }
      for (const [l, polys] of Object.entries(z.f || {})) {
        const p = this.zonePaths[l] || (this.zonePaths[l] = new Path2D());
        for (const pl of polys) poly(p, pl);
      }
    }
    this.fps = d.footprints.map((f) => this.fpCache(f));
    this.byRef = {};
    for (const f of this.fps) this.byRef[f.ref] = f;
    this.padCentre = new Map();                        // a pad's centre -> the pad: ratsnest ends follow a part being moved
    for (const f of this.fps) for (const p of f.pads) this.padCentre.set(`${p.x.toFixed(3)},${p.y.toFixed(3)}`, [f, p]);
    const edge = new Path2D();
    for (const l of d.outline) poly(edge, l);
    for (const l of d.outline_open || []) { edge.moveTo(l[0][0], l[0][1]); for (const q of l.slice(1)) edge.lineTo(q[0], q[1]); }
    this.edge = edge;
    this.boardFill = new Path2D();
    if (d.outline.length) poly(this.boardFill, d.outline[0]);
    const silk = { F: new Path2D(), B: new Path2D() };
    for (const s of d.shapes) {
      const k = s.l.startsWith("F.Silk") ? "F" : s.l.startsWith("B.Silk") ? "B" : null;
      if (k) shapePath(silk[k], s);
    }
    this.boardSilk = silk;
    this.prepareCopper();
  }

  // ------------------------------------------------------------------ the copper inspector: nets, pours, islands
  prepareCopper() {
    const d = this.data;
    this.netColor = netColors(d.nets || []);
    const byNet = {};
    for (const t of d.tracks) {
      const k = t[5] + "|" + t[6] + "|" + t[4];
      if (!byNet[k]) byNet[k] = { l: t[5], net: t[6], w: t[4], p: new Path2D() };
      const p = byNet[k].p;
      p.moveTo(t[0], t[1]);
      if (t.length > 7) p.lineTo(t[7], t[8]);
      p.lineTo(t[2], t[3]);
    }
    this.trackNetPaths = Object.values(byNet);
    this.pours = [];
    this.zoneNetPaths = {};
    for (const z of d.zones) {
      if (z.rule) continue;
      for (const [l, polys] of Object.entries(z.f || {})) {
        if (!polys.length) continue;
        const byL = this.zoneNetPaths[l] || (this.zoneNetPaths[l] = {});
        const p = byL[z.net] || (byL[z.net] = new Path2D());
        let area = 0, bb = [Infinity, Infinity, -Infinity, -Infinity];
        for (const pl of polys) { poly(p, pl); area += Math.abs(polyArea(pl)); bb = growBox(bb, pl); }
        this.pours.push({ net: z.net, layer: l, name: z.name || "", pri: z.pri || 0, polys, area, bbox: bb, outline: z.o || [] });
      }
    }
    this.pours.sort((a, b) => layerIndex(this.copper, a.layer) - layerIndex(this.copper, b.layer) || b.area - a.area);
    this.islands = findIslands(this.pours, this.fps, d.vias, d.tracks);
    this.netStats = null;
  }

  stats(net) {
    const d = this.data, s = { pads: 0, vias: 0, tracks: {}, pour: {}, parts: new Set() };
    for (const f of this.fps) for (const p of f.pads) if (p.net === net) { s.pads++; s.parts.add(f.ref); }
    for (const v of d.vias) if (v[4] === net) s.vias++;
    for (const t of d.tracks) if (t[6] === net) s.tracks[t[5]] = (s.tracks[t[5]] || 0) + trackLength(t);
    for (const p of this.pours) if (p.net === net) s.pour[p.layer] = (s.pour[p.layer] || 0) + p.area;
    return s;
  }

  setPanel(p) {
    this.panel = p;
    localStorage.setItem("tw.board.panel", p);
    if (p !== "copper") this.solo = null;
    else if (!this.solo && this.copper) this.solo = this.side === "F" ? this.copper[0] : this.copper[this.copper.length - 1];   // one layer: each pour in its net's colour
    this.renderLayers();
    this.dirty();
  }

  // [ and ]: the next copper layer (then all of them) in the copper inspector
  stepLayer(dir) {
    if (this.panel !== "copper" || !this.copper) return;
    const seq = [...this.copper, null];
    const i = seq.indexOf(this.solo);
    this.solo = seq[(i + dir + seq.length) % seq.length];
    this.renderLayers();
    this.dirty();
    this.flash.textContent = this.solo ? `${this.solo} only` : "Every copper layer";
    this.flash.style.display = "block";
    clearTimeout(this.flashT); this.flashT = setTimeout(() => this.flash.style.display = "none", 1400);
  }

  setSpot(net, fly) {
    this.spot = net || null;
    if (this.panel !== "copper" && net) { this.panel = "copper"; localStorage.setItem("tw.board.panel", "copper"); }
    this.renderLayers();
    if (net && fly) {
      const pts = [];
      for (const t of this.data.tracks) if (t[6] === net) pts.push([t[0], t[1]], [t[2], t[3]]);
      for (const p of this.pours) if (p.net === net) pts.push([p.bbox[0], p.bbox[1]], [p.bbox[2], p.bbox[3]]);
      for (const f of this.fps) for (const p of f.pads) if (p.net === net) pts.push([p.x, p.y]);
      if (pts.length) this.flyTo(padBox([Math.min(...pts.map((q) => q[0])), Math.min(...pts.map((q) => q[1])), Math.max(...pts.map((q) => q[0])), Math.max(...pts.map((q) => q[1]))], 2), 420, 0.82);
    }
    this.dirty();
  }

  // the pour under a point, top visible layer first
  pickPour(x, y) {
    if (!this.pours) return null;
    const layers = this.visibleCopper().slice().reverse();
    for (const l of layers) for (const p of this.pours) {
      if (p.layer !== l || x < p.bbox[0] || x > p.bbox[2] || y < p.bbox[1] || y > p.bbox[3]) continue;
      for (const pl of p.polys) if (inPoly(x, y, pl)) return p;
    }
    return null;
  }

  visibleCopper() {
    const order = this.side === "F" ? [...this.copper].reverse() : [...this.copper];
    return order.filter((l) => (this.solo ? l === this.solo : this.layerOn(l)));
  }

  fpCache(f) {
    const padF = new Path2D(), padB = new Path2D(), silkF = new Path2D(), silkB = new Path2D(), fab = new Path2D(), cy = new Path2D();
    const holes = [];
    for (const p of f.pads) {
      const onF = p.l.includes("F.Cu"), onB = p.l.includes("B.Cu");
      for (const pl of p.p) { if (onF) poly(padF, pl); if (onB) poly(padB, pl); }
      if (p.d) holes.push([p.x, p.y, Math.min(p.d[0], p.d[1]) / 2]);
    }
    for (const g of f.g) {
      if (g.l === "F.SilkS" || g.l === "F.Silkscreen") shapePath(silkF, g);
      else if (g.l === "B.SilkS" || g.l === "B.Silkscreen") shapePath(silkB, g);
      else if (g.l.endsWith("Fab")) shapePath(fab, g);
    }
    for (const l of f.cy || []) poly(cy, l);
    return { ...f, padF, padB, silkF, silkB, fabP: fab, cyP: cy, holes, area: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]) };
  }

  // ------------------------------------------------------------------ camera
  resize() {
    const r = this.viewer.getBoundingClientRect();
    if (!r.width) return;
    const dpr = window.devicePixelRatio || 1;
    const refit = this.fitted && !this.moved && this.w && (r.width !== this.w || r.height !== this.h);      // still the whole board: keep it so
    if (this.w && this.fitted && !refit) { this.ox += (r.width - this.w) / 2; this.oy += (r.height - this.h) / 2; }   // else keep the view centred
    this.w = r.width; this.h = r.height; this.dpr = dpr;
    this.canvas.width = Math.round(r.width * dpr); this.canvas.height = Math.round(r.height * dpr);
    this.layerBox.style.maxHeight = Math.max(160, r.height - 70) + "px";
    this.viewer.classList.toggle("narrow", r.width < 860);
    this.viewer.classList.toggle("narrower", r.width < 640);
    const fold = r.width < 700;                        // a narrow view folds the side panel away (a click opens it)
    if (fold !== !!this.autoFold) { this.autoFold = fold; this.forceOpen = false; if (this.data) this.renderLayers(); }
    if ((refit || !this.fitted) && this.data) this.fit(false);
    this.dirty();
  }

  fit(animate) {
    if (!this.data || !this.w) return;
    const [x0, y0, x1, y1] = this.data.bbox;
    this.flyTo([x0, y0, x1, y1], animate ? 350 : 0, 0.88);
    this.fitted = true;
    this.moved = false;
  }

  // a quiet dot grid behind the board: 1, 5, 10 or 50 mm apart, whichever keeps the dots apart on screen
  drawGrid(c, dpr) {
    const step = [1, 5, 10, 50].find((v) => v * this.scale >= 22);
    if (!step) return;
    const s = step * this.scale, x0 = ((this.ox % s) + s) % s, y0 = ((this.oy % s) + s) % s;
    c.fillStyle = "rgba(255,255,255,.055)";
    for (let y = y0; y < this.h; y += s) for (let x = x0; x < this.w; x += s) c.fillRect(Math.round(x * dpr), Math.round(y * dpr), dpr, dpr);
  }

  // the part of the view the side panel covers (so a fitted board sits beside it)
  inset() {
    if (!this.layerBox.isConnected || localStorage.getItem("tw.layers.collapsed") !== "0" || (this.autoFold && !this.forceOpen)) return 0;
    const r = this.layerBox.getBoundingClientRect(), v = this.viewer.getBoundingClientRect();
    return r.width ? Math.max(0, r.right - v.left + 6) : 0;
  }

  flyTo([x0, y0, x1, y1], ms = 400, fill = 0.8) {
    this.moved = true;
    const inset = Math.min(this.inset(), this.w * 0.4);
    const w = this.w - inset;
    const s = Math.min(w * fill / Math.max(x1 - x0, 1e-3), this.h * fill / Math.max(y1 - y0, 1e-3));
    const tgt = { scale: Math.min(Math.max(s, 0.5), 400), cx: (x0 + x1) / 2, cy: (y0 + y1) / 2 };
    const mid = inset + w / 2;
    const from = { scale: this.scale, cx: (mid - this.ox) / this.scale, cy: (this.h / 2 - this.oy) / this.scale };
    const t0 = performance.now();
    const step = () => {
      const k = ms ? Math.min(1, (performance.now() - t0) / ms) : 1;
      const e = ease(k);
      const sc = Math.exp(Math.log(from.scale) + (Math.log(tgt.scale) - Math.log(from.scale)) * e);
      const cx = from.cx + (tgt.cx - from.cx) * e, cy = from.cy + (tgt.cy - from.cy) * e;
      this.scale = sc; this.ox = mid - cx * sc; this.oy = this.h / 2 - cy * sc;
      this.dirty();
      if (k < 1) requestAnimationFrame(step);
    };
    step();
  }

  zoomAt(px, py, f) {
    const s = Math.min(Math.max(this.scale * f, 0.5), 600);
    const k = s / this.scale;
    this.moved = true;
    this.ox = px - (px - this.ox) * k; this.oy = py - (py - this.oy) * k; this.scale = s;
    this.dirty();
  }

  toWorld(px, py) { return [(px - this.ox) / this.scale, (py - this.oy) / this.scale]; }
  toScreen(x, y) { return [x * this.scale + this.ox, y * this.scale + this.oy]; }

  // ------------------------------------------------------------------ input
  mouse() {
    const c = this.canvas;
    let drag = null;
    c.addEventListener("wheel", (e) => {
      e.preventDefault();
      if (e.ctrlKey || Math.abs(e.deltaY) > Math.abs(e.deltaX) * 0.5 && !e.shiftKey) {
        const r = c.getBoundingClientRect();
        this.zoomAt(e.clientX - r.left, e.clientY - r.top, Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0022)));
      } else { this.moved = true; this.ox -= e.deltaX; this.oy -= e.deltaY; this.dirty(); }
    }, { passive: false });
    c.addEventListener("mousedown", (e) => {
      if (this.flags.down(e)) return;
      const r = c.getBoundingClientRect();
      const px = e.clientX - r.left, py = e.clientY - r.top;
      if (this.tool === "measure" && e.button === 0) {
        const [x, y] = this.snapPoint(...this.toWorld(px, py));
        this.measure = { a: [x, y], b: [x, y], on: true };
        this.dirty();
        return;
      }
      if (this.tool === "region" && e.button === 0) {
        const [x, y] = this.snapPoint(...this.toWorld(px, py));
        this.regionRect = { a: [x, y], b: [x, y] };
        this.dirty();
        return;
      }
      if (this.ed.down(e, px, py)) return;
      drag = { x: e.clientX, y: e.clientY, ox: this.ox, oy: this.oy, moved: false, px, py, shift: e.shiftKey };
    });
    addEventListener("mousemove", (e) => {
      const r = c.getBoundingClientRect();
      const px = e.clientX - r.left, py = e.clientY - r.top;
      if (this.measure && this.measure.on) { this.measure.b = this.snapPoint(...this.toWorld(px, py)); this.dirty(); return; }
      if (this.regionRect) { this.regionRect.b = this.snapPoint(...this.toWorld(px, py)); this.dirty(); return; }
      if (this.ed.move(e, px, py)) return;
      if (drag) {
        const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
        if (Math.abs(dx) + Math.abs(dy) > 3) { drag.moved = true; c.classList.add("panning"); this.tip.style.display = "none"; }
        if (drag.moved) { this.moved = true; this.ox = drag.ox + dx; this.oy = drag.oy + dy; this.dirty(); }
        return;
      }
      if (px < 0 || py < 0 || px > this.w || py > this.h || !this.el.classList.contains("on")) { this.tip.style.display = "none"; return; }
      const [x, y] = this.toWorld(px, py);
      this.showCoords(x, y);
      if (!this.flags.active && this.tool === "select" && this.ed.tool === "select" && !this.ed.drag) this.hover(px, py, x, y); else if (!this.ed.drag) this.tip.style.display = "none";
    });
    addEventListener("mouseup", (e) => {
      if (this.measure && this.measure.on) { this.measure.on = false; this.dirty(); return; }
      if (this.regionRect) { const r = this.regionRect; this.regionRect = null; this.dirty(); this.regionDone(r.a, r.b); return; }
      if (this.ed.up(e)) return;
      if (!drag) return;
      c.classList.remove("panning");
      if (!drag.moved && e.target === c) this.click(drag.px, drag.py, drag.shift, e);
      drag = null;
    });
    c.addEventListener("dblclick", (e) => {
      if (this.flags.active || this.tool !== "select") return;
      const r = c.getBoundingClientRect();
      if (this.ed.dbl(e, e.clientX - r.left, e.clientY - r.top)) return;
      const [x, y] = this.toWorld(e.clientX - r.left, e.clientY - r.top);
      const f = this.pickFp(x, y);
      if (f) this.flyTo(padBox(f.bbox, 2), 350, 0.6);
    });
    c.addEventListener("mouseleave", () => { this.tip.style.display = "none"; });
  }

  showCoords(x, y) {
    const s = this.data && this.data.summary;
    clear(this.coords).append(...[x === null ? null : h("span", h("b", `${x.toFixed(2)}, ${y.toFixed(2)}`), " mm"),
      s ? h("span", `${s.size_mm[0]} × ${s.size_mm[1]} mm`) : null, h("span", `${Math.round(this.scale * 10)}%`)].filter(Boolean));
  }

  // the measuring tool snaps to pad centres, vias and track ends near the cursor
  snapPoint(x, y) {
    if (!this.data) return [x, y];
    const tol = 6 / this.scale;
    let best = null;
    const tryPt = (px, py) => { const d = Math.hypot(px - x, py - y); if (d < tol && (!best || d < best[0])) best = [d, px, py]; };
    for (const f of this.fps) for (const p of f.pads) tryPt(p.x, p.y);
    for (const v of this.data.vias) tryPt(v[0], v[1]);
    for (const t of this.data.tracks) { tryPt(t[0], t[1]); tryPt(t[2], t[3]); }
    return best ? [best[1], best[2]] : [x, y];
  }

  // find: parts by reference or value, nets by name
  wireFind() {
    let items = [], sel = 0;
    const draw = () => {
      clear(this.findRes);
      this.findRes.style.display = items.length ? "" : "none";
      items.forEach((it, i) => this.findRes.appendChild(h("div.fr" + (i === sel ? ".on" : ""), { onmousedown: (e) => { e.preventDefault(); pick(i); } },
        icon(it.net ? "cable" : "microchip", 13), h("span", it.label), h("span.k", it.desc || ""))));
    };
    const pick = (i) => {
      const it = items[i];
      if (!it) return;
      items = []; draw(); this.findIn.value = ""; this.findIn.blur();
      if (it.net) { this.selNet = it.net; this.sel.clear(); this.updateSel(); this.highlight({ nets: [it.net] }); }
      else { this.sel = new Set([it.ref]); this.selNet = null; this.updateSel(); this.highlight({ refs: [it.ref] }); }
    };
    this.findIn.addEventListener("input", () => {
      const q = this.findIn.value.trim().toLowerCase();
      sel = 0;
      if (!q || !this.data) { items = []; draw(); return; }
      const fps = this.fps.filter((f) => f.ref.toLowerCase().startsWith(q) || (f.val || "").toLowerCase().includes(q))
        .sort((a, b) => (a.ref.toLowerCase() === q ? -1 : 0) - (b.ref.toLowerCase() === q ? -1 : 0) || a.ref.localeCompare(b.ref, undefined, { numeric: true }))
        .slice(0, 8).map((f) => ({ ref: f.ref, label: f.ref, desc: f.val }));
      const nets = (this.data.nets || []).filter((n) => n && n.split("/").pop().toLowerCase().includes(q)).slice(0, 6).map((n) => ({ net: n, label: n.split("/").pop(), desc: "net" }));
      items = [...fps, ...nets]; draw();
    });
    this.findIn.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") { e.preventDefault(); sel = Math.min(items.length - 1, sel + 1); draw(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); sel = Math.max(0, sel - 1); draw(); }
      else if (e.key === "Enter") { e.preventDefault(); pick(sel); }
      else if (e.key === "Escape") { items = []; draw(); this.findIn.blur(); }
    });
    this.findIn.addEventListener("blur", () => setTimeout(() => { items = []; draw(); }, 120));
  }

  pickFp(x, y) {
    if (!this.data) return null;
    let best = null;
    for (const f of this.fps) {
      const p = this.pose(f);
      const [lx, ly] = p ? invPose(p, f, x, y) : [x, y];
      const b = f.bbox;
      if (lx >= b[0] && lx <= b[2] && ly >= b[1] && ly <= b[3]) {
        const sideOk = f.side === this.side ? 0 : 1;
        if (!best || sideOk < best[0] || sideOk === best[0] && f.area < best[1].area) best = [sideOk, f];
      }
    }
    return best ? best[1] : null;
  }

  pickPad(f, x, y) {
    for (const p of f.pads) for (const pl of p.p) if (inPoly(x, y, pl)) return p;
    return null;
  }

  pickTrack(x, y) {
    if (!this.data) return null;
    const tol = 3 / this.scale;
    let best = null;
    for (const t of this.data.tracks) {
      if (!this.layerOn(t[5])) continue;
      const d = segDist(x, y, t[0], t[1], t[2], t[3]) - t[4] / 2;
      if (d < tol && (!best || d < best[0])) best = [d, { kind: "track", net: t[6], layer: t[5], w: t[4] }];
    }
    for (const v of this.data.vias) {
      const d = Math.hypot(x - v[0], y - v[1]) - v[2] / 2;
      if (d < tol && (!best || d < best[0])) best = [d, { kind: "via", net: v[4], d: v[2], drill: v[3] }];
    }
    return best ? best[1] : null;
  }

  // what a flag points at: the part (and pad net) under it, or the parts and nets inside its area
  context(w) {
    const out = { ...w, side: this.side };
    if (!this.data) return out;
    if (w.region) {
      const [x0, y0, x1, y1] = w.region;
      const refs = this.fps.filter((f) => { const cx = (f.bbox[0] + f.bbox[2]) / 2, cy = (f.bbox[1] + f.bbox[3]) / 2; return cx >= x0 && cx <= x1 && cy >= y0 && cy <= y1; })
        .sort((a, b) => b.area - a.area).map((f) => f.ref);
      const nets = new Set();
      for (const t of this.data.tracks) if (t[6] && (inBox(t[0], t[1], w.region) || inBox(t[2], t[3], w.region))) nets.add(t[6]);
      out.refs = refs.slice(0, 16);
      out.nets = [...nets].slice(0, 8);
      return out;
    }
    const f = this.pickFp(w.x, w.y);
    if (f) {
      out.refs = [f.ref];
      const pad = this.pickPad(f, w.x, w.y);
      if (pad && pad.net) out.nets = [pad.net];
      out.side = f.side;
    } else {
      const t = this.pickTrack(w.x, w.y);
      if (t && t.net) { out.nets = [t.net]; if (t.layer) out.layer = t.layer; }
    }
    return out;
  }

  // a crisp picture of the flagged spot for Claude: the board drawn again around it, with the marker
  async snapshot(w, marks) {
    if (!this.data) return null;
    const W = 720, H = 480;
    let box;
    if (w.region) {
      const [x0, y0, x1, y1] = w.region, m = Math.max(2, (x1 - x0 + y1 - y0) * 0.15);
      box = [x0 - m, y0 - m, x1 + m, y1 + m];
    } else {
      const span = Math.min(60, Math.max(10, (this.w / this.scale) * 0.55));
      box = [w.x - span / 2, w.y - span / 3, w.x + span / 2, w.y + span / 3];
    }
    const off = document.createElement("canvas");
    off.width = W; off.height = H;
    const save = { canvas: this.canvas, ctx: this.ctx, w: this.w, h: this.h, dpr: this.dpr, scale: this.scale, ox: this.ox, oy: this.oy, hl: this.hl };
    try {
      this.canvas = off; this.ctx = off.getContext("2d"); this.w = W; this.h = H; this.dpr = 1; this.hl = null;
      const s = Math.min(W / (box[2] - box[0]), H / (box[3] - box[1]));
      this.scale = s; this.ox = W / 2 - (box[0] + box[2]) / 2 * s; this.oy = H / 2 - (box[1] + box[3]) / 2 * s;
      this.drawing = true;
      this.draw();
      const c = this.ctx;
      c.setTransform(1, 0, 0, 1, 0, 0);
      if (marks && marks.length) {                      // what the user drew, as they drew it
        c.strokeStyle = "rgba(255,170,110,1)"; c.lineWidth = 3; c.lineCap = "round"; c.lineJoin = "round";
        for (const m of marks) {
          const pts = m.p.map(([x, y]) => this.toScreen(x, y));
          c.setLineDash(m.t === "route" ? [9, 6] : []);
          c.beginPath(); pts.forEach(([x, y], i) => (i ? c.lineTo(x, y) : c.moveTo(x, y))); c.stroke();
          if (m.t === "arrow" && pts.length >= 2) {
            const [a, b] = pts.slice(-2), ang = Math.atan2(b[1] - a[1], b[0] - a[0]);
            c.setLineDash([]); c.beginPath(); c.moveTo(b[0] - 14 * Math.cos(ang - 0.45), b[1] - 14 * Math.sin(ang - 0.45)); c.lineTo(b[0], b[1]);
            c.lineTo(b[0] - 14 * Math.cos(ang + 0.45), b[1] - 14 * Math.sin(ang + 0.45)); c.stroke();
          }
        }
        c.setLineDash([]);
      } else if (w.region) {
        const [ax, ay] = this.toScreen(w.region[0], w.region[1]), [bx, by] = this.toScreen(w.region[2], w.region[3]);
        c.setLineDash([7, 5]); c.lineWidth = 2.5; c.strokeStyle = "rgba(255,170,110,1)"; c.strokeRect(ax, ay, bx - ax, by - ay); c.setLineDash([]);
      } else {
        const [sx, sy] = this.toScreen(w.x, w.y);
        c.lineWidth = 3; c.strokeStyle = "rgba(255,170,110,1)";
        c.beginPath(); c.arc(sx, sy, 16, 0, Math.PI * 2); c.stroke();
        c.lineWidth = 2; c.beginPath(); c.moveTo(sx - 26, sy); c.lineTo(sx - 10, sy); c.moveTo(sx + 10, sy); c.lineTo(sx + 26, sy);
        c.moveTo(sx, sy - 26); c.lineTo(sx, sy - 10); c.moveTo(sx, sy + 10); c.lineTo(sx, sy + 26); c.stroke();
      }
      return off.toDataURL("image/png");
    } finally {
      Object.assign(this, save);
      this.drawing = false;
      this.dirty();
    }
  }

  focusFlag(f) {
    const w = f.where || {};
    if (!this.data) return;
    const box = w.region ? padBox(w.region, 3) : [w.x - 8, w.y - 6, w.x + 8, w.y + 6];
    this.flyTo(box, 420, 0.7);
    this.flagLayer.mark(f.id);
    setTimeout(() => this.flagLayer.mark(null), 1600);
  }

  hover(px, py, x, y) {
    const f = this.pickFp(x, y);
    let html = "";
    if (f) {
      const pad = this.pickPad(f, x, y);
      html = `<b>${f.ref}</b> ${esc(f.val)}<br><span class="k">${esc(f.lib.split(":").pop())} · ${f.side === "F" ? "top" : "bottom"}${f.locked ? " · locked" : ""}</span>`;
      if (pad) html += `<br>pad <b>${esc(pad.n)}</b>${pad.fn ? " " + esc(pad.fn) : ""} · <span class="k">net</span> ${esc((pad.net || "-").split("/").pop())}`;
      if (f.fields && (f.fields.MPN || f.fields.LCSC)) html += `<br><span class="k">${esc(f.fields.MPN || "")} ${esc(f.fields.LCSC || "")}</span>`;
    } else {
      const t = this.pickTrack(x, y);
      const pi = t && t.kind === "track" ? this.pairInfo(t.net) : null;
      if (t) html = t.kind === "track" ? `<b>${esc(t.net.split("/").pop() || "no net")}</b><br><span class="k">track ${t.w} mm · ${t.layer}</span>${pi ? `<br><span class="k">${esc(this.pairText(pi))}</span>` : ""}`
        : `<b>${esc(t.net.split("/").pop() || "no net")}</b><br><span class="k">via ${t.d}/${t.drill} mm</span>`;
      else if (this.panel === "copper") {
        const p = this.pickPour(x, y);
        if (p) html = `<b>${esc(p.net.split("/").pop() || "no net")}</b><br><span class="k">pour on ${p.layer}${p.name ? " · zone " + esc(p.name) : ""} · ${Math.round(p.area)} mm² · priority ${p.pri}</span>`;
      }
    }
    if (html && this.panel === "copper") html += `<br><span class="k">click: spotlight the net</span>`;
    if (!html && this.vis.space && this.data) { this.whyAt(px, py, x, y); return; }
    this.whyKey = null;
    if (!html) { this.tip.style.display = "none"; return; }
    this.tip.innerHTML = html;
    this.tip.style.display = "block";
    this.tip.style.left = Math.min(px + 16, this.w - 260) + "px";
    this.tip.style.top = Math.min(py + 14, this.h - 80) + "px";
  }

  click(px, py, shift, e) {
    if (this.ed.click(px, py, shift, e)) return;
    const [x, y] = this.toWorld(px, py);
    if (this.panel === "copper" && !shift) { const n = this.netAt(x, y); this.setSpot(n && n !== this.spot ? n : null); return; }
    const f = this.pickFp(x, y);
    if (f) {
      if (!shift) { this.sel.clear(); this.selNet = null; }
      if (this.sel.has(f.ref)) this.sel.delete(f.ref); else this.sel.add(f.ref);
    } else {
      const t = this.pickTrack(x, y);
      this.sel.clear();
      this.selNet = t && t.net ? t.net : null;
    }
    this.updateSel();
    this.dirty();
  }

  updateSel() {
    const items = [...this.sel].map((r) => ({ ref: r, kind: "footprint" }));
    if (this.selNet) items.push({ net: this.selNet, kind: "net" });
    this.ws.select(items, "board");
    this.renderSelBar();
    if (this.panel === "placement") this.renderLayers();         // why the picked part is here
  }

  renderSelBar() {
    const items = [...this.sel].map((r) => ({ ref: r, kind: "footprint" }));
    if (this.selNet) items.push({ net: this.selNet, kind: "net" });
    clear(this.selBar);
    if (this.ed.on && this.ed.items.size) { this.selBar.style.display = "flex"; this.ed.selBar(this.selBar); return; }
    if (!items.length) { this.selBar.style.display = "none"; return; }
    this.selBar.style.display = "flex";
    const label = items.map((i) => i.ref || "net " + i.net.split("/").pop()).join(", ");
    const refs = [...this.sel];
    const pi = this.selNet && !refs.length ? this.pairInfo(this.selNet) : null;
    this.selBar.append(icon(this.selNet && !refs.length ? "cable" : "microchip", 14), h("span.sl", label.length > 60 ? label.slice(0, 60) + "..." : label),
      pi ? h("span.pairtol" + (pi.over ? ".over" : pi.routed && pi.tol != null ? ".ok" : ""), { "data-tip": pi.mate && pi.routed ? `${pi.la.toFixed(2)} mm vs ${pi.mate.split("/").pop()} ${pi.lb.toFixed(2)} mm` : "" }, this.pairText(pi)) : null,
      h("button.tbtn", { "data-tip": "Flag the selection", onclick: () => {
        const box = this.selectionBox();
        if (box) this.flags.create({ x: box[0], y: box[1], region: box, refs, nets: this.selNet ? [this.selNet] : [] });
      } }, icon("flag", 14), h("span", "Flag")),
      refs.length ? h("button.tbtn", { "data-tip": "Show in the schematic", onclick: () => { this.ws.show("schematic"); this.ws.view("schematic").probe(refs, "board", true); } }, icon("waypoints", 14)) : null,
      refs.length ? h("button.tbtn", { "data-tip": "Show in the BOM", onclick: () => { this.ws.show("bom"); this.ws.view("bom").probe(refs, "board"); } }, icon("list", 14)) : null,
      ...this.ed.partActions(refs),
      h("button.tbtn", { "data-tip": "Clear the selection", onclick: () => { this.sel.clear(); this.selNet = null; this.updateSel(); this.dirty(); } }, icon("x", 14)));
  }

  selectionBox() {
    const pts = [];
    for (const r of this.sel) { const f = this.byRef[r]; if (f) pts.push([f.bbox[0], f.bbox[1]], [f.bbox[2], f.bbox[3]]); }
    if (this.selNet) for (const t of this.data.tracks) if (t[6] === this.selNet) pts.push([t[0], t[1]], [t[2], t[3]]);
    if (!pts.length) return null;
    return padBox([Math.min(...pts.map((p) => p[0])), Math.min(...pts.map((p) => p[1])), Math.max(...pts.map((p) => p[0])), Math.max(...pts.map((p) => p[1]))], 0.6);
  }

  // ------------------------------------------------------------------ live events
  highlight(e) {
    if (!this.data) return;
    const refs = new Set(e.refs || []), nets = new Set();
    for (const n of e.nets || []) for (const full of this.data.nets) if (full === n || full.split("/").pop() === n) nets.add(full);
    this.hl = { refs, nets, points: e.points || [], note: e.note || "", t0: performance.now() };
    if (e.note) { this.flash.textContent = e.note; this.flash.style.display = "block"; clearTimeout(this.flashT); this.flashT = setTimeout(() => this.flash.style.display = "none", 7000); }
    let box = e.region ? e.region.slice(0, 4) : null;
    const pts = [];
    for (const r of refs) { const f = this.byRef[r]; if (f) pts.push([f.bbox[0], f.bbox[1]], [f.bbox[2], f.bbox[3]]); }
    for (const n of nets) for (const t of this.data.tracks) if (t[6] === n) pts.push([t[0], t[1]], [t[2], t[3]]);
    for (const n of nets) for (const f of this.fps) for (const p of f.pads) if (p.net === n) pts.push([p.x, p.y]);
    for (const p of this.hl.points) pts.push([p.x, p.y]);
    if (!box && pts.length) {
      const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
      box = padBox([Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)], 4);
    }
    if (box) {                                        // never closer than ~14 mm across: keep the neighbours in view
      const cx = (box[0] + box[2]) / 2, cy = (box[1] + box[3]) / 2;
      const w = Math.max(box[2] - box[0], 14), hh = Math.max(box[3] - box[1], 10);
      box = [cx - w / 2, cy - hh / 2, cx + w / 2, cy + hh / 2];
    }
    if (box) this.flyTo(box, 450, 0.7);
    this.dirty();
  }

  animateMoves(moves) {
    if (!this.data) { this.reload(); return; }
    const t0 = performance.now();
    moves.forEach((m, i) => {
      const f = this.byRef[m.ref];
      if (!f) return;
      this.anim[m.ref] = { from: this.pose(f) || { x: f.x, y: f.y, rot: f.a }, to: m.to, t0: t0 + i * 60, ms: 520 };
    });
    this.pendingReload = true;
    this.dirty();
  }

  liveMoves(moves) {
    if (!this.data) return;
    const t0 = performance.now();
    for (const [ref, to] of Object.entries(moves)) {
      const f = this.byRef[ref];
      if (!f) continue;
      this.anim[ref] = { from: this.pose(f) || { x: f.x, y: f.y, rot: f.a }, to, t0, ms: 220, keep: true };
    }
    this.dirty();
  }

  kicadSelection(items) {
    this.kicadSel = new Set((items || []).filter((i) => i.ref).map((i) => i.ref));
    this.dirty();
  }

  routeEvent(e) {
    if (e.status === "routed" || e.status === "escape" || e.status === "stitch") {
      for (const t of e.tracks || []) this.live.push({ net: e.net, t });
      for (const v of e.vias || []) this.live.push({ net: e.net, v });
    } else if (e.status === "ripped") {
      this.live = this.live.filter((x) => x.net !== e.net);
    }
    if (e.total) {
      this.progress.style.display = "flex";
      clear(this.progress).append(h("span.spinner"), h("span", `Routing ${e.done || 0} / ${e.total} nets` + (e.status === "failed" ? ` · ${e.net.split("/").pop()} failed` : "")),
        h("div.progress", { style: { width: "90px" } }, h("i", { style: { width: `${Math.round(100 * (e.done || 0) / e.total)}%` } })));
    } else if (e.engine === "freerouting") {
      this.progress.style.display = "flex";
      clear(this.progress).append(h("span.spinner"), h("span", e.status === "done" ? "Freerouting done" : `Freerouting pass ${e.pass || "?"}: ${e.unrouted ?? "?"} unrouted`));
    }
    clearTimeout(this.progT);
    this.progT = setTimeout(() => { this.progress.style.display = "none"; }, 8000);
    this.dirty();
  }

  setAnnotations(items) { this.notes = items || []; this.dirty(); }
  focus(w) { this.highlight({ points: [{ x: w.x, y: w.y }], refs: w.ref ? [w.ref] : [] }); }

  pose(f) {
    const a = this.anim[f.ref];
    if (a) {
      const k = Math.min(1, Math.max(0, (performance.now() - a.t0) / a.ms));
      const e = ease(k);
      let dr = ((a.to.rot ?? a.from.rot) - a.from.rot) % 360;
      if (dr > 180) dr -= 360; if (dr < -180) dr += 360;
      return { x: a.from.x + ((a.to.x ?? a.from.x) - a.from.x) * e, y: a.from.y + ((a.to.y ?? a.from.y) - a.from.y) * e, rot: a.from.rot + dr * e };
    }
    return this.override[f.ref] || null;
  }

  // a copper layer's colour (rgba), for the editor
  layerColor(l, a = 1) { return rgba(COL[l] || [160, 160, 160], a); }

  // ------------------------------------------------------------------ the layers panel
  layerOn(l) {
    if (l === "F.Cu" || l === "B.Cu") return this.vis[l];
    return this.vis.inner && this.vis[l] !== false;
  }

  // what a copper layer is for, in words: "GND plane", "signal, along x"
  layerRole(l) {
    const r = ((this.data && this.data.stackup && this.data.stackup.roles) || {})[l];
    if (!r) return "";
    if (r.role === "plane") return r.net ? `${r.net.split("/").pop()} plane` : "plane";
    return r.dir && r.dir !== "any" ? `signal, along ${r.dir}` : "signal";
  }

  renderLayers() {
    clear(this.layerBox);
    const collapsed = localStorage.getItem("tw.layers.collapsed") !== "0" || (this.autoFold && !this.forceOpen);
    const TIP = { layers: "Layers", copper: "Copper by net", placement: "Placement: why each part is where it is, and its score",
      routing: "Routing: which nets the router takes, which keep rules, which are left for you" };
    const tabs = h("div.ltabs", [["layers", "Layers", "layers"], ["copper", "Copper", "cable"], ["placement", "Placement", "move"], ["routing", "Routing", "route"]].map(([v, t, ic]) =>
      h("button" + (this.panel === v ? ".on" : ".ico"), { "data-panel": v, onclick: () => { if (collapsed) localStorage.setItem("tw.layers.collapsed", "0"); this.setPanel(v); },
        "data-tip": TIP[v] }, icon(ic, 12), this.panel === v ? t : null)));
    this.layerBox.appendChild(h("div.lhead", tabs, h("button.tbtn", { style: { height: "22px", minWidth: "22px", padding: 0 },
      "data-tip": collapsed ? "Show the panel" : "Hide the panel", onclick: () => {
        if (this.autoFold) this.forceOpen = collapsed; else localStorage.setItem("tw.layers.collapsed", collapsed ? "0" : "1");
        this.renderLayers();
      } },
      icon(collapsed ? "chevron-down" : "chevron-up", 13))));
    this.layerBox.classList.toggle("wide", this.panel !== "layers" && !collapsed);
    this.layerBox.style.width = collapsed ? "auto" : "";
    if (collapsed) return;
    if (this.panel === "copper") { this.copperPanel(); return; }
    if (this.panel === "placement") { this.placementPanel(); return; }
    if (this.panel === "routing") { this.routingPanel(); return; }
    const items = [["F.Cu", "Top copper", COL["F.Cu"]]];
    for (const l of this.copper.slice(1, -1)) items.push([l, `${l.replace(".Cu", "")} · ${this.layerRole(l) || "inner"}`, COL[l] || [160, 160, 160]]);
    items.push(["B.Cu", "Bottom copper", COL["B.Cu"]]);
    items.push(["zones", "Pours and areas", [150, 150, 170]], ["vias", "Vias", COL.via], ["silk", "Silkscreen", COL.silkF], ["labels", "References", [200, 200, 200]], ["netnames", "Net names", [230, 230, 230]],
      ["unrouted", "Unrouted", [255, 190, 90]], ["findings", "Check findings", [240, 101, 96]], ["notes", "Claude's notes", [255, 140, 70]],
      ["flags", "Resolved flags", [67, 194, 131]], ["courtyard", "Courtyards", [180, 90, 200]], ["fab", "Fab layer", [140, 150, 170]],
      ["space", "Routing space", [120, 190, 255]]);
    for (const [k, label, c] of items) {
      if (this.vis[k] === undefined) this.vis[k] = true;                 // an inner layer, on until it is turned off
      const el = h("div.lrow" + (this.vis[k] ? ".on" : ""), { onclick: () => {
        this.vis[k] = !this.vis[k]; el.classList.toggle("on", this.vis[k]); clear(eye).appendChild(icon(this.vis[k] ? "eye" : "eye-off", 13));
        if (k === "flags") this.flagLayer.render();
        if (k === "space") { if (this.vis.space && !this.space) this.loadSpace(); this.renderLayers(); }
        this.dirty();
      } }, h("i.sw", { style: { background: rgba(c) } }), h("span", label));
      const eye = h("span.eye", icon(this.vis[k] ? "eye" : "eye-off", 13));
      el.appendChild(eye);
      this.layerBox.appendChild(el);
    }
    if (this.vis.space) this.layerBox.appendChild(this.spaceLegend());
  }

  // ------------------------------------------------------------------ routing space: where tracks fit, and why not
  async loadSpace() {
    if (this.spaceLoading) return;
    this.spaceLoading = true;
    try { this.space = await api(`/api/projects/${encodeURIComponent(this.pid)}/board/space`); } catch (e) { this.space = { error: e.message }; }
    this.spaceLoading = false;
    if (this.panel === "layers") this.renderLayers();
    this.dirty();
  }

  spaceLegend() {
    const S = this.space;
    const box = h("div.sp-box");
    if (!S) { box.appendChild(h("div.pl-empty", "Measuring the routing space…")); return box; }
    if (S.error) { box.appendChild(h("div.pl-empty", S.error)); return box; }
    box.appendChild(h("div.sp-legend", [["ok", "room"], ["tight", "tight"], ["full", "full"], ["over", "over"]].map(([k, t]) =>
      h("span.sp-li", h("i.sp-k." + k), t))));
    box.appendChild(h("div.sp-sub", `${S.links} connection${S.links === 1 ? "" : "s"} to route; ${S.track}/${S.clearance} mm ${S.class} tracks. Hover the board: what keeps a track out.`));
    for (const hot of S.hot || []) box.appendChild(h("div.sp-hot", { onclick: () => this.flyTo(padBox(hot.box, 3), 380, 0.7), "data-tip": "Show it" },
      icon("triangle-alert", 12), h("span", hot.text)));
    if (S.links && !(S.hot || []).length) box.appendChild(h("div.sp-sub", "Nowhere asked for more tracks than fit."));
    return box;
  }

  drawSpace(c, px) {
    const S = this.space;
    if (!S || S.error || !S.ratio) return;
    const k = S.cell;
    for (let j = 0; j < S.ny; j++) {
      const row = S.ratio[j], cap = S.capacity[j];
      for (let i = 0; i < S.nx; i++) {
        const r = row[i];
        if (cap[i] < 0 || r < 0.5) continue;
        c.fillStyle = r >= 1.2 ? "rgba(240,90,80,.42)" : r >= 0.9 ? "rgba(245,150,60,.34)" : "rgba(235,200,80,.22)";
        c.fillRect(S.x0 + i * k, S.y0 + j * k, k, k);
      }
    }
    c.setLineDash([4 * px, 3 * px]); c.lineWidth = 1.4 * px; c.strokeStyle = "rgba(255,120,100,.95)";
    for (const hot of S.hot || []) { const b = hot.box; c.strokeRect(b[0], b[1], b[2] - b[0], b[3] - b[1]); }
    c.setLineDash([]);
  }

  // what keeps a track off this point (the active layer: the one shown alone, else the side looked at)
  whyAt(px, py, x, y) {
    const layer = this.solo || (this.side === "F" ? "F.Cu" : "B.Cu");
    const key = `${layer}:${x.toFixed(1)}:${y.toFixed(1)}`;
    const show = (r) => {
      if (!this.vis.space || this.whyKey !== key) return;
      const S = this.space;
      let html = `<b>${esc(layer)}</b> · ${r.free ? "a track fits" : "no track"}<br>`;
      html += (r.reasons || []).filter((q) => q.kind !== "info" || r.free).slice(0, 4).map((q) => `<span class="k">${esc(q.text)}</span>`).join("<br>") || `<span class="k">${esc(r.text)}</span>`;
      if (S && S.ratio) {
        const i = Math.floor((x - S.x0) / S.cell), j = Math.floor((y - S.y0) / S.cell);
        if (j >= 0 && j < S.ny && i >= 0 && i < S.nx && S.capacity[j][i] >= 0 && S.demand[j][i] > 0.05)
          html += `<br><span class="k">here: about ${S.demand[j][i].toFixed(1)} tracks wanted, room for ${S.capacity[j][i].toFixed(1)}</span>`;
      }
      this.tip.innerHTML = html;
      this.tip.style.display = "block";
      this.tip.style.left = Math.min(px + 16, this.w - 280) + "px";
      this.tip.style.top = Math.min(py + 14, this.h - 100) + "px";
    };
    this.whyKey = key;
    if (this.whyCache.has(key)) { show(this.whyCache.get(key)); return; }
    clearTimeout(this.whyT);
    this.whyT = setTimeout(async () => {
      try {
        const r = await api(`/api/projects/${encodeURIComponent(this.pid)}/board/why?x=${x.toFixed(2)}&y=${y.toFixed(2)}&layer=${encodeURIComponent(layer)}`);
        if (this.whyCache.size > 400) this.whyCache.clear();
        this.whyCache.set(key, r);
        show(r);
      } catch { /* the board is changing */ }
    }, 140);
  }

  // ------------------------------------------------------------------ placement: the score, the stages, why each part is here
  async loadPlacement(force) {
    if (this.placementLoading || (!force && this.placement)) return this.placement;
    this.placementLoading = true;
    try { this.placement = await api(`/api/projects/${encodeURIComponent(this.pid)}/placement`); } catch { this.placement = null; }
    this.placementLoading = false;
    if (this.panel === "placement") this.renderLayers();
    return this.placement;
  }

  placementPanel() {
    const box = this.layerBox, P = this.placement;
    if (!P) { box.appendChild(h("div.pl-empty", "Reading the placement…")); this.loadPlacement(); return; }
    if (!P.plan) { box.appendChild(h("div.pl-empty", "No board yet.")); return; }
    const sc = P.score || {};
    box.appendChild(h("div.pl-score", h("b", sc.total == null ? "–" : String(sc.total)), h("span", "placement score"),
      h("button.tbtn", { "data-tip": "Measure again", onclick: () => { this.placement = null; this.loadPlacement(true); } }, icon("refresh-cw", 12))));
    for (const p of sc.parts || []) box.appendChild(h("div.pl-part", { "data-tip": p.detail },
      h("span.pl-n", p.name), h("span.pl-bar", h("i" + (p.score >= 80 ? ".ok" : p.score >= 50 ? ".warn" : ".bad"), { style: { width: p.score + "%" } })), h("span.pl-v", String(p.score))));
    // why the picked part is here, and constraints to add for it
    const refs = [...this.sel];
    if (refs.length) {
      const one = refs.length === 1 ? refs[0] : null, why = one && P.plan.parts[one];
      const sec = h("div.pl-why", h("div.pl-h", icon("info", 12), one ? `Why ${one} is here` : `${refs.length} parts picked`),
        one ? h("div.pl-t", why ? why.why : "No reason recorded yet.") : null,
        h("div.pl-add", one ? h("button.btn.sm", { onclick: () => this.addConstraint("near", one) }, "Keep near…") : null,
          one ? h("button.btn.sm", { onclick: () => this.addConstraint("edge", one) }, "At the edge") : null,
          one ? h("button.btn.sm", { onclick: () => this.addConstraint("away", one) }, "Keep away…") : null,
          refs.length > 1 ? h("button.btn.sm", { onclick: () => this.addConstraint("together", null, refs) }, "Keep together") : null));
      box.appendChild(sec);
    }
    box.appendChild(h("div.pl-h", icon("list-checks", 12), "Stages"));
    for (const st of P.stages || []) box.appendChild(h("div.pl-stage" + (st.done ? ".done" : ""), icon(st.done ? "circle-check" : "circle", 12), h("span", st.text[0].toUpperCase() + st.text.slice(1))));
    box.appendChild(h("div.pl-h", icon("ruler", 12), `Constraints (${(P.constraints || []).length})`));
    if (!(P.constraints || []).length) box.appendChild(h("div.pl-empty", "Pick a part to keep it near a pin, at the edge or away from others."));
    for (const e of P.constraints || []) {
      const c = e.constraint;
      box.appendChild(h("div.pl-c" + (e.ok === false ? ".bad" : e.ok ? ".ok" : ""), icon(e.ok === false ? "circle-x" : e.ok ? "circle-check" : "circle", 12),
        h("span.grow", e.text), h("span.pl-by", c.by === "user" ? "you" : "Claude"),
        c.by === "user" ? h("button.tbtn", { "data-tip": "Drop it", onclick: () => this.dropConstraint(c.id) }, icon("x", 11)) : null));
    }
  }

  async addConstraint(kind, ref, refs) {
    let c = { kind, ref };
    if (kind === "near") {
      const to = await promptDialog({ title: `Keep ${ref} near…`, label: "A part, or a pin (U3.7)", placeholder: "U3.7", ok: "Next" });
      if (!to) return;
      const mm = await promptDialog({ title: `${ref} within how far of ${to}?`, label: "Millimetres", value: "3", ok: "Keep it" });
      if (mm === null) return;
      c = { kind, ref, to: to.trim(), max_mm: parseFloat(mm) || 3 };
    } else if (kind === "away") {
      const from = await promptDialog({ title: `Keep ${ref} away from…`, label: "Parts, comma separated", placeholder: "U5, L1", ok: "Next" });
      if (!from) return;
      const mm = await promptDialog({ title: `How far from ${from}?`, label: "Millimetres at least", value: "5", ok: "Keep it" });
      if (mm === null) return;
      c = { kind, ref, from: from.split(/[\s,]+/).filter(Boolean), min_mm: parseFloat(mm) || 5 };
    } else if (kind === "edge") c = { kind, ref, edge: "any", max_mm: 1 };
    else if (kind === "together") c = { kind, refs, max_mm: 10 };
    try {
      await api(`/api/projects/${encodeURIComponent(this.pid)}/placement`, { body: { action: "add", constraint: c } });
      toast("Kept: Claude places around it", "ok", 3000);
      this.placement = null; this.loadPlacement(true);
    } catch (e) { toast(e.message, "error"); }
  }

  async dropConstraint(id) {
    try { await api(`/api/projects/${encodeURIComponent(this.pid)}/placement`, { body: { action: "remove", id } }); this.placement = null; this.loadPlacement(true); }
    catch (e) { toast(e.message, "error"); }
  }

  // ------------------------------------------------------------------ routing: which nets the router takes, which keep rules, which are left for you
  async loadRouting(force) {
    if (this.routingLoading) { if (force) this.routingAgain = true; return this.routing; }   // read again once this one ends
    if (!force && this.routing) return this.routing;
    this.routingLoading = true;
    this.routingAgain = false;
    const P = `/api/projects/${encodeURIComponent(this.pid)}`;
    try {
      const [r, e, g, pr] = await Promise.all([api(`${P}/routing`), api(`${P}/escape`).catch(() => null), api(`${P}/regions`).catch(() => null),
        api(`${P}/pairs`).catch(() => null)]);
      this.routing = { ...r, escape: e, regions: g ? g.regions : [], regionKinds: g ? g.kinds : {}, pairs: pr ? pr.pairs : [] };
    } catch (e) { this.routing = { error: e.message }; }
    this.routingLoading = false;
    if (this.routingAgain) return this.loadRouting(true);   // a change came in while it was reading: what it read is old
    this.redesign = null;
    if (this.routing.report_at && (this.routing.nets || []).some((n) => n.status === "unrouted")) {
      api(`${P}/redesign`).then((d) => { this.redesign = d; if (this.panel === "routing") this.renderLayers(); }).catch(() => {});
    }
    if (this.panel === "routing") this.renderLayers();
    return this.routing;
  }

  // a route left nets open: the design changes that would get it routed, cheapest first (tw.redesign)
  redesignPanel(box) {
    const D = this.redesign;
    if (!D || !D.open || (!(D.changes || []).length && !D.stop)) return;
    const COST = { free: ["ok", "Free"], time: ["", "Takes time"], board: ["warn", "Costs more"], fab: ["bad", "Fab option"] };
    const card = h("div.dn-rb.rd-card", { "data-verdict": D.stop ? "impossible" : "tight" },
      h("div.rt-line", icon("git-branch", 12), h("b.grow", D.open > 1 ? `${D.open} nets left open: what would get them routed` : "1 net left open: what would get it routed")),
      D.stop ? h("div.dn-lines", h("div", D.lines[D.lines.length - 1])) : null);
    for (const c of D.changes.slice(0, 8)) {
      const tag = COST[c.cost] || ["", c.cost];
      const act = c.id === "pins" && c.auto
        ? h("button.btn.sm.primary", { onclick: (e) => this.movePins(e.currentTarget) }, "Move pins…")
        : h("button.btn.sm", { "data-tip": c.ask ? "Writes the request to Claude for you to send: it changes what the board costs or how it is made" : "Writes the request to Claude for you to send",
            onclick: () => this.ws.ask(`${c.ask ? "Go ahead with this change" : "Make this change"}: ${c.title} (${c.detail}) Then route the board again.`) }, "Ask Claude");
      card.appendChild(h("div.rd-row", { "data-change": c.id },
        h("div.rt-line", h("b.grow", c.title), h("span.dn-tag." + tag[0], tag[1])),
        h("div.rd-detail", c.detail),
        c.moves && c.moves.length ? h("div.rd-moves", c.moves.slice(0, 8).map((m) => h("div", m))) : null,
        h("div.pl-add", act)));
    }
    box.appendChild(card);
  }

  // GPIO moved to the pins that face their parts (tw.gpioswap): the proposal, then (if the user agrees) the schematic
  // drawn again on the new pins, the board updated and the moved nets unrouted
  async movePins(b) {
    if (b) b.disabled = true;
    const P = `/api/projects/${encodeURIComponent(this.pid)}/pins`;
    let pl;
    try { pl = await api(`${P}?kind=gpio`); }
    catch (e) { toast(e.message, "error"); if (b) b.disabled = false; return; }
    if (b) b.disabled = false;
    if (!pl.moves.length) { toast(pl.lines[0] || "Nothing to move", "info", 5000); return; }
    const ok = await confirmDialog({ title: "Move these GPIO lines?", ok: "Move them",
      text: `${pl.lines[0]}.\n\n${pl.lines.slice(1, 40).join("\n")}\n\nThe schematic is drawn again on the new pins and the board updated; the moved nets are unrouted. Your firmware's pin map changes (docs/pin-plan.md lists every move).` });
    if (!ok) return;
    toast("Drawing the schematic on the new pins…", "info", 4000);
    try {
      const r = await api(P, { body: { kind: "gpio" } });
      toast(`${r.moves} GPIO lines moved. Route the board again to connect them.`, "ok", 7000);
    } catch (e) { toast(e.message, "error"); }
    this.routing = null; this.loadRouting(true);
  }

  routingPanel() {
    const box = this.layerBox, R = this.routing;
    if (!R) { box.appendChild(h("div.pl-empty", "Reading the routing plan…")); this.loadRouting(); return; }
    if (R.error) { box.appendChild(h("div.pl-empty", R.error)); return; }
    if (!R.nets.length) { box.appendChild(h("div.pl-empty", "No schematic yet.")); return; }
    const cur = (R.presets || []).find((p) => p.id === R.preset);
    box.appendChild(h("div.rt-head", h("span", "Router"),
      h("select.rt-preset", { onchange: (e) => this.setRouting({ preset: e.target.value }), "data-tip": "How the router weighs vias against length and corners" },
        (R.presets || []).map((p) => h("option", { value: p.id, selected: p.id === R.preset }, p.label))),
      h("button.tbtn", { "data-tip": "Read again", onclick: () => { this.routing = null; this.loadRouting(true); } }, icon("refresh-cw", 12))));
    if (cur) box.appendChild(h("div.rt-why", cur.why));
    const mins = [5, 10, 20, 30, 60];
    box.appendChild(h("div.rt-head", h("span", "Time limit"),
      h("select.rt-preset", { onchange: (e) => this.setRouting({ minutes: e.target.value ? Number(e.target.value) : null }), "data-tip": "A route ends by then with what it has, and says what is left open and what would help" },
        h("option", { value: "", selected: !R.minutes }, `Automatic (${R.auto_minutes || 5} min)`),
        mins.map((m) => h("option", { value: m, selected: R.minutes === m }, `${m} min`)))));
    this.redesignPanel(box);
    this.densePanel(box, R.escape);
    if ((R.crowded || []).length) {                    // where the last route's plan asked more of a channel than it holds
      box.appendChild(h("div.dn-rb", { "data-verdict": "tight" },
        h("div.rt-line", icon("triangle-alert", 12), h("b.grow", "Where the last route ran short of room")),
        h("div.dn-lines", R.crowded.map((c) => h("div", { style: "cursor:pointer", onclick: () => this.flyTo([c.at[0] - 3, c.at[1] - 3, c.at[0] + 3, c.at[1] + 3], 400, 0.6) },
          `(${c.at[0].toFixed(0)}, ${c.at[1].toFixed(0)}) mm on ${c.layer.replace(".Cu", "")}` + (c.parts.length ? `, by ${c.parts.slice(0, 4).join(", ")}` : "")))),
        h("div.dn-lines.dn-fix", h("div", "Room there (a part moved, or a layer more) lets the rest of the nets through."))));
    }
    this.pairsPanel(box, R.pairs || []);
    this.candidatesPanel(box);
    const GROUPS = [["hand", "By hand", "pencil", "The router leaves these for you; each keeps the rules under it"],
      ["guided", "With rules", "route", "Routed first, keeping their rules"], ["auto", "Auto", "zap", "The router takes these as it finds them"]];
    this.rtOpen = this.rtOpen || {};
    for (const [mode, title, ic, tip] of GROUPS) {
      const rows = R.nets.filter((n) => n.mode === mode);
      if (!rows.length) continue;
      const open = this.rtOpen[mode] ?? (mode !== "auto" || rows.length <= 12);
      const done = rows.filter((n) => n.status === "routed").length;
      box.appendChild(h("div.pl-h.rt-gh", { "data-tip": tip, "data-mode": mode, onclick: () => { this.rtOpen[mode] = !open; this.renderLayers(); } },
        icon(open ? "chevron-down" : "chevron-right", 12), icon(ic, 12), h("span.grow", `${title} (${rows.length})`),
        R.nets.some((n) => n.status !== "no board") ? h("span.rt-count", `${done} routed`) : null));
      if (!open) continue;
      for (const n of rows.slice(0, 120)) box.appendChild(this.routingRow(n));
      if (rows.length > 120) box.appendChild(h("div.pl-empty", `and ${rows.length - 120} more`));
    }
    this.regionsPanel(box, R.regions || []);
  }

  // dense parts: can the board be routed, how each part gets its pins out (breakout, the pin plan), and HDI (off unless
  // the user turns it on)
  densePanel(box, E) {
    if (!E) return;
    const parts = (E.parts || []).filter((p) => p.kind === "array" || !p.ok);
    const H = E.hdi || {};
    const RB = E.routability;
    if (RB && RB.verdict && RB.verdict !== "unknown") {
      const tag = { fine: ["ok", "Routable"], tight: ["warn", "Tight"], impossible: ["bad", "Not routable as it is"] }[RB.verdict] || ["", RB.verdict];
      box.appendChild(h("div.dn-rb", { "data-verdict": RB.verdict },
        h("div.rt-line", icon("gauge", 12), h("b.grow", "Room to route"), h("span.dn-tag." + tag[0], tag[1])),
        h("div.dn-lines", (RB.lines || []).map((l) => h("div", l[0].toUpperCase() + l.slice(1)))),
        (RB.fixes || []).length ? h("div.dn-lines.dn-fix", RB.fixes.map((l) => h("div", "Fix: " + l))) : null));
    }
    if (!parts.length && !H.on) return;
    box.appendChild(h("div.pl-h", icon("waypoints", 12), "Dense parts"));
    const BO = E.breakout || [];
    if (parts.some((p) => p.kind === "array")) {
      const did = BO.filter((x) => x.kind === "array");
      box.appendChild(h("div.dn-bo",
        did.length ? h("div.dn-lines", did.map((x) => h("div", `${x.ref}: ${x.escaped} of ${(x.signals || 0) - (x.under || 0)} signal balls out` +
          (x.by_layer ? ` (${Object.entries(x.by_layer).map(([l, n]) => `${l.replace(".Cu", "")} ${n}`).join(", ")})` : "") +
          (x.left ? `, ${x.left} with nowhere to go` : "")))) : null,
        h("div.pl-add",
          h("button.btn.sm" + (did.length ? "" : ".primary"), { "data-tip": "Move the parts under each BGA off its via spots, put a via on every ball that needs one, and bring each signal ball out to the edge of its ball field on its layer. The router then starts from those ends.",
            onclick: (e) => this.breakOut(e.currentTarget) }, did.length ? "Break out again" : "Break out"),
          h("button.btn.sm", { "data-tip": "On a breakout board: the free GPIO on the connector pins that lie the way they leave the chip, so they run side by side",
            onclick: (e) => this.pinPlan(e.currentTarget) }, "Pin plan…"))));
    }
    for (const p of parts) {
      const state = !p.method ? ["bad", "Needs HDI"] : p.need > p.have ? ["warn", `Needs ${p.need} signal layers`] : ["ok", p.method === "top" ? "Escapes on top" : "Fits"];
      const done = p.vias_under > 0;
      box.appendChild(h("div.dn-part", { "data-ref": p.ref },
        h("div.rt-line", h("b.grow", `${p.ref}`), h("span.dn-tag." + state[0], state[1])),
        h("div.dn-lines", (p.lines || []).slice(1).map((l) => h("div", l[0].toUpperCase() + l.slice(1)))),
        p.method && p.method !== "top" ? h("div.pl-add",
          done ? h("span.dn-done", icon("circle-check", 12), `${p.vias_under} vias under it`) : null,
          h("button.btn.sm" + (done ? "" : ".primary"), { onclick: (e) => this.fanOut(p.ref, p.method, e.currentTarget) },
            done ? "Fan out the rest" : `Fan out (${p.method})`)) : null));
    }
    box.appendChild(h("div.dn-hdi",
      h("div.rt-line", icon("layers", 12), h("span.grow", E.hdi_text || "HDI off"),
        H.on ? h("button.btn.sm", { onclick: () => this.setHdi({ on: false }) }, "Turn off")
          : h("button.btn.sm", { onclick: () => this.turnOnHdi() }, "Turn on…")),
      H.on ? h("div.dn-opts", [["via_in_pad", "Vias in pads"], ["microvias", "Microvias"], ["blind", "Blind vias"]].map(([k, t]) =>
        h("label.dn-opt", h("input", { type: "checkbox", checked: !!H[k], onchange: (e) => this.setHdi({ [k]: e.target.checked }) }), t))) : null));
  }

  // several ways to route the board, side by side: each routed in a copy (the board is not touched), judged the same
  // way, with a picture of its copper; Use this makes it the board's routing (one undo step)
  async loadCandidates(force) {
    if (this.cands && !force) return this.cands;
    try { this.cands = await api(`/api/projects/${encodeURIComponent(this.pid)}/route/candidates`); } catch (e) { this.cands = { candidates: [], error: e.message }; }
    if (this.panel === "routing") this.renderLayers();
    return this.cands;
  }

  candidatesPanel(box) {
    const C = this.cands;
    if (!C) { this.loadCandidates(); return; }
    const busy = C.busy || (C.running || []).length > 0;
    box.appendChild(h("div.pl-h", icon("git-branch", 12), h("span.grow", "Ways to route"),
      h("button.btn.sm" + (C.candidates.length ? "" : ".primary"), { disabled: busy,
        "data-tip": "Route copies of the board several ways (planned, few vias, dense, Freerouting) and compare them. The board itself is not touched until you choose one.",
        onclick: (e) => this.tryWays(e.currentTarget) }, busy ? "Routing…" : C.candidates.length ? "Try again" : "Try several ways")));
    if (busy) box.appendChild(h("div.rt-why", `Routing ${(C.running || []).length} more; each takes up to ten minutes. You can keep working.`));
    const P = `/api/projects/${encodeURIComponent(this.pid)}/route/candidates`;
    const best = C.candidates.filter((c) => !c.error).sort((a, b) => (a.open - b.open) || (a.copper_errors - b.copper_errors) || (a.vias - b.vias))[0];
    for (const c of C.candidates) {
      const stats = c.error ? c.error : [`${c.open === 0 ? "all nets routed" : `${c.open} open`}`, c.copper_errors ? `${c.copper_errors} DRC errors` : null,
        `${c.vias} vias`, `${Math.round(c.length_mm)} mm`, c.bends_per_10mm != null ? `${c.bends_per_10mm} corners / 10 mm` : null, `${Math.round(c.seconds)} s`].filter(Boolean).join(" · ");
      box.appendChild(h("div.cand" + (c === best ? ".best" : ""), { "data-id": c.id },
        c.picture ? h("img.cand-pic", { src: `${P}/${c.id}/copper.svg?t=${encodeURIComponent(C.at || "")}`, alt: "" }) : null,
        h("div.cand-txt", h("div.rt-line", h("b.grow", c.label), c === best ? h("span.dn-tag.ok", "Best") : null),
          h("div.rt-why", c.why), h("div.cand-stats", stats)),
        c.error ? null : h("button.btn.sm", { onclick: (e) => this.takeWay(c, e.currentTarget) }, "Use this")));
    }
  }

  async tryWays(b) {
    if (b) b.disabled = true;
    try { await api(`/api/projects/${encodeURIComponent(this.pid)}/route/candidates`, { body: {} }); toast("Routing copies of the board several ways", "info", 4000); }
    catch (e) { toast(e.message, "error"); }
    this.loadCandidates(true);
  }

  async takeWay(c, b) {
    if (b) b.disabled = true;
    try {
      await api(`/api/projects/${encodeURIComponent(this.pid)}/route/candidates/${c.id}/take`, { body: {} });
      toast(`The board now has the ${c.label} routing (Undo puts it back)`, "ok", 6000);
    } catch (e) { toast(e.message, "error"); if (b) b.disabled = false; }
  }

  // pairs: each one's halves, the skew and the budget the checks hold it to; Tune brings the ones over it within
  pairsPanel(box, pairs) {
    if (!pairs.length) return;
    const over = pairs.filter((p) => p.ok === false).length;
    box.appendChild(h("div.pl-h", icon("activity", 12), h("span.grow", `Pairs (${pairs.length})`),
      over ? h("button.btn.sm", { "data-tip": "Meanders on the shorter halves, to within each pair's budget", onclick: (e) => this.tuneAll(e.currentTarget) }, `Tune ${over}`) : null));
    for (const p of pairs.slice(0, 40)) {
      const nm = `${p.p.split("/").pop()} / ${p.n.split("/").pop()}`;
      const st = p.ok == null ? ["", "not routed"] : p.ok ? ["ok", `${p.skew.toFixed(2)} of ${+p.budget.toFixed(3)} mm`] : ["bad", `${p.skew.toFixed(2)} of ${+p.budget.toFixed(3)} mm`];
      box.appendChild(h("div.lnrow.pr-row", { "data-tip": `${p.length_p.toFixed(2)} mm and ${p.length_n.toFixed(2)} mm; allowed ${+p.budget.toFixed(3)} mm (${p.why})`,
        onclick: () => this.setSpot(p.p, true) }, h("span.grow.ellipsis", nm), h("span.pr-st." + (st[0] || "na"), st[1])));
    }
  }

  async tuneAll(b) {
    if (b) b.disabled = true;
    try {
      const r = await api(`/api/projects/${encodeURIComponent(this.pid)}/tune`, { body: {} });
      toast(r.tuned.length ? `Tuned ${r.tuned.map((x) => x.net.split("/").pop()).join(", ")}` + (r.left.length ? `; ${r.left.length} without room` : "")
        : (r.left[0] || {}).why || "Nothing to tune", r.tuned.length ? "ok" : "info", 6000);
    } catch (e) { toast(e.message, "error"); }
    if (b) b.disabled = false;
    this.routing = null; this.loadRouting(true);
  }

  async breakOut(b) {
    if (b) b.disabled = true;
    try {
      const r = await api(`/api/projects/${encodeURIComponent(this.pid)}/breakout`, { body: { make_room: true } });
      const a = (r.parts || []).filter((x) => x.kind === "array");
      toast(a.map((x) => `${x.ref}: ${x.escaped} of ${(x.signals || 0) - (x.under || 0)} out`).join("; ") + (r.moved ? `; ${r.moved} parts under it moved` : ""), "ok", 6000);
    } catch (e) { toast(e.message, "error"); }
    if (b) b.disabled = false;
    this.routing = null; this.loadRouting(true);
  }

  // the pin plan: the proposal, then (if the user agrees) the schematic drawn again with it
  async pinPlan(b) {
    if (b) b.disabled = true;
    let pl;
    try { pl = await api(`/api/projects/${encodeURIComponent(this.pid)}/pins`); }
    catch (e) { toast(e.message, "error"); if (b) b.disabled = false; return; }
    if (b) b.disabled = false;
    if (!pl.moves.length) { toast(pl.lines[0] || "Nothing to move", "info", 5000); return; }
    const rows = pl.moves.slice(0, 60).map((m) => `${m.net.split("/").pop()}: ${m.ref} pin ${m.from} → ${m.to}`);
    const ok = await confirmDialog({ title: "Apply the pin plan?", ok: "Apply",
      text: `${pl.lines[0]}.\n\n${rows.join("\n")}${pl.moves.length > 60 ? `\n… and ${pl.moves.length - 60} more` : ""}\n\nThis changes the schematic and the connector pin map (docs/pin-plan.md lists every move).` });
    if (!ok) return;
    toast("Drawing the schematic with the pin plan…", "info", 4000);
    try {
      const r = await api(`/api/projects/${encodeURIComponent(this.pid)}/pins`, { body: {} });
      toast(`${r.moves} pins moved. ${r.schematic || ""}`, "ok", 6000);
    } catch (e) { toast(e.message, "error"); }
    this.routing = null; this.loadRouting(true);
  }

  async turnOnHdi() {
    const ok = await confirmDialog({ title: "Turn on HDI?", ok: "Turn on",
      text: "Vias in the pads (filled and capped) and laser microvias let dense parts get their pins out. The fab builds the board as HDI: it costs noticeably more, takes longer, and fewer fabs make it." });
    if (ok) this.setHdi({ on: true });
  }

  async setHdi(body) {
    try { const r = await api(`/api/projects/${encodeURIComponent(this.pid)}/hdi`, { body }); toast(r.text, "ok", 3000); }
    catch (e) { toast(e.message, "error"); }
    this.routing = null; this.loadRouting(true);
  }

  async fanOut(ref, method, b) {
    if (b) b.disabled = true;
    try {
      const r = await api(`/api/projects/${encodeURIComponent(this.pid)}/escape`, { body: { ref, method } });
      const s = r.summary || {};
      toast(s.note && !s.vias ? s.note : `${ref}: ${s.vias || 0} vias${s.stubs ? `, ${s.stubs} stubs` : ""}${s.note ? ". " + s.note : ""}`, s.vias ? "ok" : "info", 5000);
    } catch (e) { toast(e.message, "error"); }
    if (b) b.disabled = false;
    this.routing = null; this.loadRouting(true);
  }

  // regions: an area with its own rules (keep-out, no vias, finer tracks, more spacing)
  regionsPanel(box, regs) {
    box.appendChild(h("div.pl-h", icon("square-dashed", 12), h("span.grow", `Regions (${regs.length})`),
      h("button.tbtn", { "data-tip": "Draw a region on the board", onclick: () => this.setTool("region") }, icon("plus", 12))));
    if (!regs.length) box.appendChild(h("div.pl-empty", "Draw an area with its own rules: keep tracks out, no vias, finer tracks, more spacing."));
    for (const r of regs) box.appendChild(h("div.pl-c" + (r.on_board === false ? ".bad" : ""), { "data-region": r.name },
      icon("square-dashed", 12), h("span.grow.rg-name", { onclick: () => r.box && this.flyTo(padBox(r.box, 3), 380, 0.7) }, r.text),
      h("span.pl-by", r.by === "claude" ? "Claude" : "you"),
      h("button.tbtn", { "data-tip": "Remove it", onclick: () => this.removeRegion(r.name) }, icon("x", 11))));
  }

  regionDone(a, b) {
    const x0 = Math.min(a[0], b[0]), y0 = Math.min(a[1], b[1]), x1 = Math.max(a[0], b[0]), y1 = Math.max(a[1], b[1]);
    this.setTool("select");
    if (x1 - x0 < 0.5 || y1 - y0 < 0.5) return;
    const kinds = (this.routing && this.routing.regionKinds) || { keepout: "No tracks or vias", novias: "No vias", neck: "Finer tracks", spacing: "More spacing" };
    const name = h("input", { value: "", placeholder: "Antenna" });
    const kind = h("select", Object.entries(kinds).map(([k, t]) => h("option", { value: k }, t)));
    const track = h("input", { value: "0.1", style: { width: "80px" } }), clr = h("input", { value: "0.1", style: { width: "80px" } });
    const layers = h("select", h("option", { value: "" }, "Every copper layer"), (this.copper || []).map((l) => h("option", { value: l }, l)));
    const vals = h("div.field.rg-vals", h("label", "Track and clearance (mm)"), h("div.row", track, clr));
    const sync = () => {
      vals.style.display = kind.value === "neck" || kind.value === "spacing" ? "" : "none";
      track.style.display = kind.value === "neck" ? "" : "none";
      if (kind.value === "spacing" && clr.value === "0.1") clr.value = "0.6";
      if (kind.value === "neck" && clr.value === "0.6") clr.value = "0.1";
    };
    kind.addEventListener("change", sync); sync();
    let m;
    const save = async () => {
      const body = { name: name.value.trim(), kind: kind.value, polygon: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]].map((q) => q.map((v) => +v.toFixed(3))),
        layers: layers.value ? [layers.value] : null, track: +track.value, clearance: +clr.value };
      try { await api(`/api/projects/${encodeURIComponent(this.pid)}/regions`, { body }); m.close(); toast(`Region ${body.name} set`, "ok", 2500); }
      catch (e) { toast(e.message, "error"); return; }
      this.routing = null; this.loadRouting(true);
    };
    m = modal({ title: "A region with its own rules", cls: "narrow", sub: `${(x1 - x0).toFixed(1)} × ${(y1 - y0).toFixed(1)} mm`,
      body: [h("div.field", h("label", "Name"), name), h("div.field", h("label", "Rule"), kind), vals, h("div.field", h("label", "Layers"), layers)],
      actions: [h("button.btn", { onclick: () => m.close() }, "Cancel"), h("button.btn.primary", { onclick: save }, "Set the region")] });
    setTimeout(() => name.focus(), 40);
  }

  async removeRegion(name) {
    try { await api(`/api/projects/${encodeURIComponent(this.pid)}/regions`, { body: { remove: name } }); }
    catch (e) { toast(e.message, "error"); }
    this.routing = null; this.loadRouting(true);
  }

  routingRow(n) {
    const ST = { routed: ["circle-check", "ok", "Routed"], unrouted: ["circle", "", "Not routed yet"], failed: ["circle-x", "bad", "The router could not finish it"],
      hand: ["pencil", "", "Left for you"], "no board": ["circle", "", "No board yet"] };
    const st = n.note ? ["triangle-alert", "warn", n.note] : ST[n.status] || ST.unrouted;
    const facts = [n.length_mm != null ? `${n.length_mm} mm` : null, n.vias ? `${n.vias} via${n.vias > 1 ? "s" : ""}` : null].filter(Boolean).join(", ");
    const pick = h("select.rt-mode", { "data-tip": "Who routes it", onclick: (e) => e.stopPropagation(),
      onchange: (e) => this.setRouting({ net: n.net, mode: e.target.value === "rule" ? null : e.target.value }) },
      [["auto", "Auto"], ["guided", "With rules"], ["hand", "By hand"]].map(([v, t]) => h("option", { value: v, selected: v === n.mode }, t)),
      /^set by you/.test(n.why) ? h("option", { value: "rule" }, "As the rule says") : null);
    const known = (this.data && this.data.nets || []).includes(n.full);
    return h("div.rt-net" + (n.mode !== "auto" ? ".full" : ""), { "data-net": n.net },
      h("div.rt-line", h("span.rt-st." + st[1], { "data-tip": st[2] }, icon(st[0], 12)),
        h("span.rt-name.grow.ellipsis" + (known ? ".link" : ""), { "data-tip": known ? "Show it on the board" : n.why, onclick: known ? () => this.setSpot(n.full, true) : null }, n.net),
        facts ? h("span.rt-facts", facts) : null, pick),
      n.mode !== "auto" ? h("div.rt-reason", n.why[0].toUpperCase() + n.why.slice(1)) : null,
      n.mode !== "auto" && (n.rules || []).length ? h("div.rt-rules", n.rules.map((r) => h("span.rt-rule", r))) : null,
      n.layers && n.layers.length ? h("div.rt-layers", icon("layers", 11), h("span", "On " + n.layers.join(", ")),
        h("button.tbtn", { "data-tip": "Any layer", onclick: () => this.setRouting({ net: n.net, layers: null }) }, icon("x", 10)))
        : n.suggest && n.mode !== "auto" ? h("div.rt-layers.sug", icon("layers", 11), h("span", `Suggested: ${n.suggest.layers.join(", ")}, ${n.suggest.why}`),
          h("button.btn.xs", { onclick: () => this.setRouting({ net: n.net, layers: n.suggest.layers }) }, "Use")) : null,
      n.note || n.detail ? h("div.rt-note", n.note || n.detail) : null);
  }

  async setRouting(body) {
    try {
      await api(`/api/projects/${encodeURIComponent(this.pid)}/routing`, { body });
      toast("minutes" in body ? (body.minutes ? `Routes end after ${body.minutes} min at most` : "Time limit set by the board's size") :
        body.preset ? "Router preset saved: the next route uses it" : "layers" in body ? `${body.net}: ${body.layers ? "on " + body.layers.join(", ") : "any layer"}` : `${body.net}: ${body.mode === "hand" ? "left for you" : body.mode === "guided" ? "routed with its rules" : body.mode === "auto" ? "left to the router" : "back to its rule"}`, "ok", 2600);
    } catch (e) { toast(e.message, "error"); }
    this.routing = null; this.loadRouting(true);
  }

  copperPanel() {
    const box = this.layerBox, d = this.data;
    if (!d || !this.pours) return;
    const short = (n) => (n || "no net").split("/").pop();
    const col = (n) => rgba(this.netColor[n] || [120, 124, 134]);
    box.appendChild(h("div.lsec", "Layer"));
    box.appendChild(h("div.lchips", [null, ...this.copper].map((l) => h("button.lchip" + (this.solo === l ? ".on" : ""),
      { onclick: () => { this.solo = l; this.renderLayers(); this.dirty(); }, "data-tip": l ? `Only ${l}` : "Every copper layer" },
      l ? h("i", { style: { background: rgba(COL[l] || [160, 160, 160]) } }) : null, l ? l.replace(".Cu", "") : "All"))));
    if (this.spot) {
      const s = this.stats(this.spot), pi = this.pairInfo(this.spot);
      const rows = this.copper.filter((l) => s.tracks[l] || s.pour[l]).map((l) => h("div.srow3", h("span.k", l),
        h("span", [s.tracks[l] ? `${s.tracks[l].toFixed(1)} mm` : null, s.pour[l] ? `pour ${Math.round(s.pour[l])} mm²` : null].filter(Boolean).join(" · "))));
      box.appendChild(h("div.spotcard",
        h("div.row", h("i.sw", { style: { background: col(this.spot) } }), h("b.grow.ellipsis", short(this.spot)),
          h("button.tbtn", { style: { height: "22px", minWidth: "22px", padding: 0 }, "data-tip": "Clear the spotlight", onclick: () => this.setSpot(null) }, icon("x", 12))),
        this.netKindOf(this.spot) ? h("div.tiny.nkind", netKindText(this.netKindOf(this.spot), short)) : null,
        pi ? h("div.pairtol", pi.mate && pi.routed ? h("div.tiny", `${short(this.spot)} ${pi.la.toFixed(2)} mm · ${short(pi.mate)} ${pi.lb.toFixed(2)} mm`) : null,
          h("div.tiny" + (pi.over ? ".over" : pi.routed && pi.tol != null ? ".ok" : ""), this.pairText(pi))) : null,
        h("div.tiny", { style: { color: "var(--hud-muted)", margin: "3px 0 6px" } }, `${s.pads} pads on ${s.parts.size} parts · ${s.vias} vias`),
        rows.length ? rows : h("div.tiny", { style: { color: "var(--hud-muted)" } }, "No tracks or pours yet"),
        h("div.row", { style: { marginTop: "8px", gap: "4px" } },
          h("button.tbtn", { "data-tip": "Flag net", onclick: () => {
            const b = this.netBox(this.spot);
            if (b) this.flags.create({ x: b[0], y: b[1], region: b, nets: [this.spot] });
          } }, icon("flag", 13), h("span", "Flag")))));
    }
    const isl = this.islands.filter((i) => !this.solo || i.layer === this.solo);
    if (isl.length) {
      box.appendChild(h("div.lwarn", { onclick: () => this.nextIsland(isl), "data-tip": "Pour islands with no connection. Click to step through." },
        icon("triangle-alert", 13), h("span.grow", `${isl.length} unconnected pour island${isl.length === 1 ? "" : "s"}`),
        h("span.eye", { onclick: (e) => { e.stopPropagation(); this.showIslands = !this.showIslands; this.renderLayers(); this.dirty(); } }, icon(this.showIslands ? "eye" : "eye-off", 13))));
    }
    const pours = this.pours.filter((p) => !this.solo || p.layer === this.solo);
    box.appendChild(h("div.lsec", `Pours ${pours.length ? "(" + pours.length + ")" : ""}`));
    if (!pours.length) box.appendChild(h("div.lempty", this.solo ? `No pours on ${this.solo}` : "No copper pours"));
    for (const p of pours.slice(0, 40)) box.appendChild(h("div.lnrow" + (this.spot === p.net ? ".on" : ""),
      { onclick: () => { this.setSpot(p.net); this.flyTo(padBox(p.bbox, 1), 380, 0.85); }, "data-tip": `${p.name ? "Zone " + p.name + " · " : ""}priority ${p.pri}` },
      h("i.sw", { style: { background: col(p.net) } }), h("span.grow.ellipsis", short(p.net)), h("span.lk", p.layer.replace(".Cu", "")), h("span.lk", `${Math.round(p.area)} mm²`)));
    box.appendChild(h("div.lsec", "Nets"));
    const q = h("input", { placeholder: "Filter nets", value: this.netQ, spellcheck: false, oninput: () => { this.netQ = q.value; drawNets(); } });
    box.appendChild(h("div.lsearch", icon("search", 12), q));
    const exact = this.netKinds || {};
    const byShort = {};                                   // the board may still carry the schematic's older names
    for (const [n, v] of Object.entries(exact)) if (!(short(n) in byShort)) byShort[short(n)] = v;
    const kinds = new Proxy({}, { get: (_, n) => exact[n] || byShort[short(n)], has: (_, n) => !!(exact[n] || byShort[short(n)]) });
    const kindOf = (n) => (kinds[n] || {}).kind || "signal";
    const KIND_F = [["all", "All"], ["power", "Power"], ["pair", "Pairs"], ["clock", "Clocks"], ["signal", "Signals"]];
    const filt = h("div.lchips.nkinds", KIND_F.map(([k, t]) => h("button.lchip" + ((this.netKind || "all") === k ? ".on" : ""),
      { onclick: () => { this.netKind = k; this.renderLayers(); }, "data-tip": k === "power" ? "Supplies and ground" : k === "pair" ? "Differential pairs" :
        k === "clock" ? "Clocks and fast lines" : k === "signal" ? "Everything else" : "Every net" }, t)));
    if (Object.keys(exact).length) box.appendChild(filt);
    const list = h("div");
    box.appendChild(list);
    const counts = {};
    for (const f of this.fps) for (const p of f.pads) if (p.net) counts[p.net] = (counts[p.net] || 0) + 1;
    const nets = Object.keys(counts).sort((a, b) => counts[b] - counts[a] || a.localeCompare(b));
    const keep = (n) => {
      const k = kindOf(n), want = this.netKind || "all";
      return want === "all" || k === want || (want === "power" && k === "ground") || (want === "clock" && k === "fast");
    };
    const tag = (n) => { const t = kinds[n]; return t && t.tag ? h("span.ntag." + t.kind, { "data-tip": netKindText(t, short) }, t.tag) : null; };
    const drawNets = () => {
      clear(list);
      const f = this.netQ.trim().toLowerCase();
      const shown = nets.filter((n) => (!f || short(n).toLowerCase().includes(f)) && keep(n));
      for (const n of shown.slice(0, 80)) list.appendChild(h("div.lnrow" + (this.spot === n ? ".on" : ""), { onclick: () => this.setSpot(this.spot === n ? null : n, true) },
        h("i.sw", { style: { background: col(n) } }), h("span.grow.ellipsis", short(n)), tag(n), h("span.lk", `${counts[n]} pad${counts[n] === 1 ? "" : "s"}`)));
      if (shown.length > 80) list.appendChild(h("div.lempty", `${shown.length - 80} more. Filter to narrow the list.`));
      if (!shown.length) list.appendChild(h("div.lempty", "No net matches"));
    };
    drawNets();
  }

  netKindOf(net) {
    const k = this.netKinds || {};
    if (k[net]) return k[net];
    const s = (net || "").split("/").pop();
    for (const [n, v] of Object.entries(k)) if (n.split("/").pop() === s) return v;
    return null;
  }

  netLength(net) {
    let L = 0;
    for (const t of this.data.tracks) if (t[6] === net) L += trackLength(t);
    return L;
  }

  // A differential pair's two halves measured against the skew budget hs.pairs holds them to, or null for other nets.
  // {mate, la, lb, skew, tol, why, routed, over}; tol null: a pair the checks do not length-match
  pairInfo(net) {
    const k = net ? this.netKindOf(net) : null;
    if (!k || k.kind !== "pair" || !k.pair || !this.data) return null;
    const s = String(k.pair).split("/").pop();
    const mate = (this.data.nets || []).find((n) => n === k.pair || n.split("/").pop() === s) || null;
    const la = this.netLength(net), lb = mate ? this.netLength(mate) : 0, skew = Math.abs(la - lb);
    const tol = k.skew_mm != null ? k.skew_mm : null;
    return { mate, la, lb, skew, tol, why: k.skew_why || "", routed: la > 0 && lb > 0, over: tol != null && la > 0 && lb > 0 && skew > tol + 1e-9 };
  }

  // the pair's skew and budget in a line: "Skew 0.08 mm, allowed 0.15 mm (MIPI)"
  pairText(pi) {
    if (!pi) return "";
    if (pi.tol == null) return pi.routed ? `Skew ${pi.skew.toFixed(2)} mm, no length budget (not a high-speed pair)` : "No length budget (not a high-speed pair)";
    const allowed = `${+pi.tol.toFixed(3)} mm${pi.why ? ` (${pi.why})` : ""}`;
    return pi.routed ? `Skew ${pi.skew.toFixed(2)} mm, allowed ${allowed}` : `Halves may differ by ${allowed}`;
  }

  netBox(net) {
    const pts = [];
    for (const t of this.data.tracks) if (t[6] === net) pts.push([t[0], t[1]], [t[2], t[3]]);
    for (const p of this.pours) if (p.net === net) pts.push([p.bbox[0], p.bbox[1]], [p.bbox[2], p.bbox[3]]);
    for (const f of this.fps) for (const p of f.pads) if (p.net === net) pts.push([p.x, p.y]);
    if (!pts.length) return null;
    return padBox([Math.min(...pts.map((q) => q[0])), Math.min(...pts.map((q) => q[1])), Math.max(...pts.map((q) => q[0])), Math.max(...pts.map((q) => q[1]))], 0.5);
  }

  nextIsland(list) {
    if (!list.length) return;
    this.islandI = ((this.islandI ?? -1) + 1) % list.length;
    const i = list[this.islandI];
    this.showIslands = true;
    this.flyTo(padBox(i.bbox, 2), 380, 0.6);
    this.flash.textContent = `Island ${this.islandI + 1} of ${list.length}: ${i.net.split("/").pop()} on ${i.layer}, ${i.area.toFixed(1)} mm², unconnected`;
    this.flash.style.display = "block";
    clearTimeout(this.flashT); this.flashT = setTimeout(() => this.flash.style.display = "none", 6000);
  }

  netAt(x, y) {
    const f = this.pickFp(x, y);
    if (f) { const p = this.pickPad(f, x, y); if (p && p.net) return p.net; }
    const t = this.pickTrack(x, y);
    if (t && t.net) return t.net;
    const p = this.pickPour(x, y);
    return p ? p.net : null;
  }

  // copper coloured by net, one layer or all, a net in the spotlight
  drawCopper(c, px) {
    const d = this.data, spot = this.spot;
    const layers = this.visibleCopper();
    const vis = new Set(layers), top = layers[layers.length - 1];
    const col = (n) => this.netColor[n] || [120, 124, 134];
    const a = (n, base) => spot ? (n === spot ? Math.min(1, base * 1.7 + 0.12) : base * 0.13) : base;
    for (const l of layers) {
      const front = l === top || !!this.solo;
      for (const [net, p] of Object.entries(this.zoneNetPaths[l] || {})) { c.fillStyle = rgba(col(net), a(net, front ? 0.36 : 0.15)); c.fill(p); }
      c.lineCap = "round"; c.lineJoin = "round";
      for (const tp of this.trackNetPaths) {
        if (tp.l !== l) continue;
        c.strokeStyle = rgba(col(tp.net), a(tp.net, front ? 0.95 : 0.45));
        c.lineWidth = tp.w;
        c.stroke(tp.p);
      }
    }
    for (const f of this.fps) this.withPose(c, f, () => {
      for (const p of f.pads) {
        const all = p.l.includes("*.Cu");
        if (!(all ? vis.size : p.l.some((x) => vis.has(x)))) continue;
        const onTop = all || p.l.includes(top);
        c.fillStyle = p.net ? rgba(col(p.net), a(p.net, onTop ? 0.95 : 0.45)) : "rgba(150,152,160,.45)";
        for (const pl of p.p) { c.beginPath(); polyCtx(c, pl); c.fill(); }
      }
    });
    if (this.vis.vias) {
      for (const v of d.vias) { c.fillStyle = rgba(col(v[4]), a(v[4], 0.95)); c.beginPath(); c.arc(v[0], v[1], v[2] / 2, 0, Math.PI * 2); c.fill(); }
      c.fillStyle = "#0b0d11";
      for (const v of d.vias) { c.beginPath(); c.arc(v[0], v[1], v[3] / 2, 0, Math.PI * 2); c.fill(); }
    }
    // the spotlit net's zone outlines, and the islands
    c.setLineDash([5 * px, 4 * px]);
    c.lineWidth = 1.2 * px;
    for (const p of this.pours) if (vis.has(p.layer) && (p.net === spot || this.solo)) {
      c.strokeStyle = rgba(col(p.net), p.net === spot ? 0.95 : 0.4);
      for (const o of p.outline) { c.beginPath(); polyCtx(c, o); c.stroke(); }
    }
    c.setLineDash([]);
    if (this.showIslands && this.islands.length) {
      if (!this.hatch) this.hatch = hatchPattern(c);
      this.hatch.setTransform(new DOMMatrix().scale(px));
      for (const i of this.islands) {
        if (!vis.has(i.layer)) continue;
        c.beginPath(); polyCtx(c, i.poly);
        c.fillStyle = this.hatch; c.fill();
        c.strokeStyle = "rgba(240,101,96,.95)"; c.lineWidth = 2 * px; c.stroke();
      }
    }
  }

  // net names on the pours big enough to read, in screen space
  drawPourLabels(c) {
    const S = this.scale, vis = new Set(this.visibleCopper());
    c.textAlign = "center"; c.textBaseline = "middle";
    c.font = "600 11px ui-sans-serif, -apple-system, sans-serif";
    const seen = new Set();
    for (const p of this.pours) {
      if (!vis.has(p.layer) || (this.spot && p.net !== this.spot)) continue;
      for (const pl of p.polys) {
        const bb = growBox([Infinity, Infinity, -Infinity, -Infinity], pl);
        if ((bb[2] - bb[0]) * S < 70 || (bb[3] - bb[1]) * S < 22) continue;
        let cx = (bb[0] + bb[2]) / 2, cy = (bb[1] + bb[3]) / 2;
        if (!inPoly(cx, cy, pl)) continue;
        const key = p.net + "|" + Math.round(cx * S / 80) + "|" + Math.round(cy * S / 40);
        if (seen.has(key)) continue;
        seen.add(key);
        const label = p.net.split("/").pop() + (this.solo ? "" : " · " + p.layer.replace(".Cu", ""));
        const sx = cx * S + this.ox, sy = cy * S + this.oy;
        const w = c.measureText(label).width + 12;
        c.fillStyle = "rgba(13,14,17,.78)"; roundRect(c, sx - w / 2, sy - 9, w, 18, 5); c.fill();
        c.fillStyle = rgba(this.netColor[p.net] || [200, 200, 200]); c.fillText(label, sx, sy);
      }
    }
  }

  // Net names on the copper once it is big enough to hold them, as KiCad and Altium show them: along each
  // track (repeated along long ones), inside each pad under its number, and on vias. The front layer is
  // named first (pads, vias, tracks); a lower layer's name never sits on the front layer's copper, and a
  // name that would run into one already drawn is left out.
  drawNetNames(c, copperMode) {
    const S = this.scale, d = this.data, dpr = this.dpr || 1, W = this.w || 1e5, H = this.h || 1e5;
    const order = this.side === "F" ? [...this.copper].reverse() : [...this.copper];
    const layers = copperMode ? this.visibleCopper() : order.filter((l) => this.layerOn(l));
    if (!layers.length) return;
    const front = layers[layers.length - 1];
    const padLayers = copperMode ? layers : layers.filter((l) => l === "F.Cu" || l === "B.Cu");
    const padFront = padLayers[padLayers.length - 1];
    const spot = copperMode ? this.spot : null;
    const name = (n) => n.startsWith("unconnected-") ? "NC" : n.split("/").pop();
    const bg = copperMode ? [20, 26, 23] : [22, 36, 27];
    const MIN = 7, MAX = 15;
    let font = "";
    if (!this.nnW) this.nnW = new Map();
    const wid = (t, bold) => {                        // text width per px of font size
      const k = (bold ? "\u0001" : "") + t;
      let w = this.nnW.get(k);
      if (w == null) { c.font = `${bold ? 700 : 600} 100px ${NN_FONT}`; font = ""; w = c.measureText(t).width / 100; this.nnW.set(k, w); }
      return w;
    };
    const ink = (rgb, alpha, ta) => {                 // dark text on light copper, white on dark
      const m = rgb.map((v, i) => v * alpha + bg[i] * (1 - alpha));
      return luminance(m) > 0.3 ? `rgba(14,16,20,${ta})` : `rgba(255,255,255,${ta})`;
    };
    // what is drawn so far (names, and the front copper once lower layers are named), as rotated boxes in a grid
    const grid = new Map(), CELL = 96;
    const cells = (b, fn) => {
      const r = b.r;
      for (let gx = Math.floor((b.x - r) / CELL); gx <= Math.floor((b.x + r) / CELL); gx++)
        for (let gy = Math.floor((b.y - r) / CELL); gy <= Math.floor((b.y + r) / CELL); gy++) if (fn(gx + "," + gy) === false) return false;
      return true;
    };
    const take = (b) => cells(b, (k) => { const q = grid.get(k); if (q) q.push(b); else grid.set(k, [b]); });
    const claim = (b) => {
      if (!cells(b, (k) => { const q = grid.get(k); if (q) for (const o of q) if (boxesMeet(b, o)) return false; })) return false;
      take(b);
      return true;
    };
    const box = (x, y, a, hw, hh) => ({ x, y, ux: Math.cos(a), uy: Math.sin(a), hw, hh, r: Math.hypot(hw, hh) });
    const put = (t, x, y, a, size, fill, bold, halo) => {
      const cs = Math.cos(a), sn = Math.sin(a);
      c.setTransform(dpr * cs, dpr * sn, -dpr * sn, dpr * cs, dpr * x, dpr * y);
      const f = `${bold ? 700 : 600} ${Math.round(size * 2) / 2}px ${NN_FONT}`;
      if (f !== font) { c.font = f; font = f; }
      if (halo) { c.lineWidth = 2.5; c.strokeStyle = "rgba(0,0,0,.75)"; c.strokeText(t, 0, 0); }
      c.fillStyle = fill; c.fillText(t, 0, 0);
    };
    const inView = (x, y, m) => x > -m && y > -m && x < W + m && y < H + m;
    c.textAlign = "center"; c.textBaseline = "middle";

    // the pads on screen, each with the layer it is named on
    const pads = [];
    for (const f of this.fps) {
      const pose = this.pose(f), dRot = pose ? pose.rot - f.a : 0;
      for (const p of f.pads) {
        const all = p.l.includes("*.Cu") || (p.l.includes("F.Cu") && p.l.includes("B.Cu"));
        const l = all || p.l.includes(padFront) ? padFront : p.l.find((x) => padLayers.includes(x));
        if (!l) continue;
        const pw = p.w * S, ph = p.h * S;
        const [x, y] = pose ? fwdPose(pose, f, p.x, p.y) : [p.x, p.y];
        const sx = x * S + this.ox, sy = y * S + this.oy;
        if (!inView(sx, sy, Math.max(pw, ph))) continue;
        pads.push({ p, l, pw, ph, sx, sy, rot: -(p.a + dRot) * Math.PI / 180 });
      }
    }
    // a pad: the number, and the net under it where there is room (else the net alone, else the number)
    const namePad = ({ p, l, pw, ph, sx, sy, rot }) => {
      if (spot && p.net !== spot) return;
      const lo = Math.max(pw, ph), sh = Math.min(pw, ph);
      if (sh < 8) return;
      const a = readable(rot + (pw >= ph ? 0 : Math.PI / 2));
      const room = p.s === "circle" || p.s === "oval" ? 0.72 : 0.84;
      const num = p.n || "", net = p.net ? name(p.net) : "";
      const wn = num ? wid(num, true) : 0, we = net ? wid(net) : 0;
      const onFront = l === padFront;
      const col = copperMode ? (p.net ? this.netColor[p.net] || [120, 124, 134] : [150, 152, 160]) : l === "B.Cu" ? COL.padB : COL.pad;
      const fill = ink(col, copperMode ? (onFront ? 0.95 : 0.45) : onFront ? 1 : 0.6, onFront ? 0.92 : 0.6);
      const s2 = Math.min(sh * 0.34, lo * room / Math.max(wn, we, 0.01), MAX);
      if (num && net && s2 >= MIN) {
        if (!claim(box(sx, sy, a, Math.max(wn, we) * s2 / 2, s2 * 1.1))) return;
        const dx = -Math.sin(a) * s2 * 0.56, dy = Math.cos(a) * s2 * 0.56;
        put(num, sx - dx, sy - dy, a, s2, fill, true);
        put(net, sx + dx, sy + dy, a, s2 * 0.92, fill, false);
        return;
      }
      const one = (w1) => { const s = Math.min(sh * 0.6, lo * room / w1, MAX); return s >= MIN ? s : 0; };
      let t = null, s1 = 0, bold = false;
      if (net && (s1 = one(we))) t = net;
      else if (num && (s1 = one(wn))) { t = num; bold = true; }
      if (t && claim(box(sx, sy, a, (bold ? wn : we) * s1 / 2, s1 * 0.6))) put(t, sx, sy, a, s1, fill, bold);
    };
    // the segments of a layer's tracks on screen: [ax, ay, bx, by, track]
    const segments = (l) => {
      const out = [];
      for (const t of d.tracks) {
        if (t[5] !== l) continue;
        const pts = t.length > 7 ? [t[0], t[1], t[7], t[8], t[2], t[3]] : [t[0], t[1], t[2], t[3]];
        for (let i = 0; i + 3 < pts.length; i += 2) {
          const ax = pts[i] * S + this.ox, ay = pts[i + 1] * S + this.oy, bx = pts[i + 2] * S + this.ox, by = pts[i + 3] * S + this.oy;
          if (Math.max(ax, bx) < -20 || Math.min(ax, bx) > W + 20 || Math.max(ay, by) < -20 || Math.min(ay, by) > H + 20) continue;
          out.push([ax, ay, bx, by, t]);
        }
      }
      return out;
    };
    // a layer's tracks: the net along each segment, repeated every few hundred pixels
    const nameTracks = (l) => {
      const onFront = l === front;
      for (const [ax, ay, bx, by, t] of segments(l)) {
        if (!t[6] || (spot && t[6] !== spot)) continue;
        const wpx = t[4] * S;
        if (wpx < 10) continue;
        const size = Math.min(wpx * 0.66, MAX), label = name(t[6]), tw = wid(label) * size;
        const L = Math.hypot(bx - ax, by - ay);
        if (L < tw + size * 1.6) continue;
        const col = copperMode ? this.netColor[t[6]] || [120, 124, 134] : COL[l] || [160, 160, 160];
        const fill = ink(col, copperMode ? (onFront || this.solo ? 0.95 : 0.45) : onFront ? 0.95 : 0.6, onFront ? 0.92 : 0.55);
        const a = readable(Math.atan2(by - ay, bx - ax));
        const n = Math.max(1, Math.floor(L / Math.max(tw * 4, 260)));
        for (let k = 0; k < n; k++) {
          const q = (k + 0.5) / n, x = ax + (bx - ax) * q, y = ay + (by - ay) * q;
          if (!inView(x, y, tw) || !claim(box(x, y, a, tw / 2 + 2, size * 0.55))) continue;
          put(label, x, y, a, size, fill, false);
        }
      }
    };

    // the front layer: its pads, the vias, its tracks
    for (const q of pads) if (q.l === padFront) namePad(q);
    if (this.vis.vias) for (const v of d.vias) {        // white with a dark edge: it sits over the drill and the ring
      if (!v[4] || (spot && v[4] !== spot)) continue;
      const dpx = v[2] * S;
      if (dpx < 24) continue;
      const sx = v[0] * S + this.ox, sy = v[1] * S + this.oy;
      if (!inView(sx, sy, dpx)) continue;
      const t = name(v[4]), w1 = wid(t);
      const s = Math.min(dpx * 0.3, dpx * 0.8 / w1, 13);
      if (s < MIN || !claim(box(sx, sy, 0, w1 * s / 2, s * 0.6))) continue;
      put(t, sx, sy, 0, s, "rgba(255,255,255,.95)", false, true);
    }
    nameTracks(front);
    const lower = layers.slice(0, -1).reverse();
    if (!lower.length && pads.every((q) => q.l === padFront)) return;
    // the lower layers, off the front layer's copper: its tracks (in short pieces) and its pads block them
    for (const [ax, ay, bx, by, t] of segments(front)) {
      const L = Math.hypot(bx - ax, by - ay), a = Math.atan2(by - ay, bx - ax), hw = t[4] * S / 2;
      const n = Math.max(1, Math.ceil(L / CELL));
      for (let k = 0; k < n; k++) {
        const q = (k + 0.5) / n;
        take(box(ax + (bx - ax) * q, ay + (by - ay) * q, a, L / n / 2 + hw, hw));
      }
    }
    for (const q of pads) if (q.l === padFront) take(box(q.sx, q.sy, q.rot, q.pw / 2, q.ph / 2));
    for (const q of pads) if (q.l !== padFront) namePad(q);
    for (const l of lower) nameTracks(l);
  }

  setSide() {
    this.side = this.side === "F" ? "B" : "F";
    this.sideBtn.lastChild.textContent = this.side === "F" ? "Top" : "Bottom";
    this.sideBtn.classList.toggle("on", this.side === "B");
    this.dirty();
  }

  // ------------------------------------------------------------------ drawing
  dirty() { if (!this.raf) this.raf = requestAnimationFrame(() => { this.raf = null; this.draw(); }); }

  draw() {
    const c = this.ctx, d = this.data;
    const dpr = this.dpr || 1;
    c.setTransform(1, 0, 0, 1, 0, 0);
    c.fillStyle = "#0c0d10";
    c.fillRect(0, 0, this.canvas.width, this.canvas.height);
    if (!d) return;
    this.drawGrid(c, dpr);
    const now = performance.now();
    let animating = false;
    for (const [ref, a] of Object.entries(this.anim)) {
      if (now - a.t0 < a.ms) animating = true;
      else {
        if (a.keep) this.override[ref] = { x: a.to.x, y: a.to.y, rot: a.to.rot };
        delete this.anim[ref];
      }
    }
    if (!animating && this.pendingReload && !Object.keys(this.anim).length && !this.drawing) { this.pendingReload = false; this.load(); }
    const S = this.scale;
    c.setTransform(S * dpr, 0, 0, S * dpr, this.ox * dpr, this.oy * dpr);
    const px = 1 / S;
    // board body
    c.save();
    c.shadowColor = "rgba(0,0,0,.55)"; c.shadowBlur = 26 * dpr; c.shadowOffsetY = 8 * dpr;
    c.fillStyle = "#13171e";                            // a neutral ground: the copper's colours stay clean on it
    c.fill(this.boardFill, "evenodd");
    c.restore();
    const copperMode = this.panel === "copper";
    if (copperMode) this.drawCopper(c, px);
    const order = copperMode ? [] : this.side === "F" ? [...this.copper].reverse() : [...this.copper];
    const top = order[order.length - 1];
    for (const l of order) {
      if (!this.layerOn(l)) continue;
      const col = COL[l] || [160, 160, 160];
      const front = l === top;
      const plane = l !== "F.Cu" && l !== "B.Cu" && this.layerRole(l).endsWith("plane");     // an inner plane: a faint wash
      if (this.vis.zones && this.zonePaths[l]) { c.fillStyle = rgba(col, plane ? 0.035 : front ? 0.17 : 0.07); c.fill(this.zonePaths[l]); }
      c.lineCap = "round"; c.lineJoin = "round";
      for (const tp of this.trackPaths) {
        if (tp.l !== l) continue;
        c.strokeStyle = rgba(col, front ? 1 : 0.5);
        c.lineWidth = tp.w;
        c.stroke(tp.p);
      }
      // pads of this side, drawn with its layer
      if (l === "F.Cu" || l === "B.Cu") {
        const onF = l === "F.Cu";
        for (const f of this.fps) this.drawFpPads(c, f, onF, front ? 1 : 0.6);
      }
    }
    // vias and holes
    if (this.vis.vias && !copperMode) {
      c.fillStyle = rgba(COL.via, 0.95);
      for (const v of d.vias) { c.beginPath(); c.arc(v[0], v[1], v[2] / 2, 0, Math.PI * 2); c.fill(); }
      c.fillStyle = "#0b0d11";
      for (const v of d.vias) { c.beginPath(); c.arc(v[0], v[1], v[3] / 2, 0, Math.PI * 2); c.fill(); }
    }
    c.fillStyle = "#0b0d11";
    for (const f of this.fps) this.withPose(c, f, () => { for (const [x, y, r] of f.holes) { c.beginPath(); c.arc(x, y, r, 0, Math.PI * 2); c.fill(); } });
    // rule areas
    if (this.vis.zones) {
      c.setLineDash([4 * px, 3 * px]);
      c.lineWidth = 1.2 * px;
      for (const r of this.rulePaths) { c.strokeStyle = r.z.name.startsWith("TW neck") ? "rgba(120,160,255,.35)" : "rgba(255,120,120,.5)"; c.stroke(r.p); }
      c.setLineDash([]);
    }
    // live routing overlay (glow)
    if (this.live.length) {
      c.lineCap = "round";
      for (const it of this.live) {
        if (it.t) {
          c.strokeStyle = it.t.layer === "B.Cu" ? "rgba(130,180,255,.95)" : "rgba(255,150,120,.95)";
          c.lineWidth = Math.max(it.t.w, 2 * px);
          c.beginPath(); c.moveTo(it.t.a[0], it.t.a[1]); c.lineTo(it.t.b[0], it.t.b[1]); c.stroke();
        } else if (it.v) {
          c.fillStyle = "rgba(255,255,255,.9)"; c.beginPath(); c.arc(it.v.x, it.v.y, it.v.d / 2, 0, Math.PI * 2); c.fill();
        }
      }
    }
    // net names on the copper big enough to hold them (screen space)
    if (this.vis.netnames) { c.save(); this.drawNetNames(c, copperMode); c.restore(); }
    // silk, fab, courtyards (faint over the copper inspector)
    const sk = copperMode ? 0.3 : 1;
    for (const f of this.fps) this.withPose(c, f, () => {
      if (this.vis.silk) {
        c.strokeStyle = rgba(COL.silkF, (this.side === "F" ? 0.85 : 0.35) * sk); c.lineWidth = 0.12; c.stroke(f.silkF);
        c.strokeStyle = rgba(COL.silkB, (this.side === "B" ? 0.85 : 0.3) * sk); c.stroke(f.silkB);
      }
      if (this.vis.fab) { c.strokeStyle = "rgba(140,150,170,.7)"; c.lineWidth = 0.08; c.stroke(f.fabP); }
      if (this.vis.courtyard) { c.strokeStyle = "rgba(190,100,210,.7)"; c.lineWidth = 0.05; c.stroke(f.cyP); }
    });
    if (this.vis.silk) {
      c.strokeStyle = rgba(COL.silkF, 0.85 * sk); c.lineWidth = 0.12; c.stroke(this.boardSilk.F);
      c.strokeStyle = rgba(COL.silkB, 0.35 * sk); c.stroke(this.boardSilk.B);
      if (!copperMode) this.drawSilkText(c);
    }
    // edge
    c.strokeStyle = rgba(COL.edge, 0.95); c.lineWidth = Math.max(0.1, 1.5 * px); c.stroke(this.edge);
    // what is still to connect: the ratsnest from the copper (its ends follow a part being moved), else the last DRC's
    const rats = d.ratsnest || d.unrouted;
    if (this.vis.unrouted && rats && rats.length) {
      const routing = this.ed.route && this.ed.route.net;
      const end = (x, y) => {
        const hit = this.padCentre && this.padCentre.get(`${x.toFixed(3)},${y.toFixed(3)}`);
        if (!hit) return [x, y];
        const p = this.pose(hit[0]);
        return p ? fwdPose(p, hit[0], x, y) : [x, y];
      };
      c.lineWidth = 1.2 * px; c.setLineDash([3 * px, 3 * px]);
      for (const u of rats) {
        c.strokeStyle = routing && u[4] === routing ? "rgba(255,240,170,1)" : "rgba(255,200,100,.85)";
        const a = end(u[0], u[1]), b = end(u[2], u[3]);
        c.beginPath(); c.moveTo(a[0], a[1]); c.lineTo(b[0], b[1]); c.stroke();
      }
      c.setLineDash([]);
    }
    if (this.vis.space) this.drawSpace(c, px);
    if (this.regionRect) {
      const { a, b } = this.regionRect;
      c.fillStyle = "rgba(120,190,255,.12)"; c.strokeStyle = "rgba(120,190,255,.95)"; c.lineWidth = 1.5 * px; c.setLineDash([5 * px, 3 * px]);
      c.fillRect(Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.abs(b[0] - a[0]), Math.abs(b[1] - a[1]));
      c.strokeRect(Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.abs(b[0] - a[0]), Math.abs(b[1] - a[1])); c.setLineDash([]);
    }
    // highlight: dim everything, then draw the highlighted copper bright
    if (this.hl && (this.hl.refs.size || this.hl.nets.size)) {
      const age = (now - this.hl.t0) / 1000;
      if (age < 30) {
        c.setTransform(1, 0, 0, 1, 0, 0);
        c.fillStyle = `rgba(5,7,10,${0.5 * Math.min(1, age * 4)})`;
        c.fillRect(0, 0, this.canvas.width, this.canvas.height);
        c.setTransform(S * dpr, 0, 0, S * dpr, this.ox * dpr, this.oy * dpr);
        const pulse = 0.65 + 0.35 * Math.sin(age * 5);
        for (const n of this.hl.nets) {
          c.strokeStyle = rgba(COL.hl, pulse);
          for (const t of d.tracks) if (t[6] === n) { c.lineWidth = Math.max(t[4], 2 * px); c.beginPath(); c.moveTo(t[0], t[1]); c.lineTo(t[2], t[3]); c.stroke(); }
          c.fillStyle = rgba(COL.hl, pulse);
          for (const v of d.vias) if (v[4] === n) { c.beginPath(); c.arc(v[0], v[1], v[2] / 2, 0, Math.PI * 2); c.fill(); }
          for (const f of this.fps) this.withPose(c, f, () => { for (const p of f.pads) if (p.net === n) for (const pl of p.p) { c.beginPath(); polyCtx(c, pl); c.fill(); } });
        }
        for (const r of this.hl.refs) {
          const f = this.byRef[r];
          if (!f) continue;
          this.withPose(c, f, () => {
            c.fillStyle = rgba(COL.hl, 0.9 * pulse + 0.1); c.fill(f.side === "F" ? f.padF : f.padB);
            c.strokeStyle = rgba(COL.hl, pulse); c.lineWidth = 2.2 * px;
            const b = f.bbox; c.strokeRect(b[0] - 0.4, b[1] - 0.4, b[2] - b[0] + 0.8, b[3] - b[1] + 0.8);
          });
        }
        animating = true;
      }
    }
    // selection and KiCad selection
    c.lineWidth = 2 * px;
    for (const r of this.sel) { const f = this.byRef[r]; if (f) this.withPose(c, f, () => { c.strokeStyle = rgba(COL.sel, 1); const b = f.bbox; c.strokeRect(b[0] - 0.25, b[1] - 0.25, b[2] - b[0] + 0.5, b[3] - b[1] + 0.5); }); }
    if (this.selNet) {
      c.strokeStyle = rgba(COL.sel, 0.95);
      for (const t of d.tracks) if (t[6] === this.selNet) { c.lineWidth = Math.max(t[4], 2 * px); c.beginPath(); c.moveTo(t[0], t[1]); c.lineTo(t[2], t[3]); c.stroke(); }
    }
    c.setLineDash([4 * px, 3 * px]);
    for (const r of this.kicadSel) { const f = this.byRef[r]; if (f) this.withPose(c, f, () => { c.strokeStyle = rgba(COL.kicad, 1); const b = f.bbox; c.strokeRect(b[0] - 0.5, b[1] - 0.5, b[2] - b[0] + 1, b[3] - b[1] + 1); }); }
    c.setLineDash([]);
    if (!this.drawing) this.ed.draw(c, px);
    // screen-space overlays: labels, findings, notes, highlight points, the measurement
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (copperMode) this.drawPourLabels(c);
    if (this.vis.labels && !(copperMode && this.spot)) this.drawLabels(c);
    if (this.vis.findings) for (const f of this.findings) this.marker(c, f.x, f.y, f.sev === "error" ? [240, 101, 96] : f.sev === "warning" ? [232, 184, 74] : [99, 164, 248], 5);
    if (this.vis.notes) for (const n of this.notes) this.note(c, n);
    if (this.hl) for (const p of this.hl.points) { const age = (now - this.hl.t0) / 1000; if (age < 12) { this.marker(c, p.x, p.y, COL.hl, 7 + 4 * Math.abs(Math.sin(age * 4))); animating = true; } }
    if (!this.drawing) this.ed.drawScreen(c);
    if (this.measure && !this.drawing) this.drawMeasure(c);
    if (!this.drawing) this.flagLayer.update();
    if (animating && !this.drawing) this.dirty();
  }

  drawMeasure(c) {
    const m = this.measure;
    const [ax, ay] = this.toScreen(...m.a), [bx, by] = this.toScreen(...m.b);
    c.strokeStyle = "rgba(255,255,255,.95)"; c.lineWidth = 1.5; c.setLineDash([5, 4]);
    c.beginPath(); c.moveTo(ax, ay); c.lineTo(bx, by); c.stroke(); c.setLineDash([]);
    c.strokeStyle = "rgba(255,255,255,.35)"; c.lineWidth = 1;
    c.beginPath(); c.moveTo(ax, ay); c.lineTo(bx, ay); c.lineTo(bx, by); c.stroke();
    for (const [x, y] of [[ax, ay], [bx, by]]) { c.fillStyle = "#fff"; c.beginPath(); c.arc(x, y, 3.5, 0, Math.PI * 2); c.fill(); }
    const dx = m.b[0] - m.a[0], dy = m.b[1] - m.a[1], d = Math.hypot(dx, dy);
    this.measureEl.style.display = d > 0 ? "" : "none";
    this.measureEl.innerHTML = `${d.toFixed(3)} mm <span class="k">· dx ${Math.abs(dx).toFixed(2)} · dy ${Math.abs(dy).toFixed(2)}${d > 0 ? ` · ${(Math.atan2(-dy, dx) * 180 / Math.PI).toFixed(1)}°` : ""} · ${(d / 0.0254).toFixed(1)} mil</span>`;
    this.measureEl.style.left = Math.min((ax + bx) / 2 + 12, this.w - 280) + "px";
    this.measureEl.style.top = ((ay + by) / 2 - 30) + "px";
  }

  withPose(c, f, fn) {
    const p = this.pose(f);
    if (!p) { fn(); return; }
    c.save();
    c.translate(p.x, p.y);
    c.rotate(-(p.rot - f.a) * Math.PI / 180);
    c.translate(-f.x, -f.y);
    fn();
    c.restore();
  }

  drawFpPads(c, f, onF, alpha) {
    this.withPose(c, f, () => {
      c.fillStyle = rgba(onF ? COL.pad : COL.padB, alpha);
      c.fill(onF ? f.padF : f.padB);
    });
  }

  drawSilkText(c) {
    const S = this.scale;
    for (const f of this.fps) {
      for (const t of f.t) {
        if (!(t.l === "F.SilkS" || t.l === "F.Silkscreen" || t.l === "B.SilkS" || t.l === "B.Silkscreen")) continue;
        if (t.h * S < 5) continue;
        const back = t.l.startsWith("B");
        this.withPose(c, f, () => {
          c.save();
          c.translate(t.x, t.y);
          c.rotate(-t.a * Math.PI / 180);
          if (t.m) c.scale(-1, 1);
          c.fillStyle = rgba(back ? COL.silkB : COL.silkF, back === (this.side === "B") ? 0.9 : 0.35);
          c.font = `${t.h * 1.25}px ui-sans-serif, -apple-system, sans-serif`;
          c.textAlign = t.j.includes("left") ? "left" : t.j.includes("right") ? "right" : "center";
          c.textBaseline = "middle";
          c.fillText(t.s, 0, 0);
          c.restore();
        });
      }
    }
  }

  // Reference labels where KiCad's silk does not show them: the selection first, then the bigger parts;
  // a label that would run into one already drawn is left out (zoom in and it appears).
  drawLabels(c) {
    const S = this.scale;
    c.textAlign = "center"; c.textBaseline = "middle";
    const items = [];
    for (const f of this.fps) {
      if (!f.pads.length) continue;
      const b = f.bbox;
      const wpx = (b[2] - b[0]) * S, hpx = (b[3] - b[1]) * S;
      const on = this.sel.has(f.ref);
      if (Math.max(wpx, hpx) < 14 && !on) continue;
      if (!on && this.vis.silk && f.t.some((t) => t.k === "reference" && t.h * S >= 5 && /SilkS|Silkscreen/.test(t.l))) continue;   // silk shows it
      const p = this.pose(f);
      let cx = (b[0] + b[2]) / 2, cy = (b[1] + b[3]) / 2;
      if (p) { const [x, y] = fwdPose(p, f, cx, cy); cx = x; cy = y; }
      const size = Math.max(9, Math.min(15, Math.min(wpx, hpx) * 0.45));
      const own = f.side === this.side;
      items.push({ f, on, own, size, sx: cx * S + this.ox, sy: cy * S + this.oy, pri: (on ? 1e12 : 0) + (own ? 1e6 : 0) + wpx * hpx });
    }
    items.sort((a, b) => b.pri - a.pri);
    const placed = [];
    const W = this.w || 1e5, H = this.h || 1e5;
    for (const it of items) {
      if (it.sx < -40 || it.sy < -20 || it.sx > W + 40 || it.sy > H + 20) continue;
      c.font = `600 ${it.size}px ui-sans-serif, -apple-system, sans-serif`;
      const w = c.measureText(it.f.ref).width + 5, hh = it.size + 3;
      const box = [it.sx - w / 2, it.sy - hh / 2, it.sx + w / 2, it.sy + hh / 2];
      if (!it.on && placed.some((q) => box[0] < q[2] && box[2] > q[0] && box[1] < q[3] && box[3] > q[1])) continue;
      placed.push(box);
      c.lineWidth = 3; c.strokeStyle = "rgba(0,0,0,.8)"; c.strokeText(it.f.ref, it.sx, it.sy);
      c.fillStyle = it.on ? "#9ec2ff" : it.own ? "rgba(245,245,245,.95)" : "rgba(200,200,200,.5)";
      c.fillText(it.f.ref, it.sx, it.sy);
    }
  }

  marker(c, x, y, col, r) {
    const sx = x * this.scale + this.ox, sy = y * this.scale + this.oy;
    c.beginPath(); c.moveTo(sx, sy - r); c.lineTo(sx + r, sy); c.lineTo(sx, sy + r); c.lineTo(sx - r, sy); c.closePath();
    c.fillStyle = rgba(col, 0.95); c.fill(); c.lineWidth = 1.5; c.strokeStyle = "rgba(0,0,0,.7)"; c.stroke();
  }

  note(c, n) {
    const sx = n.x * this.scale + this.ox, sy = n.y * this.scale + this.oy;
    const col = n.kind === "issue" ? [240, 101, 96] : n.kind === "proposal" ? [91, 155, 248] : [255, 150, 70];
    c.beginPath(); c.arc(sx, sy, 6, 0, Math.PI * 2); c.fillStyle = rgba(col, 1); c.fill(); c.lineWidth = 2; c.strokeStyle = "#fff"; c.stroke();
    if (!n.text) return;
    c.font = "12px ui-sans-serif, -apple-system, sans-serif"; c.textAlign = "left"; c.textBaseline = "middle";
    const w = Math.min(260, c.measureText(n.text).width + 14);
    c.fillStyle = "rgba(20,21,25,.94)"; c.strokeStyle = rgba(col, 0.9); c.lineWidth = 1;
    roundRect(c, sx + 10, sy - 11, w, 22, 6); c.fill(); c.stroke();
    c.fillStyle = "#eef2f8"; c.fillText(n.text.length > 40 ? n.text.slice(0, 40) + "..." : n.text, sx + 17, sy);
  }
}

// ------------------------------------------------------------------ helpers
function esc(s) { return String(s ?? "").replace(/[&<>]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[ch])); }
function poly(p, pts) { if (!pts.length) return; p.moveTo(pts[0][0], pts[0][1]); for (let i = 1; i < pts.length; i++) p.lineTo(pts[i][0], pts[i][1]); p.closePath(); }
function polyCtx(c, pts) { c.moveTo(pts[0][0], pts[0][1]); for (let i = 1; i < pts.length; i++) c.lineTo(pts[i][0], pts[i][1]); c.closePath(); }
function shapePath(p, s) {
  if (s.t === "circle") { p.moveTo(s.c[0] + s.r, s.c[1]); p.arc(s.c[0], s.c[1], s.r, 0, Math.PI * 2); return; }
  const pts = s.p || [];
  if (!pts.length) return;
  p.moveTo(pts[0][0], pts[0][1]);
  for (let i = 1; i < pts.length; i++) p.lineTo(pts[i][0], pts[i][1]);
  if (s.t === "rect" || s.t === "poly") p.closePath();
}
function inPoly(x, y, pts) {
  let c = false;
  for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) {
    const [xi, yi] = pts[i], [xj, yj] = pts[j];
    if ((yi > y) !== (yj > y) && x < xi + (y - yi) * (xj - xi) / (yj - yi)) c = !c;
  }
  return c;
}
function inBox(x, y, b) { return x >= b[0] && x <= b[2] && y >= b[1] && y <= b[3]; }
function polyArea(pts) { let a = 0; for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) a += (pts[j][0] + pts[i][0]) * (pts[j][1] - pts[i][1]); return a / 2; }
function growBox(b, pts) { for (const [x, y] of pts) { if (x < b[0]) b[0] = x; if (y < b[1]) b[1] = y; if (x > b[2]) b[2] = x; if (y > b[3]) b[3] = y; } return b; }
function layerIndex(copper, l) { const i = copper.indexOf(l); return i < 0 ? 99 : i; }

// A colour per net: ground a blue-grey, supplies warm, the rest spread round the wheel (golden angle).
export function netColors(nets) {
  const out = {}, rest = [];
  const hsl = (hh, s, l) => {
    s /= 100; l /= 100;
    const k = (n) => (n + hh / 30) % 12, a = s * Math.min(l, 1 - l);
    const f = (n) => l - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)));
    return [Math.round(255 * f(0)), Math.round(255 * f(8)), Math.round(255 * f(4))];
  };
  let pw = 0;
  for (const n of nets) {
    const s = (n || "").split("/").pop().toUpperCase();
    if (!n) continue;
    if (/^(GND|AGND|DGND|PGND|SGND|GNDA|GNDD|VSS|0V|EARTH|CHASSIS)/.test(s)) out[n] = [104, 138, 196];
    else if (/^(\+|V(CC|DD|IN|BUS|BAT|SYS|MAIN|SUP)|[0-9.]+V[0-9]*$|PWR|VIO)/.test(s)) out[n] = hsl([6, 22, 38, 350, 14, 30][pw++ % 6], 78, 58);
    else rest.push(n);
  }
  rest.forEach((n, i) => { out[n] = hsl((i * 137.508 + 170) % 360, 62, 60); });
  return out;
}

// Pour fills with nothing of their net on them (no pad, via or track end): dead copper, or a pour
// cut off from its net. A pad joins through its thermal spokes (the fill reaches into the pad) or solidly.
function findIslands(pours, fps, vias, tracks) {
  const anchors = {};                                  // net|layer -> [[x0, y0, x1, y1, cx, cy]]
  const add = (net, layer, b, cx, cy) => { const k = net + "|" + layer; (anchors[k] = anchors[k] || []).push([...b, cx, cy]); };
  const layersOf = new Set(pours.map((p) => p.layer));
  for (const f of fps) for (const p of f.pads) {
    if (!p.net) continue;
    const b = [Infinity, Infinity, -Infinity, -Infinity];
    for (const pl of p.p) growBox(b, pl);
    if (!isFinite(b[0])) continue;
    for (const l of layersOf) if (p.l.includes(l) || p.l.includes("*.Cu") || (p.d && p.l.some((x) => x.endsWith(".Cu")))) add(p.net, l, padBox(b, 0.08), p.x, p.y);
  }
  for (const v of vias) {                             // counted on every layer (a blind via's span is not checked)
    if (!v[4]) continue;
    const r = v[2] / 2 + 0.08;
    for (const l of layersOf) add(v[4], l, [v[0] - r, v[1] - r, v[0] + r, v[1] + r], v[0], v[1]);
  }
  for (const t of tracks) {
    if (!t[6]) continue;
    for (const [x, y] of [[t[0], t[1]], [t[2], t[3]]]) add(t[6], t[5], [x - t[4] / 2, y - t[4] / 2, x + t[4] / 2, y + t[4] / 2], x, y);
  }
  const out = [];
  for (const p of pours) {
    const as = anchors[p.net + "|" + p.layer] || [];
    for (const pl of p.polys) {
      const bb = growBox([Infinity, Infinity, -Infinity, -Infinity], pl);
      const near = as.filter((a) => a[2] >= bb[0] && a[0] <= bb[2] && a[3] >= bb[1] && a[1] <= bb[3]);
      let hit = near.some((a) => inPoly(a[4], a[5], pl));                       // a solid connection, a track end in the fill
      if (!hit && near.length) hit = pl.some(([x, y]) => near.some((a) => x >= a[0] && x <= a[2] && y >= a[1] && y <= a[3]));   // thermal spokes
      if (!hit) out.push({ net: p.net, layer: p.layer, poly: pl, bbox: bb, area: Math.abs(polyArea(pl)), name: p.name });
    }
  }
  return out.filter((i) => i.area > 0.05);
}
function segDist(px, py, ax, ay, bx, by) {
  const dx = bx - ax, dy = by - ay, L = dx * dx + dy * dy;
  const t = L ? Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / L)) : 0;
  return Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
}
function padBox(b, m) { return [b[0] - m, b[1] - m, b[2] + m, b[3] + m]; }
function fwdPose(p, f, x, y) {
  const a = -(p.rot - f.a) * Math.PI / 180, cs = Math.cos(a), sn = Math.sin(a);
  const dx = x - f.x, dy = y - f.y;
  return [p.x + dx * cs - dy * sn, p.y + dx * sn + dy * cs];
}
function invPose(p, f, x, y) {
  const a = (p.rot - f.a) * Math.PI / 180, cs = Math.cos(a), sn = Math.sin(a);
  const dx = x - p.x, dy = y - p.y;
  return [f.x + dx * cs - dy * sn, f.y + dx * sn + dy * cs];
}
function hatchPattern(c) {
  const t = document.createElement("canvas");
  t.width = t.height = 10;
  const g = t.getContext("2d");
  g.strokeStyle = "rgba(240,101,96,.8)"; g.lineWidth = 2;
  g.beginPath(); g.moveTo(-2, 12); g.lineTo(12, -2); g.moveTo(-2, 2); g.lineTo(2, -2); g.moveTo(8, 12); g.lineTo(12, 8); g.stroke();
  return c.createPattern(t, "repeat");
}
const NN_FONT = "ui-sans-serif, -apple-system, sans-serif";
// text turned to read left to right, or bottom to top when upright
function readable(a) {
  a = Math.atan2(Math.sin(a), Math.cos(a));
  if (a > Math.PI / 2 - 1e-3) a -= Math.PI;
  else if (a < -Math.PI / 2 - 1e-3) a += Math.PI;
  return a;
}
// relative luminance of an sRGB colour, 0..1
function luminance(rgb) {
  const [r, g, b] = rgb.map((v) => { v /= 255; return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
// two rotated boxes {x, y, ux, uy, hw, hh} overlap (separating axis test)
function boxesMeet(a, b) {
  const dx = b.x - a.x, dy = b.y - a.y;
  if (dx * dx + dy * dy > (a.r + b.r) * (a.r + b.r)) return false;
  for (const [ax, ay] of [[a.ux, a.uy], [-a.uy, a.ux], [b.ux, b.uy], [-b.uy, b.ux]]) {
    const ra = a.hw * Math.abs(a.ux * ax + a.uy * ay) + a.hh * Math.abs(-a.uy * ax + a.ux * ay);
    const rb = b.hw * Math.abs(b.ux * ax + b.uy * ay) + b.hh * Math.abs(-b.uy * ax + b.ux * ay);
    if (Math.abs(dx * ax + dy * ay) > ra + rb) return false;
  }
  return true;
}
function roundRect(c, x, y, w, hh, r) { c.beginPath(); c.moveTo(x + r, y); c.arcTo(x + w, y, x + w, y + hh, r); c.arcTo(x + w, y + hh, x, y + hh, r); c.arcTo(x, y + hh, x, y, r); c.arcTo(x, y, x + w, y, r); c.closePath(); }
