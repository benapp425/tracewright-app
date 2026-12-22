// Bring-up at the bench: the plan Claude wrote (docs/bring-up.md), one step at a time, for the board in front of you.
// A step says what to do, shows where on the board, and takes what you measured; it says at once whether that is in
// range. When it is not, Claude adds the measurements that find the fault. Each board you build keeps its own results.
import { h, clear, api, toast, btn, promptDialog, menu } from "./util.js";
import { icon } from "./icons.js";
import { native } from "./native.js";
import { inline } from "./markdown.js";
import { Film, partShapes } from "./timelapse.js";

const enc = encodeURIComponent;
const PREFIX = { p: 1e-12, n: 1e-9, u: 1e-6, "µ": 1e-6, m: 1e-3, k: 1e3, M: 1e6, G: 1e9 };
const BASES = ["V", "A", "Ω", "Hz", "W", "s", "F", "H", "°C", "%", "dB", "dBm", "ppm", "rpm", "lx", "Pa", "bar"];
const SAID = { c: "°C", degc: "°C", "deg c": "°C", celsius: "°C", percent: "%", dbm: "dBm", db: "dB", lux: "lx" };      // as people type them

// "mV" -> ["V", 1e-3], a bare prefix "k" -> [null, 1e3]; null when it is not a unit (as bringup.py reads it)
function unitOf(u) {
  u = u.replace(/ohms?$/i, "Ω").replace(/^(.*[VA])\s*(pp|p-p|pk|rms|dc|ac)$/i, "$1");      // mVpp, Vrms: volts, said how
  u = SAID[u.toLowerCase()] || u;
  if (BASES.includes(u)) return [u, 1];
  if (u.length > 1 && PREFIX[u[0]] && BASES.includes(u.slice(1))) return [u.slice(1), PREFIX[u[0]]];
  if (PREFIX[u]) return [null, PREFIX[u]];
  return null;
}

// a typed reading in the step's base unit: "3.29 V", "148mA", "4.7k" (the step's unit), or a bare "148" (the
// unit the plan wrote); null when it does not parse or is in another unit
export function readingOf(text, e) {
  const m = String(text || "").trim().match(/^(-?\d+(?:\.\d+)?)\s*([a-zA-Zµ°Ω%-]*)$/);
  if (!m) return null;
  const x = parseFloat(m[1]);
  if (!m[2]) return x * ((e.shown && unitOf(e.shown)) || [null, 1])[1];
  const u = unitOf(m[2]);
  if (!u || (u[0] !== null && u[0] !== e.unit)) return null;
  return x * u[1];
}

export function verdictOf(text, e) {
  if (!e || !String(text || "").trim()) return null;
  const x = readingOf(text, e);
  if (x === null) return "unread";
  return (e.lo === null || x >= e.lo - 1e-12) && (e.hi === null || x <= e.hi + 1e-12) ? "pass" : "fail";
}

const valuesOf = (r) => Array.isArray(r.values) ? r.values : r.value ? [r.value] : [];
// how a step stands: "fail" (a reading out of range, or "it did not work"), "pass" when done, else null
export function stepState(it, r) {
  if (!r) return null;
  if (r.ok === false || valuesOf(r).some((v, i) => verdictOf(v, it.expects[i]) === "fail")) return "fail";
  return r.done ? "pass" : null;
}
const nameOf = (e, i, n) => e.what || e.net || (n > 1 ? `Reading ${i + 1}` : "Reading");
const wantOf = (e) => e.what || e.net ? e.label : e.label.replace(/^[=<>≈~]\s*/, (x) => ({ "=": "", "<": "under ", ">": "over ", "≈": "about ", "~": "about " })[x.trim()] ?? x);

export class BringUpView {
  constructor(ws, el) {
    this.ws = ws; this.pid = ws.pid; this.el = el; this.at = null;
    this.off = ws.ev.on("bringup", () => { if (this.el.isConnected) this.load(); else if (typeof this.off === "function") this.off(); });
    this.load();
  }

  async load() {
    if (this.el.contains(document.activeElement) && document.activeElement.tagName === "INPUT" && document.activeElement.value && this.d) return;      // not under someone's typing
    try { this.d = await api(`/api/projects/${enc(this.pid)}/bringup`); } catch (e) { clear(this.el).appendChild(h("div.small.muted", e.message)); return; }
    this.render();
  }

