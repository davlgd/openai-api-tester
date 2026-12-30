"""Text and offline HTML views of exactly the structural session report."""

from html import escape

from .recording import InputError

STYLES = """
:root { color-scheme: light; --ink:#142e42; --line:#cbd9db; --green:#00675e; --amber:#8d4300; }
* { box-sizing:border-box; }
body { margin:0; color:var(--ink); background:#f6f7f3; font:1rem/1.55 system-ui,sans-serif; }
main { width:min(66rem,92%); margin:3rem auto; }
header { border-top:.35rem solid var(--green); padding-top:1.4rem; }
h1 { margin:.4rem 0; font-size:clamp(2rem,4vw,3rem); line-height:1.2; letter-spacing:-.03em; }
h2 { margin:2rem 0 .6rem; font-size:1.28rem; }
a { color:var(--green); text-underline-offset:.2em; }
nav { display:flex; flex-wrap:wrap; gap:.75rem; }
strong, small { display:block; }
small { color:#405c69; }
.panel, li { background:white; padding:1rem; border:1px solid var(--line); border-radius:.4rem; }
.panel { margin:1rem 0; }
.panel p { margin:.35rem 0; }
.operation { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:.4rem .8rem; }
.operation dl { display:contents; }
.operation dt { color:#405c69; font-size:.9rem; }
.operation dd { margin:0; font-variant-numeric:tabular-nums; }
ol { list-style:none; margin:0; padding:0; }
li { display:grid; grid-template-columns:4rem 13rem minmax(0,1fr); gap:.7rem; margin:.4rem 0; }
li span, .panel { overflow-wrap:anywhere; }
li.turn { margin-top:1.3rem; background:#e1f3eb; }
li.issue, .issue { background:#fff0dd; border-color:#cd772a; color:var(--amber); }
li:target, :focus-visible { outline:.2rem solid #2164af; outline-offset:.1rem; }
.tag { color:var(--green); font-weight:700; letter-spacing:.08em; text-transform:uppercase; }
.num { font:600 1rem/1.6 ui-monospace,monospace; }
@media(max-width:40rem) {
  main { margin:1rem auto; }
  .operation { grid-template-columns:1fr; }
  .operation dl div { display:grid; grid-template-columns:1fr 1fr; column-gap:.5rem; }
  li { grid-template-columns:3rem 1fr; }
  li span:last-child { grid-column:1 / -1; }
}
@media print { li, .panel { break-inside:avoid; } nav { display:none; } }
"""


def label(row):
    fields = [row["kind"]]
    for key in ("mode", "via", "status"):
        if key in row:
            fields.append(row[key])
    if "index" in row:
        fields.append(f"index {row['index']}")
    return " · ".join(fields)


def reference(number, html):
    return f'<a href="#event-{number}">#{number}</a>' if html else f"#{number}"


def refs(numbers, html):
    return ", ".join(reference(n, html) for n in numbers) or "none observed"


def links(row, html):
    parts = []
    for link in row["links"]:
        state = " (" + link["state"] + ")" if link["state"] != "linked" else ""
        parts.append(f"{link['role']}{state} {refs(link['events'], html)}")
    return " · ".join(parts)


def claims(report, html):
    for i, record in enumerate(report["operations"], start=1):
        metrics = (("Deliveries", record["deliveries"]),
                   ("Distinct executions", record["execution_evidence"]),
                   ("Distinct effects", record["effect_evidence"]))
        if html:
            values = "".join(f"<div><dt>{key}</dt><dd>{refs(numbers, True)}</dd></div>"
                             for key, numbers in metrics)
            yield f'<div class="operation"><strong>Operation {i}</strong><dl>{values}</dl></div>'
        else:
            labels = [f"{key.lower()} {refs(numbers, False)}" for key, numbers in metrics]
            yield " · ".join([f"Operation {i}", *labels])
    for item in report["histories"]:
        yield (f"Stored {reference(item['stored'], html)} and history {reference(item['history'], html)}"
               f" · {item['state']}")


