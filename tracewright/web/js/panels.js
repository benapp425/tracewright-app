// Files, history (with GitHub), outputs and the brief / docs.
import { h, clear, api, toast, fmtTime, fmtSize, lightbox, upload, btn, confirmDialog } from "./util.js";
import { icon } from "./icons.js";
import { markdown } from "./markdown.js";
import { native, isNative } from "./native.js";
import { state } from "./app.js";
import { OrderPanel } from "./order.js";
import { Compare } from "./compare.js";
import { changeRows, ofTheAppPath } from "./changes.js";
import { SimView, simRuns, simState } from "./sims.js";

const enc = encodeURIComponent;
const IMG = /\.(png|jpe?g|gif|svg|webp)$/i;

function fileUrl(pid, path, raw = true) { return `/api/projects/${enc(pid)}/file?path=${enc(path)}${raw ? "&raw=1" : ""}`; }

export function fileIcon(name, dir) {
  if (dir) return "folder";
  const n = name.toLowerCase();
  if (n.endsWith(".kicad_pcb")) return "circuit-board";
  if (n.endsWith(".kicad_sch")) return "waypoints";
  if (n.endsWith(".kicad_pro")) return "folder-open";
  if (IMG.test(n)) return "image";
  if (/\.(md|txt|rpt|log)$/.test(n)) return "file-text";
  if (/\.(py|json|js|sh|toml|ya?ml|kicad_dru|kicad_sym|kicad_mod|net|csv)$/.test(n)) return "file-code";
  if (/\.(zip|gz|tgz)$/.test(n)) return "package";
  if (/\.(step|stp|wrl|glb)$/.test(n)) return "box";
  if (/\.(gbr|gtl|gbl|gto|gbo|gts|gbs|gko|drl)$/.test(n)) return "layers";
  if (n.endsWith(".pdf")) return "file";
  return "file";
}

function openFile(ws, path) {
  if (isNative) native.openPath(ws.p.root + "/" + path);
  else window.open(fileUrl(ws.pid, path), "_blank", "noopener");
}

function revealFile(ws, path) {
  if (isNative) native.reveal(ws.p.root + "/" + path);
  else api(`/api/projects/${enc(ws.pid)}/reveal`, { body: { path } });
}

async function viewFile(ws, path, into) {
  const pid = ws.pid;
  clear(into);
  const name = path.split("/").pop();
  const server = state.info && state.info.server_mode;
  into.appendChild(h("div.fhead", icon(fileIcon(name), 15), h("b.ellipsis", name), h("span.small.faint.ellipsis", path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : ""), h("div.grow"),
    server ? null : btn("external-link", "Open", { onclick: () => openFile(ws, path), "data-tip": isNative ? "Open in default app" : "Open in new tab" }, "sm ghost"),
    server ? null : btn("folder", null, { onclick: () => revealFile(ws, path), "data-tip": "Show in Finder" }, "sm ghost"),
    btn("download", null, { onclick: () => native.save(fileUrl(pid, path) + "&download=1"), "data-tip": "Download" }, "sm ghost")));
  const body = h("div");
  into.appendChild(body);
  if (IMG.test(path)) { body.appendChild(h("img.preview", { src: fileUrl(pid, path) + "&t=" + Date.now(), onclick: (e) => lightbox(e.target.src) })); return; }
  if (/\.pdf$/i.test(path)) { into.appendChild(h("iframe", { src: fileUrl(pid, path), style: { top: "42px", height: "calc(100% - 42px)" } })); return; }
  if (/\.(zip|step|stp|wrl|glb|drl)$/i.test(path)) {
    body.appendChild(h("div.empty.plain", { style: { marginTop: "40px" } }, h("div.eicon", icon(fileIcon(name), 22)), h("h3", name), h("p", "No preview available.")));
    return;
  }
  try {
    const f = await api(`/api/projects/${enc(pid)}/file?path=${enc(path)}`);
    if (typeof f === "string") { body.appendChild(h("pre.code", f)); return; }
    if (/\.md$/i.test(path)) body.appendChild(h("div.md.doc", { html: markdown(f.text) }));
    else body.appendChild(h("pre.code", f.text + (f.truncated ? "\n\n… (truncated)" : "")));
  } catch (e) { body.appendChild(h("div.empty.plain", h("p", e.message))); }
}

// what Tracewright keeps in a project for itself: its settings, its toolkit's launcher, Claude's notes on the project
const ofTheApp = (e) => /^\./.test(e.name) || ["tw", "tw.cmd", "tracewright.json", "CLAUDE.md"].includes(e.name);

