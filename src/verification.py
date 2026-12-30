"""Verify fresh converter output against an independent, indexed call list."""

from . import expectations
from .diagnostics import PROFILE, RULESET, VERSION, analyze, identifier
from .recording import parse

SCHEMA = "oat.verification/1"


def check(outcome, reason, event=None, slot=None):
    return {"outcome": outcome, "reason": reason, "at": event.position() if event else None,
            "slot": slot}


def mapping(response, calls):
    owners = {}
    partial = len(response.items) != len(calls)
    for slot, item in response.items.items():
        if slot >= len(calls):
            # Report only the bounded number of expected items, never an untrusted index.
            return check("fail", "unexpected_slot", item.opening)
        if item.kind != "function_call":
            return check("fail", "unexpected_type", item.opening, slot)
        if not identifier(item.function) or not identifier(item.call_id):
            partial = True
        # A later observation may establish a mismatch even if the opening
        # was incomplete. Keep the actual source for each identity field.
        if "name" in item.identity:
            name, source = item.identity["name"]
            if name != calls[slot].function:
                return check("fail", "wrong_function", source, slot)
        if "call_id" in item.identity:
            value, source = item.identity["call_id"]
            if value in owners:
                event, index = max((source, slot), owners[value], key=lambda pair: pair[0].number)
                return check("fail", "shared_call_id", event, index)
            owners[value] = source, slot
    if partial:
        return check("inconclusive", "missing_call_identity")
    return check("pass", "distinct_calls")


def arguments(response, calls):
    partial = response.fragment_gap
    failures = []
    for slot, expected in enumerate(calls):
        item = response.items.get(slot)
        if item is None or item.kind != "function_call":
            partial = True
            continue
        # A later gap or completion cannot displace an earlier proven mismatch.
        offset = 0
        for delta in item.confirmed_deltas:
            part = delta.value["delta"]
            if not expected.arguments.startswith(part, offset):
                failures.append(check("fail", "wrong_fragments", delta, slot))
                break
            offset += len(part)
        if (not item.first_delta or not item.fragments_known or response.fragment_gap
                or not item.arguments_done):
            partial = True
        elif offset != len(expected.arguments):
            failures.append(check("fail", "wrong_fragments", item.arguments_done, slot))
        for event, container in ((item.arguments_done, None), (item.closed, "item")):
            if not event:
                partial = True
                continue
            fields = event.value[container] if container else event.value
            if not isinstance(fields.get("arguments"), str):
                partial = True
            elif fields["arguments"] != expected.arguments:
                failures.append(check("fail", "wrong_arguments", event, slot))
    if failures:
        return min(failures, key=lambda row: row["at"]["event"])
    if partial:
        return check("inconclusive", "missing_argument_evidence")
    return check("pass", "assembled_arguments_match")


def call_status(fields, event, slot):
    if fields.get("status") in ("in_progress", "incomplete", "failed", "cancelled"):
        return check("fail", "unfinished_call", event, slot)
    if "status" in fields and fields["status"] != "completed":
        return check("inconclusive", "unknown_call_status", event, slot)
    return None


