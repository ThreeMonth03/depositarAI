"""Same-origin website API. Browser tokens are not GPU service credentials."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, nullcontext
from functools import partial
from typing import Any, ClassVar
from urllib.parse import urlsplit

from asgiref.typing import ASGIReceiveCallable, HTTPScope, Scope
from django.http import HttpResponseBase, JsonResponse
from django.urls import path
from pydantic import Field, TypeAdapter, ValidationError
from rest_framework.exceptions import MethodNotAllowed
from rest_framework.request import Request
from rest_framework.response import Response

from depositarai import site
from depositarai.api.conversation.wire.public_replies import OverviewLanguage
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.shared.admission import (
    SEARCH_SLOTS,
    SEARCH_WAITING,
    Busy,
    FairQueue,
    Slots,
)
from depositarai.api.shared.schemas import StrictModel
from depositarai.conditions.clock import normalize_context
from depositarai.http_server.app_events import (
    AppEventSink,
    OverviewEvent,
    TurnEvent,
    configured_events,
    observe_turn,
)
from depositarai.http_server.application import Application, application
from depositarai.http_server.body import (
    BodyError,
    json_body,
    replay_body,
    request_headers,
)
from depositarai.http_server.request_audit import (
    RequestAudit,
    SourcePseudonyms,
    adopt_authenticated_id,
    identify_source,
    mark_event,
)
from depositarai.http_server.responses import (
    Send,
    asgi_response,
    json_response,
    with_headers,
)
from depositarai.http_server.views import APIView
from depositarai.trace.contract import (
    CaptureChoice,
    WithdrawChoice,
)
from depositarai.trace.limits import TraceLimits
from depositarai.trace.worker import TraceSink

from .identity import (
    QUOTA_REFUND,
    EdgeIdentity,
    private_edge_peer,
)
from .interactions import (
    BrowserInteraction,
    interaction_proofs,
    record_interaction,
)
from .origin import (
    NATIVE_PUBLIC_HEADER,
    NATIVE_PUBLIC_PREFIX,
    NATIVE_PUBLIC_ROOT,
    NATIVE_PUBLIC_VERSION,
    OPERATOR_PREFIX,
)
from .public_models import ErrorCode
from .public_reply import browser_turn, filter_headers, public_reply
from .session_limits import MAX_QUESTIONS
from .session_status import (
    add_turn_metadata,
    read_attempt,
    session_status,
    session_token,
)
from .sessions import (
    CommittedTurn,
    Session,
    SessionError,
    Sessions,
    encode_session,
)
from .site_notice import public_notice
from .stores import capture_store, session_store
from .trace import SearchTrace, open_shared_session, utc_now
from .turn import WebsiteResponse, admitted_overview, admitted_turn
from .upstream import Upstream, WebSettings
from .user_turn import UserConditionTurn, UserTurn, upstream_turn, user_turn


class UserOverview(StrictModel):
    version: int = Field(ge=1, le=MAX_QUESTIONS)
    locale: OverviewLanguage | None = None


# The API's waiting line is the only queue. This cap only keeps open turn
# requests well below the API server's 16 connections; with room for every
# admitted turn, excess requests still reach the API and get its wait hint.
# The same cap also fits four in-flight turns, four waiters and a plain turn.
UPSTREAM_TURNS = 2 * (SEARCH_SLOTS + SEARCH_WAITING)
_WEB_ROUTES = {
    "/api/access": "session",
    "/trace-policy.json": "static",
    "/api/session": "session",
    "/api/turn": "turn",
    "/api/overview": "overview",
    "/api/interactions": "interaction",
    "/healthz": "health",
}
_ROUTE_CLASSES = {
    **_WEB_ROUTES,
    **{
        NATIVE_PUBLIC_PREFIX + path: route
        for path, route in _WEB_ROUTES.items()
    },
    **{
        OPERATOR_PREFIX + path: _WEB_ROUTES[path]
        for path in ("/api/session", "/api/turn", "/api/overview")
    },
    NATIVE_PUBLIC_PREFIX + "/auth": "static",
}
_PROBLEM_EVENTS = {
    "session_capacity": "quota",
    "turn_limit": "quota",
    "session_store_unavailable": "redis_health",
}


_BODY_PROBLEMS: dict[int, tuple[int, ErrorCode]] = {
    400: (400, "invalid_request"),
    408: (400, "invalid_request"),
    411: (411, "length_required"),
    413: (413, "body_limit"),
    415: (415, "json_required"),
}
_RESPONSE_HEADERS = (
    (b"cache-control", b"no-store"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (
        b"content-security-policy",
        b"default-src 'self'; script-src 'self'; "
        b"style-src 'self' 'unsafe-inline'; img-src 'self'; "
        b"connect-src 'self'; object-src 'none'; base-uri 'none'; "
        b"frame-ancestors 'none'; form-action 'self'",
    ),
    (b"permissions-policy", b"geolocation=(), camera=(), microphone=()"),
)


def _problem_headers(code: ErrorCode, retry_after: int):
    headers = {"Cache-Control": "no-store", "Retry-After": str(retry_after)}
    if code == "session_required":
        headers["WWW-Authenticate"] = "Bearer"
    elif code == "authentication_required":
        headers["WWW-Authenticate"] = "Depositar"
    return headers


def problem(status: int, code: ErrorCode, retry_after: int = 2):
    mark_event(_PROBLEM_EVENTS.get(code))
    return WebsiteResponse(
        public_reply("error", {"error": {"code": code}}),
        status=status,
        headers=_problem_headers(code, retry_after),
    )


def _boundary_problem(status: int, code: ErrorCode):
    return JsonResponse(
        public_reply("error", {"error": {"code": code}}),
        status=status,
        headers=_problem_headers(code, 2),
    )


def _boundary_error(status: int, code: ErrorCode):
    return asgi_response(_boundary_problem(status, code))


def _internal_error(scope: HTTPScope):
    del scope
    return _boundary_problem(503, "unavailable")


class WebBoundary:
    def __init__(
        self,
        app: Callable[..., Awaitable[None]],
        settings: WebSettings,
        identity: EdgeIdentity,
    ):
        origin = settings.origin
        native_public_origin = settings.native_public_origin
        self.app, self.origin, self.identity = app, origin, identity
        self.public_origin = native_public_origin
        self.private_identity = (
            identity if native_public_origin is None else EdgeIdentity()
        )
        self.operator_available = not self.private_identity.required
        self.key_file = settings.key_file
        self.pseudonyms = SourcePseudonyms()
        self.audit = RequestAudit(
            self._dispatch, _ROUTE_CLASSES, _internal_error
        )

    async def __call__(
        self, scope: Scope, receive: ASGIReceiveCallable, send: Send
    ):
        await self.audit(scope, receive, send)

    def _adopt_ingress_id(self, scope: HTTPScope):
        # Uvicorn disables proxy headers. The native mTLS listener is the
        # only public gateway on the private website network, and APISIX
        # replaces the edge credential before that listener forwards it.
        if not self.identity.required or not private_edge_peer(
            scope.get("client")
        ):
            return
        try:
            self.identity.check_key(scope["headers"])
        except SessionError:
            return
        adopt_authenticated_id(scope)

    def _admit(
        self,
        scope: HTTPScope,
        headers: Mapping[bytes, str],
        duplicate: bool,
        origin: str | None,
        identity: EdgeIdentity,
    ):
        path = scope["path"]
        if path != "/trace-policy.json" and not path.startswith("/api/"):
            return None
        if duplicate or scope.get("query_string"):
            return 400, "invalid_request"
        if path == "/trace-policy.json":
            if headers.get(b"origin") not in {None, origin}:
                return 403, "origin_denied"
            scope.setdefault("state", {})["public_entry"] = identity.required
            return None
        # Same-origin browser GET requests may omit Origin. Only these
        # read-only endpoints accept its absence.
        access_check = scope["method"] == "GET" and path in {
            "/api/access",
            "/api/session",
        }
        if headers.get(b"origin") != origin and not (
            access_check and b"origin" not in headers
        ):
            return 403, "origin_denied"
        try:
            access = identity.authenticate(scope["headers"])
        except SessionError as error:
            return error.status, error.code
        identify_source(self.pseudonyms, access.network)
        state = scope.setdefault("state", {})
        state["access"] = access
        state["public_entry"] = identity.required
        state["owner"] = access.principal.owner
        state["edge_identity"] = identity
        return None

    async def _public(
        self,
        scope: HTTPScope,
        receive: ASGIReceiveCallable,
        send: Send,
        headers: Mapping[bytes, str],
        duplicate: bool,
    ):
        if self.public_origin is None or not scope["path"].startswith(
            NATIVE_PUBLIC_PREFIX + "/"
        ):
            response = _boundary_error(409, "public_entry_contract_changed")
        elif duplicate or scope.get("query_string"):
            response = _boundary_error(400, "invalid_request")
        elif headers.get(b"host") != urlsplit(self.public_origin).netloc:
            response = _boundary_error(421, "host_denied")
        else:
            path = scope["path"].removeprefix(NATIVE_PUBLIC_PREFIX)
            return await self._public_authenticated(
                {**scope, "path": path}, receive, send, headers
            )
        await response(scope, receive, send)
        return None

    async def _public_authenticated(
        self,
        scope: HTTPScope,
        receive: ASGIReceiveCallable,
        send: Send,
        headers: Mapping[bytes, str],
    ):
        authorization_probe = (
            scope["path"] == "/auth" and scope["method"] == "GET"
        )
        if authorization_probe:
            mark_event("challenge")
        if not scope["path"].startswith("/api/"):
            try:
                self.identity.check_key(scope["headers"])
            except SessionError as error:
                return await _boundary_error(error.status, error.code)(
                    scope, receive, send
                )
        if authorization_probe:
            return await json_response(
                public_reply("health", {"status": "ok"}),
                headers={
                    NATIVE_PUBLIC_HEADER: NATIVE_PUBLIC_VERSION,
                    "Cache-Control": "no-store",
                },
            )(scope, receive, send)
        rejection = self._admit(
            scope, headers, False, self.public_origin, self.identity
        )
        if rejection is not None:
            return await _boundary_error(*rejection)(scope, receive, send)
        return await self._serve(scope, receive, send, headers)

    async def _dispatch(
        self,
        scope: Scope,
        receive: ASGIReceiveCallable,
        send: Callable[..., Awaitable[None]],
    ):
        if scope["type"] != "http":
            try:
                return await self.app(scope, receive, send)
            finally:
                if scope["type"] == "lifespan":
                    self.pseudonyms.clear()
        headers, duplicate = request_headers(scope["headers"])
        if scope["path"].startswith(NATIVE_PUBLIC_ROOT):
            if self.public_origin is not None:
                self._adopt_ingress_id(scope)
            return await self._public(scope, receive, send, headers, duplicate)
        if self.public_origin is None:
            self._adopt_ingress_id(scope)
        operator_scope = self._operator_scope(scope)
        rejection = self._admit(
            operator_scope,
            headers,
            duplicate,
            self.origin,
            self.private_identity,
        )
        if rejection is not None:
            return await _boundary_error(*rejection)(
                operator_scope, receive, send
            )
        return await self._serve(operator_scope, receive, send, headers)

    def _operator_scope(self, scope: HTTPScope) -> HTTPScope:
        # This direct container route is outside either ingress's proxy paths.
        path = scope["path"].removeprefix(OPERATOR_PREFIX)
        if (
            self.operator_available
            and path != scope["path"]
            and path in {"/api/session", "/api/turn", "/api/overview"}
        ):
            return {
                **scope,
                "path": path,
                "state": {**scope.get("state", {}), "operator": True},
            }
        return scope

    async def _serve(
        self,
        scope: HTTPScope,
        receive: ASGIReceiveCallable,
        send: Send,
        headers: Mapping[bytes, str],
    ):
        async def reject(status: int, code: ErrorCode):
            await _boundary_error(status, code)(scope, receive, send)

        scope.setdefault("state", {})["key_file"] = self.key_file
        limit = 4096 if scope["method"] in {"POST", "PATCH"} else 0
        try:
            body = await json_body(receive, headers, limit=limit)
        except BodyError as error:
            return await reject(*_BODY_PROBLEMS[error.status])
        if scope["path"] not in _WEB_ROUTES:
            return await reject(404, "not_found")
        await self.app(
            scope,
            replay_body(body, receive),
            with_headers(send, _RESPONSE_HEADERS),
        )
        return None


class WebsiteView(APIView):
    public_reply: ClassVar[dict[str, str]] = {}

    def finalize_response(
        self,
        request: Request,
        response: HttpResponseBase,
        *args: object,
        **kwargs: object,
    ):
        response = super().finalize_response(
            request, response, *args, **kwargs
        )
        state = request.scope["state"]
        if state.get("operator"):
            if (
                isinstance(response, Response)
                and response.data is not None
                and "result" in response.data
            ):
                result = response.data["result"].copy()
                result.pop("notice_details", None)
                response.data = {**response.data, "result": result}
            return response
        if isinstance(response, Response) and response.data is not None:
            shape = self._response_shape(request, response)
            if shape == "turn":
                response.data = browser_turn(response.data, state["key_file"])
            else:
                response.data = public_reply(
                    shape, response.data, request=request
                )
        filter_headers(response.headers)
        return response

    def _response_shape(self, request: Request, response: Response):
        if response.status_code >= 400:
            return "error"
        shape = self.public_reply[request.method]
        data: Any = response.data
        if shape == "sessionStatus" and "result" in data:
            return "turn"
        if shape == "sessionStatus" and "version" in data:
            return "committed"
        return shape

    def handle_exception(self, exc: Exception):
        if isinstance(exc, SessionError):
            return problem(exc.status, exc.code)
        if isinstance(exc, ValidationError):
            return problem(422, "invalid_request")
        if isinstance(exc, MethodNotAllowed):
            return problem(405, "method_not_allowed")
        raise exc


def _record_turn(
    response: WebsiteResponse,
    session: Session,
    sessions: Sessions,
    attempt: tuple[int, str, bool] | None,
    revision: str,
    payload: UserTurn | UserConditionTurn,
    upstream_result: TurnResponse | None,
    *,
    operator: bool,
):
    if response.status_code != 200 or upstream_result is None:
        return
    result = response.data["result"]
    if (
        isinstance(payload, UserTurn)
        and payload.version == 0
        and result["status"] == "rejected"
        and result["reason"] in {"off_topic", "distress"}
    ):
        result["search_anyway"] = sessions.search_anyway_token(
            session,
            payload.query,
            judged=not upstream_result.log_without_question,
        )
    if session.version == payload.version:
        add_turn_metadata(
            response, session, sessions, revision, operator=operator
        )
        return  # Nothing was committed, so there is no turn to rate.
    response.data["interaction"] = interaction_proofs(session, result)
    session.last_attempt = attempt[1] if attempt is not None else None
    session.last_turn = (
        CommittedTurn(
            revision=revision,
            result=result,
            context_used=response.data["context_used"],
            catalog_record_id=upstream_result.catalog_record_id,
        )
        if attempt is not None
        else None
    )
    if session.history:
        # Publish only versions that fit in the actual committed record.
        encode_session(session)
    add_turn_metadata(response, session, sessions, revision, operator=operator)


def _event_result(event: TurnEvent, response: WebsiteResponse):
    event.http_status = response.status_code
    if response.status_code == 200:
        event.turn_version = response.data["version"]
    elif event.status != "unavailable":
        event.status = "error"
        event.reason = response.data["error"]["code"]


def _admission_keys(request: Request, session: Session, sessions: Sessions):
    # Both backends use the ordinary store's keying for verified requests.
    state = request.scope["state"]
    return {
        "client": sessions.client_key(session, owner=state["owner"]),
        "network": sessions.network_key(state["access"].network),
    }


async def _turn(
    payload: UserTurn | UserConditionTurn,
    request: Request,
    upstream: Upstream,
    sessions: Sessions,
    admission: Sessions,
    slots: Slots,
    trace: SearchTrace,
    revision: str,
    event: TurnEvent,
):
    header = request.headers.get("X-Search-Turn")
    attempt = read_attempt(header) if header is not None else None
    if attempt is not None and attempt[0] != payload.version:
        return problem(422, "invalid_request")
    context = {"reference_time": utc_now(), "timezone": payload.timezone}
    try:
        normalize_context(context)
    except ValueError:
        return problem(422, "invalid_timezone")
    network = request.scope["state"]["access"].network
    try:
        async with slots.claim(public=network is not None):
            async with sessions.turn(
                session_token(request),
                payload.version,
                request.scope["state"]["owner"],
                attempt=attempt[1] if attempt is not None else None,
                protect_attempt=attempt is not None and attempt[2],
            ) as session:
                event.session_id = sessions.event_session_id(session)
                turn = upstream_turn(payload, session, sessions, context)
                event.scope_override = getattr(turn, "scope_override", False)
                response, upstream_result = await admitted_turn(
                    turn,
                    session,
                    upstream,
                    trace,
                    context,
                    problem,
                    score_session=sessions.score_session(session),
                    event=event,
                    **_admission_keys(request, session, admission),
                )
                _record_turn(
                    response,
                    session,
                    sessions,
                    attempt,
                    revision,
                    payload,
                    upstream_result,
                    operator=request.scope["state"].get("operator", False),
                )
            return response
    except Busy:
        return problem(429, "busy")


async def _observe_website_turn(
    request: Request,
    upstream: Upstream,
    sessions: Sessions,
    admission: Sessions,
    slots: Slots,
    trace: SearchTrace,
    revision: str,
    events: AppEventSink | None,
):
    data: Any = request.data
    payload = user_turn(data)
    with observe_turn(
        events,
        request.scope["state"]["request_id"],
        data.get("query"),
        require_session=True,
    ) as event:
        try:
            response = await _turn(
                payload,
                request,
                upstream,
                sessions,
                admission,
                slots,
                trace,
                revision,
                event,
            )
        except SessionError as error:
            response = problem(error.status, error.code)
        _event_result(event, response)
        return response


def _lifecycle(
    stores: Sequence[Sessions],
    sink: TraceSink,
    limits: TraceLimits,
    events: AppEventSink | None,
):
    @asynccontextmanager
    async def lifespan(_app: Application):
        async def reap():
            while True:
                await asyncio.sleep(30)
                for sessions in stores:
                    sessions.reap()

        try:  # noqa: SIM105
            sink.start()
        except Exception:  # noqa: BLE001
            # An optional trace sink failure must allow app startup.
            pass
        task = asyncio.create_task(reap())
        try:
            with events.running() if events is not None else nullcontext():
                yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            for sessions in stores:
                await sessions.close()
            try:  # noqa: SIM105
                sink.close(limits.shutdown_seconds)
            except Exception:  # noqa: BLE001
                # Trace cleanup must allow the remaining shutdown steps.
                pass

    return lifespan


async def _reset_session(
    request: Request, sessions: Sessions, trace: SearchTrace
):
    token, owner = session_token(request), request.scope["state"]["owner"]
    value = await sessions.clear(token, owner, trace.withdraw)
    return Response({"status": "cleared", "trace": value})


def _access_version(request: Request):
    # The public ingress removes browser-supplied X-Depositar headers.
    if request.headers.get("Accept") == "application/json; depositar-access=3":
        return "3"
    return request.headers.get("X-Depositar-Access-Version")


def _session_open_error(
    request: Request,
    error: SessionError,
    trace: SearchTrace,
    capture_limit: str | None,
    consent_version: str | None,
):
    response = problem(error.status, error.code)
    if capture_limit is not None:
        response.data["trace"] = trace.status(
            start_limit=capture_limit, consent_version=consent_version
        )
    if error.code in {"session_capacity", "session_busy"}:
        # Nothing was created: the entrance can refund its creation quota.
        proof = _refund_proof(request)
        if proof is not None:
            response[QUOTA_REFUND] = proof
    return response


def _capture_problem(
    choice: CaptureChoice, settings: WebSettings, *, public: bool
):
    if not choice.capture:
        return None
    if not public and settings.trace_root is None:
        return problem(503, "capture_unavailable")
    if choice.consent_version is None:
        return problem(422, "invalid_request")
    return None


def _session_view(
    sessions: Sessions,
    captured: Sessions,
    backend: Callable[[Request], Sessions],
    trace: SearchTrace,
    settings: WebSettings,
    upstream: Upstream,
):
    class SessionView(WebsiteView):
        http_method_names: ClassVar[list[str]] = [
            "get",
            "post",
            "patch",
            "delete",
        ]
        public_reply: ClassVar[dict[str, str]] = {
            "GET": "sessionStatus",
            "POST": "session",
            "PATCH": "sessionStatus",
            "DELETE": "sessionStatus",
        }

        async def get(self, request: Request):
            return await session_status(
                request, backend(request), trace, upstream
            )

        async def post(self, request: Request):
            choice = CaptureChoice.model_validate(request.data)
            public = request.scope["state"]["public_entry"]
            capture_error = _capture_problem(choice, settings, public=public)
            if capture_error is not None:
                return capture_error
            access = request.scope["state"]["access"]
            store = captured if choice.capture else sessions
            capture_limit = None
            try:
                if choice.capture and public:
                    opened, capture_limit = await open_shared_session(
                        sessions,
                        captured,
                        access,
                        trace,
                        choice.consent_version,
                    )
                    if opened is None:
                        store = sessions
                        opened = await sessions.open(
                            access.principal.owner, network=access.network
                        )
                else:
                    opened = await store.open(
                        access.principal.owner,
                        network=access.network,
                        capture=choice.capture,
                        consented_at=utc_now(),
                        consent_version=choice.consent_version,
                    )
            except SessionError as error:
                return _session_open_error(
                    request,
                    error,
                    trace,
                    capture_limit,
                    choice.consent_version,
                )
            token, session = opened
            reply = {
                "token": token,
                "version": 0,
                "expires_in": store.ttl,
                "max_turns": store.max_turns,
                "trace": trace.status(
                    session,
                    start_limit=capture_limit,
                    consent_version=choice.consent_version,
                ),
            }
            if request.scope["state"].get("operator"):
                reply["revision"] = settings.revision
            return Response(reply)

        async def patch(self, request: Request):
            WithdrawChoice.model_validate(request.data)
            session = await backend(request).read(
                session_token(request), request.scope["state"]["owner"]
            )
            return Response({"trace": trace.withdraw(session)})

        async def delete(self, request: Request):
            return await _reset_session(request, backend(request), trace)

    return SessionView


def _refund_proof(request: Request):
    scope = request.scope
    return scope["state"]["edge_identity"].refund_proof(scope["headers"])


# Overviews wait briefly in a fair line with one place per owner and per
# source network, so one network cannot keep the only overview running. The
# wait and the overview call together stay within the proxies' timeouts.
OVERVIEW_WAITING = 4
OVERVIEW_WAIT_SECONDS = 15


def _trace_policy_view(
    sessions: Sessions, trace: SearchTrace, settings: WebSettings
):
    class TracePolicyView(WebsiteView):
        http_method_names: ClassVar[list[str]] = ["get"]
        public_reply: ClassVar[dict[str, str]] = {"GET": "tracePolicy"}

        async def get(self, request: Request):
            public = request.scope["state"]["public_entry"]
            policy = trace.policy(sessions, replay_consent=True, public=public)
            records = await asyncio.to_thread(settings.records.public)
            value = {"records": records, **settings.data_users}
            return Response({**policy, **value, **site.PUBLIC})

    return TracePolicyView


async def _request_overview(
    request: Request,
    session: Session,
    payload: UserOverview,
    upstream: Upstream,
    line: FairQueue,
    trace: SearchTrace,
    store: Sessions,
    admission: Sessions,
    events: AppEventSink | None,
):
    event = OverviewEvent(
        request.scope["state"]["request_id"],
        store.event_session_id(session),
        payload.version,
    )
    try:
        return await admitted_overview(
            session,
            payload.version,
            upstream,
            line,
            problem,
            event,
            latest=partial(
                store.read,
                session_token(request),
                request.scope["state"]["owner"],
            ),
            trace=trace,
            locale=payload.locale,
            **_admission_keys(request, session, admission),
        )
    finally:
        if events is not None:
            events.submit(event)


def create_app(
    settings: WebSettings | None = None,
    upstream: Upstream | None = None,
    sessions: Sessions | None = None,
    trace_sink: TraceSink | None = None,
):
    settings = settings or WebSettings.from_environment()
    identity = EdgeIdentity(settings.edge_secret_file)
    upstream = upstream or Upstream(settings)
    sessions = sessions or session_store(settings)
    captured = capture_store(settings, sessions)
    stores = (sessions,) if captured is sessions else (captured, sessions)

    def backend(request: Request):
        if (
            captured is not sessions
            and session_token(request) in captured.items
        ):
            return captured
        return sessions

    slots = Slots(UPSTREAM_TURNS, private_reserve=1)
    # Overviews share the API answer runner and stay one per session turn.
    overview_line = FairQueue(
        1,
        waiting=OVERVIEW_WAITING,
        private_reserve=1,
        wait_seconds=OVERVIEW_WAIT_SECONDS,
        observe=mark_event,
    )
    sink = trace_sink or TraceSink(settings.trace_root, settings.trace_limits)
    trace = SearchTrace(settings, sink)
    events = configured_events("bff")
    interaction_request = TypeAdapter(BrowserInteraction)

    class HealthView(WebsiteView):
        http_method_names: ClassVar[list[str]] = ["get"]
        public_reply: ClassVar[dict[str, str]] = {"GET": "health"}

        async def get(self, request: Request):
            await sessions.check()
            return Response({"status": "ok"})

    class AccessView(WebsiteView):
        http_method_names: ClassVar[list[str]] = ["get"]
        public_reply: ClassVar[dict[str, str]] = {"GET": "access"}

        async def get(self, request: Request):
            version = _access_version(request)
            access = request.scope["state"]["access"]
            notice = await asyncio.to_thread(
                public_notice, settings.projected_notice_root
            )
            return Response(
                {
                    **access.payload(),
                    **({"site_notice": notice} if notice is not None else {}),
                    **site.PUBLIC,
                    **settings.extensions.offer(),
                    "trace_policy": trace.policy(
                        sessions,
                        replay_consent=version == "3",
                        public=request.scope["state"]["public_entry"],
                    ),
                }
            )

    class OverviewView(WebsiteView):
        http_method_names: ClassVar[list[str]] = ["post"]
        public_reply: ClassVar[dict[str, str]] = {"POST": "overview"}

        async def post(self, request: Request):
            payload = UserOverview.model_validate(request.data)
            store = backend(request)
            async with store.overview(
                session_token(request),
                request.scope["state"]["owner"],
                payload.version,
            ) as session:
                return await _request_overview(
                    request,
                    session,
                    payload,
                    upstream,
                    overview_line,
                    trace,
                    store,
                    sessions,
                    events,
                )

    class TurnView(WebsiteView):
        http_method_names: ClassVar[list[str]] = ["post"]
        public_reply: ClassVar[dict[str, str]] = {"POST": "turn"}

        async def post(self, request: Request):
            response = await _observe_website_turn(
                request,
                upstream,
                backend(request),
                sessions,
                slots,
                trace,
                settings.revision,
                events,
            )
            # The API never admitted a busy turn, so the entrance may
            # release the quota it counted for this request.
            if response.data.get("error") == {"code": "busy"}:
                proof = _refund_proof(request)
                if proof is not None:
                    response[QUOTA_REFUND] = proof
            return response

    class InteractionView(WebsiteView):
        http_method_names: ClassVar[list[str]] = ["post"]

        async def post(self, request: Request):
            payload = interaction_request.validate_python(request.data)
            store = backend(request)
            state = request.scope["state"]
            await record_interaction(
                events,
                store,
                session_token(request),
                state["owner"],
                payload,
                state["request_id"],
            )
            return Response(status=204)

    return WebBoundary(
        application(
            [
                path("healthz", HealthView.as_view()),
                path("api/access", AccessView.as_view()),
                path(
                    "trace-policy.json",
                    _trace_policy_view(sessions, trace, settings).as_view(),
                ),
                path(
                    "api/session",
                    _session_view(
                        sessions,
                        captured,
                        backend,
                        trace,
                        settings,
                        upstream,
                    ).as_view(),
                ),
                path("api/turn", TurnView.as_view()),
                path("api/overview", OverviewView.as_view()),
                path("api/interactions", InteractionView.as_view()),
            ],
            lifespan=_lifecycle(stores, sink, settings.trace_limits, events),
            failure_response=_internal_error,
        ),
        settings,
        identity,
    )