  get steps() { return (this.d.sections || []).flatMap((s) => s.items.map((it) => ({ ...it, section: s.title }))); }
  res(it) { return (this.d.results || {})[it.key] || {}; }

  render() {
    const d = this.d, el = clear(this.el);
    if (!this.ws.p.has_pcb && !Object.keys(d.results || {}).length) {
      el.appendChild(h("div.empty", h("div.eicon", icon("activity", 22)), h("h3", "No board yet"),
        h("p", "The first power-on of the built board goes here, step by step: what to measure, where to put the probe, and what a good board reads.")));
      return;
    }
    if (!d.exists || !d.total) {
      el.appendChild(h("div.empty", h("div.eicon", icon("activity", 22)), h("h3", "No bring-up plan yet"),
        h("p", "The first power-on of a built board, step by step: what to measure, where to put the probe, and what a good board reads."),
        btn("sparkles", "Write the plan", { onclick: () => this.ws.ask("Write the bring-up plan for this board: unpowered checks first, then the first power-on with a current limit, each rail, then each interface, with the readings a good board gives and where to put the probe.") }, "primary")));
      return;
    }
    const steps = this.steps;
    if (!this.at || !steps.some((s) => s.key === this.at)) this.at = (steps.find((s) => stepState(s, this.res(s)) === "fail" && !this.res(s).passed) || steps.find((s) => !this.res(s).done) || {}).key || "end";
    this.listEl = h("nav.bb-list", { "aria-label": "Steps" });
    this.cardEl = h("div.bb-card");
    const boardBtn = h("button.btn.sm.bb-board", { onclick: () => menu(boardBtn, [...d.boards.map((b) => ({ label: `Board ${b}`, checked: b === d.current, run: () => this.select(b) })),
      "-", { label: "Another board…", icon: "plus", run: () => this.addBoard() }]) }, `Board ${d.current}`, icon("chevron-down", 12));
    this.countEl = h("span.bb-count");
    el.appendChild(h("div.bb", h("div.bb-side",
      h("div.bb-head", h("b", "Bring-up"), h("div.grow"), boardBtn,
        btn("download", null, { onclick: () => native.save(`/api/projects/${enc(this.pid)}/bringup/report`), "data-tip": "Export the results" }, "sm ghost")),
      h("div.bb-prog", h("div.bu-bar", this.barEl = h("i")), this.countEl), this.listEl), this.cardEl));
    this.renderList();
    this.renderCard();
  }

  renderList() {
    const d = this.d, l = clear(this.listEl);
    let n = 0;
    for (const s of d.sections) {
      l.appendChild(h("div.bb-sec", s.title));
      for (const it of s.items) {
        n += 1;
        const st = stepState(it, this.res(it));
        l.appendChild(h("button.bb-it" + (it.key === this.at ? ".on" : "") + (st ? "." + st : "") + (it.for_ ? ".sub" : ""), { "data-key": it.key, onclick: () => this.go(it.key) },
          h("span.bb-n", st === "pass" ? icon("check", 11) : st === "fail" ? icon("x", 11) : String(n)), h("span", { html: inline(it.text) })));
      }
    }
    const steps = this.steps, done = steps.filter((s) => this.res(s).done).length, bad = steps.filter((s) => stepState(s, this.res(s)) === "fail").length;
    this.barEl.style.width = `${Math.round(100 * done / steps.length)}%`;
    clear(this.countEl).append(`${done} of ${steps.length} done`, bad ? h("em", `${bad} out of range`) : "");
    const on = l.querySelector(".on");
    if (on) on.scrollIntoView({ block: "nearest" });
  }

  go(key) { this.at = key; this.renderList(); this.renderCard(); }
  move(by) {
    const steps = this.steps, i = this.at === "end" ? steps.length : steps.findIndex((s) => s.key === this.at);
    const j = i + by;
    this.go(j >= steps.length ? "end" : steps[Math.max(0, j)].key);
  }

