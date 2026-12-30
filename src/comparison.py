"""Compare only observations that have a unique correspondence."""

from dataclasses import dataclass

from . import chat, diagnostics
from .diagnostics import VERSION, Analysis
from .observations import compare_clients, read_observation
from .recording import Unsupported, parse

SCHEMA = "oat.comparison/1"


@dataclass
class Exchange:
    raw: bytes
    analysis: Analysis
    state: chat.Chat | None = None

    @property
    def report(self):
        return self.analysis.report


def inspect(raw, profile, point):
    if point not in diagnostics.POINTS:
        raise Unsupported("Unknown capture point.")
    recording = parse([raw])
    if profile == chat.PROFILE:
        analysis, state = chat.analyze_chat(recording, point)
        return Exchange(raw, analysis, state)
    return Exchange(raw, diagnostics.analyze(recording, point, profile))


def shape(value):
    """Compare field names, types and array lengths, never echo their values."""
    if isinstance(value, list):
        return tuple(shape(v) for v in value)
    if isinstance(value, dict):
        return {key: shape(v) for key, v in value.items()}
    if type(value) in (int, float):
        return "number"
    return type(value).__name__


def summary(exchange):
    return {key: exchange.report[key] for key in
            ("profile", "ruleset", "capture", "outcome", "events", "gaps")}


def difference(kind, left, right):
    return {"kind": kind, "left": left.position(), "right": right.position()}


def linked_calls(left, right):
    """Compare equivalence classes of IDs using the routes that both inputs expose."""
    forward, reverse = {}, {}

    def arrival(slot):
        a, b = left[slot][1].number, right[slot][1].number
        return max(a, b), min(a, b), slot

    for slot in sorted(left.keys() & right.keys(), key=arrival):
        a, le = left[slot]
        b, re = right[slot]
        for table, key, value in ((forward, a, b), (reverse, b, a)):
            other, earlier = table.setdefault(key, (value, slot))
            if other != value:
                old_left, new_left = sorted([left[earlier][1], le], key=lambda e: e.number)
                old_right, new_right = sorted([right[earlier][1], re], key=lambda e: e.number)
                result = difference("call_linkage", new_left, new_right)
                result["earlier"] = {"left": old_left.position(), "right": old_right.position()}
                yield result
                break


def response_ids(responses):
    return {(r, i): (item.call_id, item.opening) for r, response in enumerate(responses)
            for i, item in response.items.items()
            if item.kind == "function_call" and diagnostics.identifier(item.call_id)}


def choice_ids(state):
    return {(i, j): call.call_id for i, choice in state.choices.items()
            for j, call in choice.calls.items() if call.call_id}


def message_changes(left, right):
    # A missing part is meaningful only with full coverage. A later gap
    # cannot undo a directly observed change on an earlier shared part.
    slots = left.outputs.keys() & right.outputs.keys()
    if left.outputs_known and right.outputs_known:
        slots = left.outputs.keys() | right.outputs.keys()
    for i in sorted(slots):
        first, le = left.outputs.get(i, (None, left.closed))
        second, re = right.outputs.get(i, (None, right.closed))
        if first != second and le and re:
            yield difference("output_kind", le, re)


def response_changes(left, right):
    """Align item openings by response and slot, then compare their linked calls."""
    a, b = left.analysis.responses, right.analysis.responses
    yield from linked_calls(response_ids(a), response_ids(b))
    for lresp, rresp in zip(a, b):
        for slot in sorted(set(lresp.items) | set(rresp.items)):
            litem, ritem = lresp.items.get(slot), rresp.items.get(slot)
            if not litem or not ritem:
                yield difference("item_count", litem.opening if litem else lresp.last,
                                 ritem.opening if ritem else rresp.last)
            elif litem.kind != ritem.kind:
                yield difference("item_kind", litem.opening, ritem.opening)
            elif litem.kind == "message":
                yield from message_changes(litem, ritem)
            elif litem.kind == "function_call":
                if litem.function != ritem.function:
                    yield difference("function_name", litem.opening, ritem.opening)
                if litem.arguments != ritem.arguments:
                    yield difference("arguments", litem.arguments_done, ritem.arguments_done)
    if len(a) != len(b):
        size = min(len(a), len(b))
        yield difference("response_count", a[size].first if len(a) > size else a[-1].last,
                         b[size].first if len(b) > size else b[-1].last)


