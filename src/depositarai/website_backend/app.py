"""Same-origin website API. Browser tokens are not GPU service credentials."""

import asyncio
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager, nullcontext
from typing import Any, ClassVar

from django.http import (
    HttpResponse,
    HttpResponseBase,
    HttpResponseRedirect,
)
from django.urls import path, re_path
from pydantic import TypeAdapter, ValidationError
from rest_framework.exceptions import MethodNotAllowed
from rest_framework.request import Request
from rest_framework.response import Response

from depositarai import site
from depositarai.api.shared.admission import (
    CHARGED_HEADER,
    SEARCH_CAPACITY,
    SEARCH_WAITING,
    ConcurrencyLimit,
)
from depositarai.http_server.app_events import (
    AppEventSink,
    configured_events,
)
from depositarai.http_server.application import (
    Application,
    application,
    route_classes,
)
from depositarai.http_server.request_audit import mark_refusal
from depositarai.http_server.views import APIView
from depositarai.trace.contract import CaptureChoice
from depositarai.trace.limits import TraceLimits
from depositarai.trace.worker import TraceSink

from .boundary import WebBoundary, WebsiteResponse, internal_error, problem
from .catalog_page import MISSING, catalog_page
from .dataset_page import dataset_view
from .identity import (
    QUOTA_REFUND,
    EdgeIdentity,
)
from .interactions import (
    BrowserInteraction,
    record_interaction,
)
from .overview import (
    Overviews,
    UserOverview,
    waiting_line,
)
from .public_reply import (
    SUMMARY_HEADER,
    browser_turn,
    current_page,
    filter_headers,
    public_reply,
)
from .session_status import (
    change_session,
    session_status,
    session_token,
)
from .sessions import (
    SessionError,
    Sessions,
)
from .settings import WebSettings
from .site_notice import public_notice
from .stores import capture_store, session_store
from .trace import SearchTrace, open_shared_session, utc_now
from .turn import observe_website_turn
from .upstream import Upstream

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
            # A question that stops this early has no other record.
            mark_refusal(exc.code)
            return problem(exc.status, exc.code)
        if isinstance(exc, ValidationError):
            return problem(422, "invalid_request")
        if isinstance(exc, MethodNotAllowed):
            return problem(405, "method_not_allowed")
        raise exc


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


def _source_view(settings: WebSettings):
    class SourceView(APIView):
        http_method_names: ClassVar[list[str]] = ["get", "head"]

        async def get(self, request: Request):
            return HttpResponseRedirect(settings.source_address)

        async def head(self, request: Request):
            return await self.get(request)

    return SourceView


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
    sink = trace_sink or TraceSink(settings.trace_root, settings.trace_limits)
    trace = SearchTrace(settings, sink)
    events = configured_events("bff")
    overviews = Overviews(upstream, waiting_line(), trace, sessions, events)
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
                return await overviews.summarize(
                    request, session, payload, store
                )

    class TurnView(WebsiteView):
        http_method_names: ClassVar[list[str]] = ["post"]
        public_reply: ClassVar[dict[str, str]] = {"POST": "turn"}

        async def post(self, request: Request):
            response = await observe_website_turn(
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
        path("source", _source_view(settings).as_view()): "static",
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
