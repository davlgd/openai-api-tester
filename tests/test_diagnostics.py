from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from src import cases
from src.diagnostics import RULES, analyze
from src.recording import InputError, Unsupported, document, parse
from src.samples import sample_events, wire


def inspect(events, suffix=b""):
    return analyze(parse([wire(events), suffix]), "client-input")


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.events = sample_events("control")

    def test_interleaving_and_response_boundaries(self):
        for events in [self.events, self.events * 2]:
            result = inspect(events)
            self.assertEqual(result.report["outcome"], "pass")
            for response in result.responses:
                for slot in (0, 1):
                    self.assertEqual(response.items[slot].fragments, ['{"n":', "1}"])
        self.assertEqual(inspect(self.events, b"data: [DONE]\n\n").report["capture"]["end"], "observed")
        for events in (self.events[:3] + self.events, self.events[2:], self.events[:1],
                       self.events + [{"type": "future.kind"}], []):
            self.assertEqual(inspect(events).report["outcome"], "inconclusive")

    def test_all_rules(self):
        mutations = {
            "index.collision": (3, {"output_index": 0}, 3, 4),
            "item.reference": (4, {"item_id": "B"}, 3, 5),
            "item.lifecycle": (9, {"type": "response.function_call_arguments.delta",
                                   "item_id": "A", "delta": ""}, 9, 10),
            "arguments.value": (6, {"delta": "2}"}, 5, 9),
            "output.final": (-1, {"response": {"id": "demo", "status": "completed", "output": []}}, 10, 13),
        }
        self.assertEqual(set(mutations), set(RULES))
        for rule, (i, update, prior, at) in mutations.items():
            with self.subTest(rule=rule):
                events = deepcopy(self.events)
                events[i].update(update)
                report = inspect(events).report
                self.assertEqual(report["outcome"], "fail")
                finding = report["finding"]
                self.assertEqual(finding["rule"], rule)
                self.assertEqual(finding["previous"]["event"], prior)
                self.assertEqual(finding["at"]["event"], at)
                for key in ("at", "previous"):
                    span = finding[key]
                    self.assertEqual(wire(events)[span["start"]:span["end"]],
                                     wire([events[span["event"] - 1]]))
                self.assertEqual(inspect(events[:at - 1]).report["outcome"], "inconclusive")
                self.assertEqual(inspect(self.events).report["outcome"], "pass")

    def test_item_identity(self):
        events = deepcopy(self.events)
        events[3]["item"]["id"] = "A"
        self.assertEqual(inspect(events).report["finding"]["rule"], "item.reference")
        for key in ("arguments", "call_id", "id", "name", "type"):
            events = deepcopy(self.events)
            output = deepcopy(events[-1]["response"]["output"])
            output[1][key] = "changed"
            events[-1]["response"]["output"] = output
            self.assertEqual(inspect(events).report["finding"]["rule"], "output.final")

    def test_uncertainty(self):
        for field in ("item_id", "output_index", "delta"):
            events = deepcopy(self.events)
            events[4].pop(field)
            report = inspect(events).report
            self.assertEqual(report["outcome"], "inconclusive")
        for i, gap in [(8, "incomplete_arguments"), (9, "missing_item_completion"), (12, "no_terminal")]:
            events = deepcopy(self.events)
            events.pop(i)
            for number, event in enumerate(events):
                event["sequence_number"] = number
            report = inspect(events).report
            self.assertEqual(report["outcome"], "inconclusive")
            self.assertIn(gap, report["gaps"])
            self.assertNotIn("sequence_gap", report["gaps"])
        events = deepcopy(self.events)
        events[-1]["response"]["id"] = "other"
        self.assertEqual(inspect(events).report["outcome"], "inconclusive")

    def test_identity_gaps_and_observed_changes(self):
        for event, path in [(2, "item"), (8, None), (9, "item"), (12, "response")]:
            for replacement, outcome in [(None, "inconclusive"), ("other", "fail")]:
                events = deepcopy(self.events)
                events[-1] = deepcopy(events[-1])
                target = events[event] if not path else events[event][path]
                if path == "response":
                    target = target["output"][0]
                if replacement:
                    target["name"] = replacement
                else:
                    target.pop("name")
                    if event == 8:
                        outcome = "pass"  # The arguments completion may omit the function name.
                self.assertEqual(inspect(events).report["outcome"], outcome)
        events = deepcopy(self.events)
        events[2]["item"].pop("name")
        events[8]["name"] = "other"
        finding = inspect(events).report["finding"]
        self.assertEqual(finding["previous"]["event"], 9)
        self.assertEqual(finding["at"]["event"], 10)

    def test_missing_delta_is_not_a_proven_argument_difference(self):
        events = deepcopy(self.events)
        events.pop(6)
        report = inspect(events).report
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertIn("sequence_gap", report["gaps"])
        events[7]["arguments"] = "changed"
        self.assertEqual(inspect(events).report["finding"]["rule"], "arguments.value")
        for event in self.events:
            del event["sequence_number"]
        self.assertEqual(inspect(self.events).report["outcome"], "pass")

    def test_independent_arguments_and_unfinished_calls(self):
        for field in ("item_id", "output_index"):
            events = deepcopy(self.events)
            events[4].pop(field)
            events[7]["delta"] = "3}"
            finding = inspect(events).report["finding"]
            self.assertEqual(finding["rule"], "arguments.value")
            self.assertEqual(finding["at"]["event"], 11)
        for status in ("failed", "incomplete"):
            events = self.events[:5] + [{"type": "response." + status, "sequence_number": 5,
                                        "response": {"status": status, "id": "demo"}}]
            self.assertEqual(inspect(events).report["unevaluated"],
                             ["arguments.value", "item.lifecycle", "output.final"])

    def test_delta_before_opening_is_incomplete_evidence(self):
        for missing in [(), ("item_id",), ("output_index",), ("item_id", "output_index")]:
            events = deepcopy(self.events)
            early = events.pop(4)
            for key in missing:
                del early[key]
            events.insert(2, early)
            for n, event in enumerate(events):
                event["sequence_number"] = n
            result = inspect(events).report
            self.assertEqual(result["outcome"], "inconclusive")
            self.assertIsNone(result["finding"])
            self.assertIn("missing_item_reference" if missing else "missing_opening", result["gaps"])
            self.assertNotIn("sequence_gap", result["gaps"])
            events[8]["arguments"] = "different"
            self.assertEqual(inspect(events).report["finding"]["rule"], "arguments.value")

    def test_explicit_evidence_gaps(self):
        for n, path, key, value, gap in [
            (1, (), "type", "future.event", "unknown_event"),
            (1, (), "type", "", "missing_event_type"),
            (0, ("response",), "id", None, "unknown_response"),
            (2, (), "item", None, "missing_item"),
            (2, ("item",), "type", None, "missing_item_type"),
            (2, ("item",), "arguments", "unseen", "initial_arguments"),
            (12, ("response",), "status", None, "uncertain_completion"),
            (12, ("response",), "output", None, "missing_output"),
            (12, ("response", "output"), 1, None, "missing_final_item"),
        ]:
            with self.subTest(gap=gap):
                events = deepcopy(self.events)
                target = events[n]
                for step in path:
                    target = target[step]
                target[key] = value
                result = inspect(events).report
                self.assertEqual(result["outcome"], "inconclusive")
                self.assertIn(gap, result["gaps"])
                self.assertNotIn("sequence_gap", result["gaps"])

    def test_missing_item_type_preserves_the_observed_index_and_identity(self):
        for missing in (2, 3):
            events = sample_events("collision")
            del events[missing]["item"]["type"]
            for count in (4, len(events)):
                result = inspect(events[:count])
                finding = result.report["finding"]
                self.assertEqual((finding["rule"], finding["previous"]["event"], finding["at"]["event"]),
                                 ("index.collision", 3, 4))
                with self.assertRaises(Unsupported):
                    cases.export_case(result)
        events = deepcopy(self.events)
        events[2]["item"]["type"] = []
        self.assertEqual(inspect(events).report["outcome"], "inconclusive")
        events[3]["item"]["id"] = events[2]["item"]["id"]
        self.assertEqual(inspect(events).report["finding"]["rule"], "item.reference")
        events = sample_events("collision")[:4]
        del events[2]["item"]["type"]
        events[3]["sequence_number"] += 1
        self.assertIn("unknown_boundary", inspect(events).report["gaps"])

    def test_sequence_restart_cannot_prove_collision_across_responses(self):
        for hide_previous in (True, False):
            events = deepcopy(self.events[:4])
            if hide_previous:
                events.append({"type": "response.in_progress", "response": {"id": "demo"}})
            for letter, opening in zip(("C", "D"), deepcopy(self.events[2:4])):
                opening["item"]["id"] = letter
                events.append(opening)
            result = inspect(events)
            self.assertEqual(result.report["outcome"], "inconclusive")
            self.assertIn("unknown_boundary", result.report["gaps"])
            with self.assertRaises(Unsupported):
                cases.export_case(result)
        events = sample_events("collision")
        events[3]["sequence_number"] = 2
        result = inspect(events)
        self.assertEqual(result.report["outcome"], "inconclusive")
        self.assertIn("unknown_boundary", result.report["gaps"])
        with self.assertRaises(Unsupported):
            cases.export_case(result)
        events[3]["item"] = events[2]["item"].copy()
        self.assertEqual(inspect(events).report["finding"]["rule"], "item.lifecycle")

    def test_forward_gap_before_opening_suspends_fragment_inference(self):
        for start in [1, 2]:
            events = deepcopy(self.events)
            for event in events[start:]:
                event["sequence_number"] += 1
            events[4]["delta"] = ""
            self.assertEqual(inspect(events).report["outcome"], "inconclusive")
            events[8]["arguments"] = "changed"
            self.assertEqual(inspect(events).report["finding"]["rule"], "arguments.value")

    def test_duplicate_open_and_close(self):
        for n in (2, 9):
            events = deepcopy(self.events)
            events.insert(n + 1, deepcopy(events[n]))
            for i, event in enumerate(events):
                event["sequence_number"] = i
            finding = inspect(events).report["finding"]
            self.assertEqual(finding["rule"], "item.lifecycle")
            self.assertEqual(finding["previous"]["event"], n + 1)
            self.assertEqual(finding["at"]["event"], n + 2)

    def test_unknown_final_items_and_arguments(self):
        events = [deepcopy(e) for e in self.events if e.get("output_index") != 1]
        for n, event in enumerate(events):
            event["sequence_number"] = n
        report = inspect(events).report
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["gaps"], ["missing_opening"])
        events = deepcopy(self.events)
        events[8].pop("arguments")
        self.assertIn("missing_arguments", inspect(events).report["gaps"])
        events[-1] = deepcopy(events[-1])
        events[-1]["response"]["output"][0].pop("arguments")
        self.assertIn("unknown_final_arguments", inspect(events).report["gaps"])

    def test_misdirected_fragments(self):
        for kind in ("response.output_text.delta", "response.reasoning_text.delta"):
            events = deepcopy(self.events)
            events[4]["type"] = kind
            self.assertEqual(inspect(events).report["finding"]["rule"], "item.reference")
        events = deepcopy(self.events)
        events[2]["item"]["type"] = "message"
        self.assertEqual(inspect(events).report["finding"]["rule"], "item.reference")

    def test_unknown_fragment_and_changed_index(self):
        for kind in ("", "future.event"):
            events = deepcopy(self.events)
            events[4]["type"] = kind
            result = inspect(events).report
            self.assertEqual(result["outcome"], "inconclusive")
            self.assertIsNone(result["finding"])
        self.events[4]["output_index"] = 5
        finding = inspect(self.events).report["finding"]
        self.assertEqual(finding["rule"], "item.reference")
        self.assertEqual(finding["previous"]["event"], 3)
        self.assertEqual(finding["at"]["event"], 5)

    def test_before_numbering_starts_nulls_do_not_hide_an_observed_collision(self):
        for value in (None, False, -1):
            events = sample_events("collision")
            for event in events:
                event["sequence_number"] = value
            result = inspect(events)
            self.assertIn("sequence_gap", result.report["gaps"])
            self.assertNotIn("unknown_boundary", result.report["gaps"])
            self.assertEqual(result.report["outcome"], "fail")
            self.assertEqual(result.report["finding"]["at"]["event"], 4)
            self.assertEqual(cases.export_case(result)["expect"]["rule"], "index.collision")

    def test_numbering_starts_mid_response(self):
        events = sample_events("collision")[:4]
        for event in events[:3]:
            del event["sequence_number"]
        report = inspect(events).report
        self.assertIn("unknown_boundary", report["gaps"])
        self.assertEqual(report["outcome"], "inconclusive")
        events.insert(3, {**events[1], "sequence_number": 2})
        self.assertEqual(inspect(events).report["finding"]["rule"], "index.collision")

    def test_forward_gap_can_hide_the_start_of_another_response(self):
        events = sample_events("collision")[:4]
        events[3]["sequence_number"] = 5
        result = inspect(events)
        self.assertIn("unknown_boundary", result.report["gaps"])
        self.assertEqual(result.report["outcome"], "inconclusive")
        self.assertEqual(result.report["unevaluated"], sorted(RULES))
        with self.assertRaises(Unsupported):
            cases.export_case(result)
        progress = {**events[1], "sequence_number": 4}
        events.insert(3, progress)
        self.assertEqual(inspect(events).report["finding"]["rule"], "index.collision")
        events = sample_events("control")
        events.pop(6)
        self.assertEqual(inspect(events).report["unevaluated"], sorted(RULES))

    def test_numbered_openings_surround_an_unnumbered_event(self):
        for ping in ({"type": "ping"}, {"type": "ping", "sequence_number": False}):
            events = sample_events("collision")[:4]
            events.insert(3, ping)
            result = inspect(events)
            self.assertEqual(result.report["finding"]["rule"], "index.collision")
            self.assertEqual(cases.export_case(result)["expect"]["rule"], "index.collision")
            events[4].pop("sequence_number")
            self.assertEqual(inspect(events).report["outcome"], "inconclusive")
        events = sample_events("collision")[:4]
        events[3].pop("sequence_number")
        self.assertIn("unknown_boundary", inspect(events).report["gaps"])
        events = sample_events("collision")[:4]
        events[3]["sequence_number"] = 6
        events[3:3] = [{"type": "ping", "sequence_number": 5}, {"type": "ping"}]
        self.assertIn("unknown_boundary", inspect(events).report["gaps"])

    def test_unobserved_argument_and_item_completion(self):
        del self.events[8:10]
        for n, event in enumerate(self.events):
            event["sequence_number"] = n
        self.assertEqual(inspect(self.events).report["unevaluated"],
                         ["arguments.value", "item.lifecycle", "output.final"])

    def test_unknown_items_and_message_parts_block_success(self):
        text = {"type": "output_text", "text": "words"}
        refusal = {"type": "refusal", "refusal": "no"}

        def stream(kind, closed, final):
            item = {"type": kind, "id": "message"}
            rows = deepcopy(self.events[:2])
            rows.extend([{"type": "response.output_item.added", "output_index": 0, "item": item},
                         {"type": "response.output_item.done", "output_index": 0, "item": {**item, **closed}},
                         {"type": "response.completed",
                          "response": {"id": "demo", "status": "completed", "output": [{**item, **final}]}}])
            for i, row in enumerate(rows):
                row["sequence_number"] = i
            return inspect(rows).report

        visible = {"content": [text]}
        self.assertEqual(stream("message", visible, visible)["outcome"], "pass")
        for kind, closed, final, reason in [
            ("custom_tool_call", {}, {}, "unknown_item_kind"),
            ("message", {}, {}, "missing_message_content"),
            ("message", {"content": []}, visible, "uncertain_message_part"),
            ("message", visible, {"content": []}, "uncertain_message_part"),
            ("message", visible, {"content": [refusal]}, "uncertain_message_part"),
            ("message", {"content": [{"type": "unknown"}]}, visible, "unknown_message_part"),
        ]:
            result = stream(kind, closed, final)
            self.assertIn(reason, result["gaps"])
            self.assertEqual(result["outcome"], "inconclusive")

    def test_late_type_checks_the_first_incompatible_channel(self):
        def result(channels, kind, *, final=False, early=False):
            events = self.events[:2]
            opening = {"id": "m", "type": kind} if early else {"id": "m"}
            events.append({"type": "response.output_item.added", "output_index": 0, "item": opening})
            for name in channels:
                events.append({"type": "response." + name, "output_index": 0, "item_id": "m",
                               "content_index": 0, "delta": "", "arguments": "{}"})
            item = {"type": kind, "id": "m", "content": [], "arguments": "{}"}
            if final:
                events.append({"type": "response.completed",
                               "response": {"id": "demo", "status": "completed", "output": [item]}})
            else:
                events.append({"type": "response.output_item.done", "output_index": 0, "item": item})
            for number, row in enumerate(events):
                row["sequence_number"] = number
            return inspect(events).report

        for channel, allowed in [
            ("function_call_arguments.delta", "function_call"), ("function_call_arguments.done", "function_call"),
            ("output_text.delta", "message"), ("refusal.done", "message"),
            ("reasoning_text.delta", "reasoning"), ("reasoning_summary_text.done", "reasoning"),
        ]:
            for kind in ("function_call", "message", "reasoning", "future"):
                for final in (False, True):
                    with self.subTest(channel=channel, kind=kind, final=final):
                        report = result([channel], kind, final=final)
                        if kind in (allowed, "future"):
                            self.assertEqual(report["outcome"], "inconclusive")
                        else:
                            finding = report["finding"]
                            self.assertEqual(finding["rule"], "output.final" if final else "item.reference")
                            self.assertEqual((finding["previous"]["event"], finding["at"]["event"]), (4, 5))
                            if not final:
                                self.assertIn("channel", finding["observed"])
            report = result([channel], "future", early=True)
            self.assertIn("unknown_item_kind", report["gaps"])
            self.assertEqual(report["outcome"], "inconclusive")
        observed = ["output_text.delta", "reasoning_text.delta", "reasoning_text.done"]
        for kind, earlier in (("message", 5), ("reasoning", 4), ("function_call", 4)):
            finding = result(observed, kind)["finding"]
            self.assertEqual((finding["previous"]["event"], finding["at"]["event"]), (earlier, 7))
        for final in (False, True):
            channels = ["content_part.added", "output_text.delta"]
            for kind, earlier in (("reasoning", 5), ("function_call", 4)):
                finding = result(channels, kind, final=final)["finding"]
                self.assertEqual((finding["previous"]["event"], finding["at"]["event"]), (earlier, 6))
            self.assertEqual(result(channels, "message", final=final)["outcome"], "inconclusive")

    def test_first_conflict_uses_event_order_when_the_final_output_types_two_items(self):
        opened = [{"type": "response.output_item.added", "output_index": slot, "item": {"id": name}}
                  for slot, name in enumerate(("a", "b"))]
        a = {"id": "a", "type": "function_call", "name": "other", "call_id": "c1", "arguments": "{}"}
        b = {"id": "b", "type": "function_call", "name": "echo", "call_id": "c2", "arguments": "{}"}
        for order in (opened, opened[::-1]):
            events = self.events[:1] + order + [
                {"type": "response.function_call_arguments.done", "output_index": 0,
                 "item_id": "a", "name": "echo", "arguments": "{}"},
                {"type": "response.function_call_arguments.done", "output_index": 1,
                 "item_id": "b", "name": "echo", "arguments": "[]"},
                {"type": "response.output_item.done", "output_index": 1, "item": {"id": "b", "arguments": "{}"}},
                {"type": "response.completed", "response": {"id": "demo", "status": "completed", "output": [a, b]}},
            ]
            for n, event in enumerate(events):
                event["sequence_number"] = n
            report = inspect(events).report
            finding = report["finding"]
            self.assertEqual((finding["rule"], finding["previous"]["event"], finding["at"]["event"]),
                             ("arguments.value", 5, 6))
            self.assertEqual(report["additional_conflicts"], 1)

    def test_deferred_close_uses_fragment_coverage_at_the_close(self):
        def result(gap, before, value="[]"):
            events = self.events[:2] + [
                {"type": "response.output_item.added", "output_index": 0, "item": {"id": "m", "arguments": ""}},
                {"type": "response.function_call_arguments.delta", "output_index": 0, "item_id": "m", "delta": "{}"},
                {"type": "response.output_item.done", "output_index": 0, "item": {"id": "m", "arguments": value}},
                {"type": "response.completed", "response": {"id": "demo", "status": "completed", "output": [
                    {"type": "function_call", "id": "m", "name": "echo", "call_id": "c", "arguments": value}]}}]
            position = 4 if before else 5
            if gap == "unknown":
                events.insert(position, {"type": "response.future"})
            if gap == "unlinked":
                events.insert(position, {"type": "response.function_call_arguments.delta", "output_index": 0})
            for n, event in enumerate(events):
                event["sequence_number"] = n + int(gap == "sequence" and n >= position)
            return inspect(events).report

        for gap in ("unknown", "sequence", "unlinked"):
            with self.subTest(gap=gap):
                self.assertEqual(result(gap, True)["outcome"], "inconclusive")
                self.assertEqual(result(gap, False, "{}")["outcome"], "inconclusive")
                report = result(gap, False)
                self.assertEqual(report["outcome"], "fail")
                finding = report["finding"]
                self.assertEqual((finding["rule"], finding["previous"]["event"], finding["at"]["event"]),
                                 ("arguments.value", 4, 5))

    def test_late_call_type_checks_prior_values_only_for_the_same_item(self):
        def result(opening, declared, closing, final):
            events = self.events[:2] + [
                {"type": "response.output_item.added", "output_index": 0, "item": {"id": "m", **opening}}]
            if declared is not None:
                events.append({"type": "response.function_call_arguments.done", "output_index": 0,
                               "item_id": "m", **declared})
            if closing is not None:
                events.append({"type": "response.output_item.done", "output_index": 0,
                               "item": {"id": "m", **closing}})
            if final is not None:
                events.append({"type": "response.completed",
                               "response": {"id": "demo", "status": "completed", "output": [{"id": "m", **final}]}})
            for number, row in enumerate(events):
                row["sequence_number"] = number
            return inspect(events).report

        def conflict(report, rule, earlier, later):
            self.assertEqual(report["outcome"], "fail")
            finding = report["finding"]
            self.assertEqual((finding["rule"], finding["previous"]["event"], finding["at"]["event"]),
                             (rule, earlier, later))

        call = {"type": "function_call", "call_id": "c", "name": "echo", "arguments": "{}"}
        for key in ("name", "arguments"):
            declared = {"name": "echo", "arguments": "{}"}
            changed = {**call, key: "different"}
            for closing in (None, {}):
                with self.subTest(field=key, closing=closing):
                    conflict(result({}, declared, closing, changed), "output.final", 4, 5 if closing is None else 6)
                    self.assertEqual(result({}, declared, closing, call)["outcome"], "inconclusive")
            conflict(result({}, None, {key: "different"}, call), "output.final", 4, 5)
        for key in ("name", "call_id"):
            opened = {key: "different"}
            conflict(result(opened, None, call, None), "item.reference", 3, 4)
            conflict(result(opened, None, {}, call), "output.final", 3, 5)
            for kind in (None, "future", "message", "reasoning"):
                self.assertEqual(result(opened, None, {**call, "type": kind}, None)["outcome"], "inconclusive")
            self.assertEqual(result(opened, None, None, {**call, "id": None})["outcome"], "inconclusive")
        # A late type links the earlier opening and declaration without
        # replacing either source with the event that revealed the type.
        conflict(result({"name": "echo"}, {"name": "other"}, call, None), "item.reference", 3, 4)
        conflict(result({}, {"arguments": "[]"}, {"arguments": "{}"}, call), "arguments.value", 4, 5)
        self.assertEqual(result({"name": "echo"}, {"name": "other"}, None, None)["outcome"], "inconclusive")

    def test_auxiliary_channels_and_initial_message_parts(self):
        def result(kind, event, opened=...):
            item = {"type": kind, "id": "m"}
            start = item if opened is ... else {**item, "content": opened}
            text = {"type": "output_text", "text": "Hi"}
            final = {**item, "content": [text]} if kind == "message" else item
            events = self.events[:2] + [
                {"type": "response.output_item.added", "output_index": 0, "item": start},
                {"item_id": "m", "output_index": 0, "content_index": 0, **event},
                {"type": "response.output_item.done", "output_index": 0, "item": final},
                {"type": "response.completed",
                 "response": {"id": "demo", "status": "completed", "output": [final]}},
            ]
            for i, row in enumerate(events):
                row["sequence_number"] = i
            return inspect(events).report

        message = {"type": "response.output_text.delta", "delta": "Hi"}
        reasoning = {"type": "response.reasoning_text.delta", "delta": "Hi"}
        refusal = {"type": "refusal", "refusal": "No"}
        part = {"type": "response.content_part.added"}
        for kind, event in [("reasoning", message), ("reasoning", {"type": "response.refusal.done"}),
                            ("reasoning", {**part, "part": refusal}), ("message", reasoning)]:
            finding = result(kind, event)["finding"]
            self.assertEqual((finding["rule"], finding["previous"]["event"], finding["at"]["event"]),
                             ("item.reference", 3, 4))
        self.assertEqual(result("reasoning", reasoning)["outcome"], "pass")
        self.assertEqual(result("reasoning", {**part, "part": {"type": "future"}})["outcome"],
                         "inconclusive")
        self.assertEqual(result("message", message, [])["outcome"], "pass")
        self.assertEqual(result("message", message, None)["outcome"], "pass")
        self.assertEqual(result("message", message, {})["outcome"], "inconclusive")
        self.assertIn("uncertain_message_part", result("message", message, [refusal])["gaps"])

    def test_complete_text_and_partial_starts(self):
        message = {"type": "message", "id": "m", "role": "assistant", "content": []}
        final = {**message, "content": [{"type": "output_text", "text": "Hi", "annotations": []}]}
        events = self.events[:2]
        events.append({"type": "response.output_item.added", "output_index": 0, "item": message})
        for kind, field in [
            ("content_part.added", {"part": {"type": "output_text", "text": "", "annotations": []}}),
            ("output_text.delta", {"delta": "Hi"}), ("output_text.done", {"text": "Hi"}),
            ("content_part.done", {"part": final["content"][0]}),
        ]:
            events.append({"type": "response." + kind, "output_index": 0, "content_index": 0,
                           "item_id": "m", **field})
        events.append({"type": "response.output_item.done", "output_index": 0, "item": final})
        events.append({"type": "response.completed",
                       "response": {"id": "demo", "status": "completed", "output": [final]}})
        for n, event in enumerate(events):
            event["sequence_number"] = n
        result = inspect(events).report
        self.assertEqual(result["outcome"], "pass")
        self.assertEqual(result["capture"]["start"], "observed")
        for partial in (events[2:], events[-1:] + events):
            self.assertEqual(inspect(partial).report["capture"]["start"], "unknown")

    def test_conflicting_openings_are_observations(self):
        events = sample_events("collision")
        result = inspect(events).report
        self.assertNotIn("missing_opening", result["gaps"])
        self.assertEqual(result["finding"]["rule"], "index.collision")
        events[3]["item"] = events[2]["item"].copy()
        self.assertIn("missing_opening", inspect(events[:4] + events[-1:]).report["gaps"])

    def test_named_event_without_json_type_does_not_erase_a_finding(self):
        suffix = b'event: error\ndata: {"error":{"message":"private"}}\n\n'
        result = inspect(sample_events("collision")[:4], suffix).report
        self.assertIn("missing_event_type", result["gaps"])
        self.assertEqual(result["finding"]["rule"], "index.collision")
        self.assertNotIn("private", json.dumps(result))

    def test_repeated_sequence_still_identifies_known_response(self):
        events = sample_events("collision")
        events[1]["sequence_number"] = 0
        result = inspect(events).report
        self.assertIn("sequence_gap", result["gaps"])
        self.assertEqual(result["finding"]["rule"], "index.collision")
        self.events[-1]["sequence_number"] = self.events[-2]["sequence_number"]
        result = inspect(self.events).report
        self.assertEqual(result["capture"]["end"], "observed")
        self.assertEqual(result["gaps"], ["sequence_gap"])
        self.events[-1]["response"]["id"] = "different"
        self.assertEqual(inspect(self.events).report["capture"]["end"], "unknown")

    def test_earlier_arguments_point_to_their_actual_source(self):
        for omit_completion in (True, False):
            events = deepcopy(self.events)
            events[-1]["response"]["output"][0] = {**events[-1]["response"]["output"][0],
                                                     "arguments": "other"}
            if omit_completion:
                del events[9]
            else:
                del events[9]["item"]["arguments"]
            for number, event in enumerate(events):
                event["sequence_number"] = number
            result = inspect(events)
            finding = result.report["finding"]
            self.assertEqual(finding["rule"], "output.final")
            self.assertEqual(finding["previous"], result.recording.events[8].position())

    def test_sentinel_is_neither_a_numbered_event_nor_a_completion(self):
        events = sample_events("cut")
        result = inspect(events, b"data: [DONE]\n\n").report
        self.assertEqual(result["gaps"], ["no_terminal"])
        self.assertEqual(result["capture"]["end"], "unknown")
        fake = inspect(self.events, b'data: {"type":"[DONE]"}\n\n').report
        self.assertEqual(fake["outcome"], "inconclusive")
        self.assertEqual(fake["capture"]["end"], "unknown")

    def test_named_sentinel(self):
        for label, outcome in [("control", "pass"), ("collision", "fail")]:
            result = inspect(sample_events(label), b"event: done\ndata: [DONE]\n\n")
            self.assertEqual(result.report["outcome"], outcome)
            self.assertEqual(result.report["capture"]["end"], "observed")

    def test_terminal_evidence(self):
        for suffix in [b": keep-alive", b": keep-alive\n", b": a\r\n: b\r\n"]:
            result = inspect(self.events, suffix).report
            self.assertEqual(result["outcome"], "pass")
            self.assertEqual(result["capture"]["end"], "observed")
        tail = inspect(self.events, b": comment\ndata: {}").report
        self.assertIn("undispatched_tail", tail["gaps"])
        cut = inspect(self.events[:-1]).report
        self.assertIn("no_terminal", cut["gaps"])
        incomplete = deepcopy(self.events)
        incomplete[-1]["type"] = "response.incomplete"
        incomplete[-1]["response"]["status"] = "incomplete"
        report = inspect(incomplete).report
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["capture"]["end"], "observed")
        self.assertEqual(report["gaps"], ["incomplete"])
        unfinished = analyze(parse([wire(incomplete)[:-1]])).report
        self.assertEqual(unfinished["capture"]["end"], "unknown")
        self.assertIn("undispatched_tail", unfinished["gaps"])
        self.assertNotIn("incomplete", unfinished["gaps"])

    def test_contradiction_outlives_cut(self):
        report = inspect(sample_events("collision")[:-1]).report
        self.assertIn("output.final", report["unevaluated"])
        self.assertNotIn("index.collision", report["unevaluated"])
        self.assertGreater(report["additional_conflicts"], 0)
        self.assertEqual(report["outcome"], "fail")
        self.assertEqual(report["finding"]["at"]["event"], 4)

    def test_unsupported_and_deadline(self):
        with self.assertRaises(Unsupported):
            analyze(parse([]), profile="new")
        with patch("src.diagnostics.SECONDS", -1), self.assertRaises(InputError):
            inspect(self.events)


