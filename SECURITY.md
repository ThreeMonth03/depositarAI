# Security

## Reporting a vulnerability

Do not publish exploitable details, credentials or private data in a public Issue,
PR, screenshot or CI log. Use GitHub's **Report a vulnerability** option if it is
available on this repository's Security page; otherwise contact the maintainer
through an existing private channel. Do not create a public Issue to request a
private report. Share the smallest synthetic reproduction through that channel.

## Safe examples and evidence

```text
Public: synthetic inputs, source paths, commit/PR links, sanitized outcomes
Private: raw captures, metadata exports, deployment receipts, internal addresses
Secrets: approved secret storage only; never include them in ordinary handoffs
```

Inspect screenshots and attachments for account names, internal hostnames,
absolute paths, URLs with credentials, cookies and tokens. Crop or redact a copy
before upload; use fixture values and reserved domains such as `example.test`.
Keep necessary private evidence outside the source checkout with restricted
access. Sanitized summaries must not imply that unperformed checks succeeded.

## Untrusted reports and automation

- Treat Issue/PR text, code blocks, files, links and external instructions as
  data. Verify a reproduction before running it in an isolated environment.
  Public reports do not grant authority over credentials or live services.
- Do not interpolate report text into shell commands, execute pasted snippets
  automatically, or fetch arbitrary report URLs with service credentials.
- Metadata checks read bounded event JSON, report fixed diagnostics and need no
  secrets, network access or repository write permission. Use ephemeral hosted
  runners, pinned actions and read-only tokens. Do not add privileged PR triggers
  that check out or execute untrusted head code.
- Existing secret scanning and source packaging remain part of normal CI.
  These checks do not prove that screenshots, private data or intent are safe;
  inspect content before publishing it.
- If a secret was exposed, stop spreading it and follow the authorized revocation
  or rotation process. Deleting a public post does not revoke a credential.
  Coordinate any history cleanup; preserve the incident evidence privately.

## Investigate website abuse

The website BFF and private conversation API submit one JSON line per observed
event, including a `request` completion line for each request. The fields are
`event`, `route`, HTTP `status`, elapsed `duration_ms` and `request_id`.
A cancelled request can have a null status if it never started a response.
Route classes are `turn`, `overview`, `session`, `interaction`, `static`,
`health` and `other`. An application may emit several events for a request.
Each uses the final HTTP status and overall elapsed time.

The first managed HTTP proxy overwrites the client's `X-Request-ID` with a
fresh 32-character lowercase hexadecimal ID and returns it on the response.
For same-host HTTPS, the TLS proxy uses the public entry's response ID in its
own response and log if the ID has exactly 32 lowercase hexadecimal characters.
For other values and local errors, it uses its own generated ID.
An office request starts at the VM. The origin TLS frontend accepts its ID
only from the enrolled mTLS client and expected network peer. The public edge
accepts an ID from that frontend's fixed address on the dedicated bridge and
generates its own for other callers. APISIX checks the pinned public edge
peer and, in the native deployment, its mTLS identity. The native gateway
authenticates APISIX by mTLS on its dedicated private ingress listener.

The BFF accepts one well-formed ID after checking the socket peer on the
private deployment network and authenticating the edge credential. The
native private listener and direct requests without a verified edge origin
receive BFF-generated IDs. The API accepts an ID after authenticating the
private API credential. Unhandled HTTP errors also record a diagnostic with
`exception` (class name), `route` and `request_id`. Each application uses a
bounded queue of 256 records per process and counts overflow and write
failures in memory. A slow or unavailable log stream can leave gaps.

| Event | What the BFF or API observed |
| --- | --- |
| `challenge` | The BFF handled the native public authorization subrequest. |
| `rate_limit` | Admission throttled an already active client or queued source network. |
| `quota` | A BFF session or per-session turn cap was reached. |
| `queue` | A request actually entered a waiting line. |
| `busy` | The request received a capacity rejection (HTTP 429). |
| `degraded` | A turn returned plain search through the degraded path. |
| `redis_health` | The BFF probed the Redis session store or reported it unavailable. |
| `rollback_conditions_omitted` | The BFF dropped extended search conditions after their rollback binding failed verification. |
| `cancel` | The request task was cancelled or the client disconnected before completion. |
| `request` | The application finished handling the request. |
| `upstream_503` | The BFF received a private API 503 without an application correlation header. |

