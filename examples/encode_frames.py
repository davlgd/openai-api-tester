"""Write a synthetic frames fixture as an SSE recording for the installed tester."""

import argparse
import json
import sys

try:
    from src.cli import output_file
    from src.recording import InputError, MAX_EVENTS, document, parse, read_input
except ImportError:
    if __name__ != "__main__":
        raise
    print("Install the matching tester and its dependencies in this environment.", file=sys.stderr)
    raise SystemExit(2) from None


def recording(raw):
    fixture = document(raw)
    frames = fixture.get("frames")
    if (set(fixture) - {"frames", "observations"} or not isinstance(frames, list)
            or not 1 <= len(frames) <= MAX_EVENTS):
        raise InputError("Expected a nonempty frames fixture.")
    parts = []
    for frame in frames:
        if frame == "[DONE]":
            data = b"[DONE]"
        elif isinstance(frame, dict):
            data = json.dumps(frame, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")
        else:
            raise InputError("Expected an event object or the end marker.")
        parts.append(b"data: " + data + b"\n\n")
    # Check the final wire size and event limits before creating the file.
    parse(parts)
    return b"".join(parts)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("input", help="local JSON file containing frames")
    parser.add_argument("output", help="new local SSE file")
    args = parser.parse_args()
    try:
        output_file(args.output, recording(read_input(args.input)))
    except InputError as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
