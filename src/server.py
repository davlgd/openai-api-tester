import asyncio
import hashlib
import html
import json
import httpx
import logging
import os
import ssl

import certifi

from http import HTTPStatus
from pathlib import Path
from importlib import resources
from urllib.parse import urlparse

from pygments import highlight
from pygments.lexers import JsonLexer
from pygments.formatters import HtmlFormatter

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import jsonutil, transport

# The default transport info line includes private paths and query strings.
for name in ("httpx", "httpcore", "python_multipart", "multipart"):
    logging.getLogger(name).setLevel(logging.WARNING)

logger = logging.getLogger(__name__)

app = FastAPI(openapi_url="")

ALLOWED_METHODS = {"GET", "POST", "DELETE"}

# Only these Host headers are served. Without it, a page on an attacker's
# domain that resolves to this instance would pass the same-origin check on
# /api-call, since its Origin and Host would agree with each other.
DEFAULT_ALLOWED_HOSTS = "localhost,127.0.0.1"
ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("ALLOWED_HOSTS", DEFAULT_ALLOWED_HOSTS).split(",")
    if host.strip()
] or DEFAULT_ALLOWED_HOSTS.split(",")

app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)
ERROR_BODY_LIMIT = transport.ERROR_LIMIT

class RevalidatingStaticFiles(StaticFiles):
    """Serve static files with a mandatory revalidation.

    Without Cache-Control a browser is free to reuse a cached asset for a
    heuristic period without ever asking, which can pair a fresh page with a
    stale script. The ETag then makes revalidation cheap: 304, not a re-download.
    """

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def compute_asset_version(path) -> str:
    """Short digest of the served JS and CSS.

    Appended to the asset URLs so that an upgrade changes the URL itself:
    a browser holding a still-fresh copy of the old one would otherwise not
    revalidate at all, and could run the previous scripts against the new ones.
    """
    digest = hashlib.sha256()
    try:
        root = Path(str(path))
        for asset in sorted(root.glob("**/*.js")) + sorted(root.glob("**/*.css")):
            digest.update(asset.read_bytes())
    except OSError:
        logger.warning("Static version unavailable")
        return "dev"
    return digest.hexdigest()[:12]


def get_package_paths():
    try:
        package_path = resources.files("src")
        static_test = package_path / "static"

        try:
            static_test.joinpath('test').stat()
            return package_path
        except (TypeError, FileNotFoundError):
            raise ModuleNotFoundError
    except (ModuleNotFoundError, AttributeError):
        src_path = Path(__file__).parent
        if not (src_path / "static").exists():
            raise RuntimeError("Static directory not found in development mode")
        return src_path

try:
    package_path = get_package_paths()
    static_path = package_path / "static"
    templates_path = package_path / "templates"

    try:
        if isinstance(static_path, Path):
            if not static_path.exists():
                raise RuntimeError(f"Static directory not found at {static_path}")
        if isinstance(templates_path, Path):
            if not templates_path.exists():
                raise RuntimeError(f"Templates directory not found at {templates_path}")
    except AttributeError:
        pass  # Skip existence check for MultiplexedPath

    app.mount("/static", RevalidatingStaticFiles(directory=str(static_path)), name="static")
    env = Environment(
        loader=FileSystemLoader(str(templates_path)),
        autoescape=select_autoescape(["html"])
    )
    ASSET_VERSION = compute_asset_version(static_path)
except Exception:
    logger.error("Could not initialize web assets")
    raise

def format_error(message: str, detail: str = "", *, truncated: bool = False) -> str:
    """Render an error panel. Everything interpolated here can come from the
    remote server, so it is escaped and shown as text, never as markup."""
    block = f'<div class="error-title">{html.escape(message)}</div>'
    if truncated or detail.strip():
        # Shown exactly as the server sent it: only truncated, never trimmed.
        body = detail
        if truncated or len(body) > ERROR_BODY_LIMIT:
            body = body[:ERROR_BODY_LIMIT] + "\n\u2026 (truncated)"
        # The text sits in a <code> child: a newline straight after a <pre>
        # start tag is swallowed by the HTML parser, which would drop the
        # response's first blank line.
        block += f'<pre class="error-body"><code>{html.escape(body)}</code></pre>'
    return f'<div class="error">{block}</div>'


