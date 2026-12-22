// The guided start's live canvas, beside the chat while Claude runs the intake: the requirements, a block
// diagram, the connectors on a sketch of the board with their pinouts, and a live BOM with JLC stock and
// price. Claude fills it with its canvas tool; when the intake is done a Start card appears, and Start
// opens the full workspace.
import { h, clear, api, toast, btn, confirmDialog } from "./util.js";
import { icon } from "./icons.js";
import { diagramSVG } from "./blockdiagram.js";
import { limitsPanel, limitsSummary } from "./limits.js";
import { FloorplanView } from "./floorplan.js";

const enc = encodeURIComponent;

// Text widths in the diagram's own fonts, for its layout.
let mctx, fonts;
function measure(s, font) {
  if (!mctx) {
    mctx = document.createElement("canvas").getContext("2d");
    const cs = getComputedStyle(document.documentElement);
    const sans = cs.getPropertyValue("--font") || "sans-serif", mono = cs.getPropertyValue("--mono") || "monospace";
    fonts = { t: `600 12.5px ${sans}`, n: `11px ${sans}`, l: `10.5px ${mono}` };
  }
  mctx.font = fonts[font] || fonts.l;
  return mctx.measureText(String(s)).width;
}

// The plan, step by step: what the board must do, what it is made of, how it is laid out, and its parts. Each step has
// the whole panel; the one Claude has just written comes to the front unless you are looking at another on purpose.
const STEPS = [["requirements", "Requirements"], ["diagram", "Blocks"], ["floorplan", "Floorplan"], ["parts", "Parts"]];

export class GuidedCanvas {
  constructor(ws) {
    this.ws = ws; this.pid = ws.pid;
    this.el = h("div.gd");
    this.cv = {};
    this.step = localStorage.getItem("tw.plan.step." + this.pid) || null; this.news = new Set();
    new ResizeObserver(() => this.fit()).observe(this.el);
    this.load();
  }

  async load() {
    try { this.set(await api(`/api/projects/${enc(this.pid)}/canvas`), true); } catch (e) { /* drawn when the first update arrives */ }
  }

  set(cv, first) {
    const was = this.cv;
    this.cv = { ...this.cv, ...cv };
    if (!first) {
      const changed = STEPS.map(([k]) => k).filter((k) => this.filled(k) && JSON.stringify(this.cv[k]) !== JSON.stringify(was[k]));
      const busy = this.el.contains(document.activeElement) || (this.fpView && this.fpView.drag) || Date.now() - (this.pickedAt || 0) < 45000;
      for (const k of changed) if (k !== this.step) this.news.add(k);
      if (changed.length && !changed.includes(this.step) && !busy) this.step = changed[changed.length - 1];
      this.news.delete(this.step);
    }
    this.render();
  }

  filled(k) {
    const c = this.cv;
    return k === "requirements" ? !!(c.requirements && c.requirements.items && c.requirements.items.length)
      : k === "diagram" ? !!(c.diagram && c.diagram.blocks && c.diagram.blocks.length)
      : k === "floorplan" ? !!(c.floorplan && c.floorplan.board)
      : !!((c.parts && c.parts.items && c.parts.items.length) || (c.connectors && c.connectors.items && c.connectors.items.length));
  }

  get hasContent() { return STEPS.some(([k]) => this.filled(k)) || this.cv.phase === "ready"; }

  go(k) {
    this.step = k; this.pickedAt = Date.now(); this.news.delete(k);
    localStorage.setItem("tw.plan.step." + this.pid, k);
    this.render();
  }

  // one line under each step's name: what it holds now
  brief(k) {
    const c = this.cv;
    if (!this.filled(k)) return "Not yet";
    if (k === "requirements") return `${c.requirements.items.length} agreed`;
    if (k === "diagram") return `${c.diagram.blocks.length} blocks`;
    if (k === "floorplan") return `${c.floorplan.board.w} × ${c.floorplan.board.h} mm`;
    const ps = (c.parts && c.parts.items) || [], cost = ps.reduce((t, p) => t + (p.price || 0) * (p.qty || 1), 0);
    return ps.length ? `${ps.length} key parts${cost ? `, $${cost.toFixed(2)}` : ""}` : `${c.connectors.items.length} connectors`;
  }

