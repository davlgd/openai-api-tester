from copy import deepcopy
import json
from pathlib import Path
import unittest

from jsonschema import Draft202012Validator

from examples.verify.convert import convert, render
from src import cases, expectations, verification
from src.recording import InputError, Unsupported

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples" / "verify"
EXPECTED = json.loads((DEMO / "expected.json").read_bytes())
REQUEST = json.loads((DEMO / "input.json").read_bytes())


def load(value):
    return expectations.load(json.dumps(value).encode())


def outcome(events, expected=EXPECTED):
    return verification.verify(load(expected), render(events))["outcome"]


class VerificationTests(unittest.TestCase):
    def test_pinned_definition(self):
        schema = json.loads((ROOT / "docs/schemas/expect-v1.json").read_bytes())
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema).validate(EXPECTED)
        for key in ("schema", "profile", "ruleset", "binding"):
            with self.assertRaises(Unsupported):
                load({**EXPECTED, key: "next"})
        required = EXPECTED["checks"]
        for checks in ([], required[:-1], [*required, "extra"], required[:-1] + [required[0]]):
            with self.assertRaises(Unsupported):
                load({**EXPECTED, "checks": checks})
        for bad in ({"checks": [[]]}, {"calls": []}, {"calls": [{}]},
                    {"calls": EXPECTED["calls"] * 33}, {"command": "none"}, {"$ref": "file"},
                    {"calls": [{"function": "echo", "arguments": "[]"}]},
                    {"calls": [{"function": "", "arguments": "{}"}]}):
            with self.assertRaises(InputError):
                load({**EXPECTED, **bad})

    def test_untyped_opening_does_not_establish_a_wrong_call_type(self):
        events = convert(REQUEST, "fixed")
        del events[1]["item"]["type"]
        result = verification.verify(load(EXPECTED), render(events))
        self.assertEqual(result["outcome"], "inconclusive")
        self.assertEqual(result["checks"]["mapping"]["reason"], "missing_call_identity")

    def test_argument_declaration_stands_on_its_own_after_an_untyped_opening(self):
        for key, check in (("name", "mapping"), ("arguments", "arguments")):
            events = convert(REQUEST, "fixed")
            del events[1]["item"]["type"]
            events[7][key] = "other"
            for end in (8, 9, len(events)):
                result = verification.verify(load(EXPECTED), render(events[:end]))
                row = result["checks"][check]
                self.assertEqual((row["outcome"], row["at"]["event"]), ("fail", 8))
            del events[7]["item_id"]
            self.assertEqual(outcome(events), "inconclusive")

    def test_bad_delta_after_untyped_opening_needs_a_known_prefix(self):
        events = convert(REQUEST, "fixed")
        del events[1]["item"]["type"]
        events[3]["delta"] = "other"
        for end in (4, 8, 9, len(events)):
            report = verification.verify(load(EXPECTED), render(events[:end]))
            row = report["checks"]["arguments"]
            self.assertEqual((row["reason"], row["at"]["event"]), ("wrong_fragments", 4))
        for value in (None, "prefix"):
            events[1]["item"]["arguments"] = value
            self.assertEqual(outcome(events), "inconclusive")
        del events[1]["item"]["arguments"]
        self.assertEqual(outcome(events), "inconclusive")
        events[1]["item"]["arguments"] = ""
        events[3]["sequence_number"] += 1
        self.assertEqual(outcome(events[:4]), "inconclusive")

    def test_failed_untyped_opening_already_contradicts_a_successful_call(self):
        for update, reason in [
            ({"status": "failed"}, "unfinished_call"),
            ({"error": {"message": "private"}}, "reported_failure"),
            ({"incomplete_details": {"reason": "private"}}, "reported_failure"),
        ]:
            rows = convert(REQUEST, "fixed")
            del rows[1]["item"]["type"]
            rows[1]["item"].update(update)
            for end in (2, 9, len(rows)):
                with self.subTest(update=update, end=end):
                    report = verification.verify(load(EXPECTED), render(rows[:end]))
                    check = report["checks"]["completed-output"]
                    self.assertEqual((report["outcome"], check["reason"], check["slot"], check["at"]["event"]),
                                     ("fail", reason, 0, 2))
                    self.assertNotIn("private", json.dumps(report))
            rows[8]["item"]["type"] = "message"
            report = verification.verify(load(EXPECTED), render(rows[:9]))
            self.assertEqual(report["checks"]["mapping"]["reason"], "unexpected_type")

    def test_matching_close_can_prove_failure_after_an_untyped_opening(self):
        for change, check, reason in [
            ({"name": "other"}, "mapping", "wrong_function"),
            ({"type": "message"}, "mapping", "unexpected_type"),
            ({"arguments": "{}"}, "arguments", "wrong_arguments"),
            ({"error": {"code": "invalid"}}, "completed-output", "reported_failure"),
            ({"status": "failed"}, "completed-output", "unfinished_call"),
        ]:
            events = convert(REQUEST, "fixed")
            del events[1]["item"]["type"]
            events[8]["item"].update(change)
            for end in (9, len(events)):
                result = verification.verify(load(EXPECTED), render(events[:end]))
                row = result["checks"][check]
                self.assertEqual((result["outcome"], row["reason"], row["at"]["event"]),
                                 ("fail", reason, 9))

    def test_worked_example(self):
        schema = json.loads((ROOT / "docs/schemas/verification-v1.json").read_bytes())
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        inspector = Draft202012Validator(json.loads((ROOT / "docs/schemas/report-v1.json").read_bytes()))
        archive = json.loads((DEMO / "archive.json").read_bytes())
        self.assertEqual(cases.replay(archive)["outcome"], "pass")
        for variant, status, reason in [
            ("collision", "fail", "index.collision"),
            ("lost", "fail", "wrong_call_count"),
            ("swapped", "fail", "wrong_fragments"),
            ("cut", "inconclusive", "missing_completion"),
            ("ambiguous", "inconclusive", "missing_call_identity"),
            ("final", "fail", "wrong_final_call"),
            ("fixed", "pass", "assembled_arguments_match"),
        ]:
            events = convert(REQUEST, variant)
            result = verification.verify(load(EXPECTED), render(events))
            validator.validate(result)
            inspector.validate(result["inspection"])
            if status == "pass":
                for invalid in [{"finding": {"rule": "item.reference"}}, {"gaps": ["missing_opening"]},
                                {"unevaluated": ["item.reference"]}, {"additional_conflicts": 1}]:
                    wrong = {**result, "inspection": {**result["inspection"], **invalid}}
                    self.assertFalse(validator.is_valid(wrong))
            if status != "pass":
                self.assertFalse(validator.is_valid({**result, "outcome": "pass"}))
            self.assertEqual(result["outcome"], status, variant)
            self.assertEqual(set(result["checks"]), set(expectations.CHECKS))
            self.assertIn(reason, [r["reason"] for r in result["checks"].values()])
            if status == "pass":
                self.assertEqual({row["outcome"] for row in result["checks"].values()}, {"pass"})

    def test_positive_mapping_and_equal_arguments(self):
        request = deepcopy(REQUEST)
        request["tasks"][1]["n"] = 1
        self.assertEqual(outcome(convert(request, "fixed")), "fail")
        equal = {**EXPECTED, "calls": EXPECTED["calls"][:1] * 2}
        self.assertEqual(outcome(convert(request, "fixed"), equal), "pass")
        self.assertEqual(outcome(convert(request, "swapped"), equal), "pass")
        request = deepcopy(REQUEST)
        for task in request["tasks"]:
            task["id"] += "-new"
        events = convert(request, "fixed")
        events[1], events[2] = events[2], events[1]
        for i, event in enumerate(events):
            event["sequence_number"] = i
        self.assertEqual(outcome(events), "pass")

    def test_candidate_metadata_cannot_change_obligations(self):
        events = convert(REQUEST, "lost")
        for event in events:
            event.update(expect={**EXPECTED, "calls": EXPECTED["calls"][:1]}, checks=[],
                         target="private", command="private", outcome="pass")
        result = verification.verify(load(EXPECTED), render(events))
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(result["outcome"], "fail")

    def test_required_evidence_and_independent_contradiction(self):
        events = convert(REQUEST, "fixed")
        self.assertEqual(outcome(events[:-1]), "inconclusive")
        self.assertEqual(outcome(events + events), "inconclusive")
        self.assertEqual(outcome(convert(REQUEST, "collision")[:3]), "fail")
        self.assertEqual(outcome(convert(REQUEST, "swapped")[:-1]), "fail")
        del events[3]["item_id"]
        self.assertEqual(outcome(events), "inconclusive")
        events[-1]["response"]["output"].pop()
        self.assertEqual(outcome(events), "fail")
        events = convert(REQUEST, "fixed")
        events[2]["item"]["call_id"] = events[1]["item"]["call_id"]
        self.assertEqual(outcome(events[:3]), "fail")
        events = convert(REQUEST, "fixed")
        events[1]["item"]["name"] = "different"
        self.assertEqual(outcome(events[:2]), "fail")

    def test_first_direct_evidence_of_a_mismatch_survives_later_gaps(self):
        swapped = convert(REQUEST, "swapped")
        result = verification.verify(load(EXPECTED), render(swapped))
        self.assertEqual(result["checks"]["arguments"]["at"]["event"], 6)
        events = convert(REQUEST, "fixed")
        del events[1]["item"]["name"]
        events[7]["name"] = "unexpected"
        result = verification.verify(load(EXPECTED), render(events[:8]))
        self.assertEqual(result["outcome"], "fail")
        self.assertEqual(result["checks"]["mapping"]["at"]["event"], 8)
        events = convert(REQUEST, "fixed")
        del events[1]["item"]["call_id"]
        events[8]["item"]["call_id"] = "call-B"
        result = verification.verify(load(EXPECTED), render(events[:9]))
        self.assertEqual(result["checks"]["mapping"]["reason"], "shared_call_id")
        self.assertEqual(result["checks"]["mapping"]["at"]["event"], 9)
        for i, key in [(7, None), (8, "item")]:
            events = convert(REQUEST, "fixed")
            row = events[i][key] if key else events[i]
            del row["arguments"]
            result = verification.verify(load(EXPECTED), render(events))
            self.assertEqual(result["checks"]["arguments"]["outcome"], "inconclusive")

    def test_mapping_keeps_the_first_observed_mismatch_across_slots(self):
        events = convert(REQUEST, "fixed")
        del events[1]["item"]["name"]
        events[2]["item"]["name"] = "wrong-B"
        events[7]["name"] = "wrong-A"
        for size in range(3, len(events) + 1):
            report = verification.verify(load(EXPECTED), render(events[:size]))
            mismatch = report["checks"]["mapping"]
            self.assertEqual((mismatch["reason"], mismatch["slot"], mismatch["at"]["event"]),
                             ("wrong_function", 1, 3))

    def test_late_type_cannot_move_a_mapping_failure_before_its_proof(self):
        events = convert(REQUEST, "fixed")
        del events[1]["item"]["type"]
        events[1]["item"]["name"] = "wrong-A"
        events[2]["item"]["name"] = "wrong-B"
        for size in range(3, len(events) + 1):
            report = verification.verify(load(EXPECTED), render(events[:size]))
            mismatch = report["checks"]["mapping"]
            self.assertEqual((mismatch["reason"], mismatch["slot"], mismatch["at"]["event"]),
                             ("wrong_function", 1, 3))

        events = convert(REQUEST, "fixed")
        del events[1]["item"]["type"]
        events[1]["item"]["call_id"] = events[2]["item"]["call_id"]
        self.assertEqual(outcome(events[:8]), "inconclusive")
        result = verification.verify(load(EXPECTED), render(events[:9]))
        mismatch = result["checks"]["mapping"]
        self.assertEqual((mismatch["reason"], mismatch["slot"], mismatch["at"]["event"]),
                         ("shared_call_id", 0, 9))

        for key, check in (("name", "mapping"), ("arguments", "arguments")):
            events = convert(REQUEST, "fixed")
            del events[1]["item"]["type"], events[8]["item"]["type"]
            events[8]["item"][key] = "changed"
            self.assertEqual(outcome(events[:-1]), "inconclusive")
            report = verification.verify(load(EXPECTED), render(events))
            self.assertEqual(report["checks"][check]["at"]["event"], len(events))

    def test_second_shared_id_can_precede_the_first_slots_identity(self):
        request = {"tasks": [*REQUEST["tasks"], {"id": "C", "n": 3}]}
        definition = {**EXPECTED, "calls": [*EXPECTED["calls"], EXPECTED["calls"][0]]}
        events = convert(request, "fixed")
        del events[1]["item"]["call_id"]
        events[2]["item"]["call_id"] = events[3]["item"]["call_id"] = "shared"
        next(e["item"] for e in events if e["type"] == "response.output_item.done")["call_id"] = "shared"
        result = verification.verify(load(definition), render(events))
        conflict = result["checks"]["mapping"]
        self.assertEqual((conflict["reason"], conflict["slot"], conflict["at"]["event"]),
                         ("shared_call_id", 2, 4))

    def test_short_fragments_are_decisive_at_argument_completion(self):
        for gap in ("unknown", "sequence", "unlinked"):
            for before in (False, True):
                for short in (False, True):
                    with self.subTest(gap=gap, before=before, short=short):
                        rows = convert(REQUEST, "fixed")
                        if short:
                            rows[5]["delta"] = rows[5]["delta"][:-1]
                        del rows[7]["arguments"]
                        pos = 7 if before else 8
                        if gap == "unknown":
                            rows.insert(pos, {"type": "response.future"})
                        if gap == "unlinked":
                            rows.insert(pos, {"type": "response.function_call_arguments.delta", "output_index": 0})
                        for n, row in enumerate(rows):
                            row["sequence_number"] = n + int(gap == "sequence" and n >= pos)
                        result = verification.verify(load(EXPECTED), render(rows))
                        arguments = result["checks"]["arguments"]
                        if short and not before:
                            self.assertEqual(arguments["outcome"], "fail")
                            self.assertEqual((arguments["reason"], arguments["at"]["event"]), ("wrong_fragments", 8))
                            self.assertEqual(result["outcome"], "fail")
                        else:
                            self.assertEqual(arguments["outcome"], "inconclusive")
                            self.assertEqual(result["outcome"], "inconclusive")

    def test_bad_prefix_is_decisive_only_when_fragments_are_known(self):
        for size in (4, 5, 6, 7):
            self.assertEqual(outcome(convert(REQUEST, "fixed")[:size]), "inconclusive")
        rows = convert(REQUEST, "swapped")[:6]
        result = verification.verify(load(EXPECTED), render(rows))
        self.assertEqual(result["outcome"], "fail")
        self.assertEqual(result["checks"]["arguments"]["at"]["event"], 6)
        rows[5]["sequence_number"] += 1
        self.assertEqual(outcome(rows), "inconclusive")
        rows = convert(REQUEST, "swapped")[:6]
        del rows[3]["item_id"]
        self.assertEqual(outcome(rows), "inconclusive")

    def test_unknown_initial_state_does_not_certify_an_ordered_conversion(self):
        for index, key, field, value in [(0, "response", "status", 2), (0, "response", "output", [{}]),
                                         (1, "item", "status", "completed"), (2, "item", "status", [])]:
            rows = convert(REQUEST, "fixed")
            rows[index][key][field] = value
            self.assertEqual(outcome(rows), "inconclusive")
            rows[-1]["response"]["output"].pop()
            self.assertEqual(outcome(rows), "fail")
        rows = convert(REQUEST, "fixed")
        del rows[0]["response"]["status"], rows[0]["response"]["output"], rows[1]["item"]["status"]
        self.assertEqual(outcome(rows), "pass")

    def test_inconsistent_completion_cannot_pass(self):
        for status, expected in (("in_progress", "fail"), ("incomplete", "fail"),
                                 ("unknown", "inconclusive"), (None, "inconclusive")):
            for index in (8, 11):
                events = convert(REQUEST, "fixed")
                obj = events[index]["item"] if index == 8 else events[index]["response"]["output"][0]
                obj["status"] = status
                self.assertEqual(outcome(events), expected)
        events = convert(REQUEST, "fixed")
        for status in ("failed", "in_progress", "queued"):
            events[-1]["response"]["status"] = status
            self.assertEqual(outcome(events), "fail")
        for row in (events[8]["item"], events[-1]["response"]["output"][0]):
            del row["status"]
        events[-1]["response"]["status"] = "completed"
        self.assertEqual(outcome(events), "pass")

    def test_reported_failures_block_completion(self):
        for key, value in (("error", {"code": "server_error", "message": "private"}),
                           ("incomplete_details", {"reason": "max_output_tokens"})):
            rows = convert(REQUEST, "fixed")
            rows[-1]["response"][key] = value
            result = verification.verify(load(EXPECTED), render(rows))
            self.assertEqual(result["outcome"], "fail")
            self.assertEqual(result["checks"]["completed-output"]["reason"], "reported_failure")
            self.assertNotIn("private", json.dumps(result))
            rows[-1]["response"][key] = None
            self.assertEqual(outcome(rows), "pass")
        for state, wanted in (("failed", "fail"), ("future", "inconclusive"), ("in_progress", "pass")):
            rows = convert(REQUEST, "fixed")
            rows.insert(1, {"type": "response.in_progress", "response": {
                "id": "trial", "status": state, "error": None, "incomplete_details": None}})
            for i, row in enumerate(rows):
                row["sequence_number"] = i
            self.assertEqual(outcome(rows), wanted)

    def test_item_failure_evidence_at_open_close_and_final_output(self):
        for key in ("error", "incomplete_details"):
            for value, expected in (({"reason": "private"}, "fail"), (None, "pass"),
                                    ({}, "inconclusive"), ("private", "inconclusive")):
                for event in (2, 9, 12):
                    with self.subTest(key=key, event=event, outcome=expected):
                        rows = convert(REQUEST, "fixed")
                        item = rows[event - 1]
                        fields = item["item"] if event != 12 else item["response"]["output"][0]
                        fields[key] = value
                        result = verification.verify(load(EXPECTED), render(rows))
                        self.assertEqual(result["outcome"], expected)
                        self.assertNotIn("private", json.dumps(result) + verification.describe(result))
                        if expected == "fail":
                            reason = result["checks"]["completed-output"]
                            self.assertEqual((reason["reason"], reason["slot"], reason["at"]["event"]),
                                             ("reported_failure", 0, event))
        rows = convert(REQUEST, "fixed")
        rows[1]["item"]["status"] = "failed"
        rows[8]["item"]["error"] = {"reason": "later"}
        first = verification.verify(load(EXPECTED), render(rows))["checks"]["completed-output"]
        self.assertEqual((first["reason"], first["at"]["event"]), ("unfinished_call", 2))

    def test_all_progress_snapshots_must_support_a_clean_start(self):
        for status in ("queued", "in_progress"):
            for output, verdict in (([], "pass"), ("broken", "inconclusive"), ([{}], "inconclusive")):
                rows = convert(REQUEST, "fixed")
                rows.insert(1, {"type": "response." + status, "response": {
                    "id": "trial", "status": status, "output": output}})
                for i, row in enumerate(rows):
                    row["sequence_number"] = i
                self.assertEqual(outcome(rows), verdict)
                rows[-1]["response"]["output"].pop()
                self.assertEqual(outcome(rows), "fail")

    def test_a_later_gap_cannot_repair_a_known_bad_prefix(self):
        for later in ({"sequence_number": 7}, {"type": "response.future"},
                      {"output_index": 0, "item_id": "item-A", "delta": None}):
            rows = convert(REQUEST, "swapped")[:6]
            rows.append({**convert(REQUEST, "fixed")[6], **later})
            result = verification.verify(load(EXPECTED), render(rows))
            self.assertEqual(result["outcome"], "fail")
            self.assertEqual(result["checks"]["arguments"]["at"]["event"], 6)
            self.assertEqual(result["checks"]["arguments"]["reason"], "wrong_fragments")

    def test_named_end_marker_is_limited_to_known_names(self):
        raw = render(convert(REQUEST, "fixed"))
        for name in (b"", b"message", b"error", b"done"):
            end = b"event: " + name + b"\ndata: [DONE]\n\n"
            result = verification.verify(load(EXPECTED), raw + end)
            self.assertEqual(result["outcome"], "inconclusive" if name == b"error" else "pass")

    def test_final_identities_must_match_each_opening(self):
        for key in ("id", "call_id"):
            rows = convert(REQUEST, "fixed")
            first, second = rows[-1]["response"]["output"]
            first[key], second[key] = second[key], first[key]
            result = verification.verify(load(EXPECTED), render(rows))
            self.assertEqual(result["outcome"], "fail")
            self.assertEqual(result["checks"]["completed-output"]["reason"], "wrong_final_identity")
        rows = convert(REQUEST, "fixed")
        del rows[1]["item"]["call_id"]
        result = verification.verify(load(EXPECTED), render(rows))
        self.assertEqual(result["checks"]["completed-output"]["outcome"], "inconclusive")

    def test_top_level_error_has_no_response_prerequisite(self):
        fixed = convert(REQUEST, "fixed")
        for before in ([], fixed[:6], fixed, fixed + fixed):
            error = {"type": "error", "code": "server_error", "message": "private"}
            result = verification.verify(load(EXPECTED), render([*before, error]))
            self.assertEqual(result["outcome"], "fail")
            row = result["checks"]["completed-output"]
            self.assertEqual(row["reason"], "reported_failure")
            self.assertEqual(row["at"]["event"], len(before) + 1)
            self.assertNotIn("private", json.dumps(result) + verification.describe(result))

    def test_missing_status_cannot_hide_final_contradictions(self):
        for state in (None, "future"):
            for variant, reason in (("lost", "wrong_call_count"), ("final", "wrong_final_call"),
                                    ("fixed", "unknown_final_fields")):
                rows = convert(REQUEST, variant)
                final = rows[-1]["response"]
                if state is None:
                    del final["status"]
                else:
                    final["status"] = state
                result = verification.verify(load(EXPECTED), render(rows))
                self.assertEqual(result["outcome"], "inconclusive" if variant == "fixed" else "fail")
                self.assertEqual(result["checks"]["completed-output"]["reason"], reason)
                self.assertIn("Limits: uncertain completion", verification.describe(result))

    def test_extra_or_non_call_items_and_duplicate_final_identity(self):
        for index, kind, reason in ((2, "function_call", "unexpected_slot"),
                                    (0, "message", "unexpected_type")):
            rows = convert(REQUEST, "fixed")[:3]
            extra = {**rows[1], "sequence_number": 3, "output_index": index,
                     "item": {**rows[1]["item"], "id": "extra", "type": kind, "call_id": "third"}}
            if kind == "message":
                rows = rows[:1]
                extra["sequence_number"] = 1
            result = verification.verify(load(EXPECTED), render([*rows, extra]))
            self.assertEqual(result["outcome"], "fail")
            self.assertEqual(result["checks"]["mapping"]["reason"], reason)
        for key in ("id", "call_id"):
            rows = convert(REQUEST, "fixed")
            first, second = rows[-1]["response"]["output"]
            second[key] = first[key]
            result = verification.verify(load(EXPECTED), render(rows))
            self.assertEqual(result["outcome"], "fail")
            self.assertEqual(result["checks"]["completed-output"]["reason"], "shared_final_identity")

    def test_first_mismatching_fragment_can_belong_to_the_second_call(self):
        rows = convert(REQUEST, "swapped")
        rows[5], rows[6] = rows[6], rows[5]
        for i, row in enumerate(rows):
            row["sequence_number"] = i
        result = verification.verify(load(EXPECTED), render(rows))
        self.assertEqual(result["checks"]["arguments"]["slot"], 1)
        self.assertEqual(result["checks"]["arguments"]["at"]["event"], 6)
        rows = convert(REQUEST, "fixed")
        rows[7]["arguments"] = "{}"
        result = verification.verify(load(EXPECTED), render(rows))
        self.assertEqual(result["checks"]["arguments"]["reason"], "wrong_arguments")

    def test_explicit_failure_without_a_matching_open_boundary(self):
        for kind in ("response.failed", "response.incomplete"):
            fixed = convert(REQUEST, "fixed")
            event = {"type": kind, "response": {"id": "trial"}, "sequence_number": 0}
            for before in ([], fixed[:6], fixed):
                result = verification.verify(load(EXPECTED), render([*before, event]))
                self.assertEqual(result["outcome"], "fail")
                row = result["checks"]["completed-output"]
                self.assertEqual(row["reason"], "reported_failure")
                self.assertEqual(row["at"]["event"], len(before) + 1)
            event["response"]["id"] = "elsewhere"
            self.assertEqual(outcome([*fixed, event]), "inconclusive")
            self.assertEqual(outcome([*fixed, *fixed, event]), "inconclusive")

    def test_completion_and_error_keep_the_earliest_failure(self):
        error = {"type": "error", "message": "private"}
        for offset, reason in ((-1, "reported_failure"), (7, "wrong_call_count")):
            rows = convert(REQUEST, "lost")
            rows.insert(offset, error)
            for i, row in enumerate(rows):
                row["sequence_number"] = i
            result = verification.verify(load(EXPECTED), render(rows))
            check = result["checks"]["completed-output"]
            self.assertEqual(check["reason"], reason)
            self.assertEqual(check["at"]["event"], 7)

    def test_failed_call_before_error_and_failed_response(self):
        rows = convert(REQUEST, "lost")[:6]
        rows[5]["item"]["status"] = "failed"
        rows += [{"type": "error", "sequence_number": 6, "message": "private"},
                 {"type": "response.failed", "sequence_number": 7,
                  "response": {"id": "trial", "status": "failed"}}]
        result = verification.verify(load(EXPECTED), render(rows))
        check = result["checks"]["completed-output"]
        self.assertEqual(check["reason"], "unfinished_call")
        self.assertEqual(check["at"]["event"], 6)

    def test_correct_fragment_prefix_stops_before_the_complete_value(self):
        rows = convert(REQUEST, "fixed")
        rows[5]["delta"] = "1"
        result = verification.verify(load(EXPECTED), render(rows))
        self.assertEqual(result["checks"]["arguments"]["reason"], "wrong_fragments")
        self.assertEqual(result["checks"]["arguments"]["at"]["event"], 8)

    def test_combined_output_cannot_exceed_the_event_limit(self):
        for character, count in (("x", 32), ("é", 16)):
            args = '{"n":"' + character * 8184 + '"}'
            self.assertEqual(len(args), 8192)
            call = {"function": "echo", "arguments": args}
            self.assertEqual(len(load({**EXPECTED, "calls": [call]})), 1)
            with self.assertRaisesRegex(InputError, "test definition cannot fit"):
                load({**EXPECTED, "calls": [call] * count})

    def test_incomplete_terminals_and_changed_references(self):
        for terminal in ("incomplete", "failed"):
            events = convert(REQUEST, "fixed")
            events[-1]["type"] = "response." + terminal
            events[-1]["response"]["status"] = terminal
            self.assertEqual(outcome(events), "fail")
        events = convert(REQUEST, "fixed")
        events[3]["item_id"] = "item-B"
        self.assertEqual(outcome(events), "fail")
        events = convert(REQUEST, "fixed")
        events[3]["delta"] = "changed"
        self.assertEqual(outcome(events), "fail")
        events = convert(REQUEST, "fixed")
        events[-1]["response"]["id"] = "other"
        self.assertEqual(outcome(events), "inconclusive")
