"""Only an explicitly executed plan can enter this module's network path."""

import asyncio
from contextlib import aclosing
import logging
import os
from urllib.parse import urlsplit

import httpx

from .recording import InputError
from .run_record import Attempt, Run
from .scenarios import STREAMS, path, payload
from .stream_end import StreamEnd
from .transport import media_type


def credentials(plan):
    if not plan.use_token:
        return {}
    token = os.environ.get("OAT_API_KEY", "")
    if not token or len(token) > 8192 or not token.isascii() or not token.isprintable() or " " in token:
        raise InputError("Set OAT_API_KEY to one printable ASCII token or omit --use-token.")
    return {"Authorization": "Bearer " + token}


class _CompletionStream(httpx.AsyncByteStream):
    """Observe natural iterator exhaustion; delegate reads and cleanup to HTTPX's stream."""

    def __init__(self, source):
        self.source = source
        self.ended = False

    async def __aiter__(self):
        async for part in self.source:
            yield part
        self.ended = True

    async def aclose(self):
        await self.source.aclose()


async def chunks(response):
    if response.is_stream_consumed:
        # In-process transports may provide a preloaded response.
        yield response.content
    else:
        source = response.stream
        tracked = _CompletionStream(source)
        response.stream = tracked
        try:
            async for part in response.aiter_raw():
                yield part
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError):
            # HTTPX closes the response after its stream reaches EOF, but
            # a custom transport may also close it before the read ends.
            # Preserve a completed read across cleanup errors only when
            # the underlying iterator actually returned normally.
            if not (tracked.ended and response.is_closed):
                raise
        finally:
            response.stream = source


async def request(client, run, attempt, url, data, headers, redirects, retries):
    """The client never follows a redirect itself or makes an implicit retry."""
    client.cookies.clear()
    accept = "text/event-stream" if attempt.scenario in STREAMS else "application/json"
    headers = {**headers, "Accept": accept, "Accept-Encoding": "identity"}
    method = "POST" if data is not None else "GET"
    async with client.stream(method, url, headers=headers, json=data) as response:
        code = response.status_code
        if not 100 <= code <= 599:
            return
        attempt.status = code
        can_repeat = len(run.attempts) < run.budget["requests"]
        if 300 <= code < 400:
            # One trailing slash at the original destination is the sole
            # approved redirect. Never construct a URL from a response value.
            expected = (url + "/", urlsplit(url).path + "/")
            if (code in (307, 308) and redirects and can_repeat
                    and response.headers.get("location") in expected):
                attempt.end = "redirect"
            else:
                attempt.end = "blocked_redirect"
            return
        if code in (429, 503) and retries and can_repeat:
            attempt.end = "retry"
            return
        if code in (401, 403):
            run.stop = "access_denied"
            attempt.end = "complete"
            return
        if response.headers.get("content-encoding", "").lower().strip() not in ("", "identity"):
            attempt.end = "unexpected_encoding"
            return
        attempt.media = {"text/event-stream": "sse", "application/json": "json"}.get(
            media_type(response), "other")
        terminal = StreamEnd() if attempt.scenario in STREAMS and attempt.media == "sse" else None
        async with aclosing(chunks(response)) as parts:
            async for part in parts:
                await asyncio.sleep(0)
                remaining = run.remaining_bytes
                boundary = len(attempt.body) + remaining
                attempt.body.extend(part[:remaining])
                if terminal:
                    try:
                        end = terminal(attempt.body)
                    except InputError:
                        # Do not claim a successful terminal on malformed data.
                        # Keep reading only within the original time and byte limits.
                        terminal = end = None
                    if end is not None and end < boundary:
                        del attempt.body[end:]
                        attempt.end = "complete"
                        return
                if len(part) >= remaining:
                    # The cap is inclusive. Do not wait for EOF or another heartbeat at the limit.
                    attempt.end = run.stop = "byte_budget"
                    return
        attempt.end = "complete"


def network_time():
    return asyncio.get_running_loop().time()


