"""A trusted harness fixes the scope of the test before any candidate is read."""

from dataclasses import dataclass
import json

from .diagnostics import PROFILE, RULESET
from .recording import MAX_EVENT, InputError, Unsupported, document

SCHEMA = "oat.expect/1"
CHECKS = ("structure", "mapping", "arguments", "completed-output")
MAX_CALLS = 64


@dataclass(frozen=True)
class ExpectedCall:
    function: str
    arguments: str


def load(raw: bytes) -> tuple[ExpectedCall, ...]:
    data = document(raw)
    if data.get("schema") != SCHEMA or data.get("profile") != PROFILE or data.get("ruleset") != RULESET:
        raise Unsupported("Unsupported expectation format, profile or rule set.")
    if data.get("binding") != "output-index":
        raise Unsupported("This verifier needs an independent output index for each logical call.")
    if set(data) != {"schema", "profile", "ruleset", "binding", "checks", "calls"}:
        raise InputError("Unexpected or missing fields in the test definition.")
    checks = data["checks"]
    if not isinstance(checks, list) or not all(isinstance(c, str) for c in checks):
        raise InputError("Expected an array of check names.")
    if len(checks) != len(CHECKS) or set(checks) != set(CHECKS):
        raise Unsupported("Unknown, duplicated or missing mandatory check.")
    calls = data["calls"]
    if not isinstance(calls, list) or not 1 <= len(calls) <= MAX_CALLS:
        raise InputError("Expect between one and 64 calls.")
    expected = []
    for call in calls:
        if not isinstance(call, dict) or set(call) != {"function", "arguments"}:
            raise InputError("Each expected call needs only a function and an argument string.")
        name, args = call["function"], call["arguments"]
        if not isinstance(name, str) or not name.strip() or len(name) > 128:
            raise InputError("Invalid expected function name.")
        if not isinstance(args, str) or not 2 <= len(args) <= 8192:
            raise InputError("Invalid expected argument string.")
        document(args.encode("utf-8"))
        expected.append(ExpectedCall(name, args))
    # The entire output array must fit a single dispatched event. Single-byte
    # identities and compact UTF-8 give a lower bound, even with embedded quotes.
    output = [{"id": "i", "call_id": "c", "type": "function_call",
               "name": item.function, "arguments": item.arguments} for item in expected]
    completed = {"type": "response.completed",
                 "response": {"id": "r", "status": "completed", "output": output}}
    minimum = json.dumps(completed, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(minimum) + len(b"data:\n\n") > MAX_EVENT:
        raise InputError("The test definition cannot fit a completed output in one event.")
    return tuple(expected)
