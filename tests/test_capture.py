from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
import tempfile
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
import asyncio
import builtins
import gzip
import io
import os
import json
import logging

import httpx

from src import capture, cli, server, transport
from src.samples import sample_events, wire

CLIENT = httpx.AsyncClient
LOCAL = "http://127.0.0.1:8123"
UI = {"HX-Request": "true", "Origin": LOCAL, "Sec-Fetch-Site": "same-origin"}
BODY = {"url": "https://upstream.invalid/v1/responses", "token": "private-token",
        "body": '{"input":"private-prompt","stream":false}'}


class CaptureTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.browser = await self.enterAsyncContext(CLIENT(
            transport=httpx.ASGITransport(app=capture.local), base_url=LOCAL, trust_env=False))
        self.raw = wire(sample_events("collision"))
        self.content_type = "text/event-stream"
        self.status = 200
        self.requests = []

        def upstream(request):
            self.requests.append(request)
            if isinstance(self.raw, httpx.Response):
                return self.raw
            return httpx.Response(self.status, content=self.raw, headers={"content-type": self.content_type})

        tls_context = object()

        def mock(**options):
            self.assertFalse(options["follow_redirects"])
            self.assertFalse(options["trust_env"])
            self.assertIs(options["verify"], tls_context)
            self.assertLess(options["timeout"].connect, capture.CAPTURE_SECONDS)
            return CLIENT(transport=httpx.MockTransport(upstream), **options)

        self.enterContext(patch.object(capture.httpx, "AsyncClient", mock))
        self.enterContext(patch.object(server, "build_tls_options", return_value=tls_context))

    async def test_default_does_not_read_capture_input(self):
        async def untrusted():
            raise AssertionError("upload was consumed")
            yield b""
        async with CLIENT(transport=httpx.ASGITransport(app=server.app), base_url=LOCAL) as client:
            response = await client.post("/capture", headers=UI, content=untrusted())
            self.assertIn(response.status_code, (404, 405))
            self.assertNotIn("start_capture", (await client.get("/")).text)
            rejected = await client.post("/api-call", headers={**UI, "Content-Type": "text/event-stream"},
                                         content=untrusted())
            self.assertIn("Expected text fields", rejected.text)
            with patch("starlette.formparsers.SpooledTemporaryFile") as spooled:
                denied = await client.post("/api-call", headers=UI, files={"recording": self.raw})
                self.assertIn("Expected text fields", denied.text)
                spooled.assert_not_called()
        page = await self.browser.get("/")
        self.assertIn("start_capture", page.text)
        self.assertEqual(page.headers["Referrer-Policy"], "same-origin")
        self.assertFalse(self.requests)

    def test_timeline_respects_lost_boundaries_and_correct_id_fields(self):
        for change in ("sequence", "identity", "start"):
            events = sample_events("control")
            if change == "sequence":
                events[4]["sequence_number"] = 0
            elif change == "identity":
                events.insert(4, {"type": "response.in_progress", "response": {"id": "other"}})
            else:
                del events[0]["response"]["id"]
            page = capture.timeline(wire(events))
            self.assertTrue(page["report"]["gaps"])
            self.assertFalse(any(row["opening"] for row in page["events"]))
        events = sample_events("control")
        events[4]["item"] = {"id": "B"}
        events[5]["item"] = {"id": "B"}
        del events[5]["item_id"]
        page = capture.timeline(wire(events))
        self.assertEqual(page["events"][4]["opening"], 3)
        self.assertIsNone(page["events"][5]["opening"])

    def test_private_evidence_includes_completed_arguments_names_and_final_items(self):
        for key in ("name", "arguments"):
            events = sample_events("control")
            events[8][key] = "<private>"
            page = capture.timeline(wire(events))
            self.assertEqual(page["report"]["finding"]["at"]["event"], 9)
            self.assertEqual(json.loads(page["events"][8]["evidence"])[key], "<private>")
            self.assertNotIn("private", json.dumps(page["share"]))
        events = sample_events("control")
        output = events[-1]["response"]["output"]
        output[1] = {**output[1], "arguments": "<private>"}
        page = capture.timeline(wire(events))
        final = json.loads(page["events"][-1]["evidence"])["response"]["output"]
        self.assertEqual(final[1]["arguments"], "<private>")
        self.assertEqual(page["report"]["finding"]["rule"], "output.final")
        self.assertNotIn("private", json.dumps(page["share"]))

    async def test_guards(self):
        for headers in ({}, {"HX-Request": "true"}, {**UI, "Origin": "https://127.0.0.1:8123"},
                        {**UI, "Origin": "http://other.invalid"}, {**UI, "Sec-Fetch-Site": "cross-site"},
                        {**UI, "Host": "other.invalid", "Origin": "http://other.invalid"}):
            result = await self.browser.post("/capture", headers=headers, json=BODY)
            self.assertIn(result.status_code, (400, 403))
        async with CLIENT(transport=httpx.ASGITransport(app=capture.local,
                                                       client=("192.0.2.1", 15)), base_url=LOCAL) as remote:
            self.assertEqual((await remote.post("/capture", headers=UI, json=BODY)).status_code, 403)
        self.assertFalse(self.requests)

    async def test_only_accept_the_request_form(self):
        for update in ({"file": "secret.sse"}, {"body": "[]"}, {"url": "file:///v1/responses"},
                       {"url": "http://private@upstream.invalid/v1/responses"},
                       {"url": "https://upstream.invalid/v1/responses?private"},
                       {"url": "https://upstream.invalid/%761/responses"},
                       {"url": "https://upstream.invalid/\n/v1/responses"},
                       {"url": "https://upstream.invalid/" + "p" * 4100 + "/v1/responses"},
                       {"token": "private\nheader"}, {"body": '{"tools":[{"type":"external"}]}'},
                       {"body": "x" * capture.FORM_LIMIT}):
            reply = await self.browser.post("/capture", headers=UI, json={**BODY, **update})
            self.assertEqual(reply.status_code, 400)
            self.assertNotIn("private", reply.text)
        upload = await self.browser.post("/capture", headers=UI, files={"recording": self.raw})
        self.assertEqual(upload.status_code, 400)
        self.assertFalse(self.requests)

    async def test_local_example(self):
        reply = await self.browser.post("/capture", headers=UI, json={"example": "collision"})
        self.assertEqual(reply.json()["report"]["finding"]["rule"], "index.collision")
        self.assertFalse(self.requests)

    async def test_same_evidence_as_cli_and_no_autosave(self):
        with self.assertLogs(level=logging.INFO) as logs:
            logging.info("test start")
            # Path.open delegates to io.open. Include both text and descriptor APIs.
            with (patch("builtins.open", wraps=builtins.open) as standard,
                  patch("io.open", wraps=io.open) as paths,
                  patch("os.open", wraps=os.open) as descriptors):
                reply = await self.browser.post("/capture", headers=UI, json=BODY)
            for args, kwargs in standard.call_args_list + paths.call_args_list:
                mode = kwargs.get("mode", args[1] if len(args) > 1 else "r")
                self.assertFalse(set(mode).intersection("wax+"))
            for args, kwargs in descriptors.call_args_list:
                flags = kwargs["flags"] if "flags" in kwargs else args[1]
                self.assertFalse(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.headers["cache-control"], "no-store")
        page = reply.json()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "recording.sse"
            path.write_bytes(self.raw)
            for command, field in (("inspect", "report"), ("report", "share")):
                stdout = StringIO()
                with redirect_stdout(stdout):
                    status = cli.run([command, str(path), "--at", "client-input", "--json"])
                self.assertEqual(status, 1)
                self.assertEqual(page[field], json.loads(stdout.getvalue()))
        self.assertEqual(page["events"][3]["item"], "B")
        self.assertEqual(page["calls"][0]["assembled"], '{"n":1}')
        self.assertEqual([(c["item"], c["fragments"]) for c in page["calls"]], [("A", 2), ("B", 2)])
        self.assertEqual([e["opening"] for e in page["events"][4:8]], [3, 4, 3, 4])
        self.assertIsNotNone(page["share"]["case"])
        request, = self.requests
        self.assertTrue(json.loads(request.content)["stream"])
        self.assertFalse(json.loads(request.content)["store"])
        self.assertEqual(request.headers["Authorization"], "Bearer private-token")
        self.assertNotIn("private-", "\n".join(logs.output) + reply.text)
        self.assertNotIn("private-", (await self.browser.get("/")).text)

    async def test_reject_otherwise_valid_inputs_at_the_documented_limits(self):
        plain = await self.browser.post("/capture", headers={**UI, "Content-Type": "text/plain"},
                                        content=json.dumps(BODY))
        self.assertEqual(plain.status_code, 400)
        self.assertEqual(plain.json()["error"], "Expected the local request form.")
        large = {**BODY, "body": json.dumps({"input": "a" * capture.FORM_LIMIT})}
        response = await self.browser.post("/capture", headers=UI, json=large)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "Request form exceeds 512 KiB.")
        self.assertFalse(self.requests)
        # Each heartbeat fits the event limit and the complete recording is valid.
        self.raw = (b":" + b"a" * 8192 + b"\n\n") * 256 + self.raw
        reply = await self.browser.post("/capture", headers=UI, json=BODY)
        self.assertEqual(reply.status_code, 502)
        self.assertIn("Capture exceeds the 2 MiB limit.", reply.json()["error"])
        self.assertIn("may have been processed", reply.text)

    async def test_interrupted_read_encoding_and_tls_advice(self):
        class Broken(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b": heartbeat\n\n"
                raise httpx.ReadError("private")

        for extra, reason in (({}, "interrupted"), ({"Content-Encoding": "unsupported"}, "encoding")):
            headers = {"Content-Type": "text/event-stream", **extra}
            self.raw = httpx.Response(200, stream=Broken(), headers=headers)
            reply = await self.browser.post("/capture", headers=UI, json=BODY)
            self.assertEqual(reply.status_code, 502)
            self.assertIn(reason, reply.text)
            self.assertIn("may have been processed", reply.text)
            self.assertNotIn("private", reply.text)
        with patch.object(server, "build_tls_options", side_effect=ValueError("private path")):
            reply = await self.browser.post("/capture", headers=UI, json=BODY)
        self.assertEqual(len(self.requests), 2)
        self.assertIn("TLS configuration error", reply.text)
        self.assertIn("No request was sent", reply.text)
        self.assertNotIn("private", reply.text)

    async def test_capture_preserves_only_the_safe_tls_diagnostic(self):
        for error in (server.TLSConfigurationError("Check SSL_CERT_DIR."),
                      ValueError("private path"), PermissionError("private path")):
            with patch.object(server, "build_tls_options", side_effect=error):
                reply = await self.browser.post("/capture", headers=UI, json=BODY)
            self.assertEqual(reply.status_code, 400)
            message = reply.json()["error"]
            self.assertIn("TLS configuration error", message)
            self.assertIn("No request was sent", message)
            self.assertEqual("SSL_CERT_DIR" in message, isinstance(error, server.TLSConfigurationError))
            self.assertNotIn("private", message)
        self.assertFalse(self.requests)

    async def test_failure_paths(self):
        for status, media, raw in [(307, "text/event-stream", b"private-redirect"),
                                   (403, "text/event-stream", b"private-error"),
                                   (200, "text/html", b"<private>"),
                                   (200, "text/event-stream", b"data: private\n\n"),
                                   (200, "text/event-stream", b"x" * (transport.RESPONSE_LIMIT + 1))]:
            self.status, self.content_type, self.raw = status, media, raw
            result = await self.browser.post("/capture", headers=UI, json=BODY)
            self.assertEqual(result.status_code, 502)
            self.assertIn("may have been processed", result.text)
            self.assertNotIn("private", result.text)

    async def test_dispatched_terminal_stops_an_open_connection(self):
        for separator in (b"\n\n", b"\r\r", b"\r\n\r\n", b"\n\r", b"\r\n\r"):
            for terminal in (b'data: {"type":"response.completed","response":{"id":"demo",'
                              b'"status":"completed","output":[]}}',
                             b'data: {"type":"response.failed","response":{"id":"demo"}}',
                             b'data: {"type":"response.incomplete","response":{"id":"demo"}}',
                             b"data: [DONE]"):
                raw = b'data: {"type":"response.created","response":{"id":"demo"}}' + separator
                raw += terminal + separator
                closed = asyncio.Event()

                class Continuing(httpx.AsyncByteStream):
                    async def __aiter__(self):
                        for byte in raw:
                            yield bytes([byte])
                        raise AssertionError("Reader waited past the terminal event")

                    async def aclose(self):
                        closed.set()

                self.raw = httpx.Response(200, stream=Continuing(), headers={"Content-Type": self.content_type})
                reply = await self.browser.post("/capture", headers=UI, json=BODY)
                self.assertEqual(reply.status_code, 200)
                # A single CR ends the blank line. The final optional LF
                # has not arrived yet on a byte-at-a-time connection.
                delivered = raw[:-1] if separator == b"\r\n\r\n" else raw
                self.assertEqual(reply.json()["report"]["bytes"], len(delivered))
                self.assertEqual(reply.json()["report"], capture.timeline(delivered)["report"])
                self.assertEqual(capture.StreamEnd()(raw), len(raw))
                self.assertTrue(closed.is_set())
        prefix = b'data: {"type":"response.completed"}\n'
        self.assertIsNone(capture.StreamEnd()(prefix))
        detector = capture.StreamEnd()
        self.assertIsNone(detector(prefix))
        self.assertEqual(detector(prefix + b"\n: heartbeat\n\n"), len(prefix) + 1)
        self.assertIsNone(capture.StreamEnd()(b': response.completed\n\ndata: {"type":"ping"}\n\n'))

    async def test_only_the_stream_start_can_have_a_byte_order_mark(self):
        bom = b"\xef\xbb\xbf"
        terminal = b"data: [DONE]\n\n"
        self.assertEqual(capture.StreamEnd()(bom + terminal), len(bom + terminal))
        rows = sample_events("collision")
        for separator in (b"\n", b"\r", b"\r\n"):
            raw = (bom + wire(rows[:2]) + bom + terminal + wire(rows[2:])).replace(b"\n", separator)
            for step in (1, 7, len(raw)):
                detector = capture.StreamEnd()
                for start in range(0, len(raw), step):
                    stop = detector(raw[:start + step])
                    if stop is not None:
                        break
                self.assertIn(stop, [len(raw), len(raw) - 1] if separator == b"\r\n" else [len(raw)])
                finding = capture.timeline(raw[:stop])["report"]["finding"]
                self.assertEqual((finding["rule"], finding["at"]["event"]), ("index.collision", 4))
            self.raw = raw
            reply = await self.browser.post("/capture", headers=UI, json=BODY)
            self.assertEqual(reply.json()["report"], capture.timeline(raw)["report"])

    async def test_trailing_heartbeat_cannot_hide_a_terminal_within_the_limit(self):
        raw = self.raw + b": heartbeat after the terminal\n\n"
        for limit in (len(self.raw) - 1, len(self.raw), len(self.raw) + 10):
            for consumed in (False, True):
                class Stream(httpx.AsyncByteStream):
                    async def __aiter__(self):
                        yield raw

                reply = httpx.Response(200, content=raw) if consumed else httpx.Response(200, stream=Stream())
                with patch.object(transport, "RESPONSE_LIMIT", limit):
                    body = await transport.read_body(reply, limit, stop_at=capture.StreamEnd())
                self.assertEqual(body.truncated, limit < len(self.raw))
                self.assertEqual(body.data, self.raw[:limit])

    def test_errors_are_visible_in_private_evidence_only(self):
        for event in ({"type": "response.failed", "response": {"id": "demo", "error": {"message": "private"}}},
                      {"type": "response.incomplete", "response": {"id": "demo",
                                                                   "incomplete_details": {"reason": "private"}}},
                      {"type": "error", "error": {"message": "private"}},
                      {"type": "error", "message": "private", "code": "code"}):
            page = capture.timeline(wire([sample_events("control")[0], event]))
            self.assertIn("private", page["events"][1]["evidence"])
            self.assertNotIn("private", json.dumps([page["report"], page["share"]]))

    async def test_compressed_terminal_still_requires_an_intact_trailer(self):
        raw = gzip.compress(self.raw)
        headers = {"Content-Type": self.content_type, "Content-Encoding": "gzip"}
        for intact in (True, False):
            class Encoded(httpx.AsyncByteStream):
                async def __aiter__(self):
                    yield raw[:-4]
                    if intact:
                        yield raw[-4:]

            self.raw = httpx.Response(200, stream=Encoded(), headers=headers)
            reply = await self.browser.post("/capture", headers=UI, json=BODY)
            if intact:
                self.assertEqual(reply.status_code, 200)
                self.assertEqual(reply.json()["report"]["finding"]["rule"], "index.collision")
            else:
                self.assertEqual(reply.status_code, 502)
                self.assertIn("damaged response encoding", reply.text)

    async def test_pre_connection_failures_are_distinct(self):
        for error, expected in ((httpx.ConnectError, 502), (httpx.ConnectTimeout, 504)):
            with patch.object(CLIENT, "stream", side_effect=error("private")):
                reply = await self.browser.post("/capture", headers=UI, json=BODY)
            self.assertEqual(reply.status_code, expected)
            self.assertIn("No request was sent", reply.text)
            self.assertNotIn("may have been processed", reply.text)
            self.assertNotIn("private", reply.text)
        form = await self.browser.post("/capture", headers=UI, json={**BODY, "body": "{"})
        self.assertEqual(form.status_code, 400)
        self.assertNotIn("may have been processed", form.text)
        self.assertFalse(self.requests)

    def test_explicit_loopback_only(self):
        with patch("uvicorn.run") as start, redirect_stderr(StringIO()):
            self.assertEqual(cli.run(["web", "--local", "--port", "9001"]), 0)
            self.assertEqual(cli.run(["web", "--local", "--port", "70000"]), 2)
            self.assertEqual(cli.run(["web"]), 2)
            start.assert_called_once_with(capture.local, host="127.0.0.1", port=9001,
                                          proxy_headers=False, access_log=False)

    def test_grouping_is_scoped_to_one_unambiguous_open_call(self):
        events = sample_events("control")
        page = capture.timeline(wire(events * 2))
        self.assertEqual([x["attempt"] for x in page["calls"]], [1, 1, 2, 2])
        for pos, original in ((3, 2), (9, 4), (10, 4)):
            events = sample_events("control")
            events.insert(pos, events[original].copy())
            for i, event in enumerate(events):
                event["sequence_number"] = i
            page = capture.timeline(wire(events))
            if original == 2:
                self.assertEqual(page["calls"][0]["fragments"], 0)
            else:
                self.assertIsNone(page["events"][pos]["opening"])
                self.assertEqual(page["calls"][0]["fragments"], 2)

    async def test_stalled_form_times_out_before_any_request(self):
        async def stalled():
            yield b"{"
            await asyncio.Event().wait()

        with patch.object(capture, "CAPTURE_SECONDS", 0.1):
            result = await self.browser.post("/capture", headers={**UI, "Content-Type": "application/json"},
                                             content=stalled())
        self.assertEqual(result.status_code, 408)
        self.assertIn("No request was sent", result.text)
        self.assertNotIn("may have been processed", result.text)
        self.assertFalse(self.requests)

    async def test_deadline_and_disconnect(self):
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def observe(_):
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                stopped.set()

        with patch.object(capture, "observe", observe):
            with patch.object(capture, "CAPTURE_SECONDS", 0.1):
                result = await self.browser.post("/capture", headers=UI, json=BODY)
                self.assertEqual(result.status_code, 504)
                self.assertIn("may have been processed", result.text)
                self.assertTrue(stopped.is_set())
            started.clear()
            stopped.clear()
            headers = {**UI, "Host": LOCAL.split("//")[1], "Content-Type": "application/json"}
            wire_headers = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
            scope = {"type": "http", "method": "POST", "path": "/capture",
                     "client": ("127.0.0.1", 1500), "headers": wire_headers, "query_string": b""}
            sent = False

            async def receive():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": json.dumps(BODY).encode()}
                await started.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                pass

            async with asyncio.timeout(2):
                await capture.local(scope, receive, send)
            self.assertTrue(stopped.is_set())
        self.assertFalse(self.requests)
