"""Find one dispatched terminal for either browser or live captures."""

import re

from .diagnostics import TERMINALS
from .recording import parse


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
                    # A leading BOM belongs to the stream, never to a later frame.
                    events = parse([frame], stream_start=self.frame_start == 0).events
                    if events:
                        event = events[-1]
                        kind = event.value.get("type")
                        if event.sentinel or (isinstance(kind, str) and kind in TERMINALS):
                            return end
                if pending_cr:
                    self.cursor = start
                    return None
                self.frame_start = end
            self.line_start = end
        self.cursor = len(data)
        return None
