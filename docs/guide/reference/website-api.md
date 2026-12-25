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
| `PATCH /api/session` | Stops [sharing the search](logs.md#shared-searches) |
| `DELETE /api/session` | Ends the conversation |

To try it, start the example site. It prints its address:

```sh
PYTHONPATH=src python3 -B -m tests.support.web_spec_server
```

This program starts a conversation and searches in it. Put the address into `site`:

```python
import httpx

site = "http://127.0.0.1:PORT"
with httpx.Client(base_url=site, headers={"Origin": site}, timeout=60) as page:
    token = page.post("/api/session", json={}).json()["token"]
    page.headers["Authorization"] = f"Bearer {token}"
    question = {"query": "找颱風路徑", "version": 0, "timezone": "Asia/Taipei"}
    print(page.post("/api/turn", json=question).json())
```

For a shared search, send the `consent_version` of the words the visitor read. The
policy lists the accepted `consent_versions`. The reply gives the `shared_search_id`
for deletion. A `network_limit` stops sharing for this search.

`version` is the number of the last answer. If another tab was faster, the reply is 409
`session_changed`, so an old page can't overwrite a newer search. `Origin` must be the
address of the site.

The replies leave out what only operators need, such as the versions of the code and the
time of each step. [public-schema.json] describes them, and `make format` writes the
TypeScript types from it.

**On your own site,** open the [way to the site](../operations/install.md#open-a-way-to-the-site)
with `kubectl port-forward`, and put `http://127.0.0.1:18083` into `site`. This way needs
no puzzle, so keep it on this machine. There, `/_depositar_operator/api/turn` in place of
`/api/turn` gives the full reply. The public entry never offers this address.
The page gets the condition IDs and bounds in `condition_editor`. The operator route
sends them in `X-Search-Condition-Editor`.

## If the connection breaks

A page can lose the reply of a search that has run. So it sends `X-Search-Turn` with the
version and a random number of its own. With `GET /api/session` and the same header, it
then gets the reply, or learns that the search never started. The public entry never
sends a search twice by itself, because each one counts toward the quota. The rules are
in [errors.ts] and [session.ts].

[public-schema.json]: https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/generated/public-schema.json
[errors.ts]: https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/api/errors.ts
[session.ts]: https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/search/session.ts
