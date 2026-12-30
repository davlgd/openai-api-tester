# Find the first conflict in a recording

Two calls arrive with the same tool name and arguments. Is one a duplicate? The values alone cannot tell you. Start with the positions and identities of the two calls.

[Install the tester](../README.md#installation) · [Read the evidence](#read-the-evidence) · [Record a local response](#record-a-local-response) · [Formats](#formats-and-limits)

## Try three recordings

Run these commands in a new private directory after installation. No model, account, server or network connection is needed. The samples contain invented values.

```sh
openai-api-tester sample collision > collision.sse
openai-api-tester inspect collision.sse --at client-input
```

The second command exits with **1** because it found a conflict. The first lines identify both events. Byte positions are omitted here for readability.

```text
inspect | fail | 13 events
responses-sse/1 | responses/1
index.collision at event 4 …
Earlier evidence at event 3 …
```

| Recording | What to look for | Exit |
| --- | --- | --- |
| `collision` | A and B both claim output index zero. | 1 |
| `control` | Two parallel calls have equal values and separate indexes. | 0 |
| `cut` | The recording ends before the terminal event. | 3 |

```sh
openai-api-tester sample control | openai-api-tester inspect -
openai-api-tester sample cut | openai-api-tester inspect -
openai-api-tester rules index.collision
```

## Read the evidence

Read the same bytes from a file or from standard input. Both commands produce the same JSON and return 1 for this sample.

```sh
openai-api-tester inspect collision.sse --at client-input --json
openai-api-tester inspect - --at client-input --json < collision.sse
```

- **Event 3** establishes the owner of the slot. **Event 4** introduces a different item. `previous` and `at` carry the event numbers and byte ranges. Event numbers start at one. Byte offsets start at zero and exclude the end offset.
- **Other conflicts** count the remaining contradictions. A late item type may reveal an earlier conflict. The report keeps the earliest event where values disagree and counts other conflicts even if they occur at the same event. They do not establish independent causes.
- **Capture** records observed boundaries. A dispatched `response.incomplete` records a known ending. A missing terminal leaves the ending unknown. A final event without a blank line remains in `tail` with its byte range and has no event number.
- **Gaps** list evidence limits. `unevaluated` names checks that still lack evidence. A proven conflict still fails if the stream ends early.

`responses-sse/1` checks item indexes and references, item boundaries, argument fragments and completed output. If the opening omits the item type, the reader retains earlier channel events. A matching close or final output item can establish the type and prove a channel conflict. For a function call, the reader can then compare explicit call IDs, names and argument declarations from the same item. The missing opening type still prevents a pass.

A message opening may omit `content` or supply `null`. If it includes parts, their kinds must remain consistent. Item and response completion each require a `content` array. An empty array can pass when no part was observed. A missing array at completion, a delta without a `content_index` or inconsistent part kinds can leave the inspection inconclusive (exit 3).

An unknown item type has no established channel restrictions. Its use of an argument event alone cannot establish a conflict. For a known function call, a gap before item completion can prevent a fragment comparison. A gap after completion cannot hide an earlier mismatch, even if the final output is the first place that identifies the call.

### When a response boundary is uncertain

Each new response has its own output indexes. Restarting during an open response leaves a gap. When sequence numbers are present, a gap suspends fragment reconstruction for the rest of that response.

| Sequence observed | What remains identifiable |
| --- | --- |
| A number decreases, or repeats with an unknown item | The boundary stays unknown until the next response starts. |
| A number jumps forward or numbering begins midstream | A missing boundary could explain an unfamiliar item reusing an earlier slot. Check the response ID before treating it as a collision. |
| A number is missing or invalid after numbering began | The boundary is uncertain for that event. A subsequent consecutive number resolves this doubt. A genuine forward jump still requires a confirmed ID. |
| A progress or terminal event repeats a number with the current response ID | The response stays identifiable. |

Direct contradictions between observed completions still count. The rules compare argument strings exactly. They do not interpret a tool's input, run a tool, validate every event field or predict what a client returned.

## Export and replay a case

```sh
openai-api-tester inspect collision.sse --at client-input --case-out example.json
openai-api-tester replay example.json --json
```

Inspection still exits with 1. Replay exits with **0** when the expected collision reappears. This proves that the case reproduces the problem. [Checking a fix](diagnostic-cases.md#two-questions-for-a-maintainer) requires fresh output.

The case contains four generated events. Names, calls and indexes are invented. The exporter keeps the two item types in order and checks the relationship again. Only collisions involving messages, reasoning items or function calls can use this template. For two function calls the template requires equal function names and different call IDs. Unsupported exports and existing output paths produce errors without replacing a file.

## Record a local response

Use a simulator you control. At its output, write the response body bytes before they leave the simulator. The following example also works with the bundled sample. For a local simulator, adapt the bounded read to its response body and set a read deadline on the connection.

```sh
openai-api-tester sample control > simulated.sse
python - <<'PY'
from pathlib import Path
with Path("simulated.sse").open("rb") as source, Path("recording.sse").open("xb") as target:
    remaining = 4 * 1024 * 1024
    while remaining and (chunk := source.read(min(65536, remaining))):
        target.write(chunk)
        remaining -= len(chunk)
    if not remaining:
        print("Recording limit reached. The stream may continue.")
PY
openai-api-tester inspect recording.sse --at server-output
```

Record the **decoded HTTP body** as UTF-8 bytes. Exclude HTTP headers, request data, chunk framing and client-side reserialization. Preserve blank lines and line endings. Stop at the recording limit. Keep the directory private and remove raw recordings after the investigation.

Only the start of the entire stream can carry a UTF-8 byte order mark. A mark immediately before a later `data:` field changes its field name. Such a line cannot dispatch a terminal or end marker by itself.

Choose `server-output`, `gateway-input`, `gateway-output` or `client-input` to match where you observed the bytes. Omit `--at` if unknown. One point tells you what arrived there. To attribute a change you need evidence on both sides of that change.

## Formats and limits

| Command | Machine format | Success means |
| --- | --- | --- |
| `inspect` | [Report](schemas/report-v1.json) | Supported checks passed on the observed stream. |
| `rules` | [Rule catalog](schemas/rules-v1.json) | The requested checks are known. |
| `inspect --case-out` | [Case](schemas/case-v1.json) on disk | The file was created. The exit code still describes the recording. |
| `report` | [Share preview](schemas/share-v1.json) | The exit describes the source stream. Only a verified reduction includes a case. |
| `replay` | [Report](schemas/report-v1.json) | The expected evidence relationship reproduced. |
| `compare` | [Comparison](schemas/comparison-v1.json) | The checked fields agree. Each stream keeps its own verdict. |
| `verify` | [Verification](schemas/verification-v1.json) | The fresh recording satisfied all independently selected checks. |
| `inspect-run` | [Run result](schemas/live-v1.json) | The recorded probes completed and supplied their expected evidence. No request is repeated. |
| `report-run` | [Share preview](schemas/share-v1.json) | The selected attempt met its expected outcome. Other attempts keep their own results. |
| `session` | [Session report](schemas/session-report-v1.json) | The recorded links support the structural checks. |
| `verify-session` | [Session report](schemas/session-report-v1.json) | The attempt sequence and result transfers meet the trusted expectations. |

Use [client observations](schemas/client-v1.json) to [compare client outcomes](compare.md#compare-client-outcomes). For a [regression test](verify.md), supply a separate [test definition](schemas/expect-v1.json).

Use a [private run](schemas/run-v1.json) with `inspect-run` and `report-run`. [How to preview and record a live check](live.md) explains the separate network limits.

For [multiple turns](sessions.md), supply a [session](schemas/session-v1.json) and select the [expectations](schemas/session-expect-v1.json) independently.

Use `--json` to get one object on standard output, including [errors](schemas/error-v1.json). Human-readable errors go to standard error. Use `--help` separately. `sample` emits raw SSE bytes.

| Exit | Meaning |
| --- | --- |
| 0 | Pass |
| 1 | Finding or mismatch |
| 2 | Invalid input, exceeded limit or execution error |
| 3 | Inconclusive evidence |
| 4 | Unsupported profile, version, rule or export |
| 130 | Interrupted by the user or a recorded cancellation |

For `inspect-run` the exit describes the recorded run. For `report-run` it describes the selected attempt. A readable file can yield **2** for a recorded HTTP 404, **4** for a 501 or **130** when a run was cancelled. A conflict observed before cancellation remains visible. Check the schema to distinguish an inspection or preview from a command error.

A report identifies the analyzer, profile and rule set. Its schema describes the data shape. The reader also checks reference relationships, exact generated values, numeric types and required assertions. It never follows document links, opens referenced paths or loads code. Supply a local regular file or `-`, and keep inputs off network-mounted storage.

**Bounds per input** are 4 MiB, 256 KiB per SSE event, 10,000 dispatched events, 120,000 JSON nodes and 48 nesting levels. Reading, framing and analysis each have a 10-second budget. Parsing rejects duplicate keys, non-finite numbers, malformed dispatched events and inconsistent event types. A non-default event name without a matching JSON type leaves an evidence gap. For Chat use the default event or `event: message`. A `[DONE]` marker alone does not establish completion. For the marker alone, Responses also recognizes `event: done`. Other non-default names on a marker leave a gap. A structurally valid but unknown event leaves the result inconclusive unless a conflict is already established.

[Compare two exchanges](compare.md) · [Preview a report](sharing.md) · [Back to the web tester](../README.md#using-the-web-tester) · [Report a problem](../CONTRIBUTING.md#report-a-problem)
