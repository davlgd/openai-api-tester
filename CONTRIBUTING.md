# Contributing to OpenAI API Tester

A small example that someone else can check is a useful contribution. Start with the [current web tester](README.md) or find a planned change in the [roadmap](ROADMAP.md).

## Report a problem

**Keep raw recordings, credentials and private conversations out of public issues.** This includes screenshots, request bodies, tool arguments, internal addresses and server logs. If a problem involves sensitive information, leave the details out of the public tracker.

1. State the tester version and the operation you tried. Mention whether the behavior changes between the web interface and another client.
2. Describe what you expected and what you observed. Include the earliest point where the two differ.
3. Build the smallest example you can using invented values. Include a working example that changes one thing, if possible.
4. Explain what you could observe directly and what remains unknown. Say if the start or end of the exchange is missing.

If a synthetic example changes the behavior, describe the structure of the problem in words. Review all text and attachments before posting.

## Example report

> **Two items share one output index**
>
> In one simulated response, event 3 opens item A at index 0. Event 4 opens item B at index 0. I expected a separate index for B.
>
> Changing B to index 1 removes the conflict. Both calls have the same name and arguments. I recorded the events at the client input. I have no recording from before the conversion step.

The [worked example](docs/diagnostic-cases.md) explains how to turn this observation into a test that can catch an incomplete fix.

## Add a diagnostic case

Read the [candidate formats and migration example](docs/formats.md). Propose a synthetic failure, a valid control and an uncertain variant. State what changed, where it was observed and which reason and event you expect. Keep the [frozen collection](docs/qualification.md) unchanged when proposing another case.

## Propose a change

Check the [open issues](https://github.com/davlgd/openai-api-tester/issues) for related work. For a new diagnostic rule, describe the evidence it needs, one failing case, one valid case and a situation where the evidence is insufficient.

For a code change, follow the [development instructions](README.md#development). Include a focused regression test and list the checks you ran, the platforms you tried and any remaining gaps. Keep live requests optional and use simulated services in repeatable tests.

Write commit subjects in the form `type: short description`. For example, `docs: explain how to report a streaming failure`.

## Publish a release

Maintainers follow the [manual release checklist](docs/releasing.md) to publish the same tested files on GitHub and PyPI, compare their SHA-256 digests and verify a clean installation from the index.