export class FilesPanel {
  constructor(el, ws) {
    this.pid = ws.pid; this.ws = ws; this.path = "";
    this.list = h("div.flist"); this.view = h("div.fview");
    el.appendChild(h("div.split2", this.list, this.view));
    this.load("");
  }
  shown() { if (!this.opening) this.load(this.path); }

  // a file: its folder listed, the file shown
  async open(path) {
    this.opening = true;
    const dir = path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
    await this.load(dir);
    this.opening = false;
    const it = [...this.list.querySelectorAll(".fitem")].find((x) => x.dataset.path === path);
    this.list.querySelectorAll(".fitem").forEach((x) => x.classList.toggle("on", x === it));
    if (it) it.scrollIntoView({ block: "nearest" });
    viewFile(this.ws, path, this.view);
  }

  async load(path) {
    this.path = path;
    let d;
    try { d = await api(`/api/projects/${enc(this.pid)}/files?path=${enc(path)}`); } catch (e) { toast(e.message, "error"); return; }
    clear(this.list);
    const crumbs = h("div.crumbs", h("a", { onclick: () => this.load("") }, "project"));
    let acc = "";
    for (const part of (d.path || "").split("/").filter(Boolean)) { acc += (acc ? "/" : "") + part; const p = acc; crumbs.append(h("span.cs", "/"), h("a", { onclick: () => this.load(p) }, part)); }
    const picker = h("input", { type: "file", multiple: true, style: { display: "none" }, onchange: async () => {
      if (!picker.files.length) return;
      try {
        const r = await upload(`/api/projects/${enc(this.pid)}/upload`, [...picker.files], { dir: d.path || "uploads" });
        toast(`Uploaded ${r.saved.length} file${r.saved.length === 1 ? "" : "s"}`, "ok"); this.load(this.path);
      } catch (e) { toast(e.message, "error"); }
    } });
    this.list.appendChild(h("div.listhead", h("div.grow", crumbs), picker,
      btn("upload", null, { "data-tip": "Upload files", onclick: () => picker.click() }, "sm ghost")));
    if (d.path) this.list.appendChild(h("div.fitem.dir", { onclick: () => this.load(d.path.split("/").slice(0, -1).join("/")) }, icon("arrow-left", 14), h("span.fn", "..")));
    const support = d.path ? [] : d.entries.filter(ofTheApp);
    const shown = this.all ? d.entries : d.entries.filter((e) => !support.includes(e));
    for (const e of shown) {
      const it = h("div.fitem" + (e.dir ? ".dir" : ""), { "data-path": e.path, onclick: () => {
        if (e.dir) this.load(e.path);
        else { this.list.querySelectorAll(".fitem").forEach((x) => x.classList.remove("on")); it.classList.add("on"); viewFile(this.ws, e.path, this.view); }
      }, ondblclick: () => { if (!e.dir && !(state.info && state.info.server_mode)) openFile(this.ws, e.path); } },
        icon(fileIcon(e.name, e.dir), 15), h("span.fn", e.name), e.dir ? icon("chevron-right", 13) : h("span.sz", fmtSize(e.size)));
      this.list.appendChild(it);
    }
    if (!d.entries.length) this.list.appendChild(h("div.small.muted", { style: { padding: "14px" } }, "Empty folder"));
    if (support.length) this.list.appendChild(h("button.fmore", { onclick: () => { this.all = !this.all; this.load(this.path); } },
      this.all ? "Hide the app's own files" : `Show the app's own files (${support.length})`));
    if (!this.view.firstChild && !this.opening) {
      const first = shown.find((e) => /^(README|BRIEF)\.md$/i.test(e.name)) || shown.find((e) => !e.dir);
      if (first) {
        const it = [...this.list.querySelectorAll(".fitem")].find((x) => x.dataset.path === first.path);
        if (it) it.classList.add("on");
        viewFile(this.ws, first.path, this.view);
      } else this.view.appendChild(h("div.empty.plain", { style: { marginTop: "70px" } }, h("div.eicon", icon("folder-open", 22)), h("h3", "Project files"), h("p", "Select a file to preview it.")));
    }
  }
}