  renderCard() {
    const c = clear(this.cardEl), steps = this.steps, i = steps.findIndex((s) => s.key === this.at);
    this.ro && this.ro.disconnect();
    if (i < 0) { this.renderEnd(c, steps); return; }
    const it = steps[i], r = this.res(it), vals = valuesOf(r), n = it.expects.length;
    const inputs = [];
    const verdict = h("div.bb-verdict");
    const read = () => inputs.map((x) => x.value.trim());
    const now = () => n ? (read().some((v, k) => verdictOf(v, it.expects[k]) === "fail") ? "fail" : read().every((v, k) => verdictOf(v, it.expects[k]) === "pass") ? "pass" : null) : null;
    const paint = () => {
      inputs.forEach((x, k) => { const v = verdictOf(x.value, it.expects[k]); x.parentElement.className = "bb-read" + (v ? " " + v : ""); });
      const st = r.ok === false ? "fail" : now();
      clear(verdict).append(...(st === "fail" ? [this.faultBox(it, read(), r)] : []));
      next.classList.toggle("primary", st !== "fail" && !!(n || r.done));
    };
    const save = (fields) => this.save(it.key, fields);
    const reads = n ? h("div.bb-reads", it.expects.map((e, k) => {
      const x = h("input", { value: vals[k] || "", placeholder: "0.0", inputMode: "decimal", "aria-label": nameOf(e, k, n), oninput: paint,
        onchange: async () => { const v = read(); await save({ values: v, done: v.every(Boolean) }); paint(); this.renderList(); },
        onkeydown: (ev) => { if (ev.key !== "Enter") return; ev.preventDefault(); const nx = inputs[k + 1]; if (nx) nx.focus(); else x.blur(), setTimeout(() => { if (now() === "pass") this.move(1); }, 120); } });
      inputs.push(x);
      return h("label.bb-read", h("span.bb-rn", h("b", nameOf(e, k, n)), e.at ? h("em", `at ${e.at}`) : null), x, h("span.bb-u", e.shown || e.unit),
        h("span.bb-want", icon("check", 13), icon("x", 13), h("span", wantOf(e))));
    })) : null;
    const noteEl = h("input.bb-note", { placeholder: "Note", value: r.note || "", onchange: () => save({ note: noteEl.value }) });
    const next = btn(null, i === steps.length - 1 ? "Finish" : n || r.done ? "Next" : "Skip", { onclick: async () => {
      if (n && now() !== "fail" && !r.done) await save({ values: read(), done: read().every(Boolean) });
      this.move(1);
    } }, n || r.done ? "primary" : "ghost");
    c.append(h("div.bb-top", h("span.bb-where", `${it.for_ ? "Finding the fault" : it.section}, step ${i + 1} of ${steps.length}`)),
      h("div.bb-do", { html: inline(it.text) }),
      it.caution ? h("div.bb-care", icon("triangle-alert", 15), h("span", it.caution)) : null, reads,
      n ? null : h("div.bb-yesno", h("button.btn" + (r.done && r.ok !== false ? ".on" : ""), { onclick: async () => { await save({ done: true, ok: true }); this.move(1); } }, icon("check", 14), "All good"),
        h("button.btn" + (r.ok === false ? ".on" : ""), { onclick: async () => { await save({ done: true, ok: false }); r.ok = false; this.renderList(); this.renderCard(); } }, icon("x", 14), "Something is wrong")),
      verdict, this.picture(it),
      h("div.bb-foot", btn("arrow-left", "Back", { disabled: i === 0 || undefined, onclick: () => this.move(-1) }, "ghost"), noteEl, n && !r.done ? btn(null, "Skip", { onclick: () => this.move(1) }, "ghost") : null, next));
    paint();
    const first = inputs.find((x) => !x.value);
    if (first) first.focus({ preventScroll: true });
  }

  faultBox(it, read, r) {
    const bad = it.expects.map((e, k) => verdictOf(read[k], e) === "fail" ? `${nameOf(e, k, it.expects.length)} reads ${read[k]}${/[a-zΩ°%]$/i.test(read[k]) ? "" : " " + (e.shown || e.unit)}; a good board gives ${wantOf(e)}` : null).filter(Boolean);
    const helped = this.steps.some((s) => s.for_ === it.key);
    return h("div.bb-fault", h("div", h("b", "Out of range"), h("p", bad.length ? bad.join(". ") + "." : "This step did not work as it should."),
      h("p.muted", helped ? "The next steps find out why. Leave the power off until they say otherwise." : "Switch the power off before you look further.")),
      h("div.row", helped ? btn("arrow-right", "Go on finding it", { onclick: () => this.move(1) }, "sm primary")
        : btn("sparkles", "Find out why", { onclick: (e) => { e.currentTarget.disabled = true; this.findOut(it, bad, r); } }, "sm primary")));
  }