  render() {
    const c = this.cv, fpFocus = !!(this.fpView && this.fpView.el.contains(document.activeElement));     // the floorplan keeps its keys
    if (!this.step || !this.filled(this.step)) this.step = (STEPS.find(([k]) => this.filled(k)) || STEPS[0])[0];
    const bad = this.fpView && this.fpView.bad ? this.fpView.bad.size : 0;
    const steps = h("nav.gd-steps", { role: "tablist" }, STEPS.map(([k, t], i) => h("button.gd-step" + (k === this.step ? ".on" : "") + (this.filled(k) ? ".full" : ""),
      { role: "tab", "data-step": k, "aria-selected": String(k === this.step), disabled: !this.filled(k) || undefined, onclick: () => this.go(k) },
      h("span.gd-num", this.filled(k) ? icon("check", 11) : String(i + 1)), h("span.gd-st", h("b", t), h("em", this.brief(k))),
      this.news.has(k) ? h("i.gd-new", { "data-tip": "Changed by Claude" }) : k === "floorplan" && bad ? h("i.gd-new.bad", { "data-tip": `${bad} overlapping` }) : null)));
    const body = h("div.gd-body." + this.step);
    // drawn again, the page stays where it was read: the row at the top of the view keeps its place on the screen
    const ROWS = ".gd-rq, tr, .gd-card", old = this.body && this.body.dataset.step === this.step && this.body.isConnected && this.body.scrollTop ? this.body : null;
    const topOf = (b, el) => el.getBoundingClientRect().top - b.getBoundingClientRect().top;
    const keep = old ? old.scrollTop : 0, was = old ? [...old.querySelectorAll(ROWS)] : [];
    const at = was.findIndex((el) => topOf(old, el) >= 0), off = at >= 0 ? topOf(old, was[at]) : 0;
    body.dataset.step = this.step;
    if (this.step === "requirements") body.append(...[this.reqCard(c.requirements || { items: [] }), this.planCard(c.plan)].filter(Boolean));
    else if (this.step === "diagram") body.append(this.diagramCard(c.diagram));
    else if (this.step === "floorplan") body.append(this.floorplanCard(c.floorplan));
    else body.append(...[c.parts && c.parts.items && c.parts.items.length ? this.partsCard(c.parts) : null, c.connectors && c.connectors.items && c.connectors.items.length ? this.connCard(c.connectors) : null].filter(Boolean));
    this.body = body;
    clear(this.el).append(...[steps, c.feasibility && c.feasibility.length ? this.feasCard(c.feasibility) : null, body, this.startBar(c)].filter(Boolean));
    body.scrollTop = keep;
    const same = at >= 0 ? body.querySelectorAll(ROWS)[at] : null;
    if (same) body.scrollTop += topOf(body, same) - off;
    this.fit();
    if (fpFocus && this.fpView && this.fpView.el.isConnected) this.fpView.el.focus({ preventScroll: true });
    this.ws.guidedChanged && this.ws.guidedChanged(this.hasContent, c.phase);
  }

  // the drawings sized for the panel as it is now
  fit() {
    if (this.step === "diagram") this.drawDiagram();
    const st = this.stage;
    if (this.step === "floorplan" && this.fpView && st && st.isConnected && st.clientWidth) this.fpView.resize(st.clientWidth - 24, Math.max(220, st.clientHeight - 92));
  }

  card(title, sub, ...body) {
    return h("section.gd-card", title ? h("div.gd-h", h("h3", title), sub ? h("span.gd-sub", sub) : null) : null, ...body);
  }

  // ------------------------------------------------------------------ what cannot work, or is tight, as set
  feasCard(list) {
    const bad = list.filter((i) => i.level === "impossible"), tight = list.filter((i) => i.level !== "impossible");
    const row = (i) => h("div.gd-fz." + (i.level === "impossible" ? "bad" : "tight"),
      icon(i.level === "impossible" ? "circle-x" : "triangle-alert", 14),
      h("div", h("b", i.what), h("div.gd-fzw", i.why), h("div.gd-fzf", i.fix)));
    return h("section.gd-card.gd-feas" + (bad.length ? ".bad" : ""),
      h("div.gd-h", h("span.gd-hi" + (bad.length ? ".bad" : ".warn"), icon(bad.length ? "circle-x" : "triangle-alert", 15)),
        h("b", bad.length ? "Can't work as set" : "Tight"),
        h("span.gd-sub", [bad.length ? `${bad.length} to fix` : "", tight.length ? `${tight.length} tight` : ""].filter(Boolean).join(" · "))),
      ...bad.map(row), ...tight.map(row));
  }

