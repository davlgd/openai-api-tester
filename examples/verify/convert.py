"""Independent two-call fixture converter. Deliberate defects are selected by the harness."""

import json
from pathlib import Path
import sys

VARIANTS = ("collision", "lost", "swapped", "cut", "ambiguous", "final", "fixed")


def convert(request, variant):
    if variant not in VARIANTS:
        raise ValueError("Unknown variant")
    tasks = request["tasks"]
    if variant in ("lost", "cut"):
        tasks = tasks[:1]
    values = [task["n"] for task in tasks]
    if variant == "swapped":
        values.reverse()
    indexes = [0 if variant == "collision" else i for i in range(len(tasks))]
    opened = [{"id": "item-" + t["id"], "call_id": "call-" + t["id"], "name": "echo",
               "arguments": "", "status": "in_progress", "type": "function_call"} for t in tasks]
    response = {"id": "trial", "status": "in_progress", "output": []}
    events = []

    def emit(kind, **fields):
        events.append({"type": "response." + kind, "sequence_number": len(events), **fields})

    emit("created", response=response)
    for slot, item in zip(indexes, opened, strict=True):
        emit("output_item.added", output_index=slot, item=item)
    parts = [('{"n":', json.dumps(n) + '}') for n in values]
    for pair in zip(*parts):
        for slot, item, part in zip(indexes, opened, pair, strict=True):
            emit("function_call_arguments.delta", item_id=item["id"], output_index=slot, delta=part)
    output = []
    for slot, item, pair in zip(indexes, opened, parts, strict=True):
        args = "".join(pair)
        emit("function_call_arguments.done", output_index=slot, item_id=item["id"],
             name=item["name"], arguments=args)
        done = {**item, "arguments": args, "status": "completed"}
        emit("output_item.done", output_index=slot, item=done)
        output.append(done.copy())
    if variant == "final":
        output[-1]["arguments"] = "{}"
    if variant != "cut":
        emit("completed", response={**response, "status": "completed", "output": output})
    if variant == "ambiguous":
        for event in events:
            event.pop("output_index", None)
    return events


def render(events):
    return b"".join(b"data: " + json.dumps(event).encode("ascii") + b"\n\n" for event in events)


if __name__ == "__main__":
    request = json.loads(Path(__file__).with_name("input.json").read_bytes())
    sys.stdout.buffer.write(render(convert(request, sys.argv[1])))
