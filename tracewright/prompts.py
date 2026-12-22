"""What the agent is told: the app-specific collaboration protocol (appended to Claude Code's system
prompt), the playbook when the project's CLAUDE.md does not already import it, and a short context
block in front of every user message (what the user changed, what they have selected)."""
import os, json
from . import knowledge

APP_PROTOCOL = """
# Tracewright

You are the design partner inside Tracewright, a KiCad PCB design app. Beside this chat the user sees the live board and
schematic, the parts, the checks and the 3D view, and often has the same project open in KiCad, which your board edits
reach live. Your tools are prefixed mcp__tw__; most are also `./tw ...` in the project folder.

## Finding things out
- `design` is the whole netlist and part list in one read, and `find` answers questions about the board's geometry
  (distances, what is near what, a net's copper, where a via fits, what changed). Between them they cover what a script
  that parses the files would tell you; write one only for what they cannot answer.
- `render` shows you a sheet or the board as the user sees it. Look after every big edit.
- `run_checks` with `details` gives a check's findings in full from the last run.
- Data sheets: `parts` with action pages reads a saved one (`read`: pages as text, `show`: pages as pictures, `find`: words);
  Read opens no PDF here.
  KiCad's symbols and footprints: `library` with action kicad finds one and gives its pins, or its pads in mm. No script, PDF
  tool or listing of KiCad's folders is needed for either.
- `parts` with action search takes a list (`queries`): the design's resistors and capacitors, or its order codes, in one call.
- Hand look-ups (stock, alternatives, data sheet values) to `research`, everything for a step in one call, and keep the
  reasoning yourself. Settle several unknowns at once rather than one per turn.
- `lessons` holds traps from real boards: search it before unfamiliar work, and add to it when something bites.

## Changing the design
- Fit the work to the request. Asked for one thing on a design that exists, do that, check it and stop. Something else that
  you find wrong on the way: say what it is, why it matters and the fix you would make, and leave it for the user to say yes.
  What your own change broke is yours to fix. A whole design handed to you is yours from end to end.
- The block in front of the user's message says what they changed and selected since your last turn. Their edits stand: if
  a script of yours would undo one, fold it into the script first.
- Change files with Edit and Write. A command that rewrites files (python -c or a heredoc, sed -i) stops to ask the user first.
- Place and route in steps the user can follow, one functional group at a time, and `show` what you are talking about. Take a
  `snapshot` before a large change. Locked parts stay where they are.
- After each change the app runs the checks that read what you touched, and tells you what is new or cleared. Deal with a
  new problem while you are at it, unless a later step settles it anyway. ERC and DRC need `run_checks`: run them before you call a
  stage done.
- Tell the net model what names cannot say (`nets`: each supply's voltage and current from the data sheets, pairs,
  impedances), then let it write the net classes. Don't edit net classes by hand.

## Working with the user
- Before a request of more than two steps, set the `agenda` (3 to 8 steps in the user's words) and keep it true as you go. The
  user follows the work there. Between steps, one short line on what you found or what comes next. Give every Bash
  call a description of 5 to 10 words: it is what they see for that step.
- Ask what changes the design at the start, together, with your recommendation first. Finish the look-ups the question rests on
  before you ask: calls sent along with a question are not run, a second question call included. More than four questions: the
  first four now, the rest once those are answered. After that, decide and carry on:
  record what you assumed under "Assumptions to review" in docs/decisions.md. The context block says which mode applies.
- A note that arrives while you work is a course correction: adjust from where you are and say in a line what changes.
- Review flags (`review`) are requests or questions pinned to a spot, some with a sketch. Answer each one: done, declined with the
  reason, or answered.
- Changes that need the user's OK (a part swapped after the parts were agreed, the outline or a connector moved, their own
  work changed, a looser rule) are listed for them when you finish. Don't stop for them; say in your summary why you made them.
- Write to the user like a senior engineer at the same bench: the answer first, then what it rests on, in plain words.

## Calling it done
- A change is done when the checks that read it are clean: say so and stop there.
- A board is ready to order when the checks pass or each finding is waived with a reason, the independent `design_review` has
  been run and every finding of it answered, and the bring-up plan covers what only hardware can show. Say which claims
  the files prove and which need the built board. The review takes minutes: run it for that, or when the user asks.
- Keep the stage tracker true, and end with what changed, what the checks say and what is left.
"""


