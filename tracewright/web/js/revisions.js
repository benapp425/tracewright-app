// The next revision: what was wrong with the board that was built, and what changes (respin.py). A list you and Claude
// share: you add what you found (the bench and the review add theirs), Claude works through it and closes each item with
// its cause and its change; beside it, the board as it was built and as it is now.
import { h, clear, api, toast, btn, confirmDialog, fmtTime } from "./util.js";
import { icon } from "./icons.js";
import { native } from "./native.js";
import { Compare } from "./compare.js";
import { changeRows } from "./changes.js";

const enc = encodeURIComponent;

export class RevisionsView {
  constructor(el, ws) {
    this.el = el; this.ws = ws; this.pid = ws.pid; this.openItem = null;
    this.box = h("div.revs");
    el.appendChild(h("div.panel", this.box));
    for (const e of ["revisions", "history.snapshot", "bringup"]) ws.ev.on(e, () => { if (this.el.classList.contains("on")) this.load(); else this.stale = true; });
    this.load();
  }

  shown() { this.load(); }

  async load() {
    if (this.box.contains(document.activeElement) && /^(TEXTAREA|INPUT)$/.test(document.activeElement.tagName) && document.activeElement.value) return;   // not under someone's typing
    try { this.d = await api(`/api/projects/${enc(this.pid)}/revisions`); } catch (e) { toast(e.message, "error"); return; }
    this.render();
  }

  async post(body) {
    try { const r = await api(`/api/projects/${enc(this.pid)}/revisions`, { body }); return r || {}; }
    catch (e) { toast(e.message, "error"); return null; }
  }

  render() {
    const d = this.d, b = clear(this.box);
    if (d.open) this.renderOpen(b, d.open); else this.renderNew(b);
    if (d.past.length) b.appendChild(h("section.rv-past", h("h3", "Earlier revisions"), d.past.map((r) => h("details", h("summary", h("b", `Rev ${r.rev}`),
      h("span", `${r.items.length} change${r.items.length === 1 ? "" : "s"} from rev ${r.from}`), h("em", fmtTime(r.finished || r.started))),
      h("ul", r.items.map((it) => h("li", it.text, it.change ? h("span", it.change) : null))),
      btn("download", "Change list", { onclick: () => this.save(r) }, "sm ghost")))));
  }

  // ------------------------------------------------------------------ starting one
  renderNew(b) {
    const d = this.d, picked = new Set(d.suggest.map((_, i) => i));
    const text = h("textarea", { rows: 4, placeholder: "One change per line. The regulator runs hot. J3 is too close to the edge. Add a test point on SDA.", "aria-label": "What to change" });
    const rev = h("input", { value: d.next, "aria-label": "Name of the new revision", maxLength: 12 });
    const go = btn("git-branch", "Start the revision", { onclick: async () => {
      const items = [...d.suggest.filter((_, i) => picked.has(i)), ...text.value.split("\n").map((t) => t.trim()).filter(Boolean).map((t) => ({ text: t, source: "you" }))];
      go.disabled = true;
      const r = await this.post({ action: "start", rev: rev.value, items });
      go.disabled = false;
      if (r) { text.value = ""; toast(`Rev ${r.rev} started. Rev ${r.from} is kept as it was built.`, "ok"); this.load(); }
    } }, "primary");
    b.append(h("header", h("h1", `Rev ${d.current}`), h("p", "Built it and found something to change? Start the next revision. The board you built is kept as it is, and every change is listed with its cause.")),
      h("section.rv-new",
        d.suggest.length ? h("div.rv-sug", h("h3", "Found so far"), d.suggest.map((s, i) => h("label", h("input", { type: "checkbox", checked: true, onchange: (e) => { if (e.target.checked) picked.add(i); else picked.delete(i); } }),
          h("span", s.text), h("em", d.sources[s.source])))) : null,
        h("h3", d.suggest.length ? "Anything else" : "What should change"), text,
        h("div.rv-go", h("label", "New revision", rev), h("div.grow"), go)));
  }

