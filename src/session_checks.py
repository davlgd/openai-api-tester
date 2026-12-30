"""Independent expectations for an ordered sequence of attempts and result links."""

from .diagnostics import VERSION
from .session_data import EXPECT, PROFILE, RULESET, session
from .session_graph import Graph


def incompatible(graph, attempt, wanted):
    """Report concrete contradictions for one possible placement."""
    actual = graph.rows[attempt]
    if actual["turn"] != wanted["turn"] or actual["via"] != wanted["via"]:
        yield attempt, "unexpected_attempt", None
        return
    target = set(wanted["operations"])
    known, unknown = set(), set()
    for i in graph.deliveries[attempt]:
        operation = graph.operation.get(i)
        if not target or (operation is not None and operation not in target):
            yield i, "unexpected_operation", attempt
        if operation is None:
            unknown.add((graph.rows[i]["call_id"], graph.rows[i]["index"]))
        else:
            known.add(operation)
    end = graph.ends.get(attempt)
    if end:
        if graph.rows[end]["status"] != wanted["status"]:
            yield end, "unexpected_completion", attempt
        # A receipt and a result can both reference the same unseen call.
        if len(target - known) > len(unknown) + len(graph.unrecorded_calls[attempt]):
            yield end, "lost_operation", attempt


def check_subsequence(graph, attempts, expected):
    """Find the first event that rules out every ordered placement.

    Each candidate remains possible until a specific observed event excludes
    it. At a given event, taking the earliest compatible position always leaves
    the most space for the suffix. This avoids enumerating retry combinations.
    """
    alternatives = {}
    events = set(attempts)
    for attempt in attempts:
        row = [min(incompatible(graph, attempt, wanted), key=lambda x: x[0], default=None)
               for wanted in expected]
        alternatives[attempt] = row
        events.update(fact[0] for fact in row if fact)
        if sum(not fact or fact[0] > attempt for fact in row) > 1:
            graph.gap(attempt, "uncertain_attempt")

    def place(through, *, reverse=False):
        slots = range(len(expected))
        choices = reversed(slots) if reverse else iter(slots)
        placement = {}
        for attempt in reversed(attempts) if reverse else attempts:
            if attempt > through:
                continue
            for index in choices:
                rejected = alternatives[attempt][index]
                if not rejected or rejected[0] > through:
                    placement[attempt] = index
                    break
            else:
                return None
        return placement

    previous = {}
    for at in sorted(events):
        current = place(at)
        if current is not None:
            previous = current
            continue
        if at in alternatives:
            graph.fail(at, "unexpected_attempt")
            return
        # The previous prefix admitted a match. Its earliest and latest
        # placements bound the slots that can explain this specific event.
        attempt = graph.by_id[graph.rows[at]["attempt"]]
        latest = place(at - 1, reverse=True)
        slots = alternatives[attempt][previous[attempt]:latest[attempt] + 1]
        reasons = {fact[1] for fact in slots if fact and fact[0] == at}
        reason = reasons.pop() if len(reasons) == 1 else "no_compatible_attempt"
        graph.fail(at, reason, attempt)
        return


def check_attempts(graph, expected, sequence_gap):
    if not graph.complete:
        return
    prior = {}
    for pos, attempt in enumerate(graph.attempts):
        actual = graph.rows[attempt]
        turn = actual["turn"]
        if turn not in graph.turns:
            # The referenced turn is absent, but its recorded ID and route
            # still constrain the possible placements of this attempt.
            graph.gap(attempt, "uncertain_attempt")
        if actual["via"] in ("retry", "fallback"):
            observed = graph.by_id.get(actual["previous"])
            if turn in prior and observed and prior[turn] != observed:
                graph.fail(attempt, "unexpected_parent_attempt", observed)
        prior[turn] = attempt
        if not sequence_gap and pos < len(expected):
            for conflict in incompatible(graph, attempt, expected[pos]):
                graph.fail(*conflict)
    if sequence_gap:
        check_subsequence(graph, graph.attempts, expected)


def attempt_gaps(graph):
    """Separate turns with no attempts from references to earlier missing data."""
    boundary = 0
    empty_turns = set()
    for gap in graph.gaps:
        at = gap["event"]
        if gap["reason"] == "missing_attempt" and graph.rows[at]["kind"] == "turn":
            empty_turns.add(graph.rows[at]["id"])
        elif gap["reason"] in {"missing_turn", "missing_parent", "missing_input", "missing_continuation",
                               "missing_attempt", "missing_resume", "missing_retry", "missing_fallback"}:
            boundary = max(boundary, at)
    return boundary, empty_turns


