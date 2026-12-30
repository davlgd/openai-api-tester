"""Bounded input and SSE framing. Byte ranges are zero-based and half-open."""

from dataclasses import dataclass
import os
from pathlib import Path
import queue
import re
import stat
import threading
import time

from . import jsonutil

MAX_BYTES = 4 * 1024 * 1024
MAX_EVENT = 256 * 1024
MAX_EVENTS = 10_000
MAX_NODES = 120_000
MAX_DEPTH = 48
SECONDS = 10


class InputError(Exception):
    """Only fixed messages may be exposed to a caller."""


class Unsupported(InputError):
    """The requested format, rule or capability is unavailable."""


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if re.search(r"[\ud800-\udfff]", key):
            raise InputError("Unpaired surrogate in JSON key.")
        if key in result:
            raise InputError("Duplicate JSON field.")
        result[key] = value
    return result


def decode(raw: bytes | str):
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        # Set bounds before allocating the decoded tree. Skip quoted text and
        # escaped characters, including backslashes that precede a quote.
        quoted = False
        depth = separators = 0
        for match in re.finditer(r'\\.|["{}\[\],]', raw):
            token = match[0]
            if token == '"':
                quoted = not quoted
            elif not quoted:
                if token in ("[", "{"):
                    depth += 1
                    if depth > MAX_DEPTH + 1:
                        raise InputError("JSON depth limit exceeded.")
                elif token in ("]", "}"):
                    depth -= 1
                elif token == ",":
                    separators += 1
                    if separators > MAX_NODES:
                        raise InputError("JSON node limit exceeded.")
        return jsonutil.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise InputError("Malformed JSON, UTF-8 or number.") from None


def _count(value, depth=0):
    if depth > MAX_DEPTH:
        raise InputError("JSON depth limit exceeded.")
    if isinstance(value, dict):
        return 1 + sum(_count(v, depth + 1) for v in value.values())
    if isinstance(value, list):
        return 1 + sum(_count(v, depth + 1) for v in value)
    if isinstance(value, str) and re.search(r"[\ud800-\udfff]", value):
        raise InputError("Unpaired surrogate in JSON.")
    return 1


def document(raw: bytes) -> dict:
    if len(raw) > MAX_BYTES:
        raise InputError("Input byte limit exceeded.")
    data = decode(raw)
    if not isinstance(data, dict) or _count(data) > MAX_NODES:
        raise InputError("Expected a bounded JSON object.")
    return data


def remove_created(path, created):
    try:
        if os.path.samestat(created, os.stat(path, follow_symlinks=False)):
            os.unlink(path)
    except OSError:
        pass


def local_name(name: str) -> bool:
    # Both separators can form a network path on Windows.
    normalized = name.replace("\\", "/")
    return "://" not in name and not normalized.startswith("//")


def read_input(name: str) -> bytes:
    """Bound even a stalled stdin pipe. Never interpret a document as a URL."""
    result = queue.SimpleQueue()

    def read():
        try:
            if name == "-":
                data = bytearray()
                while chunk := os.read(0, min(65536, MAX_BYTES + 1 - len(data))):
                    data.extend(chunk)
                    if len(data) > MAX_BYTES:
                        break
            else:
                if not local_name(name):
                    raise InputError("Expected a local file or standard input.")
                file = Path(name)
                if not stat.S_ISREG(file.stat().st_mode):
                    raise InputError("Input must be a regular file.")
                with file.open("rb") as source:
                    data = source.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise InputError("Input byte limit exceeded.")
            result.put(bytes(data))
        except InputError as error:
            result.put(error)
        except (OSError, ValueError):
            result.put(InputError("Cannot read the input."))

    threading.Thread(target=read, daemon=True).start()
    try:
        item = result.get(timeout=SECONDS)
    except queue.Empty:
        raise InputError("Input deadline exceeded.") from None
    if isinstance(item, InputError):
        raise item
    return item


@dataclass(frozen=True, slots=True)
class Event:
    number: int
    start: int
    end: int
    value: dict
    sentinel: bool = False
    event_type: str = ""

    def position(self):
        return {"event": self.number, "start": self.start, "end": self.end}


@dataclass(frozen=True, slots=True)
class Recording:
    events: list[Event]
    size: int
    tail: dict | None


def parse(chunks) -> Recording:
    """Collect bounded bytes before decoding. Never dispatch an EOF fragment."""
    deadline = time.monotonic() + SECONDS
    buf = bytearray()

    def check_time():
        if time.monotonic() > deadline:
            raise InputError("Analysis deadline exceeded.")

    for chunk in chunks:
        check_time()
        if len(buf) + len(chunk) > MAX_BYTES:
            raise InputError("Input byte limit exceeded.")
        buf.extend(chunk)
    events = []
    pos = 3 if buf.startswith(b"\xef\xbb\xbf") else 0
    start = pos
    data = []
    event_type = ""
    nodes = 0
    for match in re.finditer(rb"\r\n?|\n", buf):
        check_time()
        if match.end() - start > MAX_EVENT:
            raise InputError("Event byte limit exceeded.")
        try:
            line = buf[pos:match.start()].decode("utf-8")
        except UnicodeError:
            raise InputError("Invalid UTF-8 in the recording.") from None
        pos = match.end()
        if line:
            field, _, value = line.partition(":")
            if field == "data":
                data.append(value.removeprefix(" "))
            elif field == "event":
                event_type = value.removeprefix(" ")
            continue
        if data:
            if len(events) >= MAX_EVENTS:
                raise InputError("Too many events.")
            payload = "\n".join(data)
            if payload == "[DONE]":
                item = {"type": "[DONE]"}
            else:
                item = decode(payload)
            if not isinstance(item, dict):
                raise InputError("Expected a JSON object in each event.")
            nodes += _count(item)
            if nodes > MAX_NODES:
                raise InputError("JSON node limit exceeded.")
            if (payload != "[DONE]" and event_type and event_type != "message"
                    and isinstance(item.get("type"), str) and item["type"] and event_type != item["type"]):
                raise InputError("The SSE and JSON event types disagree.")
            events.append(Event(len(events) + 1, start, pos, item, payload == "[DONE]", event_type))
            data = []
        start = pos
        event_type = ""
    if len(buf) - start > MAX_EVENT:
        raise InputError("Event byte limit exceeded.")
    # A heartbeat after a dispatched terminal has no pending event data.
    comment_only = all(line.startswith(b":") for line in buf[start:].splitlines())
    tail = None if comment_only else {"start": start, "end": len(buf)}
    check_time()
    return Recording(events, len(buf), tail)
