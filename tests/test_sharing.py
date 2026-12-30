from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src import cases, cli, sharing
from src.diagnostics import analyze
from src.recording import parse
from src.samples import sample_events, wire

SECRET = "\n[hidden](https://private.invalid)\x00![image](file:///private)\r<script>private</script>"


def analyze_events(events):
    return analyze(parse([wire(events)]), "gateway-input")


class SharingTests(unittest.TestCase):
    def test_preview_renumbers_and_removes_untrusted_data(self):
        events = sample_events("collision")
        events.insert(2, {"type": "response.in_progress", "response": {"id": "demo"}, "error": SECRET})
        for i, event in enumerate(events):
            event.update(sequence_number=i, headers={"Authorization": SECRET}, url=SECRET, prompt=SECRET)
            if "item" in event:
                event["item"]["name"] = SECRET
                event["item"]["id"] += SECRET
                event["item"]["call_id"] += SECRET
            if "delta" in event:
                event["delta"] = SECRET
        analysis = analyze_events(events)
        result = sharing.preview(analysis)
        self.assertIn("| Conflict | 5 |", result["markdown"])
        case = result["case"]
        self.assertEqual(len(case["events"]), 4)
        self.assertEqual(cases.replay(case)["finding"]["at"]["event"], 4)
        self.assertNotIn("private", json.dumps(result))
        self.assertNotIn("private", sharing.render(result))
        self.assertNotIn("](", result["markdown"])

    def test_summary_explains_the_first_finding_only(self):
        events = sample_events("collision")
        events.insert(3, events[2].copy())
        for n, event in enumerate(events):
            event["sequence_number"] = n
        analysis = analyze_events(events)
        self.assertEqual(analysis.report["finding"]["rule"], "item.lifecycle")
        self.assertGreater(analysis.report["additional_conflicts"], 0)
        preview = sharing.preview(analysis)
        self.assertIn("first finding", preview["reason"])
        count = analysis.report["additional_conflicts"]
        self.assertIn(f"Other conflicts · {count}", preview["markdown"])

    def test_two_conflicts_can_share_the_last_event(self):
        events = sample_events("control")
        final = events[-1]["response"]
        final["output"] = [{**item, "arguments": "{}"} for item in final["output"]]
        analysis = analyze_events(events)
        report = analysis.report
        self.assertEqual(report["finding"]["rule"], "output.final")
        self.assertEqual(report["finding"]["at"]["event"], len(events))
        self.assertEqual(report["additional_conflicts"], 1)
        self.assertIn("Other conflicts: 1", cli.describe(report))
        self.assertIn("Other conflicts · 1", sharing.preview(analysis)["markdown"])

    def test_summary_when_call_relationship_would_change(self):
        for key, value in [("call_id", "call_A"), ("name", SECRET), ("name", None),
                           ("type", "other")]:
            events = sample_events("collision")
            events[3]["item"][key] = value
            result = sharing.preview(analyze_events(events))
            self.assertIsNone(result["case"])
            self.assertIn("Summary only", result["markdown"])
            self.assertTrue(result["reason"])
            self.assertNotIn("private", sharing.render(result))
        for kind in ("cut", "control"):
            result = sharing.preview(analyze_events(sample_events(kind)))
            self.assertIsNone(result["case"])

    def test_mixed_openings_require_each_function_identity(self):
        for side in (2, 3):
            for key in ("name", "call_id"):
                events = sample_events("collision")[:4]
                events[5 - side]["item"] = {"type": "message", "id": "message"}
                del events[side]["item"][key]
                result = sharing.preview(analyze_events(events))
                self.assertIsNone(result["case"])
                self.assertIn("unknown", result["reason"])

    def test_reject_substituted_item(self):
        result = analyze_events(sample_events("collision"))
        wrong = cases.synthetic(("message", "function_call"), "gateway-input")
        with patch.object(cases, "synthetic", return_value=wrong):
            self.assertIsNone(sharing.preview(result)["case"])

    def test_second_write_failure_cleans_own_report_only(self):
        for concurrent in (False, True):
            with self.subTest(concurrent=concurrent), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "reviewed"
                other = path / "case.json"
                original = cli.output_file

                def write(name, data):
                    if Path(name) == other:
                        if not concurrent:
                            raise cli.InputError("write failed")
                        other.write_text("someone else's file")
                    return original(name, data)

                with patch.object(cli, "output_file", write):
                    with self.assertRaises(cli.InputError):
                        cli.save_report(str(path), {"markdown": "summary", "case": {"events": []}})
                if concurrent:
                    self.assertTrue(other.is_file())
                    self.assertEqual(list(path.iterdir()), [other])
                    self.assertEqual(other.read_text(), "someone else's file")
                else:
                    self.assertFalse(path.exists())

    def test_local_and_remote_path_syntax(self):
        for name in (r"C:\captures\a.sse", r"C:\\captures\\a.sse"):
            cli.local_target(name)
        for remote in ("/\\remote", "\\/remote", "https://remote"):
            with self.assertRaises(cli.InputError):
                cli.local_target(remote)

    def test_preview_and_files_match(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            raw = path / "private.sse"
            raw.write_bytes(wire(sample_events("collision")))
            args = ["report", str(raw), "--json"]
            stdout = StringIO()
            with redirect_stdout(stdout):
                self.assertEqual(cli.run(args), 1)
            preview = json.loads(stdout.getvalue())
            self.assertEqual(list(path.iterdir()), [raw])
            output = path / "reviewed"
            with redirect_stdout(StringIO()):
                self.assertEqual(cli.run(args + ["--save", str(output)]), 1)
                self.assertEqual(cli.run(args + ["--save", str(output)]), 2)
            raw.unlink()
            self.assertEqual((output / "report.md").read_bytes(), preview["markdown"].encode())
            case = json.loads((output / "case.json").read_bytes())
            self.assertEqual(case, preview["case"])
            self.assertEqual(cases.replay(case)["outcome"], "pass")
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(cli.run(["report", str(raw)]), 2)
