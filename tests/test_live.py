"""Instrument every outbound request. No scenario needs an account or a model."""

import asyncio
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from itertools import product
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import httpx
from jsonschema import Draft202012Validator

from src import cli, live, live_results, run_record, scenarios
from src.recording import InputError, parse
from src.samples import sample_events, wire

SECRET = "private-marker-8871"
BASE = "https://service.invalid/gateway/v1"
SSE = {"Content-Type": "text/event-stream"}


def validate(name, value):
    path = Path(__file__).resolve().parents[1] / "docs" / "schemas" / (name + "-v1.json")
    schema = json.loads(path.read_bytes())
    Draft202012Validator(schema).validate(value)


def args(*names, target=BASE, extra=()):
    flags = ["live", "--target", target, "--model", "synthetic"]
    for name in names:
        flags.extend(["--scenario", name])
    return [*flags, *extra]


def plan(*names, **options):
    parsed = cli.parser().parse_args(args(*names))
    return scenarios.Plan.create(type(parsed)(**{**vars(parsed), **options}))


def cli_result(command, expected):
    out, err = StringIO(), StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        status = cli.run([*command, "--json"])
    assert status == expected, (status, out.getvalue()[:100])
    assert SECRET not in out.getvalue() + err.getvalue()
    return json.loads(out.getvalue())


def message(text="OK"):
    return {"type": "message", "id": "m", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text}]}


def tool():
    return {"type": "function_call", "name": "demo_echo", "arguments": '{"n":7}',
            "id": "a", "call_id": "c", "status": "completed"}


def stream(item):
    events = sample_events("control")[:2]
    opened = {**item, "status": "in_progress"}
    if item["type"] == "function_call":
        opened["arguments"] = ""
    else:
        opened["content"] = []
    events.append({"type": "response.output_item.added", "output_index": 0, "item": opened})
    if item["type"] == "function_call":
        for kind, field in (("delta", "delta"), ("done", "arguments")):
            events.append({"type": "response.function_call_arguments." + kind, "output_index": 0,
                           "item_id": "a", field: item["arguments"]})
    events.append({"type": "response.output_item.done", "output_index": 0, "item": item})
    events.append({"type": "response.completed",
                   "response": {"id": "demo", "status": "completed", "output": [item]}})
    for i, event in enumerate(events):
        event["sequence_number"] = i
    return httpx.Response(200, content=wire(events), headers=SSE)


def answer(item):
    return httpx.Response(200, json={"status": "completed", "output": [item]})