  // ------------------------------------------------------------------ start
  // what Claude will do, once the plan is agreed
  planCard(plan) {
    if (!plan || !(plan.steps && plan.steps.length || plan.summary)) return null;
    return this.card("What happens next", null, plan.summary ? h("p.gd-sum", plan.summary) : null,
      plan.steps && plan.steps.length ? h("ol.gd-plan", plan.steps.map((s) => h("li", s))) : null);
  }

  // always in view: whether the plan is ready, and Start
  startBar(c) {
    const ready = c.phase === "ready", auto = c.run_mode !== "check_in";
    const bad = (c.feasibility || []).filter((i) => i.level === "impossible");
    const go = btn("play", "Start design", { disabled: !ready || undefined, onclick: async () => {
      if (bad.length && !await confirmDialog({ title: "Start with this unresolved?", ok: "Start anyway",
        text: bad.map((i) => `${i.what}: ${i.fix}`).join("\n") })) return;
      go.disabled = true; go.classList.add("busy");
      try { await api(`/api/projects/${enc(this.pid)}/start`, { body: {} }); }
      catch (e) { toast(e.message, "error"); go.disabled = false; go.classList.remove("busy"); }
    } }, "primary");
    return h("div.gd-start" + (ready ? ".ready" : ""),
      ready ? h("span.gd-ready", icon(bad.length ? "triangle-alert" : "circle-check", 15), bad.length ? "Something still needs fixing" : "The plan is ready") : h("span.gd-ready", h("span.spinner"), "Claude is working on the plan"),
      h("span.gd-note", ready ? (auto ? "Change anything first. After Start, Claude works on its own." : "Change anything first. After Start, Claude checks in after each stage.")
        : "Answer its questions in the chat. The plan fills in as you go."),
      go);
  }

  // ------------------------------------------------------------------ requirements
  reqCard(r) {
    // Advanced: preset limits, all Claude's to decide until you set one (kept open once opened)
    const sum = h("span.gd-advn", limitsSummary(this.cv.constraints));
    const adv = h("details.gd-adv" + (this.advOpen ? "" : ""), { open: !!this.advOpen, ontoggle: async (e) => {
      this.advOpen = e.target.open;
      if (e.target.open && !body.firstChild) {
        try { body.appendChild(await limitsPanel(this.pid, (v) => { this.cv.constraints = v; sum.textContent = limitsSummary(v); })); }
        catch (er) { body.appendChild(h("div.small.muted", er.message)); }
      }
    } }, h("summary", h("span", "Advanced"), sum), h("div.gd-advb"));
    const body = adv.lastChild;
    if (this.advOpen) adv.dispatchEvent(new Event("toggle"));
    return this.card("Requirements", null, h("dl.gd-req", r.items.map((i) => h("div.gd-rq", h("dt", i.label), h("dd", i.value)))),
      this.styleRow(), adv);
  }

  // how the schematic's sheets will be joined: chosen before there is one (then the Schematic tab switches it)
  styleRow() {
    if (this.ws.p && this.ws.p.has_sch) return null;
    const cur = ((this.ws.p && this.ws.p.schematic) || {}).style || "hierarchical";
    const pick = async (style) => {
      try {
        const s = await api(`/api/projects/${enc(this.pid)}`, { method: "PATCH", body: { schematic: { style } } });
        this.ws.p = { ...this.ws.p, ...s };
        this.render();
      } catch (e) { toast(e.message, "error"); }
    };
    return h("div.gd-style", h("span", "Schematic sheets"),
      h("div.seg", [["hierarchical", "Hierarchical", "Sheet pins only: the top sheet shows what goes where"], ["flat", "Flat", "Global labels join the pages"]]
        .map(([k, t, tip]) => h("button" + (cur === k ? ".on" : ""), { onclick: () => pick(k), "data-tip": tip }, t))));
  }

  // ------------------------------------------------------------------ block diagram
  diagramCard(d) {
    this.diagram = d;
    this.diagramBox = h("div.gd-diagram");
    this.drawDiagram();
    const kinds = new Set((d.links || []).map((l) => l.kind || "signal"));
    const legend = kinds.size > 1 ? h("div.gd-legend", ["power", "bus", "signal"].filter((k) => kinds.has(k))
      .map((k) => h("span", h("i." + k), k === "power" ? "Power" : k === "bus" ? "Bus" : "Signal"))) : null;
    return h("section.gd-full", this.diagramBox, legend);
  }