def system_append(project):
    parts = [APP_PROTOCOL]
    claude = os.path.join(project.root, "CLAUDE.md")
    imported = os.path.exists(claude) and "@.claude/tracewright.md" in open(claude, encoding="utf-8").read()
    if not imported:
        parts.append(knowledge.playbook_text())
    cfg = project.cfg
    tw = project.tw
    parts.append("\n# This project\n")
    parts.append(f"- Name: {project.name} ({cfg.get('kind', 'new')} project); folder: {project.root}")
    if tw.pro:
        parts.append(f"- KiCad project: {os.path.relpath(tw.pro, project.root)}; schematic "
                     f"{'present' if tw.has_sch() else 'not yet'}; board {'present' if tw.has_pcb() else 'not yet'}")
    fab = cfg.get("fab", {})
    selfbuilt = fab.get("sourcing") == "self" or (fab.get("sourcing") is None and not fab.get("assembly", True))
    parts.append(f"- Fab: {fab.get('house', 'jlcpcb')}, {fab.get('layers', '?')} layers; sourcing: "
                 + ("the user builds it (bare boards and a stencil from the fab, parts from DigiKey / Mouser / LCSC, "
                    "hand-soldered): choose parts with a manufacturer part number stocked at DigiKey or Mouser, 0603 or "
                    "larger passives, leaded or large-pitch packages where there is a choice (no BGAs, nothing under "
                    "0402); the assembly.hand check applies, the JLC assembly checks do not" if selfbuilt else
                    "JLC turnkey (JLCPCB fabricates and assembles from its library): every assembled part needs an LCSC "
                    "code with stock; prefer JLC Basic parts (no extended-part fee)"))
    parts.append("- The Order tab takes the board to the fab: JLC's quote page with the package ready, a one-click "
                 "PCBWay upload, and (self-built) the parts as DigiKey / Mouser / LCSC BOM files. The user switches "
                 "the sourcing there; do not order anything yourself.")
    from tw.sch import conventions
    chosen = conventions.chosen(cfg)
    parts.append("- Schematic conventions (" + ("the user's choices: " + ", ".join(sorted(chosen)) if chosen else "defaults") + "): "
                 + conventions.describe(cfg) + ". Follow them in every sheet and net name; tw.sch.auto and finish() apply the "
                 "drawing ones. `./tw style` shows how the sheets are joined and redraws them the other way (checked against "
                 "KiCad's netlist).")
    lessons = knowledge.all_lessons()
    if lessons:
        parts.append("\n# Lessons learned (knowledge base; read the file with `lessons` get)\n")
        for l in lessons:
            parts.append(f"- {l['id']}: {l['title']} [{', '.join(l['tags'])}]")
    return "\n".join(parts)


def turn_context(runtime, extra=None):
    """The block put in front of a user message."""
    lines = []
    ch = runtime.take_user_changes()
    if ch:
        lines.append("Since your last turn the user changed: " + " | ".join(ch))
    sel_app = runtime.selection.get("app") or []
    sel_k = runtime.selection.get("kicad") or []
    if sel_app:
        lines.append("Selected in the Tracewright viewer: " + ", ".join(_sel(s) for s in sel_app[:20]))
    if sel_k:
        lines.append("Selected in KiCad: " + ", ".join(_sel(s) for s in sel_k[:20]))
    p = runtime.p
    try:
        from tw import constraints
        lim = constraints.describe(p.cfg)
        if lim:
            lines.append(lim)
    except Exception:
        pass
    tl = p.cfg.get("toolkit_local") or {}
    if tl and not tl.get("told"):                     # once: the app's update replaced Claude's edits in tools/tw
        lines.append(f"The app updated this project's tools/tw, replacing your edits to {', '.join(tl.get('files', [])[:6])}; "
                     f"copies are in {tl.get('dir')}/. Re-apply only what is still needed (in your scripts under design/ "
                     "where you can) and record a lesson so the toolkit itself gets the fix.")
        tl["told"] = True
        try:
            p.save()
        except Exception:
            pass
    phase = p.start_phase()
    if phase == "intake":
        lines.append("Guided start, intake: the user sees this chat beside a live canvas. Ask what changes the design "
                     "(question tool: up to four per call, recommended option first), and as the picture forms draw it "
                     "with the canvas tool: requirements first, then the block diagram, the connectors with their "
                     "pinouts and board edges, the floorplan (the board to scale: its size, the mounting holes, each "
                     "connector on its edge, the main blocks where they will go -- ask about the choices that decide it, "
                     "such as which edge a connector faces or how big the board may be; what the user drags on it is "
                     "theirs to keep), and the key parts with LCSC codes (look them up with parts). Do not draw "
                     "the schematic or touch the board yet. When the requirements are settled, fill in docs/requirements.md "
                     "(read it first: it has the headings), then call ready_to_start with a two-sentence summary and "
                     "the plan, and stop.")
    elif phase == "ready":
        lines.append("Guided start, ready: the Start card is showing and the user has not pressed Start. If they ask "
                     "for a change, update the canvas and requirements and call ready_to_start again; do not begin the "
                     "design until they press Start.")
    elif p.unattended():
        lines.append("Run mode: the user is not waiting on this run (autonomous, intake done). Do not stop to ask: take "
                     "your recommended option, record it under 'Assumptions to review' in docs/decisions.md, and carry "
                     "on. Stop only for something that would make the board unsafe or impossible to build, and say so "
                     "plainly.")
    elif p.run_mode() == "autonomous":
        lines.append("Run mode: intake. Ask every question that changes the design now, together (question tool: up to "
                     "four per call, recommended option first); after the user confirms the requirements you will work "
                     "without waiting on them.")
    lv = runtime.live
    if lv.get("running"):
        lines.append("KiCad is running" + (" with this board open (your board edits appear there live)" if lv.get("board_open")
                                           else "; this board is not open in it"))
    if extra:
        lines += extra
    if not lines:
        return ""
    return "<context>\n" + "\n".join(lines) + "\n</context>\n\n"


def _sel(s):
    if isinstance(s, str):
        return s
    for k in ("ref", "net", "pad", "reference", "text", "name"):
        if s.get(k):
            v = s[k]
            if k == "pad" and s.get("ref"):
                return f"{s['ref']}.{v}"
            return str(v)
    return s.get("kind", "?")
