"""Replay a frozen, synthetic set. No test definitions are learned from the observed output."""

from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import logging
import argparse
from hashlib import sha256
import json
from pathlib import Path
import platform
import re
from statistics import median
import sys
import sysconfig
import time
import tracemalloc

ROOT = Path(__file__).resolve().parents[1]
if __name__ != "__main__" or "--installed" not in sys.argv[1:]:
    sys.path.insert(0, str(ROOT))
try:
    from src import (comparison, diagnostics, expectations, live_results, recording, run_record,
                     session_checks, session_data, session_view, sharing, verification)
except ImportError:
    if __name__ != "__main__":
        raise
    print("Install the matching tester and its dependencies in this environment.", file=sys.stderr)
    raise SystemExit(2) from None

CORPUS = ROOT / "examples" / "qualification"
NAME = "evidence-15-d"
DIGEST = "888da8511b3fa200e88261dfaf01ae59fc0dbbe7b985109b44ff8688d57896df"
# Pin the advertised limits separately. Changing a parser constant must not
# silently change both the test data and the published qualification target.
BOUNDARIES = {"bytes": 4 * 1024 * 1024, "event_bytes": 256 * 1024, "events": 10_000,
              "nodes": 120_000, "depth": 48}
CLASSES = {"failure": "fail", "control": "pass", "uncertain": "inconclusive"}
COUNTS = {"external_incidents": 0, "patterns": 15, "fail": 15, "pass": 15,
          "inconclusive": 15, "distinct_controls": 5, "repeated_variants": 0}


class QualificationError(ValueError):
    """A fixed diagnostic from the qualification protocol."""


def read_set(folder=CORPUS):
    """Check all bytes before using any expectations. Normalize checkout line endings."""
    digest = sha256()
    contents = {}
    remaining = BOUNDARIES["bytes"]
    files = sorted(folder.glob("*.json"))
    for path in files:
        if path.is_symlink() or not path.is_file() or not re.fullmatch(r"[a-z0-9-]+\.json", path.name):
            raise QualificationError("Unexpected qualification input.")
        # Keep the entire small collection bounded even when a file was replaced.
        with path.open("rb") as source:
            raw = source.read(remaining + 1)
        remaining -= len(raw)
        if remaining < 0:
            raise QualificationError("The frozen fixture set has changed.")
        raw = raw.replace(b"\r\n", b"\n")
        digest.update(path.name.encode() + b"\0" + raw + b"\0")
        contents[path.stem] = raw
    if digest.hexdigest() != DIGEST:
        raise QualificationError("The frozen fixture set has changed.")
    data = {stem: recording.document(raw) for stem, raw in contents.items()}
    manifest = data.pop("manifest")
    if manifest["target"] != diagnostics.VERSION:
        raise QualificationError("Install the analyzer version targeted by the frozen manifest.")
    if (manifest["name"] != NAME or manifest["schema"] != "oat.fixtures/1"
            or manifest["source"] != "synthetic" or manifest["totals"] != COUNTS):
        raise QualificationError("Wrong set or totals.")
    cases = manifest["cases"]
    if len(cases) != COUNTS["patterns"] or len({c["id"] for c in cases}) != len(cases):
        raise QualificationError("Missing or repeated pattern.")
    inputs = {case[k]["input"] for case in cases for k in CLASSES}
    definitions = {case["definition"] for case in cases if case["definition"]}
    controls = {case["control"]["input"] for case in cases}
    if set(data) != inputs | definitions or len(controls) != COUNTS["distinct_controls"]:
        raise QualificationError("Inconsistent fixture inventory.")
    if any(case[key]["outcome"] != value for case in cases for key, value in CLASSES.items()):
        raise QualificationError("Case labels do not match the protocol.")
    return cases, data