def suffix_matches(graph, expected, boundary, empty_turns):
    """A missing predecessor cannot account for loss after its last reference."""
    remaining = [row for row in expected if row["turn"] not in empty_turns]
    if not boundary and len(remaining) > len(graph.attempts):
        return False
    # Even without an attempt, a recorded turn gives a lower bound for
    # the position of its first attempt and everything ordered after it.
    for pos, wanted in enumerate(expected):
        turn = wanted["turn"]
        if turn not in empty_turns or wanted["via"] != "initial":
            continue
        start = graph.turns[turn]
        if start >= boundary:
            required = sum(row["turn"] not in empty_turns for row in expected[pos + 1:])
            if required > sum(attempt > start for attempt in graph.attempts):
                return False
    for attempt, wanted in zip(reversed(graph.attempts), reversed(remaining)):
        if attempt < boundary:
            break
        if any(incompatible(graph, attempt, wanted)):
            return False
    return True


def verify(graph, expected):
    """Check observable contradictions even if some other evidence is missing."""
    attempts = graph.attempts
    count_mismatch = len(attempts) != len(expected["attempts"])
    # Even a complete file can point to an absent turn, attempt or result.
    # An additional attempt can hide a missing one in the total count.
    boundary, empty = attempt_gaps(graph)
    has_gap = bool(boundary or empty)
    shortage_with_gap = (has_gap and len(attempts) < len(expected["attempts"])
                         and suffix_matches(graph, expected["attempts"], boundary, empty))
    check_attempts(graph, expected["attempts"], has_gap)
    for transfer in expected["transfers"]:
        turn = graph.turns.get(transfer["to"])
        parent = graph.turns.get(transfer["from"])
        if not turn or not parent:
            graph.gap(turn or parent or 1, "unobserved_turn")
            continue
        if graph.rows[turn]["parent"] != transfer["from"]:
            if graph.complete and (graph.rows[turn]["parent"] in graph.turns
                                   or graph.rows[turn]["mode"] == "root"):
                graph.fail(turn, "unexpected_result_source", parent)
            else:
                graph.gap(turn, "uncertain_result_origin")
            continue
        if graph.other_origins.get(turn) and graph.complete:
            graph.fail(turn, "unexpected_result_source", graph.other_origins[turn][0])
            continue
        inputs = graph.inputs[turn]
        if inputs is None:
            continue
        # A replay can include older turns. Only the direct parent's results
        # count towards this transfer. An unresolved link may come from an
        # older turn too, unless the parent is the root.
        target = set(transfer["operations"])
        direct = [i for i in inputs if graph.result_origin(i) == transfer["from"]]
        unplaced = sum(graph.result_origin(i) is None for i in inputs)
        upper = len(direct) + unplaced
        lower = upper if graph.rows[parent]["mode"] == "root" else len(direct)
        known = [graph.results[i] for i in direct if graph.results.get(i)]
        mapped = set(known)
        mismatch = (not lower <= len(target) <= upper or len(known) != len(mapped)
                    or bool(mapped - target))
        if mismatch and graph.complete:
            missing_results = target - mapped
            prior = next((i for i, op in graph.results.items() if op in missing_results and i < turn
                          and graph.rows[graph.by_id[graph.rows[i]["attempt"]]]["turn"] == transfer["from"]),
                         parent)
            graph.fail(turn, "result_links", prior)
        elif mismatch or len(known) < upper or any(g["event"] == turn for g in graph.gaps):
            graph.gap(turn, "uncertain_transfer")
    for entries in graph.observed_executions.values():
        if len(entries) > expected["max_executions"]:
            first, second = sorted(entries.values())[:2]
            graph.fail(second, "repeated_execution", first)
    if count_mismatch:
        if graph.complete and not shortage_with_gap:
            # The first surplus attempt proves an excess as soon as it starts.
            # A missing suffix is only known at the end of the observation.
            # Prefer a direct contradiction at that same event.
            required = len(expected["attempts"])
            at = attempts[required] if len(attempts) > required else len(graph.rows)
            graph.fail(at, "attempt_count")
        else:
            graph.gap(1, "uncertain_attempt_sequence")


def analyze(raw, expected=None):
    data = session(raw)
    graph = Graph(data)
    if expected is not None:
        verify(graph, expected)
    claims = []
    for operation, events in graph.operations.items():
        executions = sorted(graph.observed_executions[operation].values())
        effects = sorted(graph.observed_effects[operation].values())
        claims.append({
            "deliveries": events, "execution_evidence": executions, "effect_evidence": effects,
            "repeated_delivery": len(events) > 1, "repeated_execution": len(executions) > 1,
            "repeated_effect": len(effects) > 1,
        })
    first = min(graph.failures, key=lambda x: x["event"], default=None)
    return {
        "schema": "oat.session-report/1", "profile": PROFILE, "ruleset": RULESET, "analyzer": VERSION,
        "operation": "verify-session" if expected is not None else "session",
        "definition": EXPECT if expected is not None else None, "coverage": data["coverage"],
        "outcome": "fail" if first else "inconclusive" if graph.gaps else "pass",
        "timeline": list(graph.timeline.values()), "operations": claims, "histories": graph.comparisons,
        "finding": first, "additional_conflicts": max(0, len(graph.failures) - 1),
        "gaps": sorted(graph.gaps, key=lambda x: x["event"]),
    }
