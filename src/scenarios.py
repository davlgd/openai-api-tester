"""Fixed, inert probes for one explicitly selected API base."""

from dataclasses import dataclass
import ipaddress
import re
from urllib.parse import urlsplit

from .diagnostics import VERSION
from .recording import InputError, Unsupported

SCENARIOS = ("models", "basic", "stream", "tool", "tool-stream", "tool-result", "structured", "error")
STREAMS = ("stream", "tool-stream")
MAX_REQUESTS = 24
MAX_BYTES = 2 * 1024 * 1024
MAX_SECONDS = 120
LIMITS = {"requests": (0, MAX_REQUESTS), "seconds": (1, MAX_SECONDS), "bytes": (0, MAX_BYTES),
          "tokens": (16, 1024), "retries": (0, 2), "redirects": (0, 1)}


def base_url(target: str):
    """Validate an explicit origin and optional prefix without resolving it."""
    if (len(target) > 1024 or not target.isascii() or not target.isprintable()
            or re.search(r"[\s\\?#%@]", target)):
        raise InputError("Expected an absolute base URL without credentials, query or fragment.")
    try:
        parts = urlsplit(target)
        port = parts.port
        host = parts.hostname
    except ValueError:
        raise InputError("Invalid host or port.") from None
    if not host or port == 0 or parts.netloc.endswith(":"):
        raise InputError("Expected a valid host and optional port.")
    if ":" in host:
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            raise InputError("Invalid IPv6 host.") from None
        authority = f"[{host}]"
    else:
        if len(host) > 253 or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in host.split(".")
        ):
            raise InputError("Invalid host name.")
        authority = host
    if port is not None:
        authority += f":{port}"
    if parts.netloc.lower() != authority:
        raise InputError("Use a canonical host and port.")
    if parts.scheme != "https" and not (parts.scheme == "http" and host in ("127.0.0.1", "::1")):
        raise InputError("Use HTTPS or a literal HTTP loopback address.")
    path = parts.path.removesuffix("/")
    if not re.fullmatch(r"(?:/[A-Za-z0-9._~-]+)*", path) or any(
        item in (".", "..") for item in path.split("/")
    ):
        raise InputError("Choose a simple path prefix without dot segments.")
    return f"{parts.scheme}://{authority}{path}"


def selected(names):
    if not isinstance(names, (list, tuple)) or not names:
        raise InputError("Select at least one scenario.")
    if len(names) > len(SCENARIOS) or any(name not in SCENARIOS for name in names):
        raise Unsupported("Unsupported scenario list.")
    if len(set(names)) != len(names):
        raise InputError("Choose each scenario once.")
    return tuple(names)


def limits(values):
    if not isinstance(values, dict) or values.keys() != LIMITS.keys():
        raise InputError("Missing or unknown budget limit.")
    for key, (low, high) in LIMITS.items():
        value = values[key]
        if type(value) is not int or not low <= value <= high:
            raise InputError(f"Choose {key} between {low} and {high}.")
    return values


def path(name):
    return "/models" if name == "models" else "/responses"


@dataclass(frozen=True)
class Plan:
    target: str
    names: tuple[str, ...]
    model: str | None
    budget: dict
    use_token: bool

    @classmethod
    def create(cls, args):
        names = selected(args.scenario)
        target = base_url(args.target)
        if names != ("models",) and not args.model:
            raise InputError("Choose a model for the selected scenarios.")
        if args.model is not None and not re.fullmatch(r"[A-Za-z0-9._:/-]{1,160}", args.model):
            raise InputError("Choose a simple model identifier.")
        budget = limits({key: getattr(args, key) for key in LIMITS})
        return cls(target, names, args.model, budget, args.use_token)

    def preview(self):
        per_probe = 1 + self.budget["redirects"] + self.budget["retries"]
        maximum = min(self.budget["requests"], len(self.names) * per_probe) if self.budget["bytes"] else 0
        steps = [{"scenario": name, "method": "GET" if name == "models" else "POST",
                  "path": path(name), "max_output_tokens": None if name == "models" else self.budget["tokens"]}
                 for name in self.names]
        return {"schema": "oat.plan/1", "operation": "live", "outcome": "pass", "analyzer": VERSION,
                "mode": "preview", "target": self.target, "steps": steps, "limits": self.budget,
                "model": None if self.names == ("models",) else self.model,
                "max_attempts": maximum, "use_token": self.use_token,
                "warning": "Each POST may cost money. Token limits and charges depend on the service."}


def payload(name, model, tokens):
    """Construct one known request. No part of a prior reply enters a new request."""
    if name == "models":
        return None
    request = {"model": model, "store": False, "max_output_tokens": tokens,
               "input": "Reply with the single word OK.", "stream": name in STREAMS}
    schema = {"type": "object", "properties": {"n": {"type": "integer", "enum": [7]}},
              "required": ["n"], "additionalProperties": False}
    if name in ("tool", "tool-stream"):
        request.update(input="Call demo_echo with n equal to 7.",
                       tools=[{"type": "function", "name": "demo_echo", "parameters": schema,
                               "description": "Simulated echo for a local test.", "strict": True}],
                       tool_choice={"type": "function", "name": "demo_echo"}, parallel_tool_calls=False)
    elif name == "tool-result":
        request["input"] = [
            {"role": "user", "content": "Repeat only the integer from the simulated result."},
            {"type": "function_call", "name": "demo_echo", "call_id": "sample_call", "arguments": '{"n":7}'},
            {"type": "function_call_output", "call_id": "sample_call", "output": '{"n":7}'},
        ]
    elif name == "structured":
        request.update(input="Return the integer 7 as n.",
                       text={"format": {"type": "json_schema", "name": "demo", "schema": schema, "strict": True}})
    elif name == "error":
        request["input"] = 7  # Deliberately invalid type. The service might still accept or bill it.
    return request