@app.get("/", response_class=HTMLResponse)
async def home(request: Request) -> HTMLResponse:
    template = env.get_template("index.html")
    return template.render(asset_version=ASSET_VERSION)

@app.get("/template/{template_name}", response_class=HTMLResponse)
async def get_template(template_name: str) -> HTMLResponse:
    if template_name not in {"post-request", "get-request", "id-request"}:
        return HTMLResponse("Unknown form", status_code=404)
    template = env.get_template(f"partials/{template_name}.html")
    return template.render()


class TLSConfigurationError(ValueError):
    """A fixed diagnostic safe to show to a visitor."""


def _require_regular_file(path: str, label: str) -> None:
    """Reject anything that is not a plain file.

    A FIFO passes exists() and then blocks OpenSSL indefinitely, which would
    hang the request before httpx's timeout can apply to it.
    """
    candidate = Path(path)
    try:
        if not candidate.exists():
            raise TLSConfigurationError(f"{label} file not found.")
        if not candidate.is_file():
            raise TLSConfigurationError(f"{label} must name a regular file.")
    except OSError:
        raise TLSConfigurationError(f"Cannot access the file. Check {label}.") from None


def _reject_encrypted_key(label: str) -> str:
    """Password callback for load_cert_chain.

    Raising here is what stops OpenSSL from prompting for a passphrase on
    stdin, which would hang the event loop inside an async handler.
    """
    raise TLSConfigurationError(f"Client key is encrypted. Check {label}.")


def build_tls_options() -> ssl.SSLContext:
    """Build the SSL context for outgoing calls from the environment.

    Returned as a single context because `verify=<SSLContext>` is the form
    httpx 0.28 supports: `verify=<str>` and `cert=...` are both deprecated
    there, and passing a CA bundle path as `verify` makes httpx return before
    it ever loads `cert`, silently dropping the client certificate when both
    are configured.

    Raises TLSConfigurationError with a fixed message when a configured file is
    missing, unreadable or the combination is incomplete, so a misconfiguration
    is reported instead of silently falling back to the defaults.
    """
    raw_skip = os.environ.get("SKIP_TLS_VERIFY", "").strip()
    skip_verify = raw_skip.lower() == "true"
    if raw_skip and raw_skip.lower() not in ("true", "false"):
        logger.warning(
            "SKIP_TLS_VERIFY is not a boolean and was read as false. "
            "certificate verification stays on"
        )
    ca_bundle = os.environ.get("CUSTOM_CA_BUNDLE")
    client_cert = os.environ.get("CLIENT_CERT_PATH")
    client_key = os.environ.get("CLIENT_KEY_PATH")

    if client_key and not client_cert:
        raise TLSConfigurationError(
            "CLIENT_KEY_PATH requires CLIENT_CERT_PATH."
        )

    trust = "the default trust store"
    try:
        if skip_verify:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            logger.warning("TLS verification disabled via SKIP_TLS_VERIFY")
            if ca_bundle:
                logger.warning("CUSTOM_CA_BUNDLE ignored because SKIP_TLS_VERIFY is set")
        elif ca_bundle:
            trust = "CUSTOM_CA_BUNDLE"
            bundle = Path(ca_bundle)
            if not bundle.is_dir():
                _require_regular_file(ca_bundle, trust)
            context = (
                ssl.create_default_context(capath=ca_bundle)
                if bundle.is_dir()
                else ssl.create_default_context(cafile=ca_bundle)
            )
        else:
            # Mirror httpx's own default chain. Building the context ourselves
            # must not quietly drop the two standard OpenSSL variables.
            ssl_cert_file = os.environ.get("SSL_CERT_FILE")
            ssl_cert_dir = os.environ.get("SSL_CERT_DIR")
            if ssl_cert_file:
                trust = "SSL_CERT_FILE"
                _require_regular_file(ssl_cert_file, trust)
                context = ssl.create_default_context(cafile=ssl_cert_file)
            elif ssl_cert_dir:
                trust = "SSL_CERT_DIR"
                # An inaccessible entry must not hide a later usable one.
                if not any(os.path.isdir(path) for path in ssl_cert_dir.split(os.pathsep) if path):
                    raise TLSConfigurationError("SSL_CERT_DIR must include an existing directory.")
                context = ssl.create_default_context(capath=ssl_cert_dir)
            else:
                context = ssl.create_default_context(cafile=certifi.where())
    except (ssl.SSLError, OSError) as ca_err:
        raise TLSConfigurationError(f"Could not load CA certificates. Check {trust}.") from ca_err

    if client_cert:
        for label, path in (("CLIENT_CERT_PATH", client_cert), ("CLIENT_KEY_PATH", client_key)):
            if path:
                _require_regular_file(path, label)
        try:
            # A lone certificate file is allowed: it may carry the key as well.
            key_label = "CLIENT_KEY_PATH" if client_key else "CLIENT_CERT_PATH"
            context.load_cert_chain(client_cert, client_key,
                                    password=lambda: _reject_encrypted_key(key_label))
        except (ssl.SSLError, OSError) as cert_err:
            settings = "CLIENT_CERT_PATH and CLIENT_KEY_PATH" if client_key else "CLIENT_CERT_PATH"
            raise TLSConfigurationError(f"Could not load the client certificate. Check {settings}.") from cert_err

    return context


