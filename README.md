# OpenAI API Tester

Inspect a recorded response offline or send a request to an OpenAI-compatible API from your browser. The tester supports model discovery, embeddings, Chat Completions and four Responses operations.

[Offline guide](https://github.com/davlgd/openai-api-tester/blob/main/docs/offline.md) · [Roadmap](https://github.com/davlgd/openai-api-tester/blob/main/ROADMAP.md) · [How to report a problem](https://github.com/davlgd/openai-api-tester/blob/main/CONTRIBUTING.md#report-a-problem)

## Installation

Use Python 3.12 or later. The first two examples require `uv`, which provides `uvx`. If you use `pip`, go straight to [Install a specific release](#install-a-specific-release).

To try the [PyPI package](https://pypi.org/project/openai-api-tester/) once, run the version check in an isolated environment. This prints `0.9.2` and exits without starting a server.

```sh
uvx --isolated openai-api-tester@0.9.2 --version
```

**Upgrading from 0.2.1 or earlier?** The old launcher can start a web server even when given `--version`. Check the installed version without starting it. Use `uv tool list` for a tool installation or `python -m pip show openai-api-tester` in the environment where you installed it with `pip`.

For regular use, leave any active virtual environment and install the command.

```sh
uv tool install "openai-api-tester>=0.9.2"
uv tool list
```

Check that the tool list shows 0.9.2 or later. Use `command -v openai-api-tester` in a POSIX shell or `Get-Command openai-api-tester` in PowerShell. The executable should be in the directory printed by `uv tool dir --bin`. If another copy takes precedence, adjust your `PATH` before running the examples.

For later updates, run `uv tool upgrade openai-api-tester`.

### Install a specific release

Activate a fresh virtual environment and install the exact version from PyPI.

```sh
python -m pip install "openai-api-tester==0.9.2"
python -m pip show openai-api-tester
```

Check that installation succeeded, that `Version` is `0.9.2` and that `Location` is inside the active environment. Stop if any check fails. An older executable on your `PATH` can start a web server even when given `--version`.

You can also download the wheel and `SHA256SUMS` from [release 0.9.2](https://github.com/davlgd/openai-api-tester/releases/tag/v0.9.2). Compare the wheel's SHA-256 digest with its entry in `SHA256SUMS`, then install it with `python -m pip install ./openai_api_tester-0.9.2-py3-none-any.whl`.

Installation may download dependencies. Stream analysis, comparison and verification work offline after installation.

## Inspect a recording

```sh
openai-api-tester sample collision > collision.sse
openai-api-tester inspect collision.sse --at client-input
```

The sample command writes the file and exits with **0**. Inspection exits with **1**. Event 4 assigns a second item to the index first claimed at event 3. [Read the evidence, export a case and replay it](https://github.com/davlgd/openai-api-tester/blob/main/docs/offline.md).

## Share a case

Use `openai-api-tester report collision.sse` to preview a Markdown summary and, where possible, a synthetic replay file. To inspect a request in the browser, start `openai-api-tester web --local` and select **View example**. [Follow the timeline and review the export](https://github.com/davlgd/openai-api-tester/blob/main/docs/sharing.md).

## Compare two exchanges

Run `openai-api-tester compare direct.sse relayed.sse` to locate a changed reference. Use `--profile chat-sse/1` for Chat Completions. [Compare stream structure and independent client results](https://github.com/davlgd/openai-api-tester/blob/main/docs/compare.md).

## Verify a fix

The harness selects the expected calls before it runs a converter. Check its fresh output with `openai-api-tester verify candidate.sse --expect expected.json`. [Run both example harnesses](https://github.com/davlgd/openai-api-tester/blob/main/docs/verify.md) using the files in the release source distribution.

## Preview a live check

```sh
openai-api-tester live --target http://127.0.0.1:8080/v1 --scenario models
```

This prints a plan without a connection. [Review the scenarios, limits and private recording options](https://github.com/davlgd/openai-api-tester/blob/main/docs/live.md) before considering `--execute`. Live requests may incur charges.

## Follow a session across retries

Inspect a sequence of turns offline. [Run the session example](https://github.com/davlgd/openai-api-tester/blob/main/docs/sessions.md) to trace a missing result through a retry and a fallback. The timeline links to the same evidence as the machine report.

## Check the evidence

[See the qualification results](https://github.com/davlgd/openai-api-tester/blob/main/docs/qualification.md) for 15 synthetic failure patterns, their valid controls and uncertain inputs. [Use the candidate formats](https://github.com/davlgd/openai-api-tester/blob/main/docs/formats.md) to add a case or check a fix in another test suite.

## Using the web tester

For local use, choose an available port from 1 to 65535. In a POSIX shell, pass it directly to the launcher so the tester listens only on IPv4 loopback:

```sh
OAT_LOCAL_PORT=9000 openai-api-tester
```

Open `http://127.0.0.1:9000`, set the destination, select an operation and review the request before sending. Change the URL if you chose a different port.

The published 0.9.2 release treats an empty `OAT_LOCAL_PORT` as unset and listens on all IPv4 interfaces at `0.0.0.0:9000`. The launchers in this checkout reject an empty value before startup. To allow shared access, remove the variable entirely (for example, `unset OAT_LOCAL_PORT` in a POSIX shell). With the variable unset, the ordinary launcher listens on all IPv4 interfaces. See [deployment and access](#deploy-the-web-tester) before sharing an instance.

For a POST request, **Send** validates the JSON and transmits the submitted text as UTF-8, preserving decimal digits. An empty field sends no body. The text `null` sends the JSON value `null`. [Send and capture](https://github.com/davlgd/openai-api-tester/blob/main/docs/sharing.md#capture-a-response-you-request) rebuilds the object to set capture options and can round long decimals.

Submit each form field only once. The tester rejects duplicate JSON keys and unpaired Unicode surrogates in keys, including in nested objects and successful JSON responses. Request values must also contain valid Unicode. The response panel can display an unpaired surrogate in a string value as an escape.

### Saved forms

The browser remembers the server settings. Enter the host and port separately. A base path such as `/gateway` is optional. Paths use slash-separated letters, digits and `._~-`, without queries or credentials.

- Unsaved bodies stay in this tab while you switch operations. Changing destination, clearing forms or reloading discards those edits. **Save this body here** keeps a plain-text copy for the current scheme, host, port, base path and operation. Uncheck it to remove the saved copy. If another tab saves different text, choose whether to replace it or select **Forget saved copy**.
- Changing the destination clears the token and response ID, then loads the matching draft or a fresh example. The tester never saves the token field. Keep secrets out of saved bodies.
- **Review old drafts** displays unscoped drafts as text. **Delete old drafts** removes them. Old drafts never populate a request automatically.
- **Saved forms → Clear saved forms** removes server settings and all tester drafts from this browser. It also clears the token and response ID in this tab. If removal fails, saving stays off for the affected drafts in this tab. The saved copy can reappear after reload. Retry the removal before leaving a shared device.

### Response limits

The response panel distinguishes empty responses, JSON, HTTP errors and event streams. It closes event streams at the headers. Upstream reads have a 90-second deadline and a 2 MiB limit on both wire and decoded data. Error previews stop at 20,000 bytes. Keep private data out of screenshots and public reports.

## Deploy the web tester

**Restrict access before starting the server.** Anyone who can reach the application can send requests from it. The web tester has no user authentication. Keep the capture interface on the local machine.

[Install a specific release](#install-a-specific-release) in the service environment. With that environment active, check the installed version and location.

```sh
python -m pip show openai-api-tester
```

Only continue if the version and environment match the intended deployment. Replace the example hostname with the one visitors use. In a POSIX shell, start the executable from that environment.

```sh
unset OAT_LOCAL_PORT
export ALLOWED_HOSTS=tester.example.org
"${VIRTUAL_ENV:?Activate the service environment}/bin/openai-api-tester"
```

The normal server listens on all IPv4 interfaces on port 9000 when `OAT_LOCAL_PORT` is unset. Use the absolute path to the checked executable for the service command, including `CC_RUN_COMMAND` if applicable.

### Reaching it from another device

Set `ALLOWED_HOSTS` before startup. Use a comma-separated list of hostnames or IPv4 addresses without schemes or ports. Setting the list replaces the default `localhost,127.0.0.1`. For example, to keep local access and allow a workstation name on a private network, use the following setting.

```sh
export ALLOWED_HOSTS=localhost,127.0.0.1,192.168.1.42,workstation.local
```

An unlisted host normally receives `400 Invalid host header`. The server may redirect to the corresponding `www.` hostname if that name is allowed. A reverse proxy must preserve the original `Host` header, including the port when present. The application does not use `X-Forwarded-Host` for this check. Host and origin checks limit which pages can submit a request. They do not identify visitors or restrict outgoing destinations.

## Development

From a checkout, install the locked dependencies and run the development server.

```bash
git clone https://github.com/davlgd/openai-api-tester.git
cd openai-api-tester

uv sync --locked
uv run --locked dev.py
```

To bind the development server to loopback and disable automatic reload, use this command instead in a POSIX shell:

```sh
OAT_LOCAL_PORT=9000 uv run --locked dev.py
```

The editable install also provides the `openai-api-tester` launcher. Run the application and form tests, then exercise the built packages in fresh environments.

```sh
uv run --locked python -m unittest discover -s tests -v
node --test tests/forms.test.mjs tests/capture.test.mjs
uv run --locked python tests/packages.py
```

## TLS configuration

These settings apply to the web tester. The [live command](https://github.com/davlgd/openai-api-tester/blob/main/docs/live.md#make-an-approved-request) always verifies HTTPS certificates with its default trust bundle. It ignores custom trust settings and client certificates.

The web tester verifies outgoing connections by default. You can change the trust store and present a client certificate for mutual TLS.

| Variable | Effect |
| --- | --- |
| `SKIP_TLS_VERIFY` | Only `true` disables verification. The value ignores case and surrounding whitespace. An unrecognized nonempty value logs a warning and keeps verification enabled. |
| `CUSTOM_CA_BUNDLE` | Path to a PEM file or a directory of certificate authorities with hashed links. |
| `CLIENT_CERT_PATH` | Client certificate file. It may also contain its unencrypted key. |
| `CLIENT_KEY_PATH` | Separate unencrypted key, used together with `CLIENT_CERT_PATH`. Unset this variable for a combined file. |

The [host list](#reaching-it-from-another-device) applies independently of these settings. For example, on a restricted instance you can set the following paths before startup.

```sh
export CUSTOM_CA_BUNDLE=/path/to/ca-bundle.pem
export CLIENT_CERT_PATH=/path/to/client-cert.pem
export CLIENT_KEY_PATH=/path/to/client-key.pem
```

When verification is enabled, the server selects the first configured source in this order.

1. `CUSTOM_CA_BUNDLE`
2. `SSL_CERT_FILE`
3. `SSL_CERT_DIR`
4. The default certificate bundle distributed with the client dependencies

A certificate directory needs hashed links. Prepare the directory with `openssl rehash /path/to/certs`. When the server selects `SSL_CERT_DIR`, it must be able to identify at least one directory in the path list. A missing or inaccessible entry does not prevent it from checking later entries.

**Client certificate files.** Use PEM for both the certificate and the unencrypted private key. In `CLIENT_CERT_PATH`, put the client certificate first in the certificate chain, followed by any intermediate certificates in order from its issuer up the chain. The key must match the first certificate. It can be in the same file or in a separate file named by `CLIENT_KEY_PATH`.

**Client certificate errors.** A configuration error stops the request before it is sent. The response panel names settings without exposing server paths. If it reports a missing or inaccessible file, check that the named setting points to a regular file the server can read.

| Message in the panel | What to check |
| --- | --- |
| `CLIENT_KEY_PATH requires CLIENT_CERT_PATH.` | A separate key is configured but the certificate path is unset or empty. Set `CLIENT_CERT_PATH` to the matching certificate. If one file contains both the certificate and the unencrypted key, point `CLIENT_CERT_PATH` to that file and unset `CLIENT_KEY_PATH`. |
| `Could not load the client certificate. Check CLIENT_CERT_PATH.` | Check that the server account can read the certificate file. If it contains no key, set `CLIENT_KEY_PATH` to the matching unencrypted key. For a combined file, check that it includes the matching unencrypted key and run `unset CLIENT_KEY_PATH` before starting the server. An empty value (`CLIENT_KEY_PATH=`) still makes the loader try a separate file. |
| `Could not load the client certificate. Check CLIENT_CERT_PATH and CLIENT_KEY_PATH.` | Both paths are set. Check that the server account can read both files and that the unencrypted private key matches the certificate. |

**All visitors use the instance’s TLS identity.** Anyone with access can choose the destination of an `/api-call` request. Configure a client certificate only when you control access to the instance and trust its users.

Disabling verification also disables peer authentication when using a client certificate. The peer receives the certificate and a handshake proof. The private key remains on the server. An interceptor can read and alter requests and responses, including application tokens. Keep verification enabled when using credentials.

## License

This project is licensed under the Apache License 2.0. See the [LICENSE](https://github.com/davlgd/openai-api-tester/blob/main/LICENSE) file for details.
