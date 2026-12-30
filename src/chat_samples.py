"""Synthetic tool-only Chat Completions streams with closing statistics."""

import json


def chunks():
    def chunk(delta, finish=None):
        return {"object": "chat.completion.chunk", "id": "turn", "model": "demo", "created": 4,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

    call = {"index": 0, "type": "function", "id": "call", "function": {"name": "echo", "arguments": ""}}
    return [
        chunk({"role": "assistant", "tool_calls": [call]}),
        chunk({"tool_calls": [{"index": 0, "function": {"arguments": '{"n":1}'}}]}),
        chunk({}, "tool_calls"),
        {**chunk({}), "choices": [], "usage": {"prompt_tokens": 2, "completion_tokens": 2, "total_tokens": 4}},
    ]


def chat_wire(events, done=True):
    wire = b"".join(("data: " + json.dumps(event, separators=(",", ":")) + "\n\n").encode()
                    for event in events)
    return wire + (b"data: [DONE]\n\n" if done else b"")
