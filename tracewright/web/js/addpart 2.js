// Add a part: search JLC, see its pins and its footprint, then put its symbol and footprint into the project's library.
import { h, api, btn, modal, clear, debounce, toast } from "./util.js";
import { icon } from "./icons.js";
import { fmtPrice, fmtStock } from "./bom.js";
import { footprintSVG } from "./inspector.js";

const enc = encodeURIComponent;

export function addPart(ws, q = "") {
  const list = h("div.ap-list", { role: "listbox", "aria-label": "Parts at JLC" });
  const side = h("div.ap-side");
  const input = h("input", { placeholder: "Part number, description or LCSC code", value: q, spellcheck: false, autofocus: true, "aria-label": "Search JLC's parts" });
  const foot = h("div.ap-foot");
  const m = modal({ title: "Add a part", icon: "plus", cls: "wide addpart", sub: "Its symbol and footprint go into this project's library, from JLC's drawing of it.",
    body: h("div.ap", h("div.findbox.ap-find", icon("search", 14), input), h("div.ap-cols", list, side)), actions: [foot] });
  let asked = 0, picked = null;
  const say = (el, t, sub) => clear(el).appendChild(h("div.ap-none", h("div", t), sub ? h("div.small.muted", sub) : null));
  const actions = (...kids) => clear(foot).append(...kids.filter(Boolean));
  const close = () => h("button.btn", { onclick: () => m.close() }, "Close");
  actions(close());
  say(list, "Search for a part", "TPS62A02, USB-C receptacle, C6186");

  const run = async () => {
    const text = input.value.trim(), mine = ++asked;
    if (text.length < 2) return;
    list.classList.add("busy");
    let d;
    try { d = await api(`/api/projects/${enc(ws.pid)}/jlc?q=${encodeURIComponent(text)}`); }
    catch (e) { if (mine === asked) { list.classList.remove("busy"); say(list, "No answer from JLC", e.message); } return; }
    if (mine !== asked) return;
    list.classList.remove("busy");
    if (!d.items.length) { say(list, "Nothing at JLC matches", "Try the part number alone."); return; }
    clear(list).append(...d.items.map((it) => h("button.ap-row", { role: "option", "data-code": it.lcsc, onclick: () => pick(it) },
      h("div.grow", h("div.ap-t", h("b", it.mpn || it.lcsc), it.lib ? h("span.lib" + (it.lib === "Extended" ? ".ext" : ".basic"), it.lib) : null),
        h("div.sub.ellipsis", [it.brand, it.package, it.describe].filter(Boolean).join(" · "))),
      h("div.alt-n", h("b" + (it.stock ? "" : ".none"), it.stock ? fmtStock(it.stock) : "None"), h("div.sub", fmtPrice(it.price) || "")))));
    if (d.items.length === 1) pick(d.items[0]);
  };

  const pick = async (it) => {
    picked = it.lcsc;
    for (const r of list.querySelectorAll(".ap-row")) { const on = r.dataset.code === it.lcsc; r.classList.toggle("on", on); r.setAttribute("aria-selected", String(on)); }
    actions(close());
    clear(side).appendChild(h("div.ap-none", h("span.spinner")));
    let v;
    try { v = await api(`/api/projects/${enc(ws.pid)}/jlc/${enc(it.lcsc)}`); }
    catch (e) {
      if (picked !== it.lcsc) return;
      say(side, e.message);
      actions(close(), btn("sparkles", "Have Claude draw it", { onclick: () => { m.close(); ws.ask(`Draw a symbol and a footprint for ${it.mpn} (${it.lcsc}, ${it.package}) from its data sheet and put them into this project's library.`); } }));
      return;
    }
    if (picked !== it.lcsc) return;
    const pic = h("div.ap-fp"); pic.innerHTML = footprintSVG(v.board, 230);
    const named = v.pins.filter((p) => p.name && p.name !== p.n);
    clear(side).append(
      h("div.ap-h", h("b", v.mpn), h("div.sub", [it.brand, it.lcsc].filter(Boolean).join(" · "))),
      pic, h("div.sub.ap-pk", v.package),
      v.notes.length ? h("div.notice.warn", icon("triangle-alert", 13), h("div", v.notes.join(". "))) : null,
      named.length ? h("div.ap-pins", named.slice(0, 80).map((p) => h("div", h("span.n", p.n), h("span.ellipsis", p.name)))) : h("div.sub", `${v.pads} pads`));
    if (v.stock_parts) {
      side.appendChild(h("div.sub.ap-own", `KiCad has this one: ${v.stock_parts[0]} with ${v.stock_parts[1].split(":")[1]}.`));
      actions(close(), use(v, it, v.stock_parts[0], v.stock_parts[1]));
      return;
    }
    const add = btn("plus", "Add to the project", { onclick: async () => {
      add.disabled = true;
      let r;
      try { r = await api(`/api/projects/${enc(ws.pid)}/jlc/${enc(it.lcsc)}`, { body: {} }); }
      catch (e) { add.disabled = false; toast(e.message, "error", 8000); return; }
      side.appendChild(h("div.notice.ok", icon("circle-check", 14), h("div", h("b", "Added to the project"),
        h("div.small", "In KiCad, choose it from the library “parts”. Compare it with the data sheet before you order."))));
      side.scrollTop = side.scrollHeight;
      actions(close(), ws.p && ws.p.has_sch ? h("button.btn", { onclick: () => { m.close(); ws.openKicad("schematic"); } }, "Open in KiCad") : null, use(v, it, r.symbol, r.footprint));
    } }, "primary");
    actions(close(), add);
  };
  const use = (v, it, sym, fp) => btn("sparkles", "Use it in the design", { "data-tip": "Writes the request in the message box, for you to send",
    onclick: () => { m.close(); ws.ask(`Use ${v.mpn} (${it.lcsc}) in this design, with the symbol ${sym} and the footprint ${fp}. Check its pins against the data sheet, and draw what it needs round it. It is for: `); } }, "primary");

  input.addEventListener("input", debounce(run, 450));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); run(); }
    if (e.key === "ArrowDown") { e.preventDefault(); const f = list.querySelector(".ap-row"); if (f) f.focus(); }
  });
  list.addEventListener("keydown", (e) => {
    const r = document.activeElement, to = e.key === "ArrowDown" ? r.nextElementSibling : e.key === "ArrowUp" ? r.previousElementSibling || input : null;
    if (to) { e.preventDefault(); to.focus(); }
  });
  if (q) run();
  setTimeout(() => input.focus(), 30);
  return m;
}
