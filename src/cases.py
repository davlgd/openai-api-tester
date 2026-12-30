"""The first case format is a closed synthetic vocabulary for index collisions."""

import json
import re

from .diagnostics import Analysis, POINTS, PROFILE, RULESET, VERSION, analyze
from .recording import InputError, Unsupported, parse
from .samples import initial_events, wire

SCHEMA = "oat.case/1"
KINDS = ("function_call", "message", "reasoning")
EXPECTATION = {
    "rule": "index.collision", "relation": "different-items-same-index", "previous": 3, "at": 4,
}


def synthetic(kinds, point, producer=VERSION):
    """Regenerate every value, including names. No arbitrary strings survive."""
    events = initial_events()
    for name, kind in zip(("A", "B"), kinds, strict=True):
        if kind not in KINDS:
            raise Unsupported("No synthetic template for these item types.")
        item = {"type": kind, "id": name}
        if kind == "function_call":
            item.update(name="echo", call_id="call_" + name, arguments="")
        elif kind == "message":
            item.update(role="assistant", content=[])
        else:
            item.update(summary=[])
        events.append({"type": "response.output_item.added", "sequence_number": len(events),
                       "output_index": 0, "item": item})
    return {
        "schema": SCHEMA, "analyzer": producer, "profile": PROFILE, "ruleset": RULESET,
        "capture": {"point": point, "start": "observed", "end": "unknown"},
        "events": events, "expect": EXPECTATION.copy(),
    }


def export_case(analysis: Analysis) -> dict:
    finding = analysis.report["finding"]
    if not finding or finding["rule"] != "index.collision":
        raise Unsupported("Only a supported collision can be exported.")
    evidence = [analysis.recording.events[finding[k]["event"] - 1] for k in ("previous", "at")]
    kinds = [event.value["item"].get("type") for event in evidence]
    case = synthetic(kinds, analysis.report["capture"]["point"])
    if replay(case)["outcome"] != "pass":
        raise Unsupported("The synthetic example lost the finding.")
    return case


def canonical(obj):
    # Numeric equality alone would accept true in place of 1.
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def replay(case: dict) -> dict:
    if case.get("schema") != SCHEMA or case.get("profile") != PROFILE or case.get("ruleset") != RULESET:
        raise Unsupported("Unsupported case version, profile or rule set.")
    expected = case.get("expect")
    if canonical(expected) != canonical(EXPECTATION):
        raise Unsupported("Unknown required assertion or evidence relationship.")
    producer = case.get("analyzer")
    if not isinstance(producer, str) or not re.fullmatch(r"[0-9]{1,4}(\.[0-9]{1,4}){2}", producer):
        raise InputError("Invalid producer version.")
    try:
        point = case["capture"]["point"]
        events = case["events"]
        if point not in POINTS or not isinstance(events, list) or len(events) != 4:
            raise InputError("Invalid case context or event count.")
        kinds = [e["item"]["type"] for e in events[2:]]
    except (KeyError, TypeError):
        raise InputError("Malformed synthetic case.") from None
    if canonical(case) != canonical(synthetic(kinds, point, producer)):
        raise InputError("Unexpected case fields, values or item references.")
    report = analyze(parse([wire(events)]), point).report
    result = report["finding"]
    if result:
        matches = (result["rule"] == expected["rule"]
                   and result["previous"]["event"] == expected["previous"]
                   and result["at"]["event"] == expected["at"])
        outcome = "pass" if matches else "fail"
    else:
        outcome = "inconclusive" if report["gaps"] else "fail"
    return {**report, "operation": "replay", "outcome": outcome}