def choice_changes(left, right):
    """Both choices have finished. Ignore the text itself and how it was chunked."""
    if left.reason != right.reason:
        yield difference("finish_reason", left.finish, right.finish)
    if left.outputs_known and right.outputs_known and left.outputs.keys() != right.outputs.keys():
        def first_only(a, b):
            return next((e for key, e in a.outputs.items() if key not in b.outputs), a.finish)
        yield difference("output_kind", first_only(left, right), first_only(right, left))
    if not left.calls_known or not right.calls_known:
        return
    for i in sorted(set(left.calls) | set(right.calls)):
        a, b = left.calls.get(i), right.calls.get(i)
        if not a or not b:
            yield difference("call_index", a.first if a else left.finish, b.first if b else right.finish)
            continue
        if a.name and b.name and a.name[0] != b.name[0]:
            yield difference("function_name", a.name[1], b.name[1])
        if (a.arguments_known and b.arguments_known and a.fragments and b.fragments
                and "".join(v for v, _ in a.fragments) != "".join(v for v, _ in b.fragments)):
            yield difference("arguments", a.fragments[-1][1], b.fragments[-1][1])


def chat_changes(left, right):
    a, b = left.state, right.state
    yield from linked_calls(choice_ids(a), choice_ids(b))
    for slot in sorted(set(a.choices) | set(b.choices)):
        lchoice, rchoice = a.choices.get(slot), b.choices.get(slot)
        if not lchoice or not rchoice:
            yield difference("choice_index", lchoice.first if lchoice else a.done,
                             rchoice.first if rchoice else b.done)
        else:
            yield from choice_changes(lchoice, rchoice)


def route(event):
    """Match the route of a conflicting event without comparing generated IDs."""
    data = event.value
    if event.sentinel:
        return ("end",)
    if data.get("object") == "chat.completion.chunk":
        choices = data.get("choices")
        if not isinstance(choices, list):
            return None
        routes = []
        for choice in choices:
            if not isinstance(choice, dict) or not diagnostics.index(choice.get("index")):
                return None
            delta = choice.get("delta")
            if not isinstance(delta, dict):
                return None
            tools = delta.get("tool_calls") or []
            if not isinstance(tools, list) or not all(
                isinstance(t, dict) and diagnostics.index(t.get("index")) for t in tools
            ):
                return None
            routes.append((choice["index"], [t["index"] for t in tools], choice.get("finish_reason")))
        return ("chat", routes)
    kind = data.get("type")
    if not diagnostics.identifier(kind):
        return None
    item = data.get("item")
    slot = data.get("output_index")
    return (kind, slot, item.get("type") if isinstance(item, dict) else None)


def prefix_changes(left, right, at):
    """Use only evidence established before either side reached the conflict."""
    if left.state:
        yield from linked_calls(choice_ids(left.state), choice_ids(right.state))
        for slot, a in left.state.choices.items():
            b = right.state.choices.get(slot)
            if not b:
                continue
            if a.finish and b.finish and max(a.finish.number, b.finish.number) < at:
                yield from choice_changes(a, b)
            else:
                for i, call in a.calls.items():
                    other = b.calls.get(i)
                    if call.name and other and other.name and call.name[0] != other.name[0]:
                        yield difference("function_name", call.name[1], other.name[1])
        return
    yield from linked_calls(response_ids(left.analysis.responses), response_ids(right.analysis.responses))
    for a, b in zip(left.analysis.responses, right.analysis.responses):
        for slot, item in a.items.items():
            other = b.items.get(slot)
            if not other or item.kind != other.kind:
                continue
            if item.kind == "message":
                yield from message_changes(item, other)
            elif item.kind == "function_call":
                if (diagnostics.identifier(item.function) and diagnostics.identifier(other.function)
                        and item.function != other.function):
                    yield difference("function_name", item.opening, other.opening)
                if item.arguments_done and other.arguments_done:
                    le, re = item.arguments_done, other.arguments_done
                    x, y = le.value.get("arguments"), re.value.get("arguments")
                    if isinstance(x, str) and isinstance(y, str) and x != y:
                        yield difference("arguments", le, re)


