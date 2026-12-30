"""Build public previews from structural evidence only."""

from dataclasses import dataclass
import json

from . import cases
from .diagnostics import Analysis, RULES, VERSION, analyze, identifier, index
from .recording import Unsupported, parse
from .samples import wire


@dataclass(frozen=True)
class Pair:
    """Only properties a synthetic case can honestly preserve."""
    kinds: tuple[str, str]
    same_function: bool | None
    same_call: bool | None


def evidence(analysis: Analysis) -> Pair:
    finding = analysis.report["finding"]
    if not finding or finding["rule"] != "index.collision":
        raise Unsupported("This template requires an index collision as the first finding.")
    first, second = [analysis.recording.events[finding[key]["event"] - 1]
                     for key in ("previous", "at")]
    a, b = first.value, second.value
    if not (first.number < second.number and a.get("type") == b.get("type") == "response.output_item.added"
            and index(a.get("output_index")) and a["output_index"] == b.get("output_index")):
        raise Unsupported("The two openings do not establish the required index relationship.")
    left, right = a["item"], b["item"]
    kinds = left.get("type"), right.get("type")
    if left.get("id") == right.get("id") or not all(k in cases.KINDS for k in kinds):
        raise Unsupported("The item pair has no supported synthetic representation.")
    for item in (left, right):
        if item["type"] == "function_call" and not all(
            identifier(item.get(key)) for key in ("name", "call_id")
        ):
            raise Unsupported("The relationship between calls is unknown.")
    if kinds == ("function_call", "function_call"):
        return Pair(kinds, left["name"] == right["name"], left["call_id"] == right["call_id"])
    return Pair(kinds, None, None)


def reduce_case(source: Analysis):
    """One bounded projection. Recheck both the rule and the ordered relationship."""
    original = evidence(source)
    proposal = cases.synthetic(original.kinds, source.report["capture"]["point"])
    reduced = analyze(parse([wire(proposal["events"])]), proposal["capture"]["point"])
    if evidence(reduced) != original:
        raise Unsupported("Reduction would change which items or calls are related.")
    if cases.replay(proposal)["outcome"] != "pass":
        raise Unsupported("The smaller example did not reproduce the finding.")
    return proposal


def markdown(report, reason):
    """Use only the analyzer's controlled vocabulary, counts and positions."""
    capture = report["capture"]
    lines = [
        "# Stream diagnosis", "",
        f"**{report['outcome'].capitalize()}** · {report['events']} events · {report['bytes']} bytes", "",
        f"Observed at `{capture['point']}`. Start {capture['start']}. End {capture['end']}.", "",
    ]
    finding = report["finding"]
    if finding:
        key = finding["rule"]
        rule = RULES[key]
        lines.extend([
            f"## First conflict · `{key}`", "", rule.observed, "",
            "| Evidence | Event | Byte range |", "| --- | ---: | --- |",
        ])
        for label, field in (("Earlier", "previous"), ("Conflict", "at")):
            pos = finding[field]
            lines.append(f"| {label} | {pos['event']} | `[{pos['start']}, {pos['end']})` |")
        lines.extend(["", f"**Expected** · {rule.expected}", "", f"**Next check** · {rule.next_check}",
                      "", f"**Limit** · {rule.limit}", ""])
        if report["additional_conflicts"]:
            lines += [f"Other conflicts after this finding · {report['additional_conflicts']}", ""]
    if report["gaps"]:
        lines += ["## Evidence gaps", ""]
        lines += ["- " + gap.replace("_", " ").capitalize() for gap in report["gaps"]]
        lines += [""]
    if report["unevaluated"]:
        lines += ["## Checks with missing evidence", ""]
        lines += [f"- `{key}`" for key in report["unevaluated"]]
        lines += [""]
    if reason:
        lines += ["## Summary only", "", reason, ""]
    else:
        lines += ["## Reproduce the conflict", "",
                  "Save the separate synthetic file as `case.json`. Its event numbers may differ.", "",
                  "```sh", "openai-api-tester replay case.json", "```", ""]
    lines += ["---", "", f"Analyzer `{VERSION}` · profile `{report['profile']}` · rules `{report['ruleset']}`", ""]
    return "\n".join(lines)


def preview(analysis: Analysis):
    case = reason = None
    try:
        case = reduce_case(analysis)
    except Unsupported as exc:
        reason = str(exc)
    return {
        "schema": "oat.share/1", "operation": "report", "analyzer": VERSION,
        "outcome": analysis.report["outcome"], "markdown": markdown(analysis.report, reason),
        "case": case, "reason": reason,
    }


def render(prepared):
    parts = [prepared["markdown"]]
    if prepared["case"]:
        parts += ["## Synthetic file", "", "```json", json.dumps(prepared["case"], indent=2), "```", ""]
    return "\n".join(parts)