export class HistoryPanel {
  constructor(el, ws) {
    this.pid = ws.pid; this.ws = ws;
    this.gh = h("div.ghcard");
    this.list = h("div.hscroll");
    this.view = h("div.fview");
    el.appendChild(h("div.split2", h("div.histcol", h("div.listhead", h("b", "History"), h("div.grow"), this.ghBtn = h("button.btn.sm.ghost", { style: { display: "none" }, "data-tip": "Sync this project with a private repository", onclick: () => { this.gh.classList.toggle("open"); } }, icon("git-branch", 13), "GitHub"),
      h("button.btn.sm.ghost", { onclick: () => ws.timelapse(), "data-tip": "Play back every change" }, icon("play", 13), "Timelapse")), this.gh, this.list), this.view));
    ws.ev.on("github.status", (e) => this.renderGh(e));
    this.reload();
  }
  shown() { this.reload(); }

  async github(action, body) {
    try {
      const r = await api(`/api/projects/${enc(this.pid)}/github/${action}`, { body: body || {} });
      this.renderGh(r);
      if (action === "pull") toast(r.pulled ? `Pulled ${r.pulled} commit${r.pulled === 1 ? "" : "s"} from GitHub` : "Already up to date", "ok");
      if (action === "push") toast("Pushed to GitHub", "ok");
      this.reload(false);
    } catch (e) { toast(e.message, "error"); this.reload(); }
  }

  renderGh(g) {
    const b = clear(this.gh);
    this.gh.classList.toggle("off", !!g && !g.connected);
    this.ghBtn.style.display = g && !g.connected ? "" : "none";
    if (!g) return;
    if (!g.connected) {
      const repo = h("input", { placeholder: "New repository, owner/name or URL" });
      b.append(h("div.row", icon("git-branch", 15), h("b", "GitHub"), h("span.grow"), g.token ? null : h("a.small", { onclick: () => location.hash = "#/settings/github" }, "Add token")),
        h("div.small.muted", "Sync this project with a private repository."),
        h("div.row", h("div.grow", repo), btn("link", "Connect", { onclick: (ev) => { ev.currentTarget.disabled = true; this.github("connect", { repo: repo.value, private: true }); } }, "sm")));
      return;
    }
    const auto = h("input", { type: "checkbox", checked: g.auto_push !== false, onchange: () => this.github("settings", { auto_push: auto.checked }) });
    const sync = g.error ? h("span.small.err-t", g.error) : h("span.small.muted", g.ahead || g.behind ? `${g.ahead} to push · ${g.behind} to pull` : "In sync");
    b.append(h("div.row", icon("git-branch", 15), h("b", "GitHub"), h("a.small.ellipsis", { onclick: () => native.openURL(g.url) }, g.repo || ""), h("span.grow"), sync),
      h("div.row", btn("cloud-upload", "Push", { onclick: () => this.github("push") }, "sm"), btn("cloud-download", "Pull", { onclick: () => this.github("pull") }, "sm"),
        h("span.grow"), h("label.row.small", { style: { cursor: "pointer" } }, h("label.switch", auto, h("span.track")), "Push after each turn")));
  }

  async reload(gh = true) {
    if (gh) api(`/api/projects/${enc(this.pid)}/github?fetch=1`).then((g) => this.renderGh(g)).catch(() => clear(this.gh));
    let d;
    try { d = await api(`/api/projects/${enc(this.pid)}/history`); } catch (e) { toast(e.message, "error"); return; }
    clear(this.list);
    this.latest = d.length ? d[0].hash : null;
    if (!d.length) this.list.appendChild(h("div.small.muted", { style: { padding: "14px" } }, "No history yet"));
    for (const c of d) {
      const who = /^(Claude|Before):/.test(c.message) ? "claude" : /^(Imported|Restored)/.test(c.message) ? "" : "user";
      const it = h("div.hitem", { onclick: () => { this.list.querySelectorAll(".hitem").forEach((x) => x.classList.remove("on")); it.classList.add("on"); this.show(c); } },
        h("span.hdot." + who), h("div.grow", h("div.hm", c.message), h("div.hd", h("span", fmtTime(c.date)))));
      this.list.appendChild(it);
    }
    const items = [...this.list.querySelectorAll(".hitem")], at = d.findIndex((c) => this.shownRev && c.hash === this.shownRev);
    if (at >= 0) items[at].classList.add("on");
    else if (d.length) { items[0].classList.add("on"); this.show(d[0]); }
    else if (!this.view.firstChild) this.view.appendChild(h("div.empty.plain", { style: { marginTop: "70px" } }, h("div.eicon", icon("history", 22)), h("h3", "No history yet"),
      h("p", "Each change Claude makes is kept here, and any of them can be undone.")));
  }