def interruption(deadline: asyncio.Timeout):
    # A timer can fire one clock tick early. A close error can then mask its
    # cancellation, while synchronous work can run past a timer yet to fire.
    when = deadline.when()
    if deadline.expired() or (when is not None and network_time() >= when):
        return "deadline"
    if asyncio.current_task().cancelling():
        return "cancelled"
    return None


async def perform(plan, client, run, headers, deadline: asyncio.Timeout):
    for name in plan.names:
        redirects, retries = plan.budget["redirects"], plan.budget["retries"]
        url = plan.target + path(name)
        data = payload(name, plan.model, plan.budget["tokens"])
        while True:
            stopped = interruption(deadline)
            if stopped:
                run.stop = stopped
                return
            if run.halted():
                return
            attempt = Attempt(name)
            run.attempts.append(attempt)
            try:
                await request(client, run, attempt, url, data, headers, redirects, retries)
            except asyncio.CancelledError:
                if run.stop == "complete" and attempt.end == "transport":
                    attempt.end = interruption(deadline) or "cancelled"
                raise
            except Exception as exc:
                if run.stop != "complete":
                    return  # Keep a byte stop or authorization failure across close errors.
                stopped = interruption(deadline)
                if stopped or (attempt.end == "transport" and isinstance(exc, httpx.TimeoutException)):
                    run.stop = stopped or "deadline"
                    if attempt.end == "transport":
                        attempt.end = run.stop
                    return
                if not isinstance(exc, (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError)):
                    raise
                # A completed terminal or a rejected redirect survives a close
                # error. Until a decision is made the default is transport.
            if run.stop != "complete":
                return
            stopped = interruption(deadline)
            if stopped:
                run.stop = stopped
                if attempt.end == "transport":
                    attempt.end = stopped
                return
            if attempt.end == "redirect":
                redirects -= 1
                url += "/"
            elif attempt.end == "retry":
                retries -= 1
            else:
                break


async def execute(plan, *, transport=None):
    run = Run(plan.names, plan.budget)
    if run.halted():
        return run
    headers = credentials(plan)

    async def record_redirect(response):
        # The client may parse Location before returning even when following
        # is disabled. Start closed, then authorize the exact route in request().
        if 300 <= response.status_code < 400:
            attempt = run.attempts[-1]
            attempt.status = response.status_code
            attempt.end = "blocked_redirect"

    # The default client info log includes the destination and request path.
    levels = {log: log.level for log in map(logging.getLogger, ("httpx", "httpcore"))}
    for log in levels:
        log.setLevel(max(logging.WARNING, log.getEffectiveLevel()))
    started = network_time()
    deadline = asyncio.timeout_at(started + plan.budget["seconds"])
    try:
        async with deadline:
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, verify=True,
                                         timeout=plan.budget["seconds"], transport=transport,
                                         event_hooks={"response": [record_redirect]}) as client:
                await perform(plan, client, run, headers, deadline)
    except TimeoutError:
        if run.stop == "complete":
            run.stop = "deadline"
    except asyncio.CancelledError:
        run.stop = "cancelled"
    except Exception as exc:
        # Client teardown can fail after a recorded stop or replace a cancellation.
        if run.stop == "complete" and not interruption(deadline):
            if not isinstance(exc, (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError)):
                raise
            if not run.attempts:
                raise InputError("Cannot initialize the connection. Check the target and TLS configuration.") from None
    finally:
        finished = network_time()
        run.elapsed_ms = max(0, int((finished - started) * 1000))
        # The timeout has withdrawn its own cancellation. A remaining one
        # came from outside, even if the deadline interrupted cleanup.
        if asyncio.current_task().cancelling():
            run.stop = "cancelled"
        elif run.stop == "complete":
            run.stop = interruption(deadline) or "complete"
        # A timeout and cancellation can race during response and client teardown.
        if run.attempts and run.attempts[-1].end in ("deadline", "cancelled"):
            run.attempts[-1].end = run.stop
        for log, level in levels.items():
            log.setLevel(level)
    return run