class PlannerTests(unittest.TestCase):
    def test_preview_and_exhausted_plans_have_no_connections(self):
        with patch("socket.getaddrinfo", side_effect=AssertionError), patch.object(
            live.httpx, "AsyncClient", side_effect=AssertionError("network")
        ), patch.dict(os.environ, {"OAT_API_KEY": SECRET}):
            values = args("models", "tool", extra=["--use-token", "--retries", "1"])
            result = cli_result(values, 0)
            validate("plan", result)
            self.assertEqual(result["target"], BASE)
            self.assertEqual(result["max_attempts"], 3)
            self.assertEqual(result["steps"][1]["max_output_tokens"], 64)
            with patch.object(asyncio, "run", side_effect=AssertionError("unexpected event loop")):
                for key in ("requests", "bytes"):
                    result = cli_result([*values, "--execute", "--" + key, "0"], 3)
                    self.assertFalse(result["attempts"])
        with self.assertRaises(InputError):
            plan("models", "models")
        for bad in ({"bytes": -1}, {"retries": 8}, {"seconds": 0}, {"tokens": 0}, {"requests": 25}):
            with self.assertRaises(InputError):
                plan("stream", **bad)

    def test_preview_names_the_used_model_and_calculates_the_upper_bound(self):
        for names, maximum in [(("models",), 4), (("basic", "tool"), 8)]:
            selected = plan(*names, requests=20, redirects=1, retries=2)
            result = selected.preview()
            validate("plan", {**result, "save_private": False})
            self.assertEqual(result["max_attempts"], maximum)
            self.assertEqual(result["model"], None if names == ("models",) else "synthetic")
            self.assertEqual("Model: synthetic" in live_results.describe(result), names != ("models",))
        self.assertEqual(plan("tool", requests=10, bytes=0).preview()["max_attempts"], 0)

    def test_validate_private_destination_and_token_before_sending(self):
        with patch.object(live.httpx, "AsyncClient", side_effect=AssertionError("network")):
            for path in ("", "-", "//service.invalid/share/run", "https://service.invalid/run"):
                cli_result(args("models", extra=["--save-private", path]), 2)
            for value in (None, "", "a b", "a\n", "é", "x" * 8193):
                with patch.dict(os.environ, {}):
                    if value is None:
                        os.environ.pop("OAT_API_KEY", None)
                    else:
                        os.environ["OAT_API_KEY"] = value
                    cli_result(args("models", extra=["--execute", "--use-token"]), 2)

    def test_late_keyboard_interrupt_keeps_the_completed_record(self):
        run_loop = asyncio.run

        def late_interrupt(coroutine):
            run_loop(coroutine)
            raise KeyboardInterrupt

        selected = plan("basic")
        attempt = run_record.Attempt("basic", 200, "json", "complete", bytearray(answer(message()).content))
        record = run_record.Run(selected.names, selected.budget, [attempt])
        with tempfile.TemporaryDirectory() as temp, patch.object(live, "execute", return_value=record):
            dest = Path(temp) / "private"
            with patch.object(asyncio, "run", side_effect=late_interrupt), self.assertRaises(KeyboardInterrupt):
                cli.run(args("basic", extra=["--execute", "--save-private", str(dest)]))
            self.assertEqual(run_record.read_run(dest.read_bytes()), record)

    def test_setup_and_failed_writes_clean_up_only_the_reserved_file(self):
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp) / "private"
            command = args("basic", extra=["--execute", "--save-private", str(dest)])
            with patch.object(live.httpx, "AsyncClient", side_effect=OSError(SECRET)):
                result = cli_result(command, 2)
                self.assertIn("Cannot initialize the connection", result["message"])
            self.assertFalse(dest.exists())
            body = bytearray(answer(message(SECRET)).content)
            attempt = run_record.Attempt("basic", 200, "json", "complete", body)
            record = run_record.Run(("basic",), plan("basic").budget, [attempt])
            for replace in (False, True):
                def faulty_open(*a, **kw):
                    original = open(*a, **kw)

                    def faulty_write(data):
                        original.write(data[:2])
                        original.close()
                        if replace:
                            dest.rename(dest.with_suffix(".partial"))
                            dest.write_bytes(b"keep")
                        raise OSError(SECRET)

                    return Mock(wraps=original, write=faulty_write)

                with patch.object(live, "execute", return_value=record), patch(
                    "src.live_cli.open", side_effect=faulty_open, create=True
                ):
                    result = cli_result(command, 2)
                    validate("error", result)
                    self.assertIn("model_choice", result["message"])
                    self.assertIn("HTTP 200", result["message"])
                if replace:
                    self.assertEqual(dest.read_bytes(), b"keep")
                else:
                    self.assertFalse(dest.exists())

    def test_cancelled_conflict_keeps_exit_130_on_reopening(self):
        attempt = run_record.Attempt("stream", 200, "sse", "cancelled",
                                     bytearray(wire(sample_events("collision")[:4])))
        run = run_record.Run(("stream",), plan("stream").budget, [attempt], stop="cancelled")
        with tempfile.TemporaryDirectory() as temp, patch.object(live, "execute", return_value=run):
            dest = str(Path(temp) / "private")
            report = cli_result(args("stream", extra=["--execute", "--save-private", dest]), 130)
            self.assertEqual(report["outcome"], "fail")
            self.assertEqual(cli_result(["inspect-run", dest], 130), report)

    def test_target_validation(self):
        for target in ("https://service.invalid/v1", "http://127.0.0.1:8000/v1", "http://[::1]:8000"):
            self.assertEqual(scenarios.base_url(target + "/"), target)
        for address in ("http://remote.invalid", "https://a@b", "https://a:0", "https://a?b",
                        "https://a#b", "https://a/..", "https://a/%2F", "file:///data", "https://a\\b",
                        "https://a:70000", "https://a//b", "https://a\tb", "https://[::1]other"):
            with self.assertRaises(InputError):
                scenarios.base_url(address)
        with self.assertRaises(InputError):
            plan("stream", model=None)

    def test_destination_file_reserved_before_execution(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(live, "execute") as execute:
            existing = Path(temp) / SECRET
            existing.write_bytes(b"keep")
            cli_result(args("models", extra=["--execute", "--save-private", str(existing)]), 2)
            execute.assert_not_called()
            self.assertEqual(existing.read_bytes(), b"keep")


class ScenarioTests(unittest.IsolatedAsyncioTestCase):
    async def observed(self, selected, responses):
        self.seen = []
        replies = iter(responses)

        def reply(request):
            self.seen.append(request)
            try:
                value = next(replies)
            except StopIteration:
                raise AssertionError("Unexpected attempt") from None
            if isinstance(value, Exception):
                raise value
            return value

        record = await live.execute(selected, transport=httpx.MockTransport(reply))
        self.private = record.raw()
        result = live_results.summarize(record)
        self.assertEqual(result, live_results.summarize(run_record.read_run(self.private)))
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertNotIn(BASE, json.dumps(result))
        validate("live", result)
        validate("run", json.loads(self.private))
        return result

    async def test_only_selected_and_strictly_inert_requests(self):
        probes = scenarios.SCENARIOS
        result = await self.observed(plan(*probes, requests=len(probes)), [
            httpx.Response(200, json={"data": [{"id": SECRET}]}), answer(message()), stream(message()),
            answer(tool()), stream(tool()), answer(message("7")), answer(message('{"n":7}')),
            httpx.Response(400, json={"error": {"message": SECRET}}),
        ])
        self.assertEqual(result["outcome"], "pass")
        self.assertEqual(self.seen[0].method, "GET")
        for name, request in zip(probes, self.seen, strict=True):
            self.assertEqual(str(request.url), BASE + scenarios.path(name))
            self.assertNotIn("Authorization", request.headers)
            if name != "models":
                body = json.loads(request.content)
                self.assertFalse(body["store"])
                self.assertEqual(body["max_output_tokens"], 64)
                self.assertNotIn(SECRET, request.content.decode())
        result = await self.observed(plan("tool", "tool-result"), [
            answer({**tool(), "name": SECRET, "arguments": SECRET}), answer(message("7")),
        ])
        self.assertEqual(result["outcome"], "inconclusive")
        self.assertEqual(result["attempts"][0]["status"], "model_choice")
        self.assertEqual(len(self.seen), 2)
        self.assertNotIn(SECRET, self.seen[-1].content.decode())
        self.assertEqual(json.loads(self.seen[-1].content)["input"][-1]["output"], '{"n":7}')

    async def test_retries_and_redirects_share_one_request_budget(self):
        slash = "/gateway/v1/responses/"
        with patch.dict(os.environ, {"OAT_API_KEY": SECRET}):
            result = await self.observed(plan("basic", "tool", retries=1, redirects=1, use_token=True), [
                httpx.Response(307, headers={"Location": slash, "Set-Cookie": "forward=forbidden"}),
                httpx.Response(503), answer(message()),
            ])
        self.assertEqual(result["stop"], "request_budget")
        self.assertEqual([a["status"] for a in result["attempts"]], ["redirect", "retry", "observed"])
        self.assertEqual([r.url.path for r in self.seen], [slash[:-1], slash, slash])
        for r in self.seen:
            self.assertEqual(r.headers["Authorization"], "Bearer " + SECRET)
            self.assertNotIn("Cookie", r.headers)
        self.assertNotIn(SECRET.encode(), self.private)
        for target in ["https://other.invalid/", "/other", slash + "?private", "//other.invalid/v1/responses/"]:
            result = await self.observed(plan("basic", redirects=1), [
                httpx.Response(307, headers={"Location": target}),
            ])
            self.assertEqual(result["attempts"][0]["status"], "blocked_redirect")
            self.assertEqual(len(self.seen), 1)

    async def test_per_probe_limits_are_independent_of_the_shared_budget(self):
        catalog = httpx.Response(200, json={"data": [{"id": "test"}]})
        selected = plan("basic", "models", requests=5, retries=1)
        result = await self.observed(selected, [httpx.Response(503), httpx.Response(503), catalog])
        self.assertEqual([a["status"] for a in result["attempts"]], ["retry", "http_error", "observed"])
        raw = json.loads(self.private)
        raw["attempts"][1] = raw["attempts"][0]
        with self.assertRaises(InputError):
            run_record.read_run(json.dumps(raw).encode())
        first = "/gateway/v1/responses/"
        result = await self.observed(plan("basic", "models", requests=5, redirects=1), [
            httpx.Response(307, headers={"Location": first}),
            httpx.Response(308, headers={"Location": first + "/"}), catalog])
        self.assertEqual([a["status"] for a in result["attempts"]], ["redirect", "blocked_redirect", "observed"])
        raw = json.loads(self.private)
        raw["attempts"][1]["end"] = "redirect"
        with self.assertRaises(InputError):
            run_record.read_run(json.dumps(raw).encode())

    async def test_reasoning_content_is_separate_from_message_text(self):
        for name, item in (("stream", message()), ("tool-stream", tool())):
            rows = [e.value for e in parse([stream(item).content]).events]
            for row in rows:
                if "output_index" in row:
                    row["output_index"] = 1
            base = {"id": "reason", "type": "reasoning", "summary": []}
            part = {"type": "reasoning_text", "text": SECRET}
            final = {**base, "content": [part]}
            ref = {"output_index": 0, "content_index": 0, "item_id": "reason"}
            rows[2:2] = [
                {"type": "response.output_item.added", "output_index": 0, "item": base},
                {**ref, "type": "response.content_part.added", "part": {**part, "text": ""}},
                {**ref, "type": "response.reasoning_text.delta", "delta": SECRET},
                {**ref, "type": "response.reasoning_text.done", "text": SECRET},
                {**ref, "type": "response.content_part.done", "part": part},
                {"type": "response.output_item.done", "output_index": 0, "item": final},
            ]
            rows[-1]["response"]["output"].insert(0, final)
            for i, row in enumerate(rows):
                row["sequence_number"] = i
            result = await self.observed(plan(name), [httpx.Response(200, headers=SSE, content=wire(rows))])
            self.assertEqual(result["outcome"], "pass")
            preview = live_results.preview(run_record.read_run(self.private), 1)
            self.assertNotIn(SECRET, json.dumps(preview))

    async def test_complete_terminal_survives_failing_cleanup(self):
        class Body(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield stream(message()).content

            async def aclose(self):
                raise httpx.ReadError(SECRET)

        class Client(httpx.MockTransport):
            async def __aexit__(self, *exc):
                raise httpx.ReadError(SECRET)

        client = Client(lambda request: httpx.Response(200, headers=SSE, stream=Body()))
        run = await live.execute(plan("stream"), transport=client)
        report = live_results.summarize(run_record.read_run(run.raw()))
        self.assertEqual(report["outcome"], "pass")
        self.assertEqual(report["attempts"][0]["stop"], "complete")

    async def test_json_body_end_distinguishes_cleanup_from_read_failure(self):
        body = b'{"data":[{"id":"local"}]}'
        self.assertEqual(len(body), 25)
        for kind, size, status, outcome, exit_code in (
            ("clean", 25, "observed", "pass", 0),
            ("close", 25, "observed", "pass", 0),
            ("read_after_full", 25, "transport", "error", 2),
            ("read_after_prefix", 12, "transport", "error", 2),
            ("closed_read_after_full", 25, "transport", "error", 2),
            ("closed_read_after_prefix", 12, "transport", "error", 2),
            ("closed_then_end", 25, "observed", "pass", 0),
        ):
            with self.subTest(kind=kind):
                class Body(httpx.AsyncByteStream):
                    ended = False
                    close_count = 0

                    async def __aiter__(self):
                        yield body[:12]
                        if kind == "closed_read_after_prefix":
                            await response.aclose()
                        if kind in ("read_after_prefix", "closed_read_after_prefix"):
                            raise httpx.ReadError(SECRET)
                        yield body[12:]
                        if kind in ("closed_read_after_full", "closed_then_end"):
                            await response.aclose()
                        if kind in ("read_after_full", "closed_read_after_full"):
                            raise httpx.ReadError(SECRET)
                        self.ended = True

                    async def aclose(self):
                        self.close_count += 1
                        if kind == "close":
                            raise httpx.ReadError(SECRET)

                source = Body()
                response = httpx.Response(200, stream=source, headers={
                    "Content-Type": "application/json", "Content-Length": str(len(body)),
                })
                report = await self.observed(plan("models"), [response])
                self.assertEqual(len(self.seen), 1)
                self.assertEqual(source.close_count, 1)
                self.assertEqual(source.ended, kind in ("clean", "close", "closed_then_end"))
                self.assertTrue(response.is_closed)
                self.assertEqual(response.num_bytes_downloaded, size)
                self.assertEqual(report["attempts"][0]["bytes"], size)
                self.assertEqual(run_record.read_run(self.private).attempts[0].body, body[:size])
                self.assertEqual(report["attempts"][0]["status"], status)
                self.assertEqual(report["outcome"], outcome)
                with tempfile.TemporaryDirectory() as temp:
                    saved = Path(temp) / "run.json"
                    saved.write_bytes(self.private)
                    self.assertEqual(cli_result(["inspect-run", str(saved)], exit_code), report)

    async def test_early_closed_body_keeps_read_limits_and_interruptions(self):
        body = b'{"data":[{"id":"local"}]}'
        for ending, outcome, exit_code in (
            ("byte_budget", "inconclusive", 3),
            ("deadline", "error", 2),
            ("cancelled", "cancelled", 130),
        ):
            with self.subTest(ending=ending):
                waiting = asyncio.Event()
                traffic = []

                class Body(httpx.AsyncByteStream):
                    close_count = 0
                    ended = False

                    async def __aiter__(self):
                        yield body[:12]
                        # If the byte cap stopped the read, iteration must
                        # never reach this transport-initiated close.
                        await response.aclose()
                        waiting.set()
                        await asyncio.Event().wait()
                        self.ended = True

                    async def aclose(self):
                        self.close_count += 1

                source = Body()
                response = httpx.Response(200, stream=source, headers={
                    "Content-Type": "application/json", "Content-Length": str(len(body)),
                })

                def serve(request):
                    traffic.append(request)
                    return response

                original_streams, streams_at_exit = [], []
                original_chunks = live.chunks

                def observe_chunks(reply):
                    original_streams.append(reply.stream)
                    return original_chunks(reply)

                class Client(httpx.MockTransport):
                    async def __aexit__(self, *exc):
                        streams_at_exit.append(response.stream)
                        await super().__aexit__(*exc)

                selected = plan("models", "basic", bytes=12 if ending == "byte_budget" else 50,
                                seconds=1)
                with patch.object(live, "chunks", side_effect=observe_chunks):
                    job = asyncio.create_task(live.execute(selected, transport=Client(serve)))
                    if ending == "cancelled":
                        await asyncio.wait_for(waiting.wait(), 2)
                        job.cancel()
                    run = await asyncio.wait_for(job, 3)
                self.assertEqual(len(original_streams), 1)
                self.assertEqual(len(streams_at_exit), 1)
                self.assertIs(streams_at_exit[0], original_streams[0])
                self.assertIs(response.stream, original_streams[0])
                self.assertEqual(run.stop, ending)
                self.assertEqual(len(traffic), 1)
                self.assertEqual(source.close_count, 1)
                self.assertFalse(source.ended)
                self.assertEqual(waiting.is_set(), ending != "byte_budget")
                self.assertEqual(response.num_bytes_downloaded, 12)
                self.assertEqual(run.attempts[0].end, ending)
                self.assertEqual(run.attempts[0].body, body[:12])
                report = live_results.summarize(run_record.read_run(run.raw()))
                self.assertEqual(report["outcome"], outcome)
                with tempfile.TemporaryDirectory() as temp:
                    saved = Path(temp) / "run.json"
                    saved.write_bytes(run.raw())
                    self.assertEqual(cli_result(["inspect-run", str(saved)], exit_code), report)

    async def test_terminal_restores_stream_before_transport_exit(self):
        raw = stream(message()).content
        original_streams, streams_at_exit, traffic = [], [], []
        original_chunks = live.chunks

        class Body(httpx.AsyncByteStream):
            close_count = 0
            ended = False

            async def __aiter__(self):
                yield raw
                self.ended = True

            async def aclose(self):
                self.close_count += 1

        source = Body()
        response = httpx.Response(200, headers=SSE, stream=source)

        def serve(request):
            traffic.append(request)
            return response

        def observe_chunks(reply):
            original_streams.append(reply.stream)
            return original_chunks(reply)

        class Client(httpx.MockTransport):
            async def __aexit__(self, *exc):
                streams_at_exit.append(response.stream)
                await super().__aexit__(*exc)

        with patch.object(live, "chunks", side_effect=observe_chunks):
            run = await live.execute(plan("stream"), transport=Client(serve))
        self.assertEqual(len(original_streams), 1)
        self.assertEqual(len(streams_at_exit), 1)
        self.assertIs(streams_at_exit[0], original_streams[0])
        self.assertIs(response.stream, original_streams[0])
        self.assertEqual(len(traffic), 1)
        self.assertEqual(source.close_count, 1)
        self.assertFalse(source.ended)
        self.assertEqual(response.num_bytes_downloaded, len(raw))
        self.assertEqual(run.attempts[0].body, raw)
        self.assertEqual(live_results.summarize(run)["outcome"], "pass")

    async def test_decisive_status_survives_a_short_or_encoded_body(self):
        for code, status, outcome in ((404, "http_error", "error"), (501, "unsupported", "unsupported")):
            reply = httpx.Response(code, content=b"sample page")
            report = await self.observed(plan("basic", bytes=4), [reply])
            self.assertEqual(report["attempts"][0]["status"], status)
            self.assertEqual(report["attempts"][0]["stop"], "byte_budget")
            self.assertEqual(report["outcome"], outcome)
        reply = httpx.Response(501, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b""))
        report = await self.observed(plan("basic"), [reply])
        self.assertEqual(report["attempts"][0]["stop"], "unexpected_encoding")
        self.assertEqual(report["outcome"], "unsupported")
        reply = httpx.Response(422, json={"error": {"message": "invalid"}})
        report = await self.observed(plan("error", bytes=2), [reply])
        self.assertEqual(report["outcome"], "inconclusive")

    async def test_only_a_possible_followup_can_be_selected(self):
        for code in (429, 503):
            report = await self.observed(plan("basic", requests=1, retries=1), [httpx.Response(code)])
            self.assertEqual(report["attempts"][0]["status"], "http_error")
            self.assertEqual(report["outcome"], "error")
        for location in ("https://host:bad/", "/gateway/v1/responses/"):
            reply = httpx.Response(307, headers={"Location": location})
            count = 1 if location.startswith("/") else 3
            report = await self.observed(plan("basic", requests=count, redirects=1), [reply])
            self.assertEqual(report["attempts"][0]["http"], 307)
            self.assertEqual(report["attempts"][0]["status"], "blocked_redirect")

    async def test_interruption_during_close_keeps_the_decided_attempt(self):
        for code, ending in ((200, "complete"), (307, "blocked_redirect"), (503, "retry")):
            for failing in (False, True):
                closing = asyncio.Event()
                traffic = []

                class Body(httpx.AsyncByteStream):
                    async def __aiter__(self):
                        yield stream(message()).content

                    async def aclose(self):
                        closing.set()
                        try:
                            await asyncio.Event().wait()
                        finally:
                            if failing:
                                raise httpx.ReadError(SECRET)

                def serve(request):
                    traffic.append(request)
                    return httpx.Response(code, headers=SSE, stream=Body())

                job = asyncio.create_task(live.execute(plan("stream", "models", retries=1),
                                                       transport=httpx.MockTransport(serve)))
                await asyncio.wait_for(closing.wait(), 2)
                job.cancel()
                run = await asyncio.wait_for(job, 2)
                self.assertEqual(run.stop, "cancelled")
                self.assertEqual(len(traffic), 1)
                self.assertEqual(run_record.read_run(run.raw()).attempts[0].end, ending)

    async def test_payload_value_matters_independently_of_the_tool_name(self):
        for raw in ('{"n":8}', '{"n":7.0}', '{"n":true}', '{"n":7,"extra":1}'):
            item = {**tool(), "arguments": raw}
            for name, response in (("tool", answer(item)), ("tool-stream", stream(item)),
                                   ("structured", answer(message(raw))), ("tool-result", answer(message(raw)))):
                report = await self.observed(plan(name), [response])
                self.assertEqual(report["outcome"], "inconclusive")
                self.assertEqual(report["attempts"][0]["status"], "model_choice")

    async def test_failed_or_unrecognized_observations(self):
        encoded = httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b""))
        html = httpx.Response(200, text="<p>hello</p>", headers={"Content-Type": "text/html"})
        invalid = httpx.Response(200, content=b"{", headers={"Content-Type": "application/json"})
        malformed = httpx.Response(200, content=b"data: {\n\n", headers=SSE)
        for name, response, status, outcome in (
            ("basic", encoded, "unexpected_encoding", "error"),
            ("stream", html, "unexpected_media", "inconclusive"),
            ("models", httpx.Response(200, json={"data": []}), "empty_catalog", "inconclusive"),
            ("basic", invalid, "invalid_json", "error"),
            ("stream", malformed, "invalid_stream", "error"),
            ("error", answer(message()), "error_not_observed", "inconclusive"),
        ):
            report = await self.observed(plan(name), [response])
            self.assertEqual(report["attempts"][0]["status"], status)
            self.assertEqual(report["outcome"], outcome)

    async def test_client_ignores_ambient_settings_and_verifies_certificates(self):
        with patch.object(live.httpx, "AsyncClient", wraps=httpx.AsyncClient) as constructor:
            await self.observed(plan("basic"), [answer(message())])
        options = constructor.call_args.kwargs
        self.assertIs(options["trust_env"], False)
        self.assertIs(options["verify"], True)
        self.assertIs(options["follow_redirects"], False)

    async def test_terminal_ends_the_observation_despite_an_open_connection(self):
        raw = stream(message()).content
        closed = asyncio.Event()

        class Open(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield raw[:-4]
                yield raw[-4:] + b": keepalive\n\n"
                raise AssertionError("Reader waited beyond the terminal")

            async def aclose(self):
                closed.set()

        log = logging.getLogger("httpx")
        prior = log.level
        output = StringIO()
        handler = logging.StreamHandler(output)
        log.addHandler(handler)
        try:
            log.setLevel(logging.INFO)
            result = await self.observed(plan("stream", bytes=len(raw) + 2), [
                httpx.Response(200, stream=Open(), headers=SSE),
            ])
            self.assertEqual(log.level, logging.INFO)
            self.assertEqual(output.getvalue(), "")
        finally:
            log.removeHandler(handler)
            log.setLevel(prior)
        self.assertTrue(closed.is_set())
        self.assertEqual(result["outcome"], "pass")
        self.assertEqual(result["remaining"]["bytes"], 2)
        self.assertEqual(result["attempts"][0]["bytes"], len(raw))

    async def test_visible_text_alone_cannot_prove_the_requested_shape(self):
        for items in ([message(), tool()], [{**message(), "role": "user"}],
                      [{**message(), "content": [*message()["content"], None]}],
                      [message(), {"type": "future"}]):
            reply = httpx.Response(200, json={"status": "completed", "output": items})
            result = await self.observed(plan("basic"), [reply])
            self.assertEqual(result["outcome"], "inconclusive")

    async def test_expired_before_sending(self):
        selected = plan("models")
        run = run_record.Run(selected.names, selected.budget)
        deadline = asyncio.timeout_at(asyncio.get_running_loop().time())
        await live.perform(selected, None, run, {}, deadline)
        self.assertEqual(run.stop, "deadline")
        self.assertEqual(run.attempts, [])

    async def test_explicit_error_fields_override_apparent_success(self):
        for key in ("error", "incomplete_details"):
            for value, expected in ((None, "pass"), ({"reason": SECRET}, "inconclusive")):
                data = {"status": "completed", "output": [message()], key: value}
                report = await self.observed(plan("basic"), [httpx.Response(200, json=data)])
                self.assertEqual(report["outcome"], expected)
        raw = stream(message()).content.replace(b'"status":"in_progress"', b'"status":"failed"', 1)
        report = await self.observed(plan("stream"), [httpx.Response(200, content=raw, headers=SSE)])
        self.assertEqual(report["outcome"], "inconclusive")

    async def test_empty_message_opening_can_omit_content_or_use_null(self):
        for opening, expected in (({}, "pass"), ({"content": None}, "pass"), ({"content": []}, "pass"),
                                  ({"content": {}}, "inconclusive"), ({"content": False}, "inconclusive"),
                                  ({"content": message()["content"]}, "inconclusive")):
            with self.subTest(opening=opening):
                rows = [e.value for e in parse([stream(message()).content]).events]
                del rows[2]["item"]["content"]
                rows[2]["item"].update(opening)
                reply = httpx.Response(200, content=wire(rows), headers=SSE)
                report = await self.observed(plan("stream"), [reply])
                self.assertEqual(report["outcome"], expected)

    async def test_unfinished_item_boundaries_override_a_completed_stream(self):
        for name, item in (("stream", message()), ("tool-stream", tool())):
            for ending in ("added", "done"):
                rows = [e.value for e in parse([stream(item).content]).events]
                event = next(e for e in rows if e["type"] == "response.output_item." + ending)
                event["item"]["status"] = "failed"
                result = await self.observed(plan(name), [httpx.Response(200, content=wire(rows), headers=SSE)])
                self.assertEqual(result["outcome"], "inconclusive")
                self.assertEqual(result["attempts"][0]["status"], "incomplete")

    async def test_probe_verdict_is_separate_from_stream_structure(self):
        result = await self.observed(plan("stream"), [stream(message("NO"))])
        self.assertEqual(result["outcome"], "inconclusive")
        preview = live_results.preview(run_record.read_run(self.private), 1)
        self.assertEqual(preview["outcome"], "inconclusive")
        self.assertIn("Scenario verdict **Inconclusive**", preview["markdown"])
        self.assertIn("## Stream structure only\n\n**Pass**", preview["markdown"])

    async def test_probe_checks_intermediate_outputs_and_closed_text(self):
        for pos, key, update in [
            (0, "response", {"output": [{"type": "message", "id": "alien"}]}),
            (1, "response", {"status": "queued"}),
            (2, "item", {"role": "user"}),
            (-2, "item", message(42)),
            (-2, "item", message("NO")),
        ]:
            rows = [e.value for e in parse([stream(message()).content]).events]
            rows[pos][key].update(update)
            result = await self.observed(plan("stream"), [httpx.Response(200, content=wire(rows), headers=SSE)])
            self.assertEqual(result["outcome"], "inconclusive")
        for extra in (message(None), {**message(), "content": [{"type": "refusal"}]}):
            reply = httpx.Response(200, json={"status": "completed", "output": [tool(), extra]})
            report = await self.observed(plan("tool"), [reply])
            self.assertEqual(report["attempts"][0]["status"], "unexpected_shape")

    async def test_optional_text_events_must_agree_with_the_answer(self):
        for bad in (None, "delta", "text", "part"):
            rows = [e.value for e in parse([stream(message()).content]).events]
            ref = {"item_id": "m", "output_index": 0, "content_index": 0}
            rows[3:3] = [
                {**ref, "type": "response.content_part.added", "part": {"type": "output_text", "text": ""}},
                {**ref, "type": "response.output_text.delta", "delta": "O"},
                {**ref, "type": "response.output_text.delta", "delta": "K" if bad != "delta" else SECRET},
                {**ref, "type": "response.output_text.done", "text": "OK" if bad != "text" else 42},
                {**ref, "type": "response.content_part.done",
                 "part": {"type": "output_text", "text": "OK" if bad != "part" else SECRET}},
            ]
            for i, row in enumerate(rows):
                row["sequence_number"] = i
            result = await self.observed(plan("stream"), [httpx.Response(200, content=wire(rows), headers=SSE)])
            self.assertEqual(result["outcome"], "inconclusive" if bad else "pass")

    async def test_unfinished_items_prevent_a_successful_probe(self):
        for name, item in (("basic", message()), ("tool", tool())):
            result = await self.observed(plan(name), [answer({**item, "status": "incomplete"})])
            self.assertEqual(result["outcome"], "inconclusive")
            self.assertEqual(result["attempts"][0]["status"], "incomplete")

    async def test_incomplete_stream_preserves_direct_evidence(self):
        raw = wire(sample_events("collision"))
        cap = len(wire(sample_events("collision")[:4]))
        result = await self.observed(plan("stream", "tool", bytes=cap), [
            httpx.Response(200, content=raw, headers=SSE),
        ])
        self.assertEqual(len(self.seen), 1)
        self.assertEqual(result["remaining"]["bytes"], 0)
        self.assertEqual(result["stop"], "byte_budget")
        self.assertEqual(result["outcome"], "fail")
        self.assertIn("stop: byte_budget", live_results.describe(result))
        share = live_results.preview(run_record.read_run(self.private), 1)
        validate("share", share)
        self.assertEqual(share["case"]["expect"]["rule"], "index.collision")

    async def test_distinct_observations(self):
        refusal = {**message(), "content": [{"type": "refusal", "refusal": SECRET}]}
        probes = [("refusal", answer(refusal)), ("unsupported", httpx.Response(501)),
                  ("http_error", httpx.Response(404, json={"error": {"code": "model_not_found"}})),
                  ("http_error", httpx.Response(429)), ("transport", httpx.ReadError(SECRET)),
                  ("model_choice", answer(message("other"))), ("access_denied", httpx.Response(401))]
        for status, response in probes:
            result = await self.observed(plan("basic"), [response])
            self.assertEqual(result["attempts"][0]["status"], status)
            self.assertNotEqual(result["outcome"], "pass")
            preview = live_results.preview(run_record.read_run(self.private), 1)
            validate("share", preview)
            self.assertIsNone(preview["case"])
            self.assertNotIn(SECRET, json.dumps(preview))

    async def test_interruptions_close_a_heartbeat_and_retain_evidence(self):
        for cancel, failing in product((True, False), repeat=2):
            with self.subTest(cancel=cancel, failing=failing):
                started = asyncio.Event()
                stopped = asyncio.Event()

                class Idle(httpx.AsyncByteStream):
                    async def __aiter__(self):
                        yield b'data: {"type":"partial"}\n\n'
                        started.set()
                        await asyncio.Event().wait()

                    async def aclose(self):
                        stopped.set()
                        if failing:
                            raise httpx.ReadError(SECRET)

                traffic = []

                def serve(request):
                    traffic.append(request)
                    return httpx.Response(200, stream=Idle(), headers=SSE)

                client = httpx.MockTransport(serve)
                job = asyncio.create_task(live.execute(plan("stream", "tool", seconds=1), transport=client))
                await asyncio.wait_for(started.wait(), 2)
                if cancel:
                    job.cancel()
                run = await asyncio.wait_for(job, 3)
                self.assertEqual(len(traffic), 1)
                self.assertTrue(stopped.is_set())
                self.assertEqual(run.stop, "cancelled" if cancel else "deadline")
                result = live_results.summarize(run_record.read_run(run.raw()))
                self.assertGreaterEqual(result["elapsed_ms"], 0)
                if not cancel:
                    self.assertEqual(result["remaining"]["milliseconds"], 0)
                self.assertEqual(result["attempts"][0]["inspection"]["events"], 1)
                self.assertEqual(result["attempts"][0]["inspection"]["capture"]["end"], "unknown")

    async def test_expired_timer_and_user_cancellation_survive_close_errors(self):
        class Idle(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'data: {"type":"partial"}\n\n'
                sampled_time.return_value += 0.999
                started.set()
                await asyncio.Event().wait()

            async def aclose(self):
                if cancel_first:
                    # The deadline interrupts cleanup after the explicit cancellation.
                    try:
                        await asyncio.Event().wait()
                    except asyncio.CancelledError:
                        # The clock has crossed the deadline by the time cleanup fails.
                        sampled_time.return_value += 0.002
                raise httpx.ReadError(SECRET)

        def serve(request):
            return httpx.Response(200, stream=Idle(), headers=SSE)

        selected = plan("stream", "tool", seconds=1)
        clock = asyncio.get_running_loop().time
        for cancel_first in (False, True):
            with self.subTest(cancel_first=cancel_first):
                started = asyncio.Event()
                # The real timer fires between the last two clock readings.
                with patch.object(live, "network_time", return_value=clock()) as sampled_time:
                    job = asyncio.create_task(live.execute(selected, transport=httpx.MockTransport(serve)))
                    await asyncio.wait_for(started.wait(), 2)
                    if cancel_first:
                        job.cancel()
                    run = await asyncio.wait_for(job, 3)
                expected = "cancelled" if cancel_first else "deadline"
                self.assertEqual(job.cancelling(), int(cancel_first))
                self.assertEqual(run.stop, expected)
                self.assertEqual([attempt.end for attempt in run.attempts], [expected])
                result = live_results.summarize(run_record.read_run(run.raw()))
                self.assertEqual(result["outcome"], "cancelled" if cancel_first else "error")
                self.assertEqual(result["attempts"][0]["inspection"]["events"], 1)
                self.assertEqual(result["remaining"]["milliseconds"], 0)

    async def test_teardown_keeps_a_terminal_observation_readable(self):
        for code, cancel in product((200, 401), (True, False)):
            with self.subTest(status=code, cancel=cancel):
                closing = asyncio.Event()
                traffic = []

                class Body(httpx.AsyncByteStream):
                    async def __aiter__(self):
                        yield b"1234567890"

                    async def aclose(self):
                        raise httpx.ReadError(SECRET)

                def serve(request):
                    traffic.append(request)
                    return httpx.Response(code, headers=SSE, stream=Body())

                class Client(httpx.MockTransport):
                    async def __aexit__(self, *exc):
                        if cancel:
                            closing.set()
                            await asyncio.Event().wait()
                        raise httpx.ReadError(SECRET)

                selected = plan("stream", "models", bytes=4)
                job = asyncio.create_task(live.execute(selected, transport=Client(serve)))
                if cancel:
                    await asyncio.wait_for(closing.wait(), 2)
                    job.cancel()
                run = await asyncio.wait_for(job, 2)
                self.assertEqual(len(traffic), 1)
                self.assertEqual(run.stop, "cancelled" if cancel else (
                    "byte_budget" if code == 200 else "access_denied"))
                saved = run_record.read_run(run.raw())
                self.assertEqual(saved, run)
                self.assertEqual(saved.attempts[0].end, "byte_budget" if code == 200 else "complete")
                self.assertEqual(saved.attempts[0].body, b"1234" if code == 200 else b"")

    async def test_synchronous_completion_cannot_overtake_a_deadline(self):
        clock = asyncio.get_running_loop().time
        elapsed = 0

        def reply(request):
            nonlocal elapsed
            elapsed = 2
            return answer(message())

        with patch.object(live, "network_time", side_effect=lambda: clock() + elapsed):
            run = await live.execute(plan("basic", seconds=1), transport=httpx.MockTransport(reply))
        self.assertEqual(run.stop, "deadline")
        self.assertEqual(run.attempts[0].end, "complete")
        result = live_results.summarize(run_record.read_run(run.raw()))
        self.assertEqual(result["attempts"][0]["status"], "observed")
        self.assertEqual(result["outcome"], "error")
        self.assertEqual(result["remaining"]["milliseconds"], 0)

    async def test_recorded_budget_and_attempts_must_agree(self):
        await self.observed(plan("basic"), [answer(message())])
        record = json.loads(self.private)
        row = record["attempts"][0]
        for wrong in (True, "1", -1, 2**53, record["limits"]["seconds"] * 1000, 120000):
            with self.assertRaises(InputError):
                run_record.read_run(json.dumps({**record, "elapsed_ms": wrong}).encode())
        for update in ({"end": "blocked_redirect"}, {"end": "unexpected_encoding"},
                       {"status": 307}, {"status": 401}, {"end": "retry", "status": 503}):
            candidate = {**record, "attempts": [{**row, **update}]}
            with self.assertRaises(InputError):
                run_record.read_run(json.dumps(candidate).encode())
        for size in (0, len(answer(message()).content)):
            record["limits"]["bytes"] = size
            with self.assertRaises(InputError):
                run_record.read_run(json.dumps(record).encode())

    async def test_exact_byte_limit_cannot_be_replayed_as_a_complete_response(self):
        for scenario, reply in (("basic", answer(message())), ("stream", stream(message()))):
            selected = plan(scenario, "models", bytes=len(reply.content), requests=1)
            report = await self.observed(selected, [reply])
            self.assertEqual(report["stop"], "byte_budget")
            run = run_record.read_run(self.private)
            self.assertEqual(live_results.preview(run, 1)["outcome"], "inconclusive")
            run.stop = "cancelled"
            self.assertEqual(run_record.read_run(run.raw()), run)
            run.attempts[0].end = "complete"
            for stop in ("request_budget", "cancelled", "deadline"):
                run.stop = stop
                with self.assertRaises(InputError):
                    run_record.read_run(run.raw())

    def test_replay_rejects_impossible_request_stops(self):
        budget = plan("basic", requests=1, redirects=1, retries=1).budget
        for status, end in [(503, "retry"), (307, "redirect"), (200, "complete")]:
            attempt = run_record.Attempt("basic", status, "other", end)
            run = run_record.Run(("basic",), budget, [attempt], stop="request_budget")
            with self.assertRaises(InputError):
                run_record.read_run(run.raw())
            if end != "complete":
                # Cancellation may interrupt cleanup after the decision,
                # but the decision itself still needs an available request.
                run.stop = "cancelled"
                with self.assertRaises(InputError):
                    run_record.read_run(run.raw())
                run.budget = {**budget, "requests": 2}
            else:
                run.names = ("basic", "stream")
            self.assertEqual(run_record.read_run(run.raw()), run)

    async def test_private_data_cannot_request_execution(self):
        await self.observed(plan("basic"), [answer(message())])
        record = json.loads(self.private)
        for bad in ({"target": BASE}, {"command": "ignored"}, {"schema": "unknown"}, {"attempts": []},
                    {"attempts": [{**record["attempts"][0], "body": "???!"}]}):
            with self.assertRaises(InputError):
                run_record.read_run(json.dumps({**record, **bad}).encode())