def is_from_tester_ui(request: Request) -> bool:
    """Whether the submission came from this application's own page.

    /api-call performs an outgoing call with whatever TLS identity the instance
    is configured with, so a third-party page must not be able to trigger it.
    A cross-origin HTML form cannot set a request header, and a cross-origin
    fetch that sets one is stopped by the preflight this server never answers.
    """
    if request.headers.get("HX-Request", "").lower() != "true":
        return False

    # Checked independently of Sec-Fetch-Site, which a proxy may strip and an
    # older client may never send. "null", sent by a sandboxed iframe, matches
    # nothing and is rejected here.
    origin = request.headers.get("Origin")
    if origin is not None:
        host = request.headers.get("Host")
        # Compared on host alone: behind a TLS-terminating proxy the browser
        # sends an https origin while the app itself sees http, and comparing
        # schemes would reject every legitimate request.
        try:
            sender = urlparse(origin)
        except ValueError:
            return False
        if not host or sender.scheme not in ("http", "https") or sender.netloc != host:
            return False

    fetch_site = request.headers.get("Sec-Fetch-Site")
    return fetch_site is None or fetch_site == "same-origin"


def http_label(status: int) -> str:
    try:
        return f"HTTP {status} {HTTPStatus(status).phrase}"
    except ValueError:
        return f"HTTP {status}"


