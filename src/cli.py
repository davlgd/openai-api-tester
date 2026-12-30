"""Non-interactive command line. No server imports on the offline paths."""

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys

from . import cases, sharing
from .diagnostics import EXIT, POINTS, PROFILE, RULES, RULESET, VERSION, analyze
from .recording import InputError, Unsupported, document, local_name, parse, read_input
from .samples import SAMPLES, sample_events, wire


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # The default diagnostic can echo a sensitive path or argument.
        raise InputError("Invalid arguments. Use --help for usage.")


def add_output(parser):
    parser.add_argument("--json", action="store_true", help="emit one JSON object on stdout")


def parser():
    top = Parser(prog="openai-api-tester", description="Run without arguments to start the web tester.",
                 allow_abbrev=False)
    top.add_argument("--version", action="version", version=VERSION)
    commands = top.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect", help="check a recorded SSE response offline", allow_abbrev=False)
    inspect.add_argument("input", help="recording file or - for stdin")
    inspect.add_argument("--at", default="unknown", choices=POINTS, help="observation point")
    inspect.add_argument("--profile", default=PROFILE, help="protocol profile")
    inspect.add_argument("--case-out", metavar="PATH", help="write a new synthetic collision case")
    add_output(inspect)
    rules = commands.add_parser("rules", help="list checks or describe one by ID", allow_abbrev=False)
    rules.add_argument("rule", nargs="?")
    add_output(rules)
    replay = commands.add_parser("replay", help="reproduce a synthetic finding offline", allow_abbrev=False)
    replay.add_argument("input", help="case file or - for stdin")
    add_output(replay)
    report = commands.add_parser("report", help="preview a Markdown summary and synthetic case",
                                 allow_abbrev=False)
    report.add_argument("input", help="recording file or - for stdin")
    report.add_argument("--at", default="unknown", choices=POINTS)
    report.add_argument("--save", metavar="DIRECTORY", help="create a new directory for the reviewed files")
    add_output(report)
    web = commands.add_parser("web", help="open a private local capture server", allow_abbrev=False)
    web.add_argument("--local", action="store_true", required=True, help="listen on loopback only")
    web.add_argument("--port", type=int, default=9000)
    sample = commands.add_parser("sample", help="print a synthetic SSE recording", allow_abbrev=False)
    sample.add_argument("name", choices=SAMPLES)
    return top


def local_target(path: str):
    if path == "-" or not local_name(path):
        raise InputError("Choose a new local file.")


def remove_created(path, created):
    try:
        if os.path.samestat(created, os.stat(path, follow_symlinks=False)):
            os.unlink(path)
    except OSError:
        pass


def output_file(path: str, data: bytes):
    local_target(path)
    created = None
    try:
        with open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
            created = os.fstat(stream.fileno())
            stream.write(data)
        return created
    except (OSError, KeyboardInterrupt) as error:
        if created is not None:
            remove_created(path, created)
        if isinstance(error, KeyboardInterrupt):
            raise
        raise InputError("Cannot write the output. Choose a new writable file.") from None


def save_report(directory, result):
    local_target(directory)
    dest = Path(directory)
    try:
        dest.mkdir(mode=0o700)
    except OSError:
        raise InputError("Choose a new writable directory for the report.") from None
    report = dest / "report.md"
    created = None
    try:
        created = output_file(str(report), result["markdown"].encode("utf-8"))
        if result["case"]:
            raw = json.dumps(result["case"], indent=2) + "\n"
            output_file(str(dest / "case.json"), raw.encode("utf-8"))
    except (InputError, KeyboardInterrupt):
        if created is not None:
            remove_created(report, created)
        try:
            dest.rmdir()
        except OSError:
            pass
        raise


def dispatch(args):
    if args.command == "report":
        result = sharing.preview(analyze(parse([read_input(args.input)]), args.at))
        if args.save is not None:
            save_report(args.save, result)
        return result
    if args.command == "rules":
        if args.rule is not None and args.rule not in RULES:
            raise Unsupported("Unknown diagnostic rule.")
        return {"schema": "oat.rules/1", "operation": "rules", "outcome": "pass",
                "profile": PROFILE, "analyzer": VERSION, "ruleset": RULESET,
                "rules": {key: asdict(value) for key, value in RULES.items()
                          if args.rule is None or key == args.rule}}
    if args.command == "replay":
        return cases.replay(document(read_input(args.input)))
    if args.command == "inspect":
        if args.profile != PROFILE:
            raise Unsupported("Unknown protocol profile.")
        result = analyze(parse([read_input(args.input)]), args.at, args.profile)
        if args.case_out is not None:
            data = cases.export_case(result)
            output_file(args.case_out, (json.dumps(data, indent=2) + "\n").encode())
        return result.report
    raise Unsupported("Unknown operation.")


def describe(report):
    if report.get("operation") == "report":
        return sharing.render(report)
    if "rules" in report:
        return "\n\n".join(f"{key}\n{value['expected']}\nLimit: {value['limit']}\nNext check: {value['next_check']}"
                            for key, value in report["rules"].items())
    if "message" in report:
        return report["message"]
    lines = [f"{report['operation']} | {report['outcome']} | {report['events']} events"]
    finding = report["finding"]
    if finding:
        start, end = finding["previous"], finding["at"]
        lines += [
            f"{finding['rule']} at event {end['event']} (bytes {end['start']}-{end['end']}, end excluded)",
            f"Earlier evidence at event {start['event']} (bytes {start['start']}-{start['end']}, end excluded)",
            f"Expected: {finding['expected']}", f"Observed: {finding['observed']}",
            f"Confidence: {finding['confidence']}", f"Impact: {finding['impact']}",
            f"Next check: {finding['next_check']}",
        ]
    if report["additional_conflicts"]:
        lines.append(f"Other conflicts after this finding: {report['additional_conflicts']}")
    if report["gaps"]:
        lines.append("Limits: " + ", ".join(s.replace("_", " ") for s in report["gaps"]))
    if report["unevaluated"]:
        lines.append("Checks with missing evidence: " + ", ".join(report["unevaluated"]))
    return "\n".join(lines)


def run(argv):
    machine = "--json" in argv
    try:
        args = parser().parse_args(argv)
        if args.command == "web":
            if not 0 <= args.port <= 65535:
                raise InputError("Expected a port between 0 and 65535.")
            from .capture import start_local
            start_local(args.port)
            return 0
        if args.command == "sample":
            sys.stdout.buffer.write(wire(sample_events(args.name)))
            sys.stdout.buffer.flush()
            return 0
        machine = args.json
        report = dispatch(args)
    except InputError as error:
        status = "unsupported" if isinstance(error, Unsupported) else "error"
        report = {"schema": "oat.error/1", "analyzer": VERSION, "outcome": status,
                  "message": str(error)}
    stream = sys.stdout if machine or "message" not in report else sys.stderr
    print(json.dumps(report, sort_keys=True) if machine else describe(report), file=stream, flush=True)
    return EXIT[report["outcome"]]


def main():
    if len(sys.argv) == 1:
        from .server import main as web
        return web()
    try:
        return run(sys.argv[1:])
    except KeyboardInterrupt:
        return 130
    except (OSError, UnicodeError) as error:
        # Keep interpreter shutdown from retrying a failed flush and exiting 120.
        try:
            with open(os.devnull, "wb") as sink:
                os.dup2(sink.fileno(), sys.stdout.fileno())
        except OSError:
            pass
        if not isinstance(error, BrokenPipeError):
            try:
                os.write(2, b"Cannot write the output.\n")
            except OSError:
                pass
        return EXIT["error"]


if __name__ == "__main__":
    sys.exit(main())
