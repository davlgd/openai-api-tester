"""Independent streaming checks for one Chat Completions exchange."""

from dataclasses import dataclass, field
import time

from .diagnostics import Analysis, Rule, VERSION, identifier, index
from .recording import Event, InputError, Recording, SECONDS, Unsupported

PROFILE = "chat-sse/1"
RULESET = "chat/1"
RULES = {
    "chat.reference": Rule(
        "A choice and tool index identify one call with a stable ID and function name.",
        "A call changed identity or its identifier moved within the choice.",
        "A client may attach arguments to a different tool.",
        "Follow the choice and tool indexes from the first observed identifier.",
        "A fragment can omit the identifier. Two choices have separate index spaces.",
    ),
    "chat.finish": Rule(
        "A finished choice receives no more deltas or finish reasons.",
        "A choice appeared again after its finish reason.",
        "Reconstruction can stop before the last fragment.",
        "Compare the finish position with the next chunk for that choice.",
        "An empty choices array with usage is separate from the finished choice.",
    ),
    "chat.boundary": Rule(
        "The optional usage-only chunk comes last before a single end marker.",
        "Another chunk followed the closing statistics or end marker.",
        "A consumer can miss events after the expected boundary.",
        "Check whether separate exchanges were joined in the recording.",
        "This profile expects exactly one exchange per recording.",
    ),
}


@dataclass
class Call:
    first: Event
    name: tuple[str, Event] | None = None
    call_id: tuple[str, Event] | None = None
    fragments: list[tuple[str, Event]] = field(default_factory=list)
    arguments_known: bool = True


@dataclass
class Choice:
    first: Event
    outputs: dict[str, Event] = field(default_factory=dict)
    outputs_known: bool = True
    calls_known: bool = True
    calls: dict[int, Call] = field(default_factory=dict)
    identifiers: dict[str, tuple[int, Event]] = field(default_factory=dict)
    finish: Event | None = None
    reason: str | None = None


