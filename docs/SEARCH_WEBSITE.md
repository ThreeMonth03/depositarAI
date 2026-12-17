# Search website configuration and HTTP contract

This reference covers the React website, Nginx, and the CPU backend for
frontend (BFF). See the [search guide](guide/using-search.md) for user
instructions, the [architecture](guide/architecture.md) for components and
data flow, and the [private runtime](development/PRIVATE_RUNTIME.md) for
catalog, model, and service responsibilities.

The BFF uses Django REST Framework and ADRF to call the private Conversation
API. The browser has no service key or direct access to the models. Nginx
serves the React files. The BFF serves health checks and `/api/` endpoints.
See the [browser HTTP contract](#browser-http-contract) for request bodies.

## Choose a runtime entry point

| Use | Entry point and prerequisites |
|---|---|
| Private trial of the full product | Prepare the host, GPU, models, and product configuration. Follow the [operations guide](guide/operations.md) and run `up-private` to prepare the catalog and activate the private loopback entry. |
| Standalone CPU frontend for development | `bash scripts/search-web.sh up` builds the BFF and Nginx and connects them to an operator-approved HTTPS Conversation API. The entry binds to loopback. |
| Office HTTPS | The [VM edge](guide/operations.md#office-edge-tls) connects to the public entry on the host and follows the active release. |
| Lab HTTP trial | `SEARCH_WEB_MODE=intranet-http bash scripts/search-web.sh up` uses a separate project, an RFC1918 address, a dedicated port, and an explicit list of allowed lab CIDRs. |

The staged commands support diagnosis and manual operation. See the
[product CLI reference](development/PRODUCT_LIFECYCLE.md) for prerequisites.
The optional [public entry](development/PUBLIC_ACCESS.md) manages visitor
verification and quotas.

## Standalone CPU frontend for development

Use this mode to run the website separately from the test upstream. The
development host needs Docker Compose, a committed and reviewed source
revision, and access to a private HTTPS Conversation API. The API must
serve `/v1/turn`, accept the corresponding service key, and present a TLS
certificate trusted by the frontend container. Host or network
administrators approve VPN or private routing and ACLs. They also manage
firewall and outer TLS configuration.

Copy the [frontend template](../deploy/env/.env.search-web.example) to a
private file outside Git. Set the required fields below and provide a private
CA as needed. The default configuration file is `.env.search-web` at the
checkout root. Use `SEARCH_WEB_ENV_FILE` to select a different file.

| Field | Value |
|---|---|
| `WEB_UID`, `WEB_GID` | Numeric non-root UID and GID for the frontend. The user must be able to read the service key. |
| `WEB_API_KEY_FILE` | Absolute path to an existing private service key file. Mount it read-only in the BFF. |
| `WEB_ORIGIN` | Exact browser origin. For an SSH tunnel, use the local loopback URL with the forwarded port. |
| `WEB_UPSTREAM` | Operator-approved HTTPS API origin, for example `https://api.example.test`. Omit the path, credentials, query, and fragment. |
| `WEB_UPSTREAM_CA_FILE` | Optional absolute path to a private issuer's PEM CA certificate or bundle. Omit it or leave it empty to use the public trust store. Supply only the public certificate. |

This mode needs no API env file, catalog bundle, model paths, or GPU
configuration. It allocates no GPU and starts only the frontend services.

```sh
cd /absolute/path/to/depositarAI
cp deploy/env/.env.search-web.example /absolute/path/private/search-web.env
chmod 600 /absolute/path/private/search-web.env
# Set the fields above and make the private service key readable by the BFF.
export SEARCH_WEB_ENV_FILE=/absolute/path/private/search-web.env
bash scripts/search-web.sh config
bash scripts/search-web.sh up
bash scripts/search-web.sh status
```

The file supplies these settings. Environment variables with the same names
do not override it. The [launcher](../scripts/search-web.sh) renders Compose
and rejects non-HTTPS upstreams, extra backends, and unsafe mounts. It then
uses `git archive HEAD` to build two versioned frontend images. The Nginx image
contains the React build. The Django BFF image contains only the website API.
Build both from the same Git revision and start them with the same Compose
configuration. Update or roll back both together. A BFF restart clears
in-memory sessions, so users must start a new search. Nginx alone publishes
the template's loopback listener. The upstream client verifies TLS, rejects
redirects, and ignores environment proxy settings.

Run `up` to update the website. It builds both images at the same revision,
pauses the entry point, recreates the BFF and Nginx, and waits for API and home
page health checks. The entry is briefly unavailable. To roll back, select
the previous verified commit and rerun `up` with the original settings.
Keep the old images until troubleshooting is complete. This procedure updates
the website independently of the private API, models, and indexes.

The product deployment manages the private API. For a contract change, pause
external access, update the API and matching BFF, verify search, and restore
access. Rollbacks also require a matching API and BFF. The BFF rejects
incompatible upstream replies with 503.

If the private HTTPS API uses a private CA, add this setting.

```dotenv
WEB_UPSTREAM_CA_FILE=/absolute/path/private/search-web/upstream-ca.pem
```

The launcher adds the private CA to Compose and mounts the existing file
read-only at `/run/certs/upstream-ca.pem`. The image contains no copy of the
certificate. The BFF adds the private CA to the public trust store with an
explicit SSLContext and always verifies the certificate chain and upstream
hostname. A missing, unreadable, or invalid PEM file prevents startup.
`SSL_CERT_FILE`, `SSL_CERT_DIR`, and `HTTPS_PROXY` do not override the CA
setting. The CA file must be readable by `WEB_UID`. That UID must own the
service key file, with mode `0400` or `0600`. Restart the BFF after changing
the CA to load the new certificates.

For example, if the deployment account uses UID and GID `1003`, set
`WEB_UID=1003` and `WEB_GID=1003` and ensure that UID `1003` owns the service
key. A successful container `/healthz` confirms the website process is
available. Run a real search to verify private API TLS, the key, and model
connectivity.

Open an SSH tunnel from your computer. Set `frontend_port` to the loopback
port published by the frontend, and replace `user@server` with your SSH
destination.

```sh
ssh -N -o ExitOnForwardFailure=yes \
  -L "127.0.0.1:${frontend_port}:127.0.0.1:${frontend_port}" user@server
```

For a jump host, add `-J user@jump-host`. Open
`http://127.0.0.1:<frontend_port>` in the browser, substituting the forwarded
port. Use that exact origin in `WEB_ORIGIN`. The name `localhost` would have
a different origin. Users on the server can still access its loopback
listener. If you use an outer HTTPS entry, set `WEB_ORIGIN` to that origin
and manage the reverse proxy separately.

Stop the frontend with the same configuration file.

```sh
bash scripts/search-web.sh down
```

This removes the frontend project's containers and its own network. The
backend API and data follow their own lifecycle. The launcher deploys only
the CPU frontend and takes no `local`, `filtered`, or `remote` mode parameter.

## Lab HTTP entry

Use this mode for trials on an approved network. Browser traffic uses
unencrypted HTTP and needs no certificate. The BFF uses verified HTTPS for
the test upstream. The entry uses the same two CPU containers under the
`depositar-search-intranet` project, with separate settings and resources
from `depositar-search-web`. Existing Apache instances, other websites, host
firewalls, and DNS require no changes.

Use Docker Compose 2.24.4 or later. Confirm that the designated private
address on the development host is reachable from the lab and that the
dedicated port is free. Choose a port separate from standard web services
and existing demos. Copy the [intranet template](../deploy/env/.env.search-web-intranet.example)
to a private directory outside Git.

```sh
mkdir -m 700 /absolute/path/private/intranet
cp deploy/env/.env.search-web-intranet.example /absolute/path/private/intranet/web.env
chmod 600 /absolute/path/private/intranet/web.env
```

Set the UID, GID, service key, HTTPS upstream, and optional CA as above.
Also set these fields.

| Field | Value |
|---|---|
| `WEB_BIND_IP` | An existing RFC1918 IPv4 address on the VM. The entry binds only to that address. |
| `WEB_PORT` | An unused dedicated port in the range 1024–65535. |
| `WEB_ORIGIN` | Exact HTTP origin combining `WEB_BIND_IP` and `WEB_PORT`. |
| `WEB_ALLOWED_CIDRS` | Administrator-approved RFC1918 IPv4 source CIDRs, separated by commas. |
| `WEB_ACCESS_FILE` | Absolute path to `intranet-allow.conf` in an existing private directory. |

```sh
export SEARCH_WEB_MODE=intranet-http
export SEARCH_WEB_ENV_FILE=/absolute/path/private/intranet/web.env
bash scripts/search-web.sh config
bash scripts/search-web.sh up
bash scripts/search-web.sh status
# Use the same mode and env file to roll back this entry by itself.
bash scripts/search-web.sh down
```

`config` and `up` validate the full Compose configuration before writing
Nginx rules. The rules allow only the approved sources and make a loopback
exception for health checks inside the container. The nonsecret CIDR file
uses mode `0444` so non-root containers with different UIDs can read it.
The current account must own its parent directory, with mode `0700`. All
ancestors must belong to root or the current account. Ordinary ancestors
must forbid group and other writes. A sticky ancestor with a trusted owner
may contain a child directory owned by a trusted account. Symlinks, special
files, hardlinks, and invalid ownership or permissions prevent policy
generation and validation. Correct existing permissions separately.

`up` revalidates the policy read-only after the build and before creating
containers. Native frontend deployments and rollbacks also check at the
`stop` and `up` boundaries. `up` aborts if the policy fails verification.
An atomic host file replacement does not reload a running Nginx instance.
Identical policies leave the file intact. Deploy changed policies normally
and verify the content inside the container.

Run this flow from the Docker host against a trusted local daemon. Keep
the paths protected throughout deployment. The host check applies only to
its view of the paths and cannot authenticate a remote daemon or different
mount or UID mapping. The current account, root, and host and storage
administrators are trusted. Verification depends on storage enforcing Linux
POSIX permissions, ACL masks, and sticky bit semantics. A later read of a
mounted file cannot establish what was exposed before startup or whether
Nginx reloaded the policy.

The rules use the direct TCP peer address and ignore `X-Forwarded-For` from
browsers. If network equipment rewrites the source, verify the actual route
before configuring the allowlist. Keep Docker subnets and blanket allow
rules out of it. Rerun `up` after changing a CIDR to reload the rules.

Only this Compose override enables `WEB_ACCESS_MODE=intranet-http`. Other
entries follow the existing HTTP loopback or HTTPS rules. The BFF always
requires an exact Origin match when checking the header. Frontend message
IDs work without HTTPS-only browser APIs. Search tokens use the same
generation mechanism.

For acceptance, open the exact `WEB_ORIGIN` from a lab computer and verify
the home page, first query, follow-up, and reset. Confirm denial from an
unapproved source and compare the old site's URL and container identity.
A healthy container only verifies the process. Test lab reachability and
search separately. Connect the new BFF only to an active API with the same
contract version, using a verified compatible source revision.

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

[WebSettings](../search/web/upstream.py) validates the settings. The product
lifecycle supplies them for a managed release. Compose supplies them for a
standalone frontend.

| Setting | Contract |
|---|---|
| `WEB_ORIGIN` | Exact origin without credentials, path, query, or fragment. Outer entries may use HTTPS. By default, HTTP accepts only `127.0.0.1`. Explicit `intranet-http` mode also accepts an approved RFC1918 IPv4 address and dedicated port. |
| `WEB_UPSTREAM` | Fixed private API origin without path, credentials, query, or fragment. HTTPS is required except for the exact Conversation API service origin on its shared Docker network. |
| `WEB_UPSTREAM_CA_FILE` | Optional absolute CA file path inside the container, for HTTPS upstreams only. The standalone launcher sets it to `/run/certs/upstream-ca.pem`. |
| `/run/secrets/api_key` | BFF service key for `/v1/turn`, mounted read-only from `WEB_API_KEY_FILE` in the standalone deployment. Follow [private key file validation](../search/secrets.py). Keep the key on the backend. |
| `SOURCE_REVISION` | The launcher and image record the BFF source revision for private release probes. |
| `WEB_EDGE_SECRET_FILE` | Optional public entry identity verification. When enabled, verify the entry subject and edge key and bind the session to the visitor identity. The public entry flow manages this setting. |

The runtime assigns model roles. [LocalPlanner](../search/planning/model.py)
defines `num_ctx=16384`, `num_predict=2048`, `temperature=0`, and `seed=11`.
The [conversation worker](../search/api/conversation/worker.py) specifies
`think=low` and model residency. Change parameters at their owning component
to keep one source of configuration.

## Browser HTTP contract

The [BFF app](../search/web/app.py) serves the website API. Website Nginx
exposes BFF endpoints only. Private `POST /v1/turn` and `POST /v1/overview`
use a service key. The website session Bearer token is a separate
credential.

| Request | Input and response |
|---|---|
| `GET /api/access` | Returns access mode, identity, and visitor quota policy. |
| `POST /api/session` | Defaults to a body of `{}`. Returns a temporary `token`, initial `version=0`, `expires_in`, `max_turns`, and capture status. |
| `GET /api/session` | Takes a temporary Bearer token and returns the caller's capture and deletion metadata. Private search uses `X-Search-Turn: <version>:<attempt>` to reconcile the original turn. The header can list up to four comma-separated candidates for the same turn. A committed turn returns the result or version only if one candidate matches. A running turn returns 429 `busy`. For an uncommitted turn, the response uses the first candidate and returns `status: "failed"` or 204 with `X-Search-Turn-Status: not_admitted`. |
| `PATCH /api/session` | Takes a temporary Bearer token and accepts only `{"capture":false}`. Reports stop or deletion status and keeps the search session. Available while a turn is running. |
| `POST /api/turn` | Takes a temporary Bearer token and the JSON below. Returns the next `version`, the `result`, and actual `context_used`. |
| `POST /api/overview` | Takes a temporary Bearer token and `{"version":N}`, where N is the latest turn's `version`. Accepts an optional `locale` (`zh-TW` or `en`), which the BFF forwards to the private API. Returns an AI overview of that turn's relevant results. Each turn allows one overview. With no relevant results, a duplicate request, or a stale version, returns `409 overview_unavailable`. `429 busy` permits a retry. The search session stays intact. |
| `DELETE /api/session` | Takes a temporary Bearer token and clears the current search. Send an empty body. |

Access queries with `Accept: application/json; depositar-access=3` return
`trace_policy`. Private entry points also accept `X-Depositar-Access-Version: 3`.
`GET /trace-policy.json` provides the same entry policy without requiring
visitor identity. The policy includes `retention_days` derived from the
server TTL, availability, and the configured deletion email address. See
[public entry quotas](development/SEARCH_TRACES.md#%E5%85%AC%E9%96%8B%E5%85%A5%E5%8F%A3%E9%A1%8D%E5%BA%A6) for configuration.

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
time.

```python
from pathlib import Path

from search.secrets import read_secret
from search.web.public_reply import data_version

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

[Sessions](../search/web/sessions.py) live in memory. By default, they
expire after 30 minutes regardless of follow-ups and allow up to 20 turns.
Each BFF process can hold up to 1,000 sessions. With entry identity enabled,
each owner can have two sessions. Anonymous access allows up to 20 sessions
per source network. State holds search conditions such as topic, time, and
formats, plus up to one pending clarification. A BFF restart clears it.
The frontend keeps conversations and results in page memory alone.
Refreshing the page starts a new search.

[`useSearchSession`](../web/src/search/session.ts) manages browser access
confirmation, search messages, session versions, expiration, and reset.
The interface renders state and conversation messages. Expiration clears the
search and its reference time. Late successes or failures from previous
requests can neither change the current state nor trigger retries.

Each turn sends the previous response's `version`. Concurrent or stale
requests cannot overwrite newer state. A normal reply advances the version
even for a rejection or clarification. A rejection leaves existing conditions
intact. A 503 or upstream failure commits neither conditions nor a version.
A new search deletes the old session, and periodic cleanup removes expired
sessions.

| HTTP status or condition | Client behavior |
|---|---|
| `/api/access` returns 401 | Shows “暫時無法確認使用狀態” (Unable to verify access right now) and offers “重新確認” (Check again). |
| Search returns 401, 409, or 410 | Reports that the search expired or is out of sync and asks the user to start a new search. |
| 429 `busy` | Retries automatically after `Retry-After` plus bounded jitter. Private search uses a new attempt, and the public entry refunds the busy request's quota charge. |
| Other 429 | For session capacity, `session_busy`, rate, or quota limits, shows the cause and lets the user retry later. |
| 400, 411, 413, 415, or 422 | Correct the request format, length, fields, or time zone. |
| Private search disconnects or returns 502 or 503 without an error code | Shows reconnection status and checks the original turn and attempt. It fetches a committed result. If the server confirms the request was never admitted, it can retry within about 10 seconds. Starting with the first turn, retries use bounded exponential backoff and jitter. After resubmission, use the normal search deadline and keep reconciling the original attempt on another disconnect. If the BFF still reports a running turn, keep polling read-only after the retry deadline. |
| 503 `upstream_unavailable` | Keeps existing conditions and offers a manual retry. |
| 409 `attempt_capacity` | The attempt record for this turn is full. A manual submission can retry once in the older format. Existing attempts retain duplicate protection. |
| Maintenance mode, quota, or rate limit | Shows the error and waits for the user to act. |
| Retries exhausted or outcome unknown | A manual retry with a new attempt is available if the turn is confirmed uncommitted. If the outcome remains unknown, start a new search. |

The [frontend error policy](../web/src/api/errors.ts) automatically retries
`busy` for search and AI overviews in every mode. Near the wait deadline,
it reduces added jitter to leave time for the server-specified wait.
The public entry reserves quota per HTTP request, so public searches
require manual action after a disconnect, 502, or 503.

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
for capacity, identity keys, and retry limits. The BFF's total upstream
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

| Standalone frontend service | GPU | CPU limit | RAM limit |
|---|---:|---:|---:|
| Django BFF | 0 | 1 core | 512 MiB |
| Website Nginx and React static files | 0 | 0.5 cores | 64 MiB |

These are the frontend Compose container limits. The backend runtime
manages model and retrieval resources. The website excludes arbitrary
tools and SQL, questions over PDF or CSV file contents, and spatial
distance filtering. OpenSearch applies time and format conditions before
selecting candidates. The private API returns `filter_scope` as
`index_prefilter` or `none`. Results can retain records with unconfirmed
metadata. An empty candidate set does not rule out matches elsewhere in
the catalog. See the [private API contract](API.md).

After changing the website, run `make test-web` for the HTTP contract,
backend, formatting, build, and browser flows through Nginx, the BFF, and
the API. By default it runs all website suites. Assess model quality
separately with real model runs. See the [search guide](guide/using-search.md)
for scope and dates and the [interaction design](SEARCH_WEBSITE_UX.md) for
website behavior.
