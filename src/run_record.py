"""Private, bounded response bodies. No addresses, request headers or executable settings."""

import base64
import binascii
from dataclasses import dataclass, field
import json

from . import scenarios
from .diagnostics import PROFILE, RULESET
from .recording import InputError, Unsupported, document

SCHEMA = "oat.run/1"
STOPS = ("complete", "deadline", "cancelled", "request_budget", "byte_budget", "access_denied")
ENDS = ("complete", "transport", "unexpected_encoding", "redirect", "blocked_redirect",
        "retry", "deadline", "cancelled", "byte_budget")
MEDIA = ("json", "sse", "other")


@dataclass
class Attempt:
    scenario: str
    status: int | None = None
    media: str = "other"
    end: str = "transport"
    body: bytearray = field(default_factory=bytearray)

    def private(self):
        return {"scenario": self.scenario, "status": self.status, "media": self.media,
                "end": self.end, "body": base64.b64encode(self.body).decode("ascii")}


@dataclass
class Run:
    names: tuple[str, ...]
    budget: dict
    attempts: list[Attempt] = field(default_factory=list)
    stop: str = "complete"
    elapsed_ms: int = 0

    @property
    def remaining_bytes(self):
        return self.budget["bytes"] - sum(len(a.body) for a in self.attempts)

    def halted(self):
        if len(self.attempts) >= self.budget["requests"]:
            self.stop = "request_budget"
        elif not self.remaining_bytes:
            self.stop = "byte_budget"
        return self.stop != "complete"

    def raw(self):
        data = {"schema": SCHEMA, "profile": PROFILE, "ruleset": RULESET, "point": "client-input",
                "scenarios": self.names, "limits": self.budget, "stop": self.stop,
                "elapsed_ms": self.elapsed_ms,
                "attempts": [a.private() for a in self.attempts]}
        return (json.dumps(data, separators=(",", ":"), allow_nan=False) + "\n").encode()


def read_attempt(row):
    if (not isinstance(row, dict) or set(row) != {"scenario", "status", "media", "end", "body"}
            or row["scenario"] not in scenarios.SCENARIOS or row["end"] not in ENDS
            or row["media"] not in MEDIA or not isinstance(row["body"], str)):
        raise InputError("Invalid private attempt.")
    status = row["status"]
    if status is not None and (type(status) is not int or not 100 <= status <= 599):
        raise InputError("Invalid recorded HTTP status.")
    try:
        body = base64.b64decode(row["body"], validate=True)
    except (ValueError, binascii.Error):
        raise InputError("Invalid recorded body encoding.") from None
    if status is None and (body or row["end"] not in ("transport", "deadline", "cancelled")):
        raise InputError("Expected a recorded HTTP status.")
    if row["end"] == "redirect" and status not in (307, 308):
        raise InputError("Invalid recorded redirect.")
    if row["end"] == "retry" and status not in (429, 503):
        raise InputError("Invalid recorded retry.")
    if row["end"] == "blocked_redirect" and (status is None or not 300 <= status < 400):
        raise InputError("Expected a redirect status.")
    if row["end"] in ("retry", "redirect", "blocked_redirect", "unexpected_encoding") and (
        body or row["media"] != "other"
    ):
        raise InputError("Unexpected content on a skipped body.")
    if status in (401, 403) and (body or row["media"] != "other" or row["end"] not in (
        "complete", "cancelled", "deadline", "transport"
    )):
        raise InputError("Unexpected content after authorization failure.")
    if status is not None and 300 <= status < 400 and row["end"] == "complete":
        raise InputError("A redirect cannot complete an observation.")
    return Attempt(row["scenario"], status, row["media"], row["end"], bytearray(body))


def read_run(raw):
    obj = document(raw)
    if (obj.get("schema") != SCHEMA or obj.get("profile") != PROFILE or obj.get("ruleset") != RULESET
            or obj.get("point") != "client-input"):
        raise Unsupported("Unsupported run format, rule set or observation point.")
    if set(obj) != {"schema", "profile", "ruleset", "point", "scenarios", "limits", "stop", "elapsed_ms", "attempts"}:
        raise InputError("Unexpected or missing run fields.")
    run = Run(scenarios.selected(obj["scenarios"]), scenarios.limits(obj["limits"]), stop=obj["stop"])
    run.elapsed_ms = obj["elapsed_ms"]
    if type(run.elapsed_ms) is not int or not 0 <= run.elapsed_ms <= 2**53 - 1:
        raise InputError("Invalid recorded time.")
    if run.stop == "complete" and run.elapsed_ms >= run.budget["seconds"] * 1000:
        raise InputError("The recorded run exceeds its deadline.")
    rows = obj["attempts"]
    if run.stop not in STOPS or not isinstance(rows, list) or len(rows) > run.budget["requests"]:
        raise InputError("Invalid attempt count or stop reason.")
    step = retries = redirects = 0
    for position, row in enumerate(rows, start=1):
        attempt = read_attempt(row)
        interrupted = attempt.end in ("deadline", "cancelled", "byte_budget")
        # A user can still cancel during client teardown after a terminal observation.
        cancelled_on_close = run.stop == "cancelled" and attempt.end == "byte_budget"
        if interrupted and (position != len(rows) or (run.stop != attempt.end and not cancelled_on_close)):
            raise InputError("The interruption must end the recorded run.")
        if attempt.status in (401, 403) and (
                position != len(rows) or run.stop not in ("access_denied", "cancelled", "deadline")):
            raise InputError("The authorization failure must end the recorded run.")
        if step >= len(run.names) or attempt.scenario != run.names[step]:
            raise InputError("Recorded attempts do not follow the selected order.")
        if not run.remaining_bytes or len(attempt.body) > run.remaining_bytes:
            raise InputError("Recorded data exceeds the response budget.")
        run.attempts.append(attempt)
        # The reader stops at equality, even if a terminal occupies the
        # very last byte. A later cancellation can change only the run stop.
        if (attempt.end == "byte_budget") != (run.remaining_bytes == 0):
            raise InputError("Invalid recorded response budget.")
        if attempt.end in ("redirect", "retry") and position == run.budget["requests"]:
            raise InputError("A retry or redirect requires another request.")
        if attempt.end == "redirect":
            redirects += 1
        elif attempt.end == "retry":
            retries += 1
        else:
            step += 1
            retries = redirects = 0
        if retries > run.budget["retries"] or redirects > run.budget["redirects"]:
            raise InputError("Recorded retries or redirects exceed the budget.")
    if run.stop == "byte_budget" and rows and run.attempts[-1].end != "byte_budget":
        raise InputError("The final attempt must record the byte stop.")
    if run.stop == "complete" and step != len(run.names):
        raise InputError("The completed run omits a required attempt.")
    if run.stop == "request_budget" and (len(rows) != run.budget["requests"] or step == len(run.names)):
        raise InputError("Invalid recorded request budget.")
    if run.stop == "byte_budget" and run.remaining_bytes:
        raise InputError("Invalid recorded response budget.")
    if run.stop == "access_denied" and (not rows or run.attempts[-1].status not in (401, 403)):
        raise InputError("Missing authorization failure.")
    return run