  // Laid out for the panel: of a few widths, the one that lets the drawing be largest; again when the panel changes.
  drawDiagram() {
    const box = this.diagramBox;
    if (!box || !this.diagram) return;
    const cw = this.el.clientWidth, w = cw ? Math.min(cw - 64, 1200) : 560, hh = Math.max(240, (this.body ? this.body.clientHeight : 0) - 110);
    const was = (box.dataset.w || "0 0").split(" ").map(Number);
    if (Math.abs(w - was[0]) < 20 && Math.abs(hh - was[1]) < 20) return;
    box.dataset.w = `${w} ${hh}`;
    let best = null;
    for (const k of [1, 1.15, 1.3, 1.45]) {
      const t = h("div", { html: diagramSVG(this.diagram, { width: w / k, measure }) }), g = t.querySelector("svg");
      if (!g) continue;
      const vb = (g.getAttribute("viewBox") || "").split(/\s+/).map(Number), z = Math.min(1.45, w / vb[2], hh / vb[3]);
      if (!best || z > best.z + 0.04) best = { z, g, vb };
    }
    if (!best) return;
    best.g.setAttribute("width", best.vb[2] * best.z); best.g.setAttribute("height", best.vb[3] * best.z);
    clear(box).append(best.g);
  }

  // ------------------------------------------------------------------ floorplan
  // The board to scale: drag blocks, holes and connectors (along the edges) into place, or the corner to size it.
  floorplanCard(fp) {
    // movable during the setup, and after it until there is a board (then the board is where parts move)
    const editable = this.cv.phase !== "done" || !(this.ws.p && this.ws.p.has_pcb);
    const opts = { pid: this.pid, editable, maxSize: (this.cv.constraints || {}).max_size_mm || null };
    // what the block diagram joins, between things that are on the plan (matched by id, name or reference)
    const items = fp.items || [], key = (t) => String(t || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
    const d = this.cv.diagram || {}, name = Object.fromEntries((d.blocks || []).map((b) => [b.id, b.label]));
    const on = (id) => { const ks = [key(id), key(name[id])].filter(Boolean); const it = items.find((i) => [i.id, i.label, i.ref].some((v) => v && ks.includes(key(v)))); return it && it.id; };
    const links = (d.links || []).map((l) => [on(l.from), on(l.to), l.kind]).filter(([a, b]) => a && b && a !== b);
    const conns = (this.cv.connectors || {}).items || [];
    opts.pinsOf = (it) => (conns.find((k) => (k.ref && k.ref === it.ref) || key(k.name) === key(it.label)) || {}).pins;
    if (this.fpView) { Object.assign(this.fpView.opts, opts); this.fpView.links = links; this.fpView.set(fp); }
    else this.fpView = new FloorplanView(fp, { ...opts, links, panel: true, width: 640, maxHeight: 420 });
    const v = this.fpView, pr = this.cv.proposal;
    v.setProposal(pr && pr.moves && pr.moves.length ? pr : null, () => this.render());
    const all = [...items, ...(fp.holes || [])], moved = all.filter((o) => o.moved).length, bad = v.bad ? v.bad.size : 0;
    const tool = (ic, tip, on_, fn, dis) => h("button.tbtn" + (on_ ? ".on" : ""), { "data-tip": tip, disabled: dis || undefined, onclick: fn }, icon(ic, 14));
    this.stage = h("div.gd-stage", v.el,
      h("div.gd-fpnote", bad ? h("span.bad", icon("triangle-alert", 12), `${bad} overlapping or off the board`) : null,
        h("span", editable ? `Drag things into place${moved ? `. ${moved} placed by you` : ""}` : `${items.length} items. The board holds the layout now.`), fp.note ? h("span", fp.note) : null,
        h("div.grow"), links.length ? tool("cable", "Show what is connected", v.showLinks, () => { v.showLinks = !v.showLinks; localStorage.setItem("tw.fp.links", v.showLinks ? "1" : "0"); this.render(); }) : null,
        editable ? tool("undo-2", "Undo (⌘Z)", false, () => v.undo(), !v.undone.length) : null, editable ? tool("redo-2", "Redo (⇧⌘Z)", false, () => v.again(), !v.redo.length) : null));
    return h("section.gd-fp", this.stage, h("aside.gd-side", editable ? this.suggestBox(fp, pr) : null, v.panel));
  }

  // Let Claude suggest a layout, with notes; its suggestion as ghosts on the floorplan, each move with why, a reply to
  // each note (followed: green, declined: red), and the user takes all, some or none
  suggestBox(fp, pr) {
    const enc = encodeURIComponent, base = `/api/projects/${enc(this.pid)}/canvas/floorplan`;
    const busy = this.ws.chat && this.ws.chat.busy;
    const name = (id) => { const o = [...(fp.items || []), ...(fp.holes || []), ...(fp.keepouts || [])].find((x) => x.id === id); return o ? o.ref || o.label || id : id; };
    if (pr && pr.moves && pr.moves.length) {
      const view = this.fpView;
      const rows = pr.moves.map((m, i) => h("label.gd-sg" + (view.take.has(m.id) ? ".on" : ""),
        h("input", { type: "checkbox", checked: view.take.has(m.id) || undefined, onchange: () => view.toggleTake(m.id) }),
        h("span.gd-sgn", String(i + 1)), h("b", name(m.id)), h("span", m.why || "")));
      const notes = (pr.notes || []).map((t, i) => {
        const r = (pr.replies || []).find((x) => x.note === i + 1);
        return h("div.gd-sgnote" + (r ? "." + r.outcome : ""), h("div.q", `Your note: ${t}`),
          r ? h("div.a", h("b", r.outcome === "declined" ? "Not followed: " : "Followed: "), r.text) : h("div.a.faint", "No reply"));
      });
      const n = view.take.size;
      return h("div.gd-suggest",
        h("div.gd-sgh", icon("sparkles", 14), h("b", "Claude's suggestion"), pr.summary ? h("span", pr.summary) : null),
        h("div.gd-sglist", rows), notes.length ? h("div.gd-sgnotes", notes) : null,
        h("div.gd-sgacts", h("button.btn.sm", { onclick: async () => { try { await api(`${base}/proposal`, { body: { action: "dismiss" } }); } catch (e) { toast(e.message, "error"); } } }, "Set it aside"),
          h("div.grow"),
          h("button.btn.sm.primary", { disabled: !n || undefined, onclick: async () => {
            try { await api(`${base}/proposal`, { body: { action: "accept", ids: [...view.take] } }); toast(`Took ${n} of Claude's ${pr.moves.length} moves`, "ok"); }
            catch (e) { toast(e.message, "error"); }
          } }, n === pr.moves.length ? "Take all of it" : `Take ${n} of ${pr.moves.length}`)));
    }
    if (pr && pr.asked) {
      return h("div.gd-suggest.wait", h("span.spinner"), h("span", "Claude is working on a layout"),
        h("button.btn.sm.ghost", { onclick: async () => { try { await api(`${base}/proposal`, { body: { action: "dismiss" } }); } catch (e) { toast(e.message, "error"); } } }, "Never mind"));
    }
    const notes = h("textarea", { rows: 2, placeholder: "Notes for Claude, e.g. USB-C on the left edge; the antenna away from the motor driver",
      oninput: () => { this.sgNotes = notes.value; } });
    notes.value = this.sgNotes || "";                     // the canvas is drawn again as Claude works: keep what was typed
    if (this.sgFocus) setTimeout(() => { notes.focus({ preventScroll: true }); notes.setSelectionRange(notes.value.length, notes.value.length); }, 0);
    notes.addEventListener("focus", () => { this.sgFocus = true; });
    notes.addEventListener("blur", () => { this.sgFocus = false; });
    return h("details.gd-suggest.ask", { open: this.sgOpen || undefined, ontoggle: (e) => { this.sgOpen = e.target.open; } },
      h("summary", icon("sparkles", 14), h("span", "Let Claude suggest a layout")),
      notes, h("div.gd-sgacts", h("span.tiny.faint", "One note a line. Locked items stay put."), h("div.grow"),
        h("button.btn.sm.primary", { disabled: busy || undefined, "data-tip": busy ? "Available when Claude finishes" : "", onclick: async () => {
          try { await api(`${base}/suggest`, { body: { notes: notes.value.split("\n").map((x) => x.trim()).filter(Boolean) } }); this.sgNotes = ""; this.sgFocus = false; }
          catch (e) { toast(e.message, "error"); }
        } }, "Suggest a layout")));
  }

  // ------------------------------------------------------------------ connectors
  connCard(c) {
    const list = h("div.gd-conns", c.items.map((k) => {
      const pins = k.pins || [];
      const open = h("details.gd-conn", h("summary", h("b", k.ref ? `${k.ref} · ${k.name}` : k.name), h("span", k.type || ""),
        k.edge ? h("span.gd-edge", k.edge) : null, pins.length ? h("span.gd-np", `${pins.length} pins`) : null),
        pins.length ? h("div.gd-pins", pins.map((p) => h("div.gd-pin", h("span", p.n), h("b", p.signal || "—")))) : null);
      return open;
    }));
    return this.card("Connectors", `${c.items.length}`, this.filled("floorplan") ? null : h("div.gd-sketch", { html: boardSketch(c) }), list);
  }

  // ------------------------------------------------------------------ live BOM
  partsCard(p) {
    let total = 0, priced = 0;
    const rows = p.items.map((it) => {
      const stock = it.jlc_stock ?? it.lcsc_stock;
      if (it.price != null) { total += it.price * (it.qty || 1); priced++; }
      const st = !it.lcsc ? h("span.gd-tag", "no code") : it.pending ? h("span.gd-look", h("span.spinner"), "looking up")
        : !it.found ? h("span.gd-tag", "no stock data")
        : h("span.gd-stock." + (stock > 1000 ? "ok" : stock > 0 ? "warn" : "err"), stock != null ? `${Number(stock).toLocaleString()} in stock` : "stock unknown");
      return h("div.gd-part",
        h("div.gd-pn", h("b", it.mpn || it.role), h("span", [it.role, it.package].filter(Boolean).join(" · "))),
        it.lcsc ? h("span.gd-code", it.lcsc) : h("span"),
        it.lib ? h("span.gd-lib." + (it.lib === "Basic" ? "basic" : "ext"), it.lib) : h("span"),
        st,
        h("span.gd-price", it.price != null ? `$${Number(it.price).toFixed(it.price < 1 ? 3 : 2)}` : ""));
    });
    const foot = priced ? h("div.gd-total", h("span", `Parts for one board (${priced} of ${p.items.length} priced)`), h("b", `$${total.toFixed(2)}`)) : null;
    return this.card("Key parts", "Stock and price from JLC", h("div.gd-parts", rows), foot);
  }
}

// ------------------------------------------------------------------ drawing
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

function boardSketch(c) {
  const bw = (c.board && c.board.w) || 60, bh = (c.board && c.board.h) || 40;
  const S = Math.min(280 / bw, 150 / bh), W = bw * S, H = bh * S, M = 70;
  const x0 = M, y0 = 34;
  const byEdge = { left: [], right: [], top: [], bottom: [] };
  for (const k of c.items) if (byEdge[k.edge]) byEdge[k.edge].push(k);
  let parts = `<rect class="bs-board" x="${x0}" y="${y0}" width="${W}" height="${H}" rx="6"/>`;
  parts += `<text class="bs-dim" x="${x0 + W / 2}" y="${y0 + H / 2 + 4}">${c.board && c.board.w ? `${bw} × ${bh} mm` : "board"}</text>`;
  for (const [edge, list] of Object.entries(byEdge)) {
    list.forEach((k, i) => {
      const f = (i + 1) / (list.length + 1);
      const name = esc((k.ref || k.name).slice(0, 12));
      if (edge === "left" || edge === "right") {
        const y = y0 + H * f, x = edge === "left" ? x0 - 8 : x0 + W - 6;
        parts += `<rect class="bs-c" x="${x}" y="${y - 7}" width="14" height="14" rx="2"/>`;
        parts += `<text class="bs-l" x="${edge === "left" ? x - 6 : x + 20}" y="${y + 4}" text-anchor="${edge === "left" ? "end" : "start"}">${name}</text>`;
      } else {
        const x = x0 + W * f, y = edge === "top" ? y0 - 8 : y0 + H - 6;
        parts += `<rect class="bs-c" x="${x - 7}" y="${y}" width="14" height="14" rx="2"/>`;
        parts += `<text class="bs-l" x="${x}" y="${edge === "top" ? y - 6 : y + 28}" text-anchor="middle">${name}</text>`;
      }
    });
  }
  return `<svg viewBox="0 0 ${W + M * 2} ${H + 70}" width="100%" style="max-height:170px">${parts}</svg>`;
}
