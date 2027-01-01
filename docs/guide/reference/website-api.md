# The requests of the website

This page is for you if you want to search on your own site from a program, or if you change the
page. The browser talks to the website server, not to the [search API](api.md). This server keeps
the conversation, so the browser sends only a token and a number:

| Request | What it does |
| --- | --- |
| `GET /api/access` | Confirms access with `access_verified` and gives the limits. It checks no quota. |
| `POST /api/session` | Starts a conversation and returns a `token` |
| `POST /api/turn` | Searches, or changes one condition |
| `POST /api/overview` | Gets the summary of the last search |
| `GET /api/session` | Asks what became of a search when the connection broke |
| `PATCH /api/session` | Extends the search or stops [sharing it](logs.md#shared-searches) |
| `DELETE /api/session` | Ends the conversation |

To try it, start the example site. It prints its address:

```sh
PYTHONPATH=src python3 -B -m tests.support.web_spec_server
```

This program searches for climate observations, wants only CSV, allows PDF too, and then gets a
longer list. Put the address into `site`:

```python
import httpx

site = "http://127.0.0.1:PORT"
pdf_too = {"group": "formats_include", "values": ["PDF"], "mode": "any"}
steps = [
    {"query": "氣候觀測樣本", "top_k": 10},
    {"query": "只要 CSV", "top_k": 10},
    {"edit": {"op": "add", "value": pdf_too}, "top_k": 10},
    {"edit": {"op": "repeat"}, "top_k": 20},
]
visitor = {"locale": "zh-TW", "timezone": "Asia/Taipei"}
version = 0
with httpx.Client(base_url=site, headers={"Origin": site}, timeout=60) as page:
    token = page.post("/api/session", json={}).json()["token"]
    page.headers["Authorization"] = f"Bearer {token}"
    for step in steps:
        body = {**step, "version": version, **visitor}
        reply = page.post("/api/turn", json=body).raise_for_status().json()
        version = reply["version"]
        print(reply["result"]["message"]["text"])
for card in reply["result"]["search"]["cards"]:
    print(card["dataset_id"], card["title"], card["url"])
```

- **Each step counts as a question,** also an `edit`. `add` and its `value` are those of the [search
  API](api.md#conditions), but without `state`, because the site keeps it. To take a condition away,
  send `{"op": "remove", "id": …}` with its ID from `condition_editor.ids` of the last reply.
  `update` takes this ID too, with the new `value`. `{"op": "topic_only"}` drops all conditions.
- You get 5 datasets, or up to 20 with `top_k`. There is no second page. `repeat` searches again and
  gives the whole list, perhaps in another order, so use it in place of the list before.
- `search` is `null` if the site only answered or asked something.
- No request gives a CSV or RIS file. Your program makes its own from the cards, as the page does in
  [export.ts].

For a shared search, start with `"capture": true` and the `consent_version` of the words the
visitor read. The policy lists the accepted `consent_versions`. The `trace` of the reply gives the
`shared_search_id` for deletion. If its `capture_status` is `network_limit`, this search isn't
shared.

For extensions, send `Accept: application/json; depositar-session=2` when starting or
resuming. Once `version` is above 0, a GET without `X-Search-Turn` gives the seconds
left in `resume.expires_in`, even if `resume.searches` is empty. An expired
search gets 410.
If the reply or its `resume` includes `extensions`, send that count in a PATCH,
for example `{"extensions": 0}`. The reply gives the new count and seconds left in
`extension`. Repeat the same count after a lost reply. See [limits](limits.md#open-conversations).

On a message or edit, send the page language in `locale` (`en` or `zh-TW`). The answer to a count stands in
`followup_notice`, above the cards. If it has a `count_version` instead, the site couldn't list the
datasets, and `"edit": {"op": "restore", "version": 3}` with this number tries it again.

`version` is the number of the last answer. If another tab was faster, the reply is 409
`session_changed`, so an old page can't overwrite a newer search.

`/api/overview` takes this number too, as in `{"version": 1}`. It gives the summary of a search
once. A second request, or one after a newer answer of any kind, gets 409 `overview_unavailable`. So
does a search without a relevant dataset. After 429 `busy` or 503 `unavailable`, ask again.

If `/api/turn` returns `X-Search-Summary: manual`, wait for the visitor to choose
**Generate AI summary**. Then send `{"version": 1, "locale": "en", "manual": true}`
to `/api/overview`. An automatic request gets 409 `overview_unavailable` here.

The replies leave out what only operators need, such as the versions of the code and the
time of each step. [public-schema.json] describes them, and `make format` writes the
TypeScript types from it. A reply can have more fields than this schema, because pages that are
still open read their old names. So ignore a field that you don't know.

**On your own site,** open the [way to the site](../operations/install.md#open-a-way-to-the-site)
with `kubectl port-forward`, and put `http://127.0.0.1:18083` into `site`. This way needs no puzzle,
so keep it on this machine. There, `/_depositar_operator/api/turn` in place of `/api/turn` gives the
full reply, without the plan of the model. The public entry never offers this address. The page gets
the condition IDs and bounds in `condition_editor`. The operator route sends them in
`X-Search-Condition-Editor`.

## When it fails

An error has a code, and sometimes `trace`. Unlike [the errors of the search
API](api.md#when-it-fails), it has no `message` and no `request_id`:

```json
{"error": {"code": "origin_denied"}}
```

| HTTP status and code | What to do |
| --- | --- |
| 401 `session_required` | Start a conversation, and send its `token`. |
| 403 `origin_denied` | Send the address of the site as `Origin`. |
| 403 `challenge_required` | This is the public entry. Programs [can't get in](api.md#who-may-call-it) there. |
| 410 `session_expired` | Start a new conversation. |
| 413 `body_limit` | Send at most [4 KiB](limits.md#fixed-limits). |
| 429 `busy` | Look at `X-Depositar-Turn-Charged` before you [try again](#if-the-connection-breaks). |
| 503 `upstream_unavailable` | The search API doesn't answer. Try again later. |

## If the connection breaks

A page can lose the reply of a search that has run. So it sends the header `X-Search-Turn`,
which is `v2:0:` and 32 random characters from 0–9 and a–f. The 0 is the `version`. With
`GET /api/session` and the same header, it then learns what became of the search:

| Reply | Meaning |
| --- | --- |
| The reply of the search | The turn ended. The site keeps the reply for up to ten minutes, at most until the search expires. |
| `{"status": "committed", "version": 1}` | It has ended. The reply expired, a dataset was withdrawn, or the catalog or withdrawal list changed since a count or an answer of an agent. Go on with this `version`. |
| `{"status": "failed"}` with `trace` | It has started and failed. |
| 204 with `X-Search-Turn-Status: not_admitted` | It never started, or the site was too busy for it. Without `v2:`, it can also have failed. |
| 204 without this header | Unknown. For example, somebody has read its help reply before. |
| 429 `busy` | It is still running, or the search API can't check the reply now. Ask again. |
| 409 `session_changed` | The conversation has gone on with another search. |

A lookup can name up to four attempts of a question, the newest first and without `v2:`, as in
`0:NEW,0:OLD`. It finds the answer to any of them. A help reply, `failed` and `not_admitted` are
only about the first one.

The site gives out a help reply only once. It remembers that for its latest help reply, and for up
to ten minutes. After that, a lookup of this question gets `not_admitted`, unless another search
has ended.

After `committed`, the page reads which searches the site still has, with `GET /api/session`
without `X-Search-Turn`. If `resume.version` is higher by then, another tab has gone on, and the
visitor has to load the search again.

After a 503 `session_store_unavailable`, the page asks too, because the store can fail before the
search or after it. On a public site, only the visitor sends a lost question again, because each one
counts. A lost question can still arrive late. So **Try this search again** first checks up to three
lost attempts. While the site is busy or out of reach, it asks again for up to ten minutes. It
sends the question only if the newest of them failed or never started. A question from the text box
goes out without this lookup.

A 429 `busy` from `POST /api/turn` counts once the subject check has started. If the
reply has `X-Depositar-Turn-Charged: 1`, wait for the visitor to retry. Three automatic
retries could charge one question four times. For an uncharged `busy`, the page waits
for `Retry-After` and tries up to three more times.
The rules are in [turn.ts], [busy-retry.ts] and [session.ts].

[public-schema.json]: https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/generated/public-schema.json
[turn.ts]: https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/api/turn.ts
[busy-retry.ts]: https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/api/busy-retry.ts
[export.ts]: https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/search/export.ts
[session.ts]: https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/search/session.ts
