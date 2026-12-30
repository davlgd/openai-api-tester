"""Recompute the live verdict from private observations, even after disconnection."""

from . import sharing
from .diagnostics import PROFILE, RULESET, VERSION, analyze, identifier, index
from .recording import InputError, Unsupported, document, parse
from .scenarios import STREAMS


def expected_object(text):
    if not isinstance(text, str):
        return False
    try:
        value = document(text.encode())
    except InputError:
        return False
    return value == {"n": 7} and type(value["n"]) is int


def failed_state(data):
    return data.get("error") is not None or data.get("incomplete_details") is not None


def message_parts(item):
    """Project only the semantic parts. No text leaves the private observation."""
    if item.get("role") != "assistant" or not isinstance(item.get("content"), list):
        return None
    parts = []
    for part in item["content"]:
        if not isinstance(part, dict) or failed_state(part):
            return None
        kind = part.get("type")
        if kind not in ("output_text", "refusal"):
            return None
        value = part.get("text" if kind == "output_text" else "refusal")
        if not isinstance(value, str):
            return None
        parts.append((kind, value))
    return parts


def matching_text(events, parts, reasoning):
    """Check optional text events once, across all items in the response."""
    fragments = {}
    finished = set()
    for event in events:
        data = event.value
        kind = data.get("type", "")
        if not kind.startswith(("response.output_text.", "response.refusal.", "response.content_part.")):
            continue
        key = (data.get("output_index"), data.get("content_index"))
        if not all(map(index, key)):
            return False
        if key[0] in reasoning and kind.startswith("response.content_part."):
            part = data.get("part")
            if isinstance(part, dict) and part.get("type") == "reasoning_text" and not failed_state(part):
                continue
        if key not in parts:
            return False
        expected, text = parts[key]
        field = "text" if expected == "output_text" else "refusal"
        if kind.startswith("response.content_part."):
            part = data.get("part")
            if not isinstance(part, dict) or failed_state(part) or part.get("type") != expected:
                return False
            if kind.endswith(".added"):
                if key in fragments or key in finished or part.get(field, "") != "":
                    return False
            elif part.get(field) != text:
                return False
            else:
                finished.add(key)
        elif kind.split(".")[1] != expected:
            return False
        elif kind.endswith(".delta"):
            if key in finished or not isinstance(data.get("delta"), str):
                return False
            fragments.setdefault(key, []).append(data["delta"])
        elif kind.endswith(".done"):
            if data.get(field) != text:
                return False
            finished.add(key)
    return all("".join(values) == parts[key][1] for key, values in fragments.items())


def consistent_stream(analysis):
    response = analysis.responses[0]
    for event in (response.first, *response.progress):
        fields = event.value["response"]
        allowed = (("queued", "in_progress") if event is response.first
                   else (event.value["type"].removeprefix("response."),))
        if (failed_state(fields) or ("status" in fields and fields["status"] not in allowed)
                or fields.get("output", []) != []):
            return False
    output = response.last.value["response"]["output"]
    parts = {}
    reasoning = set()
    for slot, item in response.items.items():
        for event, expected in ((item.opening, "in_progress"), (item.closed, "completed")):
            if not event:
                return False
            fields = event.value["item"]
            if failed_state(fields) or fields.get("status", expected) != expected:
                return False
        if item.kind == "reasoning":
            reasoning.add(slot)
        if item.kind == "message":
            opening = item.opening.value["item"]
            if opening.get("role", "assistant") != "assistant" or opening.get("content") not in (None, []):
                return False
            final = message_parts(output[slot])
            if final is None or message_parts(item.closed.value["item"]) != final:
                return False
            for index, value in enumerate(final):
                parts[slot, index] = value
    return matching_text(analysis.recording.events, parts, reasoning)


def answer(name, data):
    if failed_state(data):
        return "incomplete"
    if name == "models":
        models = data.get("data")
        if not isinstance(models, list) or not all(
            isinstance(m, dict) and identifier(m.get("id")) for m in models
        ):
            return "unexpected_shape"
        return "observed" if models else "empty_catalog"
    output = data.get("output")
    if not isinstance(output, list) or not all(isinstance(item, dict) for item in output):
        return "unexpected_shape"
    messages = [item for item in output if item.get("type") == "message"]
    calls = [item for item in output if item.get("type") == "function_call"]
    if any(item.get("type") not in ("message", "reasoning", "function_call") for item in output):
        return "unexpected_shape"
    parts = []
    for message in messages:
        parsed = message_parts(message)
        if parsed is None:
            return "unexpected_shape"
        parts.extend(parsed)
    if any(kind == "refusal" for kind, _ in parts):
        return "refusal"
    if data.get("status") != "completed" or any(
        failed_state(item) or item.get("status", "completed") != "completed" for item in output
    ):
        return "incomplete"
    if name in ("tool", "tool-stream"):
        if (len(calls) == 1 and calls[0].get("name") == "demo_echo"
                and identifier(calls[0].get("call_id")) and expected_object(calls[0].get("arguments"))):
            return "observed"
        return "model_choice"
    texts = [text for kind, text in parts if kind == "output_text"]
    if calls or len(messages) != 1 or len(texts) != 1:
        return "model_choice"
    if name == "structured":
        return "observed" if expected_object(texts[0]) else "model_choice"
    return "observed" if texts[0].strip() == ("7" if name == "tool-result" else "OK") else "model_choice"


