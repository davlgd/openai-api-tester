# How well does the tester distinguish a conflict from a gap?

**Evidence set `evidence-15-c`** contains 15 synthetic failure patterns. Each has a valid control and a variant with insufficient evidence. No external incident was verified for inclusion. These results measure the specified examples only.

[Cases](#what-is-in-the-set) · [Results](#read-the-results) · [Reproduce](#repeat-the-measurement) · [Resource limits](#time-memory-and-limits) · [Platforms](#platform-coverage)

## What is in the set?

The [manifest](../examples/qualification/manifest.json) pins inputs, observation points, versions, expected outcomes, evidence locations and limitations. The [runner](../tests/qualification.py) checks a fixed digest before scoring. The expected reasons and event numbers come from the case definitions. The runner never infers an expectation from its measurements. For the swapped values, the second fragment of the first call contradicts the required string at event 6. The later completion only confirms that observation.

| Scope | Distinct patterns | Valid control | Evidence source |
| --- | ---: | --- | --- |
| Responses inspection | 5 | [Parallel calls](../examples/qualification/parallel.json) | Gateway output |
| Chat inspection | 3 | [Final usage](../examples/qualification/chat-usage.json) | Client input |
| Converter verification | 3 | [Two indexed calls](../examples/qualification/two-calls.json) | Gateway output and [trusted definition](../examples/qualification/calls-expected.json) |
| Client comparison | 1 | [Matching observations](../examples/qualification/equal-observations.json) | Two separate consumer results for identical bytes |
| Session verification | 3 | [Retry and fallback](../examples/qualification/retry.json) | Per-event observations and [required transfers](../examples/qualification/session-expected.json) |

These are **15 failure inputs, five distinct control inputs and 15 uncertain inputs**. A control is reused within each group. We count 45 required evaluations, including 15 control checks. Reusing the same control does not create another independent example. There are no additional variants counted as separate incidents.

### Evidence to look for

Each row links the failing input and its uncertainty control. The expected failure is the reason at the indicated event or a separately observed change in a client count.

| Failure | Expected evidence | Why the related case is uncertain |
| --- | --- | --- |
| [Occupied output slot](../examples/qualification/occupied-slot-failure.json) | `index.collision` at 4 | [Possible new response](../examples/qualification/occupied-slot-uncertain.json) |
| [Crossed fragment](../examples/qualification/crossed-fragment-failure.json) | `item.reference` at 5 | [Missing item ID](../examples/qualification/crossed-fragment-uncertain.json) |
| [Duplicate item closure](../examples/qualification/duplicate-close-failure.json) | `item.lifecycle` at 11 | [Closure missing](../examples/qualification/duplicate-close-uncertain.json) |
| [Argument mismatch](../examples/qualification/fragment-value-failure.json) | `arguments.value` at 9 | [Missing fragment](../examples/qualification/fragment-value-uncertain.json) |
| [Reordered output](../examples/qualification/reordered-final-failure.json) | `output.final` at 13 | [Unobserved final list](../examples/qualification/reordered-final-uncertain.json) |
| [Changed tool ID](../examples/qualification/call-reassigned-failure.json) | `chat.reference` at 2 | [Unknown call identity](../examples/qualification/call-reassigned-uncertain.json) |
| [Late delta](../examples/qualification/late-delta-failure.json) | `chat.finish` at 4 | [Missing finish](../examples/qualification/late-delta-uncertain.json) |
| [Extra closing chunk](../examples/qualification/trailing-chunk-failure.json) | `chat.boundary` at 5 | [No end marker](../examples/qualification/trailing-chunk-uncertain.json) |
| [Lost call](../examples/qualification/missing-call-failure.json) | `wrong_call_count` at 7 | [Capture stops before the end](../examples/qualification/missing-call-uncertain.json) |
| [Swapped arguments](../examples/qualification/swapped-values-failure.json) | `wrong_fragments` at 6 | [Incomplete argument evidence](../examples/qualification/swapped-values-uncertain.json) |
| [Shared call ID](../examples/qualification/shared-id-failure.json) | `shared_call_id` at 3 | [Missing call identity](../examples/qualification/shared-id-uncertain.json) |
| [Client lost a call](../examples/qualification/client-loss-failure.json) | Changed `calls` count on identical bytes | [Only one record](../examples/qualification/client-loss-uncertain.json) |
| [Lost tool result](../examples/qualification/lost-result-failure.json) | `result_links` at 13 | [Unresolved input](../examples/qualification/lost-result-uncertain.json) |
| [Repeated execution](../examples/qualification/repeated-execution-failure.json) | `repeated_execution` at 18 | [No matching delivery](../examples/qualification/repeated-execution-uncertain.json) |
| [Failed recovery](../examples/qualification/failed-fallback-failure.json) | `unexpected_completion` at 17 | [Missing fallback ending](../examples/qualification/failed-fallback-uncertain.json) |

Cases use invented identifiers, messages and values. Raw recordings, private reports and variants that merely rename an identifier are excluded. We have no representative sample of deployed systems. This collection cannot estimate incident prevalence or the accuracy of unsupported profiles.

## Read the results

The expected outcome is fixed before scoring. A failure detected for the wrong reason or at the wrong event blocks qualification. In this collection, each stream or session finding links back to a strictly earlier event. Passing controls must have complete evidence, including known stream boundaries and no skipped rules.

- Each verification needs all four checks, the correct reason for each passing check, a consistent overall outcome and matching versions in its nested inspection.
- The client comparison uses two identical streams. Every supplied observation must match the input digest, version, method and recorded counts. Only the expected client field may differ. A reported stream difference blocks qualification.

Stream reports must preserve the frame count and observation point supplied by the case. Each session carries a point per event. The test suite also validates the 45 reports against their schemas. The all-inconclusive baseline demonstrates why a low false-alarm count alone is insufficient.

| Metric | Analyzer 0.9.1 | Always inconclusive |
| --- | ---: | ---: |
| Expected failures detected | 15 / 15 | 0 / 15 |
| Failures missed, including abstentions | 0 / 15 | 15 / 15 |
| Valid control checks passed | 15 / 15 | 0 / 15 |
| False alarms on valid controls | 0 / 15 | 0 / 15 |
| Inconclusive on failures | 0 / 15 | 15 / 15 |
| Inconclusive on controls | 0 / 15 | 15 / 15 |
| Inconclusive on uncertain cases | 15 / 15 | 15 / 15 |
| Required evaluations skipped | 0 / 45 | 0 / 45 |
| Wrong outcomes or evidence | 0 / 45 | 30 / 45 |
| Accepted by the gate | Yes | No |

The gate checks planted private values in stream, comparison and verification reports, a reopened live observation, both sharing paths, session views and captured logs. It counts each pattern once per class. Duplicating one pattern cannot replace another. **Any** leakage, changed fixture bytes, skipped case, wrong verdict, wrong evidence or failed limit check blocks acceptance. This check covers the planted values and exercised paths only.

## Repeat the measurement

Install the tester in a clean virtual environment and use the matching source distribution or checkout. The runner requires the analyzer version named in the frozen manifest. Run these commands separately at the source root. They need no credentials, model or endpoint.

```sh
python tests/qualification.py --repeat 7
python tests/qualification.py --baseline
```

The first command must exit **0** with `qualified` true. The second must exit **1** with `baseline` true, `qualified` false, 30 entries in `mismatches` and zero skips in all three classes. The baseline intentionally answers every classification with `inconclusive`. It must still account for every fixture.

Use `--repeat` for timed measurements only. The default is five runs per case and the accepted range is 1–20. The baseline uses zero timed repetitions. Combining `--baseline` and `--repeat` exits **2** before loading the collection.

Require both the exit code and the JSON result.

| Exit | Result | What to check |
| ---: | --- | --- |
| 0 | A scored run passed. | Require `qualified` true on the intended set and analyzer. |
| 1 | A scored run failed. | Inspect the mismatches, skips, privacy and limits. Only the deliberate baseline should fail in the way described above. |
| 2 | No result was produced. | Read standard error. Check the invocation, installation, analyzer version and fixture integrity. A run aborted during analysis can also indicate a regression, such as a changed limit, a rejected input or inconsistent measurements. |

A missing result cannot count as a scored run, even if some cases were evaluated. Unexpected exceptions report only the stage and exception type to keep input data out of diagnostics.

For an isolated package check use `--installed` with the first command from an environment containing the built artifact.

To try an edited case, [convert a separate copy to SSE](formats.md#try-a-frames-fixture) and inspect it outside the frozen collection.

The profile and rule set pairs are `responses-sse/1` with `responses/1`, `chat-sse/1` with `chat/1` and `agent-session/1` with `session/1`. The [candidate formats](formats.md) describe their scope. The event data files use one JSON object per frame. The runner encodes compact ASCII JSON after `data: ` and appends two line feeds. A string end marker is emitted literally. The session inputs are ordinary JSON documents.

**Set integrity.** The 0.9.1 manifest changes only the set name and target version from [the 0.9.0 manifest](https://github.com/davlgd/openai-api-tester/blob/v0.9.0/examples/qualification/manifest.json). All 37 other files and all 45 expectations are unchanged.

Sort the JSON files in the collection by filename. For each file feed the UTF-8 filename, a zero byte, the file bytes with CRLF normalized to LF and another zero byte into one SHA-256 digest. The expected value for `evidence-15-c` is

```text
7b8119eefd9b463af76173e62d46c6f9e25d675d2ed22b9f73960a6c0c1a1210
```

## Time, memory and limits

In a local run with analyzer 0.9.1, the median time to a complete finding was **0.1662 ms**. The slowest failure median was **0.3418 ms**. Peak traced allocations reached **38,613 bytes** across all 45 evaluations.

Time to a useful finding is measured from the start of in-memory analysis to the first complete result available to the caller. It includes parsing the candidate. It excludes process startup, file reads, decoding the fixture envelope, preparing the trusted definition and formatting the result. Each case has a warm-up, then seven timed runs. The summary gives the median of the 15 per-failure medians and the slowest such median.

Memory is the highest peak of traced Python allocations during one separate analysis per evaluation. It excludes interpreter startup, preloaded inputs, the harness and allocations outside the tracer. It is not a process memory ceiling. Measurements at the limits are separate acceptance checks.

| Input dimension | Accepted at the limit | One additional unit |
| --- | ---: | --- |
| Recording bytes | 4,194,304 | Rejected |
| Bytes in one SSE event | 262,144 | Rejected |
| Dispatched events | 10,000 | Rejected |
| JSON nodes | 120,000 | Rejected |
| JSON depth | 48 | Rejected |

The byte checks use comments to isolate the size limits. Separate cases exercise event count and JSON structure. These checks cover one boundary at a time. [Offline limits](offline.md#formats-and-limits) apply together in ordinary use.

## Platform coverage

The local measurement used macOS 27.3.1 (arm64), Python 3.12.6 and seven timed runs per case. The three delivery targets are Linux on x86-64, macOS on ARM64 and Windows on x86-64. Exact runner and interpreter versions accompany the released results.

For each platform the package job creates two clean environments, installs the wheel and source archive separately, checks offline commands with sockets blocked and repeats the frozen set using each installed analyzer. The same job also tests ordinary and local web startup. The [release notes](https://github.com/davlgd/openai-api-tester/releases/tag/v0.9.1) link the platform jobs for the reviewed source.

The release notes also report separate local wheel checks on additional interpreters. Those runs use the same cases. They do not establish support for other dependency combinations. Treat unlisted systems, interpreter versions and architectures as untested. The [independent contributor and maintainer trials](formats.md#independent-trials) are tracked separately.
