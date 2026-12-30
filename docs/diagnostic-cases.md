# From a broken stream to a regression test

This design example follows one synthetic failure through the [planned milestones](../ROADMAP.md). [Try `inspect` and `replay` offline](offline.md). [Run the regression test](verify.md) against fresh output.

## Find the first conflict

A test asks a converter to stream two calls to the same tool. Events 1 and 2 start a response. These are the next two observations, in arrival order.

| Event | Item | Output index |
| --- | --- | --- |
| 3 | A | 0 |
| 4 | B | 0 |

For this test, each item in a single response must have its own output index. At event 3 the stream is still consistent. **Event 4 is the first conflict.** The report should point to both events. Later reconstruction errors may all follow from this one mistake.

This shows what arrived at the recording point. Locating the component that introduced the conflict requires another observation. Establishing what a client did requires a recorded result for that client version and method.

### Check the boundaries

- **Two responses.** Index zero can be used again in a new response. Keep attempts and resumptions separate. Report uncertain boundaries explicitly.
- **Two parallel calls.** Distinct items can have the same tool name and arguments. Identical values alone do not prove a duplicate.
- **An incomplete response.** A dispatched `response.incomplete` event records an explicit outcome. A recording that stops early leaves the outcome unknown.
- **An unfinished event.** Keep the byte position of a final event missing its blank line. Distinguish those bytes from a dispatched terminal event.

A recording can contain a proven conflict and still end too early to answer other questions. Preserve both facts.

## Two questions for a maintainer

### Does the original failure still reproduce?

**Replay** reads a synthetic case offline. Success means the analyzer recovered the expected rule and the relationship between the conflicting items. If the example was shortened, its event numbers may have changed.

### Does the fix work?

**Verify** reads fresh output from a test harness. The harness selects the trusted expectations independently of that output. An archived failure can supply an example, but the maintainer decides which assertions to adopt.

For the regression test, give the two calls different arguments. The fixture pairs A with `{"n":1}` and B with `{"n":2}`. Swapping the arguments would be invisible in the control where both calls have the same value.

Check each call’s identity, index, fragments, assembled arguments and final output. Require a completed response. Fragments from different calls may interleave as long as each call stays intact.

| Fresh observation | Expected verdict |
| --- | --- |
| Both calls claim index zero. | **Fail** · The conflict remains. |
| A complete recording ends in a completed response with only A. | **Fail** · B was lost. |
| Both indexes are distinct, but A and B have exchanged arguments. | **Fail** · The mapping changed. |
| The recording stops after A. No terminal event was captured. | **Inconclusive** · B may still follow. |
| The evidence cannot link the calls to the inputs. | **Inconclusive** · The mapping is unknown. |
| A required rule or format version is unsupported. | **Unsupported** · The test cannot run as specified. |
| Both calls match, completion is observed and every required check passes. | **Pass** · This case is satisfied. |

Validate the test definition first. For a supported test, any proven contradiction fails it. With no contradiction, missing evidence or an unevaluated requirement blocks a pass. Invalid input and execution errors must also stop the job with a clear error. Only a pass can validate the fix in CI.

## What travels with a case

The first offline release needs enough information to interpret a result later.

- **Context.** Record the schema, analyzer, profile and rule set versions. Identify the observation point and whether the start and end are known. Allow an unknown value.
- **Evidence.** Keep byte offsets and event positions for the input being inspected. Record the rule, expected relationship, observed relationship, confidence and next check. Separate transport facts, protocol rules, client behavior and model choices.
- **Data only.** A case may contain synthetic inputs and declarative checks. It cannot run commands, execute tools, load extensions, fetch references or choose a network target. Enforce size, time and memory limits before trusting its contents.

## What can be shared

Keep the recording private. Generate new values from a small set of approved types and fields. Replace identifiers consistently. Reanalyze the example and compare the rule and evidence relationship with the original. Withhold the case if either changes.

A structural summary can still explain the finding. Review it for sensitive details before sharing. Leave out original headers, URLs, paths, prompts, tool data and error text. Test reports and logs with planted secrets, control characters and markup that could turn into links.

[How to report a problem](../CONTRIBUTING.md#report-a-problem) · [Back to the roadmap](../ROADMAP.md)
