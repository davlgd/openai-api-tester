# Find the first meaningful difference

A relay often rewrites identifiers. A different ID alone tells you very little. Compare the relationships first, then ask what the receiving client actually observed.

[Compare two files](#compare-two-files) · [Choose a profile](#choose-a-profile) · [Compare client outcomes](#compare-client-outcomes) · [Interpret the result](#interpret-the-result)

## Compare two files

Use invented data for the first run. The second sample puts both calls at index zero.

```sh
openai-api-tester sample control > direct.sse
openai-api-tester sample collision > relayed.sse
openai-api-tester compare direct.sse relayed.sse --left-at server-output --right-at client-input
```

The result identifies `index.collision` at event 4 in each file and returns **1**. The different observation points are shown before the verdict on stream structure. Use `--json` to obtain both byte ranges in the [comparison object](schemas/comparison-v1.json).

For a real investigation, record the same operation at two points using the [capture guide](offline.md#record-a-local-response). Keep all inputs private. One of the inputs may come from standard input using `-`.

### What the comparison can establish

| Evidence | What is compared | Limit |
| --- | --- | --- |
| Requests, if supplied | JSON field names, types and array lengths. Integers and decimals both count as numbers. | The same shape can carry different instructions. |
| Stream structure | Response order, item positions, choice indexes and tool indexes. | A consistent renaming of generated IDs or independent interleaving may leave the result unchanged. |
| Outputs | Output kind, function name and exact assembled argument string. Refusal and text are distinct. | Chunk boundaries, generated prose, timing and accounting are outside this check. |

Supply both request bodies as local JSON files with `--left-request` and `--right-request`. With neither file, the comparison covers only the recordings. A missing side or a known shape mismatch prevents an equivalence verdict.

Responses uses indexed content parts. Chat compares the observed channels of a finished choice and ignores empty text fragments. Neither profile measures answer quality or billing accuracy.

### How to read the first difference

The comparison sorts pairs by their later event number, then the earlier number, then the kind of difference. If two calls share an ID on only one side, the report links both observations. This can happen across Chat choices or Responses turns. Reuse across turns counts as a structural difference even when each response is valid.

If one stream fails, the comparison needs matching routes up to the conflict. A changed continuation index must still point back to the original opening by ID. The event counts and all later routes must agree. Otherwise, a pair of reordered fragments can look like a changed index.

- `ambiguous_alignment` means the comparison could not match the two event sequences reliably.
- `insufficient_evidence` means an inspection lacks the evidence to decide, or identical failing inputs have incomplete coverage.

## Choose a profile

```sh
openai-api-tester sample chat > chat.sse
openai-api-tester inspect chat.sse --profile chat-sse/1
openai-api-tester rules --profile chat-sse/1
openai-api-tester compare chat.sse chat.sse --profile chat-sse/1
```

| Profile | Observable unit | How completion is recognized |
| --- | --- | --- |
| `responses-sse/1` | An output item within a response | A completed response with matching final output. An explicit failure or incomplete response records an ending but cannot pass. |
| `chat-sse/1` | A choice and its indexed function calls | Each observed choice has a finish reason, then an optional usage-only chunk and a dispatched `[DONE]` marker. |

The default is `responses-sse/1`. Use `--right-profile` to label the second file separately. Different profiles have no common structural verdict. Known incompatible stream families return **4** when read under the wrong profile. A new event shape within a known family can instead leave required checks unevaluated.

The Responses profile covers text messages, reasoning items and function calls. A turn containing only function calls is valid. The Chat profile covers one completion, assistant choices, text, refusals and indexed function calls. Each choice must have a recognizable opening. A missing end marker, absent argument fields or an unknown extension can leave a gap. Tool arguments are compared as strings. Their syntax and validity for the tool are outside this check. A length limit or content filter also prevents a complete verdict. These profiles examine references and boundaries. They do not validate every optional field.

An evidence gap can coexist with a finding. For example, two different IDs opening at one index in the same response prove a collision even if an item type is missing. A refusal fragment referencing a reasoning item contradicts its channel. In Chat, an unknown tool field cannot erase a changed call ID, and a missing delta cannot erase an explicit finish reason.

The [synthetic case format](schemas/case-v1.json) records its own profile. Local capture, `report`, synthetic export and replay currently use `responses-sse/1` only. Use `inspect` or `compare` with `--profile chat-sse/1` for recorded Chat chunks.

## Compare client outcomes

Wire bytes alone cannot tell you what a client returned. A harness can write a separate [observation](schemas/client-v1.json) for each run. Keep both files local. The following example creates two **invented** consumer results for identical input.

```sh
python - <<'PY'
from hashlib import sha256
from pathlib import Path
import json

digest = sha256(Path("direct.sse").read_bytes()).hexdigest()
for name, version, count in [("before", "0.5.2", 1), ("after", "0.5.3", 2)]:
    result = {
        "schema": "oat.client/1",
        "method": "final-object",
        "version": version,
        "input_sha256": digest,
        "outcome": "accepted",
        "observed": {"items": count, "calls": count}
    }
    with Path(name + ".json").open("x", encoding="utf-8") as target:
        json.dump(result, target)
PY
openai-api-tester compare direct.sse direct.sse --left-client before.json --right-client after.json
```

Expect equal stream structure, differing client counts and exit **1**. Omit the second record and the client result becomes `missing_record`. Exit **3** preserves that uncertainty.

| Method | Fields the harness can observe |
| --- | --- |
| `raw-events` | Number of consumed events |
| `final-object` | Number of reconstructed items and calls |
| `unknown` | No comparable counts |

The input digest links each record to its own bytes. It cannot certify who ran the harness or whether the claim is true. Keep version, method and outcome explicit. Omit unobserved counts instead of filling in zero. The outcome can be `accepted`, `rejected`, `partial` or `unknown`. A missing link, different input, different methods or unknown boundaries prevent attributing a difference to a client. The report never assigns blame to a server.

## Interpret the result

| Exit | Interpretation |
| --- | --- |
| 0 | Supported, comparable observations agree on the checked fields. |
| 1 | At least one observed structural or client difference was established. |
| 2 | An input or invocation was invalid. |
| 3 | Evidence, alignment or coverage was insufficient. |
| 4 | A required profile, version or method is unsupported. |

Use [inspection](offline.md) for a single recording. Two observations can agree while omitting the same required call. Identical complete recordings with the same conflict and no gaps compare as equal. Both individual results still say `fail`. [A regression test](verify.md) needs independent expectations.