async def response_panel(response: httpx.Response) -> str:
    status = response.status_code
    label = http_label(status)
    media = transport.media_type(response)
    if not response.is_success:
        logger.warning("Upstream HTTP failure status=%d", status)
    if status in (204, 205):
        return f'<div class="response-area">{label} · Empty response</div>'
    if media == "text/event-stream":
        return format_error(label, "Event stream received. This panel only displays complete responses.")
    unexpected = response.is_success and media and not (
        media == "application/json" or media.endswith("+json")
    )
    limit = transport.RESPONSE_LIMIT if response.is_success else transport.ERROR_LIMIT
    try:
        # A single decoded byte distinguishes a non-JSON body from an empty one.
        body = await transport.read_body(response, 0 if unexpected else limit)
    except transport.EncodingError:
        return format_error(label, "Unsupported or invalid content encoding.")
    if not response.is_success:
        try:
            text = body.data.decode(response.charset_encoding or "utf-8", errors="replace")
            text.encode("utf-8")  # Reject lone surrogates from nonstandard codecs.
        except (LookupError, ValueError, TypeError):
            text = body.data.decode("utf-8", errors="replace")
        return format_error(label, text, truncated=body.truncated)
    if unexpected and body.truncated:
        return format_error(label, f"Unexpected content type {media[:128]}. Expected JSON.")
    if body.truncated:
        return format_error(label, "Response truncated. The size limit is 2 MiB.")
    if not body.data:
        return f'<div class="response-area">{label} · Empty response</div>'
    try:
        data = jsonutil.loads(body.data)
    except jsonutil.InvalidField as error:
        return format_error(label, f"Invalid JSON response. {error}")
    except RecursionError:
        return format_error(label, "JSON response too deeply nested to display.")
    except ValueError:
        return format_error(label, "Invalid JSON response or number outside the supported range.")
    return await asyncio.to_thread(format_json_response, data)


def deadline_error(label):
    logger.warning("Upstream timeout")
    return format_error(label or "Request failed", "Request deadline exceeded. "
                        "The request may have been processed. Check before retrying.")


async def send_request(method, url, headers, content, ssl_context):
    label = None
    deadline = asyncio.timeout(transport.REQUEST_SECONDS)
    try:
        async with deadline:
            async with httpx.AsyncClient(
                timeout=transport.REQUEST_SECONDS, verify=ssl_context
            ) as client:
                async with client.stream(
                    method, url, headers=headers, content=content
                ) as response:
                    label = http_label(response.status_code)
                    return await response_panel(response)
    except (TimeoutError, httpx.TimeoutException):
        if asyncio.current_task().cancelling():
            raise asyncio.CancelledError
        return deadline_error(label)
    except UnicodeEncodeError:
        logger.warning("Request encoding error")
        return format_error("Cannot encode request", "Use an ASCII token and valid Unicode in the body.")
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, ImportError) as exc:
        # Stream cleanup can replace the cancellation raised by the deadline.
        if asyncio.current_task().cancelling():
            raise asyncio.CancelledError from exc
        if deadline.expired():
            return deadline_error(label)
        logger.warning("Upstream transport error (%s)", type(exc).__name__)
        if label:
            return format_error(label, "The connection closed before the response body was complete.")
        if isinstance(exc, (httpx.InvalidURL, httpx.UnsupportedProtocol)):
            detail = "Invalid destination or proxy address. Check the URL scheme and port."
        elif isinstance(exc, ImportError):
            detail = "This proxy scheme needs an optional package that is not installed."
        elif isinstance(exc, ValueError):
            detail = "Invalid connection configuration. Check the proxy scheme and request settings."
        elif isinstance(exc, httpx.LocalProtocolError):
            detail = "Invalid request. Check the URL and bearer token."
        elif isinstance(exc, httpx.ProxyError):
            detail = "Proxy connection failed. Check authentication and access to the destination."
        elif isinstance(exc, httpx.ConnectError):
            detail = "Connection failed. Check the destination, proxy address and TLS settings."
        else:
            detail = "No response received. The request may have been processed. Check before retrying."
        return format_error("Request failed", detail)


async def until_disconnected(request: Request, operation):
    """Stop the upstream request when the browser leaves, including idle reads."""
    async def disconnected():
        while (await request.receive())["type"] != "http.disconnect":
            await asyncio.sleep(0)

    watcher = asyncio.create_task(disconnected())
    tasks = [watcher]
    try:
        await asyncio.sleep(0)
        if watcher.done():
            return ""
        task = asyncio.create_task(operation())
        tasks.append(task)
        await asyncio.wait({task, watcher}, return_when=asyncio.FIRST_COMPLETED)
        return task.result() if task.done() else ""
    finally:
        for pending in tasks:
            if not pending.done():
                pending.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@app.post("/api-call", response_class=HTMLResponse)
