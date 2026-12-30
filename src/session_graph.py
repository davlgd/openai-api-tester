"""Resolve references by recorded identity. Labels, arguments and timing never select an edge."""

from collections import defaultdict

from .recording import InputError
from .session_data import MAX_EDGES


class Graph:
    def __init__(self, data):
        self.rows = dict(enumerate(data["events"], 1))
        self.by_id = {row["id"]: i for i, row in self.rows.items()}
        self.timeline = {}
        self.gaps = []
        self.gap_keys = set()
        self.failures = []
        self.edges = 0
        self.turns = {}
        self.attempts = []
        self.ends = {}
        self.deliveries = defaultdict(list)
        self.by_call = defaultdict(list)
        self.unrecorded_calls = defaultdict(set)
        self.uncertain_calls = set()
        self.by_response = defaultdict(list)
        self.by_execution = defaultdict(list)
        self.results = {}
        self.other_origins = defaultdict(list)
        self.inputs = {}
        self.operation = {}
        self.operations = defaultdict(list)
        self.comparisons = []
        self.complete = data["coverage"] == "complete"
        self.observed_executions = defaultdict(dict)
        self.observed_effects = defaultdict(dict)
        if not self.complete:
            self.gap(1, "partial_session")
        for i, row in self.rows.items():
            kind = row["kind"]
            view = {"event": i, "point": row["point"], "kind": kind, "links": []}
            for key in ("mode", "via", "status", "index"):
                if key in row:
                    view[key] = row[key]
            self.timeline[i] = view
            self.consume(i, row)
        self.finish()

    def gap(self, i, code):
        if (i, code) not in self.gap_keys:
            self.gap_keys.add((i, code))
            self.gaps.append({"event": i, "reason": code})

    def fail(self, i, code, prior=None):
        # A required parent that appears later is not earlier evidence.
        previous = prior if prior and prior < i else None
        self.failures.append({"event": i, "reason": code, "previous": previous})

    def link(self, i, role, choices, *, copies=False):
        # A missing destination still consumes one link in the exported timeline.
        self.edges += max(1, len(choices))
        if self.edges > MAX_EDGES:
            raise InputError("Too many candidate session links.")
        if any(other >= i for other in choices):
            raise InputError("Session links must point to earlier events.")
        state = "linked"
        if not choices:
            state = "missing"
        elif len(choices) > 1:
            state = "copies" if copies else "ambiguous"
        self.timeline[i]["links"].append({"role": role, "events": list(choices), "state": state})
        if state in ("missing", "ambiguous"):
            self.gap(i, state + "_" + role)
            return None
        return choices[0]

    def ref(self, i, role, value, kind):
        other = self.by_id.get(value)
        if other and self.rows[other]["kind"] != kind:
            raise InputError("The referenced event has the wrong kind.")
        return self.link(i, role, [other] if other else [])

    def resume_chain(self, matches):
        # A retry or a branch cannot certify that two IDs name one response.
        return all(self.rows[b]["via"] == "resume" and self.rows[b]["previous"] == self.rows[a]["id"]
                   for a, b in zip(matches, matches[1:]))

    def consume(self, i, row):
        kind = row["kind"]
        if kind == "turn":
            self.turns[row["id"]] = i
            if row["parent"] is not None:
                self.ref(i, "parent", row["parent"], "turn")
            if row["mode"] == "stored":
                matches = self.by_response[row["previous_response"]]
                if not matches and any(r["kind"] == "attempt" and r["response"] == row["previous_response"]
                                       for r in self.rows.values()):
                    raise InputError("A continuation cannot refer forward to a response.")
                origin = self.link(i, "continuation", matches, copies=self.resume_chain(matches))
                if origin and self.rows[origin]["turn"] != row["parent"]:
                    self.gap(i, "unconfirmed_parent")
            if row["inputs"] is None:
                self.gap(i, "hidden_history")
                self.inputs[i] = None
            else:
                self.inputs[i] = [self.ref(i, "input", key, "result") for key in row["inputs"]]
        elif kind == "attempt":
            turn = self.ref(i, "turn", row["turn"], "turn")
            if row["previous"] is not None:
                prior = self.ref(i, row["via"], row["previous"], "attempt")
                if prior and self.rows[prior]["turn"] != row["turn"]:
                    raise InputError("An attempt cannot retry a different turn.")
            elif turn and any(self.rows[a]["turn"] == row["turn"] for a in self.attempts):
                self.gap(i, "competing_initial_attempts")
            self.attempts.append(i)
            if row["response"] is not None:
                self.by_response[row["response"]].append(i)
        elif kind == "effect":
            # Resolve after checking whether copies of a receipt disagree.
            return
        else:
            attempt = self.ref(i, "attempt", row["attempt"], "attempt")
            if kind == "receipt":
                # A copy with an unresolved owner must not certify another copy.
                self.by_execution[row["execution"]].append(i)
            if not attempt:
                return
            if kind == "end":
                if attempt in self.ends:
                    self.fail(i, "second_completion", self.ends[attempt])
                else:
                    self.ends[attempt] = i
                return
            key = attempt, row["call_id"]
            if kind == "delivery":
                operation = row["operation"]
                for other in self.deliveries[attempt]:
                    previous = self.rows[other]
                    if previous["index"] == row["index"] and previous["call_id"] != row["call_id"]:
                        self.fail(i, "slot_collision", other)
                        break
                if attempt in self.ends:
                    self.gap(i, "delivery_after_completion")
                if any(self.rows[n]["operation"] != operation or self.rows[n]["index"] != row["index"]
                       for n in self.by_call[key]):
                    self.uncertain_calls.add(key)
                    self.gap(i, "ambiguous_call")
                self.deliveries[attempt].append(i)
                self.by_call[key].append(i)
                if not operation:
                    self.gap(i, "unknown_operation")
                else:
                    self.operation[i] = operation
                    self.operations[operation].append(i)
            else:
                candidates = self.by_call[key]
                if not candidates and any(r["kind"] == "delivery" and r["attempt"] == row["attempt"]
                                          and r["call_id"] == row["call_id"] for r in self.rows.values()):
                    raise InputError("A result or receipt cannot refer forward to a delivery.")
                if not candidates:
                    self.unrecorded_calls[attempt].add(row["call_id"])
                matches = {(self.operation.get(j), self.rows[j]["index"]) for j in candidates}
                copies = len(matches) == 1 and self.operation.get(candidates[0]) is not None
                delivery = self.link(i, "delivery", candidates, copies=copies)
                self.operation[i] = self.operation.get(delivery)
                if kind == "result":
                    self.results[i] = self.operation[i]

    def finish(self):
        if not self.turns:
            self.gap(1, "missing_turn")
        for name, i in self.turns.items():
            if not any(self.rows[a]["turn"] == name for a in self.attempts):
                self.gap(i, "missing_attempt")
            # Later reuse can undermine attribution. Keep the original links
            # pointing backwards, but withhold comparisons that relied on them.
            response = self.rows[i]["previous_response"]
            if response is not None and not self.resume_chain(self.by_response[response]):
                self.gap(i, "ambiguous_continuation")
        for attempt in self.attempts:
            if attempt not in self.ends:
                self.gap(attempt, "missing_completion")
        # A later competing delivery can invalidate the attribution of an earlier
        # receipt. Keep the original backwards links but withhold derived claims.
        for i, row in self.rows.items():
            if row["kind"] not in ("receipt", "result") or not self.operation.get(i):
                continue
            key = self.by_id[row["attempt"]], row["call_id"]
            if key in self.uncertain_calls:
                self.operation[i] = None
                if row["kind"] == "result":
                    self.results[i] = None
                self.gap(i, "uncertain_delivery")
        for execution, records in self.by_execution.items():
            owners = {self.operation.get(i) for i in records}
            if len(owners) == 1 and None not in owners:
                self.observed_executions[owners.pop()][execution] = records[0]
            else:
                self.gap(records[0], "uncertain_execution")
        effects = defaultdict(list)
        for i, row in self.rows.items():
            if row["kind"] != "effect":
                continue
            earlier = [j for j in self.by_execution[row["execution"]] if j < i]
            if not earlier and self.by_execution[row["execution"]]:
                raise InputError("An effect cannot refer forward to a receipt.")
            owners = {self.operation.get(j) for j in self.by_execution[row["execution"]]}
            known = len(owners) == 1 and None not in owners
            source = self.link(i, "receipt", earlier, copies=known)
            operation = self.operation.get(source) if known else None
            effects[row["effect"]].append((i, operation))
        for key, events in effects.items():
            owners = {operation for _, operation in events}
            if len(owners) == 1 and None not in owners:
                self.observed_effects[owners.pop()][key] = events[0][0]
            else:
                self.gap(events[0][0], "uncertain_effect")
        for i, inputs in self.inputs.items():
            if not inputs:
                continue
            # All parent references point backwards. Stop at a missing turn,
            # where the remainder of the ancestry can no longer be proved.
            ancestors = set()
            parent = self.rows[i]["parent"]
            while parent in self.turns:
                ancestors.add(parent)
                parent = self.rows[self.turns[parent]]["parent"]
            for result in inputs:
                origin = self.result_origin(result)
                if origin is None or origin in ancestors:
                    continue
                self.gap(i, "uncertain_result_origin")
                if parent is None and origin in self.turns:
                    self.other_origins[i].append(result)
        self.compare_histories()

    def result_origin(self, result):
        if result is not None:
            attempt = self.by_id.get(self.rows[result]["attempt"])
            if attempt is not None:
                return self.rows[attempt]["turn"]
        return None

    def compare_histories(self):
        for i in self.inputs:
            if self.rows[i]["mode"] != "stored":
                continue
            parent = self.rows[i]["parent"]
            peers = [j for j in self.inputs if self.rows[j]["mode"] == "history"
                     and self.rows[j]["parent"] == parent]
            for j in peers:
                a, b = self.inputs[i], self.inputs[j]
                state = "unknown"
                if (self.complete and a is not None and b is not None and None not in a + b
                        and not any(g["event"] in (i, j) for g in self.gaps)
                        and all(self.results.get(x) for x in a + b)):
                    state = "equal" if a == b else "different"
                self.comparisons.append({"stored": i, "history": j, "state": state})
                if len(self.comparisons) > MAX_EDGES:
                    raise InputError("Too many history comparisons.")
