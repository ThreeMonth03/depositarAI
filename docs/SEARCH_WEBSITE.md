# Search website configuration and HTTP contract

This reference covers the React website, Nginx, and the CPU backend for
frontend (BFF). See the [search guide](guide/using-search.md) for user
instructions, and the [architecture](guide/architecture.md) for components, data flow, and
who does what.

The BFF uses Django REST Framework and ADRF to call the private Conversation
API. The browser has no service key or direct access to the models. Nginx
serves the React files. The BFF serves health checks and `/api/` endpoints.
See the [browser HTTP contract](#browser-http-contract) for request bodies.

## Choose a runtime entry point

| Use | Entry point and prerequisites |
|---|---|
| Private trial of the full product | [Install the site](guide/operations/install.md) on a host with GPUs. |
| Frontend development | Open the website [with example data](../README.md#look-at-it-in-five-minutes), and run the [website tests](#website-tests). |
| Office HTTPS | The [VM edge](guide/operations/office-entry.md) connects to the public entry on the host and follows the active release. |

For repairs, see [Recovery](guide/operations/recovery.md).
The optional [public entry](development/PUBLIC_ACCESS.md) manages visitor
verification and quotas.

## Website tests

From the repository root, run
`make test TESTS=tests/website_backend` to check the website backend and its
configuration, and `make test TESTS=web/tests` to check the pages in a browser.
The other `private-website-*` CI jobs test the built images with
`scripts/ci/web/test-search-web.sh`, which needs Docker. To run a site, [install it](guide/operations/install.md).

## Browser acceptance for the standalone frontend

Run the [standalone browser acceptance launcher](../web/acceptance/run-private-runtime.mjs)
locally or through the frontend's SSH tunnel. It submits one fixed smoke
query, then clears the session. It never retries a model query. This flow
runs separately from fixture CI. Install the locked development packages
in `web/` and prepare Chromium. Check frontend, BFF, and API source revisions
using the private release probe and image records. Use
[data version lookup](#look-up-a-data-version) to compute the version you
expect the browser to show and supply it below.

```sh
cd /absolute/path/to/depositarAI/web
export DEPOSITAR_ACCEPT_PRIVATE_RUNTIME=1
export DEPOSITAR_EXPECT_DATA_VERSION=EXPECTED_PUBLIC_DATA_VERSION
acceptance_parent=$(mktemp -d /absolute/private/browser-XXXXXXXX)
export DEPOSITAR_PRIVATE_RUNTIME_OUTPUT="$acceptance_parent/result"
node acceptance/run-private-runtime.mjs
```

The operator must own the output parent directory, with mode `0700`.
`result` must be absent. The launcher rejects an existing output before
Playwright can clean the directory. Acceptance verifies the data version,
nonempty results, every weaker card after expansion, desktop and mobile
layouts, session clearing, and browser errors. The private output contains
screenshots and the browser acceptance record.

## Website backend configuration

The [technical reference](REFERENCE.md#variables-of-the-website-server) lists the
settings. [WebSettings](../src/depositarai/website_backend/upstream.py) checks
them when the program starts.

The runtime assigns model roles. [LocalPlanner](../src/depositarai/ollama.py)
defines `num_ctx=16384`, `num_predict=2048`, `temperature=0`, and `seed=11`.
The [conversation worker](../src/depositarai/api/conversation/worker.py) specifies
`think=low` and model residency. Change parameters at their owning component
to keep one source of configuration.

## Browser HTTP contract

The [BFF app](../src/depositarai/website_backend/app.py) serves the website API. Website Nginx
exposes BFF endpoints only. Private `POST /v1/turn` and `POST /v1/overview`
use a service key. The website session Bearer token is a separate
credential.

| Request | Input and response |
|---|---|
| `GET /api/access` | Returns access mode, identity, and visitor quota policy. It also names the CKAN site if that isn't depositar. |
| `POST /api/session` | Defaults to a body of `{}`. Returns a temporary `token`, initial `version=0`, `expires_in`, `max_turns`, and capture status. |
| `GET /api/session` | Takes a temporary Bearer token and returns the caller's capture and deletion metadata. The page sends `X-Search-Turn: <version>:<attempt>` to ask what became of a turn. The header can list up to four comma-separated candidates for the same turn. A committed turn returns the result or version only if one candidate matches. A running turn returns 429 `busy`. For an uncommitted turn, the response uses the first candidate and returns `status: "failed"` or 204 with `X-Search-Turn-Status: not_admitted`. |
| `PATCH /api/session` | Takes a temporary Bearer token and accepts only `{"capture":false}`. Reports stop or deletion status and keeps the search session. Available while a turn is running. |
| `POST /api/turn` | Takes a temporary Bearer token and the JSON below. Returns the next `version`, the `result`, and actual `context_used`. A reply with the message code `distress` keeps the `version` and has no `interaction`. |
| `POST /api/overview` | Takes a temporary Bearer token and `{"version":N}`, where N is the latest turn's `version`. Accepts an optional `locale` (`zh-TW` or `en`), which the BFF forwards to the private API. Returns an AI overview of that turn's relevant results. Each turn allows one overview. With no relevant results, a duplicate request, or a stale version, returns `409 overview_unavailable`. `429 busy` permits a retry. The search session stays intact. |
| `DELETE /api/session` | Takes a temporary Bearer token and clears the current search. Send an empty body. |

Access queries with `Accept: application/json; depositar-access=3` return
`trace_policy`. Private entry points also accept `X-Depositar-Access-Version: 3`.
`GET /trace-policy.json` provides the same entry policy without requiring
visitor identity. The policy includes `retention_days` derived from the
server TTL, availability, and the configured deletion email address. See
[the limits for the public entry](development/SEARCH_TRACES.md#limits-for-the-public-entry).

Send `{"capture":true,"notice_version":"search-trace-v3"}` when creating a
new session. If the public source quota is exhausted, capture sessions are
full, or capture is unavailable, `trace.capture_status` returns
`visitor_limit`, `session_limit`, or `unavailable`, respectively, and the
normal conversation flow continues. If the normal session also cannot be
created, the response returns the existing session error with a `trace`
status indicating that capture did not start.

The query in this example is “River water quality observations.”

```json
{"query":"河川水質觀測資料","version":0,"top_k":5,"timezone":"Asia/Taipei"}
```

- `/api/*` rejects query strings and duplicate Origin, Host, Authorization,
  Content-Length, or Content-Type headers. Origin must exactly match
  `WEB_ORIGIN`. Read-only `GET /api/access` and `GET /api/session` can omit it.
  An incorrect Origin is always rejected.
- POST and PATCH require `application/json` and a correct `Content-Length`.
  The BFF rejects Content-Encoding. Bodies are limited to 4,096 bytes and
  read within 5 seconds. Duplicate JSON keys and NaN or Infinity are rejected.
- `query` is one search question of 1–512 characters and must pass query
  character validation. `top_k` is an integer from 1 to 20 and defaults to 5.
  `version` is an integer from 0 to 20. `timezone` is an IANA time zone of
  up to 64 characters and defaults to `Asia/Taipei`. Unknown fields are
  rejected. A request cannot select a model, tool, upstream URL, or
  generation parameters.
- The BFF supplies the current UTC reference time. The response's
  `context_used` contains the actual reference date and time zone. See the
  [generated frontend types](../web/src/generated/public-types.ts) and [private API contract](API.md).

The [generated browser JSON Schema](../web/src/generated/public-schema.json)
describes the website response bodies. Downloads use the displayed public fields.
Search and
recovery responses can include `result.search.data_version`, formatted as
`data-` followed by 24 lowercase hexadecimal characters. Exports use the
same version. The website displays `result.timing_ms.total` in milliseconds.
Phase timings are available from the private API or consented traces.
All ranking fallback reasons use `rerank_fallback`. The website shows
“本輪使用一般搜尋順序” (This turn used the default search order).

Live and recovered turns carry their editing controls in `condition_tools`.
The browser renders system notices from `code` and `params` in the selected
language. For example `{"code":"range_corrected","params":{"start":"2020","end":"2024"}}`
describes a corrected date range. A `text` field carries fallback copy and
free-form catalog answers.

### Look up a data version

Narrow the search by site and the time the report was received. Use private
release records to find the catalog manifest SHA-256 and service key version
for each possible release. In a private environment authorized to read the
matching BFF key file, compute and compare the data version for each candidate
manifest. Use the matching release record to look up the catalog snapshot and
the API and BFF source revisions. Releases with the same key and catalog share
a data version, so use timestamps and deployment records to tell them apart.
After key rotation, match an older data version using the key in use at the
time. Run this with `PYTHONPATH=src python3` in a checkout:

```python
from pathlib import Path

from depositarai.secrets import read_secret
from depositarai.website_backend.public_reply import data_version

print(data_version(manifest_sha256, read_secret(Path(service_key_file))))
```

Set `manifest_sha256` and `service_key_file` to the matching release values.
HMAC-SHA-256 uses the hex-decoded service key and an ASCII message consisting
of `depositar-public-data-v1:` followed by the manifest digest. Keep the first
24 hexadecimal characters of the output. The response omits the data
version if either the manifest or the key is invalid or absent.

Release acceptance and candidate evaluation call
`/_depositar_operator/api/session`, `/_depositar_operator/api/turn`, and
`/_depositar_operator/api/overview` from the private loopback gateway,
the BFF container, or an approved container network. Public and standalone
website entries deny these paths. Operations tools with the service key can
also query private `GET /v1/version` to verify the API version and catalog.

Before adopting a successful response, the browser validates the session,
version, and fields used in the interface at runtime. On a malformed reply,
it leaves the session and version intact and skips rendering the result.
It accepts unused response fields for additive compatibility. The API
performs full business validation.

## Session state and error handling

On the site, [sessions](../src/depositarai/website_backend/redis_sessions.py) live in
Redis and survive a restart of the website server. Without a Redis host, as in
tests, they live [in memory](../src/depositarai/website_backend/sessions.py) and a
restart clears them. They expire after 30 minutes regardless of follow-ups and
allow up to 20 turns. The site holds up to 1,000 sessions. With entry identity enabled,
each owner can have two sessions. A third one ends the oldest of the two that has no
running search, because a page that was loaded again can't reach its old session. If both
are running, the website refuses with 429 `session_busy`. A search that the visitor
shares with us stays until its record is deleted. Anonymous access allows up to
20 sessions per source network, and a visitor's new session never ends those of others.
State holds search conditions such as topic, time, and formats. The session also keeps
the message of the last search, so that “載入更多結果” (Load more results) follows the
same rules.
The frontend keeps conversations and results in page memory alone.
Refreshing the page starts a new search.

On the site, the last reply is kept beside its session, so that a page that lost its
connection can ask for it: 10 minutes at most, up to 128 KiB, and only the last 128
replies of all visitors. Only the same session gets it, and it is deleted with the
session. If it can't be kept, the search succeeds all the same, and a page that asks for
it later learns only that the search finished.

[`useSearchSession`](../web/src/search/session.ts) manages browser access
confirmation, search messages, session versions, expiration, and reset.
The interface renders state and conversation messages. Expiration clears the
search and its reference time. Late successes or failures from previous
requests can neither change the current state nor trigger retries.

Each turn sends the previous response's `version`. Concurrent or stale
requests cannot overwrite newer state. A normal reply advances the version
even for a rejection or clarification. A rejection leaves existing conditions
intact. A 503 or upstream failure commits neither conditions nor a version.
Neither does the help for a person in distress, so the next turn sends the
same version again. A new search deletes the old session, and periodic cleanup
removes expired sessions.

When the last typed message names suicide or self-harm and gets another reply or
an error, the page adds one line above it with the same phone numbers. The line
moves with the results when the visitor changes a filter or loads more, and goes
away with the next message about something else. A screen reader reads it once,
before the results. The list of terms is `SUBJECT` in
[`help-lines.tsx`](../web/src/help-lines.tsx). The page decides this alone:
nothing changes in the request, the search or the records.

| HTTP status or condition | Client behavior |
|---|---|
| `/api/access` returns 401 | Shows “暫時無法確認使用狀態” (Unable to verify access right now) and offers “重新確認” (Check again). |
| Search returns 401, 409, or 410 | Reports that the search expired or is out of sync and asks the user to start a new search. The question stays in the box. |
| 429 `busy` | Retries automatically after `Retry-After` plus bounded jitter. Each retry is a new attempt, and the public entry refunds the busy request's quota charge. |
| Other 429 | For session capacity, `session_busy`, rate, or quota limits, shows the cause and lets the user retry later. |
| 400, 411, 413, 415, or 422 | Correct the request format, length, fields, or time zone. |
| Private search disconnects or returns 502 or 503 without an error code | Shows reconnection status and checks the original turn and attempt. It fetches a committed result. If the server confirms the request was never admitted, it can retry within about 10 seconds. Starting with the first turn, retries use bounded exponential backoff and jitter. After resubmission, use the normal search deadline and keep reconciling the original attempt on another disconnect. If the BFF still reports a running turn, keep polling read-only after the retry deadline. |
| 503 `upstream_unavailable` | Keeps existing conditions and offers a manual retry. |
| 409 `attempt_capacity` | The attempt record for this turn is full. A manual submission can retry once in the older format. Existing attempts retain duplicate protection. |
| Public search disconnects, times out, or gets 502, 503 `service_unavailable`, or 504 | Shows reconnection status and asks for the reply of the original attempt for up to 10 minutes, at most every 5 seconds while the site can't be reached. It never sends the search again. If the search didn't arrive, or its reply is gone, the question goes back in the box. |
| Maintenance mode, quota, or rate limit | Shows the error and waits for the user to act. |
| Retries exhausted or outcome unknown | A manual retry with a new attempt is available if the turn is confirmed uncommitted. If the outcome remains unknown, start a new search. The question stays in the box in both cases. |

The [frontend error policy](../web/src/api/errors.ts) automatically retries
`busy` for search and AI overviews in every mode. Near the wait deadline,
it reduces added jitter to leave time for the server-specified wait.
The public entry counts each search that it receives, so the page of a public
search only asks for the reply and leaves sending again to the visitor. It uses
`X-Search-Turn: <version>:<attempt>`, for which the BFF keeps no list of attempts.
If a browser closes its connection, as “停止等待” (Stop waiting) does, the BFF
stops the search, and there is no reply to ask for.

Private search POSTs that support reconnection use
`X-Search-Turn: v2:<version>:<attempt>`. The BFF records the attempt
atomically when it takes execution ownership. If the upstream returns
`busy`, the BFF removes that attempt when it releases ownership, provided it
still owns the turn. It retains other started or uncertain attempts until
commit, reset, or expiry.

If an older BFF rejects the v2 header, the initial submission can fall back
to the older format. Later requests for that submission only check its result.
A 204 from the older BFF lacks the never-admitted header, so the browser
offers only manual retry. For a POST in the older format, the browser keeps
the actual attempt even if a newer BFF's reconciliation includes that header.
A read-only check reconciles the current attempt and up to three recent
unconfirmed attempts in one request with a 10-second deadline. If an older
BFF rejects the candidate list, the browser checks them individually within
the same 10-second budget.

The BFF limits concurrent open upstream requests. The private API's bounded
queue determines execution order. See [search capacity](development/SEARCH_CAPACITY.md)
for who waits and for how long. The BFF's total upstream
deadline is 125 seconds and its response limit is 256 KiB. Nginx waits up to
130 seconds and the browser deadline is 135 seconds. Account for turns with
an uncertain outcome before reducing outer deadlines.

## Rendering, resources, and maintenance

The website renders dataset text as plain text. It accepts links under
`https://data.depositar.io/dataset/` and rejects credentials and nondefault
ports. CSP restricts scripts and connections to the same origin and blocks
embedding. The website also sets `no-store`, `nosniff`, and `no-referrer`
and disables permissions such as geolocation. Inline styles are allowed.
Nginx accepts GET and HEAD for static files and serves the correct MIME type.
Missing files return 404 and unsupported methods return 405. Unknown
`/api/` paths never fall through to the home page, and Nginx hides dotfiles
and paths outside the static root.
[Nginx configuration](../deploy/config/web-nginx/website.conf) blocks `/v1/`
and limits request size. APISIX manages public rates and quotas. Access
logs contain only request ID, method, status, and duration. Uvicorn access
logs are disabled. Keep IP addresses, input, URL arguments, Authorization,
and session tokens out of new logging.

| Website service | GPU | CPU limit | RAM limit |
|---|---:|---:|---:|
| Django BFF | 0 | 1 core | 512 MiB |
| Website Nginx and React static files | 0 | 0.5 cores | 64 MiB |

These are the limits in the k3s chart. The backend runtime manages model and
retrieval resources. The website excludes arbitrary
tools and SQL, questions over PDF or CSV file contents, and spatial
distance filtering. OpenSearch applies time and format conditions before
selecting candidates. The private API returns `filter_scope` as
`index_prefilter` or `none`. Results can retain records with unconfirmed
metadata. An empty candidate set does not rule out matches elsewhere in
the catalog. See the [private API contract](API.md).

After changing the website, run `make test TESTS=tests/website_backend` for the
HTTP contract and backend, and the `web-static` lane for formatting and build.
CI runs the browser flows through Nginx, the BFF, and the API. Assess model
quality separately with real model runs. See the [search guide](guide/using-search.md)
for scope and dates and the [interaction design](SEARCH_WEBSITE_UX.md) for
website behavior.
