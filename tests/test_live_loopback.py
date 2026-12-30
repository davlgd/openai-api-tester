"""Observe actual HTTP connections on a private, ephemeral loopback port."""

import asyncio
from io import StringIO
from pathlib import Path
import tempfile
from contextlib import contextmanager, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from threading import Event, Thread
import unittest
from unittest.mock import patch

from src import cli, live, live_results, run_record, scenarios
from src.samples import sample_events, wire

MARKER = "local-test-marker"


@contextmanager
def simulator():
    traffic = []
    opened, closed, shutdown = Event(), Event(), Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            traffic.append((self.path, self.headers.get("Authorization"), self.headers.get("Cookie")))
            if self.path.startswith("/redirect/"):
                self.send_response(307)
                self.send_header("Location", "/different/models")
            elif len(traffic) == 1:
                self.send_response(503)
            elif len(traffic) == 2:
                self.send_response(308)
                self.send_header("Location", self.path + "/")
            else:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
            self.send_header("Set-Cookie", "private=do-not-copy")
            self.end_headers()
            if self.path.endswith("/models/"):
                self.wfile.write(b'{"data":[{"id":"local"}]}')

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            traffic.append((self.path, self.headers.get("Authorization"), self.headers.get("Cookie")))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if self.path == "/capture/responses":
                self.wfile.write(wire(sample_events("collision")))
                return
            try:
                # A dispatched collision remains visible even after the client disconnects.
                self.wfile.write(wire(sample_events("collision")[:4]))
                self.wfile.flush()
                opened.set()
                while not shutdown.wait(0.02):
                    self.wfile.write(b": still open\n\n")
                    self.wfile.flush()
            except OSError:
                closed.set()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", traffic, opened, closed
        finally:
            shutdown.set()
            server.shutdown()
            thread.join(timeout=3)


def plan(url, *names, **options):
    budget = {"requests": 3, "bytes": 65536, "seconds": 10, "tokens": 64,
              "retries": 0, "redirects": 0, **options}
    return scenarios.Plan(scenarios.base_url(url), names, "demo", scenarios.limits(budget), True)


class LoopbackTests(unittest.TestCase):
    def test_preview_budget_and_unapproved_redirect(self):
        settings = {"OAT_API_KEY": MARKER, "NO_PROXY": "", "no_proxy": "",
                    "http_proxy": "http://127.0.0.1:1", "HTTP_PROXY": "http://127.0.0.1:1"}
        with simulator() as (target, traffic, _, _), patch.dict(os.environ, settings):
            selected = plan(target + "/v1", "models", "basic", retries=1, redirects=1)
            self.assertEqual(selected.preview()["max_attempts"], 3)
            zero = asyncio.run(live.execute(plan(target, "models", requests=0)))
            self.assertEqual(zero.stop, "request_budget")
            self.assertFalse(traffic)
            report = live_results.summarize(asyncio.run(live.execute(selected)))
            self.assertEqual(report["stop"], "request_budget")
            self.assertEqual([row["status"] for row in report["attempts"]], ["retry", "redirect", "observed"])
            self.assertEqual([row[0] for row in traffic], ["/v1/models", "/v1/models", "/v1/models/"])
            denied = asyncio.run(live.execute(plan(target + "/redirect", "models", redirects=1)))
            self.assertEqual(denied.attempts[0].end, "blocked_redirect")
            self.assertEqual(len(traffic), 4)
            self.assertTrue(all(auth == "Bearer " + MARKER and cookie is None for _, auth, cookie in traffic))

    def test_save_an_active_run_and_share_after_shutdown(self):
        def command(*args, expected=1):
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(cli.run([*args, "--json"]), expected)
            self.assertNotIn(MARKER, output.getvalue())
            return json.loads(output.getvalue())

        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / "private")
            shared = Path(temp) / "share"
            with simulator() as (target, traffic, _, _), patch.dict(os.environ, {"OAT_API_KEY": MARKER}):
                report = command("live", "--target", target + "/capture", "--scenario", "stream",
                                 "--model", "demo", "--execute", "--save-private", path, "--use-token")
                self.assertEqual(len(traffic), 1)
            self.assertEqual(command("inspect-run", path), report)
            preview = command("report-run", path, "--attempt", "1")
            saved = command("report-run", path, "--attempt", "1", "--save", str(shared))
            self.assertEqual(preview, saved)
            self.assertEqual((shared / "report.md").read_text(encoding="utf-8"), saved["markdown"])
            self.assertEqual(json.loads((shared / "case.json").read_bytes()), saved["case"])
            self.assertEqual(command("replay", str(shared / "case.json"), expected=0)["outcome"], "pass")

    def test_cancel_stream_and_reopen_after_shutdown(self):
        async def cancel_after_read(selected):
            received = asyncio.Event()
            prefix = wire(sample_events("collision")[:4])

            class Reader(live.StreamEnd):
                def __call__(self, data):
                    end = super().__call__(data)
                    if data.startswith(prefix):
                        received.set()
                    return end

            with patch.object(live, "StreamEnd", Reader):
                job = asyncio.create_task(live.execute(selected))
                try:
                    await asyncio.wait_for(received.wait(), 5)
                finally:
                    job.cancel()
                return await asyncio.wait_for(job, 5)

        with simulator() as (target, traffic, opened, closed), patch.dict(os.environ, {"OAT_API_KEY": MARKER}):
            run = asyncio.run(cancel_after_read(plan(target, "stream", "models")))
            self.assertTrue(opened.wait(1))
            self.assertEqual(run.stop, "cancelled")
            self.assertTrue(closed.wait(3))
            self.assertEqual([row[0] for row in traffic], ["/responses"])
            report = live_results.summarize(run)
            self.assertEqual(report["attempts"][0]["status"], "conflict")
        reopened = run_record.read_run(run.raw())
        self.assertEqual(live_results.summarize(reopened), report)
        share = live_results.preview(reopened, 1)
        self.assertEqual(share["case"]["expect"]["rule"], "index.collision")
        self.assertNotIn(MARKER, json.dumps([share, report]))
