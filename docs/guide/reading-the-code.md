# Reading the code

[中文版](reading-the-code.zh-TW.md)

This guide is for developers who know Python and FastAPI but have not used
Django, Django REST Framework (DRF) or ADRF. It maps familiar FastAPI ideas
onto this codebase. It then walks from the smallest endpoint to a full search
turn, and shows how to stop inside a request with a debugger.

The code has two Python services. The *BFF* (backend for frontend) is the
website's own server. The *Conversation API* is the private search service
behind it. Read the [architecture](architecture.md) first for the big picture,
then read this page with the code open beside you.

## Before you start

Set up a Python environment with the
[development guide](development.md#set-up-the-python-checkout). Everything on
this page runs in-process. You need no models, GPU, Docker or running site.

Code links point to the `main` branch on GitHub. When a section names a class
or function, search the file for it; that works even after lines move.

## Five terms first

| Term | Meaning |
| --- | --- |
| ASGI | The interface between an async Python server and a web app. The app is an async callable, `app(scope, receive, send)`. A FastAPI app is an ASGI app, and so are both services here. |
| URLconf | Django's route table: a list named `urlpatterns` of `path("route", view)` entries. |
| Class-based view | A class whose methods are named after HTTP methods, such as `get` and `post`. `as_view()` turns the class into the function Django calls. Django creates a new instance for every request. |
| DRF `APIView` | A class-based view that parses the JSON body into `request.data` and renders `Response(data)` as JSON. |
| ADRF | A small library that lets DRF view methods be `async def`. |

This project uses only a thin slice of Django. There is no `manage.py`, no
`DJANGO_SETTINGS_MODULE`, no database, no ORM models, no migrations and no
admin site. Instead,
[`src/depositarai/http_server/settings.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/http_server/settings.py)
calls `settings.configure()` once, from code. Its `INSTALLED_APPS` list is
empty, and it sets no `DATABASES`.

## FastAPI ideas in this project

| In FastAPI | Here | Where to look |
| --- | --- | --- |
| `app = FastAPI()` | `application([...])` builds a Django ASGI app with its own route table. | `application` in [`src/depositarai/http_server/application.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/http_server/application.py) |
| The `app.get("/healthz")` route decorator | `path("healthz", Health.as_view())` in the list passed to `application`. | `create_app` in each service's `app.py` |
| A path operation function | A method named after the HTTP verb on a view class, such as `async def get(self, request)`. | Any view class |
| `methods=["GET"]` | `http_method_names = ["get"]` on the class. Other methods get `405`. | Any view class |
| A Pydantic body parameter | An explicit `Model.model_validate(request.data)` at the top of the method. | `SessionView.post` |
| `return {...}` | `return Response({...})` | Any view class |
| `response_model=` | The BFF's `WebsiteView.finalize_response` passes every reply through a public Pydantic model. | [`src/depositarai/website_backend/public_reply.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/public_reply.py) |
| `HTTPException` and exception handlers | `handle_exception` on a shared base view. | `PrivateView`, `WebsiteView` |
| `Depends(...)` | Arguments to `as_view(...)`, or variables captured by a view defined inside a function. | [Dependencies](#dependencies-without-depends) |
| `request.state` | `request.scope["state"]`, filled by ASGI middleware before Django runs. | `BoundaryMiddleware`, `WebBoundary` |
| `app.add_middleware(...)` | An ASGI class that wraps the app returned by `create_app`. | `BoundaryMiddleware`, `WebBoundary` |
| `lifespan=` | The `lifespan=` argument to `application(...)`. | `create_app` |
| `TestClient(app)` | `ASGITestClient(app)` | [`tests/support/asgi_client.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/tests/support/asgi_client.py) |
| `uvicorn main:app` | `uvicorn depositarai.website_backend.app:create_app --factory`. With `--factory`, uvicorn calls `create_app()` to get the app. | [BFF Dockerfile](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/docker/web/Dockerfile), [API Dockerfile](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/docker/api/Dockerfile) |
| Automatic `/docs` and `/openapi.json` | None. Both return `404`. The [Conversation API reference](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/API.md) is written by hand. | `test_retired_contracts_and_raw_model_endpoints_are_absent` |

Validation and serialization use Pydantic throughout. The code has no DRF
serializers and no Django ORM models.

### The two services

| Service | App factory | Routes |
| --- | --- | --- |
| BFF | `create_app` in [`src/depositarai/website_backend/app.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/app.py) | `healthz`, `api/access`, `trace-policy.json`, `api/session`, `api/turn`, `api/overview`, `api/interactions` |
| Conversation API | `create_app` in [`src/depositarai/api/conversation/app.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/app.py) | `healthz`, `metrics`, `v1/version`, `v1/eligibility`, `readyz`, `v1/turn`, `v1/overview` |

Each route table is a plain list near the end of its file. Start there.

## The smallest endpoint: `/healthz`

The Conversation API's route table looks like this:

```python
# src/depositarai/api/conversation/app.py, in create_app()
app = application(
    [
        path("healthz", Health.as_view()),
        path("metrics", eligibility_metrics, {"settings": settings}),
        path("v1/version", Version.as_view(service_settings=settings)),
        # …
    ],
    lifespan=lifespan,
    failure_response=internal_error,
)
return BoundaryMiddleware(
    app, key_file=settings.key_file, max_body_bytes=16 * 1024
)
```

The view itself is four lines:

```python
class Health(PrivateView):
    http_method_names: ClassVar[list[str]] = ["get"]

    async def get(self, _request):
        return Response({"status": "ok"})
```

Read its base classes from the bottom up:

| Class | File | What it adds |
| --- | --- | --- |
| Django `View` | Django | `as_view()` and method dispatch |
| DRF `APIView` | DRF | `request.data`, `Response` rendering, `handle_exception` |
| ADRF `AsyncAPIView` | ADRF | `async def` view methods |
| `APIView` | [`src/depositarai/http_server/views.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/http_server/views.py) | JSON only. No DRF authentication, permission or throttle classes. |
| `PrivateView` | `src/depositarai/api/conversation/app.py` | Turns DRF errors, such as `405`, into the private error format |
| `Health` | `src/depositarai/api/conversation/app.py` | The `GET` handler |

The shared `APIView` turns DRF's own security features off:

```python
class APIView(AsyncAPIView):
    authentication_classes = ()
    permission_classes = ()
    throttle_classes = ()
    parser_classes = (JSONParser,)
    renderer_classes = (JSONRenderer,)
    # …
```

The checks still happen, but earlier: an ASGI wrapper checks credentials and
body limits before Django sees the request.

### What happens to one `GET /healthz`

1. uvicorn calls the object that `create_app` returned: a `BoundaryMiddleware`
   from [`src/depositarai/api/shared/middleware.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/shared/middleware.py).
2. `BoundaryMiddleware` gives the request an ID in `scope["state"]["request_id"]`.
   It rejects query strings and malformed bodies. It checks the service API
   key on every path except `/healthz` and `/metrics`.
3. `Application` in `src/depositarai/http_server/application.py` passes the request to
   Django's ASGI handler.
4. `ApplicationMiddleware`, the only Django middleware, sets `request.urlconf`
   to this application's own route table.
5. Django matches `healthz` and calls the function that `Health.as_view()`
   returned. That function creates a new `Health` instance.
6. DRF's dispatch picks the `get` method for a `GET` request and awaits it.
7. `JSONRenderer` renders `{"status": "ok"}`.

Why does each application keep its own URLconf? Django normally reads one
global route table, `ROOT_URLCONF`. Here that setting points at an empty table,
and `ApplicationMiddleware` swaps in the calling application's routes on each
request. Two applications in one process, as in the tests, therefore never
overwrite each other's routes.

### Next: `/v1/version`

`Version` shows how a view receives what it needs:

```python
class Version(PrivateView):
    http_method_names: ClassVar[list[str]] = ["get"]
    # Not ``settings``: DRF views read their framework settings from it.
    service_settings: Settings | None = None

    async def get(self, request):
        settings = self.service_settings
        # …
        return Response(
            {
                "revision": settings.revision,
                "catalog_manifest_sha256": settings.manifest_sha256,
                # …
            }
        )
```

The route passes `Version.as_view(service_settings=settings)`. Django copies
each keyword onto every new instance. `as_view()` accepts only names that
already exist on the class, which is why the class declares
`service_settings = None`. The name is not `settings` because DRF views already
use that attribute for DRF's own configuration. Unlike `/healthz`, this route
needs the service API key.

To watch both endpoints, run
`test_public_liveness_and_authenticated_current_endpoints` in
[`tests/api/conversation/test_conversation_boundary.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/tests/api/conversation/test_conversation_boundary.py).
See [trace a request with a test](#trace-a-request-with-a-test) for how.

## Dependencies without `Depends`

FastAPI resolves dependencies on every request. This codebase wires them once,
when `create_app` builds the routes. It uses two styles:

- **`as_view` arguments.** `Turn.as_view(engine=engine, events=events, ...)`
  sets class attributes that `Turn` declares as `None`.
- **Closures.** A view class defined inside a function can use that function's
  variables. The BFF defines `TurnView` inside `create_app`, and
  `SessionView` inside `_session_view(sessions, captured, backend, trace,
  settings, upstream)`.

`create_app` also takes the main dependencies as optional arguments. The BFF's
is `create_app(settings=None, upstream=None, sessions=None, trace_sink=None)`.
The Conversation API's is `create_app(settings=None, backend=None, queue=None)`.
Tests pass fakes through them, the way FastAPI tests use
`app.dependency_overrides`.

Per-request data comes from `request.scope["state"]`, like Starlette's
`request.state`. The ASGI wrapper fills it before Django runs:

| Key | Set by | Holds |
| --- | --- | --- |
| `request_id` | `RequestAudit` in [`src/depositarai/http_server/abuse.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/http_server/abuse.py) | The correlation ID for logs and error replies |
| `access`, `owner`, `public_entry` | `WebBoundary._admit` in `src/depositarai/website_backend/app.py` | The checked visitor identity and entry type (BFF only) |
| `edge_identity`, `key_file` | `WebBoundary._admit` and `WebBoundary._serve` | The edge identity checker and the service key file, used to shape some replies (BFF only) |

## The full CRUD endpoint: `/api/session`

`/api/session` is the only endpoint that uses all four methods. It manages the
browser's search session.

| Method | What it does | Session store call | Caller in [`session.ts`](https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/search/session.ts) |
| --- | --- | --- | --- |
| `POST` | Opens a session. The body can opt in to a search trace, a voluntary test record. | `open` | `deliver`, before the first turn |
| `GET` | Reports the trace status. With an `X-Search-Turn` header, it recovers the reply of a turn whose response was lost. | `read`, or `reconcile` in `_session_status` | `pollTraceStatus`; `sendTurn` in `web/src/api/turn.ts` for recovery |
| `PATCH` | Withdraws trace consent. The only accepted body is `{"capture": false}`. | `read`, then `trace.withdraw` | `withdrawCapture` |
| `DELETE` | Clears the session for a new search. | `clear` in `_reset_session` | `reset` |

The view is built by `_session_view` in `src/depositarai/website_backend/app.py`. Here is its
`POST` method, trimmed:

```python
async def post(self, request):
    choice = CaptureChoice.model_validate(request.data)
    # …
    access = request.scope["state"]["access"]
    store = captured if choice.capture else sessions
    # …
    try:
        if choice.capture and public:
            # …
        else:
            opened = await store.open(
                access.principal.owner,
                network=access.network,
                capture=choice.capture,
                consented_at=utc_now(),
            )
    except SessionError as error:
        return _session_open_error(
            request, error, trace, capture_limit
        )
    token, session = opened
    reply = {
        "token": token,
        "version": 0,
        "expires_in": store.ttl,
        "max_turns": store.max_turns,
        "trace": trace.status(session, start_limit=capture_limit),
    }
    # …
    return Response(reply)
```

Read it in five parts:

1. **Validate the body.** `CaptureChoice` lives in
   [`src/depositarai/trace/contract.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/trace/contract.py).
   It extends `StrictModel` from
   [`src/depositarai/api/shared/schemas.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/shared/schemas.py),
   which forbids unknown fields and type coercion. An invalid body raises
   Pydantic's `ValidationError`. `WebsiteView.handle_exception` turns that into
   `422` with the code `invalid_request`.
2. **Read the visitor.** `request.scope["state"]["access"]` is the identity
   that `WebBoundary` checked. The session belongs to
   `access.principal.owner`, so another visitor's token does not work.
3. **Choose the store.** Opted-in sessions can use a separate store,
   `captured`. Skip that branch on a first reading.
4. **Open the session.** `store.open(...)` returns a random token and a new
   `Session`. A full store raises `SessionError`, which becomes an error reply.
5. **Reply.** `WebsiteView.finalize_response` looks up
   `public_reply["POST"]`, which is `"session"`. It validates the reply against
   `PublicSession` in
   [`src/depositarai/website_backend/public_models.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/public_models.py)
   and keeps only its fields. This is the closest match to FastAPI's
   `response_model`.

The other methods are short. `get` calls `_session_status`, `patch` validates
`WithdrawChoice` and withdraws consent, and `delete` calls `_reset_session`,
which calls `sessions.clear(...)`. These three read the session token from
the `Authorization: Bearer` header with `_token(request)`.

### Where sessions live

`_session_store(settings)` picks the store when the app starts:

| Store | File | Used when |
| --- | --- | --- |
| `Sessions` | [`src/depositarai/website_backend/sessions.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/sessions.py) | No Redis host is configured, as in tests. Sessions live in process memory. |
| `RedisSessions` | [`src/depositarai/website_backend/redis_sessions.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/redis_sessions.py) | The deployed site. Sessions live in Redis and survive a BFF restart. |

`RedisSessions` extends `Sessions` and keeps the same async methods: `open`,
`read`, `reconcile`, `turn`, `overview` and `clear`. Read the in-memory class
first; it is the simpler of the two. `SessionTests` in
[`tests/website_backend/test_website.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/tests/website_backend/test_website.py)
shows its rules. For example, `test_turn_limit_stale_version_and_busy` shows how
a stale turn number, a busy session and the turn limit are rejected.

On the browser side, `useSearchSession` in `session.ts` makes these calls
through the `request` helper in
[`web/src/api/http.ts`](https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/api/http.ts).

## Follow a search turn

A turn crosses both services. Read it in two halves. The
[architecture page](architecture.md#what-happens-when-someone-searches) explains
what each step means; this section shows where it happens.

### In the BFF

| Step | Function | File |
| --- | --- | --- |
| 1. Receive `POST /api/turn` | `TurnView.post`, defined inside `create_app` | `src/depositarai/website_backend/app.py` |
| 2. Validate the body as a typed turn or a condition edit | `_user_turn` | `src/depositarai/website_backend/app.py` |
| 3. Mark the session busy and check `version` | `_turn`, which enters `sessions.turn(...)` | `src/depositarai/website_backend/app.py` |
| 4. Build the private request from the saved state | `_upstream_turn` | `src/depositarai/website_backend/app.py` |
| 5. Call the API, then save the result in the session | `admitted_turn`, then `_commit` | [`src/depositarai/website_backend/turn.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/turn.py) |
| 6. Send `POST /v1/turn` with the service API key | `Upstream.turn`, then `Upstream._post` | [`src/depositarai/website_backend/upstream.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/upstream.py) |
| 7. Shape the browser reply | `WebsiteView.finalize_response`, then `browser_turn` | `src/depositarai/website_backend/app.py`, `src/depositarai/website_backend/public_reply.py` |

Step 4 builds a `TurnRequest`, a Pydantic model that the Conversation API
defines. The BFF imports it, so both sides validate the same shape.

### In the Conversation API

| Step | Function | File |
| --- | --- | --- |
| 8. Check the service API key | `BoundaryMiddleware` | `src/depositarai/api/shared/middleware.py` |
| 9. Validate and run the request | `Turn`, through `SlotSearch.post`, then `Turn.run` | `src/depositarai/api/conversation/app.py` |
| 10. Wait for a place in the fair queue, or fall back to a plain search | `ConversationEngine.turn`, then `_admit_turn` and `_run` | [`src/depositarai/api/conversation/engine.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/engine.py) |
| 11. Find and number the conditions in the message | `_planned`, then `read_mentions` | [`src/depositarai/api/conversation/turn/mentions.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/mentions.py) |
| 12. Check the scope, then ask the answer model for a role per number | `_judge` with `classify` and `asks_for`, then `_propose` with `planner_request` and `read_reply` | [`src/depositarai/api/conversation/scope.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/scope.py), [`src/depositarai/api/conversation/turn/ask.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/ask.py) |
| 13. Apply the roles to the saved conditions | `_commit`, then `apply_roles` | [`src/depositarai/api/conversation/turn/apply.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/apply.py) |
| 14. Run the search | `execute_search` | [`src/depositarai/api/conversation/execute/search.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/execute/search.py) |
| 15. Retrieve, filter, rerank and build cards | `RetrievalEngine.search` | [`src/depositarai/api/retrieval/engine.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/engine.py) |
| 16. Run keyword and vector search, then merge them with reciprocal rank fusion (RRF) | `retrieve_with_embedding`, then `_reciprocal_rank_fusion` | [`src/depositarai/api/retrieval/pipeline.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/pipeline.py) |
| 17. Return the reply | `SlotSearch.respond` | `src/depositarai/api/conversation/app.py` |

Two patterns make this path easier to follow.

**Stage names.** Planning code marks its stages with `observe_stage("Read")`,
`"Check"`, `"Propose"` and `"Commit"`. Retrieval uses `"retrieval"` and `"rrf"`.
Search for these strings to find each stage.

**Backend calls.** Every model or index call goes through
`backend.call(operation, payload, timeout)`. `LocalBackend.call` in
[`src/depositarai/api/shared/backend.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/shared/backend.py)
runs the work in a thread pool under a deadline. The operation name tells you
where the work happens:

| Operation | Handled by | Calls |
| --- | --- | --- |
| `scope` | `run` in [`src/depositarai/api/worker.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/worker.py) | The scope model |
| `conversation_second_opinion`, `conversation_plan`, `conversation_translate`, `conversation_overview`, `conversation_catalog_answer`, `conversation_file_quotes` | `ConversationBackend.dispatch` in [`src/depositarai/api/conversation/worker.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/worker.py) | The answer model |
| `retrieve` | `search` in [`src/depositarai/api/retrieval/index.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/retrieval/index.py) | OpenSearch and the query embedding model |
| `rerank` | `run` in `src/depositarai/api/worker.py` | The reranker service |

Start at `ConversationEngine.turn` and follow only the methods it calls. Open
a helper function when a step needs it. The page
[How a message becomes search conditions](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/CONVERSATION_PLANNING.md)
explains steps 11 to 13 with an example.

The overview takes a shorter path: `OverviewView` in the BFF, then
`admitted_overview` in `src/depositarai/website_backend/turn.py`, then the `Overview` view and
`OverviewEngine.overview` in the API. The model call and the sentences live
in [`src/depositarai/api/conversation/overview/`](https://github.com/ThreeMonth03/depositarAI/tree/main/src/depositarai/api/conversation/overview).

## Add an endpoint

A new public endpoint, such as `/api/example`, needs a change in each of these
places:

1. [`website_backend/app.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/app.py): write the
   view, add its `path(...)` in `create_app`, and add the path to `_WEB_ROUTES`.
   A path that isn't in `_WEB_ROUTES` gets `404`. For a `GET`, also add the path to
   `access_check` in `_admit`. Browsers send no `Origin` header with a `GET` to their
   own site, and without the header only the paths listed there get past the `403`.
   Give this exception only to a view that changes nothing.
2. [`public_models.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/public_models.py): describe
   the reply. Add the model to `PUBLIC_RESPONSES` in
   [`public_reply.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/public_reply.py), and set
   `public_reply` on the view.
3. [`edge_assets.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/deployment/edge_assets.py): add a
   `route(...)`. Without it the edge answers `404`, although the tests of the
   website server pass.
4. [`http.conf`](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/config/web-nginx/http.conf) and
   [`abuse.conf`](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/edge-tls/abuse.conf): give the path a class for the logs.
5. [`endpoints.ts`](https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/api/endpoints.ts): call it from the page.

After step 2, generate the TypeScript types of the page again:

```sh
PYTHONPATH=src python3 -B -m scripts.ci.web.export_web_schema |
  (cd web && node generate-contract.js /dev/stdin)
```

At the end, run the tests below. Some of them hold a list of all routes and reply
fields, and they fail until you add yours:

```sh
make test TESTS="tests/website_backend tests/deployment/public_entry"
```

If it also needs the Conversation API, add the view and `path(...)` in
[`conversation/app.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/app.py), the path in
`ROUTE_CLASSES` in
[`middleware.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/shared/middleware.py), and the call in
[`upstream.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/website_backend/upstream.py).

## Trace a request with a test

The tests build the real ASGI apps in-process and replace only the slow or
external parts. `PublicReplyTests.setUp` in `tests/website_backend/test_website.py`
builds the BFF like this:

```python
self.store, self.upstream = Sessions(), PublicReplyUpstream()
self.client = ASGITestClient(create_app(settings, self.upstream, self.store))
# …
session = self.client.post("/api/session", json={}, headers=self.origin)
```

`PublicReplyUpstream` is a fake Conversation API client, and `Sessions()` is
the in-memory store. `ASGITestClient` starts the app's lifespan and sends
requests through HTTPX's `ASGITransport`, so no server or network is involved.

From the repository root, with your environment active, run one test. `-k`
selects tests by name:

```sh
python -m pytest tests/website_backend/test_website.py -k test_new_session_uses_public_fields
```

`test_new_session_uses_public_fields` checks that the `POST /api/session` reply
has exactly the public fields `token`, `version`, `expires_in`, `max_turns` and
`trace`.

To stop inside the view, add a `breakpoint()` call to `SessionView.post` in
`src/depositarai/website_backend/app.py`, right after the `CaptureChoice.model_validate` line. Run the
same command. `setUp` opens a session, so pytest pauses there, turns off
output capture and opens the Python debugger:

```text
(Pdb) p choice
CaptureChoice(capture=False, notice_version=None)
(Pdb) p sorted(request.scope["state"])
['access', 'edge_identity', 'key_file', 'owner', 'public_entry', 'request_id']
(Pdb) c
```

`p` prints a value, `n` runs the next line, `s` steps into a call and `c`
continues. Remove the `breakpoint()` call before you commit.

The same method works on the Conversation API. `ConversationHTTPFixture` in
[`tests/support/dataset_fixtures.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/tests/support/dataset_fixtures.py)
builds it with a fake model backend. The
[code map](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/CODE_MAP.md#conversation-tests)
lists test modules for each part of a turn.

## A reading order

1. **`/healthz`** in the Conversation API: routing, views and the ASGI wrapper.
2. **`/v1/version`**: how a view receives settings.
3. **`/api/session`**: validation, request state, public replies and the
   session stores.
4. **A search turn**: both halves, using the tables above.
5. **`src/depositarai/conditions/` and `src/depositarai/catalog/`**: what a condition may be,
   which datasets it matches, and the catalog bundle reader. These change less often than
   the request path.
6. **k3s and Helm last**: [`deploy/k3s/chart/`](https://github.com/ThreeMonth03/depositarAI/tree/main/deploy/k3s/chart)
   and the [operations guide](operations.md).

### Where not to start

`src/depositarai/operations/` holds deployment, catalog and refresh tooling, and
`scripts/ci/` holds the CI scripts. Both change often. Leave them until you
need to change a deployment or a check.

[Handbook home](index.md) · [Architecture](architecture.md) · [Development](development.md)