MESSAGES = {
    "result_links": "The next turn did not carry the expected result links.",
    "repeated_execution": "Distinct execution receipts name the same logical operation.",
    "lost_operation": "An expected operation is missing from this attempt.",
    "unexpected_operation": "An additional operation was delivered.",
    "slot_collision": "Two call identifiers claim one index in this attempt.",
    "second_completion": "Two endings were recorded for the same attempt.",
    "unexpected_completion": "The attempt ended with a different status.",
    "no_compatible_attempt": "No remaining placement of this attempt satisfies the expected sequence.",
    "unexpected_attempt": "This attempt does not match the expected turn and route.",
    "unexpected_parent_attempt": "This attempt links to a different predecessor.",
    "attempt_count": "The number of attempts differs from the test definition.",
    "unexpected_result_source": "A turn uses a different source for its results.",
}


def highlights(report, html):
    first = report["finding"]
    if first:
        earlier = (" · earlier " + reference(first["previous"], html)) if first["previous"] else ""
        yield f"First conflict {reference(first['event'], html)}{earlier} · {MESSAGES[first['reason']]}"
        if report["additional_conflicts"]:
            yield f"Other conflicts after this finding · {report['additional_conflicts']}"
    for gap in report["gaps"]:
        yield f"Gap {reference(gap['event'], html)} · {gap['reason'].replace('_', ' ')}"


def describe(report):
    rows = [f"{report['operation']} | {report['outcome']} | {report['coverage']} coverage",
            f"{report['profile']} | {report['ruleset']}", *highlights(report, False),
            *claims(report, False), "Event links"]
    for row in report["timeline"]:
        detail = links(row, False)
        rows.append(f"#{row['event']} | {row['point']} | {label(row)}" + (" | " + detail if detail else ""))
    return "\n".join(rows)


def timeline(report):
    """Fixed labels and integer links only. The view never embeds the input document."""
    rows = report["timeline"]
    action = report["operation"]
    first = report["finding"]
    body = [
        '<!doctype html><html lang="en"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        'style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">',
        '<title>Session evidence · OpenAI API Tester</title>',
        f'<style>{STYLES}</style><main id="summary"><header><div class="tag">OpenAI API Tester · {action}</div>',
        f'<h1>Session evidence · {report["outcome"]}</h1>',
        f'<p>{len(rows)} events · {report["coverage"]} coverage · {report["profile"]} · '
        f'{report["ruleset"]} · analyzer {escape(report["analyzer"])}</p>',
        '<nav><a href="#operations">Operations</a><a href="#events">Timeline</a></nav></header>',
    ]
    notices = list(highlights(report, True))
    if notices:
        body.append('<section class="panel issue"><strong>Evidence to review</strong>')
        body.extend(f"<p>{notice}</p>" for notice in notices)
        body.append("</section>")
    body.extend(['<h2 id="operations">Operations and continuations</h2>',
                 '<p>Numbers link to recorded evidence. Missing receipts leave executions and effects unknown.</p>'])
    body.extend(f'<div class="panel">{line}</div>' for line in claims(report, True))
    body.extend(['<h2 id="events">Timeline</h2>', '<ol>'])
    for row in rows:
        number = row["event"]
        style = "issue" if first and first["event"] == number else row["kind"]
        body.append(f'<li tabindex="-1" id="event-{number}" class="{style}">'
                    f'<span class="num">#{number}</span><span><strong>{escape(label(row))}</strong>'
                    f'<small>{escape(row["point"])}</small></span><span>{links(row, True)}</span></li>')
    body.append('</ol><nav><a href="#summary">Back to summary</a></nav></main></html>')
    result = ("\n".join(body) + "\n").encode()
    if len(result) > 4 * 1024 * 1024:
        raise InputError("Timeline exceeds the output limit.")
    return result
