"""The Claude models the app offers, in one place: Settings, the chat, the look-up helper, the reviewer and the
ideas all read this list.

A role ("sonnet", "haiku", "opus") names the current model of that family, so a saved role follows new releases. A
full id stays what it is: someone who picked an older model on purpose keeps it. MOVED is the exception: ids that
were the app's own default (nobody had to choose them) move to the default that replaced them, once."""

OPUS, SONNET, HAIKU = "claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"
FABLE = "claude-fable-5-2"

# (id, name, note, price per million tokens in / out at API rates)
MODELS = [
    {"id": OPUS, "name": "Claude Opus 5.6", "note": "Recommended", "price": [4.0, 20.0]},
    {"id": FABLE, "name": "Claude Fable 5.2", "note": "Most capable, uses more of your plan", "price": [8.0, 40.0]},
    {"id": SONNET, "name": "Claude Sonnet 5.6", "note": "Faster, uses less of your plan", "price": [2.0, 10.0]},
    {"id": HAIKU, "name": "Claude Haiku 5.5", "note": "Fastest, for small jobs", "price": [0.1, 0.5]},
    {"id": "claude-opus-5-5", "name": "Claude Opus 5.5", "note": "Previous Opus", "price": [4.0, 20.0]},
    {"id": "default", "name": "Claude Code's default", "note": "", "price": None},
]
ROLES = {"opus": OPUS, "sonnet": SONNET, "haiku": HAIKU, "fable": FABLE}
EFFORTS = ("low", "medium", "high", "xhigh", "max")

# setting -> {the app's earlier defaults: what replaced them}
MOVED = {"model": {"claude-opus-5": OPUS, "claude-opus-5-5": OPUS},
         "fast_model": {"claude-sonnet-5": SONNET, "claude-sonnet-5-5": SONNET},
         "lookup_model": {"off": "sonnet"}}
GENERATION = "5.6"                       # bump with MOVED: settings saved before it are moved once


def resolve(name):
    """A role or an id as the id to ask for; None for "default" (Claude Code's own choice) and for "off"."""
    if not name or name in ("default", "off"):
        return None
    return ROLES.get(name, name)


def move(data):
    """Bring settings saved by an earlier version to this generation's defaults. Returns True when it changed them.
    After that the generation is recorded, so a model picked from the list afterwards is left alone."""
    if data.get("model_generation") == GENERATION:
        return False
    for key, moved in MOVED.items():
        if data.get(key) in moved:
            data[key] = moved[data[key]]
    data["model_generation"] = GENERATION
    return True
