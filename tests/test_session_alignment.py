"""Check the first contradiction without relying on the analyzer's greedy matching."""

from copy import deepcopy
import json
from pathlib import Path
import random
import unittest

from src import session_checks, session_data


DIR = Path(__file__).resolve().parents[1] / "examples" / "session"
EXAMPLE = json.loads((DIR / "fixed.json").read_bytes())
DEFINITION = json.loads((DIR / "expected.json").read_bytes())
ROUTES = ("retry", "resume", "fallback")
STATUSES = ("completed", "failed")
OPERATIONS = ([], ["A"], ["B"], ["A", "B"])


def sequences():
    """Choose small examples deterministically. Each has at most six retry slots."""
    rng = random.Random(494848)

    def slot():
        return rng.choice(ROUTES), rng.choice(STATUSES), rng.choice(OPERATIONS)

    for i in range(2200):
        size = rng.randrange(2, 7)
        observed = rng.randrange(1, size)
        planned = [slot() for _ in range(size)]
        actual = [planned[k] for k in sorted(rng.sample(range(size), observed))]
        for _ in range(i % 4):
            index = rng.randrange(observed)
            actual[index] = slot()
        yield planned, actual


def expected_session(planned):
    spec = deepcopy(DEFINITION)
    first, _, next_turn, _ = spec["attempts"]
    spec["transfers"][0]["operations"] = ["A"]
    spec["attempts"] = [first] + [
        {"turn": "T1", "via": via, "status": status, "operations": operations}
        for via, status, operations in planned
    ] + [next_turn]
    return session_data.expectations(json.dumps(spec).encode())


def recorded_session(actual):
    example = EXAMPLE["events"]
    rows = example[:4]
    previous = "one"
    for i, (via, status, operations) in enumerate(actual):
        key = f"step{i}"
        rows.append(dict(example[4], id=key, response=f"response{i}", previous=previous, via=via))
        previous = key
        for j, op in enumerate(operations):
            rows.append(dict(example[5], id=f"d{i}-{j}", attempt=key, operation=op, index=j, call_id=f"c-{j}"))
        rows.append(dict(example[7], id=f"end{i}", attempt=key, status=status))
    # The receipt refers to an attempt absent from this recording. The closing
    # turn has a different identity and cannot absorb a misplaced T1 attempt.
    rows.extend([dict(example[10], attempt="one"), dict(example[12], inputs=["result-a"]),
                 example[13], example[14], dict(example[8], attempt="absent", id="orphan")])
    return json.dumps({**EXAMPLE, "events": rows}).encode()


def enumerate_prefixes(planned, actual):
    """Keep every position tuple until the first prefix with no legal placement."""
    event = 4
    placements = [()]
    for via, status, operations in actual:
        event += 1
        placements = [
            placement + (k,) for placement in placements
            for k, slot in enumerate(planned)
            if (not placement or placement[-1] < k) and slot[0] == via
        ]
        if not placements:
            return event, "unexpected_attempt"
        for operation in operations:
            event += 1
            placements = [p for p in placements if operation in planned[p[-1]][2]]
            if not placements:
                return event, "unexpected_operation"
        event += 1
        candidates = placements
        placements = [p for p in candidates if planned[p[-1]][1:] == (status, operations)]
        if not placements:
            reasons = {"unexpected_completion" if planned[p[-1]][1] != status else "lost_operation"
                       for p in candidates}
            return event, reasons.pop() if len(reasons) == 1 else "no_compatible_attempt"
    return None


class AlignmentTests(unittest.TestCase):
    def test_ordered_matches_agree_with_every_prefix_of_small_histories(self):
        for planned, actual in sequences():
            with self.subTest(planned=planned, actual=actual):
                expected = enumerate_prefixes(planned, actual)
                report = session_checks.analyze(recorded_session(actual), expected_session(planned))
                self.assertEqual(report["outcome"], "fail" if expected else "inconclusive")
                finding = report["finding"]
                self.assertEqual((finding["event"], finding["reason"]) if finding else None, expected)