  async show(c) {
    this.shownRev = c.hash;
    const r = await api(`/api/projects/${enc(this.pid)}/history/${c.hash}/changes`).catch(() => ({}));
    if (this.shownRev !== c.hash) return;                  // another one was picked meanwhile
    const rows = changeRows(r), files = r.files || [], mine = files.filter(([, f]) => !ofTheAppPath(f)), app = files.length - mine.length;
    const word = { A: "Added", D: "Removed", M: "Changed" };
    const fileRow = ([st, f]) => h("button.hfile", { disabled: st === "D" || undefined, onclick: () => { this.ws.show("files"); const v = this.ws.view("files"); v.open && v.open(f); } },
      icon(fileIcon(f), 14), h("span.ellipsis", f), h("em." + st, word[st] || "Changed"));
    const older = this.latest !== c.hash;
    clear(this.view).appendChild(h("div.hview",
      h("div.hv-head", h("div.grow", h("h2", c.message), h("div.small.muted", new Date(c.date).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }))),
        older && this.ws.p.has_pcb ? btn("columns-2", "Compare with now", { onclick: () => new Compare(this.ws, c).open() }, "sm") : null,
        older ? btn("rotate-ccw", "Go back to this", { onclick: async () => {
          if (!await confirmDialog({ title: "Go back to this version?", text: "The project's files return to how they were then. What you have now is saved first, so you can come back to it.", ok: "Go back" })) return;
          const x = await api(`/api/projects/${enc(this.pid)}/history/restore`, { body: { rev: c.hash } });
          toast("The project is back at that version", "ok"); this.shownRev = x.hash; this.reload();
        } }, "sm") : null),
      r.board && !r.board.error && r.base ? new Compare(this.ws, { hash: r.base }, { to: c.hash }).inline() : null,
      rows.length ? h("dl.hv-rows", rows.map(([ic, t, text]) => h("div", h("dt", icon(ic, 14), t), h("dd", text))))
        : h("p.muted", files.length ? "Only the app's own files changed." : "Nothing changed in this one."),
      mine.length ? h("details.hv-files", { open: !rows.some((x) => x[1] === "Board" || x[1] === "Schematic") || undefined }, h("summary", `${mine.length} file${mine.length === 1 ? "" : "s"}`), mine.map(fileRow),
        app ? h("div.small.muted.hv-app", `and ${app} of the app's own`) : null) : null));
  }
}

export class OutputsPanel {
  constructor(el, ws) {
    this.pid = ws.pid; this.ws = ws;
    this.order = new OrderPanel(ws);
    this.box = h("div.panel");
    el.appendChild(this.box);
    this.log = [];
    ws.ev.on("outputs.start", () => { this.busy = true; this.log = []; this.render(); });
    ws.ev.on("outputs.progress", (e) => { this.log.push(e.text); this.render(); });
    ws.ev.on("outputs.done", (e) => { this.busy = false; if (e.error) toast(e.error, "error"); else toast("Outputs ready: " + e.release, "ok"); this.load(); });
    this.load();
  }
  shown() { this.load(); this.order.load(); }
  async load() { this.data = await api(`/api/projects/${enc(this.pid)}/outputs`).catch(() => ({})); this.render(); }
  generate(renders) { api(`/api/projects/${enc(this.pid)}/outputs/run`, { body: { renders } }).catch((e) => toast(e.message, "error")); }

