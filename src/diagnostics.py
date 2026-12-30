"""Deterministic checks for one or more recorded HTTP Responses streams.

Item data is private. Only fixed strings, positions and counts may enter a report.
"""

from dataclasses import dataclass, field
from importlib.metadata import version
import time

from .recording import Event, InputError, Recording, SECONDS, Unsupported

VERSION = version("openai-api-tester")
PROFILE = "responses-sse/1"
RULESET = "responses/1"
POINTS = ("unknown", "client-input", "server-output", "gateway-input", "gateway-output")
TERMINALS = {"response.completed", "response.failed", "response.incomplete"}
AUXILIARY = {
    "response.content_part.added", "response.content_part.done",
    "response.output_text.delta", "response.output_text.done",
    "response.output_text.annotation.added", "response.refusal.delta", "response.refusal.done",
    "response.reasoning_text.delta", "response.reasoning_text.done",
    "response.reasoning_summary_part.added", "response.reasoning_summary_part.done",
    "response.reasoning_summary_text.delta", "response.reasoning_summary_text.done",
}


@dataclass(frozen=True)
class Rule:
    expected: str
    observed: str
    impact: str
    next_check: str
    limit: str


RULES = {
    "index.collision": Rule(
        "An output index belongs to one item within a response.",
        "Two different items opened at the same index.",
        "A client may overwrite one item or stop reading.",
        "Compare item openings on both sides of the converter.",
        "Needs two different item IDs in the same response. Does not identify the responsible component.",
    ),
    "item.reference": Rule(
        "An item keeps its identity and index. Its events use channels compatible with its type.",
        "An event changes the item identity or index, or uses an incompatible channel.",
        "A client may attach data to the wrong item or discard it.",
        "Compare the item ID, index, type, call identity and event channel.",
        "Only known fields can contradict one another. A missing reference leaves a gap.",
    ),
    "item.lifecycle": Rule(
        "An item opens once, receives fragments, then closes once.",
        "An item or its arguments reopened, closed twice or changed after closing.",
        "A client may discard part of the call.",
        "Check for a duplicated event or an incorrect completion boundary.",
        "A repeated event does not establish a repeated tool execution.",
    ),
    "arguments.value": Rule(
        "Concatenated argument fragments match the completed argument string.",
        "The reported argument string differs from the fragments or a prior completion.",
        "The streamed and final calls can disagree.",
        "Inspect each fragment in arrival order for the same item.",
        "Compares exact strings. A missing fragment can make reconstruction uncertain.",
    ),
    "output.final": Rule(
        "Completed output preserves item indexes, identities and function calls.",
        "The final output differs from an observed item.",
        "A client may receive a missing or altered result.",
        "Compare each completed item with the corresponding final output slot.",
        "Checks observed items in a completed response. Does not establish what a client returned.",
    ),
}
EXIT = {"pass": 0, "fail": 1, "error": 2, "inconclusive": 3, "unsupported": 4}


def identifier(value):
    return isinstance(value, str) and bool(value)


def index(value):
    return type(value) is int and value >= 0


@dataclass
class Item:
    opening: Event
    name: str
    kind: str | None
    call_id: str | None
    function: str | None
    fragments: list[str] = field(default_factory=list)
    first_delta: Event | None = None
    confirmed_deltas: list[Event] = field(default_factory=list)
    arguments_done: Event | None = None
    closed: Event | None = None
    arguments: str | None = None
    argument_source: Event | None = None
    fragments_known: bool = True
    fragments_known_at_done: bool = False
    fragments_known_at_close: bool = False
    identity: dict[str, tuple[str, Event]] = field(default_factory=dict)
    outputs: dict[int, tuple[str, Event]] = field(default_factory=dict)
    outputs_known: bool = True
    pending_channels: dict[tuple[str, ...], Event] = field(default_factory=dict)


