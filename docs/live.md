# Run a small, explicit compatibility check

Start with a preview. Live requests can change state, consume quota or cost money, even if the answer is an error. Prefer a local simulator and invented inputs. Use only a destination you are authorized to test.

[Preview](#preview-the-plan) · [Scenarios](#choose-the-probes) · [Budgets](#control-the-budget) · [Private observations](#inspect-after-disconnection) · [Exports](#prepare-a-shareable-report)

## Preview the plan

```sh
openai-api-tester live --target http://127.0.0.1:8080/v1 --scenario models
```

This command prints a plan even when nothing is listening. It does not resolve a name, discover models, read a token, create an output file or send a request. Preview output includes the base address and the model used by POST requests. Keep it private. Discovery alone uses no model. Preview checks the syntax of a private destination without opening it. Execution also requires a new, writable file. Exit 0 here means the plan is valid.

Use a base URL **including the API version prefix**. HTTPS is required except at the literal loopback addresses `127.0.0.1` and `[::1]`. No user information, query, fragment, encoded path segment or dot segment is accepted. Check the host, port and path against the service you intend to use.

### Make an approved request

With a test service listening at that exact address and a model called `demo`, preview and then run the same selection.

```sh
openai-api-tester live --target http://127.0.0.1:8080/v1 --model demo --scenario stream --requests 1
openai-api-tester live --target http://127.0.0.1:8080/v1 --model demo --scenario stream --requests 1 --execute
```

Only `--execute` starts work. The command uses TLS certificate verification, bypasses ambient proxies and ignores browser configuration. It sends no authorization header unless you add `--use-token` and supply `OAT_API_KEY` through your process environment. Never put a credential in an address, model name or command argument. The tester uses fixed prompts and requests `store: false`. Check retention at the service separately.

**Private certificates.** The live client uses its default trust bundle. It ignores `CUSTOM_CA_BUNDLE`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `SKIP_TLS_VERIFY`, `CLIENT_CERT_PATH` and `CLIENT_KEY_PATH`. A service requiring an internal certificate authority or client certificate can therefore return a `transport` result even when the web tester works.

## Choose the probes

Repeat `--scenario` in the order you want. Omitted probes generate no requests. Each scenario starts one request, before any explicitly permitted retries or redirects. Only `models` can run without `--model`. Discovery never chooses a model for a subsequent request.

| Scenario | Request | Evidence sought |
| --- | --- | --- |
| `models` | GET `/models` | A nonempty list of model identities. No model names are printed. |
| `basic` | POST `/responses` | A completed answer equal to `OK` after trimming surrounding whitespace. |
| `stream` | Streaming POST | A consistent stream ending in the completed answer. |
| `tool` | POST with a synthetic function | A single `demo_echo` call carrying the integer 7. |
| `tool-stream` | Streaming function request | Matching item references, arguments and completed call. |
| `tool-result` | POST with an invented call and result | The answer repeats the supplied value. The input is fixed independently of any earlier output. |
| `structured` | POST with a small output schema | A JSON object with the single integer field `n` equal to 7. |
| `error` | POST with deliberately invalid input | An HTTP 400 or 422 response with an error object. |

For a text answer, require one assistant message with one text part and no function call. Reasoning items can accompany that answer. Malformed or unknown output parts prevent a pass. An error object or incomplete response details also prevent success, even alongside the expected text.

The streaming checks inspect item status at opening and closing as well as in the final output. A message must start empty. The opening can omit `content`, use `null` or supply an empty array. Any text or refusal fragments and completed parts must agree with the closed item and the final answer. A structurally consistent stream can still leave the selected scenario inconclusive.

The tester never invokes a function, follows a tool instruction or forwards returned arguments to another request. A model can refuse, select no call or answer a different way. Those observations cannot establish a protocol defect.

## Control the budget

| Option | Default | Range | Scope |
| --- | ---: | --- | --- |
| `--requests` | 3 | 0–24 | All attempts including discovery, retries and redirects |
| `--seconds` | 30 | 1–120 | One deadline across the network phase |
| `--bytes` | 524288 | 0–2097152 | Total response body bytes retained for analysis |
| `--tokens` | 64 | 16–1024 | Requested maximum output tokens per POST |
| `--retries` | 0 | 0–2 | Per scenario, only after HTTP 429 or 503 |
| `--redirects` | 0 | 0–1 | Per scenario, only HTTP 307 or 308 to the same URL with a trailing slash |

### What counts against the limits

- **Attempts** count before sending. A zero request or byte budget opens no connection. An explicitly requested private file can still record that nothing ran. Cookies are cleared between attempts.
- **Destinations** stay fixed. Only the exact same URL or path with one added trailing slash is eligible for a redirect. An unapproved redirect, a malformed destination or a redirect without an available request is recorded as `blocked_redirect`.
- **Bytes** count response body data retained for analysis. Headers, transport buffering, outgoing bytes and service work are outside that count. Encoded responses are rejected. Reading stops at the byte cap even if the body might be complete. For streaming responses the first dispatched terminal or end marker also ends the read.
- **Time** covers the network phase, including setup and connection cleanup. The report records elapsed milliseconds and the unused request, byte and time budgets. The timer cancels active work at the deadline. System scheduling, name resolution and cleanup can delay process exit. Offline analysis follows the network phase.

A retry is selected only when another request remains. Retries are immediate. They do not wait for `Retry-After`. A rate limit can consume the whole retry allowance quickly. An HTTP 401 or 403 ends the run immediately, even when another scenario might have different permissions.

For example, select `models` and `basic` with `--requests 3 --redirects 1 --retries 1`. A discovery request that receives 503, retries and follows an approved redirect uses all three attempts. The basic probe never starts. Neither the requested token count nor the attempt limit guarantees a price.

Press **Ctrl+C** once to cancel. A deadline or cancellation closes the active request and prevents later attempts. It cannot undo work accepted upstream. Confirm service state before any retry.

## Inspect after disconnection

By default the command keeps no recording. To retain response bodies and attempt metadata, add `--save-private run.json` to the approved command **before** execution. Choose a new local path on private storage. The file may contain echoed credentials, prompts, tool data or infrastructure details. Do not attach this file to a report.

```sh
openai-api-tester inspect-run run.json
openai-api-tester inspect-run run.json --json
```

Inspection reanalyzes captured bytes without credentials or network access. The report lists each attempt number, selected scenario, status, bytes, reason for stopping and any stream evidence. Both paths use the same analyzer at `client-input`. An interrupted recording can prove a conflict while leaving its ending unknown. A decisive HTTP error is still visible when the body is truncated or encoded. The `stop` field records how the read ended. A completed attempt keeps its decision even when cleanup is interrupted. Error details and raw bodies stay out of the report.

| Observation | Interpretation |
| --- | --- |
| `observed` | The selected check saw its expected result. |
| `conflict` | Direct stream evidence contradicts a rule. |
| `refusal`, `model_choice`, `incomplete` | The probe cannot establish the expected behavior. |
| `unsupported` | The method or operation was rejected with HTTP 405 or 501, or the stream profile was unsupported. |
| `transport`, `http_error`, `access_denied` | Connection, HTTP or permission failure. HTTP 404 can refer to a missing model as well as a missing route. |
| `retry`, `redirect` | Intermediate attempt. At least one request must remain when this decision is made. |
| `blocked_redirect`, `unexpected_encoding` | The destination or content representation was outside the plan. |
| `cancelled`, `deadline`, `byte_budget` | The observation was interrupted. Inspect the retained bytes before drawing a conclusion. |
| `unexpected_media`, `unexpected_shape`, `empty_catalog` | The response did not supply the expected evidence. |
| `invalid_stream`, `invalid_json` | The received data could not be decoded under the selected limits. |
| `error_not_observed` | The service accepted the deliberately invalid request. |

Replay rejects impossible request counts. If the last allowed request finished the last scenario, the run cannot claim that the request limit prevented another scenario from starting. A body that consumed the last allowed byte must record a byte stop, even if it looks complete.

Only a completed set of successful probes passes. Exit **1** means an observed conflict, **2** an execution or input error, **3** an inconclusive result, **4** an unsupported capability and **130** a cancellation. A conflict survives an otherwise incomplete run. The process still exits with 130 on cancellation. A failed private save exits with 2. When a run is available, the error message includes its structural summary without response bodies. Check before repeating any request.

## Prepare a shareable report

Choose an observed attempt number from `inspect-run`. The following example previews attempt 1, then saves reviewed files in a new directory.

```sh
openai-api-tester report-run run.json --attempt 1
openai-api-tester report-run run.json --attempt 1 --save reviewed
```

The result describes **only the selected attempt**. Streaming evidence uses the [same reduction and replay checks](sharing.md). Other attempts produce a structural summary. Review every field even in the generated report. Retain the private input only as long as needed.

[Plan](schemas/plan-v1.json) · [Private run](schemas/run-v1.json) · [Live and offline result](schemas/live-v1.json) · [Share preview](schemas/share-v1.json)