  render() {
    const b = clear(this.box);
    const inner = h("div.panel-inner");
    b.appendChild(inner);
    inner.appendChild(this.order.el);
    const cs = this.ws.p.checks;
    const ready = cs && cs.counts && !cs.counts.error;
    const any0 = ["release", "fab", "docs", "images"].some((k) => ((this.data || {})[k] || []).length);
    if (!this.ws.p.has_pcb && !any0 && !this.busy) {
      inner.appendChild(h("div.empty", h("div.eicon", icon("package", 22)), h("h3", "No board yet"),
        h("p", "The files for the fab are made from the finished board: Gerbers, drill, BOM, placement, PDFs, STEP and renders.")));
      return;
    }
    inner.appendChild(h("div.checks-head",
      h("div.verdict", h("div.vic" + (ready ? ".ok" : ""), this.busy ? h("span.spinner.lg") : icon("package", 22)),
        h("div", h("div.vt", this.busy ? "Generating outputs…" : "Fab outputs"),
          h("div.vs", "Gerbers, drill, BOM, CPL, PDFs, STEP and renders"))),
      h("div.grow"),
      btn(null, "Without renders", { disabled: this.busy, onclick: () => this.generate(false) }),
      btn("package", "Generate outputs", { disabled: this.busy, onclick: () => this.generate(true) }, "primary")));
    if (cs && cs.counts && cs.counts.error && !this.busy)
      inner.appendChild(h("div.notice.err", icon("circle-alert", 15), h("div.nb", h("b", `${cs.counts.error} check error${cs.counts.error === 1 ? "" : "s"}. `), "Fix them before ordering."),
        btn(null, "View checks", { onclick: () => this.ws.show("checks") }, "sm")));
    if (this.log.length) inner.appendChild(h("div.log", this.log.join("\n")));
    const d = this.data || {};
    const names = { release: ["Release", "package"], fab: ["Fabrication", "layers"], docs: ["Documents", "file-text"], images: ["Images", "image"] };
    let any = false;
    const server = state.info && state.info.server_mode;
    for (const sec of ["release", "fab", "docs", "images"]) {
      if (!d[sec] || !d[sec].length) continue;
      any = true;
      inner.appendChild(h("div.outsec", h("div.label", { style: { marginBottom: "8px" } }, names[sec][0]), d[sec].map((f) => h("div.outfile",
        h("div.oic", icon(fileIcon(f.name), 15)), h("span.n", f.name), h("span.small.faint.tnum", `${fmtSize(f.size)} · ${fmtTime(f.mtime)}`),
        IMG.test(f.name) ? btn("eye", null, { "data-tip": "Preview", onclick: () => lightbox(fileUrl(this.pid, f.path) + "&t=" + f.mtime) }, "sm ghost") : null,
        server ? null : btn("external-link", null, { "data-tip": "Open", onclick: () => openFile(this.ws, f.path) }, "sm ghost"),
        server ? null : btn("folder", null, { "data-tip": "Show in Finder", onclick: () => revealFile(this.ws, f.path) }, "sm ghost"),
        btn("download", null, { "data-tip": "Download", onclick: () => native.save(fileUrl(this.pid, f.path)) }, "sm ghost")))));
    }
    if (!any && !this.busy) inner.appendChild(h("div.empty", h("div.eicon", icon("package", 22)), h("h3", "No outputs yet")));
  }
}

export class DocsPanel {
  constructor(el, ws) {
    this.pid = ws.pid; this.ws = ws; this.el = el;
    this.list = h("div.flist.docs"); this.view = h("div.fview");
    el.appendChild(h("div.split2", this.list, this.view));
    ws.ev.on("sims", () => { if (el.classList.contains("on")) { this.reopen = (this.current || "").startsWith("sim:"); this.load(); } });
    this.load();
  }
  shown() { this.load(); }

  // open one of the simulations (from the sign-off page's evidence)
  openSim(name) { this.current = "sim:" + name; this.reopen = true; this.ws.show("docs"); }

