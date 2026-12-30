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

- **Request shape** is optional. Supply `--left-request` and `--right-request` with local JSON body files. The check compares field names, types and array lengths. Integer and decimal values both count as JSON numbers. It ignores literal prompt text and cannot establish equivalent intent. An omitted pair leaves the comparison scoped to the recordings. A missing side or a known shape mismatch prevents an equivalence verdict.
- **Alignment** uses response order, item positions, choice indexes and tool indexes. Independent interleaving and a consistent renaming of generated IDs can leave the result unchanged. A fragment referring to the wrong item remains a conflict. When two calls share an ID on only one side, the report links both observations of the IDs. This includes calls in distinct Chat choices or separate Responses turns. Reuse across turns is a structural difference, and does not by itself violate a response rule. It ranks changes by the later event of each pair, then the earlier event, then the kind of difference. When one stream fails, the comparison needs a compatible event order and matching routes up to the conflict. An index change on a continuation must refer to the original opening, with matching later routes and event counts. Reordered fragments can otherwise look like a changed index. The context distinguishes `ambiguous_alignment` from `insufficient_evidence` when an inspection lacks the evidence to decide.
- **Content** includes the output kind, function name and exact assembled argument string. Refusals remain distinct from text. Responses uses the indexed content parts. Chat compares the observed channels of a finished choice and ignores empty text fragments. Chunk boundaries, generated prose, timing and accounting values are outside this comparison. Passing says nothing about answer quality or billing.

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

Use [inspection](offline.md) for a single recording. Two observations can agree while omitting the same required call. Identical complete recordings with the same conflict and no gaps compare as equal. Both individual results still say `fail`. [A regression test](diagnostic-cases.md#does-the-fix-work) needs independent expectations.
