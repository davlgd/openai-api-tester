# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/spec/v2.0.0.html). Dates are the UTC publication dates of the GitHub releases.

## [Unreleased]

### Documentation

- The [installation guide](README.md#installation) covers one-time use, tool installation and pinned releases from PyPI. It explains how to check versions without starting the web server on 0.2.1 or earlier. The deployment example uses the service environment’s executable by absolute path.
- The [release checklist](docs/releasing.md) covers manual publication, recovery after an interruption and verification of the same files on GitHub and PyPI.

## [0.9.2] - 2026-12-30

### Fixed

- Report `deadline` when the timer expires and closing a live stream fails before the next clock tick. This could previously appear as a cancellation.
- Preserve an explicit cancellation when stream cleanup runs past the deadline and fails. The command now reports `cancelled` and exits with code 130 in this case. Previously it could report `deadline` and exit with code 2.

### Documentation

- The TLS guide in the README now explains how to prepare client certificate files and what to check for each of three messages in the response panel.

### Tests

- Check that a client certificate and key that fail to load together trigger a web error naming both settings. The test verifies that the request stops before sending and that the panel and logs omit private details.
- Load two temporary client identities and reject both crossed pairs. Also check that a combined file loads and a certificate without its key fails. This additional test runs when a local certificate generator is available.

### Qualification

- Target 0.9.2 with the same 45 synthetic expectations. The web tester’s TLS handling and the package dependencies are unchanged.

## [0.9.1] - 2026-12-30

### Fixed

- Keep the earliest proven call mismatch and reject reported failures on individual calls. Unexpected progress output now prevents a successful verification.
- Recognize index collisions even with a missing item type. Check earlier channels and call identities when a closing or final item supplies the type. Retain explicit Chat references and finish reasons across incomplete chunks.
- Under `responses/1`, text or refusal events on reasoning items and reasoning events on messages now fail inspection (exit 1). An argument event alone on an unknown item type now leaves inspection inconclusive (exit 3).
- Invalid or inconsistent opening message parts and unrecognized content parts on reasoning items can now make inspection inconclusive (exit 3). The live stream check accepts `content: null` at message opening.
- Report the earliest conflicting event even when a final response supplies types for several items at once.
- Keep a proven fragment mismatch at argument completion even when a later gap obscures the item close.
- Read a UTF-8 byte order mark only at the start of a stream. Capture and offline analysis now agree when a later field begins with that character.
- Reject impossible transfers in `verify-session` definitions. Preserve explicit attempt routes when a referenced turn is missing.
- Reject saved runs with inconsistent request or byte limits during replay.
- Preserve decimal digits and a literal `null` in ordinary **Send** requests. Reject duplicate form fields, duplicate JSON keys and unpaired surrogates in keys. Keep certificate paths out of error panels.
- When `SSL_CERT_DIR` supplies the web trust settings, require at least one existing directory before sending. This check also applies to plain HTTP and local capture. It does not establish that the certificates are readable or trusted.
- Reject `--baseline` with `--repeat`. Explain aborted analyses and check evidence order, successful check reasons and the exact client differences during qualification.

### Scope

- The 45 synthetic expectations are unchanged. Independent human trials remain pending.

## [0.9.0] - 2026-12-30

### Added

- Preserve the chosen observation point when verifying converted bytes. Use `--at` if you know where the stream was recorded.
- Publish 15 synthetic failure patterns with paired valid and uncertain inputs. The frozen manifest pins expected reasons and evidence positions before evaluation.
- Measure detections, missed failures, control passes, false alarms, abstentions, time and traced allocations. Reject altered fixtures, missing evaluations and planted values in shareable output.
- Repeat the set against clean installs of both packages with sockets blocked. Include migration steps and guidance for adding a case or consuming the machine results.

### Fixed

- Keep a missing later turn visible when an earlier turn has no attempt and points to an unresolved input.
- Refresh three locked dependencies so that local source installations can use binary packages on Python 3.15. The declared runtime requirements are unchanged.

### Scope

- No external incident was verified for inclusion. The independent handoff, contributor and maintainer trials remain pending.

## [0.8.0] - 2026-12-30

### Added

- Follow recorded turns, retries, resumptions, fallbacks and tool results with `session`. Open a self-contained HTML timeline or consume the same links as JSON.
- Track deliveries, execution receipts and external effects separately. Copied receipts count once. Hidden history and ambiguous matches stay visible.
- Check attempt order, operation sets, completion boundaries and result transfers with `verify-session` and an independent expectation file.

### Fixed

- Keep decisive HTTP errors visible after a short read and retain a completed attempt if cleanup is interrupted. A follow-up requires room in the request budget.
- Report malformed redirects without following them. When a private save fails after a run, the error includes a structural summary of the observed attempts.

### Try it

Run the paired examples in `examples/session`. The broken session drops one result at event 13. The corrected session carries both links into the second turn.

## [0.7.0] - 2026-12-30

### Added

- Preview selected compatibility checks without a connection. Execution requires `--execute`. Each attempt counts against one shared budget.
- Choose discovery, a basic response, streaming, inert function calls, a simulated result, structured output or an expected error. No returned function is run.
- Retain sensitive response bodies only with `--save-private`. Reinspect the run offline and review a structural report for one attempt before sharing.

### Fixed

- Keep the earliest proven converter failure across explicit errors and missing response boundaries. Reject test definitions whose minimum completed output already exceeds the event size limit.

### Limits

- Requests may incur charges. The client can cap attempts, time and retained response bytes. Requested token limits and billing depend on the service.

## [0.6.0] - 2026-12-30

### Added

- Verify fresh converter output from a file or standard input against a separately chosen definition. Require a matching call list, argument fragments, references and completed output before a pass.
- Pin profile and rule versions in the candidate expectation format. See which required checks ran and which evidence was missing in the machine result.
- Run two independent example harnesses against a synthetic converter. The source distribution now includes the fixtures, guides and tests.

### Fixed

- Preserve an earlier difference when incomplete message evidence arrives after a conflict. Treat nonstandard event names in Chat recordings as a coverage gap.
- Mark unrecognized Responses end marker names as inconclusive when no contradiction is present. The default event, `message` and the existing `done` marker remain supported.

## [0.5.0] - 2026-12-30

### Added

- Compare two recordings offline. Show capture boundaries, request shape and the first structural difference. Keep an ambiguous match inconclusive.
- Inspect Chat Completions using `chat-sse/1`. The profile handles parallel choices, function arguments, finish reasons and an optional usage-only chunk.
- Link two separately recorded client outcomes to their input bytes. See which counts changed, which were unobserved and what remains unknown.

### Changed

- Show the selected profile and rule set in human-readable diagnostics. Unsupported stream families and unknown item types cannot produce a passing inspection.
- Return an inconclusive inspection for missing message content, unindexed text fragments or inconsistent content parts when there is no proven contradiction.

### Fixed

- Preserve a complete capture when a trailing heartbeat in the same read crosses the size limit. Show error details only in the private event view.

## [0.4.0] - 2026-12-30

### Added

- Start `web --local` to inspect a Responses stream from the request form. Jump between the first conflict, the earlier evidence and argument fragments.
- Preview a Markdown report and a separate synthetic case with `report`. Save only after reviewing the prepared files.
- Try the local example without contacting the configured destination. Local mode keeps browser settings and saved drafts separate from the capture session.

### Changed

- Withhold the synthetic case if it would change how the two calls are related. A structural summary remains available.

### Fixed

- Withhold cross-gap collisions when a missing response boundary could explain the new item. Identify every check affected by a sequence gap.
- Keep saving disabled after a failed deletion.
- Explain missing proxy support without displaying the proxy address.

## [0.3.0] - 2026-12-30

### Added

- Inspect a Responses event stream from a file or standard input. See both sides of the first conflict, the byte ranges and the limits of the recording.
- Explore three bundled samples, look up individual rules and replay a synthetic collision case offline. Scripts can use versioned JSON reports and documented exit codes.

### Changed

- Request bodies now stay in the tab unless you opt in for a destination and operation. Review or delete old drafts without assigning them to a server.
- Enter the base path separately. Changing destinations clears the bearer token and response ID.

### Fixed

- Discard stale forms while a new operation loads and distinguish proxy connection failures in the response panel.

## [0.2.1] - 2026-12-30

### Fixed

- Stop at event stream headers and distinguish empty bodies, malformed JSON and upstream errors in the response panel.
- Limit reads by elapsed time and size, release idle connections when the browser leaves and mark truncated errors.
- Keep request URLs, private values and error bodies out of the tester’s diagnostic logs.

### Added

- Clear saved forms without affecting unrelated browser storage. The next minor release will ask before saving request bodies.
- Set `OAT_LOCAL_PORT` for a loopback-only server.
- Exercise all seven operations, delayed form changes and clean installs from both package formats in CI.

## [0.2.0] - 2026-09-13

### Added

- Responses API: `POST /v1/responses`, `POST /v1/responses/compact`, `GET` and `DELETE /v1/responses/{response_id}`.
- TLS settings from the environment: `SKIP_TLS_VERIFY`, `CUSTOM_CA_BUNDLE`, `CLIENT_CERT_PATH`, `CLIENT_KEY_PATH`.
- `ALLOWED_HOSTS` to declare which `Host` headers are served.
- Responsive layout.
- `LICENSE` file (Apache-2.0, already the declared licence).

### Changed

- **Deployment change**: `ALLOWED_HOSTS` defaults to `localhost,127.0.0.1`, so LAN and deployed hostnames return `400` until listed. Whatever fronts the application must preserve the public `Host`. See the deployment section of the README.
- htmx 4.0, served locally; browser assets no longer depend on a CDN.
- Versioned script and stylesheet URLs, with conditional revalidation of static files.
- The request method follows the selected endpoint, not the loaded template.
- Upstream errors are shown as escaped text instead of being rendered as markup.
- Font Awesome replaced by inline SVG icons.
- Browser request timeout raised to 95s, above the server's 90s.
- All dependencies refreshed.

### Fixed

- Switching endpoint mid-request silently lost the response.
- Switching Responses endpoints could send `DELETE` while `GET` was selected.
- Send stayed disabled after a network error.
- The copy button did nothing.
- Long endpoint labels overflowed the sidebar.
- Missing accessible names on the copy button and the response id field.

### Security

- Templates autoescape, and error panels escape upstream content.
- Host and origin checks for browser submissions to `/api-call`.

## [0.1.5] - 2025-01-20

### Fixed

- Packaging: templates and static files missing from the distribution.

## [0.1.4] - 2025-01-19

### Added

- `dev.py` script to run the application locally.

## [0.1.3] - 2025-01-19

### Added

- `uvx` support.

## [0.1.0] - 2025-01-19

### Added

- Initial release: `GET /v1/models`, `POST /v1/chat/completions`, `POST /v1/embeddings`.

[Unreleased]: https://github.com/davlgd/openai-api-tester/compare/v0.9.2...HEAD
[0.9.2]: https://github.com/davlgd/openai-api-tester/compare/v0.9.1...v0.9.2
[0.9.1]: https://github.com/davlgd/openai-api-tester/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/davlgd/openai-api-tester/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/davlgd/openai-api-tester/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/davlgd/openai-api-tester/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/davlgd/openai-api-tester/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/davlgd/openai-api-tester/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/davlgd/openai-api-tester/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/davlgd/openai-api-tester/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/davlgd/openai-api-tester/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/davlgd/openai-api-tester/compare/v0.1.5...v0.2.0
[0.1.5]: https://github.com/davlgd/openai-api-tester/compare/v0.1.4...v0.1.5
[0.1.4]: https://github.com/davlgd/openai-api-tester/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/davlgd/openai-api-tester/compare/v0.1.0...v0.1.3
[0.1.0]: https://github.com/davlgd/openai-api-tester/releases/tag/v0.1.0