def completion(response, calls):
    start = response.first.value["response"]
    partial = "output" in start and start["output"] != []
    states = {"response.created": ("queued", "in_progress"), "response.queued": ("queued",),
              "response.in_progress": ("in_progress",), "response.completed": ("completed",)}
    checkpoints = [response.first, *response.progress]
    if response.last:
        checkpoints.append(response.last)
    failures = []
    for event in checkpoints:
        fields = event.value["response"]
        kind = event.value["type"]
        if kind not in states or fields.get("status") in ("failed", "incomplete", "cancelled"):
            failures.append(check("fail", "response_not_completed", event))
            continue
        if "status" in fields and fields["status"] not in states[kind]:
            partial = True
        for key in ("error", "incomplete_details"):
            details = fields.get(key)
            if isinstance(details, dict) and details:
                failures.append(check("fail", "reported_failure", event))
            if details is not None:
                partial = True
    for slot, item in response.items.items():
        opening = item.opening.value["item"]
        if "status" in opening and opening["status"] != "in_progress":
            partial = True
        if item.kind == "function_call" and item.closed and slot < len(calls):
            status = call_status(item.closed.value["item"], item.closed, slot)
            if status and status["outcome"] == "fail":
                failures.append(status)
            partial |= bool(status)
    if failures:
        return min(failures, key=lambda row: row["at"]["event"])
    last = response.last
    if not last:
        return check("inconclusive", "missing_completion")
    final = last.value["response"]
    if final.get("status") in ("in_progress", "queued"):
        return check("fail", "response_not_completed", last)
    partial |= final.get("status") != "completed"
    if not isinstance(final.get("output"), list):
        return check("inconclusive", "unknown_final_output", last)
    output = final["output"]
    if len(output) != len(calls):
        return check("fail", "wrong_call_count", last)
    item_ids, call_ids = set(), set()
    for slot, (item, expected) in enumerate(zip(output, calls, strict=True)):
        if not isinstance(item, dict):
            partial = True
            continue
        for key, wanted in (("type", "function_call"), ("name", expected.function),
                            ("arguments", expected.arguments)):
            value = item.get(key)
            if not isinstance(value, str):
                partial = True
            elif value != wanted:
                return check("fail", "wrong_final_call", last, slot)
        status = call_status(item, last, slot)
        if status and status["outcome"] == "fail":
            return status
        partial |= bool(status)
        for key, seen in (("id", item_ids), ("call_id", call_ids)):
            value = item.get(key)
            if not identifier(value):
                partial = True
            elif value in seen:
                return check("fail", "shared_final_identity", last, slot)
            else:
                seen.add(value)
                opened = response.items.get(slot)
                prior = opened.identity.get(key) if opened else None
                if prior is None or prior[1] is last:
                    partial = True
                elif prior[0] != value:
                    return check("fail", "wrong_final_identity", last, slot)
                elif prior[1] is not opened.opening:
                    partial = True
    if partial:
        return check("inconclusive", "unknown_final_fields", last)
    return check("pass", "completed_output_matches", last)


def explicit_failure(analysis):
    """Distinguish a stream error from a failure belonging to a different attempt."""
    responses = analysis.responses
    for event in analysis.recording.events:
        kind = event.value.get("type")
        if kind == "error":
            return event
        if kind not in ("response.failed", "response.incomplete"):
            continue
        response = event.value.get("response")
        if not responses or (len(responses) == 1 and isinstance(response, dict)
                             and response.get("id") == responses[0].name):
            return event
    return None


def verify(calls, raw: bytes, *, point="unknown") -> dict:
    analysis = analyze(parse([raw]), point)
    report = analysis.report
    finding = report["finding"]
    structure = check(report["outcome"], finding["rule"] if finding else
                      "evidence_gaps" if report["gaps"] else "profile_satisfied")
    if finding:
        structure["at"] = finding["at"]
    results = {"structure": structure}
    tests = {"mapping": mapping, "arguments": arguments, "completed-output": completion}
    # A test specifies one response. Do not select the most convenient attempt.
    for name, run in tests.items():
        if len(analysis.responses) != 1:
            results[name] = check("inconclusive", "unknown_correspondence")
        else:
            results[name] = run(analysis.responses[0], calls)
    error = explicit_failure(analysis)
    if error:
        previous = results["completed-output"]
        if previous["outcome"] != "fail" or error.number < previous["at"]["event"]:
            results["completed-output"] = check("fail", "reported_failure", error)
    if any(row["outcome"] == "fail" for row in results.values()):
        outcome = "fail"
    elif all(results.get(key, {}).get("outcome") == "pass" for key in expectations.CHECKS):
        outcome = "pass"
    else:
        outcome = "inconclusive"
    return {
        "schema": SCHEMA, "analyzer": VERSION, "operation": "verify", "outcome": outcome,
        "profile": PROFILE, "ruleset": RULESET, "definition": expectations.SCHEMA,
        "expected_calls": len(calls), "checks": results, "inspection": report,
    }


def describe(result):
    lines = [f"verify | {result['outcome']} | {result['expected_calls']} expected calls",
             f"{result['profile']} | {result['ruleset']} | {result['definition']}"]
    for key in expectations.CHECKS:
        row = result["checks"][key]
        location = f" at event {row['at']['event']}" if row["at"] else ""
        if row["slot"] is not None:
            location += f" (index {row['slot']})"
        lines.append(f"{key} | {row['outcome']} | {row['reason'].replace('_', ' ')}{location}")
    gaps = result["inspection"]["gaps"]
    if gaps:
        lines.append("Limits: " + ", ".join(gap.replace("_", " ") for gap in gaps))
    return "\n".join(lines)
