"""Small invented Responses exchanges for offline examples and controls."""

import json

SAMPLES = ("control", "collision", "cut")


def wire(events):
    return b"".join(
        ("event: " + e["type"] + "\ndata: " +
         json.dumps(e, separators=(",", ":"), ensure_ascii=True, allow_nan=False) + "\n\n").encode()
        for e in events
    )


def initial_events():
    return [
        {"type": kind, "sequence_number": i, "response": {
            "id": "demo", "status": "in_progress", "output": [],
        }}
        for i, kind in enumerate(("response.created", "response.in_progress"))
    ]


def sample_events(example):
    if example not in SAMPLES:
        raise ValueError("Unknown example.")
    events = initial_events()

    def add(kind, **fields):
        events.append({"type": "response." + kind, "sequence_number": len(events), **fields})

    indexes = (0, 0 if example == "collision" else 1)
    items = [{"id": name, "type": "function_call", "name": "echo", "call_id": "call_" + name,
              "arguments": "", "status": "in_progress"} for name in ("A", "B")]
    for item, slot in zip(items, indexes):
        add("output_item.added", output_index=slot, item=item.copy())
    for fragment in ('{"n":', '1}'):
        for item, slot in zip(items, indexes):
            add("function_call_arguments.delta", output_index=slot, item_id=item["id"], delta=fragment)
    for item, slot in zip(items, indexes):
        item.update(status="completed", arguments='{"n":1}')
        add("function_call_arguments.done", output_index=slot, item_id=item["id"],
            name=item["name"], arguments=item["arguments"])
        add("output_item.done", output_index=slot, item=item)
    if example != "cut":
        add("completed", response={"id": "demo", "status": "completed", "output": items})
    return events