  findOut(it, bad, r) {
    this.ws.ask(`Board ${this.d.current} failed a bring-up step.\nStep [${it.key}]: ${it.text}\n${bad.length ? bad.join("\n") : "It did not work."}${r.note ? `\nMy note: ${r.note}` : ""}\n` +
      "Look at the readings so far and the schematic, tell me the most likely causes in two or three sentences, and add the measurements that tell them apart to the plan. Do not change the design yet.", true);
  }

  // the board, with what this step touches picked out: the parts it names, the pins of a net it reads
  picture(it) {
    if (!(this.ws.p && this.ws.p.has_pcb)) return null;
    const cv = h("canvas.tl-canvas"), box = h("div.bb-pic", cv);
    this.boardData = this.boardData || Promise.all([api(`/api/projects/${enc(this.pid)}/board`), api(`/api/projects/${enc(this.pid)}/board-at/now`)]);
    this.boardData.then(([b, now]) => {
      const refs = new Set(), nets = new Set(), pads = [], fps = Object.fromEntries((b.footprints || []).map((f) => [f.ref, f]));
      for (const e of it.expects) { if (e.net) nets.add(e.net); for (const m of String(e.at || "").matchAll(/([A-Za-z]+\d+)(?:[.\s-]*(?:pin\s*)?([\w]+))?/g)) if (fps[m[1]]) { refs.add(m[1]); const p = (fps[m[1]].pads || []).find((q) => q.n === m[2]); if (p) pads.push(p); } }
      for (const m of it.text.matchAll(/\b([A-Z]{1,4}\d{1,4})\b/g)) if (fps[m[1]]) refs.add(m[1]);
      const short = (t) => String(t || "").split("/").pop();
      if (!pads.length) for (const n of nets) for (const f of b.footprints || []) for (const p of f.pads || []) if (p.net && short(p.net) === short(n) && (refs.has(f.ref) || /^TP/.test(f.ref))) pads.push(p);
      if (!refs.size && !pads.length) { box.remove(); return; }
      const film = new Film(cv, [16, 16, 16, 16]);
      film.setShapes(partShapes(b));
      let whole = false;
      const draw = () => {
        const pts = [...pads.map((p) => [p.x, p.y]), ...[...refs].map((x) => [fps[x].x, fps[x].y])];
        film.bounds = null;
        film.fit(now.picture);
        if (!whole) {
          const [x0, y0, x1, y1] = film.bounds, xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]), m = Math.max(7, (x1 - x0) * 0.12);
          film.bounds = [Math.max(x0, Math.min(...xs) - m), Math.max(y0, Math.min(...ys) - m), Math.min(x1, Math.max(...xs) + m), Math.min(y1, Math.max(...ys) + m)];
        }
        film.draw(now.picture, { dim: 0.55 });
        const { ox, oy, k } = film.xf, g = film.ctx, dpr = Math.min(2, window.devicePixelRatio || 1), acc = getComputedStyle(box).getPropertyValue("--accent").trim() || "#f0884f";
        g.lineWidth = 2 * dpr; g.strokeStyle = acc; g.fillStyle = acc; g.font = `600 ${12 * dpr}px -apple-system, system-ui, sans-serif`; g.textAlign = "center";
        const top = {};                                    // where a part's name goes: over its ring
        for (const p of pads) { const r = Math.max(7 * dpr, Math.max(p.w || 1, p.h || 1) * 0.75 * k); g.beginPath(); g.arc(ox + p.x * k, oy + p.y * k, r, 0, 7); g.stroke();
          const f = (b.footprints || []).find((q) => (q.pads || []).includes(p)); if (f) top[f.ref] = Math.min(top[f.ref] ?? 1e9, oy + p.y * k - r); }
        for (const x of refs) {
          const f = fps[x], ps = f.pads || [], r = Math.max(12 * dpr, Math.max(1.4, ...ps.map((p) => Math.hypot(p.x - f.x, p.y - f.y) + 0.8)) * k);
          if (!pads.length) { g.beginPath(); g.arc(ox + f.x * k, oy + f.y * k, r, 0, 7); g.stroke(); }
          g.fillText(x, ox + f.x * k, (pads.length ? Math.min(top[x] ?? 1e9, oy + Math.min(f.y, ...ps.map((p) => p.y - (p.h || 0) / 2)) * k) : oy + f.y * k - r) - 6 * dpr);
        }
      };
      box.appendChild(h("div.bb-pt", h("button.btn.sm", { onclick: (e) => { whole = !whole; e.currentTarget.textContent = whole ? "Close up" : "Whole board"; draw(); } }, "Whole board"),
        h("button.btn.sm", { onclick: () => { this.ws.show("board"); this.ws.view("board").highlight({ refs: [...refs], nets: [...nets] }); } }, "Open the board")));
      this.ro = new ResizeObserver(draw);
      this.ro.observe(cv);
    }).catch(() => box.remove());
    return box;
  }

  renderEnd(c, steps) {
    const bad = steps.filter((s) => stepState(s, this.res(s)) === "fail"), left = steps.filter((s) => !this.res(s).done);
    c.append(h("div.bb-end", h("div.bb-ic" + (bad.length ? ".bad" : left.length ? "" : ".ok"), icon(bad.length ? "triangle-alert" : left.length ? "list-checks" : "badge-check", 26)),
      h("h2", bad.length ? `Board ${this.d.current} has ${bad.length} step${bad.length === 1 ? "" : "s"} out of range` : left.length ? `${left.length} step${left.length === 1 ? "" : "s"} left on board ${this.d.current}` : `Board ${this.d.current} works`),
      h("p.muted", bad.length ? "What you found can go straight into the next revision." : left.length ? "Skipped steps can be done in any order." : "Every step passed. The results are kept with the project."),
      h("div.row", bad.length ? btn("git-branch", "Start the next revision", { onclick: () => this.ws.show("revisions") }, "primary") : null,
        bad.length || left.length ? btn("arrow-left", bad.length ? "To the first of them" : "To the first one left", { onclick: () => this.go((bad[0] || left[0]).key) }) : null,
        btn("plus", "Another board", { onclick: () => this.addBoard() }, bad.length || left.length ? "" : "primary"), btn("download", "Results", { onclick: () => native.save(`/api/projects/${enc(this.pid)}/bringup/report`) }))));
  }

  async save(key, fields) {
    try {
      const r = await api(`/api/projects/${enc(this.pid)}/bringup`, { body: { board: this.d.current, key, ...fields } });
      this.d.results[key] = r;
      this.renderList();
      // the last reading of a fault-finding round goes back to Claude by itself
      const it = this.steps.find((s) => s.key === key);
      if (it && it.for_) {
        const round = this.steps.filter((s) => s.for_ === it.for_);
        if (round.every((s) => this.res(s).done) && !this.sent) { this.sent = it.for_; toast("All readings taken", "ok", 8000, { label: "Send them to Claude", run: () => this.ws.ask(`I have taken the readings for step [${it.for_}] on board ${this.d.current}. What is the fault, and what do we do about it?`, true) }); }
      }
      return r;
    } catch (e) { toast(e.message, "error"); return {}; }
  }

  async select(b) { this.d = await api(`/api/projects/${enc(this.pid)}/bringup`, { body: { select: b } }); this.at = null; this.sent = null; this.render(); }

  async addBoard() {
    const serial = await promptDialog({ title: "Another board", label: "Serial number or name", value: String(this.d.boards.length + 1), ok: "Add" });
    if (!serial) return;
    this.d = await api(`/api/projects/${enc(this.pid)}/bringup`, { body: { add_board: serial } });
    this.at = null; this.sent = null;
    this.render();
  }
}

// the bench page as a view of the workspace
export class BringUpPanel {
  constructor(el, ws) { this.holder = h("div.bb-view"); el.appendChild(this.holder); this.view = new BringUpView(ws, this.holder); }
  shown() { this.view.load(); }
}
