"""The toolkit's C cores (the router's search, the placement solver): compiled on first use and kept.

    lib = native.load("route/astar.c")     # a ctypes library, or None: the caller falls back to Python

A library is looked for beside its source (`lib<name>-<system>.so` from a release, then `lib<name>.so` built here), then in
~/.cache/tracewright. It is built again when its source is newer."""
import ctypes, os, platform, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(os.path.expanduser("~"), ".cache", "tracewright")
_loaded = {}


def compiler():
    """The machine's C compiler, or None. On a Mac /usr/bin/cc is there without the developer tools too, and running it
    then opens an installer: only a compiler that is really installed counts."""
    import shutil
    cc = shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
    if cc and sys.platform == "darwin" and cc.startswith("/usr/bin/"):
        try:
            if subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True, timeout=10).returncode != 0:
                return None
        except (OSError, subprocess.SubprocessError):
            return None
    return cc


def build(src, so):
    """Compile src to `so` for this machine (on a Mac, for the CPU this Python runs as, Rosetta included)."""
    cc = compiler()
    if not cc:
        return
    arch = ["-arch", platform.machine()] if sys.platform == "darwin" else []
    try:
        os.makedirs(os.path.dirname(so), exist_ok=True)
        tmp = f"{so}.{os.getpid()}.tmp"           # built aside, then swapped in: a run on the old copy keeps it
        subprocess.run([cc, "-O3", "-shared", "-fPIC", *arch, "-o", tmp, src, "-lm"], check=False, capture_output=True, timeout=120)
        if os.path.exists(tmp):
            os.replace(tmp, so)
    except (OSError, subprocess.SubprocessError):
        pass


def _open(so):
    try:
        return ctypes.CDLL(so) if os.path.exists(so) else None
    except OSError:          # built for another machine (another system or CPU)
        return None


def load(source):
    """The library of a C source (a path under tw/), built when it has to be; None when it cannot be."""
    if source in _loaded:
        return _loaded[source]
    src = os.path.join(HERE, *source.split("/"))
    here, name = os.path.dirname(src), os.path.splitext(os.path.basename(src))[0]
    lib = _open(os.path.join(here, f"lib{name}-{sys.platform}.so"))         # shipped with a release
    if lib is None:
        beside = os.path.join(here if os.access(here, os.W_OK) else CACHE, f"lib{name}.so")
        for so in (beside, os.path.join(CACHE, f"lib{name}-{sys.platform}-{platform.machine()}.so")):
            if not os.path.exists(so) or os.path.getmtime(so) < os.path.getmtime(src):
                build(src, so)
            lib = _open(so)
            if lib is not None:
                break
    _loaded[source] = lib
    return lib
