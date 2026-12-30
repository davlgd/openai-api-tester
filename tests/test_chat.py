from copy import deepcopy
import unittest

from src import chat
from src.chat_samples import chunks, chat_wire
from src.diagnostics import analyze
from src.recording import Unsupported, parse
from src.samples import sample_events, wire


def inspect(events, done=True):
    return chat.analyze_chat(parse([chat_wire(events, done)]), "unknown")[0].report


class ChatTests(unittest.TestCase):
    def test_usage_after_tools(self):
        for events in [chunks(), chunks()[:-1]]:
            result = inspect(events)
            self.assertEqual(result["profile"], chat.PROFILE)
            self.assertEqual(result["outcome"], "pass")
        events = chunks()
        for row in events[:-1]:
            second = deepcopy(row["choices"][0])
            second["index"] = 1
            row["choices"].append(second)
        self.assertEqual(inspect(events)["outcome"], "pass")

    def test_profile_selection(self):
        with self.assertRaises(Unsupported):
            analyze(parse([chat_wire(chunks())]))
        for start in (0, 1, 2, 8, 12):
            with self.assertRaises(Unsupported):
                inspect(sample_events("control")[start:])
        with self.assertRaises(Unsupported):
            analyze(parse([wire(sample_events("control"))]), profile="unavailable")

    def test_named_chunks_are_not_default_chat_messages(self):
        raw = chat_wire(chunks())
        for name, result in [(b"", []), (b"message", []), (b"ping", ["named_chat_event"])]:
            wire_bytes = b"event: " + name + b"\n" + raw
            report = chat.analyze_chat(parse([wire_bytes]), "unknown")[0].report
            self.assertEqual(report["gaps"], result)
            self.assertEqual(report["outcome"], "inconclusive" if result else "pass")

    def test_gaps(self):
        self.assertIn("missing_end_marker", inspect(chunks(), False)["gaps"])
        self.assertIn("unfinished_choice", inspect(chunks()[:2])["gaps"])
        for path, key, value, reason in [
            ((), "id", None, "missing_completion_id"),
            ((), "extra", {}, "unknown_extension"),
            ((), "choices", None, "missing_choices"),
            (("choices", 0), "index", False, "missing_choice_index"),
            (("choices", 0), "delta", None, "missing_choice_delta"),
            (("choices", 0, "delta"), "other", "x", "unknown_delta"),
            (("choices", 0, "delta", "tool_calls", 0), "index", [], "missing_tool_index"),
            (("choices", 0, "delta", "tool_calls", 0), "type", "other", "unknown_tool_shape"),
        ]:
            events = chunks()
            target = events[0]
            for piece in path:
                target = target[piece]
            target[key] = value
            report = inspect(events)
            self.assertEqual(report["outcome"], "inconclusive")
            self.assertIn(reason, report["gaps"])
        events = chunks() + [{"type": "[DONE]"}]
        self.assertNotEqual(inspect(events, done=False)["outcome"], "pass")

    def test_unknown_extensions_preserve_observed_reference_conflicts(self):
        for update, gap in [
            ({"id": "other", "extra": {}}, "unknown_tool_shape"),
            ({"id": "other", "type": "other"}, "unknown_tool_shape"),
            ({"id": "call", "index": 1, "extra": {}}, "unknown_tool_shape"),
            ({"function": {"name": "other", "extra": {}}}, "unknown_function_shape"),
        ]:
            rows = chunks()
            rows[1]["choices"][0]["delta"]["tool_calls"][0].update(update)
            report = inspect(rows)
            self.assertIn(gap, report["gaps"])
            finding = report["finding"]
            self.assertEqual((finding["rule"], finding["previous"]["event"], finding["at"]["event"]),
                             ("chat.reference", 1, 2))
        rows = chunks()
        rows[0]["choices"][0]["delta"]["tool_calls"][0]["extra"] = {}
        self.assertEqual(inspect(rows)["outcome"], "inconclusive")
        rows = chunks()
        rows[1]["choices"][0]["delta"]["tool_calls"][0].update(type="other", function={"name": "other"})
        report = inspect(rows)
        self.assertIn("unknown_tool_shape", report["gaps"])
        self.assertIsNone(report["finding"])
        self.assertEqual(report["outcome"], "inconclusive")

    def test_missing_delta_does_not_erase_a_known_finish(self):
        rows = chunks()
        del rows[2]["choices"][0]["delta"]
        self.assertEqual(inspect(rows)["outcome"], "inconclusive")
        rows.insert(1, rows.pop(2))
        report = inspect(rows)
        self.assertIn("missing_choice_delta", report["gaps"])
        finding = report["finding"]
        self.assertEqual((finding["rule"], finding["previous"]["event"], finding["at"]["event"]),
                         ("chat.finish", 2, 3))

    def test_required_metadata_and_ambiguous_completion(self):
        for key in ("model", "created", "id"):
            rows = chunks()
            del rows[0][key]
            self.assertEqual(inspect(rows)["outcome"], "inconclusive")
        rows = chunks()
        del rows[1]["choices"][0]["finish_reason"]
        self.assertIn("missing_finish_field", inspect(rows)["gaps"])
        for identity in ("other", None):
            rows = chunks()
            rows[1]["id"] = identity
            rows[1]["choices"][0]["delta"]["tool_calls"][0]["id"] = "other"
            report = inspect(rows)
            self.assertEqual(report["outcome"], "inconclusive")
            self.assertEqual(report["capture"]["end"], "unknown")

    def test_limited_completions_moved_ids_and_changed_names(self):
        for reason in ("length", "content_filter"):
            rows = chunks()
            rows[2]["choices"][0]["finish_reason"] = reason
            result = inspect(rows)
            self.assertIn("limited_completion", result["gaps"])
            self.assertEqual(result["outcome"], "inconclusive")
        for update in ({"function": {"name": "other"}}, {"index": 1, "id": "call"}):
            rows = chunks()
            rows[1]["choices"][0]["delta"]["tool_calls"][0].update(update)
            self.assertEqual(inspect(rows)["finding"]["rule"], "chat.reference")
        raw = chat_wire(chunks()[:-1]) + chat_wire(chunks()[:1], False)
        result = chat.analyze_chat(parse([raw]), "unknown")[0].report
        self.assertEqual(result["finding"]["rule"], "chat.boundary")
        self.assertEqual(result["finding"]["previous"]["event"], 4)
        self.assertEqual(result["finding"]["at"]["event"], 5)

    def test_chat_coverage_gaps(self):
        text = chunks()[:3]
        for row, delta, stop in zip(text, ({"role": "assistant"}, {"content": "hi"}, {}), (None, None, "stop")):
            row["choices"][0].update(delta=delta, finish_reason=stop)
        self.assertEqual(inspect(text)["outcome"], "pass")
        self.assertEqual(inspect(text[1:])["gaps"], ["unobserved_choice_start"])
        self.assertEqual(inspect(text[1:])["capture"]["start"], "unknown")
        for reason, changes in [
            ("uncertain_tool_completion", [(2, ("choices", 0), "finish_reason", "stop")]),
            ("unknown_finish", [(2, ("choices", 0), "finish_reason", "future")]),
            ("incomplete_usage", [(3, ("usage",), "total_tokens", None)]),
            ("noncontiguous_choices", [(i, ("choices", 0), "index", 1) for i in range(3)]),
            ("noncontiguous_tool_indexes",
             [(i, ("choices", 0, "delta", "tool_calls", 0), "index", 1) for i in range(2)]),
        ]:
            rows = chunks()
            for i, path, key, value in changes:
                target = rows[i]
                for part in path:
                    target = target[part]
                target[key] = value
            result = inspect(rows)
            self.assertIn(reason, result["gaps"])
            self.assertEqual(result["outcome"], "inconclusive")
        text[1]["choices"].append(deepcopy(text[1]["choices"][0]))
        self.assertEqual(inspect(text)["gaps"], ["ambiguous_choice"])

    def test_conflicts(self):
        events = chunks()
        events[1]["choices"][0]["delta"]["tool_calls"][0]["id"] = "other"
        variants = [("chat.reference", events), ("chat.finish", [*chunks()[:3], chunks()[1]]),
                    ("chat.boundary", [*chunks(), chunks()[-1]])]
        for rule, rows in variants:
            for done in (True, False):
                report = inspect(rows, done)
                self.assertEqual(report["outcome"], "fail")
                self.assertEqual(report["finding"]["rule"], rule)
                self.assertLess(report["finding"]["previous"]["event"], report["finding"]["at"]["event"])
