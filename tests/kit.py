"""What the test files share: a throwaway home and workspace, the demo project, the list of tests."""
import os, re, sys, json, shutil, tempfile, time, traceback, asyncio, collections, math

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="tw-tests-")
os.environ["TRACEWRIGHT_HOME"] = os.path.join(TMP, "home")
os.makedirs(os.environ["TRACEWRIGHT_HOME"], exist_ok=True)
os.environ["TRACEWRIGHT_CACHE"] = os.path.join(TMP, "cache")
with open(os.path.join(os.environ["TRACEWRIGHT_HOME"], "settings.json"), "w") as f:
    json.dump({"workspace": os.path.join(TMP, "workspace"), "snapshot_each_turn": False, "accounts_required": False, "stock_watch": False}, f)

import tracewright  # noqa: E402  (puts the toolkit on sys.path as `tw`)
from tw import env  # noqa: E402

FIXTURE = os.path.join(ROOT, "tracewright", "toolkit", "tw", "fixtures", "demo")
HAVE_KICAD = bool(env.kicad()["cli"]) and os.path.exists(env.kicad()["cli"])        # TW_KICAD_CLI=/none: as without it
HAVE_KPY = bool(env.kicad()["python"]) and os.path.exists(env.kicad()["python"])
TESTS = []


def test(needs=()):
    if callable(needs):                              # plain @test, without the brackets
        TESTS.append((needs, ()))
        return needs

    def deco(fn):
        TESTS.append((fn, needs))
        return fn
    return deco


def fixture_copy(name):
    d = os.path.join(TMP, name)
    shutil.copytree(FIXTURE, d)
    return env.Project(d)


# Seeded, so a failure repeats: the message names the seed. TW_PROPERTY_RUNS=n runs n seeds instead of the few here.
def _seeds(n, salt):
    n = int(os.environ.get("TW_PROPERTY_RUNS") or n)
    return [salt * 1000 + i for i in range(n)]


__all__ = [n for n in list(globals()) if not n.startswith("__")]
