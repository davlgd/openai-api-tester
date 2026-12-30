# Share a failure without sending the recording

Use a synthetic case to reproduce one conflict. The source stream, form and local timeline can contain private text. Keep them on the machine that collected them.

[Local timeline](#read-the-local-timeline) · [Preview a report](#preview-a-report) · [Reproduce a case](#receive-a-case) · [Trial notes](handoff.md)

## Read the local timeline

```sh
openai-api-tester web --local --port 9000
```

Open `http://127.0.0.1:9000`. Select **View example** for an offline demonstration. It uses generated events on the local server. No request goes to the destination shown in the form.

1. Choose **Earlier evidence** or **First conflict** to move keyboard focus to an event. In the example, the two openings are events 3 and 4.
2. Expand **Calls grouped by first opening**. Follow an opening to the raw event order below. Two items can appear under the same index. Fragments link back only when both the index and the item match. A grouping can be partial. Expand **Private event fields** to check the function name, completed argument values and final output identities. A failed or incomplete event can also carry a private error message or reason. These values stay out of the downloads.
3. Expand **Markdown report** and **Synthetic case**. Read the exact text before choosing either download. Only the two previews are meant for sharing.
4. **Close and discard** removes the timeline. **Clear session** also clears form values, credentials and the response. Downloaded files remain on disk.

### Capture a response you request

In local mode select `POST /v1/responses`, review the destination, body and token, then select **Send and capture**. Capture parses the JSON object and encodes it again with `stream` set to `true` and `store` set to `false`. This can change the formatting and round long decimals. Use ordinary **Send** when the submitted decimal digits must reach the destination unchanged.

Check retention policies at the destination separately. The destination can be remote and may charge for the request. Use a simulator and synthetic data when possible. Leave `tools` empty or include only declarations with `type` set to `function`. Other tool types are rejected before sending. The tester never executes a function call.

| Control | Behavior |
| --- | --- |
| Ordinary **Send** | Uses the standard response panel. It stops at event stream headers. |
| **Send and capture** | Makes one explicit POST. Reads the response body at `client-input` without redirects or retries. |
| **Cancel capture** | Closes the local request. It cannot undo work already accepted by a server. |
| **View example** | Analyzes an invented recording without contacting the destination. |

The local server listens on IPv4 loopback only. Its local host list is independent of any deployment setting. Keep it private. Do not expose it through a proxy. It uses the configured TLS settings but bypasses ambient proxy variables for capture.

For an uncompressed stream, the timeline ends at the first dispatched Responses terminal or `[DONE]` marker. A heartbeat after this point cannot keep the capture open. For comparison, give the CLI the same prefix including the blank line. A carriage return on a blank line can dispatch the terminal before a separately transmitted line feed arrives. In that case the last line feed is outside the captured byte range. Compressed streams require the complete body for validation.

The request form is limited to 512 KiB. Capture has a 30-second deadline and a 2 MiB limit on both wire and decoded data. [Offline event limits](offline.md#formats-and-limits) still apply. A rejected or oversized response produces an error without a partial timeline. After a response error, timeout or disconnect, first check whether the service already processed the request. Retrying may cause a second charge.

Local mode skips saved forms and does not write a recording to disk. The ordinary launcher has no capture endpoint. Neither server accepts a recording upload. Use the offline commands for files.

## Preview a report

```sh
openai-api-tester sample collision > collision.sse
openai-api-tester report collision.sse --at client-input
```

The preview goes to standard output. Use `--json` to receive a single [`oat.share/1` object](schemas/share-v1.json) with `markdown`, a nullable `case`, a nullable `reason`, analyzer version, operation and outcome. The exit code describes the original recording. A reproduced collision still returns **1**.

Stop here to cancel. To save the preview, repeat the command on the same unchanged input with a **new** directory.

```sh
openai-api-tester report collision.sse --at client-input --save reviewed
```

| File | What travels |
| --- | --- |
| `report.md` | Outcome, observation point, positions, evidence gaps, static explanations and the next check. |
| `case.json` | A four-event synthetic input and the expected conflict, only when the reduction passes its checks. |

The reducer constructs one candidate from a closed vocabulary. It rechecks the first rule, the order of the item types, the two distinct identifiers, the shared index and, for two functions, the relationship between names and call IDs. Original identifiers, data, URLs and argument text never enter the candidate. A different relationship, an unknown identity or an unsupported rule leaves **only the report**. Review even the structural information before publishing it.

## Receive a case

Ask for the synthetic file alone. Place it in a new directory. From an [installed copy](../README.md#installation) with no access to the original recording, run the following command.

```sh
openai-api-tester replay case.json
```

Expect **pass**, exit **0**, and `index.collision` between events 3 and 4. Explain which two different items share one index. Replay establishes that the failure is reproducible. Event numbers refer to the synthetic file. A pass cannot validate a converter fix.

[How to verify fresh output](verify.md) · [Limits of this trial](handoff.md)
