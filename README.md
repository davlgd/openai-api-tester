# OpenAI API Tester

Inspect a recorded response offline or send a request to an OpenAI-compatible API from your browser. The tester supports model discovery, embeddings, Chat Completions and four Responses operations.

[Offline guide](https://github.com/davlgd/openai-api-tester/blob/main/docs/offline.md) · [Roadmap](https://github.com/davlgd/openai-api-tester/blob/main/ROADMAP.md) · [How to report a problem](https://github.com/davlgd/openai-api-tester/blob/main/CONTRIBUTING.md#report-a-problem)

## Installation

Use Python 3.12 or later. Download the wheel and checksum file from [the release](https://github.com/davlgd/openai-api-tester/releases/tag/v0.8.0). In a fresh virtual environment, install the downloaded wheel.

```sh
python -m pip install ./openai_api_tester-0.8.0-py3-none-any.whl
openai-api-tester --version
```

The first install may download dependencies. Stream analysis, comparison and verification work offline after installation. Older package index builds may only include the web interface.

## Inspect a recording

```sh
openai-api-tester sample collision > collision.sse
openai-api-tester inspect collision.sse --at client-input
```

The sample exits with **1**. Event 4 assigns a second item to the index first claimed at event 3. [Read the evidence, export a case and replay it](https://github.com/davlgd/openai-api-tester/blob/main/docs/offline.md).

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

## Using the web tester

Run `openai-api-tester` without arguments. Open `http://localhost:9000`, set the destination, select an operation and review the request before sending. To listen on loopback only, set `OAT_LOCAL_PORT` to an available port such as `9000`. The normal launcher still listens on all interfaces. In development, setting `OAT_LOCAL_PORT` also turns off automatic reload.

### Saved forms

The browser remembers the server settings. Enter the host and port separately. A base path such as `/gateway` is optional. Paths use slash-separated letters, digits and `._~-`, without queries or credentials.

- Unsaved bodies stay in this tab while you switch operations. Changing destination, clearing forms or reloading discards those edits. **Save this body here** keeps a plain-text copy for the current scheme, host, port, base path and operation. Uncheck it to remove the saved copy. If another tab saves different text, choose whether to replace it or select **Forget saved copy**.
- Changing the destination clears the token and response ID, then loads the matching draft or a fresh example. The tester never saves the token field. Keep secrets out of saved bodies.
- **Review old drafts** displays unscoped drafts as text. **Delete old drafts** removes them. Old drafts never populate a request automatically.
- **Saved forms → Clear saved forms** removes server settings and all tester drafts from this browser. It also clears the token and response ID in this tab. If removal fails, saving stays off for the affected drafts in this tab. The saved copy can reappear after reload. Retry the removal before leaving a shared device.

### Response limits

The response panel distinguishes empty responses, JSON, HTTP errors and event streams. It closes event streams at the headers. Upstream reads have a 90-second deadline and a 2 MiB limit on both wire and decoded data. Error previews stop at 20,000 bytes. Keep private data out of screenshots and public reports.

## Deploy on Clever Cloud

Install Clever Tools and create a Python application:

```bash
npm i -g clever-tools
clever login

clever create --type python
```

Set the environment variables:

```bash
clever env set CC_RUN_COMMAND "uvx openai-api-tester"
clever env set ALLOWED_HOSTS "your-app.cleverapps.io"
```

`ALLOWED_HOSTS` is required: the application only answers requests whose `Host` header it lists, and it defaults to `localhost,127.0.0.1`, so a deployed instance returns `400 Invalid host header` until its public domain is set. Give the hostname alone, without a scheme or port, and list every domain the application is served under. Whatever sits in front of the application must pass the public `Host` through unchanged — `X-Forwarded-Host` is not used. Redeploy or restart after changing the value.

Deploy the application:

```bash
clever deploy
clever open
```

### Reaching it from another device

The server listens on all interfaces, so a phone or another machine on the same network can use it — but its `Host` must be listed too, alongside the loopback names you keep for local use:

```bash
export ALLOWED_HOSTS=localhost,127.0.0.1,192.168.1.42,workstation.local
```

## Development

From a checkout, install the locked dependencies and run the development server.

```bash
git clone https://github.com/davlgd/openai-api-tester.git
cd openai-api-tester

uv sync --locked
uv run --locked dev.py
```

The editable install also provides the `openai-api-tester` launcher. Run the application and form tests, then exercise the built packages in fresh environments.

```sh
uv run --locked python -m unittest discover -s tests -v
node --test tests/forms.test.mjs tests/capture.test.mjs
uv run --locked python tests/packages.py
```

## TLS configuration

These settings apply to the web tester. The [live command](https://github.com/davlgd/openai-api-tester/blob/main/docs/live.md#make-an-approved-request) always verifies HTTPS certificates with its default trust bundle. It ignores custom trust settings and client certificates.

Outgoing calls verify TLS certificates against [certifi](https://pypi.org/project/certifi/) by default. Four optional environment variables cover private CAs and mutual TLS:

| Variable | Effect |
|---|---|
| `SKIP_TLS_VERIFY` | `true` (case-insensitive, surrounding spaces ignored) disables certificate verification entirely; anything else is read as `false`, and a value that is neither is logged as invalid |
| `CUSTOM_CA_BUNDLE` | CA bundle used to verify the server: a PEM file, or an OpenSSL hashed directory |
| `CLIENT_CERT_PATH` | Client certificate for mutual TLS |
| `CLIENT_KEY_PATH` | Client key, when it is not already inside the certificate file |

`ALLOWED_HOSTS`, described under [Deploy on Clever Cloud](#deploy-on-clever-cloud), applies whether or not any of these TLS settings are used.

```bash
export ALLOWED_HOSTS=openai.example.com
export CUSTOM_CA_BUNDLE=/path/to/ca-bundle.pem
export CLIENT_CERT_PATH=/path/to/client-cert.pem
export CLIENT_KEY_PATH=/path/to/client-key.pem
```

The CA in use is resolved in this order: `SKIP_TLS_VERIFY`, then `CUSTOM_CA_BUNDLE`, then the standard `SSL_CERT_FILE` and `SSL_CERT_DIR`, then certifi. Directory paths, for `CUSTOM_CA_BUNDLE` as well as `SSL_CERT_DIR`, need OpenSSL's hash links: run `openssl rehash /path/to/certs` first, otherwise verification fails even though the certificates are there. A misconfiguration — a missing file, a path that is not a regular file, a key without its certificate, an encrypted key — is reported in the response panel rather than silently ignored. `CLIENT_CERT_PATH` alone is valid if that file also carries the key; the key itself must not be passphrase-protected.

**These settings are global to the instance, and the application has no authentication.** `/api-call` accepts any destination from anyone who can reach it, so a client certificate configured here is an identity that every visitor can use, against any host they choose. Set `CLIENT_CERT_PATH` only on an instance whose access you control — not on a public deployment.

Network access control is not by itself enough: a page on another site can make a visitor's browser submit a form to an instance that browser can reach, including one bound to loopback. `/api-call` therefore rejects submissions that do not come from the tester's own page, and the application only answers requests whose `Host` header is in `ALLOWED_HOSTS` — which is what stops a hostile domain resolving to this instance from satisfying that same-origin check. Neither authenticates anyone who can open the page themselves.

Disabling verification while a client certificate is configured is allowed, since testing an unverified endpoint is the point of `SKIP_TLS_VERIFY`. Be aware of what it means: the peer is not authenticated, so it receives the certificate and a handshake proof — not the private key, and not a token it could replay elsewhere — while an interceptor can read and alter both the request and its response, including any application tokens they carry.

## License

This project is licensed under the Apache License 2.0. See the [LICENSE](LICENSE) file for details.