class CaseTests(unittest.TestCase):
    def setUp(self):
        events = sample_events("collision")[:4]
        events[2]["item"].update(id="secret-1", name="secret-2", call_id="secret-3")
        events[3]["item"].update(type="message", data="<secret-4>")
        events[3]["url"] = "https://secret-5.invalid"
        self.source = inspect(events)
        self.case = cases.export_case(self.source)

    def test_replay(self):
        for result in (self.source.report, self.case):
            self.assertNotIn("secret", json.dumps(result))
        case = document(json.dumps(self.case).encode())
        self.assertEqual(case["events"][3]["item"]["type"], "message")
        result = cases.replay(case)
        self.assertEqual(result["capture"]["point"], "client-input")
        self.assertEqual(result["outcome"], "pass")
        self.assertEqual(result["finding"]["rule"], "index.collision")

    def test_case_metadata_and_shape_refusals(self):
        for field, value, reason in [
            ("analyzer", "private text", "Invalid producer version"),
            ("capture", {**self.case["capture"], "point": "private"}, "Invalid case context"),
            ("events", self.case["events"][:3], "event count"),
            ("events", [{}, {}, {}, {}], "Malformed synthetic case"),
        ]:
            with self.subTest(field=field), self.assertRaisesRegex(InputError, reason):
                cases.replay({**self.case, field: value})

    def test_only_allowlisted_data(self):
        for key in ("schema", "profile", "ruleset"):
            with self.assertRaises(Unsupported):
                cases.replay({**self.case, key: "future"})
        for key in ("$ref", "run", "path", "script", "url"):
            with self.assertRaises(InputError):
                cases.replay({**self.case, key: "secret"})
        for key, value in (("id", "A"), ("role", "other"), ("$ref", "secret")):
            case = deepcopy(self.case)
            case["events"][3]["item"][key] = value
            with self.assertRaises(InputError):
                cases.replay(case)
        with self.assertRaises(Unsupported):
            cases.replay({**self.case, "expect": {"rule": "unknown"}})
        self.case["events"][2]["output_index"] = False
        with self.assertRaises(InputError):
            cases.replay(self.case)

    def test_unknown_item_types_stay_private(self):
        events = sample_events("collision")
        events[3]["item"]["type"] = "private-kind"
        with self.assertRaises(Unsupported):
            cases.export_case(inspect(events))
        with self.assertRaises(Unsupported):
            cases.synthetic(("message", "private-kind"), "unknown")

    def test_different_finding_is_not_a_replay_match(self):
        for field in ("rule", "previous", "at"):
            result = inspect(sample_events("collision"))
            finding = result.report["finding"]
            if field == "rule":
                finding[field] = "item.reference"
            else:
                finding[field]["event"] += 1
            with patch("src.cases.analyze", return_value=result):
                self.assertEqual(cases.replay(self.case)["outcome"], "fail")

    def test_withhold(self):
        with self.assertRaises(Unsupported):
            cases.export_case(inspect(sample_events("control")))
        with patch("src.cases.replay", return_value={"outcome": "inconclusive"}):
            with self.assertRaises(Unsupported):
                cases.export_case(self.source)
        for label in ("inconclusive", "fail"):
            result = inspect(sample_events("cut" if label == "inconclusive" else "control"))
            with patch("src.cases.analyze", return_value=result):
                self.assertEqual(cases.replay(self.case)["outcome"], label)
