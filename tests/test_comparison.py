from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from jsonschema import Draft202012Validator

from src import chat, comparison as c, observations
from src.chat_samples import chunks, chat_wire
from src.cli import dispatch, parser, describe
from src.diagnostics import PROFILE
from src.recording import InputError, Unsupported
from src.samples import sample_events, wire


def response(events, point="server-output"):
    return c.inspect(wire(events), PROFILE, point)


def result(raw, method="final-object"):
    return {"schema": "oat.client/1", "version": "0.5.2", "method": method,
            "input_sha256": observations.link(raw), "outcome": "accepted",
            "observed": {"items": 2, "calls": 2} if method == "final-object" else {"events": 13}}


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.events = sample_events("control")
        self.base = response(self.events)
        self.client = result(self.base.raw)

    def test_consistent_rename_and_one_changed_reference(self):
        renamed = json.loads(json.dumps(self.events).replace('"A"', '"private-A"').replace(
            '"B"', '"private-B"').replace('"call_A"', '"private-call-A"').replace(
                '"call_B"', '"private-call-B"').replace("demo", "private-response"))
        for e in renamed:
            e["timestamp"] = 222
        right = response(renamed, "client-input")
        report = c.compare(self.base, right)
        self.assertIn("different_points", report["context"])
        self.assertEqual(report["outcome"], "pass")
        renamed[4]["item_id"] = "private-B"
        for reverse in [True, False]:
            args = (self.base, response(renamed))
            report = c.compare(*(args[::-1] if reverse else args))
            self.assertEqual(report["outcome"], "fail")
            diff = report["first_difference"]
            self.assertEqual(diff["kind"], "item.reference")
            self.assertEqual(diff["left"]["event"], 5)
            self.assertEqual(diff["right"]["event"], 5)
            self.assertNotIn("private", json.dumps(report))

    def test_index_only_change_needs_a_unique_continuation(self):
        for slot in (1, 5):
            events = deepcopy(self.events)
            events[4]["output_index"] = slot
            self.assert_difference(self.base, response(events), "item.reference", 5, 5)
            self.assertIsNone(c.compare(self.base, response(events[:-1]))["first_difference"])
        rows = chunks()
        continuation = rows[1]["choices"][0]["delta"]["tool_calls"][0]
        continuation["id"] = "call"
        good = c.inspect(chat_wire(rows), chat.PROFILE, "client-input")
        continuation["index"] = 1
        moved = c.inspect(chat_wire(rows), chat.PROFILE, "client-input")
        self.assert_difference(good, moved, "chat.reference", 2, 2)
        for ambiguous in (rows[:-1], deepcopy(rows)):
            if len(ambiguous) == len(rows):
                ambiguous[2]["choices"][0]["index"] = 1
            other = c.inspect(chat_wire(ambiguous), chat.PROFILE, "client-input")
            self.assertIsNone(c.compare(good, other)["first_difference"])

    def test_distinct_arguments_and_linked_calls(self):
        right = deepcopy(self.events)
        right[7]["delta"] = "3}"
        right[10]["arguments"] = right[11]["item"]["arguments"] = '{"n":3}'
        report = c.compare(self.base, response(right))
        self.assertEqual(report["first_difference"]["kind"], "arguments")
        self.assertEqual(report["first_difference"]["left"]["event"], 11)
        right = json.loads(json.dumps(self.events).replace("call_B", "call_A"))
        change = c.compare(self.base, response(right))
        self.assertEqual(change["first_difference"]["kind"], "call_linkage")
        self.assertIn("Earlier openings at events 3 and 3", c.describe(change))

    def test_ambiguous_alignment_avoids_guessing_by_event_number(self):
        events = deepcopy(self.events)
        events[4], events[5] = events[5], events[4]
        events[4]["item_id"] = "A"
        for number, item in enumerate(events):
            item["sequence_number"] = number
        self.assertEqual(response(events).report["outcome"], "fail")
        for a, b in ((self.base, response(events)), (response(events), self.base)):
            report = c.compare(a, b)
            self.assertEqual(report["outcome"], "inconclusive")
            self.assertIn("ambiguous_alignment", report["context"])
            self.assertIsNone(report["first_difference"])

    def test_first_change_can_precede_a_later_conflict(self):
        for other in (sample_events("collision"), deepcopy(self.events)):
            other[2]["item"]["name"] = "private-rename"
            results = c.compare(self.base, response(other))
            self.assertEqual(results["first_difference"]["kind"], "function_name")
            self.assertEqual(results["first_difference"]["left"]["event"], 3)
            self.assertIn("left bytes [", c.describe(results))
            self.assertNotIn("private-rename", c.describe(results))
        rows = chunks()
        left = c.inspect(chat_wire(rows), chat.PROFILE, "client-input")
        rows[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"] = "change"
        rows[1]["choices"][0]["delta"]["tool_calls"][0]["id"] = "broken"
        right = c.inspect(chat_wire(rows), chat.PROFILE, "client-input")
        self.assertEqual(c.compare(left, right)["first_difference"]["left"]["event"], 1)

    def test_context_disagreement(self):
        requests = ({"input": ["private"]}, {"input": "text"})
        for context, right, args in [
            ("different_request_shapes", self.base, {"requests": requests}),
            ("different_request_shapes", self.base, {"requests": ({"input": ["a"]}, {"input": ["a", "b"]})}),
            ("partial_capture", response(self.events[:-1]), {}),
            ("one_request_missing", self.base, {"requests": (None, {})}),
            ("different_profiles", c.inspect(chat_wire(chunks()), chat.PROFILE, "unknown"), {}),
        ]:
            report = c.compare(self.base, right, **args)
            self.assertEqual(report["outcome"], "inconclusive")
            self.assertIn(context, report["context"])
            self.assertNotIn("private", json.dumps(report))
        report = c.compare(self.base, self.base, requests=({"input": ["p"]}, {"input": ["q"]}))
        self.assertEqual(report["outcome"], "pass")

    def test_same_complete_conflict_is_a_match_without_certifying_the_stream(self):
        collision = response(sample_events("collision"))
        client = result(collision.raw)
        for pair in ((None, None), (client, client)):
            report = c.compare(collision, collision, clients=pair)
            self.assertEqual(report["outcome"], "pass")
            self.assertEqual(report["wire"], "equal")
            self.assertNotIn("ambiguous_alignment", report["context"])
            self.assertEqual([report[side]["outcome"] for side in ("left", "right")], ["fail", "fail"])
        cut = response(sample_events("collision")[:4])
        self.assertEqual(c.compare(cut, cut)["outcome"], "inconclusive")
        text = c.describe(c.compare(cut, cut))
        self.assertIn("Gaps · no_terminal", text)
        for side in ("left", "right"):
            self.assertIn(f"{side} | responses-sse/1 · responses/1", text)
        gap = sample_events("collision")
        del gap[0]["sequence_number"]
        item = response(gap)
        self.assertEqual(c.compare(item, item)["outcome"], "inconclusive")

    def test_incomplete_evidence_is_not_an_alignment_problem(self):
        rows = chunks()
        rows[2]["choices"][0]["finish_reason"] = "length"
        for item in (response(sample_events("cut")), response(sample_events("collision")[:4]),
                     c.inspect(chat_wire(rows), chat.PROFILE, "client-input")):
            report = c.compare(item, item)
            self.assertIn("insufficient_evidence", report["context"])
            self.assertNotIn("ambiguous_alignment", report["context"])
            self.assertIsNone(report["first_difference"])

    def test_json_request_numbers_are_distinct_from_booleans(self):
        left = {"settings": [{"temperature": 1}]}
        for right, verdict in [(0.7, "fail"), (True, "inconclusive")]:
            report = c.compare(self.base, response(sample_events("collision")),
                               requests=(left, {"settings": [{"temperature": right}]}))
            self.assertEqual(report["outcome"], verdict)
            self.assertEqual("different_request_shapes" in report["context"], type(right) is bool)

    def test_client_equivalence_partial_counts_and_independent_digests(self):
        for method in ("final-object", "raw-events"):
            record = result(self.base.raw, method)
            equal = c.compare(self.base, self.base, clients=(record, deepcopy(record)))
            self.assertEqual(equal["clients"]["status"], "equal")
            self.assertEqual(equal["outcome"], "pass")
            if method == "raw-events":
                self.assertEqual(equal["clients"]["compared"], ["outcome", "events"])
            partial = c.compare(self.base, self.base, clients=(record, {**record, "observed": {}}))
            self.assertEqual(partial["clients"]["status"], "partial")
            self.assertEqual(partial["outcome"], "inconclusive")
        other = deepcopy(self.events)
        other[0]["timestamp"] = 1
        right = response(other)
        record = {**result(right.raw), "outcome": "rejected"}
        answer = c.compare(self.base, right, clients=(self.client, record))
        self.assertEqual(answer["wire"], "equal")
        self.assertEqual(answer["outcome"], "inconclusive")
        self.assertTrue(all(answer["clients"][side]["linked"] for side in ("left", "right")))
        self.assertEqual(answer["clients"]["status"], "different_or_unlinked_input")

    def test_symmetry_when_two_changes_have_different_locations(self):
        single = [deepcopy(row) for row in self.events if row.get("output_index") != 1]
        single[-1]["response"]["output"].pop()
        for i, row in enumerate(single):
            row["sequence_number"] = i
        single[4]["delta"] = "2}"
        for item in (single[5], single[6]["item"], single[7]["response"]["output"][0]):
            item["arguments"] = '{"n":2}'
        short = response(single)
        self.assertEqual(short.report["outcome"], "pass")
        for a, b in ((self.base, short), (short, self.base)):
            first = c.compare(a, b)["first_difference"]
            self.assertEqual(first["kind"], "item_count")
            self.assertEqual({first[side]["event"] for side in ("left", "right")}, {4, 8})

    def test_unknown_method_or_outcome_prevents_client_agreement(self):
        for fields, expected in [({"method": "unknown", "observed": {}}, "incomparable_methods"),
                                 ({"outcome": "unknown"}, "partial")]:
            item = {**self.client, **fields}
            result = c.compare(self.base, self.base, clients=(item, item))
            self.assertEqual(result["clients"]["status"], expected)
            self.assertEqual(result["outcome"], "inconclusive")
            if expected == "partial":
                self.assertIn("outcome", result["clients"]["unobserved"])
        with self.assertRaises(Unsupported):
            c.compare(self.base, self.base, clients=({**self.client, "method": "future"}, None))

    def test_different_client_results_same_input(self):
        right = deepcopy(self.client)
        right.update(version="0.5.3", observed={"items": 1})
        report = c.compare(self.base, self.base, clients=(self.client, right))
        self.assertEqual(report["outcome"], "fail")
        self.assertEqual(report["wire"], "equal")
        self.assertEqual(report["clients"]["changed"], ["items"])
        self.assertEqual(report["clients"]["unobserved"], ["calls"])
        self.assertEqual(report["attribution"], "unknown")
        self.assertNotIn(self.client["input_sha256"], json.dumps(report))
        self.assertIn("items", c.describe(report))

    def test_missing_and_unlinked_observations(self):
        for other, expected in [(None, "missing_record"),
                                (result(self.base.raw, "raw-events"), "incomparable_methods"),
                                (result(b"unlinked"), "different_or_unlinked_input")]:
            report = c.compare(self.base, self.base, clients=(self.client, other))
            self.assertEqual(report["outcome"], "inconclusive")
            self.assertEqual(report["clients"]["status"], expected)
            self.assertFalse(report["clients"]["compared"])
        incomplete = response(self.events[:-1])
        clients = (result(incomplete.raw), result(incomplete.raw))
        report = c.compare(incomplete, incomplete, clients=clients)
        self.assertEqual(report["clients"]["status"], "unknown_boundaries")
        self.assertEqual(report["outcome"], "inconclusive")
        no_client = c.compare(self.base, self.base)
        self.assertIsNone(no_client["clients"]["left"])
        self.assertEqual(no_client["clients"]["status"], "unobserved")

    def test_reject_observation_fields(self):
        for update in ({"script": "private"}, {"url": "private"}, {"input_sha256": "bad"},
                       {"version": None}, {"outcome": "other"}, {"observed": {"calls": False}},
                       {"observed": {"events": 1}}, {"observed": []}):
            with self.assertRaises(InputError):
                c.compare(self.base, self.base, clients=(self.client, {**self.client, **update}))
        with self.assertRaises(Unsupported):
            observations.read_observation({**self.client, "schema": "future"}, self.base.raw)

    def test_chat_comparison(self):
        stream = chunks()
        stream[0]["choices"][0]["delta"].update(content="original prose")
        left = c.inspect(chat_wire(stream), chat.PROFILE, "client-input")
        stream[0]["choices"][0]["delta"].update(content="ignored prose")
        other = c.inspect(chat_wire(stream), chat.PROFILE, "client-input")
        self.assertEqual(c.compare(left, other)["outcome"], "pass")
        stream[1]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = "{}"
        right = c.inspect(chat_wire(stream), chat.PROFILE, "client-input")
        self.assertEqual(c.compare(left, right)["first_difference"]["kind"], "arguments")

    def test_channel_changes_are_structural_but_words_and_chunks_are_not(self):
        def answer(key, *parts):
            first = chunks()[0]
            rows = [{**first, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                    for delta, finish in [({"role": "assistant", "content": ""}, None),
                                          *(({key: text}, None) for text in parts), ({}, "stop")]]
            return c.inspect(chat_wire(rows), chat.PROFILE, "client-input")

        def message(kind, value, extra=None):
            data = self.events[:2]
            part = {"type": kind, "text" if kind == "output_text" else "refusal": value}
            item = {"type": "message", "id": "m", "role": "assistant", "content": []}
            final = {**item, "content": [part]}
            data.extend([{"type": "response.output_item.added", "output_index": 0, "item": item},
                         {"type": "response.content_part.added", "output_index": 0, "item_id": "m",
                          "content_index": 0, "part": part},
                         {"type": "response.output_item.done", "output_index": 0, "item": final},
                         {"type": "response.completed",
                          "response": {"id": "demo", "status": "completed", "output": [final]}}])
            if extra is not None:
                other = {**item, "id": "later"}
                data[-1:-1] = [{"type": "response.output_item." + ending, "output_index": extra,
                                "item": other} for ending in ("added", "done")]
                data[-1]["response"]["output"].append(other)
            for i, row in enumerate(data):
                row["sequence_number"] = i
            return response(data)

        for original, reworded, refusal, at in (
            (answer("content", "hi"), answer("content", "other", " words"), answer("refusal", "private"), 2),
            (message("output_text", "hi"), message("output_text", "other"), message("refusal", "private"), 4),
            (message("output_text", "hi", 1), message("output_text", "other", 1),
             message("refusal", "private", 0), 4)
        ):
            self.assertEqual(c.compare(original, reworded)["wire"], "equal")
            for left, right in ((original, refusal), (refusal, original)):
                report = c.compare(left, right)
                self.assertEqual(report["outcome"], "fail")
                self.assertEqual(report["first_difference"]["kind"], "output_kind")
                self.assertEqual(report["first_difference"]["left"]["event"], at)
                self.assertNotIn("private", json.dumps(report))

    def test_first_finished_choice_precedes_a_conflict_in_another_choice(self):
        stream = chunks()[:-1] + chunks()[:-1]
        for row in stream[3:]:
            row["choices"][0]["index"] = 1
        left = c.inspect(chat_wire(stream), chat.PROFILE, "client-input")
        stream[1]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = "{}"
        stream[4]["choices"][0]["delta"]["tool_calls"][0]["id"] = "new"
        right = c.inspect(chat_wire(stream), chat.PROFILE, "client-input")
        for a, b in ((left, right), (right, left)):
            first = c.compare(a, b)["first_difference"]
            self.assertEqual(first["kind"], "arguments")
            self.assertEqual(first["left"]["event"], 2)

    def test_call_linkage_requires_both_openings_in_observation_order(self):
        reverse = deepcopy(self.events)
        reverse[2], reverse[3] = reverse[3], reverse[2]
        for number, item in enumerate(reverse):
            item["sequence_number"] = number
        self.assertEqual(c.compare(self.base, response(reverse))["outcome"], "pass")
        reused = response(json.loads(json.dumps(reverse).replace("call_A", "call_B")))
        for other in (self.base, response(reverse)):
            for a, b in ((other, reused), (reused, other)):
                change = c.compare(a, b)["first_difference"]
                self.assertEqual(change["kind"], "call_linkage")
                for side in ("left", "right"):
                    self.assertEqual(change[side]["event"], 4)
                    self.assertEqual(change["earlier"][side]["event"], 3)

    def test_chat_call_linkage_within_and_across_choices(self):
        def stream(across, shared):
            rows = chunks()[:-1]
            other = deepcopy(rows)
            other[0]["choices"][0]["delta"]["tool_calls"][0]["id"] = "call" if shared else "second"
            if across:
                for row in other:
                    row["choices"][0]["index"] = 1
                rows.extend(other)
            else:
                extra = other[0]["choices"][0]
                del extra["delta"]["role"]
                extra["delta"]["tool_calls"][0]["index"] = 1
                rows.insert(2, other[0])
            return c.inspect(chat_wire(rows), chat.PROFILE, "client-input")

        for across in (True, False):
            a, b = stream(across, False), stream(across, True)
            self.assertEqual(a.report["outcome"], "pass")
            self.assertEqual(b.report["outcome"], "pass" if across else "fail")
            for left, right in ((a, b), (b, a)):
                result = c.compare(left, right)
                self.assertEqual(result["outcome"], "fail")
                diff = result["first_difference"]
                self.assertEqual(diff["kind"], "call_linkage")
                for side in ("left", "right"):
                    self.assertEqual(diff["earlier"][side]["event"], 1)
                    self.assertEqual(diff[side]["event"], 4 if across else 3)

    def test_cross_response_linkage_and_response_count(self):
        renamed = json.loads(json.dumps(self.events).replace("call_A", "new").replace("demo", "next"))
        shared = response(self.events + self.events)
        distinct = response(self.events + renamed)
        self.assert_difference(shared, distinct, "call_linkage", 16, 16)
        self.assert_difference(self.base, shared, "response_count", 13, 14)
        first = c.compare(distinct, shared)["first_difference"]
        self.assertEqual(first["earlier"]["left"]["event"], 3)
        self.assertEqual(first["earlier"]["right"]["event"], 3)

    def assert_difference(self, a, b, kind, le, re):
        for left, right, x, y in ((a, b, le, re), (b, a, re, le)):
            result = c.compare(left, right)
            self.assertEqual(result["wire"], "different")
            change = result["first_difference"]
            self.assertEqual(change["kind"], kind)
            self.assertEqual(change["left"]["event"], x)
            self.assertEqual(change["right"]["event"], y)

    def test_structural_counts_and_replacement_item_kind(self):
        rows = [deepcopy(e) for e in self.events if e.get("output_index") in (0, None)]
        rows[-1]["response"]["output"].pop()
        for i, row in enumerate(rows):
            row["sequence_number"] = i
        item = {"type": "reasoning", "id": "r"}
        reasoning = [*rows[:2], {"type": "response.output_item.added", "output_index": 0, "item": item},
                     {"type": "response.output_item.done", "output_index": 0, "item": item},
                     {"type": "response.completed",
                      "response": {"id": "demo", "status": "completed", "output": [item]}}]
        for i, row in enumerate(reasoning):
            row["sequence_number"] = i
        self.assert_difference(response(rows), response(reasoning), "item_kind", 3, 3)
        extra = chunks()
        for event in extra[:-1]:
            event["choices"].append({**event["choices"][0], "index": 1})
        original = c.inspect(chat_wire(chunks()), chat.PROFILE, "client-input")
        self.assert_difference(original, c.inspect(chat_wire(extra), chat.PROFILE, "client-input"),
                               "choice_index", 5, 1)
        extra = chunks()
        extra[1]["choices"][0]["delta"]["tool_calls"].append(
            {"index": 1, "id": "extra", "type": "function", "function": {"name": "echo", "arguments": "{}"}})
        self.assert_difference(original, c.inspect(chat_wire(extra), chat.PROFILE, "client-input"),
                               "call_index", 3, 2)

    def test_tool_index_collision_has_a_new_opening_on_the_passing_side(self):
        rows = chunks()
        other = rows[1]["choices"][0]["delta"]["tool_calls"][0]
        other.update(index=1, id="other", type="function")
        other["function"]["name"] = "echo"
        original = c.inspect(chat_wire(rows), chat.PROFILE, "client-input")
        other["index"] = 0
        changed = c.inspect(chat_wire(rows), chat.PROFILE, "client-input")
        self.assert_difference(original, changed, "chat.reference", 2, 2)

    def test_chat_gaps_cannot_create_missing_calls_channels_or_arguments(self):
        for gap in ("unknown_tool_shape", "unknown_arguments", "invalid_text"):
            rows = chunks()
            rows[0]["choices"][0]["delta"]["content"] = "words"
            good = c.inspect(chat_wire(rows), chat.PROFILE, "client-input")
            if gap == "unknown_tool_shape":
                for row in rows[:2]:
                    row["choices"][0]["delta"]["tool_calls"][0]["extra"] = True
            elif gap == "invalid_text":
                rows[0]["choices"][0]["delta"]["content"] = {}
            else:
                rows[1]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = 42
            bad = c.inspect(chat_wire(rows) + b"data: [DONE]\n\n", chat.PROFILE, "client-input")
            self.assertEqual(bad.report["finding"]["rule"], "chat.boundary")
            self.assertIn(gap, bad.report["gaps"])
            for left, right in ((good, bad), (bad, good)):
                report = c.compare(left, right)
                self.assertEqual(report["outcome"], "inconclusive")
                self.assertIsNone(report["first_difference"])

    def test_unknown_message_part_cannot_mask_later_collision(self):
        initial = {"id": "m", "type": "message", "content": []}
        final = {**initial, "content": [{"type": "output_text", "text": "words"}]}
        next_item = {**initial, "id": "n"}
        rows = [*self.events[:2],
                {"type": "response.output_item.added", "output_index": 0, "item": initial},
                {"type": "response.output_item.done", "output_index": 0, "item": final},
                {"type": "response.output_item.added", "output_index": 1, "item": next_item},
                {"type": "response.output_item.done", "output_index": 1, "item": next_item},
                {"type": "response.completed",
                 "response": {"id": "demo", "status": "completed", "output": [final, next_item]}}]
        for n, row in enumerate(rows):
            row["sequence_number"] = n
        original = response(rows)
        rows[4]["output_index"] = 0
        del final["content"]
        self.assert_difference(original, response(rows), "index.collision", 5, 5)
        final["content"] = [{"type": "future"}]
        self.assert_difference(original, response(rows), "index.collision", 5, 5)

    def test_late_gaps_preserve_known_differences_in_both_profiles(self):
        first = {"id": "m", "type": "message", "content": []}
        second = {**first, "id": "n"}
        part = {"type": "output_text", "text": "words"}
        complete = {**first, "content": [part]}
        rows = [*self.events[:2],
                {"type": "response.output_item.added", "output_index": 0, "item": first},
                {"type": "response.content_part.added", "output_index": 0, "item_id": "m",
                 "content_index": 0, "part": part},
                {"type": "response.output_item.done", "output_index": 0, "item": complete},
                {"type": "response.output_item.added", "output_index": 1, "item": second},
                {"type": "response.output_item.done", "output_index": 1, "item": second},
                {"type": "response.completed",
                 "response": {"id": "demo", "status": "completed", "output": [complete, second]}}]
        for n, row in enumerate(rows):
            row["sequence_number"] = n
        good = response(rows)
        part.update(type="refusal", refusal=part.pop("text"))
        rows[5]["output_index"] = 0
        rows[-1]["response"]["output"][0] = {"id": "m", "type": "message"}
        self.assert_difference(good, response(rows), "output_kind", 4, 4)

        rows = chunks()[:-1] + chunks()[:-1]
        for event in rows[3:]:
            event["choices"][0]["index"] = 1
        good = c.inspect(chat_wire(rows), chat.PROFILE, "client-input")
        rows[1]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = "{}"
        rows[4]["choices"][0]["delta"]["tool_calls"][0]["id"] = "other"
        rows.append({**rows[0], "choices": [{"index": 0, "delta": None}]})
        bad = c.inspect(chat_wire(rows), chat.PROFILE, "client-input")
        self.assert_difference(good, bad, "arguments", 2, 2)

    def test_finish_reason_before_a_later_chat_conflict(self):
        rows = chunks()[:-1] + chunks()[:-1]
        for event in rows[:3]:
            event["choices"][0]["delta"].pop("tool_calls", None)
        rows[2]["choices"][0]["finish_reason"] = "stop"
        for event in rows[3:]:
            event["choices"][0]["index"] = 1
        good = c.inspect(chat_wire(rows), chat.PROFILE, "client-input")
        rows[2]["choices"][0]["finish_reason"] = "length"
        rows[4]["choices"][0]["delta"]["tool_calls"][0]["id"] = "other"
        bad = c.inspect(chat_wire(rows), chat.PROFILE, "client-input")
        self.assert_difference(good, bad, "finish_reason", 3, 3)

    def test_published_schemas(self):
        def schema(key):
            path = Path(__file__).resolve().parents[1] / "docs" / "schemas" / (key + "-v1.json")
            data = json.loads(path.read_text())
            Draft202012Validator.check_schema(data)
            return Draft202012Validator(data)

        schema("client").validate(self.client)
        candidate = c.inspect(chat_wire(chunks()), chat.PROFILE, "unknown")
        compare = schema("comparison")
        shared = response(json.loads(json.dumps(self.events).replace("call_A", "call_B")))
        for other in (candidate, self.base, shared, response(sample_events("collision"))):
            report = c.compare(self.base, other, clients=(self.client, None))
            compare.validate(report)
        schema("report").validate(candidate.report)
        rules = schema("rules")
        table = dispatch(parser().parse_args(["rules", "--profile", chat.PROFILE]))
        rules.validate(table)
        table["profile"] = PROFILE
        self.assertFalse(rules.is_valid(table))

    def test_cli_shape_and_right_profile_selection(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            source = path / "input"
            source.write_bytes(self.base.raw)
            for name, value in [("left", {"input": "text"}), ("right", {"input": []}), ("client", self.client)]:
                (path / name).write_text(json.dumps(value))
            args = ["compare", str(source), str(source), "--left-request", str(path / "left"),
                    "--right-request", str(path / "right"), "--right-client", str(path / "client")]
            report = dispatch(parser().parse_args(args))
            self.assertIn("different_request_shapes", report["context"])
            self.assertTrue(report["clients"]["right"]["linked"])
            self.assertIsNone(report["clients"]["left"])
            other = path / "chat"
            other.write_bytes(chat_wire(chunks()))
            mixed = ["compare", str(source), str(other), "--right-profile", chat.PROFILE]
            self.assertIn("different_profiles", dispatch(parser().parse_args(mixed))["context"])
            with self.assertRaisesRegex(Unsupported, "inspect or compare"):
                dispatch(parser().parse_args(["report", str(other)]))

    def test_cli_accepts_sidecars(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            source, observation = path / "input", path / "result"
            source.write_bytes(self.base.raw)
            observation.write_text(json.dumps(self.client))
            args = parser().parse_args(["compare", str(source), str(source),
                                        "--left-client", str(observation)])
            report = dispatch(args)
            self.assertEqual(report["clients"]["status"], "missing_record")
            self.assertIn("missing_record", describe(report))
            args.left = args.right = "-"
            with self.assertRaises(InputError):
                dispatch(args)
