from copy import deepcopy
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import logging
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

if __package__:
    from . import qualification as q
else:
    import qualification as q

from examples.encode_frames import recording as encode_frames


class QualificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases, cls.data = q.read_set()

    def test_windows_metadata_does_not_need_a_hostname(self):
        with (
            patch.object(q.sys, "platform", "win32"),
            patch.object(q.sys, "getwindowsversion", return_value=(10, 0, 12345), create=True),
            patch.object(q.sysconfig, "get_platform", return_value="win-amd64"),
            patch.object(q.platform, "uname", side_effect=AssertionError("hostname lookup")),
        ):
            self.assertEqual(q.platform_details(), ["Windows", "10.0.12345", "win-amd64",
                                                    q.platform.python_version()])

    def test_contributor_example_encodes_the_same_frames_as_qualification(self):
        for name, value in self.data.items():
            if "frames" in value:
                with self.subTest(name=name):
                    self.assertEqual(encode_frames((q.CORPUS / (name + ".json")).read_bytes()),
                                     q.stream(value["frames"]))
        for raw in (b'{"frames":[]}', b'{"events":[{}]}', b'{"frames":["bad"]}',
                    b'{"frames":[{}],"frames":[{}]}', b'{"frames":[{}],"command":"ignored"}',
                    b'{"frames":[{"value":"' + b"x" * q.BOUNDARIES["event_bytes"] + b'"}]}'):
            with self.assertRaises(q.recording.InputError):
                encode_frames(raw)

    def test_a_different_analyzer_cannot_qualify_the_frozen_target(self):
        with patch.object(q.diagnostics, "VERSION", "0.8.0"):
            with self.assertRaisesRegex(ValueError, "version targeted"):
                q.read_set()

    def test_exact_outcomes_and_evidence(self):
        results = q.qualify(self.cases, self.data)
        self.assertEqual(results["mismatches"], [])
        self.assertTrue(results["privacy_passed"])
        self.assertEqual(set(results["limits_passed"]), {"events", "event_bytes", "nodes", "bytes", "depth"})
        self.assertTrue(results["qualified"])
        for key, outcome in q.CLASSES.items():
            self.assertEqual(results["observed"][key], {outcome: 15})
            self.assertEqual(results["skipped"][key], 0)

    def test_drifting_or_repeated_limits_cannot_qualify(self):
        with patch.object(q.recording, "MAX_BYTES", q.BOUNDARIES["bytes"] + 1):
            with self.assertRaisesRegex(ValueError, "Limit not enforced for bytes"):
                q.at_limits()
        with patch.object(q, "at_limits", return_value=["events"] * 5):
            self.assertFalse(q.qualify(self.cases, self.data)["qualified"])

    def test_all_inconclusive_and_skipping_fail_qualification(self):
        baseline = q.evaluate(self.cases, self.data, baseline=True)
        self.assertFalse(baseline["qualified"])
        self.assertEqual(len(baseline["mismatches"]), 30)
        for key in q.CLASSES:
            self.assertEqual(baseline["observed"][key], {"inconclusive": 15})
        skipped = q.evaluate(self.cases[:-1], self.data)
        self.assertFalse(skipped["qualified"])
        self.assertEqual(set(skipped["skipped"].values()), {1})

    def test_a_repeated_case_cannot_fill_in_for_an_absent_pattern(self):
        replaced = self.cases[:-1] + self.cases[:1]
        scores = q.evaluate(replaced, self.data)
        self.assertFalse(scores["qualified"])
        self.assertEqual(set(scores["skipped"].values()), {1})
        self.assertEqual(len(scores["mismatches"]), 3)

    def test_wrong_rule_or_location_blocks_a_matching_verdict(self):
        for key, value in (("event", 3), ("reason", "item.reference")):
            cases = deepcopy(self.cases)
            cases[0]["failure"][key] = value
            result = q.evaluate(cases, self.data)
            self.assertFalse(result["qualified"])
            self.assertEqual(result["observed"]["failure"], {"fail": 15})
            self.assertEqual(result["mismatches"], ["occupied-slot/failure"])

    def test_report_versions_and_all_verifier_checks_are_required(self):
        for case in self.cases:
            target = case["control"]
            report = q.prepare(case, target, self.data)()
            self.assertTrue(q.check(case, target, report, self.data))
            for key in ("schema", "analyzer", "operation"):
                self.assertFalse(q.check(case, target, {**report, key: "unknown"}, self.data))
            if case["operation"] == "verify-session":
                self.assertFalse(q.check(case, target, {**report, "definition": "unknown"}, self.data))
            if case["operation"] != "verify":
                continue
            self.assertFalse(q.check(case, target, {**report, "expected_calls": 1}, self.data))
            for key in report["checks"]:
                incomplete = deepcopy(report)
                del incomplete["checks"][key]
                self.assertFalse(q.check(case, target, incomplete, self.data))
                contradictory = deepcopy(report)
                contradictory["checks"][key]["outcome"] = "inconclusive"
                self.assertFalse(q.check(case, target, contradictory, self.data))
            for key in ("schema", "analyzer", "operation", "profile", "ruleset", "outcome"):
                mutated = deepcopy(report)
                mutated["inspection"][key] = "unknown"
                self.assertFalse(q.check(case, target, mutated, self.data))

    def test_client_difference_must_come_from_observations_on_identical_input(self):
        case = next(row for row in self.cases if row["operation"] == "compare")
        for cls in q.CLASSES:
            target = case[cls]
            report = q.prepare(case, target, self.data)()
            self.assertTrue(q.check(case, target, report, self.data))
            self.assertFalse(q.check(case, target, {**report, "wire": "different"}, self.data))
            for side in ("left", "right"):
                damaged = deepcopy(report)
                damaged[side]["outcome"] = "inconclusive"
                self.assertFalse(q.check(case, target, damaged, self.data))
                damaged = deepcopy(report)
                damaged[side]["gaps"] = ["missing_opening"]
                self.assertFalse(q.check(case, target, damaged, self.data))
            report["clients"]["status"] = "unobserved"
            self.assertFalse(q.check(case, target, report, self.data))

    def test_controls_cannot_hide_missing_evidence_behind_a_passing_verdict(self):
        prepare = q.prepare

        def faulty(case, target, data):
            call = prepare(case, target, data)
            if target["outcome"] != "pass":
                return call
            report = call()
            if case["operation"] == "verify-session":
                report.update(coverage="partial", gaps=[{"event": 1, "reason": "partial_session"}])
            elif case["operation"] == "compare":
                report["right"]["gaps"] = ["missing_opening"]
            else:
                report.get("inspection", report).update(gaps=["missing_opening"], unevaluated=["item.reference"])
            return lambda: report

        with patch.object(q, "prepare", side_effect=faulty):
            result = q.qualify(self.cases, self.data)
        self.assertFalse(result["qualified"])
        self.assertEqual(result["observed"]["control"], {"pass": 15})
        self.assertEqual(result["mismatches"], [case["id"] + "/control" for case in self.cases])

    def test_no_pass_with_a_tail_contradiction_or_incomplete_capture(self):
        for case in self.cases:
            target = case["control"]
            report = q.prepare(case, target, self.data)()
            side = {"compare": "left", "verify": "inspection"}.get(case["operation"])
            changes = [{"gaps": ["missing"]}]
            if case["operation"] != "compare":
                changes.extend([{"finding": {}}, {"additional_conflicts": 1}])
            if case["operation"] == "verify-session":
                changes.append({"coverage": "partial"})
            else:
                changes.extend([{"events": 0}, {"capture": {"point": case["point"],
                                                            "start": "observed", "end": "unknown"}}])
                if case["operation"] != "compare":
                    changes.extend([{"tail": {}}, {"unevaluated": ["missing"]}])
            for change in changes:
                with self.subTest(case=case["id"], change=change):
                    mutated = deepcopy(report)
                    (mutated[side] if side else mutated).update(change)
                    self.assertFalse(q.check(case, target, mutated, self.data))

    def test_uncertainty_must_not_cover_a_confirmed_conflict(self):
        for case in self.cases:
            if case["operation"] == "compare":
                continue
            target = case["uncertain"]
            report = q.prepare(case, target, self.data)()
            self.assertTrue(q.check(case, target, report, self.data))
            side = report.get("inspection", report)
            side["additional_conflicts"] = 1
            self.assertFalse(q.check(case, target, report, self.data))
            side["additional_conflicts"] = 0
            side["finding"] = {"rule": "index.collision", "at": {"event": 4}}
            if case["operation"] != "verify":
                side["finding"] = q.prepare(case, case["failure"], self.data)()["finding"]
            self.assertFalse(q.check(case, target, report, self.data))

    def test_a_passing_subcheck_cannot_establish_the_expected_failure(self):
        case = next(row for row in self.cases if row["id"] == "swapped-values")
        target = case["failure"]
        report = q.prepare(case, target, self.data)()
        self.assertTrue(q.check(case, target, report, self.data))
        # A second failed check still explains the overall outcome, but
        # the check with the expected event and reason now claims success.
        report["checks"]["arguments"]["outcome"] = "pass"
        self.assertFalse(q.check(case, target, report, self.data))

    def test_preserve_observation_points_across_all_profiles(self):
        for case in self.cases:
            target = case["failure"]
            report = q.prepare(case, target, self.data)()
            self.assertTrue(q.check(case, target, report, self.data))
            if case["operation"] == "verify-session":
                rows = self.data[target["input"]]["events"]
                self.assertEqual([r["point"] for r in report["timeline"]], [r["point"] for r in rows])
                report["timeline"][0]["point"] = "unknown" if rows[0]["point"] != "unknown" else "client-input"
                self.assertFalse(q.check(case, target, report, self.data))
            else:
                inspection = {"compare": report.get("left"), "verify": report.get("inspection")}.get(
                    case["operation"], report)
                self.assertEqual(inspection["capture"]["point"], case["point"])
                inspection["capture"]["point"] = "unknown"
                self.assertFalse(q.check(case, target, report, self.data))

    def test_edited_or_missing_control_is_refused_before_scoring(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "copy"
            shutil.copytree(q.CORPUS, path)
            target = path / "parallel.json"
            for modified in (target.read_bytes().replace(b"echo", b"copy"), b'{"frames":['):
                target.write_bytes(modified)
                with patch.object(q.recording, "document", side_effect=AssertionError("premature parse")):
                    with self.assertRaisesRegex(ValueError, "frozen fixture set has changed"):
                        q.read_set(path)
            target.unlink()
            with self.assertRaises(ValueError):
                q.read_set(path)

    def test_missing_installation_is_not_a_scored_baseline(self):
        cases = [("tests/qualification.py", "--installed", "--baseline"),
                 ("examples/encode_frames.py", "missing.json", "unused.sse")]
        for script, *args in cases:
            with self.subTest(script=script):
                result = subprocess.run([sys.executable, "-I", "-S", "-B", q.ROOT / script, *args],
                                        capture_output=True, timeout=15)
                self.assertEqual((result.returncode, result.stdout), (2, b""))
                self.assertIn(b"Install the matching tester", result.stderr)
                self.assertNotIn(b"Traceback", result.stderr)

    def test_only_a_scored_baseline_returns_one(self):
        def invoke(*args):
            output, error = StringIO(), StringIO()
            with redirect_stdout(output), redirect_stderr(error):
                status = q.main(list(args))
            return status, output.getvalue(), error.getvalue()

        for args, code in ((["--repeat", "1"], 0), (["--baseline"], 1)):
            status, text, error = invoke(*args)
            self.assertEqual((status, error), (code, ""))
            report = json.loads(text)
            self.assertEqual(report["baseline"], bool(code))
            self.assertEqual(report["qualified"], not code)
            self.assertEqual(len(report["mismatches"]), 30 if code else 0)
            self.assertEqual(sum(report["skipped"].values()), 0)
        with patch.object(q.diagnostics, "VERSION", "0.8.0"):
            status, text, error = invoke("--baseline")
            self.assertEqual((status, text), (2, ""))
            self.assertIn("version targeted", error)
        with patch.object(q, "DIGEST", "0" * 64):
            status, text, error = invoke("--baseline")
            self.assertEqual((status, text), (2, ""))
            self.assertIn("frozen fixture set has changed", error)
        with tempfile.TemporaryDirectory() as temp, patch.object(q.sys, "prefix", temp):
            status, text, error = invoke("--installed", "--baseline")
            self.assertEqual((status, text), (2, ""))
            self.assertIn("isolated installation", error)
        with patch.object(q, "read_set", side_effect=OSError("private path")):
            status, text, error = invoke("--baseline")
            self.assertEqual((status, text), (2, ""))
            self.assertNotIn("private path", error)

    def test_a_leak_into_either_export_or_logs_blocks_qualification(self):
        render = q.sharing.render

        def leaking_view(report):
            return render(report) + " OAT-SYNTHETIC-PRIVATE-92d71"

        def leaking_log(report):
            logging.error("OAT-SYNTHETIC-PRIVATE-92d71")
            return render(report)

        for faulty in (leaking_view, leaking_log):
            with patch.object(q.sharing, "render", side_effect=faulty):
                self.assertFalse(q.privacy(self.data))
        with patch.object(q.live_results, "describe", return_value="OAT-SYNTHETIC-PRIVATE-92d71"):
            self.assertFalse(q.privacy(self.data))
        with patch.object(q, "privacy", return_value=False):
            self.assertFalse(q.qualify(self.cases, self.data)["qualified"])

    def test_frozen_manifest_and_candidate_formats(self):
        formats = q.ROOT / "docs" / "schemas"
        validators = {}

        def validate(key, data):
            if key not in validators:
                schema = json.loads((formats / (key + "-v1.json")).read_bytes())
                Draft202012Validator.check_schema(schema)
                validators[key] = Draft202012Validator(schema)
            validators[key].validate(data)

        validate("fixtures", json.loads((q.CORPUS / "manifest.json").read_bytes()))
        validate("session-expect", self.data["session-expected"])
        validate("expect", self.data["calls-expected"])
        for name, value in self.data.items():
            if name in ("session-expected", "calls-expected"):
                continue
            if "frames" in value:
                validate("frames", value)
                for record in value.get("observations", []):
                    if record:
                        validate("client", record)
            else:
                validate("session", value)
        formats_by_action = {"inspect": "report", "verify": "verification", "compare": "comparison",
                             "verify-session": "session-report"}
        for case in self.cases:
            for cls in q.CLASSES:
                report = q.prepare(case, case[cls], self.data)()
                validate(formats_by_action[case["operation"]], report)
                if case["operation"] == "verify":
                    validate("report", report["inspection"])

    def test_each_pattern_runs_with_traced_allocations(self):
        for case in self.cases:
            call = q.prepare(case, case["failure"], self.data)
            result, elapsed, peak = q.measure(call, 2)
            self.assertTrue(q.check(case, case["failure"], result, self.data))
            self.assertGreaterEqual(elapsed, 0)
            self.assertGreater(peak, 0)