def observation(attempt):
    """Report what was actually observed, retaining a direct conflict even on a short read."""
    code = attempt.status
    name = attempt.scenario
    analysis = None
    if name in STREAMS and attempt.media == "sse" and code is not None and 200 <= code < 300:
        try:
            analysis = analyze(parse([bytes(attempt.body)]), "client-input")
        except Unsupported:
            return "unsupported", None
        except InputError:
            return "invalid_stream", None
        if analysis.report["outcome"] == "fail":
            return "conflict", analysis
    # A decisive HTTP status survives an incomplete or encoded error page.
    # An expected error probe still needs the JSON object as evidence.
    if attempt.end == "retry":
        return "retry", None
    if code in (405, 501):
        return "unsupported", None
    if code in (401, 403):
        return "access_denied", None
    expected_error = name == "error" and code in (400, 422)
    if code is not None and code >= 400 and not expected_error:
        return "http_error", None
    if attempt.end != "complete":
        return attempt.end, analysis
    if expected_error and attempt.media == "json":
        try:
            data = document(bytes(attempt.body))
        except InputError:
            return "unexpected_shape", None
        return ("observed" if isinstance(data.get("error"), dict) else "unexpected_shape"), None
    if code is None or not 200 <= code < 300:
        return "http_error", None
    if name == "error":
        return "error_not_observed", None
    if name in STREAMS:
        if not analysis:
            return "unexpected_media", None
        if analysis.report["outcome"] != "pass" or len(analysis.responses) != 1:
            return "incomplete", analysis
        if not consistent_stream(analysis):
            return "incomplete", analysis
        return answer(name, analysis.responses[0].last.value["response"]), analysis
    if attempt.media != "json":
        return "unexpected_media", None
    try:
        return answer(name, document(bytes(attempt.body))), None
    except InputError:
        return "invalid_json", None


def verdict(results, stop):
    if "conflict" in results:
        return "fail"
    if stop == "cancelled" or "cancelled" in results:
        return "cancelled"
    if stop in ("deadline", "access_denied") or any(status in results for status in
            ("transport", "http_error", "blocked_redirect", "unexpected_encoding", "invalid_stream",
             "invalid_json", "access_denied", "deadline")):
        return "error"
    if "unsupported" in results:
        return "unsupported"
    if stop != "complete" or not results or any(status != "observed" for status in results):
        return "inconclusive"
    return "pass"


def summarize(run):
    attempts = []
    results = []
    for i, attempt in enumerate(run.attempts, start=1):
        status, analysis = observation(attempt)
        if status not in ("retry", "redirect"):
            results.append(status)
        attempts.append({"number": i, "scenario": attempt.scenario, "http": attempt.status,
                         "status": status, "stop": attempt.end, "bytes": len(attempt.body),
                         "inspection": analysis.report if analysis else None})
    return {"schema": "oat.live/1", "operation": "live", "analyzer": VERSION,
            "profile": PROFILE, "ruleset": RULESET, "point": "client-input",
            "outcome": verdict(results, run.stop), "stop": run.stop, "scenarios": list(run.names),
            "limits": run.budget, "attempts": attempts,
            "elapsed_ms": run.elapsed_ms,
            "remaining": {"requests": run.budget["requests"] - len(attempts), "bytes": run.remaining_bytes,
                          "milliseconds": 0 if run.stop == "deadline" else max(
                              0, run.budget["seconds"] * 1000 - run.elapsed_ms)}}


def preview(run, number):
    if not 1 <= number <= len(run.attempts):
        raise InputError("Select an attempt number from the recorded run.")
    attempt = run.attempts[number - 1]
    result, analysis = observation(attempt)
    outcome = verdict([result], attempt.end)
    header = (f"# Observation · attempt {number}\n\n"
              f"Scenario `{attempt.scenario}` at `client-input` · {len(attempt.body)} bytes\n\n"
              f"Scenario verdict **{outcome.capitalize()}** · {result.replace('_', ' ')} · read stopped at `{attempt.end}`\n\n")
    if analysis:
        report = sharing.preview(analysis)
        report["markdown"] = header + report["markdown"].replace("# Stream diagnosis", "## Stream structure only", 1)
    else:
        reason = "This attempt has no supported stream for synthetic replay."
        report = {"schema": "oat.share/1", "operation": "report", "analyzer": VERSION,
                  "markdown": header + "## Summary only\n\n" + reason + "\n", "case": None, "reason": reason}
    report["outcome"] = outcome
    return report


def describe(report):
    if report.get("mode") == "preview":
        lines = ["Preview only | " + report["target"], report["warning"],
                 f"Up to {report['max_attempts']} attempts | authorization requested: {report['use_token']}"]
        if report["model"] is not None:
            lines.append("Model: " + report["model"])
        for step in report["steps"]:
            lines.append(f"{step['scenario']} | {step['method']} {step['path']} | "
                         f"max output tokens: {step['max_output_tokens'] or 'n/a'}")
        lines.extend(f"{k}: {v}" for k, v in report["limits"].items())
        if report.get("save_private"):
            lines.append("Private save selected. Response bodies may contain sensitive data.")
        lines.append("Review the plan before adding --execute.")
        return "\n".join(lines)
    lines = [f"live | {report['outcome']} | {report['stop']} | client-input"]
    for row in report["attempts"]:
        lines.append(f"{row['number']}. {row['scenario']} | HTTP {row['http'] or 'unknown'} | "
                     f"{row['status']} | {row['bytes']} bytes | stop: {row['stop']}")
        data = row["inspection"]
        if data and data["finding"]:
            hit = data["finding"]
            lines.append(f"{hit['rule']} at events {hit['previous']['event']} and {hit['at']['event']}")
    remaining = report["remaining"]
    lines.append(f"Elapsed: {report['elapsed_ms']} ms")
    lines.append(f"Remaining: {remaining['requests']} requests, {remaining['bytes']} bytes, "
                 f"{remaining['milliseconds']} ms")
    return "\n".join(lines)
