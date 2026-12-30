"""A small independent converter. The expectations come from its caller."""

import json
import unittest

from src.diagnostics import analyze
from src.recording import parse
from src.sharing import preview

REQUESTED = [("left", 0), ("right", 1)]


def convert(tasks, *, broken):
    response = {"id": "test", "status": "in_progress", "output": []}
    events = [{"type": "response.created", "response": response}]
    output = []
    for name, position in tasks:
        slot = 0 if broken else position
        item = {"type": "function_call", "name": "echo", "call_id": "call-" + name,
                "id": name, "arguments": ""}
        events.append({"type": "response.output_item.added", "output_index": slot, "item": item})
        fields = {"item_id": name, "output_index": slot}
        events.append({"type": "response.function_call_arguments.delta", **fields, "delta": "{}"})
        events.append({"type": "response.function_call_arguments.done", **fields, "name": "echo",
                       "arguments": "{}"})
        finished = {**item, "arguments": "{}"}
        events.append({"type": "response.output_item.done", "output_index": slot, "item": finished})
        output.append(finished)
    events.append({"type": "response.completed",
                   "response": {**response, "output": output, "status": "completed"}})
    return b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events)


class HandoffTests(unittest.TestCase):
    def test_converter(self):
        for broken in (True, False):
            recording = parse([convert(REQUESTED, broken=broken)])
            result = analyze(recording)
            supplied = [(e.value["item"]["id"], e.value["output_index"]) for e in recording.events
                        if e.value["type"] == "response.output_item.added"]
            self.assertEqual(supplied == REQUESTED, not broken)
            self.assertEqual(result.report["outcome"], "fail" if broken else "pass")
            if broken:
                original = result.report["finding"]
                self.assertEqual(original["rule"], "index.collision")
                self.assertEqual((original["previous"]["event"], original["at"]["event"]), (2, 6))
                self.assertEqual(preview(result)["case"]["expect"]["at"], 4)
