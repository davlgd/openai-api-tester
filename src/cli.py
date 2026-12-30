"""Non-interactive command line. No server imports on the offline paths."""

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys

from . import cases, chat, comparison, sharing
from .chat_samples import chat_wire, chunks
from . import expectations, verification
from . import live_cli, live_results
from . import session_checks, session_data, session_view
from .diagnostics import EXIT, POINTS, PROFILE, RULES, RULESET, VERSION, analyze
from .recording import InputError, Unsupported, document, local_name, parse, read_input, remove_created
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
    rules.add_argument("--profile", default=PROFILE, help="protocol profile")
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
    sample.add_argument("name", choices=(*SAMPLES, "chat"))
    compare = commands.add_parser("compare", help="compare two recorded exchanges offline", allow_abbrev=False)
    compare.add_argument("left")
    compare.add_argument("right")
    compare.add_argument("--profile", default=PROFILE, help="profile used for both streams by default")
    compare.add_argument("--right-profile", help="override the second stream's profile")
    for side in ("left", "right"):
        compare.add_argument("--" + side + "-at", choices=POINTS, default="unknown")
        compare.add_argument("--" + side + "-request", metavar="JSON", help="optional request body")
        compare.add_argument("--" + side + "-client", metavar="JSON", help="optional client observation")
    add_output(compare)
    verify = commands.add_parser("verify", help="check fresh output against a trusted definition",
                                 allow_abbrev=False)
    verify.add_argument("input", help="candidate recording file or - for stdin")
    verify.add_argument("--expect", required=True, metavar="FILE", help="separate trusted test definition")
    verify.add_argument("--at", default="unknown", choices=POINTS, help="observation point")
    add_output(verify)
    live_cli.register(commands, add_output)
    for operation, description in (("session", "inspect related turns, attempts and receipts offline"),
                                   ("verify-session", "check a session against independent expectations")):
        command = commands.add_parser(operation, help=description, allow_abbrev=False)
        command.add_argument("input", help="session file or - for stdin")
        command.add_argument("--timeline", metavar="NEW_FILE", help="write a static local HTML view")
        if operation == "verify-session":
            command.add_argument("--expect", metavar="FILE", required=True, help="trusted test definition")
        add_output(command)
    return top


def local_target(path: str):
    if path == "-" or not local_name(path):
        raise InputError("Choose a new local file.")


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


def compare_inputs(args):
    right_profile = args.right_profile if args.right_profile is not None else args.profile
    if not all(p in (PROFILE, chat.PROFILE) for p in (args.profile, right_profile)):
        raise Unsupported("Unsupported comparison profile.")
    paths = (args.left_request, args.right_request, args.left_client, args.right_client)
    if (args.left, args.right, *paths).count("-") > 1:
        raise InputError("Only one input can come from standard input.")
    left = comparison.inspect(read_input(args.left), args.profile, args.left_at)
    right = comparison.inspect(read_input(args.right), right_profile, args.right_at)
    inputs = tuple(document(read_input(f)) if f is not None else None for f in paths)
    return comparison.compare(left, right, requests=inputs[:2], clients=inputs[2:])


def trusted_definition(args, load):
    """Both verifiers take expectations from a separate local file."""
    if args.expect == "-" or args.input == args.expect:
        raise InputError("Select the trusted definition from a separate local file.")
    expected = load(read_input(args.expect))
    if args.input != "-":
        if not local_name(args.input):
            raise InputError("Choose a local candidate file or standard input.")
        try:
            if os.path.samefile(args.input, args.expect):
                raise InputError("Choose separate test and candidate files.")
        except OSError:
            raise InputError("Cannot identify the selected files.") from None
    return expected


def dispatch(args):
    if args.command in ("session", "verify-session"):
        expected = None
        if args.command == "verify-session":
            expected = trusted_definition(args, session_data.expectations)
        report = session_checks.analyze(read_input(args.input), expected)
        if args.timeline is not None:
            output_file(args.timeline, session_view.timeline(report))
        return report
    if args.command in live_cli.COMMANDS:
        return live_cli.dispatch(args, save_report)
    if args.command == "verify":
        calls = trusted_definition(args, expectations.load)
        return verification.verify(calls, read_input(args.input), point=args.at)
    if args.command == "compare":
        return compare_inputs(args)
    if args.command == "report":
        result = sharing.preview(analyze(parse([read_input(args.input)]), args.at))
        if args.save is not None:
            save_report(args.save, result)
        return result
    if args.command == "rules":
        if args.profile not in (PROFILE, chat.PROFILE):
            raise Unsupported("Unknown protocol profile.")
        catalog, ruleset = (RULES, RULESET) if args.profile == PROFILE else (chat.RULES, chat.RULESET)
        if args.rule is not None and args.rule not in catalog:
            raise Unsupported("Unknown diagnostic rule.")
        return {"schema": "oat.rules/1", "operation": "rules", "outcome": "pass",
                "profile": args.profile, "analyzer": VERSION, "ruleset": ruleset,
                "rules": {key: asdict(value) for key, value in catalog.items()
                          if args.rule is None or key == args.rule}}
    if args.command == "replay":
        return cases.replay(document(read_input(args.input)))
    if args.command == "inspect":
        if args.profile not in (PROFILE, chat.PROFILE):
            raise Unsupported("Unknown protocol profile.")
        if args.case_out is not None and args.profile != PROFILE:
            raise Unsupported("Synthetic collision cases require responses-sse/1.")
        result = comparison.inspect(read_input(args.input), args.profile, args.at).analysis
        if args.case_out is not None:
            data = cases.export_case(result)
            output_file(args.case_out, (json.dumps(data, indent=2) + "\n").encode())
        return result.report
    raise Unsupported("Unknown operation.")


def describe(report):
    if report.get("operation") in ("session", "verify-session"):
        return session_view.describe(report)
    if report.get("operation") == "live":
        return live_results.describe(report)
    if report.get("operation") == "verify":
        return verification.describe(report)
    if report.get("operation") == "compare":
        return comparison.describe(report)
    if report.get("operation") == "report":
        return sharing.render(report)
    if "rules" in report:
        heading = f"{report['profile']} | {report['ruleset']}"
        entries = [f"{key}\n{value['expected']}\nLimit: {value['limit']}\nNext check: {value['next_check']}"
                   for key, value in report["rules"].items()]
        return "\n\n".join([heading, *entries])
    if "message" in report:
        return report["message"]
    lines = [f"{report['operation']} | {report['outcome']} | {report['events']} events",
             f"{report['profile']} | {report['ruleset']}"]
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
            raw = chat_wire(chunks()) if args.name == 'chat' else wire(sample_events(args.name))
            sys.stdout.buffer.write(raw)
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
    if report.get("stop") == "cancelled" or report["outcome"] == "cancelled":
        return 130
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