class Chat:
    def __init__(self):
        self.choices = {}
        self.gaps = []
        self.finding = None
        self.extra = 0
        self.source = None
        self.done = None
        self.usage = None
        self.opening = False
        self.identity_lost = False

    def gap(self, code):
        if code not in self.gaps:
            self.gaps.append(code)

    def conflict(self, key, earlier, event):
        if self.finding:
            self.extra += 1
            return
        rule = RULES[key]
        self.finding = {
            "rule": key, "category": "profile", "severity": "error", "confidence": "observed",
            "previous": earlier.position(), "at": event.position(),
            "expected": rule.expected, "observed": rule.observed,
            "impact": rule.impact, "next_check": rule.next_check,
        }

    def tool(self, choice, data, event):
        if not isinstance(data, dict) or not index(data.get("index")):
            choice.calls_known = False
            self.gap("missing_tool_index")
            return
        function_call = data.get("type", "function") == "function"
        if not function_call or data.keys() - {"index", "type", "id", "function"}:
            choice.calls_known = False
            self.gap("unknown_tool_shape")
        # An extension cannot hide an explicit change of ID at this index.
        slot = data["index"]
        call = choice.calls.setdefault(slot, Call(event))
        if "id" in data:
            value = data["id"]
            if not identifier(value):
                self.gap("unknown_call_identity")
            elif call.call_id and value != call.call_id[0]:
                self.conflict("chat.reference", call.call_id[1], event)
            else:
                prior, first = choice.identifiers.setdefault(value, (slot, event))
                if prior != slot:
                    self.conflict("chat.reference", first, event)
                call.call_id = call.call_id or (value, event)
        if not function_call:
            return
        function = data.get("function", {})
        if not isinstance(function, dict):
            call.arguments_known = False
            self.gap("unknown_function_shape")
            return
        if function.keys() - {"name", "arguments"}:
            call.arguments_known = False
            self.gap("unknown_function_shape")
        if "name" in function:
            value = function["name"]
            if not identifier(value):
                self.gap("unknown_function_name")
            elif call.name and call.name[0] != value:
                self.conflict("chat.reference", call.name[1], event)
            else:
                call.name = call.name or (value, event)
        if "arguments" in function:
            if not isinstance(function["arguments"], str):
                call.arguments_known = False
                self.gap("unknown_arguments")
            else:
                call.fragments.append((function["arguments"], event))

    def choice(self, row, event):
        if not isinstance(row, dict) or not index(row.get("index")):
            self.gap("missing_choice_index")
            return
        slot = row["index"]
        new = slot not in self.choices
        choice = self.choices.setdefault(slot, Choice(event))
        if choice.finish:
            self.conflict("chat.finish", choice.finish, event)
            return
        if row.keys() - {"index", "delta", "finish_reason", "logprobs"}:
            choice.outputs_known = choice.calls_known = False
            self.gap("unknown_choice_shape")
        delta = row.get("delta")
        if not isinstance(delta, dict):
            choice.outputs_known = choice.calls_known = False
            self.gap("missing_choice_delta")
            delta = {}  # The finish reason belongs to the choice itself.
        if delta.keys() - {"role", "content", "refusal", "tool_calls"}:
            choice.outputs_known = choice.calls_known = False
            self.gap("unknown_delta")
        if any(delta.get(k) is not None and not isinstance(delta[k], str) for k in ("content", "refusal")):
            choice.outputs_known = False
            self.gap("invalid_text")
        if "role" in delta and delta["role"] != "assistant":
            self.gap("unsupported_role")
        if new:
            if delta.get("role") != "assistant":
                choice.outputs_known = choice.calls_known = False
                self.gap("unobserved_choice_start")
            elif event.number == 1:
                self.opening = True
        for key in ("content", "refusal"):
            if isinstance(delta.get(key), str) and delta[key]:
                choice.outputs.setdefault(key, event)
        tools = delta.get("tool_calls")
        if tools is not None:
            if not isinstance(tools, list):
                choice.calls_known = False
                self.gap("unknown_tool_shape")
            else:
                for tool in tools:
                    self.tool(choice, tool, event)
        if "finish_reason" not in row:
            self.gap("missing_finish_field")
        reason = row.get("finish_reason")
        if reason is not None:
            if reason not in ("stop", "length", "tool_calls", "content_filter", "function_call"):
                self.gap("unknown_finish")
                return
            choice.finish, choice.reason = event, reason
            if reason in ("length", "content_filter", "function_call"):
                self.gap("limited_completion")
            if (reason == "tool_calls") != bool(choice.calls):
                self.gap("uncertain_tool_completion")

    def consume(self, event):
        data = event.value
        kind = data.get("type")
        if isinstance(kind, str) and kind.startswith("response."):
            raise Unsupported("Responses events require responses-sse/1.")
        if event.event_type not in ("", "message"):
            self.gap("named_chat_event")
        if self.done:
            self.conflict("chat.boundary", self.done, event)
            return
        if event.sentinel:
            self.done = event
            return
        if self.usage:
            self.conflict("chat.boundary", self.usage, event)
            return
        if data.get("object") != "chat.completion.chunk":
            self.gap("unknown_chat_chunk")
            return
        if data.keys() - {"id", "object", "model", "created", "choices", "service_tier",
                          "system_fingerprint", "obfuscation", "usage"}:
            self.gap("unknown_extension")
        if not identifier(data.get("id")):
            self.gap("missing_completion_id")
            self.identity_lost = True
        elif self.source is None:
            self.source = data["id"]
        elif self.source != data["id"]:
            self.gap("uncertain_completion_identity")
            self.identity_lost = True
        if self.identity_lost:
            return
        if not identifier(data.get("model")) or not index(data.get("created")):
            self.gap("missing_chunk_metadata")
        rows = data.get("choices")
        if not isinstance(rows, list):
            self.gap("missing_choices")
        elif not rows:
            usage = data.get("usage")
            if isinstance(usage, dict):
                if not all(index(usage.get(key)) for key in ("completion_tokens", "prompt_tokens", "total_tokens")):
                    self.gap("incomplete_usage")
                self.usage = event
            else:
                self.gap("empty_choices_without_usage")
        else:
            if data.get("usage") is not None:
                self.gap("unexpected_usage")
            seen = set()
            for row in rows:
                if isinstance(row, dict) and index(row.get("index")):
                    if row["index"] in seen:
                        self.gap("ambiguous_choice")
                    seen.add(row["index"])
                self.choice(row, event)

    def result(self, recording, point):
        if not self.choices:
            self.gap("no_choices")
        if sorted(self.choices) != list(range(len(self.choices))):
            self.gap("noncontiguous_choices")
        if not self.done:
            self.gap("missing_end_marker")
        if recording.tail:
            self.gap("undispatched_tail")
        for choice in self.choices.values():
            if sorted(choice.calls) != list(range(len(choice.calls))):
                self.gap("noncontiguous_tool_indexes")
            if not choice.finish:
                self.gap("unfinished_choice")
            for call in choice.calls.values():
                if not call.call_id or not call.name or not call.fragments:
                    self.gap("incomplete_tool_call")
        skipped = set(RULES) if self.gaps else set()
        if self.finding:
            skipped.discard(self.finding["rule"])
        report = {
            "schema": "oat.report/1", "operation": "inspect", "analyzer": VERSION,
            "profile": PROFILE, "ruleset": RULESET, "events": len(recording.events),
            "bytes": recording.size, "tail": recording.tail, "finding": self.finding,
            "additional_conflicts": self.extra, "gaps": self.gaps, "unevaluated": sorted(skipped),
            "capture": {"point": point, "start": "observed" if self.opening else "unknown",
                        "end": "observed" if self.done and not recording.tail and not self.identity_lost
                        and self.done.number == len(recording.events) else "unknown"},
            "outcome": "fail" if self.finding else "inconclusive" if self.gaps else "pass",
        }
        return Analysis(recording, report, [])


def analyze_chat(recording: Recording, point):
    analyzer = Chat()
    deadline = time.monotonic() + SECONDS
    for event in recording.events:
        if time.monotonic() > deadline:
            raise InputError("Analysis deadline exceeded.")
        analyzer.consume(event)
    return analyzer.result(recording, point), analyzer
