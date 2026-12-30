"""Exercise the published call limit and vary synthetic candidate fields offline."""

from copy import deepcopy
import json
from pathlib import Path
import random
import unittest

from examples.verify.convert import convert, render
from src import expectations, verification
from src.recording import InputError

DEMO = Path(__file__).resolve().parents[1] / "examples/verify"
TASKS = json.loads((DEMO / "input.json").read_bytes())
DEFINITION = json.loads((DEMO / "expected.json").read_bytes())
CALLS = expectations.load((DEMO / "expected.json").read_bytes())


def fields(value):
    if isinstance(value, dict):
        keys = value.keys()
    elif isinstance(value, list):
        keys = range(len(value))
    else:
        return
    for key in keys:
        yield value, key
        yield from fields(value[key])


class CandidateTests(unittest.TestCase):
    def test_strict_prefixes_and_single_event_losses(self):
        rows = convert(TASKS, "fixed")
        for i in range(len(rows)):
            for candidate in (rows[:i], rows[:i] + rows[i + 1:]):
                result = verification.verify(CALLS, render(candidate))
                self.assertNotEqual(result["outcome"], "pass", i)

    def test_call_counts(self):
        for size in (1, 2, 7, 32, 64, 65):
            request = {"tasks": [{"id": str(i), "n": i} for i in range(size)]}
            expected = [{"function": "echo", "arguments": '{"n":' + str(i) + '}'} for i in range(size)]
            raw = json.dumps({**DEFINITION, "calls": expected}).encode()
            if size == 65:
                with self.assertRaises(InputError):
                    expectations.load(raw)
                continue
            calls = expectations.load(raw)
            rows = convert(request, "fixed")
            self.assertEqual(verification.verify(calls, render(rows))["outcome"], "pass")
            self.assertEqual(verification.verify(calls, render(rows[:-1]))["outcome"], "inconclusive")
            rows[-1]["response"]["output"].pop()
            self.assertEqual(verification.verify(calls, render(rows))["outcome"], "fail")

    def test_mutated_candidates_preserve_the_contract(self):
        reference = convert(TASKS, "fixed")
        generator = random.Random(32705)
        private = "private-candidate-marker"
        values = (None, 0, False, {}, [], private, -1, 200000, 1, 2.45)
        for iteration in range(4000):
            rows = deepcopy(reference)
            for _ in range(1 + iteration % 4):
                parent, key = generator.choice(list(fields(rows)))
                parent[key] = generator.choice(values)
            try:
                result = verification.verify(CALLS, render(rows))
            except InputError:
                # An invalid event need not reach any verifier check.
                continue
            self.assertNotIn(private, json.dumps(result) + verification.describe(result), iteration)
            self.assertEqual(set(result["checks"]), set(expectations.CHECKS))
            outcomes = {check["outcome"] for check in result["checks"].values()}
            self.assertEqual(result["outcome"] == "pass", outcomes == {"pass"}, iteration)
            self.assertEqual(result["outcome"] == "fail", "fail" in outcomes, iteration)
