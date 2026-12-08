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

The website BFF and private conversation API emit one JSON line per observed
event, including a `request` completion line for each request. The fields are
`event`, `route`, HTTP `status`, elapsed `duration_ms` and `request_id`.
A cancelled request can have a null status if it never started a response.
Route classes are `turn`, `overview`, `session`, `static`, `health` and
`other`. An application may emit several events for a request. Each uses the
final HTTP status and overall elapsed time.

| Event | What the BFF or API observed |
| --- | --- |
| `challenge` | The BFF handled the native public authorization subrequest. |
| `rate_limit` | Admission throttled an already active client or queued source network. |
| `quota` | A BFF session or per-session turn cap was reached. |
| `queue` | A request actually entered a waiting line. |
| `busy` | The request received a capacity rejection (HTTP 429). |
| `degraded` | A turn returned plain search through the degraded path. |
| `redis_health` | The BFF probed the Redis session store or reported it unavailable. |
| `cancel` | The request task was cancelled or the client disconnected before completion. |
| `request` | The application finished handling the request. |

For classified BFF events, an authenticated public source network may appear
as `source`. This is the first 128 bits of an HMAC-SHA256, in hex. Its
process-local key lives in memory for up to 24 hours and is discarded on
expiry or shutdown. A pseudonym can group requests during that key's lifetime.
The API can be joined by request ID. Log lines exclude source addresses, full
paths, query strings, searches, cookies, tokens, authorization and model
inputs or outputs.

Restrict these logs to maintainers and designated incident responders with
approved read access on the service hosts or log collector. Keep 14 days at
most. Configure expiry in the host's log collector or journald retention
policy, including any forwarded copies. Container size-based rotation can
evict logs sooner. Apply the same expiry to incident extracts.

1. Get the approximate UTC time and `X-Request-ID` response header for the
   affected request. The ID contains exactly 32 lowercase hex digits. Treat
   it as a lookup value.
2. Search the restricted BFF and API logs in that time range. For JSON
   messages exported as newline-delimited JSON, filter on the exact value
   with `jq -c --arg id "$request_id" 'select(.request_id == $id)'`.
3. Compare the two services' events, routes, statuses and durations. A BFF
   rejection before forwarding has only a BFF record. At the native entrance,
   challenge and rate-limit rejections can occur before the BFF receives a
   request. Use the relevant ingress records when those are available.

See [CONTRIBUTING.md](CONTRIBUTING.md) for public work items and
[AGENTS.md](AGENTS.md) for agent scope and shared runtime ownership.
