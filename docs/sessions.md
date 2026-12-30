# Follow a tool result across attempts

A tool result can disappear between two requests even when each response is valid on its own. Use a session to record what crossed each boundary. A separate test definition says which operations and results must survive.

[Run the example](#run-the-example) · [Read the evidence](#read-the-evidence) · [Record a session](#record-a-session) · [Set expectations](#set-expectations)

## Run the example

Start at the repository root with the tester installed. All three commands run offline. The timeline is a local HTML file with internal links, no scripts and no external assets. Choose a new filename each time.

```sh
openai-api-tester session examples/session/fixed.json
openai-api-tester verify-session examples/session/lost.json \
  --expect examples/session/expected.json --timeline lost.html
openai-api-tester verify-session examples/session/fixed.json \
  --expect examples/session/expected.json --json
```

| Input | Expected result | Evidence |
| --- | --- | --- |
| [Lost result](../examples/session/lost.json) | `fail`, exit 1 | At event 13 the second turn carries only the first result. Follow the earlier link to event 12. |
| [Corrected session](../examples/session/fixed.json) | `pass`, exit 0 | Event 13 links to both results, 11 and 12. The fallback completes at 17. |
| Corrected session with one input changed to an unknown result ID | `inconclusive`, exit 3 | The reference exists but its target cannot be found. |

The `session` command checks the recorded relationships. It cannot know which result the caller intended to carry. Use `verify-session` and the [independent expectations](../examples/session/expected.json) to check that requirement. Both accept `-` for the session on standard input and `--json` for a machine report.

## Read the evidence

In `lost.html`, select **#13** and follow the input back to **#11**. Then inspect **#12**. The second result exists in the source turn but is absent from the next request. The report identifies the first observed divergence. An extra attempt becomes visible at its start. A missing final attempt can only be established at the end of a complete recording. It cannot assign fault to a particular component.

| Events | What the example establishes |
| --- | --- |
| 2–5 | The initial attempt is interrupted. The retry explicitly refers to that attempt. |
| 3, 6 | The same logical operation is delivered twice. The retry may start again at index zero. |
| 6, 7 | Two parallel operations have identical function names and arguments. Distinct operation IDs keep them separate. |
| 9, 10 | One execution receipt is observed for each operation. Copying a receipt preserves its execution ID. |
| 14–17 | The next turn fails on its initial attempt and completes on fallback. |

A delivery, an execution and an external effect are three separate observations. Within one logical operation, repeated execution requires two distinct execution IDs. Counting repeated effects also requires separate effect IDs linked through receipts. A missing receipt leaves the real execution count unknown. A false `repeated_execution` flag means the evidence did not establish a repeat. These are claims about the supplied records. The tester never runs a function, validates a receipt with a service or checks the outside world.

## Record a session

Use the [session schema](schemas/session-v1.json), profile `agent-session/1` and rules `session/1`. Set `coverage` to `complete` only if all relevant turns, deliveries, attempt boundaries and transferred links were observed. Otherwise use `partial`. A partial session can still demonstrate an observed repetition.

Each row needs a unique `id`, a `kind` and a `point`. Use `client-input`, `server-output`, `gateway-input`, `gateway-output` or `unknown`. Row order is observation order. Links use explicit identities and point backwards. Event numbers in the report start at one.

| Kind | How to link it |
| --- | --- |
| `turn` | Use `root` for a new conversation, `history` for explicit inputs or `stored` for a continuation by response ID. Name the immediate parent and include observed result IDs from the full chain of earlier turns. |
| `attempt` | Name the turn. Use `initial`, `retry`, `resume` or `fallback`. Only the initial attempt has no predecessor. Record the response ID if observed. |
| `delivery` | Record an attempt, index, call ID and logical operation ID. Use `null` for an unknown operation. Function and argument strings never establish a match. |
| `receipt` | Link an execution ID to a call ID within one attempt. Reuse an ID only for a copy of the same execution. |
| `result` | Name the attempt and call ID. The next turn refers to this row by its event ID. |
| `effect` | Link a separately observed effect ID to a recorded execution ID. |
| `end` | Close an attempt with `completed`, `interrupted` or `failed`. |

A stored continuation needs a previous response ID. A response can appear on several attempts if each later match explicitly resumes the one before it. The timeline groups earlier matches as `copies`. Reusing the ID in a retry or on two branches leaves the continuation ambiguous. Even a later reuse can prevent comparison. The timeline keeps its original backward links.

Keep `inputs` null when the history is hidden. Supply a list only when independently observed. An empty list means no results were carried. For a stored turn and an explicit history with the same parent, the report compares the ordered result references. It requires complete coverage, both lists, resolved references with known operations and no gaps on either turn. Otherwise the comparison stays `unknown`. A match says nothing about hidden messages or other state.

Invalid forward links, cycles, duplicate event IDs and references to the wrong record kind are input errors. A missing target or a choice between competing deliveries leaves a gap that the timeline shows alongside the candidates. Repeated copies with the same call, attempt, index and known operation may refer to a single execution. A later conflicting delivery can make an earlier receipt ambiguous. Its original link stays visible, but that receipt no longer establishes an execution for either operation.

## Set expectations

Keep the [test definition](schemas/session-expect-v1.json) under your control, separate from the session produced by the system under test.

- List attempts in order. Require a turn, route, final status and the set of logical operations for each attempt. A retry or fallback must follow the preceding attempt of its turn. A resume can name an older attempt in that turn, for example to continue an interrupted response after a failed fallback.
- Specify at most one transfer per destination, from its immediate parent. The parent must list each transferred operation in an attempt before the destination starts. A later retry cannot supply an earlier input. Order within the expected set is immaterial. Two results for one operation cannot stand in for two different operations.
- Set `max_executions` to 1. This version checks for an established repeat. It does not require receipts for every operation.

For example, the first turn produces A and B. The second receives both and produces C. If the third turn resends A, B and C, require only C in the transfer from the second turn. The timeline still shows all three inputs. Results from older ancestors cannot satisfy this transfer. An unresolved reference might come from an older turn or the parent. A complete list with only one link cannot carry two required results, even if its identity is unknown.

`verify-session` checks the ordered attempts only with complete coverage. A missing attempt may be visible only through a stored response ID, a missing parent or an unresolved result. A reference to the past cannot account for a missing later fallback.

An attempt still records a turn ID and a route when the turn record is missing. The link stays unresolved. If no allowed position matches those fields, the attempt establishes a conflict. For example, an initial attempt for a third turn cannot replace the expected fallback for the second turn.

With complete coverage, a retry or fallback must refer to the preceding attempt of its turn. For example, after two recorded attempts for the same turn, a third attempt that falls back to the first skips the second. That link proves a conflict even when the turn record is missing.

A receipt or result can refer to an unrecorded delivery. Each distinct call ID within the attempt could account for one missing operation. A receipt and a result naming the same unseen call cannot explain two missing operations.

Repeated routes with several possible positions stay unresolved unless an observed event contradicts every possible placement. If the remaining placements fail for different reasons, `no_compatible_attempt` records the conflict without attributing it to a particular status or operation. An independently established conflict takes precedence over a gap. A passing result covers the declared checks and observed links only.

The [report schema](schemas/session-report-v1.json) describes the same numbered links as the timeline. `finding` records the first conflict, `gaps` lists incomplete evidence and `operations` groups deliveries, distinct receipts and distinct effects.

| Exit | How to interpret it |
| --- | --- |
| 0, 1 or 3 | The check passed, found a conflict or remained inconclusive, respectively. |
| 2 | Invalid input, including a missing or extra field in a known event or an invalid coverage value. |
| 4 | Unsupported schema, profile, rule set, event kind, observation point, mode, route, status or execution limit. |

See the [offline guide](offline.md) for shared input limits and output conventions.

### Limits and privacy

Each file is subject to the 4 MiB JSON input limit. A session has at most 512 events, 4,096 candidate links (including missing targets) and 4,096 history comparisons. A reference list holds at most 64 entries. Each definition supports up to 64 attempts and 64 transfers. A definition is rejected if its minimum required turns, attempts, endings, deliveries, results or links already exceed the session limits. Identifiers are at most 128 characters and argument strings at most 8,192. The HTML view is capped at 4 MiB.

Keep real sessions private. Prefer short synthetic labels to production identifiers, and replace arguments with inert strings. The views omit identifiers, function names and arguments, but ordering, counts and observation points can still be sensitive. Review the generated files before sharing.
