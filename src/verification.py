"""Verify fresh converter output against an independent, indexed call list."""

from . import expectations
from .diagnostics import PROFILE, RULESET, VERSION, analyze, identifier
from .recording import parse

SCHEMA = "oat.verification/1"


def check(outcome, reason, event=None, slot=None):
    return {"outcome": outcome, "reason": reason, "at": event.position() if event else None,
            "slot": slot}


def call_evidence(item, source):
    """When could the verifier first interpret this field as part of a call?"""
    if item.kind == "function_call" and source is not item.arguments_done:
        typed = item.identity["type"][1]
        if typed.number > source.number:
            return typed
    return source


def declarations(item):
    """Argument completion names its own channel, even before a typed close."""
    if item.arguments_done:
        yield item.arguments_done, item.arguments_done.value
    if item.kind == "function_call" and item.closed:
        yield item.closed, item.closed.value["item"]


def mapping(response, calls):
    identities = []
    failures = []
    partial = len(response.items) != len(calls)
    for slot, item in response.items.items():
        if slot >= len(calls):
            # Report only the bounded number of expected items, never an untrusted index.
            failures.append(check("fail", "unexpected_slot", item.opening))
            continue
        if item.kind not in (None, "function_call"):
            failures.append(check("fail", "unexpected_type", item.identity["type"][1], slot))
        if not identifier(item.function) or not identifier(item.call_id):
            partial = True
        # A name may first appear at argument completion. Check each
        # declaration directly so a later disagreement retains its source.
        name, first = item.identity.get("name", (None, None))
        if first and name != calls[slot].function:
            failures.append(check("fail", "wrong_function", call_evidence(item, first), slot))
        for source, fields in declarations(item):
            name = fields.get("name")
            if source is not first and identifier(name) and name != calls[slot].function:
                failures.append(check("fail", "wrong_function", call_evidence(item, source), slot))
        if "call_id" in item.identity:
            value, source = item.identity["call_id"]
            identities.append((call_evidence(item, source), slot, value))
    # A missing opening field can first appear after several other calls.
    # Only the second observation of a shared ID establishes the conflict.
    seen = set()
    for source, slot, value in sorted(identities, key=lambda row: row[0].number):
        if value in seen:
            failures.append(check("fail", "shared_call_id", source, slot))
            break
        seen.add(value)
    if failures:
        return min(failures, key=lambda row: row["at"]["event"])
    if partial:
        return check("inconclusive", "missing_call_identity")
    return check("pass", "distinct_calls")


def arguments(response, calls):
    partial = response.fragment_gap
    failures = []
    for slot, expected in enumerate(calls):
        item = response.items.get(slot)
        if item is None:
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
        # A later gap cannot extend the fragment sequence that already ended.
        if (item.first_delta and item.arguments_done and item.fragments_known_at_done
                and offset != len(expected.arguments)):
            failures.append(check("fail", "wrong_fragments", item.arguments_done, slot))
        if item.kind != "function_call" or not item.closed:
            partial = True
        for event, fields in declarations(item):
            if not isinstance(fields.get("arguments"), str):
                partial = True
            elif fields["arguments"] != expected.arguments:
                failures.append(check("fail", "wrong_arguments", call_evidence(item, event), slot))
    if failures:
        return min(failures, key=lambda row: row["at"]["event"])
    if partial:
        return check("inconclusive", "missing_argument_evidence")
    return check("pass", "assembled_arguments_match")


def reported_error(fields):
    """Distinguish an explicit failure from a field we cannot interpret."""
    details = (fields.get("error"), fields.get("incomplete_details"))
    if any(isinstance(value, dict) and value for value in details):
        return "fail"
    if any(value is not None for value in details):
        return "inconclusive"
    return None


def call_status(fields, event, slot, *, opening=False):
    problem = reported_error(fields)
    if problem == "fail":
        return check("fail", "reported_failure", event, slot)
    status = fields.get("status")
    if status in ("incomplete", "failed", "cancelled") or (not opening and status == "in_progress"):
        return check("fail", "unfinished_call", event, slot)
    if problem or ("status" in fields and status != ("in_progress" if opening else "completed")):
        return check("inconclusive", "unknown_call_status", event, slot)
    return None


def completion(response, calls):
    partial = False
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
        if kind != "response.completed" and fields.get("output", []) != []:
            partial = True
        problem = reported_error(fields)
        if problem == "fail":
            failures.append(check("fail", "reported_failure", event))
        partial |= bool(problem)
    for slot, item in response.items.items():
        if item.kind not in (None, "function_call") or slot >= len(calls):
            continue
        for event in (item.opening, item.closed):
            if not event:
                continue
            status = call_status(event.value["item"], event, slot, opening=event is item.opening)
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
