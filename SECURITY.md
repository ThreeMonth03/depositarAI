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

The office VM edge, origin TLS frontend, public edge and APISIX each default
to two 5 MB files with the `json-file` driver. The native web gateway uses
three 5 MB files. Ingress requests and health probes share the rotation
budget. Check the oldest retained entry on each hop for the actual window.

Each BFF or API container uses Docker's `json-file` driver with
`max-size=5m` and `max-file=3`, for a nominal limit of 15 MB (about 14.3 MiB)
per container.
It rotates by size. Budget roughly 7–10 days at an estimated 6,000 records
per container per day and 250 bytes per record including Docker metadata.
This estimate includes the 20-second health probes. Extra traffic, repeated
events and other service output shorten the window. Logs may also outlive
14 days at lower volume.

For an age-based policy, a host administrator must change the logging
driver in the container creation specifications and recreate the containers
in an approved maintenance window. The managed release validates
`json-file` explicitly, so changing the Docker daemon default alone cannot
change these services. In an administrator-managed deployment on systemd,
set both services' Compose `logging.driver` to `journald` and remove the
`json-file` options. In a `journald.conf.d` drop-in under `[Journal]`, set
`MaxRetentionSec=12day` and `MaxFileSec=1day`, then restart
`systemd-journald`. Schedule a daily `journalctl --rotate --vacuum-time=12d`
to leave margin for file rotation and cleanup. This journal policy applies
host-wide. For a strict age limit, monitor the timer and the age of the
oldest entry, or use a host-managed collector with per-record expiration.

Verify the active driver with `docker inspect` and check recent and expired
entries using `journalctl CONTAINER_ID_FULL=<container-id>` and
`--until='14 days ago'`. Include retired container IDs in the check.
Remove retired `json-file` containers through Docker to remove their local
log copies. Apply and verify the same age policy in every forwarding
destination, local log cache and incident extract.

See the [Docker logging drivers](https://docs.docker.com/engine/logging/configure/)
and [journald settings](https://www.freedesktop.org/software/systemd/man/latest/journald.conf.html).

Follow the [request ID lookup in the operations guide](docs/guide/operations.md#public-request-investigation)
on the hosts that handled the affected request.

See [CONTRIBUTING.md](CONTRIBUTING.md) for public work items and
[AGENTS.md](AGENTS.md) for agent scope and shared runtime ownership.
