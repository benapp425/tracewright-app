// The Overview tab: a project at a glance. The board's picture and where the design is, what to do
// next (each a click away: a message to Claude, a view, a command), the numbers that matter (checks,
// board, parts, cost), and what happened lately.
import { h, clear, api, fmtTime, btn } from "./util.js";
import { icon } from "./icons.js";
import { runCommand } from "./app.js";

const enc = encodeURIComponent;

export class OverviewPanel {
  constructor(el, ws) {
    this.ws = ws; this.pid = ws.pid;
    this.el = h("div.ov");
    el.appendChild(h("div.panel", h("div.panel-inner.ov-inner", this.el)));
    for (const e of ["checks.done", "board.changed", "stages", "history.snapshot", "bom.changed", "agent.done"]) ws.ev.on(e, () => this.soon());
    this.skeleton();
    this.load();
  }

  // the page's shape while the project is read, so nothing jumps when it arrives
  skeleton() {
    const line = (w, hh) => h("div.skeleton", { style: { width: w, height: hh + "px", borderRadius: "6px" } });
    this.el.append(h("section.ov-hero", h("div.ov-hi.sk", line("60%", 34), line("90%", 14), line("72%", 14), line("150px", 36)), h("div.ov-pic.wait")),
      h("section.ov-facts", [0, 1, 2, 3].map(() => h("div.ov-fact", line("50%", 11), line("70%", 22), line("85%", 11)))));
  }

  shown() { this.load(); }
  soon() { clearTimeout(this.t); this.t = setTimeout(() => this.load(), 800); }

  async load() {
    try { this.d = await api(`/api/projects/${enc(this.pid)}/overview`); } catch (e) { clear(this.el).appendChild(h("div.small.muted", e.message)); return; }
    const key = JSON.stringify(this.d) + !!(this.ws.chat && this.ws.chat.busy);
    if (key === this.key) return;                          // nothing new: leave the page alone
    this.key = key;
    this.render();
  }

  act(a) {
    if (!a) return;
    if (a.kind === "chat") { this.ws.ask(a.text); }
    else if (a.kind === "tab") this.ws.show(a.tab);
    else if (a.kind === "command") runCommand(a.name);
  }

  render() {
    const d = this.d, p = d.project, b = d.board, c = d.checks, bom = d.bom;
    const el = clear(this.el);
    el.classList.toggle("first", !this.drawn); this.drawn = true;
    const stages = p.stages || [];
    const working = !!(this.ws.chat && this.ws.chat.busy);
    const next = d.next || [], first = next[0], rest = next.slice(1);
    el.appendChild(h("section.ov-hero" + (d.has_pcb ? "" : ".plain"),
      h("div.ov-hi",
        h("h1", p.name),
        p.description ? h("p.ov-desc", p.description) : null,
        working ? h("div.ov-first.run", h("span.rp-dot"), h("span", "Claude is working on the design."), btn(null, "See the run", { onclick: () => this.ws.mission() }, "sm"))
        : first ? h("div.ov-first",
          btn(null, first.title, { onclick: () => this.act(first.action), "data-tip": hintOf(first) }, "primary lg"),
          h("span", first.detail)) : null),
      d.has_pcb ? h("button.ov-pic.wait", { onclick: () => this.ws.show("board"), "aria-label": "Open the board" }, h("img", { src: `/api/projects/${enc(this.pid)}/thumb?w=1200&v=${encodeURIComponent(d.picture || "")}`, alt: "", decoding: "async",
        onload: (e) => e.target.parentNode.classList.remove("wait"), onerror: (e) => e.target.parentNode.remove() })) : null));
    el.appendChild(h("section.ov-track", { role: "list", "aria-label": "Design stages" }, stages.map((s) => h("button.ov-st." + s.status,
      { role: "listitem", "data-tip": s.note || s.description || s.title, onclick: () => this.ws.stagesPop(this.ws.stageEl) }, h("i", s.status === "done" ? icon("check", 9) : null), h("span", s.title)))));
    const cc = (c && c.counts) || {}, n = (k, w) => `${k} ${w}${k === 1 ? "" : "s"}`;
    const w = (c && c.waived) || {}, waived = w.total != null ? w.total : (w.error || 0) + (w.warning || 0) + (w.info || 0);
    const pct = b && b.nets ? Math.round(100 * b.routed / b.nets) : 0;
    el.appendChild(h("section.ov-facts",
      fact("Checks", c && c.stale ? "Out of date" : c ? (cc.error ? n(cc.error, "error") : cc.warning ? n(cc.warning, "warning") : "Passing") : "Not run",
        c && c.stale ? `Last run ${fmtTime(c.generated)}` : c ? [cc.error && cc.warning ? n(cc.warning, "warning") : null, waived ? `${waived} waived` : null, cc.info ? n(cc.info, "note") : null].filter(Boolean).join(", ") || "Nothing found" : `${d.check_count || ""} checks`,
        c && c.stale ? "" : c ? (cc.error ? "bad" : cc.warning ? "warn" : "ok") : "", () => this.ws.show("checks")),
      fact("Board", b ? `${b.w} × ${b.h} mm` : "None yet", b ? `${b.layers} layers, ${b.placed < b.parts ? `${b.placed} of ${b.parts} parts placed` : pct < 100 ? `${pct}% routed` : "fully routed"}` : "Comes after the schematic", "", () => this.ws.show("board")),
      fact("Parts", bom && bom.parts ? String(bom.parts) : "None yet", bom && bom.parts ? (bom.no_lcsc ? `${bom.no_lcsc} without an LCSC code` : `${bom.lines} different${(bom.lib_known || 0) < (bom.codes || 0) ? "" : `, ${bom.extended} Extended`}`) : "Chosen with the schematic", bom && bom.no_lcsc ? "warn" : "", () => this.ws.show("bom")),
      fact("5 boards", d.estimate ? `$${Math.round(d.estimate)}` : "–", !d.estimate ? "Needs a board" : !d.estimate_parts ? "Without parts, not priced yet" : d.sourcing === "self" ? "Boards, stencil and parts" : "Made and assembled at JLC", "",
        () => this.ws.show(d.estimate_parts ? "outputs" : "bom"))));
    const act = d.activity || [];
    if (rest.length || act.length) el.appendChild(h("section.ov-cols" + (rest.length ? "" : ".one"),
      rest.length ? h("div", h("h2.ov-h", "Also to do"), h("div.ov-list", rest.map((x) => h("button.ov-row", { onclick: () => this.act(x.action), "data-tip": hintOf(x) },
        h("div.grow", h("b", x.title), h("span", x.detail)), icon("chevron-right", 14))))) : null,
      act.length ? h("div", h("h2.ov-h", "Recent", h("button.linkbtn", { onclick: () => this.ws.show("history") }, "History")),
        h("div.ov-list", act.map((a) => h("button.ov-row.slim", { onclick: () => a.kind === "conversation" ? this.openChat(a.sid) : this.ws.show("history") },
          h("span.grow.ellipsis", a.text), h("span.when", fmtTime(a.when)))))) : null));
  }

  openChat(sid) { if (this.ws.chatPane.classList.contains("collapsed")) this.ws.toggleChat(); this.ws.chat.useSession(sid); }
}

const hintOf = (n) => n.action.kind === "chat" ? "Writes the request in the message box, for you to send" : null;

function fact(label, value, sub, cls, onclick) {
  return h("button.ov-fact" + (cls ? "." + cls : ""), { onclick }, h("span.l", label), h("b", value), h("span.s", sub));
}
