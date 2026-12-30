"""Parse a bounded plan. Network code is imported only for an approved execution."""

import asyncio
import os

from . import live_results, run_record, scenarios
from .recording import InputError, local_name, read_input, remove_created

COMMANDS = ("live", "inspect-run", "report-run")


def register(commands, add_output):
    live = commands.add_parser("live", help="preview selected probes or explicitly execute them",
                               allow_abbrev=False)
    live.add_argument("--target", required=True, help="exact API base including the version path")
    live.add_argument("--scenario", action="append", required=True, choices=scenarios.SCENARIOS,
                      help="repeat once per selected check, in execution order")
    live.add_argument("--model", help="explicit model for response requests")
    for option, default in [("requests", 3), ("seconds", 30), ("bytes", 524288), ("tokens", 64),
                            ("retries", 0), ("redirects", 0)]:
        low, high = scenarios.LIMITS[option]
        live.add_argument("--" + option, type=int, default=default, help=f"{low}–{high}, default {default}")
    live.add_argument("--use-token", action="store_true", help="read OAT_API_KEY only during execution")
    live.add_argument("--execute", action="store_true", help="send the requests, which may incur charges")
    live.add_argument("--save-private", metavar="NEW_FILE",
                      help="retain sensitive response bodies locally, including incomplete attempts")
    add_output(live)
    inspect = commands.add_parser("inspect-run", help="recompute a private run offline", allow_abbrev=False)
    inspect.add_argument("input")
    add_output(inspect)
    report = commands.add_parser("report-run", help="review one structural summary offline", allow_abbrev=False)
    report.add_argument("input")
    report.add_argument("--attempt", required=True, type=int, help="attempt number starting at one")
    report.add_argument("--save", metavar="DIRECTORY", help="write reviewed files to a new directory")
    add_output(report)


def execute(plan, destination):
    # Even starting an event loop can allocate a local socket pair. Keep an
    # exhausted plan offline and allow the caller to save that empty record.
    run = run_record.Run(plan.names, plan.budget)
    active = not run.halted()
    if active:
        from . import live
    if destination is None:
        return asyncio.run(live.execute(plan)) if active else run
    if active:
        live.credentials(plan)
    try:
        # Reserve the file before any billable request. Do not retry if saving fails.
        stream = open(destination, "xb", opener=lambda path, flags: os.open(path, flags, 0o600))
    except OSError:
        raise InputError("Cannot create the private file. No request was started.") from None

    saved = False
    created = None
    observed = None

    def persist(record):
        nonlocal saved, observed
        observed = record
        raw = record.raw()
        if stream.write(raw) != len(raw):
            raise OSError("Short write")
        stream.close()
        saved = True
        return record

    async def execute_and_save():
        # Loop shutdown may wait for a resolver thread. Save before that wait,
        # while the event loop still owns the interrupt handler.
        return persist(await live.execute(plan))

    try:
        try:
            created = os.fstat(stream.fileno())
            return asyncio.run(execute_and_save()) if active else persist(run)
        finally:
            if not saved:
                try:
                    stream.close()
                finally:
                    if created is not None:
                        remove_created(destination, created)
    except OSError:
        message = "Private save failed. Requests may have been sent. Check before retrying."
        if observed is not None:
            summary = live_results.summarize(observed)
            message += f"\nRecorded attempts: {len(observed.attempts)}\n"
            message += live_results.describe(summary)
        raise InputError(message) from None


def dispatch(args, save_report):
    if args.command == "live":
        plan = scenarios.Plan.create(args)
        if args.save_private is not None and (
            args.save_private in ("", "-") or not local_name(args.save_private)
        ):
            raise InputError("Choose a new local file for the private observation.")
        if not args.execute:
            return {**plan.preview(), "save_private": args.save_private is not None}
        return live_results.summarize(execute(plan, args.save_private))
    run = run_record.read_run(read_input(args.input))
    if args.command == "inspect-run":
        return live_results.summarize(run)
    report = live_results.preview(run, args.attempt)
    if args.save is not None:
        save_report(args.save, report)
    return report