  // Everything is fetched first and the list drawn in one go: loads that overlap (shown, an event) never double it.
  async load() {
    const seq = this.seq = (this.seq || 0) + 1;
    const ls = (path) => api(`/api/projects/${enc(this.pid)}/files?path=${path}`).then((d) => d.entries).catch(() => []);
    const hasSch = this.ws.p && this.ws.p.has_sch;
    const [top, docsDir, build, sims, fw, lib] = await Promise.all([ls(""), ls("docs"), ls("build"), simRuns(this.pid), hasSch ? ls("firmware") : [],
      api(`/api/projects/${enc(this.pid)}/datasheets`).then((d) => d.items || []).catch(() => [])]);
    const bring = fw.some((e) => e.name === "bringup" && e.dir) ? await ls("firmware/bringup") : [];
    if (seq !== this.seq) return;                                   // a newer load is on its way
    const list = document.createDocumentFragment();
    const pick = (it) => { this.list.querySelectorAll(".fitem").forEach((x) => x.classList.remove("on")); it.classList.add("on"); };
    const md = (e) => !e.dir && /\.md$/i.test(e.name);
    const docs = [...top.filter((e) => md(e) && /^(BRIEF|README)\.md$/i.test(e.name)).sort((a, b) => (a.name < b.name ? -1 : 1)),
      ...docsDir.filter(md), ...build.filter((e) => e.name === "readiness.md").map((e) => ({ ...e, name: "readiness (last check)" }))];
    list.appendChild(h("div.listhead", h("b", "Brief & docs")));
    if (!docs.length) list.appendChild(h("div.small.muted", { style: { padding: "12px 14px" } }, "No documents yet."));
    const title = (n) => n.replace(/\.md$/, "").replace(/^(\w)/, (c) => c.toUpperCase()).replace(/-/g, " ");
    const open = (path) => path === "docs/bring-up.md" ? this.ws.show("bringup") : viewFile(this.ws, path, this.view);
    const bu = docs.find((e) => e.path === "docs/bring-up.md");
    if (bu) docs.splice(docs.indexOf(bu), 1);                       // it has a page of its own: Bench, Bring-up
    let first = null;
    for (const e of docs) {
      const it = h("div.fitem" + (e.special ? ".special" : ""), { onclick: () => { pick(it); this.current = e.path; open(e.path); } },
        icon(e.special ? "list-checks" : "file-text", 14), h("span.fn", e.special ? e.name : title(e.name)), h("span.sz", fmtTime(e.mtime)));
      if (e.path === this.current) it.classList.add("on");
      first = first || it;
      list.appendChild(it);
    }
    // the simulations Claude ran (docs/sim): each one's plot, verdict and netlist
    let reopen = null;
    if (sims.length) {
      list.appendChild(h("div.listhead", h("b", "Simulations")));
      for (const r of sims) {
        const key = "sim:" + r.name, [cls, ic] = simState(r);
        const show = () => {
          pick(it); this.current = key;
          new SimView(this.ws, clear(this.view), r, (gone) => { if (gone) this.current = null; this.load(); });
        };
        const it = h("div.fitem", { "data-tip": r.check || r.error || "", onclick: show },
          icon("activity", 14), h("span.fn", r.title || r.name), h("span.sz.sim-dot." + cls, icon(ic, 12)));
        list.appendChild(it);
        if (key === this.current) { it.classList.add("on"); if (this.reopen) reopen = show; }
      }
    }
    // the firmware starter: the pin map from the schematic, pins.h and a bring-up sketch (tw/firmware.py)
    let fwOpen = null;
    if (hasSch) {
      const items = [...fw.filter((e) => e.name === "PINS.md"), ...fw.filter((e) => e.name.endsWith(".h")), ...bring.filter((e) => e.name.endsWith(".ino"))];
      const make = btn(items.length ? "refresh-cw" : "cpu", null, { "data-tip": items.length ? "Update the pin map from the schematic" : "Write the pin map and a bring-up sketch from the schematic",
        onclick: async () => {
          make.disabled = true;
          try { const r = await api(`/api/projects/${enc(this.pid)}/firmware`, { body: {} }); toast(`Wrote ${r.written.length} files in firmware/`, "ok"); this.current = "firmware/PINS.md"; this.load(); }
          catch (e) { toast(e.message, "error"); make.disabled = false; }
        } }, "sm ghost");
      list.appendChild(h("div.listhead", h("b.grow", "Firmware"), make));
      if (!items.length) list.appendChild(h("div.small.muted", { style: { padding: "6px 14px 12px" } }, "A pin map and a bring-up sketch, from the schematic."));
      for (const e of items) {
        const label = e.name === "PINS.md" ? "Pin map" : e.name;
        const it = h("div.fitem", { onclick: () => { pick(it); this.current = e.path; viewFile(this.ws, e.path, this.view); } },
          icon(e.name.endsWith(".md") ? "table-2" : "file-code", 14), h("span.fn", label), h("span.sz", fmtTime(e.mtime)));
        if (e.path === this.current) { it.classList.add("on"); fwOpen = e.path; }
        list.appendChild(it);
      }
    }
    // the data sheet library: each part's data sheet, and whether its pin table was read from it
    if (lib.length) {
      list.appendChild(h("div.listhead", h("b", "Data sheets")));
      for (const d of lib) {
        const path = d.pdf || d.pins_file;
        const it = h("div.fitem", { "data-tip": d.pins ? `Pin table: ${d.pins} pins, from ${d.source}` : "No pin table saved", onclick: () => {
          pick(it); this.current = path; viewFile(this.ws, path, this.view); } },
          icon(d.pdf ? "file-text" : "table-2", 14), h("span.fn", d.name), d.pins ? h("span.sz", `${d.pins} pins`) : h("span.sz", d.size ? fmtSize(d.size) : ""));
        if (path === this.current) it.classList.add("on");
        list.appendChild(it);
      }
    }
    clear(this.list).appendChild(list);
    if (reopen) { this.reopen = false; reopen(); }
    else if (fwOpen) viewFile(this.ws, fwOpen, this.view);
    else if (!this.current && first) { this.current = docs[0].path; first.classList.add("on"); open(docs[0].path); }
  }
}
