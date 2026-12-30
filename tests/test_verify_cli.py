from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from examples.verify.convert import convert, render
from src import cli
from src.recording import InputError

DEMO = Path(__file__).resolve().parents[1] / "examples" / "verify"
EXPECTED = DEMO / "expected.json"
INPUT = json.loads((DEMO / "input.json").read_bytes())


class VerifyCommandTests(unittest.TestCase):
    def invoke(self, source, expected, code):
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(StringIO()):
            status = cli.run(["verify", str(source), "--expect", str(expected), "--json"])
        self.assertEqual(status, code)
        return json.loads(out.getvalue())

    def test_select_definition_before_reading_input(self):
        for changed in ({"schema": "unknown"}, {"ruleset": "unknown"}, {"checks": []}):
            definition = {**json.loads(EXPECTED.read_bytes()), **changed}
            with patch.object(cli, "read_input", return_value=json.dumps(definition).encode()) as read:
                result = self.invoke("-", EXPECTED, 4)
                self.assertEqual(result["outcome"], "unsupported")
                read.assert_called_once_with(str(EXPECTED))
        with patch.object(cli, "read_input") as read:
            self.invoke("somewhere", "-", 2)
            read.assert_not_called()
        self.invoke(EXPECTED, EXPECTED, 2)

    def test_invalid_fresh_output_and_execution_errors(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "private"
            self.invoke(path, EXPECTED, 2)
            path.write_bytes(b"data: {private\n\n")
            result = self.invoke(path, EXPECTED, 2)
            self.assertNotIn("private", json.dumps(result))
            path.write_bytes(render(convert(INPUT, "fixed")))
            result = self.invoke(path, EXPECTED, 0)
            self.assertEqual(result["outcome"], "pass")
            self.assertIn("assembled arguments match", cli.describe(result))
            with patch.object(cli.verification, "verify", side_effect=InputError("Analysis deadline exceeded.")):
                self.assertEqual(self.invoke(path, EXPECTED, 2)["outcome"], "error")
