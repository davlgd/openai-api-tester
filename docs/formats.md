# Use the candidate formats in another test suite

Start with the question your test must answer. To reproduce a known failure, send a synthetic case to `replay`. To check a fix, your harness must supply independent expectations and feed the verifier fresh output. A successful replay is a useful negative control.

[Choose a contract](#choose-a-contract) · [Migrate an example](#migrate-an-example) · [Consume a result](#consume-a-result) · [Contribute evidence](#contribute-evidence) · [Independent trials](#independent-trials)

## Choose a contract

**Candidate status.** These contracts describe the formats exercised with 0.9.2. Pin the schema, protocol profile and rule set separately. The `analyzer` field identifies the program that produced an artifact.

**To reproduce a verdict, pin the analyzer version too.** Corrections to the implementation of a candidate rule can change a result between releases. For example, under `responses/1`, 0.9.0 could pass a complete stream where a reasoning item received `response.output_text.delta`. With the same input, 0.9.1 reports `item.reference` and exits 1. Check the [release notes](../CHANGELOG.md) and rerun your cases before upgrading.

| What you have | Input or definition | Result |
| --- | --- | --- |
| A stream of events | [Recording instructions](offline.md) | [Inspection or replay](schemas/report-v1.json) · [Rules](schemas/rules-v1.json) |
| A collision to share | [Case](schemas/case-v1.json) · [Full example](../examples/verify/archive.json) | [Preview](schemas/share-v1.json) |
| Two recordings | Optional [client observations](schemas/client-v1.json) | [Comparison](schemas/comparison-v1.json) |
| Fresh converter output | [Expectations](schemas/expect-v1.json) · [Example](../examples/verify/expected.json) | [Verification](schemas/verification-v1.json) |
| Related turns and retries | [Session](schemas/session-v1.json) · [Expectations](schemas/session-expect-v1.json) | [Session report](schemas/session-report-v1.json) |
| An explicit live check | [Preview](schemas/plan-v1.json) · [Private recording](schemas/run-v1.json) | [Run report](schemas/live-v1.json) |
| An offline test collection | [Manifest](schemas/fixtures-v1.json) · [Event data](schemas/frames-v1.json) | [Qualification results](qualification.md) |

Use the [error format](schemas/error-v1.json) for invalid or unsupported input. The schemas describe the shape of the data. A reader must also check semantic constraints such as unique identities, ordered references and matching input bytes. Use local schemas. An input field cannot grant permission to follow a URL, open another path, select a process or call a tool.

| Profile | Rule set | Scope |
| --- | --- | --- |
| `responses-sse/1` | `responses/1` | Indexed Responses output and calls. The synthetic replay case supports one collision relationship. |
| `chat-sse/1` | `chat/1` | Chat Completions choices, tool references, finish reasons and the end marker. |
| `agent-session/1` | `session/1` | Ordered links between recorded turns, attempts and result observations. |

Stop if a required version or assertion is unsupported. Preserve the original file and explain which capability is missing. Do not silently drop a check or change its version string to make a document load.

## Migrate an example

Suppose an older fixture is only a saved stream and a note saying that two items share slot zero. Recreate it using invented values. Run these commands separately in an empty working directory with an installed tester.

```sh
openai-api-tester sample collision > original.sse
openai-api-tester report original.sse --at gateway-output
openai-api-tester report original.sse --at gateway-output --save reviewed
openai-api-tester replay reviewed/case.json --json
```

Both `report` commands return **1** because the stream contains a conflict. Review the preview before creating the directory. The last command returns **0** when the original rule and relationship reproduce. Only use this migration when a case was produced. A summary on its own cannot reconstruct the missing evidence.

| Original observation | Representation in the new case |
| --- | --- |
| The first two calls occupy one output index | `expect.rule` is `index.collision` and `expect.relation` is `different-items-same-index`. |
| Real IDs, arguments and request details | Replaced by a fixed synthetic template. Only the supported relationship survives. |
| Locations in the recording | Kept in the reviewed report. The synthetic positions belong to the new four-event case. |
| The intended result after a fix | Supplied separately by the maintainer in [expected.json](../examples/verify/expected.json). |

The [archived example](../examples/verify/archive.json) already uses `oat.case/1`. Leave its producer version intact. Replaying a compatible artifact does not require editing it.

## Consume a result

With an installed tester and the matching source distribution, run the [two complete harnesses](verify.md#read-the-matrix). An independent implementation can start with this contract.

1. Choose the [input](../examples/verify/input.json) and trusted definition before starting the converter. Keep the definition out of the converter's writable workspace.
2. Run the converter and require a successful process exit. Pipe the newly produced bytes to `openai-api-tester verify - --expect expected.json --json`. Only the harness selects the file.
3. Require exactly one readable JSON result. Reject an unknown schema, operation, profile, rule set or definition. Check the process exit against the reported outcome.
4. For a passing candidate require all four checks to be present and passing. Exercise at least one failing candidate to show your harness can actually block a regression.

| Exit | Decision |
| ---: | --- |
| 0 | Interpret success for the selected operation. Only a passing verification validates the candidate. |
| 1 | Review the observed mismatch and its location. |
| 2 | Correct the invocation, input or execution problem. |
| 3 | Obtain the missing evidence or revise the scope. |
| 4 | Choose a supported version or implement the missing check. |
| 130 | The run was interrupted. Do not accept its output as a pass. |

An absent report, mismatched exit code or skipped required assertion also blocks acceptance. Retain the position and controlled reason for review. Keep raw inputs and client records private.

## Contribute evidence

**A new case.** Start a separate directory for the proposed change. Pick one mechanism, an observation point and the exact profile. State the expected reason and first event before running anything. Explain why the partial example cannot prove the same claim. Include those expectations in the proposed change. Leave the frozen collection intact until a new named set is reviewed.

### Try a frames fixture

The [occupied slot](../examples/qualification/occupied-slot-failure.json), [valid parallel calls](../examples/qualification/parallel.json) and [ambiguous boundary](../examples/qualification/occupied-slot-uncertain.json) are JSON documents with a `frames` array. The `inspect` command reads SSE. Giving it the JSON directly can produce `no_events` for all three.

The [example encoder](../examples/encode_frames.py) imports the tester from the Python environment running the script. `uv tool install` keeps those modules in a separate environment. [Install a specific release](../README.md#install-a-specific-release) in a fresh virtual environment and keep it active. Check the version and location with `python -m pip show openai-api-tester` before continuing.

Unpack the matching `openai_api_tester-<version>.tar.gz` from the [release assets](https://github.com/davlgd/openai-api-tester/releases) and run the commands from its root. The encoder writes each frame as one SSE event using the [qualification encoding](qualification.md#repeat-the-measurement). It ignores optional client observations. Choose new output names. Stop if any conversion fails.

```sh
python examples/encode_frames.py examples/qualification/occupied-slot-failure.json conflict.sse &&
  python examples/encode_frames.py examples/qualification/parallel.json control.sse &&
  python examples/encode_frames.py examples/qualification/occupied-slot-uncertain.json partial.sse
```

Each conversion exits **0**. Run the inspections separately with the default `responses-sse/1` profile.

```sh
openai-api-tester inspect conflict.sse --at gateway-output --json
openai-api-tester inspect control.sse --at gateway-output --json
openai-api-tester inspect partial.sse --at gateway-output --json
```

| File | Exit | Evidence to check |
| --- | ---: | --- |
| `conflict.sse` | 1 | `fail` with `index.collision` at event 4, linked to event 3. |
| `control.sse` | 0 | `pass` with all 13 events, distinct slots and a complete response. |
| `partial.sse` | 3 | `inconclusive` with four events and `unknown_boundary` in `gaps`. A sequence gap could hide a response boundary. |

For your own proposal, copy the JSON files to your working directory, edit the copies and substitute their paths in the commands. Choose a new SSE file for each run. Compare the observed reason and evidence with the expectations you wrote first.

### Add a rule or report a sensitive problem

**A new diagnostic rule.** Write the three checks as focused tests first. Describe the minimum evidence, the relationship that contradicts it and a limitation. Add the rule to the appropriate profile, keep the first supporting location, and show how unknown identities or a missing boundary affect the outcome. Exercise the text and machine results and check that no private values escape. If an existing contract would change meaning, propose a new version with a migration example.

**A sensitive report.** Keep original files in a private location. Use only a synthetic reproduction in the public tracker. If the behavior depends on private information, omit it and request a private contact route from the maintainer. Agree on access, retention and deletion before exchanging any sensitive material. Never post credentials or live endpoints in a case. See [reporting guidance](../CONTRIBUTING.md#report-a-problem).

## Independent trials

Participation and note-taking require consent. Share only the guide, the published packages and invented inputs. Record time to first useful result, failed steps and help received. Keep names and private project details out of the notes.

| Participant | Task | Status | Time and help |
| --- | --- | --- | --- |
| Outside contributor | Add a synthetic failure, a valid control and an uncertain variant. Explain the evidence needed. | Pending | Unobserved |
| Independent maintainer | Reproduce the original failure, reject a defective fix and accept the corrected output in their own harness. | Pending | Unobserved |

Neither trial has an independent participant yet. The [automated handoff](handoff.md) and [qualification run](qualification.md) cover code paths. They cannot establish whether a new reader can use the instructions unassisted. After a trial, record blockers, improve any undocumented step and repeat that step before calling it resolved.