@dataclass
class Response:
    first: Event
    name: str
    items: dict[int, Item] = field(default_factory=dict)
    by_name: dict[str, int] = field(default_factory=dict)
    observed_names: set[str] = field(default_factory=set)
    last: Event | None = None
    progress: list[Event] = field(default_factory=list)
    last_sequence: int | None = None
    fragment_gap: bool = False
    uncertain_since: int | None = None
    unnumbered_since: int | None = None
    early_slots: set[int] = field(default_factory=set)
    early_names: set[str] = field(default_factory=set)

    def missing_delta(self, slot, name):
        """Mark partial evidence both before and after the matching opening."""
        if index(slot):
            self.early_slots.add(slot)
            if slot in self.items:
                self.items[slot].fragments_known = False
        if identifier(name):
            self.early_names.add(name)
            if name in self.by_name:
                self.items[self.by_name[name]].fragments_known = False
        if not index(slot) and not identifier(name):
            self.fragment_gap = True


@dataclass
class Analysis:
    recording: Recording
    report: dict
    responses: list[Response]
    active_attempts: dict[int, int] = field(default_factory=dict)


class Analyzer:
    def __init__(self):
        self.responses = []
        self.current = None
        self.finding = None
        self.gaps = []
        self.skipped = set()
        self.additional = 0

    def gap(self, reason, *rules):
        if reason not in self.gaps:
            self.gaps.append(reason)
        self.skipped.update(rules or RULES)

    def conflict(self, key, earlier, event):
        if self.finding is not None:
            self.additional += 1
            # A late type can expose a conflict before one already reported.
            if event.number >= self.finding["at"]["event"]:
                return
        rule = RULES[key]
        self.finding = {
            "rule": key, "category": "profile", "severity": "error",
            "confidence": "observed", "previous": earlier.position(), "at": event.position(),
            "expected": rule.expected, "observed": rule.observed,
            "impact": rule.impact, "next_check": rule.next_check,
        }

    def track_sequence(self, event):
        current = self.current
        number = event.value.get("sequence_number")
        previous = current.last_sequence
        if index(number) and previous is not None and number <= previous:
            item = event.value.get("item")
            name = item.get("id") if isinstance(item, dict) else event.value.get("item_id")
            response = event.value.get("response")
            known_response = (event.value.get("type") in (*TERMINALS, "response.in_progress", "response.queued")
                              and isinstance(response, dict) and response.get("id") == current.name)
            known_item = identifier(name) and name in current.observed_names
            if number < previous or not (known_item or known_response):
                # A restarted sequence can indicate a lost response boundary.
                # A repeated observation of a known item remains checkable.
                self.gap("unknown_boundary")
                self.current = None
                return
        absent = "sequence_number" not in event.value
        if not (absent and previous is None) and (
            not index(number) or (previous is None and event is not current.first)
            or (previous is not None and number != previous + 1)
        ):
            current.fragment_gap = True
            self.gap("sequence_gap")
            if not index(number):
                if previous is not None:
                    current.unnumbered_since = event.number
            elif previous is None or number > previous + 1:
                current.uncertain_since = event.number
        if index(number):
            if previous is not None and number == previous + 1:
                current.unnumbered_since = None
            current.last_sequence = number

    def consume(self, event):
        data = event.value
        kind = data.get("type")
        if event.sentinel:
            if event.event_type not in ("", "message", "done"):
                self.gap("named_end_marker")
            if self.current:
                self.gap("no_terminal", "item.lifecycle", "arguments.value", "output.final")
                self.current = None
            elif not self.responses:
                self.gap("unknown_boundary")
            return
        if self.current and kind != "response.created":
            self.track_sequence(event)
        if not identifier(kind):
            if self.current:
                self.current.fragment_gap = True
            self.gap("missing_event_type")
            return
        response = data.get("response")
        if kind == "response.created":
            if self.current is not None:
                self.gap("interrupted_attempt")
            self.current = None
            if not isinstance(response, dict) or not identifier(response.get("id")):
                self.gap("unknown_response")
                return
            self.current = Response(event, response["id"])
            self.responses.append(self.current)
            self.track_sequence(event)
            return
        if self.current is None:
            self.gap("unknown_boundary")
            return
        current = self.current
        if kind in TERMINALS or kind in ("response.in_progress", "response.queued"):
            if not isinstance(response, dict) or response.get("id") != current.name:
                self.gap("uncertain_response_identity")
                self.current = None
                return
            current.uncertain_since = None
            current.unnumbered_since = None
            if kind not in TERMINALS:
                current.progress.append(event)
            else:
                current.last = event
                self.current = None
                if kind != "response.completed":
                    self.gap(kind.split(".")[1], "output.final")
                    if any(not item.closed for item in current.items.values()):
                        self.skipped.add("item.lifecycle")
                    if any(item.kind == "function_call" and not item.arguments_done
                           for item in current.items.values()):
                        self.skipped.add("arguments.value")
                elif response.get("status") != "completed":
                    self.gap("uncertain_completion", "output.final")
                else:
                    self.final(current, event, response.get("output"))
            return
        if kind not in AUXILIARY and kind not in {
            "response.output_item.added", "response.output_item.done",
            "response.function_call_arguments.delta", "response.function_call_arguments.done",
        }:
            current.fragment_gap = True
            self.gap("unknown_event")
            return
        slot = data.get("output_index")
        obj = data.get("item")
        if kind in ("response.output_item.added", "response.output_item.done"):
            if not isinstance(obj, dict):
                self.gap("missing_item")
                return
            name = obj.get("id")
        else:
            name = data.get("item_id")
        if not index(slot) or not identifier(name):
            if kind == "response.function_call_arguments.delta":
                current.missing_delta(slot, name)
            self.gap("missing_item_reference")
            return
        item = current.items.get(slot)
        boundary = max(current.uncertain_since or 0, current.unnumbered_since or 0)
        if (item and item.name != name and item.opening.number < boundary
                and name not in current.observed_names):
            # The unobserved interval could contain the end of one response
            # and the start of another. Do not join unfamiliar items across it.
            self.gap("unknown_boundary")
            self.current = None
            return
        if kind == "response.output_item.added":
            # A conflicting opening was observed even if it cannot own the slot.
            current.observed_names.add(name)
            if item:
                key = "item.lifecycle" if name == item.name else "index.collision"
                self.conflict(key, item.opening, event)
            elif name in current.by_name:
                prior = current.items[current.by_name[name]]
                self.conflict("item.reference", prior.opening, event)
            else:
                # The ID and slot are already evidence, even without a type.
                item_type = obj.get("type") if identifier(obj.get("type")) else None
                current.by_name[name] = slot
                call = obj if item_type == "function_call" else {}
                item = Item(event, name, item_type, call.get("call_id"), call.get("name"))
                current.items[slot] = item
                item.fragments_known = not (
                    name in current.early_names or slot in current.early_slots
                )
                if item.kind not in ("function_call", "message", "reasoning"):
                    self.gap("missing_item_type" if item.kind is None else "unknown_item_kind")
                    # A later argument delta names its own channel, but a
                    # known prefix still needs an explicitly empty start.
                    item.fragments_known &= obj.get("arguments") == ""
                    fields = ("id",) if item.kind is None else ("id", "type")
                    self.check_identity(item, obj, event, fields=fields)
                    return
                self.check_identity(item, obj, event)
                if item.kind == "message" and obj.get("content") is not None:
                    self.message_parts(item, obj, event)
                if item.kind == "function_call":
                    if obj.get("arguments") not in (None, ""):
                        item.fragments_known = False
                        self.gap("initial_arguments", "arguments.value")
            return
        if item is None:
            if name in current.by_name:
                self.conflict("item.reference", current.items[current.by_name[name]].opening, event)
            else:
                if kind == "response.function_call_arguments.delta":
                    current.missing_delta(slot, name)
                self.gap("missing_opening")
        elif item.name != name:
            self.conflict("item.reference", item.opening, event)
        elif item.closed:
            self.conflict("item.lifecycle", item.closed, event)
        elif kind == "response.output_item.done":
            # Later gaps cannot explain a mismatch already present at close.
            item.fragments_known_at_close = item.fragments_known and not current.fragment_gap
            self.learn_type(item, obj, event, "item.reference")
            self.check_identity(item, obj, event)
            if item.kind == "message":
                self.message_parts(item, obj, event)
            if item.kind == "function_call":
                if not item.arguments_done or not item.first_delta:
                    self.gap("incomplete_arguments", "arguments.value")
                self.check_arguments(item, event, obj.get("arguments"), known=item.fragments_known_at_close)
            item.closed = event
        elif kind in AUXILIARY:
            self.check_channel(item, event)
        else:
            if item.kind is None:
                item.pending_channels.setdefault(("function_call",), event)
            if item.kind in ("message", "reasoning"):
                self.conflict("item.reference", item.opening, event)
            elif item.arguments_done:
                self.conflict("item.lifecycle", item.arguments_done, event)
            elif kind.endswith(".delta"):
                if not isinstance(data.get("delta"), str):
                    item.fragments_known = False
                    self.gap("missing_fragment", "arguments.value")
                else:
                    item.first_delta = item.first_delta or event
                    if item.fragments_known and not current.fragment_gap:
                        item.confirmed_deltas.append(event)
                    item.fragments.append(data["delta"])
            else:
                if "name" in data:
                    self.check_identity(item, data, event, fields=("name",))
                item.fragments_known_at_done = item.fragments_known and not current.fragment_gap
                self.check_arguments(item, event, data.get("arguments"), known=item.fragments_known_at_done)
                item.arguments_done = event

    def learn_type(self, item, value, event, rule):
        """A matching close or final item can give meaning to earlier fields."""
        kind = value.get("type")
        if item.kind is not None or not identifier(kind) or value.get("id") != item.name:
            return
        item.kind = kind
        opening = item.opening.value["item"]
        if kind == "function_call":
            # Keep the actual sources in chronological order. Do not treat
            # fields learned later as a complete, typed opening.
            for key in ("call_id", "name"):
                if identifier(opening.get(key)):
                    prior = item.identity.get(key)
                    if prior and prior[0] != opening[key]:
                        self.conflict("item.reference", item.opening, prior[1])
                    item.identity[key] = (opening[key], item.opening)
            if item.closed:
                # The close was itself untyped. It can supply a declaration
                # even if no argument completion was recorded.
                closed = item.closed.value["item"]
                self.check_identity(item, closed, item.closed, fields=("call_id", "name"))
                self.check_arguments(item, item.closed, closed.get("arguments"), known=item.fragments_known_at_close)
        self.check_prior_channels(item, kind, event, rule)

    def check_prior_channels(self, item, kind, event, rule):
        # Insertion order preserves the first use of each known channel.
        # A future item kind has no established set of allowed channels.
        if kind in ("message", "reasoning", "function_call"):
            for allowed, earlier in item.pending_channels.items():
                if kind not in allowed:
                    self.conflict(rule, earlier, event)
                    break

    def check_channel(self, item, event):
        data = event.value
        channel = data["type"].split(".")[1]
        if channel == "content_part":
            part = data.get("part")
            channel = part.get("type") if isinstance(part, dict) else None
        message = channel in ("output_text", "refusal")
        reasoning = channel in ("reasoning_text", "reasoning_summary_part", "reasoning_summary_text")
        # A part with unknown content still cannot belong to a function call.
        allowed = ("message", "reasoning")
        if message:
            allowed = ("message",)
        elif reasoning:
            allowed = ("reasoning",)
        if item.kind is None:
            item.pending_channels.setdefault(allowed, event)
            return
        if item.kind in ("message", "reasoning", "function_call") and item.kind not in allowed:
            self.conflict("item.reference", item.opening, event)
        elif item.kind == "message":
            self.message_part(item, data.get("content_index"), channel, event)
        elif item.kind == "reasoning" and not reasoning:
            self.gap("unknown_message_part", "output.final")

    def message_part(self, item, slot, kind, event):
        if not index(slot) or kind not in ("output_text", "refusal"):
            item.outputs_known = False
            self.gap("unknown_message_part", "output.final")
        elif item.closed and slot not in item.outputs:
            item.outputs_known = False
            self.gap("uncertain_message_part", "output.final")
        elif item.outputs.setdefault(slot, (kind, event))[0] != kind:
            item.outputs_known = False
            self.gap("uncertain_message_part", "output.final")

    def message_parts(self, item, obj, event):
        parts = obj.get("content")
        if not isinstance(parts, list):
            item.outputs_known = False
            self.gap("missing_message_content", "output.final")
            return
        if any(slot >= len(parts) for slot in item.outputs):
            item.outputs_known = False
            self.gap("uncertain_message_part", "output.final")
        for slot, part in enumerate(parts):
            kind = part.get("type") if isinstance(part, dict) else None
            self.message_part(item, slot, kind, event)

    def check_identity(self, item, value, event, rule="item.reference", fields=None):
        """Keep the first evidence for each field. Absence alone is not a change."""
        if fields is None:
            fields = ("id", "type")
            if item.kind == "function_call":
                fields += ("call_id", "name")
        for key in fields:
            field_value = value.get(key)
            if not identifier(field_value):
                self.gap("missing_identity", rule)
            elif key not in item.identity:
                item.identity[key] = (field_value, event)
            elif item.identity[key][0] != field_value:
                self.conflict(rule, item.identity[key][1], event)
                return

    def check_arguments(self, item, event, value, *, known):
        if not isinstance(value, str):
            self.gap("missing_arguments", "arguments.value")
            return
        if item.arguments is not None and value != item.arguments:
            self.conflict("arguments.value", item.arguments_done or item.opening, event)
        elif known and item.first_delta and "".join(item.fragments) != value:
            self.conflict("arguments.value", item.first_delta, event)
        item.arguments = value
        item.argument_source = event

    def final(self, current, event, output):
        if not isinstance(output, list):
            self.gap("missing_output", "output.final")
            return
        if len(current.observed_names) < len(output):
            self.gap("missing_opening")
        for slot, item in current.items.items():
            if not item.closed:
                self.gap("missing_item_completion", "item.lifecycle")
                if item.kind == "function_call" and not item.arguments_done:
                    self.skipped.add("arguments.value")
            if slot >= len(output):
                self.conflict("output.final", item.closed or item.opening, event)
                continue
            if not isinstance(output[slot], dict):
                self.gap("missing_final_item", "output.final")
                continue
            self.learn_type(item, output[slot], event, "output.final")
            self.check_identity(item, output[slot], event, "output.final")
            if item.kind == "message":
                self.message_parts(item, output[slot], event)
            if item.kind == "function_call":
                final_value = output[slot].get("arguments")
                if item.arguments is None or not isinstance(final_value, str):
                    self.gap("unknown_final_arguments", "output.final")
                elif item.arguments != final_value:
                    self.conflict("output.final", item.argument_source, event)

    def finish(self, recording, point):
        if not recording.events:
            self.gap("no_events")
        if recording.tail:
            self.gap("undispatched_tail", "output.final")
        if self.current or not self.responses or not self.responses[-1].last:
            self.gap("no_terminal", "item.lifecycle", "arguments.value", "output.final")
        start = bool(self.responses and self.responses[0].first.number == 1)
        last = self.responses[-1].last if self.responses else None
        end = bool(last and not recording.tail and all(
            e.sentinel for e in recording.events[last.number:]
        ))
        if self.finding:
            self.skipped.discard(self.finding["rule"])
        report = {
            "schema": "oat.report/1", "analyzer": VERSION, "profile": PROFILE,
            "ruleset": RULESET, "operation": "inspect",
            "outcome": "fail" if self.finding else "inconclusive" if self.gaps else "pass",
            "capture": {"point": point, "start": "observed" if start else "unknown",
                        "end": "observed" if end else "unknown"},
            "bytes": recording.size, "events": len(recording.events), "tail": recording.tail,
            "finding": self.finding, "additional_conflicts": self.additional,
            "gaps": self.gaps, "unevaluated": sorted(self.skipped),
        }
        return Analysis(recording, report, self.responses)


def analyze(recording: Recording, point="unknown", profile=PROFILE) -> Analysis:
    if point not in POINTS or profile != PROFILE:
        raise Unsupported("Unknown profile or capture point.")
    analyzer = Analyzer()
    active_attempts = {}
    deadline = time.monotonic() + SECONDS
    for event in recording.events:
        if time.monotonic() > deadline:
            raise InputError("Analysis deadline exceeded.")
        if event.value.get("object") == "chat.completion.chunk":
            raise Unsupported("For Chat chunks, use inspect or compare with --profile chat-sse/1.")
        analyzer.consume(event)
        # Only link fragments while the analyzer can still identify a response.
        if analyzer.current is not None:
            active_attempts[event.number] = len(analyzer.responses)
    analysis = analyzer.finish(recording, point)
    analysis.active_attempts = active_attempts
    return analysis
