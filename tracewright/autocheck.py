"""The checks that read what just changed, run right after each change Claude makes, with only the difference told:
new problems, and the ones the change cleared. Claude hears of a mistake while the reason for it is still at hand,
and the Checks tab stays current, without a full run after every step.

Only checks that read the files directly run here (a second or two for a whole board). KiCad's own ERC and DRC, the
plotted sheets and anything that asks the network wait for a full run."""
import asyncio, json, os, re, threading, time

SLOW_NEEDS = {"erc", "drc", "svg", "network"}
BUDGET_S = 6.0                           # a run that is not done by then keeps what it finished
SHOW = 6                                 # new problems spelled out; the rest are counted


def _sig(cid, f):
    """One problem as it stays the same while its numbers move (3.2 mm away, then 3.1 mm)."""
    w = f.get("where") or {}
    return (cid, str(w.get("ref") or w.get("net") or w.get("sheet") or ""), re.sub(r"[-\d.]+", "#", f.get("message", "")))


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


class AutoCheck:
    def __init__(self, rt):
        self.rt = rt
        self.seen = None                 # {"pcb": mtime, "sch": mtime} the checks last read
        self.known = {}                  # check id -> {signature: finding}
        self.lock = asyncio.Lock()
        self.last_s = 0.0

    def state(self):
        tw = self.rt.p.tw
        return {"pcb": _mtime(tw.pcb) if tw.pcb else 0.0, "sch": max([_mtime(f) for f in tw.sheets()] or [0.0])}

    def start(self):
        """Before a turn: what the files are now, and the findings already known from the last run."""
        self.seen = self.state()
        self.known = {}
        try:
            with open(os.path.join(self.rt.p.tw.build, "checks.json")) as f:
                for c in json.load(f).get("checks") or []:
                    if c.get("status") != "skipped":
                        self.known[c["id"]] = {_sig(c["id"], x): x for x in c.get("findings") or []}
        except (OSError, ValueError, KeyError):
            pass

    async def after_change(self):
        """What the last change did to the checks, as a note for Claude; "" when nothing changed."""
        if self.seen is None:
            self.start()
            return ""
        now = await asyncio.to_thread(self.state)
        if now == self.seen or self.rt.checks_lock.locked():
            return ""
        async with self.lock:
            now = await asyncio.to_thread(self.state)
            changed = {k for k in now if now[k] != self.seen.get(k)}
            if not changed or self.rt.checks_lock.locked():
                return ""
            self.seen = now
            t0 = time.time()
            async with self.rt.checks_lock:
                res = await asyncio.to_thread(self._run, changed)
            self.last_s = time.time() - t0
        return self._tell(res) if res else ""

    def _run(self, changed):
        from tw.checks import load_all
        from tw.checks.runner import run_all
        reads = ({"pcb"} if "pcb" in changed else set()) | ({"sch", "netlist"} if "sch" in changed else set())
        ids = [c.id for c in load_all() if c.default and not SLOW_NEEDS & set(c.needs) and reads & set(c.needs)]
        if not ids:
            return None
        stop = threading.Event()
        timer = threading.Timer(BUDGET_S, stop.set)
        timer.start()
        try:
            self.rt.mark_self(BUDGET_S + 4)
            return run_all(self.rt.p.tw, only=ids, offline=True, stop=stop)
        finally:
            timer.cancel()
            self.rt.mark_self(2)

    def _tell(self, res):
        from tw.checks import STOPPED
        new, cleared, first = [], 0, not self.known
        for c in res["checks"]:
            if c.get("reason") == STOPPED or c.get("status") == "error":     # not finished, or the check itself failed
                continue
            before = self.known.get(c["id"], {})
            cur = {_sig(c["id"], f): f for f in c.get("findings") or []}
            if c["id"] not in self.known and not first and c.get("status") == "skipped":
                continue
            new += [(c["id"], f) for s, f in cur.items() if s not in before and f["severity"] != "info"]
            cleared += sum(1 for s, f in before.items() if s not in cur and f["severity"] != "info")
            self.known[c["id"]] = cur
        left = [f["severity"] for fs in self.known.values() for f in fs.values() if f["severity"] != "info"]
        n_err, n_warn = left.count("error"), left.count("warning")
        self.rt.hub.emit("checks.quick", new=len(new), cleared=cleared, errors=n_err, warnings=n_warn,
                         items=[{"check": c, "severity": f["severity"], "message": f["message"], "where": f.get("where") or {}} for c, f in new[:SHOW]])
        total = f"{n_err} error{'s' if n_err != 1 else ''} and {n_warn} warning{'s' if n_warn != 1 else ''} open"
        if first and len(new) > SHOW:                      # the first look at a board that is only just taking shape
            return f"Checks after this change: {total}. Most belong to work still to do; run_checks lists them."
        if not new and not cleared:
            return ""
        new.sort(key=lambda x: x[1]["severity"] != "error")
        lines = [f"Checks after this change: {len(new)} new, {cleared} cleared; {total}."]
        for cid, f in new[:SHOW]:
            w = f.get("where") or {}
            at = w.get("ref") or w.get("net") or w.get("sheet") or ""
            lines.append(f"- new {f['severity']} {cid}: {f['message'][:260]}" + (f" ({at})" if at and str(at) not in f["message"] else ""))
        if len(new) > SHOW:
            lines.append(f"- and {len(new) - SHOW} more")
        return "\n".join(lines)
