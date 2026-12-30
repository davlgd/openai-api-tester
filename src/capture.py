"""An explicitly selected, loopback-only browser session. No upload or history."""

import asyncio
import json
import re

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
import httpx
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import ClientDisconnect

from . import server, transport
from .diagnostics import TERMINALS, analyze, identifier, index
from .recording import InputError, document, parse
from .samples import sample_events, wire
from .sharing import preview

CAPTURE_SECONDS = 30
FORM_LIMIT = 512 * 1024
CACHE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
         "Referrer-Policy": "same-origin", "X-Frame-Options": "DENY"}
local = FastAPI(openapi_url="")
local.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


def text(value):
    return value if isinstance(value, str) else ""


def evidence_fields(data):
    """Show private values behind identity, argument and final-output checks."""
    def fields(item):
        if not isinstance(item, dict):
            return None
        return {key: item[key] for key in ("type", "id", "status", "name", "call_id", "arguments")
                if key in item}

    result = {}
    if "item" in data:
        result["item"] = fields(data["item"])
    for key in ("item_id", "name", "arguments"):
        if key in data:
            result[key] = data[key]
    if data.get("type") == "error":
        for key in ("code", "message", "param", "error"):
            if key in data:
                result[key] = data[key]
    response = data.get("response")
    if isinstance(response, dict):
        result["response"] = fields(response)
        for key in ("error", "incomplete_details"):
            if response.get(key) is not None:
                result["response"][key] = response[key]
        if isinstance(response.get("output"), list):
            result["response"]["output"] = [fields(value) for value in response["output"]]
    return json.dumps(result, ensure_ascii=False) if result else ""


def timeline(raw: bytes) -> dict:
    analysis = analyze(parse([raw]), "client-input")
    events = []
    calls = []
    attempt = None
    openings = {}
    for event in analysis.recording.events:
        data = event.value
        item = data.get("item")
        if not isinstance(item, dict):
            item = {}
        kind = text(data.get("type"))
        active = analysis.active_attempts.get(event.number)
        if active != attempt:
            openings.clear()
            attempt = active
        if kind in ("response.output_item.added", "response.output_item.done"):
            name = text(item.get("id"))
        else:
            name = text(data.get("item_id"))
        slot = data.get("output_index")
        fragment = text(data.get("delta"))
        opening = None
        # The timeline can show both sides of a collision even when only the
        # first owner is valid. Never attach a fragment by index alone.
        if attempt is not None and index(slot) and identifier(name):
            key = slot, name
            if kind == "response.output_item.added":
                if key in openings or item.get("type") != "function_call":
                    openings[key] = None
                else:
                    call = {"attempt": attempt, "event": event.number, "index": str(slot),
                            "item": name, "function": text(item.get("name")), "parts": []}
                    calls.append(call)
                    openings[key] = call
            elif kind == "response.function_call_arguments.delta":
                call = openings.get(key)
                if call and isinstance(data.get("delta"), str):
                    opening = call["event"]
                    call["parts"].append(fragment)
            elif kind in ("response.output_item.done", "response.function_call_arguments.done"):
                openings[key] = None
        events.append({
            **event.position(), "type": kind, "item": name, "opening": opening,
            "index": str(slot) if index(slot) else "",
            "fragment": fragment, "function": text(item.get("name")) or text(data.get("name")),
            "evidence": evidence_fields(data),
        })
    for call in calls:
        parts = call.pop("parts")
        call.update(fragments=len(parts), assembled="".join(parts))
    return {"report": analysis.report, "events": events, "calls": calls, "share": preview(analysis)}


async def request_data(request: Request):
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise InputError("Expected the local request form.")
    buf = bytearray()
    async for chunk in request.stream():
        if len(buf) + len(chunk) > FORM_LIMIT:
            raise InputError("Request form exceeds 512 KiB.")
        buf.extend(chunk)
    data = document(bytes(buf))
    if data == {"example": "collision"}:
        return None
    if set(data) != {"url", "token", "body"} or not all(isinstance(s, str) for s in data.values()):
        raise InputError("Expected a destination, token and body.")
    address = data["url"]
    if len(address) > 4096 or re.search(r"[\s\\?#]|[\x00-\x1f\x7f]", address):
        raise InputError("Choose a valid Responses destination.")
    url = httpx.URL(address)
    if (url.scheme not in ("http", "https") or not url.host or url.userinfo or url.query
            or url.fragment or not url.raw_path.endswith(b"/v1/responses")):
        raise InputError("Choose a Responses destination without credentials, query or fragment.")
    token = data["token"].strip()
    if token and (not token.isascii() or not token.isprintable() or " " in token):
        raise InputError("Check the bearer token.")
    body = document(data["body"].encode("utf-8"))
    tools = body.get("tools", [])
    if not isinstance(tools, list) or not all(isinstance(t, dict) and t.get("type") == "function" for t in tools):
        raise InputError("Local capture supports function declarations only.")
    body.update(stream=True, store=False)
    headers = {"Accept": "text/event-stream", "Accept-Encoding": "identity"}
    if token:
        headers["Authorization"] = "Bearer " + token
    return url, body, headers