def matching_suffix(good, bad, number):
    """Distinguish a single changed route from fragments arriving in a different order."""
    a, b = good.analysis.recording.events, bad.analysis.recording.events
    if len(a) != len(b):
        return False
    for le, re in zip(a[number:], b[number:], strict=True):
        expected = route(le)
        if expected is None or expected != route(re):
            return False
    return True


def moved_reference(good, bad, number):
    """A moved reference still names the item previously opened at the expected index."""
    le, re = (x.analysis.recording.events[number - 1] for x in (good, bad))
    a, b = route(le), route(re)
    if a[0] != b[0] or a[2] != b[2] or a[1] == b[1] or not diagnostics.index(b[1]):
        return False
    attempt = bad.analysis.active_attempts.get(number)
    if not attempt or a[0] == "response.output_item.added":
        return False
    item = bad.analysis.responses[attempt - 1].items.get(a[1])
    ref = re.value["item"].get("id") if a[0] == "response.output_item.done" else re.value.get("item_id")
    return (item is not None and item.opening.number < number and ref == item.name
            and matching_suffix(good, bad, number))


def changed_chat_route(good, bad, number, change):
    """Allow a known finish, a new tool index or one uniquely routed continuation."""
    a = route(good.analysis.recording.events[number - 1])
    b = route(bad.analysis.recording.events[number - 1])
    if not a or not b or a[0] != "chat" or b[0] != "chat" or len(a[1]) != len(b[1]):
        return False
    differences = 0
    for row, ((slot, indexes, end), (other, targets, finish)) in enumerate(zip(a[1], b[1], strict=True)):
        if slot != other or len(indexes) != len(targets):
            return False
        if end != finish:
            if change != "finish_reason":
                return False
            differences += 1
        for offset, (index, target) in enumerate(zip(indexes, targets, strict=True)):
            if index != target:
                if change != "chat.reference":
                    return False
                call = good.state.choices[slot].calls[index]
                if not call.call_id or differences:
                    return False
                if call.first.number != number or call.call_id[1].number != number:
                    choice = bad.state.choices.get(slot)
                    data = bad.analysis.recording.events[number - 1].value["choices"][row]
                    value = data["delta"]["tool_calls"][offset].get("id")
                    if not choice or not diagnostics.identifier(value):
                        return False
                    previous = choice.identifiers.get(value)
                    if not previous or previous[0] != index or previous[1].number >= number:
                        return False
                    if not matching_suffix(good, bad, number):
                        return False
                differences += 1
    return differences == 1


def position_change(good, bad, reverse=False):
    """Check that the two recordings follow the same routes up to the first change."""
    at = bad.report["finding"]["at"]["event"]
    rule = bad.report["finding"]["rule"]
    left, right = (bad, good) if reverse else (good, bad)
    lhs, rhs = left.analysis.recording.events, right.analysis.recording.events
    earlier = min((entry for entry in prefix_changes(left, right, at)
                   if order(entry)[0] < at or (entry["kind"] == "call_linkage" and order(entry)[0] == at)),
                  key=order, default=None)
    stop = order(earlier)[0] if earlier else at
    if min(len(lhs), len(rhs)) < stop:
        return None
    for i, (le, re) in enumerate(zip(lhs[:stop], rhs[:stop]), 1):
        a, b = route(le), route(re)
        if a is None or b is None:
            return None
        if a == b:
            continue
        if i != stop:
            return None
        # The second opening moved, or a known message channel changed.
        if (not earlier and rule == "index.collision" and a[0] == b[0] == "response.output_item.added"
                and a[2] == b[2]):
            continue
        if not earlier and rule == "item.reference" and moved_reference(good, bad, i):
            continue
        if good.state and changed_chat_route(good, bad, i, earlier["kind"] if earlier else rule):
            continue
        if (earlier and earlier["kind"] == "output_kind" and a[1:] == b[1:]
                and le.value.get("content_index") == re.value.get("content_index")):
            continue
        return None
    return earlier or difference(rule, lhs[at - 1], rhs[at - 1])


def order(change):
    a, b = change["left"]["event"], change["right"]["event"]
    return max(a, b), min(a, b), change["kind"]


