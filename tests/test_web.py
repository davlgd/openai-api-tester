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
import ssl
import subprocess
import tempfile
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
        upload = await self.browser.post("/api-call", files={"body": ("blob", b"test")}, headers=UI)
        self.assertIn("Expected text fields", upload.text)
        self.assertFalse(self.calls)

    async def test_json_nesting_errors_identify_the_affected_body(self):
        with patch.object(server.jsonutil, "loads", side_effect=RecursionError(SECRET)):
            panel = await self.submit()
            self.assertIn("Reduce the nesting depth", panel)
            self.assertNotIn(SECRET, panel)
            self.assertFalse(self.calls)
            panel = await self.submit("GET", "/v1/models")
            self.assertIn("JSON response too deeply nested", panel)
            self.assertNotIn(SECRET, panel)
            self.assertEqual(len(self.calls), 1)
        with patch.object(json.JSONEncoder, "iterencode", side_effect=RecursionError(SECRET)):
            panel = server.format_json_response({"result": SECRET})
            self.assertIn("JSON response too deeply nested", panel)
            self.assertNotIn(SECRET, panel)

    async def test_ambiguous_forms_and_json_never_reach_the_destination(self):
        response = await self.browser.post(
            "/api-call", headers=UI, data={"base_url": "https://upstream.invalid", "body": ["{}", "null"]})
        self.assertIn("Submit each form field only once", response.text)
        for body in ('{"store":false,"store":true}', '{"input":[{"a":1,"\\u0061":2}]}'):
            panel = await self.submit(body=body)
            self.assertIn("Invalid JSON request", panel)
            self.assertIn("Duplicate JSON field", panel)
        self.assertFalse(self.calls)
        self.reply = lambda: httpx.Response(200, content=b'{"ok":1,"ok":2}')
        panel = await self.submit()
        self.assertIn("Invalid JSON response", panel)
        self.assertIn("Duplicate JSON field", panel)

    async def test_unpaired_surrogates_in_keys_are_rejected_on_both_paths(self):
        body = '{"entry":[{"\\ud800":1}]}'
        panel = await self.submit(body=body)
        self.assertIn("Unpaired surrogate in JSON key", panel)
        self.assertFalse(self.calls)
        self.reply = lambda: httpx.Response(200, content=body.encode())
        panel = await self.submit()
        self.assertIn("Invalid JSON response", panel)
        self.assertIn("Unpaired surrogate in JSON key", panel)
        # A valid pair in a key is fine. A lone surrogate in a response
        # value can be displayed safely as an escape.
        self.reply = lambda: httpx.Response(200, content=b'{"\\ud83d\\ude00":"\\ud800"}')
        panel = await self.submit()
        self.assertNotIn("Invalid JSON response", panel)
        self.assertIn("\\ud800", panel)

    async def test_validated_json_reaches_the_wire_without_reserialization(self):
        for body in ("", "null", "false", "[1, 2]", '{"number":0.1234567890123456789}',
                     '{"input":"é\\ud83d\\ude00"}', '{"input":"\\\\ud800"}'):
            self.assertIn("result", await self.submit(body=body))
            self.assertEqual(self.calls[-1].content, body.encode())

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
        panel = server.format_json_response(nested)
        self.assertIn("Could not format", panel)
        self.assertIn("JSON response too deeply nested", panel)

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

    async def test_deadline_warning_survives_stream_close_error(self):
        class FailingClose(Stream):
            async def aclose(self):
                self.closed = True
                raise httpx.ReadError("close failed")

        for status in (200, 500):
            stream = FailingClose(endless=True)
            self.reply = lambda: httpx.Response(status, stream=stream)
            with patch.object(transport, "REQUEST_SECONDS", .05):
                result = await self.submit()
            self.assertIn(str(status), result)
            self.assertIn("deadline", result)
            self.assertIn("Check before retrying", result)
            self.assertTrue(stream.closed)
        self.assertEqual(len(self.calls), 2)
        self.reply = lambda: httpx.Response(200, json={"result": "ok"})
        self.assertIn("result", await self.submit())

    async def test_cancel_is_not_reported_as_timeout_when_close_fails(self):
        started = asyncio.Event()

        class FailingClose(Stream):
            async def __aiter__(self):
                started.set()
                await asyncio.Event().wait()
                yield b""

            async def aclose(self):
                self.closed = True
                raise httpx.ReadError("close failed")

        stream = FailingClose()
        self.reply = lambda: httpx.Response(200, stream=stream)
        task = asyncio.create_task(server.send_request("POST", "https://upstream.invalid", {}, None, True))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(stream.closed)
        self.assertEqual(len(self.calls), 1)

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

    async def test_tls_failures_name_settings_without_disclosing_paths(self):
        path = "./" + SECRET + "/unavailable.pem"
        with self.assertLogs(level=logging.ERROR) as logs:
            for name in ("CUSTOM_CA_BUNDLE", "SSL_CERT_FILE", "SSL_CERT_DIR", "CLIENT_CERT_PATH", "CLIENT_KEY_PATH"):
                with patch.dict(os.environ, {name: path}):
                    if name == "CLIENT_KEY_PATH":
                        os.environ["CLIENT_CERT_PATH"] = server.certifi.where()
                    result = await self.submit()
                    self.assertIn("TLS configuration error", result)
                    self.assertIn(name, result)
                    self.assertNotIn(SECRET, result)
            for error in (ValueError(SECRET), OSError(SECRET)):
                with patch.object(server, "build_tls_options", side_effect=error):
                    result = await self.submit()
                    self.assertIn("TLS configuration error", result)
                    self.assertNotIn(SECRET, result)
        self.assertNotIn(SECRET, "\n".join(logs.output))
        self.assertFalse(self.calls)

    async def test_tls_errors_keep_the_setting_when_a_file_cannot_be_read_or_loaded(self):
        exists = Path.exists

        def inaccessible(path):
            if path.name == SECRET:
                raise PermissionError(SECRET)
            return exists(path)

        valid = server.certifi.where()
        with self.assertLogs(level=logging.ERROR) as logs:
            for name in ("CLIENT_CERT_PATH", "CLIENT_KEY_PATH"):
                with patch.dict(os.environ, {"CLIENT_CERT_PATH": valid, name: SECRET}), \
                        patch.object(Path, "exists", inaccessible):
                    result = await self.submit()
                    self.assertIn(name, result)
                    self.assertIn("TLS configuration error", result)
                    self.assertNotIn(SECRET, result)
            for name in ("SSL_CERT_FILE", "CUSTOM_CA_BUNDLE", "CLIENT_CERT_PATH"):
                owner, method = ((ssl.SSLContext, "load_cert_chain") if name == "CLIENT_CERT_PATH"
                                 else (ssl, "create_default_context"))
                with patch.dict(os.environ, {name: valid}), \
                        patch.object(owner, method, side_effect=ssl.SSLError(SECRET)) as load:
                    result = await self.submit()
                    load.assert_called_once()
                    self.assertIn(name, result)
                    self.assertIn("TLS configuration error", result)
                    if name == "CLIENT_CERT_PATH":
                        self.assertEqual(load.call_args.args, (valid, None))
                        self.assertNotIn("CLIENT_KEY_PATH", result)
                    self.assertNotIn(SECRET, result)
        self.assertNotIn(SECRET, "\n".join(logs.output))
        self.assertFalse(self.calls)

    async def test_client_pair_load_failure_names_both_settings_and_stops_request(self):
        with tempfile.TemporaryDirectory() as folder:
            cert = Path(folder) / (SECRET + "-cert.pem")
            key = Path(folder) / (SECRET + "-key.pem")
            cert.touch()
            key.touch()
            settings = {"CLIENT_CERT_PATH": str(cert), "CLIENT_KEY_PATH": str(key)}
            with (
                patch.dict(os.environ, settings),
                patch.object(ssl.SSLContext, "load_cert_chain", side_effect=ssl.SSLError(SECRET)) as load,
                self.assertLogs(level=logging.DEBUG) as logs,
            ):
                result = await self.submit()
            load.assert_called_once()
            self.assertEqual(load.call_args.args, (str(cert), str(key)))
        self.assertIn("TLS configuration error", result)
        self.assertIn("Check CLIENT_CERT_PATH and CLIENT_KEY_PATH.", result)
        self.assertNotIn(SECRET, result)
        self.assertTrue(any(r.name == server.logger.name and r.levelno == logging.ERROR for r in logs.records))
        self.assertNotIn(SECRET, "\n".join(logs.output))
        self.assertFalse(self.calls)

    def test_only_matching_client_certificate_and_key_pairs_load(self):
        generator = shutil.which("openssl")
        if not generator:
            self.skipTest("Generating disposable certificates requires the openssl command.")

        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "request.cnf"
            config.write_text("[req]\nprompt = no\ndistinguished_name = dn\n[dn]\nCN = synthetic.invalid\n",
                              encoding="ascii")

            def create_pair(name):
                cert = str(Path(folder) / (SECRET + name + ".crt"))
                key = str(Path(folder) / (SECRET + name + ".key"))
                result = subprocess.run(
                    [generator, "req", "-config", str(config), "-x509", "-newkey", "rsa:2048",
                     "-nodes", "-days", "1", "-out", cert, "-keyout", key],
                    cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
                )
                diagnostic = result.stderr.decode(errors="replace").replace(folder, "<tmp>").replace(SECRET, "<test>")
                self.assertEqual(result.returncode, 0, diagnostic)
                return cert, key

            # A successful load on a discarded context would leave the client without its identity.
            load_chain = ssl.SSLContext.load_cert_chain
            loaded = []

            def track_load(context, certfile, keyfile=None, password=None):
                load_chain(context, certfile, keyfile, password)
                loaded.append((context, certfile, keyfile))

            def settings(cert, key):
                paths = {"CLIENT_CERT_PATH": cert}
                if key is not None:
                    paths["CLIENT_KEY_PATH"] = key
                return paths

            def check_identity(cert, key):
                loaded.clear()
                with (
                    patch.dict(os.environ, settings(cert, key)),
                    patch.object(ssl.SSLContext, "load_cert_chain", track_load),
                ):
                    context = server.build_tls_options()
                self.assertEqual(loaded, [(context, cert, key)])
                self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
                self.assertTrue(context.check_hostname)

            def check_rejection(cert, key, names):
                with patch.dict(os.environ, settings(cert, key)):
                    with self.assertRaises(server.TLSConfigurationError) as error:
                        server.build_tls_options()
                self.assertIsInstance(error.exception.__cause__, ssl.SSLError)
                self.assertEqual(str(error.exception), f"Could not load the client certificate. Check {names}.")

            cert_a, key_a = create_pair("a")
            cert_b, key_b = create_pair("b")
            check_identity(cert_a, key_a)
            check_identity(cert_b, key_b)
            check_rejection(cert_a, key_b, "CLIENT_CERT_PATH and CLIENT_KEY_PATH")
            check_rejection(cert_b, key_a, "CLIENT_CERT_PATH and CLIENT_KEY_PATH")

            combined = Path(folder) / (SECRET + "-combined.pem")
            combined.write_bytes(Path(cert_a).read_bytes() + Path(key_a).read_bytes())
            check_identity(str(combined), None)
            check_rejection(cert_a, None, "CLIENT_CERT_PATH")

    async def test_encrypted_key_names_the_file_that_contains_it(self):
        def encrypted(cert, key, *, password):
            return password()

        for separate in (False, True):
            settings = {"CLIENT_CERT_PATH": server.certifi.where()}
            if separate:
                settings["CLIENT_KEY_PATH"] = server.certifi.where()
            with patch.dict(os.environ, settings), self.assertLogs(level=logging.ERROR):
                with patch.object(ssl.SSLContext, "load_cert_chain", side_effect=encrypted):
                    result = await self.submit()
                self.assertIn("Client key is encrypted", result)
                self.assertIn("CLIENT_KEY_PATH" if separate else "CLIENT_CERT_PATH", result)
                if not separate:
                    self.assertNotIn("CLIENT_KEY_PATH", result)
        self.assertFalse(self.calls)

    def test_tls_directory_list_needs_at_least_one_existing_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            invalid = os.pathsep.join(["", server.certifi.where(), str(Path(folder) / "missing"), ""])
            with patch.dict(os.environ, {"SSL_CERT_DIR": invalid}):
                with self.assertRaisesRegex(server.TLSConfigurationError, "SSL_CERT_DIR"):
                    server.build_tls_options()
                os.environ["SSL_CERT_DIR"] = os.pathsep.join([str(Path(folder) / "missing"), folder])
                with patch.object(ssl, "create_default_context") as create:
                    server.build_tls_options()
                    create.assert_called_once_with(capath=os.environ["SSL_CERT_DIR"])

    def test_inaccessible_directory_does_not_hide_another_trust_directory(self):
        stat = os.stat
        with tempfile.TemporaryDirectory() as folder:
            blocked = str(Path(folder) / SECRET)

            def restricted(path, *args, **kwargs):
                if str(path) == blocked:
                    raise PermissionError(SECRET)
                return stat(path, *args, **kwargs)

            with patch.object(os, "stat", restricted), patch.object(ssl, "create_default_context") as create:
                os.environ["SSL_CERT_DIR"] = blocked
                with self.assertRaisesRegex(server.TLSConfigurationError, "SSL_CERT_DIR") as error:
                    server.build_tls_options()
                self.assertNotIn(SECRET, str(error.exception))
                create.assert_not_called()
                for entries in ([blocked, folder], [folder, blocked]):
                    os.environ["SSL_CERT_DIR"] = os.pathsep.join(entries)
                    server.build_tls_options()
                    create.assert_called_once_with(capath=os.environ["SSL_CERT_DIR"])
                    create.reset_mock()

    def test_tls_files_must_be_regular_before_loading(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("SSL_CERT_FILE", "CLIENT_CERT_PATH", "CLIENT_KEY_PATH"):
                with self.subTest(setting=name), patch.dict(os.environ, {name: folder}), \
                        patch.object(ssl, "create_default_context") as create:
                    if name == "CLIENT_KEY_PATH":
                        os.environ["CLIENT_CERT_PATH"] = server.certifi.where()
                    with self.assertRaisesRegex(server.TLSConfigurationError, name + " must name a regular file"):
                        server.build_tls_options()
                    if name == "SSL_CERT_FILE":
                        create.assert_not_called()
                    create.return_value.load_cert_chain.assert_not_called()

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
