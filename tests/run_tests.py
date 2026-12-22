#!/usr/bin/env python3
"""Tracewright's tests (no pytest needed):

    python tests/run_tests.py                 everything, several at once
    python tests/run_tests.py checks agent    only these areas (tests/areas/*.py)
    python tests/run_tests.py -k floorplan    only tests with this in their name (several: a,b)
    python tests/run_tests.py --list          the tests by area
        -j N   how many at once (1: in this process, in order)    -v   tracebacks    --fast   without the two longest

Each area is a file of plain functions marked @test(); needs=("kicad",) skips one where KiCad is missing. Run in
parallel, a test has a process, a home folder and a workspace of its own, so none can lean on another. How long each
took last time decides the order (tests/.times.json): the longest start first."""
import argparse, glob, importlib, json, os, subprocess, sys, threading, time, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
TIMES = os.path.join(HERE, ".times.json")
LONGEST = ("checks_selftest_catches_every_planted_fault", "router_reroutes_cleanly")
LIMIT_S = 900


def areas():
    return sorted(os.path.basename(f)[:-3] for f in glob.glob(os.path.join(HERE, "areas", "*.py")))


def load(names):
    """[(area, function, needs)] of these area files, in their order."""
    sys.path[:0] = [HERE, os.path.join(HERE, "areas")]
    import kit
    out = []
    for a in names:
        n = len(kit.TESTS)
        importlib.import_module("areas." + a)
        out += [(a, fn, needs) for fn, needs in kit.TESTS[n:]]
    return out


def one(fn, needs, have, verbose):
    """(state, seconds, message)"""
    if not all(have.get(n) for n in needs):
        return "skip", 0.0, "needs " + ", ".join(needs)
    t0 = time.time()
    try:
        fn()
        return "ok", time.time() - t0, ""
    except (Exception, SystemExit) as e:               # SystemExit: a tool that gave up (no KiCad) fails its test, not the run
        if verbose:
            traceback.print_exc()
        return "FAIL", time.time() - t0, f"{type(e).__name__}: {e}"


def say(state, name, s, msg):
    print(f"  {state:4} {name}  ({s:.1f} s)" + (f": {msg}" if msg else ""), flush=True)


def here(tests, a):
    """In this process, one after the other."""
    import kit, shutil
    from cdp import find_chrome
    have = {"kicad": kit.HAVE_KICAD, "kpy": kit.HAVE_KPY, "node": bool(shutil.which("node")), "chrome": bool(find_chrome())}
    done = []
    for _, fn, needs in tests:
        st, s, msg = one(fn, needs, have, a.verbose)
        say(st, fn.__name__, s, msg)
        done.append((fn.__name__, st, s))
    shutil.rmtree(kit.TMP, ignore_errors=True)
    return done


def apart(tests, a):
    """Each test in a process of its own, a.jobs at once, the longest first."""
    try:
        with open(TIMES) as f:
            took = json.load(f)
    except (OSError, ValueError):
        took = {}
    todo = sorted(tests, key=lambda t: -took.get(t[1].__name__, 5.0))
    done, lock = [], threading.Lock()

    def worker():
        while True:
            with lock:
                if not todo:
                    return
                area, fn, _ = todo.pop(0)
            cmd = [sys.executable, os.path.abspath(__file__), area, "--only", fn.__name__, "-j", "1"] + (["-v"] if a.verbose else []) + a.rest
            t0 = time.time()
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=LIMIT_S)
                lines = r.stdout.splitlines()
                line = next((x for x in lines if x[2:6].strip() in ("ok", "FAIL", "skip") and x[7:].startswith(fn.__name__ + " ")), None)
                st = line[2:6].strip() if line else "FAIL"
                msg = "" if st == "ok" else (line or "").split(" s): ", 1)[-1] if line else (r.stderr.strip().splitlines() or ["ended without a word"])[-1]
                extra = r.stderr if a.verbose and st == "FAIL" else ""
            except subprocess.TimeoutExpired:
                st, msg, extra = "FAIL", f"still running after {LIMIT_S} s", ""
            with lock:
                say(st, fn.__name__, time.time() - t0, msg)
                if extra:
                    print(extra, flush=True)
                done.append((fn.__name__, st, time.time() - t0))
    ws = [threading.Thread(target=worker) for _ in range(a.jobs)]
    for w in ws:
        w.start()
    for w in ws:
        w.join()
    took.update({n: round(s, 1) for n, st, s in done if st == "ok"})
    with open(TIMES, "w") as f:
        json.dump(took, f, indent=0, sort_keys=True)
    return done


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("areas", nargs="*", metavar="area", help=", ".join(areas()))
    ap.add_argument("-k", help="only tests with this in their name (several: a,b)")
    ap.add_argument("-j", "--jobs", type=int, default=0)
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--fast", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--only", help=argparse.SUPPRESS)
    a, a.rest = ap.parse_known_args()                    # others are the tests' own (--update-golden)
    wrong = [x for x in a.areas if x not in areas()]
    if wrong:
        ap.error(f"no area {wrong[0]}: {', '.join(areas())}")
    tests = load(a.areas or areas())
    if a.only:
        tests = [t for t in tests if t[1].__name__ == a.only]
    if a.k:
        tests = [t for t in tests if any(k in t[1].__name__ for k in a.k.split(","))]
    if a.fast:
        tests = [t for t in tests if t[1].__name__ not in LONGEST]
    if a.list:
        for name in a.areas or areas():
            print(f"{name}\n" + "\n".join(f"  {fn.__name__}" for ar, fn, _ in tests if ar == name))
        return 0
    jobs = a.jobs or min(len(tests), max(2, min(4, (os.cpu_count() or 4) // 2)))
    a.jobs = jobs
    t0 = time.time()
    done = here(tests, a) if jobs <= 1 else apart(tests, a)
    count = {k: sum(1 for _, st, _ in done if st == k) for k in ("ok", "FAIL", "skip")}
    failed = [n for n, st, _ in done if st == "FAIL"]
    if not a.only:
        print(f"{count['ok']} passed, {count['FAIL']} failed, {count['skip']} skipped in {time.time() - t0:.0f} s" +
              (f": {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