def compare(left: Exchange, right: Exchange, *, requests=(None, None), clients=(None, None)):
    context = []
    lp, rp = left.report, right.report
    if lp["profile"] != rp["profile"]:
        context.append("different_profiles")
    if lp["capture"]["point"] != rp["capture"]["point"]:
        context.append("different_points")
    if "unknown" in (lp["capture"]["point"], rp["capture"]["point"]):
        context.append("unknown_point")
    complete = all(e["capture"][key] == "observed" for e in (lp, rp) for key in ("start", "end"))
    if not complete:
        context.append("partial_capture")
    if requests[0] is None or requests[1] is None:
        context.append("unknown_requests")
        if requests != (None, None):
            context.append("one_request_missing")
    elif shape(requests[0]) != shape(requests[1]):
        context.append("different_request_shapes")
    observations = compare_clients(read_observation(clients[0], left.raw), read_observation(clients[1], right.raw),
                                   left.raw == right.raw, complete)
    first = None
    wire = "inconclusive"
    if not {"different_request_shapes", "different_profiles", "one_request_missing"}.intersection(context):
        if (complete and left.raw == right.raw and lp["outcome"] == rp["outcome"] == "fail"
                and not lp["gaps"] and not rp["gaps"]):
            # Equality of recordings does not certify their individual validity.
            wire = "equal"
        elif lp["outcome"] == rp["outcome"] == "pass":
            differences = chat_changes if left.state else response_changes
            first = min(differences(left, right), key=order, default=None)
            wire = "different" if first else "equal"
        elif "fail" in (lp["outcome"], rp["outcome"]) and "pass" in (lp["outcome"], rp["outcome"]):
            first = position_change(left, right) if lp["outcome"] == "pass" else position_change(right, left, True)
            if first:
                wire = "different"
        if wire == "inconclusive":
            insufficient = left.raw == right.raw or "inconclusive" in (lp["outcome"], rp["outcome"])
            context.append("insufficient_evidence" if insufficient else "ambiguous_alignment")
    if "different" in (wire, observations["status"]):
        outcome = "fail"
    elif wire == "equal" and observations["status"] in ("unobserved", "equal"):
        outcome = "pass"
    else:
        outcome = "inconclusive"
    return {"schema": SCHEMA, "analyzer": VERSION, "operation": "compare", "outcome": outcome,
            "left": summary(left), "right": summary(right), "context": context, "wire": wire,
            "first_difference": first, "clients": observations, "attribution": "unknown"}


def describe(report):
    lines = ["compare"]
    for side in ("left", "right"):
        entry = report[side]
        capture = entry['capture']
        lines.append(f"{side} | {entry['profile']} · {entry['ruleset']} at {capture['point']} | "
                     f"start {capture['start']}, end {capture['end']} | {entry['events']} events | {entry['outcome']}")
        if entry["gaps"]:
            lines.append("Gaps · " + ", ".join(entry["gaps"]))
    if report["context"]:
        lines.append("Context: " + ", ".join(report["context"]))
    lines.append("Stream structure: " + report["wire"])
    first = report["first_difference"]
    if first:
        lines.append(f"{first['kind']} at events {first['left']['event']} and {first['right']['event']}")
        for side in ("left", "right"):
            position = first[side]
            lines.append(f"{side} bytes [{position['start']}, {position['end']})")
        if "earlier" in first:
            earlier = first["earlier"]
            lines.append(f"Earlier openings at events {earlier['left']['event']} and {earlier['right']['event']}")
    client = report["clients"]
    lines.append("Client observations: " + client["status"])
    for side in ("left", "right"):
        item = client[side]
        if item is not None:
            counts = ", ".join(f"{key}={value}" for key, value in sorted(item["observed"].items()))
            linked = "linked" if item["linked"] else "unlinked"
            lines.append(f"{side}: {item['method']} {item['version']} | {linked} | {item['outcome']}"
                         + (" | " + counts if counts else ""))
    for key in ("compared", "unobserved", "changed"):
        if client[key]:
            lines.append(key + ": " + ", ".join(client[key]))
    lines.append("Result: " + report["outcome"])
    lines.append("Cause unknown. A comparison cannot attribute a change to a component.")
    return "\n".join(lines)
