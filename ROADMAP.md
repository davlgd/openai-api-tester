# OpenAI API Tester roadmap

A developer sees two tool calls in a stream. The client returns only one. Where did the other call go, and how can a maintainer prove the fix works?

Our goal is to take a failure like this from a private recording to a small, shareable example and a regression test. A developer, a script or an agent should be able to follow the same evidence offline, without an account or a model.

[Current web tester](README.md) · [Worked example](docs/diagnostic-cases.md) · [Milestones](https://github.com/davlgd/openai-api-tester/milestones) · [Reporting a problem](CONTRIBUTING.md)

## Milestones

Released through 0.8.0. See the [offline guide](docs/offline.md), [local timeline](docs/sharing.md), [comparison](docs/compare.md), [regression test](docs/verify.md), [live checks](docs/live.md) and [sessions](docs/sessions.md). Later targets describe the proposed sequence. Each milestone has a demonstration that can change what we prioritize next.

| Target | What you will be able to do |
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

**Demonstration.** A second person receives only the case and reproduces the same finding offline. This [independent trial is pending](docs/handoff.md). Both interfaces agree. Try the case against a small converter before expanding protocol coverage.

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

Publish candidate schemas, migration examples, platform results and a synthetic case collection. Aim for 15 well-documented incidents. Count distinct failure patterns separately. Report detections, false alarms, inconclusive results and resource use with the tested sample sizes.

**Demonstration.** An outside contributor adds a case using the guide. An independent maintainer verifies a fix. Record any help needed and mark unperformed trials as pending.

## How we decide what comes next

- If people struggle to obtain a recording, prioritize local capture.
- If maintainers can replay an example but cannot check a fix, bring verification forward. It can ship independently of extra profiles.
- Add a rule only with a failing case, a valid control and an explanation of what the evidence can establish. Keep the web interface, command line and CI on the same analysis engine.

Use [synthetic examples](CONTRIBUTING.md#report-a-problem) in public discussions. Keep raw recordings private.
