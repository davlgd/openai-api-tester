from copy import deepcopy
from html.parser import HTMLParser
import json
from pathlib import Path
import unittest

from jsonschema import Draft202012Validator

from src import cli, session_checks, session_data, session_view
from src.recording import InputError, Unsupported

DIR = Path(__file__).resolve().parents[1] / "examples" / "session"
FIXED = json.loads((DIR / "fixed.json").read_bytes())
EXPECTED = session_data.expectations((DIR / "expected.json").read_bytes())


def inspect(data, verify=False):
    return session_checks.analyze(json.dumps(data).encode(), EXPECTED if verify else None)


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.events = set()
        self.references = set()

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "img", "iframe"):
            raise AssertionError("Unexpected active content")
        attributes = dict(attrs)
        if tag == "li":
            self.events.add(attributes["id"])
        if tag == "a":
            target = attributes["href"]
            if not target.startswith("#"):
                raise AssertionError("External reference")
            if target.startswith("#event-"):
                self.references.add(target[1:])


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.data = deepcopy(FIXED)
        self.rows = self.data["events"]

    def add(self, kind, event_id, **values):
        self.rows.append({"id": event_id, "kind": kind, "point": "gateway-output", **values})

    def test_public_contracts(self):
        def validator(name):
            path = DIR.parents[1] / "docs" / "schemas" / (name + "-v1.json")
            contract = json.loads(path.read_bytes())
            Draft202012Validator.check_schema(contract)
            return Draft202012Validator(contract)

        source = validator("session")
        report = validator("session-report")
        validator("session-expect").validate(EXPECTED)
        for name in ("lost", "fixed"):
            raw = (DIR / (name + ".json")).read_bytes()
            source.validate(json.loads(raw))
            for expected in [None, EXPECTED]:
                report.validate(session_checks.analyze(raw, expected))
        self.rows[12]["inputs"][1] = "unknown"
        report.validate(inspect(self.data, True))

    def test_a_second_path_to_the_definition_cannot_be_a_candidate(self):
        for command, folder in (("verify-session", DIR), ("verify", DIR.parent / "verify")):
            trusted = str(folder / "expected.json")
            for candidate in (trusted, str(folder) + "/./expected.json"):
                with self.subTest(command=command, candidate=candidate):
                    args = cli.parser().parse_args([command, candidate, "--expect", trusted])
                    with self.assertRaisesRegex(InputError, "separate"):
                        cli.dispatch(args)

    def test_loss_and_fixed_sequence(self):
        broken = session_checks.analyze((DIR / "lost.json").read_bytes(), EXPECTED)
        self.assertEqual(broken["outcome"], "fail")
        self.assertEqual(broken["finding"]["event"], 13)
        self.assertEqual(broken["finding"]["previous"], 12)
        self.assertEqual(broken["finding"]["reason"], "result_links")
        self.assertEqual(inspect(self.data, True)["outcome"], "pass")
        self.rows[12]["inputs"][1] = "unknown"
        gap = inspect(self.data, True)
        self.assertEqual(gap["outcome"], "inconclusive")
        self.assertEqual(gap["timeline"][12]["links"][-1]["state"], "missing")

    def test_unknown_reference_cannot_hide_a_wrong_transfer_count(self):
        for inputs in (["missing"], ["result-a", "result-b", "missing"]):
            self.rows[12]["inputs"] = inputs
            report = inspect(self.data, True)
            self.assertEqual(report["outcome"], "fail")
            self.assertEqual(report["finding"]["reason"], "result_links")
            self.assertEqual(report["finding"]["event"], 13)
            self.assertIn("missing_input", [gap["reason"] for gap in report["gaps"]])
        self.data["coverage"] = "partial"
        self.assertEqual(inspect(self.data, True)["outcome"], "inconclusive")

    def test_duplicate_links_cannot_stand_in_for_another_operation(self):
        self.rows[12]["inputs"] = ["result-a", "another-a"]
        self.rows.insert(12, {**self.rows[10], "id": "another-a"})
        report = inspect(self.data, True)
        self.assertEqual(report["finding"], {"reason": "result_links", "event": 14, "previous": 12})

    def test_legitimate_parallel_and_redelivery(self):
        report = inspect(self.data)
        self.assertEqual(report["outcome"], "pass")
        left, right = report["operations"]
        self.assertTrue(left["repeated_delivery"])
        self.assertFalse(left["repeated_execution"])
        self.assertFalse(right["repeated_delivery"])
        self.assertEqual(left["deliveries"], [3, 6])
        self.assertEqual(right["deliveries"], [7])
        self.assertEqual(self.rows[5]["arguments"], self.rows[6]["arguments"])
        self.assertEqual(report["timeline"][4]["links"][-1]["events"], [2])
        self.assertEqual(report["timeline"][15]["links"][-1]["events"], [14])
        self.rows[4]["via"] = "resume"
        self.assertEqual(inspect(self.data)["timeline"][4]["links"][-1]["role"], "resume")
        self.assertEqual(inspect(self.data, True)["outcome"], "fail")

    def test_execution_receipts_and_separate_effect_evidence(self):
        self.add("receipt", "copy", attempt="two", call_id="call0", execution="receipt-a")
        result = inspect(self.data, True)
        self.assertEqual(result["outcome"], "pass")
        self.assertEqual(result["operations"][0]["execution_evidence"], [9])
        self.add("receipt", "second", attempt="one", call_id="call0", execution="new")
        repeated = inspect(self.data, True)
        self.assertEqual(repeated["finding"]["reason"], "repeated_execution")
        self.assertEqual(repeated["finding"]["previous"], 9)
        self.assertEqual(repeated["finding"]["event"], 19)
        self.assertTrue(repeated["operations"][0]["repeated_execution"])
        self.assertFalse(repeated["operations"][0]["effect_evidence"])
        self.add("effect", "first-effect", execution="receipt-a", effect="side-a")
        self.add("effect", "copied-effect", execution="receipt-a", effect="side-a")
        self.assertFalse(inspect(self.data)["operations"][0]["repeated_effect"])
        self.add("effect", "another-effect", execution="new", effect="side-b")
        self.assertTrue(inspect(self.data)["operations"][0]["repeated_effect"])
        self.rows[-1]["execution"] = "unknown"
        self.assertFalse(inspect(self.data)["operations"][0]["repeated_effect"])

    def test_competing_links_and_missing_operations(self):
        self.rows[6]["call_id"] = "call0"
        report = inspect(self.data, True)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["timeline"][8]["links"][-1]["events"], [6, 7])
        self.assertEqual(report["timeline"][8]["links"][-1]["state"], "ambiguous")
        self.assertFalse(any(row["repeated_execution"] for row in report["operations"]))
        self.rows[6]["call_id"] = "call1"
        self.rows[6]["operation"] = None
        self.assertEqual(inspect(self.data, True)["outcome"], "inconclusive")
        self.rows[6]["operation"] = "B"
        self.rows[9]["execution"] = "receipt-a"
        self.assertEqual(inspect(self.data, True)["outcome"], "inconclusive")

    def test_hidden_and_observed_continuation(self):
        self.add("turn", "T3", parent="T1", mode="stored", previous_response="r2", inputs=None)
        self.add("attempt", "next", turn="T3", via="initial", previous=None, response="r5")
        self.add("end", "stop5", attempt="next", status="completed")
        report = inspect(self.data)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["histories"][0]["state"], "unknown")
        self.rows[-3]["inputs"] = ["result-a", "result-b"]
        self.assertEqual(inspect(self.data)["histories"][0]["state"], "equal")
        self.rows[-3]["inputs"] = ["result-a"]
        self.assertEqual(inspect(self.data)["histories"][0]["state"], "different")
        self.rows[1]["response"] = "r2"
        self.assertEqual(inspect(self.data)["histories"][0]["state"], "unknown")
        self.rows[-3]["parent"] = "missing"
        self.assertEqual(inspect(self.data)["outcome"], "inconclusive")

    def test_only_explicit_resumptions_can_share_a_continuation(self):
        self.rows[12].update(mode="stored", previous_response="r1")
        self.rows[4]["response"] = "r1"
        report = inspect(self.data, True)
        self.assertIn({"reason": "ambiguous_continuation", "event": 13}, report["gaps"])
        self.rows[4]["via"] = "resume"
        wanted = deepcopy(EXPECTED)
        wanted["attempts"][1]["via"] = "resume"
        report = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(report["outcome"], "pass")
        self.assertIn({"role": "continuation", "events": [2, 5], "state": "copies"},
                      report["timeline"][12]["links"])
        self.add("turn", "T3", parent="T1", mode="history", previous_response=None,
                 inputs=["result-a", "result-b"])
        self.add("attempt", "next", turn="T3", via="initial", previous=None, response=None)
        self.add("end", "stop5", attempt="next", status="completed")
        self.assertEqual(inspect(self.data)["histories"][0]["state"], "equal")
        self.data["coverage"] = "partial"
        self.assertEqual(inspect(self.data)["histories"][0]["state"], "unknown")
        self.data["coverage"] = "complete"
        self.rows[12:12] = [
            {**self.rows[4], "id": "branch", "previous": "one"},
            {**self.rows[7], "id": "end-branch", "attempt": "branch"},
        ]
        self.assertEqual(inspect(self.data)["histories"][0]["state"], "unknown")
        self.rows[12]["previous"] = "two"
        self.assertEqual(inspect(self.data)["histories"][0]["state"], "equal")

    def test_resume_can_return_to_an_interrupted_response_after_a_failed_fallback(self):
        wanted = deepcopy(EXPECTED)
        self.rows[12].update(mode="stored", previous_response="r1")
        self.rows[4].update(via="resume", response="r1")
        wanted["attempts"][1]["via"] = "resume"
        self.rows[4:4] = [
            {**self.rows[4], "id": "alternate", "via": "fallback", "response": "another"},
            {**self.rows[3], "id": "stop-other", "attempt": "alternate", "status": "failed"},
        ]
        wanted["attempts"].insert(1, {"turn": "T1", "via": "fallback", "status": "failed", "operations": []})
        wanted = session_data.expectations(json.dumps(wanted).encode())
        for expected in (None, wanted):
            report = session_checks.analyze(json.dumps(self.data).encode(), expected)
            self.assertEqual(report["outcome"], "pass")
            self.assertIn({"role": "continuation", "events": [2, 7], "state": "copies"},
                          report["timeline"][14]["links"])
        self.rows[6]["previous"] = "alternate"
        report = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertIn({"event": 15, "reason": "ambiguous_continuation"}, report["gaps"])

    def test_later_response_reuse_invalidates_a_stored_link_without_forward_edges(self):
        self.rows[12].update(mode="stored", previous_response="r2")
        self.rows[13]["response"] = "r2"
        report = inspect(self.data, True)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertIn({"reason": "ambiguous_continuation", "event": 13}, report["gaps"])
        self.assertIn({"role": "continuation", "events": [5], "state": "linked"},
                      report["timeline"][12]["links"])
        self.rows[13]["response"] = "r3"
        self.add("turn", "T3", parent="T1", mode="history", previous_response=None,
                 inputs=["result-a", "result-b"])
        self.add("attempt", "next", turn="T3", via="initial", previous=None, response=None)
        self.add("end", "stop5", attempt="next", status="completed")
        self.add("attempt", "late", turn="T1", via="retry", previous="two", response="r2")
        self.add("end", "stop6", attempt="late", status="completed")
        report = inspect(self.data)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["histories"][0]["state"], "unknown")
        self.rows[-2]["via"] = "resume"
        report = inspect(self.data)
        self.assertEqual(report["outcome"], "pass")
        self.assertEqual(report["histories"][0]["state"], "equal")

    def test_stored_response_must_belong_to_the_named_parent(self):
        self.add("turn", "T3", parent="T1", mode="stored", previous_response="r4", inputs=[])
        self.add("attempt", "next", turn="T3", via="initial", previous=None, response=None)
        self.add("end", "stop5", attempt="next", status="completed")
        report = inspect(self.data)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["gaps"], [{"reason": "unconfirmed_parent", "event": 18}])

    def test_delivery_copies_require_explicit_identity_and_a_known_origin(self):
        self.rows.insert(7, {**self.rows[5], "id": "delivery-copy"})
        report = inspect(self.data, True)
        self.assertEqual(report["outcome"], "pass")
        self.assertEqual(report["timeline"][9]["links"][-1]["state"], "copies")
        self.assertEqual(report["operations"][0]["execution_evidence"], [10])
        self.rows[7]["operation"] = "B"
        self.assertEqual(inspect(self.data, True)["outcome"], "inconclusive")
        self.rows.pop(7)
        self.add("receipt", "unresolved", attempt="absent", call_id="call0", execution="receipt-a")
        self.add("receipt", "new", attempt="one", call_id="call0", execution="receipt-next")
        report = inspect(self.data, True)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["operations"][0]["execution_evidence"], [19])
        self.assertFalse(report["operations"][0]["repeated_execution"])

    def test_a_late_conflicting_delivery_can_invalidate_an_execution_claim(self):
        self.add("receipt", "extra", attempt="one", call_id="call0", execution="other")
        self.assertEqual(inspect(self.data, True)["finding"]["reason"], "repeated_execution")
        self.rows.append({**self.rows[5], "id": "late", "operation": "B"})
        result = inspect(self.data, True)
        self.assertEqual(result["outcome"], "inconclusive")
        self.assertIn("uncertain_delivery", [gap["reason"] for gap in result["gaps"]])
        self.assertFalse(any(op["repeated_execution"] for op in result["operations"]))

    def test_missing_attempt_does_not_shift_later_attempts(self):
        del self.rows[4]
        report = inspect(self.data, True)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertIn("missing_attempt", [gap["reason"] for gap in report["gaps"]])

    def test_only_a_stored_response_identifies_the_missing_attempt(self):
        del self.rows[4:12]
        self.rows[4].update(mode="stored", previous_response="r2", inputs=None)
        report = inspect(self.data, True)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertIn({"event": 5, "reason": "missing_continuation"}, report["gaps"])
        self.rows[-1]["status"] = "failed"
        self.assertEqual(inspect(self.data, True)["finding"],
                         {"reason": "unexpected_completion", "event": 9, "previous": 8})

    def test_history_can_reveal_a_missing_attempt_through_results_or_a_parent(self):
        for start, reason in ((4, "missing_input"), (0, "missing_parent")):
            with self.subTest(start=start):
                data = deepcopy(FIXED)
                del data["events"][start:12]
                report = inspect(data, True)
                self.assertEqual(report["outcome"], "inconclusive")
                self.assertIn({"reason": reason, "event": start + 1}, report["gaps"])
                if not start:
                    # Isolate a missing parent from the absent results.
                    data["events"][0]["inputs"] = []
                    self.assertEqual(inspect(data, True)["outcome"], "inconclusive")
                data["events"][-1]["status"] = "failed"
                self.assertEqual(inspect(data, True)["finding"],
                                 {"reason": "unexpected_completion", "event": start + 5, "previous": start + 4})

    def test_a_surplus_after_a_gap_cannot_move_a_conflict_to_a_valid_attempt(self):
        del self.rows[4]
        for name, previous in (("five", "four"), ("six", "five")):
            self.add("attempt", name, via="fallback", previous=previous, turn="T2", response=None)
            self.add("end", "stop-" + name, attempt=name, status="completed")
            report = inspect(self.data, True)
            self.assertEqual(report["finding"], {"reason": "unexpected_attempt", "event": 17, "previous": None})

    def test_fallback_must_refer_to_the_preceding_attempt_of_its_turn(self):
        wanted = deepcopy(EXPECTED)
        wanted["attempts"].append(deepcopy(wanted["attempts"][-1]))
        self.add("attempt", "five", turn="T2", via="fallback", previous="three", response=None)
        self.add("end", "stop5", attempt="five", status="completed")
        report = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(report["finding"], {"reason": "unexpected_parent_attempt", "event": 18, "previous": 14})
        self.rows[-2]["previous"] = "four"
        self.assertEqual(session_checks.analyze(json.dumps(self.data).encode(), wanted)["outcome"], "pass")
        del self.rows[12]  # The attempts still identify T2, even though its turn record is missing.
        self.assertEqual(session_checks.analyze(json.dumps(self.data).encode(), wanted)["outcome"], "inconclusive")
        self.rows[-2]["previous"] = "three"
        report = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(report["finding"], {"reason": "unexpected_parent_attempt", "event": 17, "previous": 13})

    def test_session_reports_count_other_conflicts(self):
        for name in ("extra1", "extra2"):
            self.add("end", name, attempt="four", status="interrupted")
        report = inspect(self.data)
        self.assertEqual(report["additional_conflicts"], 1)
        self.assertIn("Other conflicts · 1", session_view.describe(report))
        self.assertIn("Other conflicts · 1", session_view.timeline(report).decode())

    def test_conflicting_completions_and_competing_starts(self):
        self.add("end", "extra", attempt="four", status="interrupted")
        self.assertEqual(inspect(self.data)["finding"],
                         {"reason": "second_completion", "event": 18, "previous": 17})
        self.rows.pop()
        self.rows[-2].update(via="initial", previous=None)
        report = inspect(self.data)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["gaps"], [{"reason": "competing_initial_attempts", "event": 16}])
        self.rows[-2].update(via="retry", previous="two")
        with self.assertRaisesRegex(InputError, "different turn"):
            inspect(self.data)

    def test_definition_requires_one_initial_and_distinct_forward_transfers(self):
        for offset, route in ((0, "resume"), (1, "initial")):
            wanted = deepcopy(EXPECTED)
            wanted["attempts"][offset]["via"] = route
            with self.assertRaisesRegex(InputError, "one initial"):
                session_data.expectations(json.dumps(wanted).encode())
        link = EXPECTED["transfers"][0]
        for transfers in ([link, link], [{**link, "from": "T2", "to": "T1"}],
                          [{**link, "from": "missing"}], [{**link, "to": "missing"}],
                          [{**link, "operations": ["unknown"]}]):
            with self.subTest(transfers=transfers), self.assertRaisesRegex(InputError, "unique transfer"):
                wanted = deepcopy(EXPECTED)
                wanted["attempts"][-1]["operations"] = link["operations"]
                wanted["transfers"] = transfers
                session_data.expectations(json.dumps(wanted).encode())

    def test_transfer_requires_delivery_before_the_destination_starts(self):
        wanted = deepcopy(EXPECTED)
        attempts = wanted["attempts"]
        attempts[1], attempts[2] = attempts[2], attempts[1]
        # A is available before T2 starts. Only the later T1 retry supplies B.
        with self.assertRaisesRegex(InputError, "transfer.*before the destination starts"):
            session_data.expectations(json.dumps(wanted).encode())
        wanted["transfers"][0]["operations"] = ["A"]
        self.assertEqual(session_data.expectations(json.dumps(wanted).encode()), wanted)

    def test_an_attempt_still_names_its_turn_when_the_turn_record_is_missing(self):
        del self.rows[12]
        self.assertEqual(inspect(self.data, True)["outcome"], "inconclusive")
        self.rows[14].update(turn="T3", via="initial", previous=None)
        report = inspect(self.data, True)
        self.assertIn({"event": 15, "reason": "missing_turn"}, report["gaps"])
        self.assertEqual(report["finding"], {"reason": "unexpected_attempt", "event": 15, "previous": None})
        self.data["coverage"] = "partial"
        self.assertEqual(inspect(self.data, True)["outcome"], "inconclusive")

    def test_missing_turn_cannot_explain_a_later_missing_fallback(self):
        del self.rows[-2:]
        del self.rows[12]
        result = inspect(self.data, True)
        self.assertIn({"reason": "missing_turn", "event": 13}, result["gaps"])
        self.assertEqual(result["finding"], {"reason": "attempt_count", "event": 14, "previous": None})

    def test_an_unrelated_missing_attempt_cannot_hide_a_lost_operation(self):
        del self.rows[2]
        self.add("receipt", "unused", attempt="absent", call_id="c", execution="unlinked")
        report = inspect(self.data, True)
        self.assertEqual(report["finding"], {"reason": "lost_operation", "event": 3, "previous": 2})

    def test_a_missing_delivery_is_one_unknown_per_call_across_receipts_and_results(self):
        del self.rows[6]
        report = inspect(self.data, True)
        self.assertEqual(report["outcome"], "inconclusive")
        missing = [g["event"] for g in report["gaps"] if g["reason"] == "missing_delivery"]
        self.assertEqual(missing, [9, 11])
        wanted = deepcopy(EXPECTED)
        wanted["attempts"][1]["operations"].append("C")
        report = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(report["finding"], {"reason": "lost_operation", "event": 7, "previous": 5})
        self.add("receipt", "extra", attempt="two", call_id="call2", execution="other")
        report = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(report["outcome"], "inconclusive")

    def test_a_missing_retry_keeps_confirmed_boundaries_on_both_sides(self):
        del self.rows[4]
        self.rows[-1]["status"] = "failed"
        self.assertEqual(inspect(self.data, True)["finding"],
                         {"reason": "unexpected_completion", "event": 16, "previous": 15})
        self.rows[3]["status"] = "completed"
        self.assertEqual(inspect(self.data, True)["finding"],
                         {"reason": "unexpected_completion", "event": 4, "previous": 2})

    def test_an_ambiguous_retry_cannot_be_assigned_to_the_first_matching_slot(self):
        wanted = deepcopy(EXPECTED)
        retry = wanted["attempts"][1]
        wanted["attempts"].insert(1, {**retry, "status": "failed"})
        self.add("receipt", "unused", execution="unlinked", attempt="absent", call_id="c")
        report = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertIn({"reason": "uncertain_attempt", "event": 5}, report["gaps"])

    def test_every_possible_retry_contradicts_the_observation(self):
        self.add("receipt", "unused", execution="unlinked", attempt="absent", call_id="c")
        for changes, at, reason in (({"status": "failed"}, 8, "unexpected_completion"),
                                    ({"operations": ["A"]}, 7, "unexpected_operation")):
            wanted = deepcopy(EXPECTED)
            wanted["attempts"][1].update(changes)
            wanted["attempts"].insert(1, deepcopy(wanted["attempts"][1]))
            if "operations" in changes:
                wanted["transfers"][0]["operations"] = ["A"]
            report = session_checks.analyze(json.dumps(self.data).encode(), wanted)
            self.assertEqual(report["finding"], {"reason": reason, "event": at, "previous": 5})

    def test_only_viable_attempts_can_explain_the_first_conflict(self):
        self.rows[15]["via"] = "retry"
        self.rows[16]["status"] = "failed"
        self.add("attempt", "five", turn="T2", via="retry", previous="four", response="r5")
        self.add("end", "stop-five", attempt="five", status="completed")
        self.add("end", "stop-six", attempt="six", status="completed")
        wanted = deepcopy(EXPECTED)
        retry = {"turn": "T2", "via": "retry"}
        wanted["attempts"][3:3] = [
            {**retry, "status": "failed", "operations": []},
            {**retry, "status": "completed", "operations": ["C"]},
        ]
        report = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(report["finding"], {"reason": "lost_operation", "event": 19, "previous": 18})

    def test_no_single_reason_is_assigned_to_incompatible_alternatives(self):
        self.add("end", "missing", attempt="absent", status="completed")
        wanted = deepcopy(EXPECTED)
        retry = wanted["attempts"][1]
        retry["operations"].append("C")
        wanted["attempts"].insert(1, {**retry, "status": "failed", "operations": ["A", "B"]})
        report = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(report["finding"], {"reason": "no_compatible_attempt", "event": 8, "previous": 5})

    def test_unnamed_delivery_is_a_contradiction_when_no_operation_is_expected(self):
        self.rows.insert(14, {**self.rows[2], "id": "extra", "attempt": "three", "operation": None})
        report = inspect(self.data, True)
        self.assertEqual(report["finding"], {"reason": "unexpected_operation", "event": 15, "previous": 14})

    def test_one_unknown_delivery_can_cover_at_most_one_missing_operation(self):
        wanted = deepcopy(EXPECTED)
        self.rows[6]["operation"] = None
        self.assertEqual(inspect(self.data, True)["outcome"], "inconclusive")
        wanted["attempts"][1]["operations"].append("C")
        result = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(result["finding"], {"reason": "lost_operation", "event": 8, "previous": 5})

    def test_accumulated_history_keeps_earlier_results_out_of_the_parent_transfer(self):
        wanted = deepcopy(EXPECTED)
        wanted["attempts"][-1]["operations"] = ["C"]
        wanted["attempts"].append({"turn": "T3", "via": "initial", "status": "completed", "operations": []})
        wanted["transfers"].append({"from": "T2", "to": "T3", "operations": ["C"]})
        wanted = session_data.expectations(json.dumps(wanted).encode())
        self.rows.insert(-1, {**self.rows[5], "id": "delivery-c", "attempt": "four", "operation": "C"})
        self.add("result", "result-c", attempt="four", call_id="call0")
        self.add("turn", "T3", mode="history", parent="T2", previous_response=None,
                 inputs=["result-a", "result-b", "result-c"])
        self.add("attempt", "five", turn="T3", via="initial", previous=None, response=None)
        self.add("end", "stop5", attempt="five", status="completed")

        def verify():
            return session_checks.analyze(json.dumps(self.data).encode(), wanted)

        turn = self.rows[-3]
        for mode, response in (("history", None), ("stored", "r4")):
            turn.update(mode=mode, previous_response=response)
            self.assertEqual(inspect(self.data)["outcome"], "pass")
            self.assertEqual(verify()["outcome"], "pass")
        turn["inputs"] = ["result-a", "unknown", "result-c"]
        self.assertEqual(verify()["outcome"], "inconclusive")
        turn["inputs"] = ["result-a", "unknown"]
        self.assertEqual(verify()["outcome"], "inconclusive")
        turn["inputs"] = ["result-a", "result-b"]
        self.assertEqual(verify()["finding"], {"reason": "result_links", "event": 20, "previous": 19})

    def test_known_other_turn_cannot_supply_a_required_result(self):
        wanted = deepcopy(EXPECTED)
        wanted["attempts"].insert(0, {"turn": "T0", "via": "initial", "status": "completed",
                                      "operations": ["B"]})
        self.rows[0:0] = [
            {**self.rows[0], "id": "T0"},
            {**self.rows[1], "id": "zero", "turn": "T0", "response": "r0"},
            {**self.rows[6], "id": "delivery-zero", "attempt": "zero"},
            {**self.rows[7], "id": "end-zero", "attempt": "zero"},
            {**self.rows[11], "id": "R0", "attempt": "zero"},
        ]
        self.assertEqual(session_checks.analyze(json.dumps(self.data).encode(), wanted)["outcome"], "pass")
        self.rows[17]["inputs"][1] = "R0"
        result = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(result["finding"], {"reason": "unexpected_result_source", "event": 18, "previous": 5})
        self.rows[4]["call_id"] = "absent"
        unlinked = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(unlinked["finding"], result["finding"])

    def test_an_unrelated_missing_suffix_cannot_hide_a_reversed_prefix(self):
        wanted = deepcopy(EXPECTED)
        wanted["attempts"].insert(0, {"turn": "T0", "via": "initial", "status": "completed",
                                      "operations": []})
        self.rows[4:4] = [
            {**self.rows[0], "id": "T0"},
            {**self.rows[1], "id": "prior", "turn": "T0", "response": "before"},
            {**self.rows[7], "id": "stop-earlier", "attempt": "prior"},
        ]
        del self.rows[-2]
        result = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(result["finding"], {"reason": "unexpected_attempt", "event": 6, "previous": None})
        self.rows[5]["turn"] = "unknown"
        result = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        # A missing target leaves a gap. The explicit ID still cannot
        # occupy any slot after the initial T1 attempt in this definition.
        self.assertIn({"reason": "missing_turn", "event": 6}, result["gaps"])
        self.assertEqual(result["finding"], {"reason": "unexpected_attempt", "event": 6, "previous": None})
        del self.rows[5]  # Only an unlinked end remains, with no attempt ID to place.
        result = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(result["outcome"], "inconclusive")

    def test_a_missing_origin_cannot_refer_to_future_evidence(self):
        later = self.rows.pop(12)
        later.update(mode="root", inputs=[], parent=None)
        self.rows.insert(0, later)
        report = inspect(self.data, True)
        self.assertEqual(report["finding"],
                         {"reason": "unexpected_result_source", "event": 1, "previous": None})

    def test_repeated_gaps_at_the_same_position_are_listed_once(self):
        self.rows[12]["parent"] = "missing"
        report = inspect(self.data, True)
        self.assertEqual(report["gaps"].count({"reason": "uncertain_result_origin", "event": 13}), 1)

    def test_expectations_must_fit_the_event_and_link_limits(self):
        wanted = deepcopy(EXPECTED)
        names = [f"op-{i}" for i in range(64)]
        wanted["attempts"] = [
            {"turn": f"T{i}", "via": "initial", "status": "completed", "operations": names.copy()}
            for i in range(8)
        ]
        wanted["transfers"] = [{"from": "T0", "to": "T1", "operations": names[:1]}]
        wanted["attempts"][-1]["operations"] = names[:39]
        self.assertEqual(session_data.expectations(json.dumps(wanted).encode()), wanted)
        wanted["attempts"][-1]["operations"].append(names[39])
        with self.assertRaisesRegex(InputError, "too many session events"):
            session_data.expectations(json.dumps(wanted).encode())
        wanted["attempts"] = [wanted["attempts"][0]] + [
            {"turn": f"T{i}", "via": "initial", "status": "completed", "operations": []}
            for i in range(1, 64)
        ]
        wanted["transfers"] = [{"from": "T0", "to": f"T{i}", "operations": names}
                               for i in range(1, 64)]
        with self.assertRaisesRegex(InputError, "too many session links"):
            session_data.expectations(json.dumps(wanted).encode())

    def test_unresolved_links_consume_the_same_budget(self):
        missing = [f"absent-{i}" for i in range(64)]
        for i in range(64):
            self.add("turn", f"extra-{i}", parent="T1", mode="history", previous_response=None,
                     inputs=missing)
        with self.assertRaisesRegex(InputError, "Too many candidate session links"):
            inspect(self.data)

    def test_a_backward_reference_cannot_conceal_a_missing_later_fallback(self):
        del self.rows[15:]
        self.rows[12]["inputs"][1] = "unknown"
        expected = {"event": 15, "reason": "attempt_count", "previous": None}
        self.assertEqual(inspect(self.data, True)["finding"], expected)
        self.rows[12].update(mode="stored", inputs=None, previous_response="missing")
        self.assertEqual(inspect(self.data, True)["finding"], expected)
        del self.rows[4:12]
        self.assertEqual(inspect(self.data, True)["finding"], {**expected, "event": 7})

    def test_empty_turn_is_evidence_for_missing_attempts_of_that_turn_only(self):
        del self.rows[13:]
        self.assertEqual(inspect(self.data, True)["outcome"], "inconclusive")
        self.rows.extend(deepcopy(FIXED["events"][13:15]))
        self.add("turn", "T3", mode="root", parent=None, inputs=[], previous_response=None)
        self.assertEqual(inspect(self.data, True)["finding"],
                         {"reason": "attempt_count", "event": 16, "previous": None})

    def test_a_missing_input_on_an_empty_turn_cannot_hide_a_later_missing_turn(self):
        wanted = deepcopy(EXPECTED)
        wanted["attempts"][-1] = {"turn": "T3", "via": "initial", "status": "completed", "operations": []}
        wanted = session_data.expectations(json.dumps(wanted).encode())
        del self.rows[13:]
        for value in ("result-b", "missing"):
            self.rows[12]["inputs"][1] = value
            report = session_checks.analyze(json.dumps(self.data).encode(), wanted)
            self.assertEqual(report["finding"], {"reason": "attempt_count", "event": 13, "previous": None})
        # T2's own attempts are still unknown. A recorded T3 is sufficient
        # to remove the count conflict but cannot establish a full pass.
        self.add("turn", "T3", mode="root", parent=None, inputs=[], previous_response=None)
        self.add("attempt", "next", turn="T3", via="initial", previous=None, response=None)
        self.add("end", "stop", attempt="next", status="completed")
        report = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(report["outcome"], "inconclusive")

    def test_a_missing_parent_after_an_empty_turn_can_explain_an_absent_attempt(self):
        wanted = deepcopy(EXPECTED)
        wanted["attempts"][2:] = [
            {"turn": turn, "via": "initial", "status": "completed", "operations": []}
            for turn in ("T2", "T3", "T4")
        ]
        wanted = session_data.expectations(json.dumps(wanted).encode())
        del self.rows[13:]
        self.add("turn", "T4", mode="history", parent="T3", inputs=[], previous_response=None)
        self.add("attempt", "next", turn="T4", via="initial", previous=None, response=None)
        self.add("end", "stop", attempt="next", status="completed")
        report = session_checks.analyze(json.dumps(self.data).encode(), wanted)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertIsNone(report["finding"])
        self.assertIn({"reason": "missing_attempt", "event": 13}, report["gaps"])
        self.assertIn({"reason": "missing_parent", "event": 14}, report["gaps"])

    def test_missing_completion_alone_blocks_a_pass(self):
        self.rows.pop()
        for verify in (True, False):
            report = inspect(self.data, verify)
            self.assertEqual(report["outcome"], "inconclusive")
            self.assertEqual(report["gaps"], [{"reason": "missing_completion", "event": 16}])

    def test_missing_attempt_suffix_cannot_displace_a_failed_boundary(self):
        del self.rows[15:]
        self.assertEqual(inspect(self.data, True)["finding"],
                         {"event": 15, "reason": "attempt_count", "previous": None})
        self.rows[-1]["status"] = "completed"
        self.assertEqual(inspect(self.data, True)["finding"],
                         {"event": 15, "reason": "unexpected_completion", "previous": 14})

    def test_first_surplus_attempt_is_the_decisive_observation(self):
        for name, parent in (("five", "four"), ("six", "five")):
            self.add("attempt", name, via="retry", previous=parent, turn="T2", response="r-" + name)
            self.add("end", "stop-" + name, attempt=name, status="completed")
        self.assertEqual(inspect(self.data, True)["finding"],
                         {"event": 18, "reason": "attempt_count", "previous": None})

    def test_partial_prefix_does_not_shift_expectations(self):
        self.data["coverage"] = "partial"
        del self.rows[1:4]
        self.assertEqual(inspect(self.data, True)["outcome"], "inconclusive")
        self.add("receipt", "again", attempt="two", call_id="call0", execution="new")
        self.assertEqual(inspect(self.data, True)["finding"]["reason"], "repeated_execution")

    def test_forward_links_and_end_boundaries(self):
        self.rows[8], self.rows[5] = self.rows[5], self.rows[8]
        with self.assertRaises(InputError):
            inspect(self.data)
        self.rows[8], self.rows[5] = self.rows[5], self.rows[8]
        self.rows[12].update(mode="stored", previous_response="r4")
        with self.assertRaises(InputError):
            inspect(self.data)
        self.rows[12].update(mode="history", previous_response=None)
        self.rows[6], self.rows[7] = self.rows[7], self.rows[6]
        self.assertEqual(inspect(self.data, True)["outcome"], "inconclusive")

    def test_distinct_events_and_input_references_at_their_limits(self):
        self.rows[12]["inputs"] = [f"missing-{i}" for i in range(64)]
        self.assertEqual(inspect(self.data)["outcome"], "inconclusive")
        self.rows[12]["inputs"].append("one-more")
        with self.assertRaisesRegex(InputError, "at most 64 references"):
            inspect(self.data)
        self.rows[12]["inputs"] = []
        for i in range(512 - len(self.rows)):
            self.add("turn", f"turn-{i}", mode="root", parent=None, previous_response=None, inputs=[])
        self.assertEqual(len(inspect(self.data)["timeline"]), 512)
        self.add("turn", "one-more", mode="root", parent=None, previous_response=None, inputs=[])
        with self.assertRaisesRegex(InputError, "1 to 512 session events"):
            inspect(self.data)

    def test_comparison_and_rendering_limits(self):
        for i in range(64):
            self.add("turn", f"stored-{i}", parent="T1", mode="stored", previous_response="r2", inputs=[])
            if i:
                self.add("turn", f"history-{i}", parent="T1", mode="history", previous_response=None, inputs=[])
        report = inspect(self.data)
        self.assertEqual(len(report["histories"]), 4096)
        self.assertLess(len(session_view.timeline(report)), 4 * 1024 * 1024)
        self.add("turn", "excess", parent="T1", mode="history", previous_response=None, inputs=[])
        with self.assertRaisesRegex(InputError, "Too many history comparisons"):
            inspect(self.data)
        report["histories"] *= 12
        with self.assertRaisesRegex(InputError, "Timeline exceeds the output limit"):
            session_view.timeline(report)

    def test_effect_cannot_precede_its_receipt(self):
        self.add("effect", "early-effect", execution="receipt-a", effect="side-a")
        self.rows.insert(8, self.rows.pop())
        with self.assertRaisesRegex(InputError, "effect cannot refer forward"):
            inspect(self.data)

    def test_unsupported_vocabulary_and_invalid_coverage_are_distinct(self):
        for i, key in ((0, "kind"), (0, "point"), (0, "mode"), (1, "via"), (3, "status")):
            with self.subTest(key=key):
                data = deepcopy(self.data)
                data["events"][i][key] = "unknown-value"
                with self.assertRaises(Unsupported):
                    inspect(data)
        for key in ("via", "status"):
            wanted = deepcopy(EXPECTED)
            wanted["attempts"][0][key] = "unknown-value"
            with self.assertRaises(Unsupported):
                session_data.expectations(json.dumps(wanted).encode())
        for limit in (True, 2):
            with self.assertRaises(Unsupported):
                session_data.expectations(json.dumps({**EXPECTED, "max_executions": limit}).encode())
        with self.assertRaises(InputError) as caught:
            inspect({**self.data, "coverage": "unknown-value"})
        self.assertNotIsInstance(caught.exception, Unsupported)

    def test_record_shape_refusals_are_specific(self):
        for i, key, value, message in (
            (12, "inputs", ["result-a", "result-a"], "Duplicate reference within one list"),
            (12, "previous_response", "r2", "Only a stored continuation"),
            (13, "previous", "two", "initial attempt cannot resume"),
            (2, "arguments", "x" * 8193, "at most 8192 characters"),
            (2, "id", "   ", "bounded, nonempty identifier"),
            (2, "function", "x" * 129, "bounded, nonempty identifier"),
        ):
            data = deepcopy(self.data)
            data["events"][i][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(InputError, message):
                inspect(data)
        self.rows[2].update(arguments="x" * 8192, function="y" * 128)
        self.assertEqual(inspect(self.data, True)["outcome"], "pass")

    def test_a_known_different_parent_conflicts_even_without_visible_inputs(self):
        self.rows.insert(0, {**self.rows[0], "id": "T0"})
        self.rows[13].update(parent="T0", inputs=None, mode="stored", previous_response="r2")
        self.assertEqual(inspect(self.data, True)["finding"],
                         {"reason": "unexpected_result_source", "event": 14, "previous": 2})

    def test_bounds_and_invalid_references(self):
        for part in ({"schema": "unknown"}, {"ruleset": "unknown"}, {"profile": "unknown"}):
            with self.assertRaises(Unsupported):
                inspect({**self.data, **part})
        with self.assertRaisesRegex(InputError, "Duplicate event identifier"):
            inspect({**self.data, "events": self.rows + [self.rows[-1]]})
        with self.assertRaisesRegex(InputError, "Missing or unexpected fields"):
            inspect({**self.data, "url": "private"})
        for field in ("extra", "removed"):
            data = deepcopy(self.data)
            if field == "extra":
                data["events"][-1]["extra"] = "value"
            else:
                del data["events"][-1]["status"]
            with self.subTest(field=field), self.assertRaisesRegex(InputError, "Missing or unexpected fields"):
                inspect(data)
        for index, key, value in [(0, "inputs", ["later"]), (4, "previous", "two"),
                                  (6, "index", False), (8, "attempt", "T1"),
                                  (12, "parent", "T2"), (12, "inputs", ["result-a"] * 65)]:
            with self.subTest(key=key):
                data = deepcopy(self.data)
                data["events"][index][key] = value
                with self.assertRaises(InputError):
                    inspect(data)
        for part in ({"attempts": []}, {"run": "anything"}):
            with self.assertRaises(InputError):
                session_data.expectations(json.dumps({**EXPECTED, **part}).encode())

    def test_every_identifier_stays_out_of_the_three_session_views(self):
        marker = "OAT-private-identifier-"
        self.add("effect", "effect-event", execution="receipt-a", effect="external-effect")
        wanted = deepcopy(EXPECTED)
        identifiers = {"id", "turn", "parent", "attempt", "previous", "response", "previous_response",
                       "call_id", "operation", "execution", "effect", "function", "arguments", "from", "to"}
        for row in self.rows + wanted["attempts"] + wanted["transfers"]:
            for key, value in row.items():
                if key in identifiers and value is not None:
                    row[key] = marker + value
                if key in ("inputs", "operations"):
                    row[key] = [marker + item for item in value]
        definition = session_data.expectations(json.dumps(wanted).encode())
        report = session_checks.analyze(json.dumps(self.data).encode(), definition)
        self.assertEqual(report["outcome"], "pass")
        self.assertEqual(report["operations"][0]["effect_evidence"], [18])
        for view in (json.dumps(report), session_view.describe(report), session_view.timeline(report).decode()):
            self.assertNotIn(marker, view)

    def test_static_timeline_matches_the_structural_graph(self):
        secret = '<script>private-secret</script>'
        self.rows[2]["function"] = secret
        self.rows[2]["arguments"] = secret
        self.rows[2]["id"] = secret
        self.rows[12]["inputs"].pop()
        report = inspect(self.data, True)
        markup = session_view.timeline(report).decode()
        parser = Links()
        parser.feed(markup)
        self.assertEqual(parser.events, {f"event-{i}" for i in range(1, len(self.rows) + 1)})
        self.assertLessEqual(parser.references, parser.events)
        for event in report["timeline"]:
            for link in event["links"]:
                for target in link["events"]:
                    self.assertIn(f"event-{target}", parser.references)
        self.assertIn('href="#event-13"', markup)
        self.assertIn('<dt>Deliveries</dt><dd><a href="#event-3">#3</a>', markup)
        self.assertIn('<dt>Distinct executions</dt><dd><a href="#event-9">#9</a>', markup)
        self.assertIn('<dt>Distinct effects</dt><dd>none observed</dd>', markup)
        self.assertIn("First conflict #13", session_view.describe(report))
        for value in (markup, json.dumps(report), session_view.describe(report)):
            self.assertNotIn("private-secret", value)
            self.assertNotIn("result-b", value)

    def test_absence_does_not_override_an_observed_conflict(self):
        self.data["coverage"] = "partial"
        self.rows.pop()
        self.assertEqual(inspect(self.data, True)["outcome"], "inconclusive")
        self.rows[6]["index"] = 0
        result = inspect(self.data, True)
        self.assertEqual(result["outcome"], "fail")
        self.assertEqual(result["finding"]["reason"], "slot_collision")