  // ------------------------------------------------------------------ one under way
  renderOpen(b, r) {
    const n = r.items.length, left = r.items.filter((it) => it.status === "open").length, busy = this.ws.chat && this.ws.chat.busy;
    const work = btn("sparkles", left === n ? "Have Claude make the changes" : "Carry on with Claude", { disabled: busy || !left || undefined, "data-tip": busy ? "Claude is working" : null, onclick: () => this.ws.ask(
      `Work through the change list for rev ${r.rev} (the revision tool). For each open item: find the cause in the schematic, the board or the data sheet, make the smallest change that cures it, check it, and close the item with its cause, the change and the parts touched. The rest of the board is known to work: leave it as it is. When the list is done, run all the checks and tell me what changed.`, true) }, left ? "primary" : "");
    const done = btn("check", `Finish rev ${r.rev}`, { onclick: async () => {
      const x = await this.post({ action: "finish" });
      if (x) { toast(`Rev ${x.rev} is finished: ${x.path}`, "ok"); this.load(); }
    } }, left ? "" : "primary");
    const add = h("input.rv-add", { placeholder: "Add a change", "aria-label": "Add a change", onkeydown: async (e) => {
      if (e.key !== "Enter" || !add.value.trim()) return;
      const t = add.value; add.value = "";
      if (await this.post({ action: "add", items: [{ text: t, source: "you" }] })) { await this.load(); const a = this.box.querySelector(".rv-add"); a && a.focus(); } else add.value = t;
    } });
    b.append(h("header", h("div.rv-ht", h("h1", `Rev ${r.rev}`), h("div.grow"), btn("download", "Change list", { onclick: () => this.save(r) }, "sm ghost"), !left && n ? done : null, left ? work : null),
      h("p", `From rev ${r.from}, started ${fmtTime(r.started)}. ${n ? left ? `${n - left} of ${n} changes made.` : "Every change is made." : "Say what should change."}`)),
      h("section.rv-list", r.items.map((it) => this.item(it)), h("div.rv-addrow", icon("plus", 15), add)));
    if (this.d.suggest.length) b.appendChild(h("section.rv-more", h("h3", "Also found"), this.d.suggest.map((s) => h("div.rv-srow", h("span", s.text), h("em", this.d.sources[s.source]),
      btn("plus", "Add", { onclick: async () => { if (await this.post({ action: "add", items: [s] })) this.load(); } }, "sm")))));
    const ch = this.d.changed || {}, rows = changeRows(ch);
    if (rows.length) b.appendChild(h("section.rv-diff", h("h3", `Changed since rev ${r.from}`),
      ch.board && !ch.board.error && r.base ? new Compare(this.ws, { hash: r.base, message: `Rev ${r.from} as built` }).inline() : null,
      h("dl.hv-rows", rows.map(([ic, t, text]) => h("div", h("dt", icon(ic, 14), t), h("dd", text))))));
  }

  item(it) {
    const open = this.openItem === it.id, st = it.status;
    const row = h("div.rv-it." + st + (open ? ".open" : ""),
      h("button.rv-h", { "aria-expanded": String(open), onclick: () => { this.openItem = open ? null : it.id; this.render(); } },
        h("span.rv-ic", st === "done" ? icon("check", 12) : st === "not_needed" ? icon("minus", 12) : null), h("span.rv-t", it.text), it.source !== "you" ? h("em", this.d.sources[it.source]) : null),
      open || st !== "open" && (it.change || it.cause) ? h("div.rv-b",
        it.cause ? h("p", h("b", st === "not_needed" ? "No change" : "Cause"), it.cause) : null, it.change ? h("p", h("b", "Change"), it.change) : null,
        it.refs && it.refs.length ? h("p", h("b", "Parts"), h("button.linkish", { onclick: () => { this.ws.show("board"); this.ws.view("board").highlight({ refs: it.refs }); } }, it.refs.join(", "))) : null,
        open ? h("div.row", st === "open" ? btn("message-square", "Ask Claude about it", { onclick: () => this.ws.ask(`About change ${it.id} for the next revision, "${it.text}": `) }, "sm")
          : btn("undo-2", "Open it again", { onclick: async () => { if (await this.post({ action: "edit", id: it.id, status: "open" })) this.load(); } }, "sm"),
          h("div.grow"), btn("trash-2", null, { "data-tip": "Take it off the list", onclick: async () => {
            if (await confirmDialog({ title: "Take this off the list?", text: it.text, ok: "Take it off" }) && await this.post({ action: "remove", id: it.id })) this.load();
          } }, "sm ghost")) : null) : null);
    return row;
  }

  save(r) { native.save(`/api/projects/${enc(this.pid)}/revisions/${enc(r.rev)}/list`); }
}
