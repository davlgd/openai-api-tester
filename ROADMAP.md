# OpenAI API Tester roadmap

A developer sees two tool calls in a stream. The client returns only one. Where did the other call go, and how can a maintainer prove the fix works?

Our goal is to take a failure like this from a private recording to a small, shareable example and a regression test. A developer, a script or an agent should be able to follow the same evidence offline, without an account or a model.

[Current web tester](README.md) · [Worked example](docs/diagnostic-cases.md) · [Milestones](https://github.com/davlgd/openai-api-tester/milestones) · [Reporting a problem](CONTRIBUTING.md)

## Milestones

[Offline inspection](docs/offline.md) · [Local timeline](docs/sharing.md) · [Comparison](docs/compare.md) · [Regression tests](docs/verify.md) · [Live checks](docs/live.md) · [Sessions](docs/sessions.md) · [Qualification](docs/qualification.md)

The [candidate formats](docs/formats.md) are ready to try with 0.9.1. Independent trials remain open. Each demonstration below describes the evidence needed to judge a milestone.

| Target | What to try |
| --- | --- |
| [0.2.x](#02x--web-reliability) | Get a clear answer when a request fails or never ends. |
| [0.3.0](#030--offline-diagnosis) | Find the first conflict in a recorded stream. |
| [0.4.0](#040--shareable-cases) | Send a maintainer a small synthetic example. |
| [0.5.0](#050--comparison) | Locate the first meaningful difference between two exchanges. |
| [0.6.0](#060--regression-tests) | Check fresh output from a fix in continuous integration (CI). |
| [0.7.0](#070--live-checks) | Run selected checks against an endpoint within a budget. |
| [0.8.0](#080--agent-sessions) | Follow tool calls through retries and across turns. |
| [0.9.0](#090--independent-validation) | Contribute a case and use it in another test suite. |

## From a request to a reproducible case

### 0.2.x · Web reliability

Keep the no-argument launcher, the seven web operations, TLS options, host and origin checks, and escaped output. Handle empty bodies, JSON, HTTP errors and event streams separately. Limit how much data the tester reads and how long it waits. Explain which form data the browser saves and offer a way to clear it.

**Demonstration.** A simulated service keeps sending heartbeats. The tester closes the stream, explains the limitation and stays usable. Planted secrets stay out of logs. Both package formats pass a clean installation test.

### 0.3.0 · Offline diagnosis

Start with Responses over Server-Sent Events (SSE). Read a file or standard input. Show the first conflicting event and the earlier evidence. Ship a capture guide, a sample, `inspect`, `rules` and a first synthetic `replay` case. Version the JSON report and document exit codes.

Make saving request bodies opt-in per destination and operation. Never assign an old, unscoped draft to the current destination automatically.

**Demonstration.** With networking disabled, identify the two items claiming slot zero, accept two legitimate parallel calls and distinguish a short recording from an explicit incomplete response. Replay the exported example.

### 0.4.0 · Shareable cases

Show a local request as a timeline of events and argument fragments. Keep raw file import out of the default server. Build a Markdown report and a smaller synthetic case from approved fields. Offer only a structural summary if the smaller example loses the evidence.

**Demonstration.** A second person receives only the case and reproduces the same finding offline. This [independent trial is pending](docs/handoff.md). Compare the evidence in both interfaces and run the [converter example](docs/verify.md).

## From a difference to a verified fix

### 0.5.0 · Comparison

Compare direct and relayed exchanges or different client versions. Match references before ignoring generated identifiers. Keep Responses and Chat Completions rules in separate profiles. Explain when the two recordings cover different parts of a request.

**Demonstration.** A consistent rename disappears. A fragment attached to the wrong item remains visible. Identical bytes can lead to different recorded client outcomes.

### 0.6.0 · Regression tests

Let a maintainer supply independent expectations and fresh output from their own test harness. Keep [replaying a failure and checking a fix](docs/diagnostic-cases.md#two-questions-for-a-maintainer) separate.

**Demonstration.** The same offline job rejects a collision, a lost call and swapped arguments. It passes the corrected converter. A cut recording cannot pass. The original failure still replays.

### 0.7.0 · Live checks

Preview the target, scenarios, request count and time limits before any connection. Include discovery, retries and redirects in the budget. Use simulated tool results. Explain which limits the client can enforce.

**Demonstration.** A mock endpoint receives only approved requests. Cancellation and deadlines stop the run, even during a stream. The result can be inspected offline.

## From one turn to independent use

### 0.8.0 · Agent sessions

Connect requests, tool results, retries and resumptions across turns. Distinguish repeated delivery, repeated execution and an external effect. Preserve uncertainty when records are missing.

**Demonstration.** A session test distinguishes legitimate parallel calls, a repeated delivery and two independently recorded executions. A corrected sequence passes the same test.

### 0.9.0 · Independent validation

The [qualification set](docs/qualification.md) covers 15 synthetic failure patterns. No external incident was verified for inclusion. Review the [candidate schemas, migration and example harnesses](docs/formats.md) before contributing a case.

**Demonstration.** An outside contributor adds a synthetic case and a separate maintainer verifies a fix in their own harness. [Both independent trials are pending](docs/formats.md#independent-trials).

## How we decide what comes next

- If people struggle to obtain a recording, simplify the steps from local capture to a reviewed export.
- If maintainers can replay a failure but struggle to check a fix, improve the harness examples before adding profiles.
- Add a rule only with a failing case, a valid control and an explanation of what the evidence can establish. Keep the web interface, command line and CI on the same analysis engine.

Use [synthetic examples](CONTRIBUTING.md#report-a-problem) in public discussions. Keep raw recordings private.
