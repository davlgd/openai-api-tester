"""CLI output is a public interface. Test it with planted private strings."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from src import cli
from src.chat_samples import chat_wire, chunks
from src.samples import sample_events, wire


PRIVATE = "private-mark-45301"


class CommandTests(unittest.TestCase):
    def invoke(self, args, data=None, expected=0, *, machine=True):
        stdout, stderr = StringIO(), StringIO()
        with (redirect_stdout(stdout), redirect_stderr(stderr),
              patch("socket.socket.connect", side_effect=AssertionError("network")),
              patch("socket.getaddrinfo", side_effect=AssertionError("DNS")),
              patch.object(cli, "read_input", return_value=data) as source):
            code = cli.run([*args, "--json"] if machine else args)
        out, err = stdout.getvalue(), stderr.getvalue()
        self.assertNotIn(PRIVATE, out + err)
        self.assertEqual(code, expected, (out[:100], err[:100]))
        if data is None:
            source.assert_not_called()
        if machine:
            self.assertEqual(err, "")
            self.assertEqual(out.count("\n"), 1)
            result = json.loads(out)
            self.assertEqual(cli.EXIT[result["outcome"]], code)
            return result
        self.assertFalse(out and err)
        if expected in (2, 4):
            self.assertTrue(err)
        else:
            self.assertTrue(out)
        return out or err

    def test_examples(self):
        for label, code in (("control", 0), ("collision", 1), ("cut", 3)):
            data = wire(sample_events(label))
            args = ["inspect", PRIVATE, "--at", "server-output"]
            report = self.invoke(args, data, code)
            self.assertEqual(report["capture"]["point"], "server-output")
            text = self.invoke(args, data, code, machine=False)
            self.assertIn(report["outcome"], text)
            if code == 1:
                for s in ("index.collision", "event 4", "event 3", "Expected", "Observed",
                          "Impact", "Confidence", "Next check", "Other conflicts"):
                    self.assertIn(s, text)
            if code == 3:
                self.assertIn("no terminal", text)

    def test_profile_and_ruleset_in_human_output(self):
        for profile, ruleset, raw in [("responses-sse/1", "responses/1", wire(sample_events("control"))),
                                      ("chat-sse/1", "chat/1", chat_wire(chunks()))]:
            expected = f"{profile} | {ruleset}"
            self.assertIn(expected, self.invoke(["rules", "--profile", profile], machine=False))
            self.assertIn(expected, self.invoke(["inspect", PRIVATE, "--profile", profile], raw, machine=False))

    def test_rules_and_errors(self):
        self.assertIn("item.reference", self.invoke(["rules"])["rules"])
        self.assertEqual(list(self.invoke(["rules", "index.collision"])["rules"]), ["index.collision"])
        self.assertIn("Next check", self.invoke(["rules"], machine=False))
        for machine in (True, False):
            for args, data, code in [
                (["rules", PRIVATE], None, 4),
                (["inspect", "-", "--profile", PRIVATE], None, 4),
                (["inspect", PRIVATE], ("data: " + PRIVATE + "\n\n").encode(), 2),
                (["inspect", "-", "--at", PRIVATE], None, 2),
                (["replay", "-"], b'{"schema":"future"}', 4),
                (["inspect", "-"], b'data: {"type":"future"}\n\n', 3),
                ([PRIVATE], None, 2),
            ]:
                self.invoke(args, data, code, machine=machine)

    def test_case_out(self):
        data = wire(sample_events("collision"))
        with tempfile.TemporaryDirectory() as folder:
            case = Path(folder) / PRIVATE
            args = ["inspect", PRIVATE, "--case-out", str(case)]
            self.invoke(args, data, 1)
            raw = case.read_bytes()
            self.assertEqual(self.invoke(["replay", "-"], raw)["finding"]["at"]["event"], 4)
            self.invoke(args, data, 2)
            self.assertEqual(case.read_bytes(), raw)
            for path in ("-", "//host/test", "https://" + PRIVATE):
                result = self.invoke([*args[:-1], path], data, 2)
                self.assertEqual(result["message"], "Choose a new local file.")

    def test_no_server_on_help_or_invalid_arguments(self):
        probe = """
import sys
from src import cli
from src.chat_samples import chat_wire, chunks
try:
    code = cli.main()
except SystemExit as stop:
    code = stop.code
if "src.server" in sys.modules:
    sys.exit(99)
sys.exit(code)
"""
        for args, code in [(["--help"], 0), (["--version"], 0), (["rules"], 0), (["--bad", PRIVATE], 2)]:
            proc = subprocess.run([sys.executable, "-c", probe, *args],
                                  timeout=12, capture_output=True)
            self.assertEqual(proc.returncode, code)
            self.assertNotIn(PRIVATE.encode(), proc.stdout + proc.stderr)

    def test_failed_write_allows_retry(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "case.json"
            original = open

            for error, expected in [(OSError(PRIVATE), cli.InputError), (KeyboardInterrupt(), KeyboardInterrupt)]:
                def interrupted(*args, **kwargs):
                    stream = original(*args, **kwargs)
                    stream.write = lambda data: (_ for _ in ()).throw(error)
                    return stream

                with patch.object(cli, "open", interrupted, create=True), self.assertRaises(expected):
                    cli.output_file(str(path), b"content")
                self.assertFalse(path.exists())
            cli.output_file(str(path), b"original")
            with self.assertRaises(cli.InputError):
                cli.output_file(str(path), b"other")
            self.assertEqual(path.read_bytes(), b"original")

    def test_output_device_failure(self):
        with (patch.object(sys, "argv", ["openai-api-tester", "rules"]),
              patch.object(cli.os, "dup2") as dup, patch.object(cli.os, "write") as write,
              patch.object(cli, "run", side_effect=OSError(PRIVATE)), patch.object(sys, "stdout") as out):
            out.fileno.return_value = 1
            self.assertEqual(cli.main(), 2)
            dup.assert_called_once()
            write.assert_called_once_with(2, b"Cannot write the output.\n")

    def test_interrupt(self):
        with patch.object(sys, "argv", ["openai-api-tester", "inspect", "-"]), \
                patch.object(cli, "run", side_effect=KeyboardInterrupt):
            self.assertEqual(cli.main(), 130)

    def test_closed_pipe(self):
        with patch.object(sys, "argv", ["openai-api-tester", "rules"]), \
                patch.object(cli.os, "dup2") as dup, patch.object(cli, "run", side_effect=BrokenPipeError):
            with patch.object(sys, "stdout") as out:
                out.fileno.return_value = 1
                self.assertEqual(cli.main(), 2)
                dup.assert_called_once()
