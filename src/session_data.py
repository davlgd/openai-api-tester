"""Closed vocabulary for normalized, data-only agent observations."""

from .diagnostics import POINTS, index
from .recording import InputError, Unsupported, document

PROFILE = "agent-session/1"
RULESET = "session/1"
SCHEMA = "oat.session/1"
EXPECT = "oat.session-expect/1"
MAX_EVENTS = 512
MAX_LIST = 64
MAX_EDGES = 4096
KINDS = {
    "turn": {"mode", "parent", "previous_response", "inputs"},
    "attempt": {"turn", "via", "previous", "response"},
    "delivery": {"attempt", "index", "call_id", "operation", "function", "arguments"},
    "receipt": {"attempt", "call_id", "execution"},
    "result": {"attempt", "call_id"},
    "effect": {"execution", "effect"},
    "end": {"attempt", "status"},
}
ROUTES = ("initial", "retry", "resume", "fallback")
ENDS = ("completed", "interrupted", "failed")


def identity(value, *, optional=False):
    if optional and value is None:
        return
    if not isinstance(value, str) or not 1 <= len(value) <= 128 or not value.strip():
        raise InputError("Expected a bounded, nonempty identifier.")


def identifiers(values):
    if not isinstance(values, list) or len(values) > MAX_LIST:
        raise InputError("Expected at most 64 references in one list.")
    for name in values:
        identity(name)
    if len(set(values)) != len(values):
        raise InputError("Duplicate reference within one list.")


def fields(row, keys):
    if not isinstance(row, dict) or set(row) != keys:
        raise InputError("Missing or unexpected fields in a session record.")


def read(raw, schema, keys):
    data = document(raw)
    if data.get("schema") != schema or data.get("profile") != PROFILE or data.get("ruleset") != RULESET:
        raise Unsupported("Unsupported session format, profile or rule set.")
    fields(data, keys | {"schema", "profile", "ruleset"})
    return data


def turn(row):
    mode = row["mode"]
    if mode not in ("root", "history", "stored"):
        raise Unsupported("Unsupported continuation mode.")
    if mode == "root":
        if row["parent"] is not None or row["inputs"] != []:
            raise InputError("A root turn cannot carry previous results.")
    else:
        identity(row["parent"])
    if mode == "stored":
        identity(row["previous_response"])
    elif row["previous_response"] is not None:
        raise InputError("Only a stored continuation can name a previous response.")
    if mode != "stored" or row["inputs"] is not None:
        identifiers(row["inputs"])


def validate(row):
    if not isinstance(row, dict) or not isinstance(row.get("kind"), str) or row["kind"] not in KINDS:
        raise Unsupported("Unsupported session event kind.")
    kind = row["kind"]
    fields(row, KINDS[kind] | {"id", "kind", "point"})
    if row["point"] not in POINTS:
        raise Unsupported("Unsupported session observation point.")
    for key in ("id", "attempt", "call_id", "execution", "effect", "function"):
        if key in row:
            identity(row[key])
    if kind == "turn":
        turn(row)
    if kind == "attempt":
        identity(row["turn"])
        identity(row["response"], optional=True)
        if row["via"] not in ROUTES:
            raise Unsupported("Unknown attempt route.")
        if row["via"] == "initial":
            if row["previous"] is not None:
                raise InputError("An initial attempt cannot resume a previous one.")
        else:
            identity(row["previous"])
    if kind == "delivery":
        identity(row["operation"], optional=True)
        if not index(row["index"]) or row["index"] >= MAX_EVENTS:
            raise InputError("Invalid delivery index.")
        if not isinstance(row["arguments"], str) or len(row["arguments"]) > 8192:
            raise InputError("Expected an argument string of at most 8192 characters.")
    if kind == "end" and row["status"] not in ENDS:
        raise Unsupported("Unknown attempt completion.")


def session(raw):
    obj = read(raw, SCHEMA, {"coverage", "events"})
    rows = obj["events"]
    if obj["coverage"] not in ("complete", "partial"):
        raise InputError("Expected complete or partial session coverage.")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_EVENTS:
        raise InputError("Expect 1 to 512 session events.")
    seen = set()
    for row in rows:
        validate(row)
        if row["id"] in seen:
            raise InputError("Duplicate event identifier.")
        seen.add(row["id"])
    return obj


def expectations(raw):
    obj = read(raw, EXPECT, {"attempts", "transfers", "max_executions"})
    if type(obj["max_executions"]) is not int or obj["max_executions"] != 1:
        raise Unsupported("Only one execution per logical operation is supported.")
    if not all(isinstance(obj[key], list) and 1 <= len(obj[key]) <= MAX_LIST
               for key in ("attempts", "transfers")):
        raise InputError("Expected 1 to 64 attempts and transfers.")
    turns = {}
    first_delivery = {}
    seen = set()
    for position, row in enumerate(obj["attempts"]):
        fields(row, {"turn", "via", "status", "operations"})
        identity(row["turn"])
        identifiers(row["operations"])
        if row["via"] not in ROUTES or row["status"] not in ENDS:
            raise Unsupported("Unsupported route or status in session expectations.")
        if (row["turn"] in turns) == (row["via"] == "initial"):
            raise InputError("Each expected turn must start with one initial attempt.")
        turns.setdefault(row["turn"], position)
        for operation in row["operations"]:
            first_delivery.setdefault((row["turn"], operation), position)
    for row in obj["transfers"]:
        fields(row, {"from", "to", "operations"})
        identity(row["from"])
        identity(row["to"])
        identifiers(row["operations"])
        destination = turns.get(row["to"])
        if (not row["operations"] or destination is None or row["to"] in seen
                or any(first_delivery.get((row["from"], op), destination) >= destination
                       for op in row["operations"])):
            raise InputError("Expected a unique transfer of operations delivered before the destination starts.")
        seen.add(row["to"])
    # A pass needs an opening and ending for every attempt, at least
    # one delivery per required operation and a result per distinct origin.
    # A single result may be observed in multiple later turns.
    attempts = len(obj["attempts"])
    deliveries = sum(len(row["operations"]) for row in obj["attempts"])
    results = len({(row["from"], op) for row in obj["transfers"] for op in row["operations"]})
    if len(turns) + 2 * attempts + deliveries + results > MAX_EVENTS:
        raise InputError("The expectations require too many session events.")
    transfers = sum(1 + len(row["operations"]) for row in obj["transfers"])
    if 3 * attempts - len(turns) + deliveries + 2 * results + transfers > MAX_EDGES:
        raise InputError("The expectations require too many session links.")
    return obj