class ResponseError(Exception):
    """The upstream POST was issued, but the reply could not be captured."""


class StreamEnd:
    """Find a dispatched terminal without rescanning earlier bytes on each read."""

    newline = re.compile(rb"\r\n?|\n")

    def __init__(self):
        self.cursor = self.line_start = self.frame_start = 0

    def __call__(self, data):
        for newline in self.newline.finditer(data, self.cursor):
            start, end = newline.span()
            pending_cr = newline[0] == b"\r" and end == len(data)
            if pending_cr and start != self.line_start:
                # A split CRLF must count as one line break. A CR on an
                # already blank line, however, can dispatch a terminal now.
                self.cursor = start
                return None
            if start == self.line_start:
                frame = data[self.frame_start:end]
                if b"data:" in frame:
                    events = parse([frame]).events
                    if events:
                        event = events[-1]
                        if event.sentinel or text(event.value.get("type")) in TERMINALS:
                            return end
                if pending_cr:
                    self.cursor = start
                    return None
                self.frame_start = end
            self.line_start = end
        self.cursor = len(data)
        return None


async def observe(data):
    if data is None:
        return timeline(wire(sample_events("collision")))
    url, body, headers = data
    try:
        context = await asyncio.to_thread(server.build_tls_options)
    except (ValueError, OSError):
        raise InputError("TLS configuration error. Check the CA bundle and client certificate settings. "
                         "No request was sent.") from None
    timeout = httpx.Timeout(CAPTURE_SECONDS, connect=min(10, CAPTURE_SECONDS / 2))
    async with httpx.AsyncClient(verify=context, timeout=timeout, follow_redirects=False,
                                 trust_env=False) as client:
        async with client.stream("POST", url, headers=headers, json=body) as response:
            if not response.is_success:
                raise ResponseError(f"Capture returned HTTP {response.status_code}. No body was retained.")
            if transport.media_type(response) != "text/event-stream":
                raise ResponseError("Expected an event stream from the destination.")
            try:
                result = await transport.read_body(response, transport.RESPONSE_LIMIT, stop_at=StreamEnd())
            except InputError as error:
                raise ResponseError(f"Invalid event stream. {error}") from None
            if result.truncated:
                raise ResponseError("Capture exceeds the 2 MiB limit.")
    try:
        return await asyncio.to_thread(timeline, result.data)
    except InputError as error:
        raise ResponseError(f"Invalid event stream. {error}") from None


@local.get("/", response_class=HTMLResponse)
async def page():
    content = server.env.get_template("index.html").render(asset_version=server.ASSET_VERSION, local=True)
    return HTMLResponse(content, headers=CACHE)


def failure(message, status=400):
    return JSONResponse({"error": message}, status_code=status, headers=CACHE)


@local.post("/capture")
async def capture(request: Request):
    host = request.headers.get("host")
    if (not request.client or request.client.host != "127.0.0.1"
            or request.headers.get("origin") != f"http://{host}"
            or not server.is_from_tester_ui(request)):
        return failure("Use the local capture page.", 403)
    form_received = False
    try:
        async with asyncio.timeout(CAPTURE_SECONDS):
            data = await request_data(request)
            form_received = True
            outcome = await server.until_disconnected(request, lambda: observe(data))
            if not outcome:
                return failure("Capture cancelled.", 499)
            return JSONResponse(outcome, headers=CACHE)
    except ClientDisconnect:
        return failure("Capture cancelled.", 499)
    except InputError as error:
        return failure(str(error))
    except ResponseError as error:
        return failure(f"{error} The request may have been processed. Check before retrying.", 502)
    except httpx.ConnectTimeout:
        return failure("Connection timed out. Check the destination. No request was sent.", 504)
    except httpx.ConnectError:
        return failure("Connection failed. Check the destination and TLS settings. No request was sent.", 502)
    except (TimeoutError, httpx.TimeoutException):
        if not form_received:
            return failure("The form did not arrive in time. No request was sent.", 408)
        return failure("Capture deadline exceeded. The request may have been processed. "
                       "Check before retrying.", 504)
    except transport.EncodingError:
        return failure("Unsupported or damaged response encoding. The request may have been processed. "
                       "Check before retrying.", 502)
    except (httpx.HTTPError, OSError):
        return failure("Capture interrupted. The request may have been processed. Check before retrying.", 502)
    except (ValueError, httpx.InvalidURL):
        return failure("Cannot prepare the capture. Check the destination and request settings.")


# Reuse the handlers under the local host policy. A separate deployment may
# allow only its public domain, which must not disable the loopback session.
local.mount("/static", server.RevalidatingStaticFiles(directory=str(server.static_path)), name="static")
local.get("/template/{template_name}", response_class=HTMLResponse)(server.get_template)
local.post("/api-call", response_class=HTMLResponse)(server.make_api_call)


def start_local(port):
    import uvicorn
    uvicorn.run(local, host="127.0.0.1", port=port, proxy_headers=False, access_log=False)