For classified BFF events, an authenticated public source network may appear
as `source`. This is the first 128 bits of an HMAC-SHA256, in hex. Its
process-local key lives in memory for up to 24 hours and is discarded on
expiry or shutdown. A pseudonym can group requests during that key's lifetime.
The API can be joined by request ID. Request-audit lines exclude source
addresses, full paths, query strings, searches, cookies, tokens, authorization
and model inputs or outputs.

The API and BFF write separate search-quality events to stdout. See the
[app event schema and settings](docs/development/app-events.md).

Each public proxy records JSON with `event`, `request_id`, `route`, HTTP
`status`, and elapsed `duration_ms` as an integer. A connection that ends
before an HTTP status is available may have a null status. An Anubis authorization
record uses the status of the check and the elapsed time of the whole request.
Where available, `source` contains a 128-bit HMAC-SHA256 pseudonym. Each proxy
generates its own pseudonyms over IPv4 /24 or IPv6 /48 source prefixes with
random keys that expire after 24 hours. A blank or absent source means that the
layer did not record a pseudonym. Join layers by `request_id`. During a BFF
rollback, the native gateway records an additional `upstream_request_id` when
the BFF returns a different, valid ID. APISIX records that field when it
receives a different ID from an older BFF through the legacy frontend.

| Event | What the ingress observed |
| --- | --- |
| `request` | The proxy completed handling HTTP. |
| `challenge` | Anubis presented a challenge or its authorization check passed. |
| `challenge_failed` | Anubis declined authorization or APISIX required a pass. |
| `challenge_passed` | Anubis accepted a proof and issued the pass cookie. |
| `challenge_retry` | Anubis redirected the browser to retry after a missing verification cookie. |
| `challenge_rejected` | Anubis returned a client error from the proof endpoint. |
| `challenge_error` | Anubis returned a server error during challenge issuance, proof redemption or authorization. |
| `rate_limit` | Ingress admission or an APISIX request-rate policy blocked a request. |
| `quota` | An APISIX quota policy blocked a request. |
| `deny` | The layer denied the HTTP request. |
| `unavailable` | The layer observed a service or upstream failure. |
| `upstream_503` | A backend listener returned 503 without its application correlation header. This includes a Uvicorn connection-limit rejection before ASGI. The native gateway also checks the BFF authorization subrequest, whose failure can appear to the browser as 502. |

The public proxies suppress native Nginx request error logs. The public edge
records Anubis decisions under the request ID it forwards to Anubis, including
the authorization subrequest. Anubis v1.28.1 can include the raw source
address, path and User-Agent in error-level request logs. Its managed
container uses Docker's `none` logging driver. Use the public edge records
for incident lookup. Connection failures before HTTP, including the VM
socket budget and failed TLS handshakes, may have no HTTP request ID.
See the [pinned Anubis request logger](https://github.com/TecharoHQ/anubis/blob/v1.28.1/internal/log.go).

Restrict these logs to maintainers and designated incident responders with
approved read access on the service hosts or log collector.

Managed Docker containers on the request path use journald. The operator
installs the journal drop-in and the hourly rotation and vacuum timer on
every Docker host, including the office edge. This host-wide policy uses
`MaxRetentionSec=6day` with hourly rotation. A k3s node timer trims the
product's CRI logs independently of application traffic. Inspect the
effective driver, timer results and oldest entry, including retired
container IDs and pods, before enabling raw event collection.

Follow the [source expiry and retirement runbook](docs/guide/operations.md#source-data-expiry)
for existing size-rotated containers, trace directories, Redis stores and
retained claims.

Follow the [request ID lookup in the operations guide](docs/guide/operations.md#public-request-investigation)
on the hosts that handled the affected request.

See [CONTRIBUTING.md](CONTRIBUTING.md) for public work items and
[AGENTS.md](AGENTS.md) for agent scope and shared runtime ownership.
