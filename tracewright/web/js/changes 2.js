// What changed between two versions, in words: the rows of the chat's card after a turn and of a checkpoint in History
// (turns.py says it; this is how it reads).
const refs = (list, n = 8) => list.length > n ? list.slice(0, n).join(", ") + ` and ${list.length - n} more` : list.join(", ");
const some = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;
const signed = (n, one) => (n > 0 ? `${some(n, one)} more` : `${some(-n, one)} fewer`);
const cap = (t) => t.charAt(0).toUpperCase() + t.slice(1);

// the app's own files: its toolkit, its instructions for Claude, its state
export const ofTheAppPath = (f) => /^(\.claude|\.tracewright|tools\/tw|\.vscode)\/|(^|\/)\.DS_Store$|^docs\/(revisions|bring-up)\.json$|^(tracewright\.json|tw|CLAUDE\.md|\.gitignore|\.gitattributes)$/.test(f);

// [icon, where, what] for each part of the project that changed
export function changeRows(r) {
  const rows = [], b = r.board, sc = r.schematic;
  if (b && !b.error) {
    const bits = [];
    if (b.outline) bits.push("new outline");
    if (b.added.length) bits.push(`added ${refs(b.added)}`);
    if (b.removed.length) bits.push(`removed ${refs(b.removed)}`);
    if (b.moved.length) bits.push(b.moved.length <= 4 ? `moved ${refs(b.moved)}` : `moved ${some(b.moved.length, "part")}`);
    if (b.routed && b.routed.length) bits.push(`routed ${some(b.routed.length, "net")}`);
    if (b.unrouted && b.unrouted.length) bits.push(`unrouted ${some(b.unrouted.length, "net")}`);
    if (b.tracks) bits.push(signed(b.tracks, "track"));
    if (b.vias) bits.push(signed(b.vias, "via"));
    if (bits.length) rows.push(["circuit-board", "Board", cap(bits.join(", "))]);
  }
  if (sc && !sc.error) {
    const bits = [];
    if (sc.added.length) bits.push(`added ${refs(sc.added)}`);
    if (sc.removed.length) bits.push(`removed ${refs(sc.removed)}`);
    for (const [ref, a, z] of sc.values.slice(0, 4)) bits.push(`${ref} from ${a || "nothing"} to ${z || "nothing"}`);
    if (sc.values.length > 4) bits.push(`${sc.values.length - 4} more values`);
    rows.push(["waypoints", "Schematic", cap(bits.join(", ") || "redrawn or rewired, the same parts")]);
  }
  if (r.docs && r.docs.length) rows.push(["file-text", "Docs", r.docs.map((d) => d.split("/").pop()).join(", ")]);
  const other = (r.other || []).filter((f) => !ofTheAppPath(f));
  if (other.length) rows.push(["folder", "Files", other.slice(0, 3).map((f) => f.split("/").pop()).join(", ") + (other.length > 3 ? ` and ${other.length - 3} more` : "")]);
  return rows;
}
