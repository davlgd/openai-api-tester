"""Application-level checks with an in-memory upstream and no credentials."""

import asyncio
from contextlib import redirect_stderr, redirect_stdout
import gzip
from io import StringIO
import json
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
import ssl
import unittest
from unittest.mock import patch
import zlib

import httpx

from src import server, transport


MATRIX = [
    ("GET", "/v1/models"),
    ("POST", "/v1/chat/completions"),
    ("POST", "/v1/embeddings"),
    ("POST", "/v1/responses"),
    ("POST", "/v1/responses/compact"),
    ("GET", "/v1/responses/{response_id}"),
    ("DELETE", "/v1/responses/{response_id}"),
]
UI = {"HX-Request": "true", "Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"}
SECRET = "PRIVATE-CANARY-68209"
CLIENT = httpx.AsyncClient


class Stream(httpx.AsyncByteStream):
    def __init__(self, chunks=(), *, endless=False):
        self.chunks = chunks
        self.endless = endless
        self.closed = self.started = False

    async def __aiter__(self):
        self.started = True
        for chunk in self.chunks:
            yield chunk
        while self.endless:
            await asyncio.sleep(0.002)
            yield b": heartbeat\n\n"

    async def aclose(self):
        self.closed = True


class WebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.reply = lambda: httpx.Response(200, json={"result": "ok"})
        self.enterContext(patch.dict(os.environ, {}, clear=False))
        for name in ("CLIENT_CERT_PATH", "CLIENT_KEY_PATH", "CUSTOM_CA_BUNDLE",
                     "SSL_CERT_FILE", "SSL_CERT_DIR", "SKIP_TLS_VERIFY"):
            os.environ.pop(name, None)
        self.browser = await self.enterAsyncContext(CLIENT(
            transport=httpx.ASGITransport(app=server.app),
            base_url="http://localhost", trust_env=False,
        ))

        def upstream(request):
            self.calls.append(request)
            return self.reply()

        def mock_client(**options):
            return CLIENT(transport=httpx.MockTransport(upstream), trust_env=False, **options)

        self.enterContext(patch.object(server.httpx, "AsyncClient", mock_client))

    async def submit(self, method="POST", path="/v1/responses", headers=None, body=None, token=SECRET):
        data = {"base_url": "https://upstream.invalid" + path, "method": method,
                "token": token, "body": body if body is not None else json.dumps({"input": SECRET})}
        answer = await self.browser.post("/api-call", data=data, headers=UI if headers is None else headers)
        self.assertEqual(answer.status_code, 200)
        return answer.text

    async def test_operations(self):
        page = (await self.browser.get("/")).text
        self.assertEqual(re.findall(r'data-method="(\w+)" data-endpoint="([^"]+)"', page), MATRIX)
        for method, template in MATRIX:
            path = template.replace("{response_id}", "a%2Fb%3F")
            self.assertIn("result", await self.submit(method, path))
            req = self.calls[-1]
            self.assertEqual(req.method, method)
            self.assertEqual(req.url.raw_path.decode(), path)
            self.assertEqual(req.headers["Authorization"], "Bearer " + SECRET)
            if method == "POST":
                self.assertEqual(json.loads(req.content), {"input": SECRET})
            else:
                self.assertEqual(req.content, b"")
        self.assertEqual(len(self.calls), len(MATRIX))

    async def test_bearer_whitespace(self):
        for token in (SECRET + " ", " \t" + SECRET):
            await self.submit(token=token)
            self.assertEqual(self.calls[-1].headers["Authorization"], "Bearer " + SECRET)
        await self.submit(token="  ")
        self.assertNotIn("Authorization", self.calls[-1].headers)
        for token in ("bad token", "two\nlines", "a\x00b"):
            self.assertIn("Cannot encode request", await self.submit(token=token))
        self.assertEqual(len(self.calls), 3)

    async def test_invalid_proxy_configuration(self):
        with (patch.dict(os.environ, {"HTTPS_PROXY": "unsupported://127.0.0.1:8080"}, clear=True),
              patch.object(server.httpx, "AsyncClient", CLIENT),
              patch.object(CLIENT, "stream", side_effect=AssertionError("network")) as stream):
            result = await self.submit()
            self.assertIn("proxy scheme", result)
            self.assertNotIn("may have been processed", result)
            os.environ["HTTPS_PROXY"] = "http://proxy.invalid:80a"
            result = await self.submit()
            self.assertIn("proxy address", result)
            self.assertNotIn("proxy.invalid", result)
            del os.environ["HTTPS_PROXY"]
            os.environ["ALL_PROXY"] = "socks5://127.0.0.1:1080"
            with patch.dict("sys.modules", {"socksio": None}):
                self.assertIn("not installed", await self.submit())
            stream.assert_not_called()

    async def test_transport_advice(self):
        for failure, message in [(httpx.InvalidURL, "Invalid destination"),
                                 (httpx.LocalProtocolError, "Invalid request"),
                                 (httpx.ReadError, "may have been processed"),
                                 (httpx.RemoteProtocolError, "may have been processed"),
                                 (ImportError, "proxy scheme"),
                                 (httpx.ProxyError, "access to the destination"),
                                 (httpx.ConnectError, "proxy address")]:
            def fail():
                raise failure(SECRET)
            self.reply = fail
            result = await self.submit()
            self.assertIn(message, result)
            self.assertNotIn(SECRET, result)

    async def test_reject_before_network(self):
        unknown = await self.browser.get("/template/" + SECRET)
        self.assertEqual(unknown.status_code, 404)
        self.assertNotIn(SECRET, unknown.text)
        self.assertEqual((await self.browser.get("/", headers={"Host": "example.invalid"})).status_code, 400)
        for headers in ({}, {**UI, "Origin": "null"}, {**UI, "Origin": "http://[bad"},
                        {**UI, "Sec-Fetch-Site": "cross-site"}, {**UI, "Origin": "http://example.invalid"}):
            self.assertIn("only accepts", await self.submit(headers=headers))
        self.assertIn("Unsupported", await self.submit("PATCH"))
        self.assertIn("Invalid JSON request", await self.submit(body="{"))
        with patch.object(server.jsonutil, "loads", side_effect=RecursionError):
            self.assertIn("Invalid JSON request", await self.submit())
        upload = await self.browser.post("/api-call", files={"body": ("blob", b"test")}, headers=UI)
        self.assertIn("Expected text fields", upload.text)
        self.assertFalse(self.calls)

    async def test_multibyte_error_has_one_truncation_marker(self):
        self.reply = lambda: httpx.Response(400, text="é"*8 + "x"*22_000)
        self.assertEqual((await self.submit()).count("… (trun"), 1)
        stream = Stream([("é" * 25_000).encode()])
        self.reply = lambda: httpx.Response(400, stream=stream)
        self.assertEqual((await self.submit()).count("é"), 10_000)

    async def test_non_finite_numbers_never_reach_the_wire_or_success_panel(self):
        for number in ("NaN", "Infinity", "-Infinity", "1e9999"):
            body = '{"price":' + number + '}'
            before = len(self.calls)
            self.assertIn("Invalid JSON request", await self.submit(body=body))
            self.assertEqual(len(self.calls), before)
            self.reply = lambda: httpx.Response(200, content=body.encode())
            self.assertIn("Invalid JSON response", await self.submit())

    async def disconnected_submit(self, waiting=None):
        scope = {"type": "http", "method": "POST", "path": "/api-call",
                 "query_string": b"", "headers": [
                     (b"host", b"localhost"), (b"hx-request", b"true"),
                     (b"content-type", b"application/x-www-form-urlencoded")]}
        messages = iter([
            {"type": "http.request", "body": b"method=DELETE&base_url=https://upstream.invalid"},
            {"type": "http.disconnect"},
        ])

        async def receive():
            msg = next(messages)
            if waiting and msg["type"] == "http.disconnect":
                await waiting.wait()
            return msg

        async def send(message):
            pass

        async with asyncio.timeout(2):
            await server.app(scope, receive, send)

    async def test_disconnected_before_submit(self):
        with patch.object(server, "build_tls_options") as build:
            await self.disconnected_submit()
            build.assert_not_called()
        self.assertFalse(self.calls)

    async def test_browser_disconnect_during_idle_read(self):
        waiting = asyncio.Event()

        class Silent(Stream):
            async def __aiter__(self):
                waiting.set()
                await asyncio.Event().wait()
                yield b""

        stream = Silent()
        self.reply = lambda: httpx.Response(200, stream=stream)
        await self.disconnected_submit(waiting)
        self.assertTrue(waiting.is_set() and stream.closed)

    async def test_status_and_format(self):
        for status, media, content, match in [
            (204, "", b"", "Empty response"),
            (200, "application/json", b"", "Empty response"),
            (200, "text/plain", b"x", "Unexpected content type text/plain"),
            (200, "application/json", b"{", "Invalid JSON response"),
            (200, "application/example+json", b'{"a":"<tag>"}', "&lt;tag&gt;"),
            (400, "text/plain", b"<tag>\n" + b"x"*30_000, "truncated"),
            (429, "text/plain", b"<tag>", "&lt;tag&gt;"),
            (400, "text/plain; charset=iso-8859-1", b"Cl\xe9", "Clé"),
            (400, "text/plain; charset=made-up", "Clé".encode(), "Clé"),
            (200, "text/plain", b"", "Empty response"),
            (503, "", b"", "HTTP 503"),
        ]:
            with self.subTest(status=status, media=media):
                self.reply = lambda: httpx.Response(
                    status, stream=Stream([content] if content else []), headers={"content-type": media})
                panel = await self.submit()
                self.assertNotIn("<tag>", panel)
                self.assertIn(match, panel)
                if status >= 400:
                    self.assertIn(f"HTTP {status}", panel)

    async def test_plain_json_panel_escapes_text(self):
        self.reply = lambda: httpx.Response(200, json={"data": "<tag>" + "x" * 200_000})
        panel = await self.submit()
        self.assertNotIn("<tag>", panel)
        self.assertIn("&lt;tag&gt;", panel)
        nested = []
        for _ in range(3000):
            nested = [nested]
        self.assertIn("Could not format", server.format_json_response(nested))

    async def test_large_valid_response_falls_back_to_compact_text(self):
        value = {"data": [{"embedding": [0.123456789012] * 1536} for _ in range(64)]}
        raw = json.dumps(value, separators=(",", ":"))
        self.assertLess(len(raw), transport.RESPONSE_LIMIT)
        self.assertGreater(len(json.dumps(value, indent=2)), transport.RESPONSE_LIMIT)
        self.reply = lambda: httpx.Response(200, content=raw.encode())
        import html
        panel = await self.submit()
        self.assertIn(html.escape(raw), panel)

    async def test_encoding_and_interrupted_read(self):
        self.assertIn("Cannot encode request", await self.submit(token="token…"))
        self.assertIn("Cannot encode request", await self.submit(body='{"input":"\\ud83d"}'))
        self.assertFalse(self.calls)

        class Interrupted(Stream):
            async def __aiter__(self):
                yield b"{"
                raise httpx.ReadError(SECRET)

        self.reply = lambda: httpx.Response(200, stream=Interrupted())
        result = await self.submit()
        self.assertIn("HTTP 200", result)
        self.assertIn("connection closed", result)
        self.assertNotIn(SECRET, result)

    async def test_unexpected_content_type_stops_on_first_byte(self):
        stream = Stream([b"{}"], endless=True)
        self.reply = lambda: httpx.Response(
            200, stream=stream, headers={"content-type": "application/x-ndjson"})
        async with asyncio.timeout(2):
            self.assertIn("Unexpected content type", await self.submit())
        self.assertTrue(stream.closed)

    async def test_declared_stream_is_closed_at_headers(self):
        for status in (200, 409):
            stream = Stream(endless=True)
            self.reply = lambda: httpx.Response(
                status, stream=stream, headers={"Content-Type": "Text/Event-Stream; charset=utf-8"}
            )
            async with asyncio.timeout(2):
                result = await self.submit()
            self.assertIn("Event stream", result)
            self.assertIn(f"HTTP {status}", result)
            self.assertTrue(stream.closed)
            self.assertFalse(stream.started)

    async def test_deadline_and_cleanup(self):
        for status in (200, 500):
            stream = Stream(endless=True)
            self.reply = lambda: httpx.Response(status, stream=stream)
            with patch.object(transport, "REQUEST_SECONDS", .05):
                self.assertIn("deadline", await self.submit())
            self.assertTrue(stream.closed)
        self.reply = lambda: httpx.Response(200, json={"result": True})
        self.assertIn("result", await self.submit())

    async def test_cancellation_closes_a_silent_stream(self):
        waiting = asyncio.Event()

        class Silent(Stream):
            async def __aiter__(self):
                waiting.set()
                await asyncio.Event().wait()
                yield b""

        stream = Silent()
        self.reply = lambda: httpx.Response(200, stream=stream)
        task = asyncio.create_task(self.submit())
        await asyncio.wait_for(waiting.wait(), timeout=2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(stream.closed)

    async def test_bounded_reads(self):
        # Empty, non-final stored blocks exceed the wire budget without decoded data.
        blocks = b"\x1f\x8b\x08\x00" + bytes(6) + b"\x00\x00\x00\xff\xff" * 420_000
        for data, coding, status, match in [
            (blocks, "gzip", 200, "truncated"),
            (b"a"*2_100_000, "identity", 200, "truncated"),
            (gzip.compress(b"a"*2_100_000), "gzip", 200, "truncated"),
            (gzip.compress(b"a"*50_000), "gzip", 403, "truncated"),
            (gzip.compress(b'{"result":true}'), "gzip", 200, "result"),
            (zlib.compress(b'{"result":true}'), "deflate", 200, "result"),
            (gzip.compress(b'{}')[:-4], "gzip", 200, "content encoding"),
            (gzip.compress(b'{}') + b"x", "gzip", 200, "content encoding"),
            (b"oops", "gzip", 400, "content encoding"),
            (b"oops", "other", 400, "content encoding"),
        ]:
            stream = Stream([data[:4], data[4:]])
            self.reply = lambda: httpx.Response(status, stream=stream, headers={"content-encoding": coding})
            self.assertIn(match, await self.submit())
            self.assertTrue(stream.closed)

    async def test_logs_and_process_output(self):
        captured = StringIO()
        with redirect_stdout(captured), redirect_stderr(captured), self.assertLogs(level=logging.INFO) as logs:
            self.reply = lambda: httpx.Response(403, headers={"X-Private": SECRET}, text=SECRET)
            self.assertIn("HTTP 403", await self.submit(path="/" + SECRET + "?q=" + SECRET))

            def failed():
                raise httpx.ConnectError(SECRET)

            self.reply = failed
            self.assertNotIn(SECRET, await self.submit())
            await self.submit(headers={**UI, "Origin": "https://" + SECRET})
            await self.submit(body="{" + SECRET)
            os.environ["SKIP_TLS_VERIFY"] = SECRET
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / (SECRET + ".pem")
                shutil.copyfile(server.certifi.where(), path)
                os.environ["CUSTOM_CA_BUNDLE"] = str(path)
                os.environ["CLIENT_CERT_PATH"] = str(path)
                # Read a real CA file but simulate loading a private client identity.
                with patch.object(ssl.SSLContext, "load_cert_chain") as loaded:
                    await self.submit()
                    loaded.assert_called_once()
            os.environ["CUSTOM_CA_BUNDLE"] = "/missing/" + SECRET
            await self.submit()
        output = "\n".join(logs.output) + captured.getvalue()
        self.assertNotIn(SECRET, output)
        self.assertIn("status=403", output)
        self.assertIn("transport error", output)

    def test_listen_options(self):
        os.environ.pop("OAT_LOCAL_PORT", None)
        self.assertEqual(server.listen_options(), {"host": "0.0.0.0", "port": 9000})
        os.environ["OAT_LOCAL_PORT"] = "9001"
        self.assertEqual(server.listen_options(), {"host": "127.0.0.1", "port": 9001})

    def test_tls_modes(self):
        self.assertEqual(server.build_tls_options().verify_mode, ssl.CERT_REQUIRED)
        os.environ["SKIP_TLS_VERIFY"] = " True "
        self.assertEqual(server.build_tls_options().verify_mode, ssl.CERT_NONE)
        os.environ["CLIENT_KEY_PATH"] = "missing"
        with self.assertRaisesRegex(ValueError, "CLIENT_CERT_PATH"):
            server.build_tls_options()
        os.environ["CLIENT_CERT_PATH"] = "missing"
        with self.assertRaisesRegex(ValueError, "not found"):
            server.build_tls_options()