def encode(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def stream(frames):
    """One row per dispatched SSE event, with a literal end marker when present."""
    return b"".join(b"data: " + (b"[DONE]" if row == "[DONE]" else encode(row)) + b"\n\n"
                    for row in frames)


def prepare(case, target, data):
    """Return a zero-argument check. Materialize input bytes before timing the analyzer."""
    obj = data[target["input"]]
    action = case["operation"]
    if action == "verify-session":
        definition = session_data.expectations(encode(data[case["definition"]]))
        raw = encode(obj)
        return lambda: session_checks.analyze(raw, definition)
    raw = stream(obj["frames"])
    if action == "verify":
        definition = expectations.load(encode(data[case["definition"]]))
        return lambda: verification.verify(definition, raw, point=case["point"])
    if action == "inspect":
        return lambda: comparison.inspect(raw, case["profile"], case["point"]).report
    if action == "compare":
        def compare_clients():
            left = comparison.inspect(raw, case["profile"], case["point"])
            right = comparison.inspect(raw, case["profile"], case["point"])
            return comparison.compare(left, right, clients=tuple(obj["observations"]))
        return compare_clients
    raise QualificationError("Unknown operation.")


def evidence(report):
    """Retain reasons and event locations, including uncertainty without a finding."""
    action = report["operation"]
    if action == "compare":
        clients = report["clients"]
        return {(reason, None) for reason in [clients["status"], *clients["changed"]]}
    if action == "verify":
        return {(row["reason"], row["at"]["event"] if row["at"] else None)
                for row in report["checks"].values() if row["outcome"] == report["outcome"]}
    first = report["finding"]
    if action == "verify-session":
        pairs = {(gap["reason"], None) for gap in report["gaps"]}
        if first:
            pairs.add((first["reason"], first["event"]))
        return pairs
    pairs = {(gap, None) for gap in report["gaps"]}
    if first:
        pairs.add((first["rule"], first["at"]["event"]))
    return pairs


def consistent_verification(report):
    """The overall verdict alone cannot certify that each assertion ran."""
    checks = report["checks"]
    success = {"structure": "profile_satisfied", "mapping": "distinct_calls",
               "arguments": "assembled_arguments_match", "completed-output": "completed_output_matches"}
    if report["definition"] != "oat.expect/1" or checks.keys() != success.keys():
        return False
    for key, row in checks.items():
        if (row["outcome"] == "pass") != (row["reason"] == success[key]):
            return False
        if row["outcome"] == "pass":
            # Only completed output has a positive location in this set.
            if row["slot"] is not None or (row["at"] is not None) != (key == "completed-output"):
                return False
            if row["at"] and row["at"]["event"] != report["inspection"]["events"]:
                return False
    observed = {row["outcome"] for row in checks.values()}
    if not observed <= {"pass", "fail", "inconclusive"}:
        return False
    outcome = "fail" if "fail" in observed else "pass" if observed == {"pass"} else "inconclusive"
    inspection = report["inspection"]
    return (outcome == report["outcome"] and inspection["schema"] == "oat.report/1"
            and inspection["analyzer"] == report["analyzer"] and inspection["operation"] == "inspect"
            and inspection["outcome"] == checks["structure"]["outcome"])


def complete_evidence(report):
    """A passing classification requires positive, complete evidence."""
    if report["gaps"] != []:
        return False
    if report.get("operation") == "verify-session":
        return (report["coverage"] == "complete" and report["finding"] is None
                and report["additional_conflicts"] == 0)
    if report["capture"]["start"] != "observed" or report["capture"]["end"] != "observed":
        return False
    # A comparison side is a summary and does not carry the full finding.
    if "operation" not in report:
        return True
    return (report["finding"] is None and report["additional_conflicts"] == 0
            and report["tail"] is None and report["unevaluated"] == [])


def client_evidence(clients, fixture):
    """Rebuild the observation summaries from the trusted inputs."""
    digest = sha256(stream(fixture["frames"])).hexdigest()
    for side, source in zip(("left", "right"), fixture["observations"], strict=True):
        if source is None:
            if clients[side] is not None:
                return False
            continue
        expected = {key: source[key] for key in ("method", "version", "outcome", "observed")}
        if source["input_sha256"] != digest or clients[side] != {**expected, "linked": True}:
            return False
    compared = [] if None in fixture["observations"] else ["outcome", "calls", "items"]
    return clients["compared"] == compared and clients["unobserved"] == []


def ordered_finding(report, finding):
    """Every conflict in this collection links two distinct, ordered events."""
    if report["operation"] == "verify-session":
        prior = finding["previous"]
        return type(prior) is int and 1 <= prior < finding["event"] <= len(report["timeline"])
    prior, at = finding["previous"], finding["at"]
    return (1 <= prior["event"] < at["event"] <= report["events"]
            and 0 <= prior["start"] < prior["end"] <= at["start"] < at["end"] <= report["bytes"])


def check(case, target, report, data):
    schemas = {"compare": "oat.comparison/1", "inspect": "oat.report/1",
               "verify": "oat.verification/1", "verify-session": "oat.session-report/1"}
    action = case["operation"]
    fixture = data[target["input"]]
    if (report["operation"] != action or report["schema"] != schemas[action]
            or report["analyzer"] != diagnostics.VERSION or report["outcome"] != target["outcome"]):
        return False
    sides = [report["left"], report["right"]] if action == "compare" else [report]
    if action == "compare":
        # The comparison case uses identical bytes. Only the observations
        # may change, and the control must confirm both observations agree.
        status = {"pass": "equal", "fail": "different", "inconclusive": "missing_record"}
        changed = [target["reason"]] if target["outcome"] == "fail" else []
        if (report["wire"] != "equal" or report["first_difference"] is not None
                or any(side["outcome"] != "pass" for side in sides)
                or not client_evidence(report["clients"], fixture)
                or report["clients"]["status"] != status[target["outcome"]]
                or report["clients"]["changed"] != changed):
            return False
    if action == "verify":
        if (not consistent_verification(report)
                or report["expected_calls"] != len(data[case["definition"]]["calls"])):
            return False
        sides.append(report["inspection"])
    if any((side["profile"], side["ruleset"]) != (case["profile"], case["ruleset"]) for side in sides):
        return False
    if action == "verify-session":
        expected = [(i, r["point"], r["kind"]) for i, r in enumerate(fixture["events"], 1)]
        observed = [(r["event"], r["point"], r["kind"]) for r in report["timeline"]]
        if (case["point"] != "per-event" or report["definition"] != "oat.session-expect/1"
                or report["coverage"] != fixture["coverage"] or observed != expected):
            return False
        observations = [report]
    else:
        observations = [report["inspection"]] if action == "verify" else sides
        if any(side["capture"]["point"] != case["point"] or side["events"] != len(fixture["frames"])
               for side in observations):
            return False
    for row in observations:
        if row["outcome"] == "pass" and not complete_evidence(row):
            return False
        if action != "compare":
            if (row["outcome"] == "fail") != (row["finding"] is not None):
                return False
            if row["finding"] and not ordered_finding(row, row["finding"]):
                return False
            if row["outcome"] == "inconclusive" and (row["additional_conflicts"] or not row["gaps"]):
                return False
    return "reason" not in target or (target["reason"], target.get("event")) in evidence(report)


def measure(call, repeats):
    """Wall time for a complete in-memory report. Trace allocations in a separate pass."""
    reference = call()
    times = []
    for _ in range(repeats):
        start = time.perf_counter_ns()
        observed = call()
        times.append(time.perf_counter_ns() - start)
        if observed != reference:
            raise QualificationError("Different results across repeated observations.")
    tracemalloc.start()
    try:
        extra = call()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    if extra != reference:
        raise QualificationError("Different result while tracing allocations.")
    return reference, median(times) / 1e6, peak


def evaluate(cases, data, *, repeats=0, baseline=False):
    totals = {key: Counter() for key in CLASSES}
    errors, timing, memory = [], [], []
    covered = {key: set() for key in CLASSES}
    for case in cases:
        for cls, required in CLASSES.items():
            target = case[cls]
            if case["id"] in covered[cls]:
                errors.append(f"{case['id']}/{cls}/duplicate")
                continue
            if baseline:
                outcome = "inconclusive"
                valid = outcome == required
            else:
                call = prepare(case, target, data)
                if repeats:
                    report, ms, peak = measure(call, repeats)
                    if cls == "failure":
                        timing.append(ms)
                    memory.append(peak)
                else:
                    report = call()
                valid = target["outcome"] == required and check(case, target, report, data)
                outcome = report["outcome"]
            covered[cls].add(case["id"])
            totals[cls][outcome] += 1
            if not valid:
                errors.append(f"{case['id']}/{cls}")
    missing = {key: COUNTS[value] - len(covered[key]) for key, value in CLASSES.items()}
    return {
        "qualified": not errors and not any(missing.values()) and not baseline,
        "observed": {key: dict(count) for key, count in totals.items()},
        "skipped": missing, "mismatches": errors,
        "median_failure_ms": round(median(timing), 4) if timing else None,
        "slowest_failure_ms": round(max(timing), 4) if timing else None,
        "max_traced_bytes": max(memory, default=None),
    }


def at_limits():
    """Each limit must accept its boundary and reject a single further unit."""
    sample = b"data: {}\n\n"
    comment = b":" + b" " * (BOUNDARIES["event_bytes"] - 3) + b"\n\n"
    body = comment * (BOUNDARIES["bytes"] // BOUNDARIES["event_bytes"])
    events = sample * BOUNDARIES["events"]
    depth = BOUNDARIES["depth"]
    nested = b'{"a":' + b"[" * (depth - 1) + b"0" + b"]" * (depth - 1) + b"}"
    nodes = b'{"a":[' + b"0," * (BOUNDARIES["nodes"] - 3) + b"0]}"
    tests = [
        ("bytes", lambda x: recording.parse([x]), body, body + b"\n", "Input byte"),
        ("event_bytes", lambda x: recording.parse([x]), comment, b":" + comment, "Event byte"),
        ("events", lambda x: recording.parse([x]), events, events + sample, "Too many events"),
        ("depth", recording.document, nested, nested.replace(b"0", b"[0]"), "JSON depth"),
        ("nodes", recording.document, nodes, nodes.replace(b"0]}", b"0,0]}"), "Expected a bounded"),
    ]
    tested = []
    for key, check_value, valid, excessive, prefix in tests:
        check_value(valid)
        try:
            check_value(excessive)
        except recording.InputError as exc:
            if not str(exc).startswith(prefix):
                raise
            tested.append(key)
        else:
            raise QualificationError(f"Limit not enforced for {key}")
    return tested


def privacy(data):
    """Plant a canary in copies only. Never print captured data on a failed check."""
    marker = "OAT-SYNTHETIC-PRIVATE-92d71"
    private = deepcopy(data["occupied-slot-failure"]["frames"])
    for row in private:
        row.update(authorization=marker, prompt=marker, url="https://invalid.invalid/" + marker)
        if "item" in row:
            row["item"]["name"] = marker
        if "delta" in row:
            row["delta"] = marker
    session = deepcopy(data["retry"])
    session["events"][2].update(arguments=marker, function=marker)
    collected = StringIO()
    logger = logging.getLogger()
    sink = logging.StreamHandler(collected)
    level = logger.level
    previous = logger.handlers[:]
    logger.handlers[:] = [sink]
    try:
        logger.setLevel(logging.DEBUG)
        with redirect_stdout(collected), redirect_stderr(collected):
            trace = comparison.inspect(stream(private), diagnostics.PROFILE, "client-input")
            preview = sharing.preview(trace.analysis)
            multi = session_checks.analyze(encode(session))
            definition = expectations.load(encode(data["calls-expected"]))
            verified = verification.verify(definition, trace.raw)
            compared = comparison.compare(trace, trace, requests=({"input": marker}, {"input": marker}))
            run = run_record.Run(("stream",), {"requests": 1, "seconds": 2, "bytes": 65536,
                                                "tokens": 64, "retries": 0, "redirects": 0})
            run.attempts.append(run_record.Attempt("stream", status=200, media="sse",
                                                   end="complete", body=bytearray(trace.raw)))
            offline = run_record.read_run(run.raw())
            live = live_results.summarize(offline)
            one_attempt = live_results.preview(offline, 1)
            tested = [encode(preview), sharing.render(preview).encode(), encode(trace.report),
                      encode(multi), session_view.timeline(multi), session_view.describe(multi).encode(),
                      encode(verified), verification.describe(verified).encode(),
                      encode(compared), comparison.describe(compared).encode(),
                      encode(live), live_results.describe(live).encode(),
                      encode(one_attempt), sharing.render(one_attempt).encode()]
    finally:
        logger.handlers[:] = previous
        logger.setLevel(level)
    if not preview["case"] or not one_attempt["case"] or marker.encode() not in trace.raw:
        raise QualificationError("The export probe did not exercise the expected case.")
    return not any(marker.encode() in item for item in [*tested, collected.getvalue().encode()])


def qualify(cases, data, *, repeats=0, baseline=False):
    results = evaluate(cases, data, repeats=repeats, baseline=baseline)
    results["privacy_passed"] = privacy(data)
    results["limits_passed"] = at_limits()
    if not results["privacy_passed"] or set(results["limits_passed"]) != set(BOUNDARIES):
        results["qualified"] = False
    return results


def platform_details():
    # On Windows, platform.uname() uses socket.gethostname() even when
    # we only ask for the OS. The offline checks forbid that lookup too.
    if sys.platform == "win32":
        release = ".".join(map(str, sys.getwindowsversion()[:3]))
        return ["Windows", release, sysconfig.get_platform(), platform.python_version()]
    return [platform.system(), platform.release(), platform.machine(), platform.python_version()]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--installed", action="store_true", help="require the analyzer in this environment")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--repeat", type=int, choices=range(1, 21), help="timed runs per case (default: 5)")
    mode.add_argument("--baseline", action="store_true", help="always abstain without timing, expect a failed gate")
    args = parser.parse_args(argv)
    repetitions = 0 if args.baseline else (args.repeat or 5)
    try:
        if args.installed and not Path(diagnostics.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()):
            raise QualificationError("Expected an isolated installation, found a checkout.")
        cases, data = read_set()
    except (QualificationError, recording.InputError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except OSError:
        print("Cannot read the qualification inputs.", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Qualification aborted while loading inputs: {type(exc).__name__}", file=sys.stderr)
        return 2
    try:
        results = qualify(cases, data, baseline=args.baseline, repeats=repetitions)
        status = 0 if results["qualified"] else 1
        output = json.dumps({
            "set": NAME, "digest": DIGEST, "analyzer": diagnostics.VERSION,
            "profiles": sorted({case["profile"] + " · " + case["ruleset"] for case in cases}),
            "platform": platform_details(),
            "repetitions": repetitions, "baseline": args.baseline, **results,
        }, indent=2, allow_nan=False)
    except (QualificationError, recording.InputError) as exc:
        print(f"Qualification aborted during analysis: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        # Never echo report fields or input data from an unexpected exception.
        print(f"Qualification aborted during analysis: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(output)
    return status


if __name__ == "__main__":
    sys.exit(main())
