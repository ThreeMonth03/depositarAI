"""Same-origin website API. Browser tokens are not GPU service credentials."""

import asyncio
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager, nullcontext
from functools import partial
from typing import Any, ClassVar

from django.http import HttpResponse, HttpResponseBase
from django.urls import path, re_path
from pydantic import Field, TypeAdapter, ValidationError
from rest_framework.exceptions import MethodNotAllowed
from rest_framework.request import Request
from rest_framework.response import Response

from depositarai import site
from depositarai.api.conversation.wire.public_replies import OverviewLanguage
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.admission import (
    CHARGED_HEADER,
    SEARCH_CAPACITY,
    SEARCH_WAITING,
    Busy,
    ConcurrencyLimit,
    FairQueue,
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
from depositarai.http_server.application import (
    Application,
    application,
    route_classes,
)
from depositarai.http_server.body import TURN_HEADER
from depositarai.http_server.request_audit import (
    mark_event,
    mark_refusal,
)
from depositarai.http_server.views import APIView
from depositarai.query_text import message_refusal
from depositarai.trace.contract import (
    CaptureChoice,
)
from depositarai.trace.limits import TraceLimits
from depositarai.trace.worker import TraceSink

from .boundary import WebBoundary, internal_error, problem
from .catalog_page import MISSING, catalog_page
from .dataset_page import dataset_view
from .identity import (
    QUOTA_REFUND,
    EdgeIdentity,
)
from .interactions import (
    BrowserInteraction,
    interaction_proofs,
    record_interaction,
)
from .public_reply import (
    SUMMARY_HEADER,
    browser_turn,
    current_page,
    filter_headers,
    public_reply,
)
from .session_limits import MAX_QUESTIONS
from .session_status import (
    add_turn_metadata,
    change_session,
    has_catalog_total,
    read_attempt,
    session_status,
    session_token,
)
from .sessions import (
    SavedReply,
    Session,
    SessionError,
    Sessions,
    encode_session,
)
from .settings import WebSettings
from .site_notice import public_notice
from .stores import capture_store, session_store
from .trace import SearchTrace, open_shared_session, utc_now
from .turn import WebsiteResponse, queue_overview, send_turn_and_update_session
from .upstream import Upstream, turn_budget
from .user_turn import UserConditionTurn, UserTurn, upstream_turn, user_turn


class UserOverview(StrictModel):
    version: int = Field(ge=1, le=MAX_QUESTIONS)
    locale: OverviewLanguage | None = None
    manual: bool = False

    def suppressed(self, request: Request):
        return not self.manual and request.scope["state"]["summary_on_request"]


# The API's waiting line is the only queue. This cap only keeps open turn
# requests well below the API server's 16 connections; with room for every
# admitted turn, excess requests still reach the API and get its wait hint.
# The same cap also fits four in-flight turns, four waiters and a plain turn.
UPSTREAM_TURNS = 2 * (SEARCH_CAPACITY + SEARCH_WAITING)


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
                response.data = browser_turn(
                    response.data,
                    state["key_file"],
                    current=current_page(request),
                )
                if state["summary_on_request"]:
                    response[SUMMARY_HEADER] = "manual"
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
        if shape == "sessionStatus" and "extension" in data:
            return "extension"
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


def _may_search_anyway(
    session: Session, payload: UserTurn, result: dict[str, Any]
):
    """The API searches a refused question only before the first search."""
    if result["status"] != "rejected":
        return False
    if result["reason"] == "distress":
        return payload.version == 0
    return result["reason"] == "off_topic" and not session.state.has_search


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
    count_snapshot: tuple[str, str] | None,
):
    if response.status_code != 200 or upstream_result is None:
        return
    result = response.data["result"]
    if isinstance(payload, UserTurn) and _may_search_anyway(
        session, payload, result
    ):
        result["search_anyway"] = sessions.search_anyway_token(
            session,
            payload.query,
            judged=not upstream_result.log_without_question,
        )
    if session.version == payload.version:
        if attempt is not None and result["reason"] == "distress":
            # The reply is fixed. Keep neither the question nor the state,
            # which the reader can take from the unchanged conversation.
            fields = (
                "status",
                "reason",
                "message",
                "notice_details",
                "search_anyway",
                "timing_ms",
                "notices",
                "search",
            )
            session.help_reply = (
                attempt[1],
                SavedReply(
                    revision=revision,
                    result={k: result[k] for k in fields if k in result},
                    context_used=response.data["context_used"],
                ),
            )
        add_turn_metadata(
            response, session, sessions, revision, operator=operator
        )
        return  # Nothing was committed, so there is no turn to rate.
    response.data["interaction"] = interaction_proofs(session, result)
    session.last_attempt = attempt[1] if attempt is not None else None
    session.saved_reply = (
        SavedReply(
            revision=revision,
            result=result,
            context_used=response.data["context_used"],
            catalog_record_id=upstream_result.catalog_record_id,
            count_snapshot=count_snapshot,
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
    slots: ConcurrencyLimit,
    trace: SearchTrace,
    revision: str,
    event: TurnEvent,
):
    header = request.headers.get(TURN_HEADER)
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
            async with (
                turn_budget(),
                sessions.turn(
                    session_token(request),
                    payload.version,
                    request.scope["state"]["owner"],
                    attempt=attempt[1] if attempt is not None else None,
                    protect_attempt=attempt is not None and attempt[2],
                ) as session,
            ):
                event.session_id = sessions.event_session_id(session)
                turn = upstream_turn(payload, session, sessions, context)
                event.scope_override = getattr(turn, "scope_override", False)
                # The API chooses the kind of answer. Bracket recoverable
                # questions with the catalog and withdrawal identities.
                # The turn uses the first reply for its contract too.
                before = (
                    await upstream.catalog_snapshot()
                    if attempt
                    and (isinstance(turn, TurnRequest) or turn.count_selection)
                    else None
                )
                response, upstream_result = await send_turn_and_update_session(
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
                count_snapshot = None
                if (
                    before is not None
                    and has_catalog_total(response.data.get("result", {}))
                    and before == await upstream.catalog_snapshot()
                ):
                    count_snapshot = before
                _record_turn(
                    response,
                    session,
                    sessions,
                    attempt,
                    revision,
                    payload,
                    upstream_result,
                    count_snapshot=count_snapshot,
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
    slots: ConcurrencyLimit,
    trace: SearchTrace,
    revision: str,
    events: AppEventSink | None,
):
    data: Any = request.data
    try:
        payload = user_turn(data)
    except ValidationError:
        reason = message_refusal(data)
        mark_refusal(reason)
        if reason == "query invisible characters":
            # Nobody can find such a character without being told.
            return problem(422, "invisible_characters")
        raise
    except SessionError as error:
        mark_refusal(error.code)
        raise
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
        if event.session_id is None and event.reason is not None:
            # The line of a turn needs its conversation.
            mark_refusal(event.reason)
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
    if settings.literal_search or (not public and settings.trace_root is None):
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
                "extensions": 0,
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
            return await change_session(request, backend(request), trace)

        async def delete(self, request: Request):
            return await _reset_session(request, backend(request), trace)

    return SessionView


def _refund_busy_turn(request: Request, response: WebsiteResponse):
    """Only a busy turn that started no model work earns a refund."""
    if response.data.get("error") != {"code": "busy"}:
        return
    if response.charged:
        response[CHARGED_HEADER] = "1"
        return
    proof = _refund_proof(request)
    if proof is not None:
        response[QUOTA_REFUND] = proof


def _refund_proof(request: Request):
    scope = request.scope
    return scope["state"]["edge_identity"].refund_proof(scope["headers"])


# Overviews wait briefly in a fair line with one place per owner and per
# source network, so one network cannot keep the only overview running. The
# wait and the overview call together stay within the proxies' timeouts.
OVERVIEW_WAITING = 4
OVERVIEW_WAIT_SECONDS = 15


def catalog_view(settings: WebSettings):
    class CatalogView(APIView):
        http_method_names: ClassVar[list[str]] = ["get", "head"]

        async def get(self, request: Request):
            if not settings.features.get("features", {}).get(
                "catalog_file", True
            ):
                return HttpResponse(status=404)
            page = catalog_page(settings.public_origin or settings.origin)
            if page is None:
                return HttpResponse(MISSING.encode(), status=404)
            html, policy = page
            return HttpResponse(
                html.encode(), headers={"Content-Security-Policy": policy}
            )

        async def head(self, request: Request):
            return await self.get(request)

    return CatalogView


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
        return await queue_overview(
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
            include_fields=current_page(request),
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

    slots = ConcurrencyLimit(UPSTREAM_TURNS, private_reserve=1)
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
            if payload.suppressed(request) or settings.literal_search:
                # Old pages already hide this answer. Keep the one-use offer.
                return problem(409, "overview_unavailable")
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
            _refund_busy_turn(request, response)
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

    routes = {
        path("healthz", HealthView.as_view()): "health",
        path("catalog", catalog_view(settings).as_view()): "static",
        re_path("^dataset/", dataset_view(upstream).as_view()): "static",
        path("api/access", AccessView.as_view()): "session",
        path(
            "trace-policy.json",
            _trace_policy_view(sessions, trace, settings).as_view(),
        ): "static",
        path(
            "api/session",
            _session_view(
                sessions, captured, backend, trace, settings, upstream
            ).as_view(),
        ): "session",
        path("api/turn", TurnView.as_view()): "turn",
        path("api/overview", OverviewView.as_view()): "overview",
        path("api/interactions", InteractionView.as_view()): "interaction",
    }
    return WebBoundary(
        application(
            routes,
            lifespan=_lifecycle(stores, sink, settings.trace_limits, events),
            failure_response=internal_error,
        ),
        settings,
        identity,
        routes=route_classes(routes),
        events=events,
    )
