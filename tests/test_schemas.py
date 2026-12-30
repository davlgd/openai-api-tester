from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import unittest

from jsonschema import Draft202012Validator

from src import cases, sharing
from src.cli import parser, dispatch, run
from src.diagnostics import analyze
from src.recording import parse
from src.samples import SAMPLES, sample_events, wire


def schema(name):
    path = Path(__file__).resolve().parents[1] / "docs" / "schemas" / (name + "-v1.json")
    data = json.loads(path.read_text())
    Draft202012Validator.check_schema(data)
    return Draft202012Validator(data)


class SchemaTests(unittest.TestCase):
    def test_preview_with_and_without_case(self):
        contract = schema("share")
        for example in SAMPLES:
            analysis = analyze(parse([wire(sample_events(example))]))
            result = sharing.preview(analysis)
            contract.validate(result)
            if result["case"]:
                schema("case").validate(result["case"])
                self.assertIsNone(result["reason"])
            else:
                self.assertTrue(result["reason"])
            for key in analysis.report["unevaluated"]:
                self.assertIn(f"`{key}`", result["markdown"])
            self.assertFalse(contract.is_valid({**result, "reason": None, "case": None}))

    def test_examples(self):
        for example in SAMPLES:
            result = analyze(parse([wire(sample_events(example))]))
            schema("report").validate(result.report)
        for left in cases.KINDS:
            for right in cases.KINDS:
                case = cases.synthetic((left, right), "unknown")
                schema("case").validate(case)
                schema("report").validate(cases.replay(case))
                case["events"][3]["item"]["id"] = "A"
                self.assertFalse(schema("case").is_valid(case))
        schema("rules").validate(dispatch(parser().parse_args(["rules"])))
        for args, status in [(["rules", "other"], 4), (["--bad"], 2)]:
            stdout = StringIO()
            with redirect_stdout(stdout):
                self.assertEqual(run([*args, "--json"]), status)
            schema("error").validate(json.loads(stdout.getvalue()))