async def make_api_call(request: Request) -> HTMLResponse:
    if not is_from_tester_ui(request):
        logger.warning("Rejected a cross-origin API submission")
        return format_error("This endpoint only accepts requests from the tester page")

    try:
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type not in ("application/x-www-form-urlencoded", "multipart/form-data"):
            return format_error("Expected text fields")
        async with request.form(max_files=0) as form:
            fields = form.multi_items()
            if len(form) != len(fields):
                return format_error("Submit each form field only once")
            if any(not isinstance(value, str) for _, value in fields):
                return format_error("Expected text fields")
            headers = {"Content-Type": "application/json", "Accept-Encoding": "identity"}
            if token := form.get("token", "").strip():
                if not token.isascii() or not token.isprintable() or " " in token:
                    return format_error("Cannot encode request", "Use an ASCII token without whitespace.")
                headers["Authorization"] = f"Bearer {token}"
            method = form.get("method", "POST")
            if method not in ALLOWED_METHODS:
                return format_error("Unsupported method")
            body = form.get("body")
            content = None
            try:
                if method == "POST" and body:
                    value = jsonutil.loads(body)
                    if "\\u" in body:
                        # Escapes can represent unpaired surrogates even in an ASCII form.
                        json.dumps(value, ensure_ascii=False).encode("utf-8")
                    # Preserve the submitted JSON, including literal null and decimal precision.
                    content = body.encode("utf-8")
            except jsonutil.InvalidField as error:
                return format_error("Invalid JSON request", str(error))
            except UnicodeEncodeError:
                return format_error("Cannot encode request", "Use valid Unicode in the body.")
            except RecursionError:
                return format_error("JSON request too deeply nested", "Reduce the nesting depth of the JSON body.")
            except ValueError:
                return format_error("Invalid JSON request or number outside the supported range")
            url = form.get("base_url", "")

        async def submit():
            try:
                ssl_context = await asyncio.to_thread(build_tls_options)
            except TLSConfigurationError as exc:
                logger.error("TLS configuration error")
                return format_error("TLS configuration error", str(exc))
            except (ValueError, OSError):
                logger.error("TLS configuration error")
                return format_error("TLS configuration error", "Check the server trust and client settings.")
            return await send_request(method, url, headers, content, ssl_context)

        return await until_disconnected(request, submit)
    except HTTPException:
        return format_error("Expected text fields", "The form is invalid or exceeds a field limit.")
    except Exception as exc:
        logger.error("API call failed (%s)", type(exc).__name__)
        return format_error("API call failed", "Check the request fields and server configuration.")


def format_json_response(data: object) -> str:
    # Deeply nested inputs can expand dramatically when indented.
    try:
        parts = []
        size = 0
        for part in json.JSONEncoder(indent=2, allow_nan=False).iterencode(data):
            size += len(part)
            if size > transport.RESPONSE_LIMIT:
                # Indentation can be much larger than the accepted compact input.
                compact = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                safe = compact.encode("utf-8", "backslashreplace").decode("utf-8")
                return f'<pre class="response-area">{html.escape(safe)}</pre>'
            parts.append(part)
        formatted_json = "".join(parts)
        if size > 100_000:
            return f'<pre class="response-area">{html.escape(formatted_json)}</pre>'
        formatter = HtmlFormatter(style="github-dark")
        highlighted = highlight(formatted_json, JsonLexer(), formatter)
        return (
            f'<style>{formatter.get_style_defs()}</style>'
            f'<div class="response-area" style="white-space: pre;">{highlighted}</div>'
        )
    except RecursionError:
        return format_error("Could not format the response", "JSON response too deeply nested to display.")
    except ValueError:
        return format_error("Could not format the response")


def listen_options():
    if port := os.environ.get("OAT_LOCAL_PORT"):
        return {"host": "127.0.0.1", "port": int(port)}
    return {"host": "0.0.0.0", "port": 9000}


def main():
    import uvicorn
    uvicorn.run(app, **listen_options(), access_log=False)


if __name__ == "__main__":
    main()
