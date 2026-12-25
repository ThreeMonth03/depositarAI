"""Private conversation API with bounded, authenticated search turns."""

import asyncio
import json
import re
from collections.abc import Mapping, Sequence
from contextlib import (
    AbstractContextManager,
    asynccontextmanager,
    nullcontext,
)
from pathlib import Path
from typing import Any, ClassVar, Generic, TypeVar

from django.core.handlers.asgi import ASGIRequest
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import path, re_path
from pydantic import TypeAdapter, ValidationError
from rest_framework.exceptions import APIException
from rest_framework.request import Request
from rest_framework.response import Response

from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.facets import bounded_facets
from depositarai.api.retrieval.metadata import (
    card_presentation_bytes,
    published_language_bytes,
)
from depositarai.api.shared.admission import (
    CLIENT_HEADER,
    MAX_REPLAY_BYTES,
    MAX_TURN_RESPONSE_BYTES,
    NETWORK_HEADER,
    PLAIN_SEARCH_SLOTS,
    PUBLIC_PLAIN_SLOTS,
    RERANK_REPLAY_FIELD,
    RERANK_REPLAY_HEADER,
    SESSION_EXPIRY_HEADER,
    SESSION_HEADER,
    SESSION_TTL_SECONDS,
    Busy,
    FairQueue,
    ScoreSession,
    Slots,
)
from depositarai.api.shared.backend import BackendFailure, LocalBackend
from depositarai.api.shared.catalog import public_keys, withdrawals
from depositarai.api.shared.config import (
    CONVERSATION_CONTRACT_VERSION,
    Settings,
)
from depositarai.api.shared.middleware import (
    ERRORS,
    BoundaryMiddleware,
    error_details,
    internal_error,
)
from depositarai.api.shared.model_calls import ModelCalls
from depositarai.api.shared.model_slots import model_caller
from depositarai.api.shared.readiness import BackendReadiness
from depositarai.api.shared.stage_contract import OverviewStage, TurnStages
from depositarai.api.shared.stages import (
    MAX_OVERVIEW_RESPONSE_BYTES,
    MAX_STAGE_BYTES,
    STAGE_METRICS_HEADER,
    STAGE_TRACE_HEADER,
    StageTrace,
    capture_stages,
)
from depositarai.eligibility import CHECKED_AT, EligibilityError
from depositarai.http_server.app_events import (
    EVENT_SESSION_HEADER,
    EVENT_SESSION_PATTERN,
    TurnEvent,
    configured_events,
    observe_turn,
)
from depositarai.http_server.application import Application, application
from depositarai.http_server.request_audit import mark_event
from depositarai.http_server.views import APIView, JSONRenderer
from depositarai.serialization import canonical_json

from .agents.load import extensions_from_environment
from .conversation_backend import ConversationBackend
from .engine import ConversationEngine
from .overview.reply import OverviewEngine
from .wire.condition_edits import (
    ConditionEditRequest,
    InvalidCatalogConditionError,
)
from .wire.notice_codes import notice_details
from .wire.public_replies import (
    OVERVIEW_COUNTS_HEADER,
    OverviewRequest,
    OverviewResponse,
)
from .wire.turn_replies import (
    OVERVIEW_PUBLISHER_HEADER,
    TURN_CONTRACT_HEADER,
    TurnResponse,
)
from .wire.types import EligibilityCheck, EligibilityReply, TurnRequest

_Payload = TypeVar(
    "_Payload", TurnRequest | ConditionEditRequest, OverviewRequest
)


def error_response(status: int, request_id: str, retry_after: int = 2):
    data, headers = error_details(status, request_id, retry_after)
    return Response(data, status=status, headers=headers)


def _turn_response_limit(data: Mapping[str, Any]):
    cards = (data.get("search") or {}).get("cards", ())
    return MAX_TURN_RESPONSE_BYTES + sum(
        published_language_bytes(card.get("language", []))
        + card_presentation_bytes(card.get("presentation"))
        for card in cards
    )


def _turn_response_budget(data: Mapping[str, Any]):
    limit = _turn_response_limit(data)
    if (data.get("search") or {}).get("facets"):
        return limit - 32 * 1024
    return limit


def _fit_turn_facets(data: dict[str, Any]):
    search = data.get("search") or {}
    if not (facets := search.get("facets")):
        return
    renderer = JSONRenderer()
    remaining = _turn_response_budget(data) - len(renderer.render(data))
    if remaining >= 0:
        return
    del search["facets"]
    hard_room = _turn_response_limit(data) - len(renderer.render(data))
    field_bytes = len(b',"facets":')
    available = remaining + len(renderer.render(facets))
    applied = search["applied_conditions"]
    choices = bounded_facets(facets, applied, available)
    if len(renderer.render(choices)) > available:
        choices = _compact_selected_facets(choices, applied)
    if hard_room >= 0:
        if len(renderer.render(choices)) + field_bytes <= hard_room:
            search["facets"] = choices
        return

    # Even with facets omitted, this reply exceeds the BFF's limit.
    reserve = min(16 * 1024, len(renderer.render(facets)))
    available = _fit_card_details(search["cards"], available, reserve)
    search["facets"] = bounded_facets(facets, applied, available)


def _compact_selected_facets(
    facets: Mapping[str, Sequence[Mapping[str, Any]]],
    applied: Mapping[str, Any] | None,
):
    """Reuse full selected labels already present in applied conditions."""
    compact = {}
    for field, options in facets.items():
        group = (applied or {}).get(field) or {}
        labels = [*group.get("include", ()), *group.get("exclude", ())]
        compact[field] = [
            {
                "selected": labels.index(option["value"]),
                "count": option["count"],
            }
            for option in options
        ]
    return compact


def _fit_card_details(
    cards: Sequence[dict[str, Any]], available: int, reserve: int
):
    """Remove lower-ranked preview details at whole-item boundaries."""
    renderer = JSONRenderer()
    for field in ("resource_context", "resource_formats"):
        for card in reversed(cards):
            values = card[field]
            while values and available < reserve:
                value = values.pop()
                available += len(renderer.render(value)) + bool(values)
            if available >= reserve:
                return available
    return available


def score_session(request: Request, key: str | None) -> ScoreSession | None:
    expiry = request.headers.get(SESSION_EXPIRY_HEADER)
    if expiry is None:
        return None
    if key is None or re.fullmatch(r"[0-9]{1,13}", expiry) is None:
        raise ValueError("invalid session expiry")
    session = ScoreSession(key, int(expiry))
    # A small wall-clock difference can exist across an authenticated hop.
    if 0 < session.seconds_left() <= SESSION_TTL_SECONDS + 5:
        return session
    return None


def admission_keys(request: Request):
    """Return the caller's opaque client, network and session keys.

    Only the website sets them, over the authenticated service channel; a
    browser cannot reach this API. A direct call may omit them.
    """
    keys = tuple(
        request.headers.get(name)
        for name in (CLIENT_HEADER, NETWORK_HEADER, SESSION_HEADER)
    )
    for value in keys:
        if value is not None and re.fullmatch(r"[0-9a-f]{64}", value) is None:
            raise ValueError("invalid admission key")
    client, network, session = keys
    return client, network, score_session(request, session)


class PrivateView(APIView):
    """Keep expected framework errors within the private contract."""

    def handle_exception(self, exc: Exception):
        if not isinstance(exc, APIException):
            raise exc
        return error_response(
            exc.status_code, self.request.scope["state"]["request_id"]
        )


class Health(PrivateView):
    http_method_names: ClassVar[list[str]] = ["get"]

    async def get(self, _request: Request):
        return Response({"status": "ok"})


def checked_timestamp(root: Path | None):
    if root is not None:
        try:
            with (root / CHECKED_AT).open("rb") as handle:
                value = handle.read(13)
        except OSError:
            pass
        else:
            if len(value) <= 12 and value.isdigit():
                return int(value)
    return 0


async def eligibility_metrics(request: HttpRequest, settings: Settings):
    if request.method != "GET":
        return HttpResponse(status=405, headers={"Allow": "GET"})
    try:
        count = len(withdrawals(settings).datasets)
    except EligibilityError:
        return HttpResponse(status=503)
    checked = checked_timestamp(settings.eligibility_root)
    metrics = (
        "# TYPE depositar_eligibility_checked_timestamp_seconds gauge\n"
        f"depositar_eligibility_checked_timestamp_seconds {checked}\n"
        "# TYPE depositar_eligibility_entries gauge\n"
        f"depositar_eligibility_entries {count}\n"
    )
    return HttpResponse(
        metrics.encode("ascii"),
        content_type="text/plain; version=0.0.4; charset=utf-8",
    )


class Version(PrivateView):
    http_method_names: ClassVar[list[str]] = ["get"]
    # Not ``settings``: DRF views read their framework settings from it.
    service_settings: Settings | None = None

    async def get(self, request: Request):
        settings = self.service_settings
        assert settings is not None
        try:
            eligibility = withdrawals(settings).report()
        except EligibilityError:
            return error_response(503, request.scope["state"]["request_id"])
        return Response(
            {
                "revision": settings.revision,
                "catalog_manifest_sha256": settings.manifest_sha256,
                "conversation_contract_version": (
                    CONVERSATION_CONTRACT_VERSION
                ),
                "geography": False,
                "persistent_memory": False,
                "free_text_search_answers": False,
                "dataset_overview": True,
                "filter_scope": "index_prefilter",
                # Release acceptance compares this with the state file.
                "eligibility": eligibility,
            }
        )


class CheckEligibility(PrivateView):
    http_method_names: ClassVar[list[str]] = ["post"]
    service_settings: Settings | None = None

    async def post(self, request: Request):
        settings = self.service_settings
        assert settings is not None
        try:
            check = EligibilityCheck.model_validate(request.data)
        except ValidationError:
            return error_response(422, request.scope["state"]["request_id"])
        try:
            eligible = withdrawals(settings).ids.isdisjoint(check.dataset_ids)
        except EligibilityError:
            reply = EligibilityReply(status="unavailable")
            return Response(reply.model_dump(), status=503)
        reply = EligibilityReply(
            status="eligible" if eligible else "ineligible"
        )
        return Response(reply.model_dump())


class Ready(PrivateView):
    http_method_names: ClassVar[list[str]] = ["get"]
    readiness: BackendReadiness | None = None
    retrieval: RetrievalEngine | None = None

    async def get(self, request: Request):
        readiness, retrieval = self.readiness, self.retrieval
        assert readiness is not None and retrieval is not None
        try:
            report, _ = await asyncio.gather(
                readiness.check(), retrieval.facets.wait_for_preload()
            )
            return Response(report)
        except (BackendFailure, Busy):
            return error_response(503, request.scope["state"]["request_id"])


def _attach_stages(
    response: Response,
    trace: StageTrace | None,
    payload: TurnRequest | ConditionEditRequest | OverviewRequest,
):
    if trace is None:
        return
    data: Any = response.data
    try:
        if isinstance(payload, OverviewRequest):
            stages = OverviewStage.model_validate(
                trace.overview_data(
                    payload.dataset_ids,
                    data["status"],
                    data["timing_ms"],
                )
            ).model_dump()
            limit = MAX_OVERVIEW_RESPONSE_BYTES
        else:
            stages = TurnStages.model_validate(trace.turn_data()).model_dump()
            limit = _turn_response_budget(data)
        if len(JSONRenderer().render(stages)) > MAX_STAGE_BYTES:
            return
        data = {**data, "stage_trace": stages}
        if len(JSONRenderer().render(data)) <= limit:
            response.data = data
    except (ValueError, TypeError, RecursionError):
        # Capture projection is independent of admitting or returning a turn.
        pass


_Reply = TypeVar("_Reply", TurnResponse, OverviewResponse)


class SlotSearch(PrivateView, Generic[_Payload, _Reply]):
    """Validate one request and run it within the engine's admission."""

    http_method_names: ClassVar[list[str]] = ["post"]
    request_model: TypeAdapter[_Payload] | None = None
    public_plain_slots = None

    async def run(
        self,
        payload: _Payload,
        request_id: str,
        keys: tuple[str | None, str | None, ScoreSession | None],
    ):
        raise NotImplementedError

    async def post(self, request: Request):
        request_id = request.scope["state"]["request_id"]
        try:
            keys = admission_keys(request)
        except ValueError:
            return error_response(400, request_id)
        adapter = self.request_model
        assert adapter is not None
        try:
            payload = adapter.validate_python(request.data)
        except ValidationError:
            return error_response(422, request_id)
        with self.observe(request, payload, request_id) as event:
            return await self.execute(
                request, payload, request_id, keys, event
            )

    def observe(
        self,
        request: Request,
        payload: _Payload,
        request_id: str,
    ) -> AbstractContextManager[TurnEvent | None]:
        return nullcontext()

    async def execute(
        self,
        request: Request,
        payload: _Payload,
        request_id: str,
        keys: tuple[str | None, str | None, ScoreSession | None],
        event: TurnEvent | None,
    ):
        value = None
        calls = ModelCalls() if event is not None else None
        with (
            capture_stages(
                request.headers.get(STAGE_TRACE_HEADER) == "1",
                metrics=request.headers.get(STAGE_METRICS_HEADER) == "1",
            ) as trace,
            model_caller(keys[1], calls),
        ):
            try:
                value = await self.run(payload, request_id, keys)
            except Busy as busy:
                response = error_response(429, request_id, busy.retry_after)
            except InvalidCatalogConditionError:
                response = error_response(422, request_id)
            except BackendFailure:
                response = error_response(503, request_id)
            else:
                response = self.respond(value)
            finally:
                if event is not None and calls is not None:
                    event.model_calls = calls.snapshot()
                    event.planner_retry_reason = calls.retry_reason
        if value is not None:
            _attach_stages(response, trace, payload)
        if event is not None:
            event.http_status = response.status_code
            if value is None:
                event.reason = ERRORS.get(response.status_code, ERRORS[500])[0]
            else:
                event.returned(value)
        return response

    def respond(self, value: _Reply):
        if value.status == "degraded":
            mark_event("degraded")
        return Response(
            self.response_data(value),
            status=503 if value.status == "unavailable" else 200,
        )

    def response_data(self, value: _Reply):
        data = value.model_dump()
        if isinstance(value, TurnResponse) and (
            details := notice_details(value)
        ):
            data["notice_details"] = details
        return data


class Turn(SlotSearch[TurnRequest | ConditionEditRequest, TurnResponse]):
    engine: ConversationEngine | None = None
    request_model = TypeAdapter(TurnRequest | ConditionEditRequest)
    events = None

    def observe(
        self,
        request: Request,
        payload: TurnRequest | ConditionEditRequest,
        request_id: str,
    ):
        if self.events is None:
            return nullcontext()
        session_id = request.headers.get(EVENT_SESSION_HEADER, "")
        data: Any = request.data
        return observe_turn(
            self.events,
            request_id,
            data.get("query"),
            session_id=(
                session_id
                if EVENT_SESSION_PATTERN.fullmatch(session_id)
                else None
            ),
            scope_override=getattr(payload, "scope_override", False),
        )

    async def run(
        self,
        payload: TurnRequest | ConditionEditRequest,
        request_id: str,
        keys: tuple[str | None, str | None, ScoreSession | None],
    ):
        _, network, _ = keys
        engine = self.engine
        assert engine is not None
        token = PUBLIC_PLAIN_SLOTS.set(
            self.public_plain_slots if network is not None else None
        )
        try:
            return await engine.turn(
                payload,
                request_id,
                *keys,
                capture_replay=self.request.headers.get(RERANK_REPLAY_HEADER)
                == "1",
            )
        finally:
            PUBLIC_PLAIN_SLOTS.reset(token)

    def response_data(self, value: TurnResponse):
        data = super().response_data(value)
        headers = self.request.headers
        if headers.get(OVERVIEW_PUBLISHER_HEADER) != "1" and data["search"]:
            for card in data["search"]["cards"]:
                card.pop("organization_id", None)
        # Remove after 2027-03-31: the previous website requests publisher
        # IDs and strictly validates the old turn and retrieval fields.
        if (
            headers.get(OVERVIEW_PUBLISHER_HEADER) == "1"
            and TURN_CONTRACT_HEADER not in headers
        ):
            if "log_without_question" in data:
                data["private"] = data.pop("log_without_question")
            if data["search"]:
                data["search"]["api_version"] = "1-draft"
        _fit_turn_facets(data)
        replay = value.search._rerank_replay if value.search else None
        if (
            replay is not None
            and len(canonical_json(replay)) <= MAX_REPLAY_BYTES
        ):
            proposed = {**data, RERANK_REPLAY_FIELD: replay}
            renderer = JSONRenderer()
            if len(renderer.render(proposed)) <= _turn_response_budget(
                proposed
            ):
                return proposed
        return data


class Overview(SlotSearch[OverviewRequest, OverviewResponse]):
    engine: OverviewEngine | None = None
    request_model = TypeAdapter(OverviewRequest)

    def respond(self, value: OverviewResponse):
        response = super().respond(value)
        if value._sentence_counts is not None:
            response[OVERVIEW_COUNTS_HEADER] = json.dumps(
                value._sentence_counts
            )
        return response

    async def run(
        self,
        payload: OverviewRequest,
        request_id: str,
        keys: tuple[str | None, str | None, ScoreSession | None],
    ):
        # Overviews follow admitted turns one to one, so turn fairness
        # already bounds them per client.
        engine = self.engine
        assert engine is not None
        return await engine.overview(payload, request_id)


async def missing_endpoint(request: ASGIRequest):
    data, headers = error_details(404, request.scope["state"]["request_id"])
    return JsonResponse(data, status=404, headers=headers)


def _model_backend(settings: Settings):
    return ConversationBackend(
        settings=settings,
        turn_slots=settings.turn_slots,
        scope_slots=settings.scope_slots,
        answer_slots=settings.answer_slots,
    )


def create_app(
    settings: Settings | None = None,
    backend: LocalBackend | None = None,
    queue: FairQueue | None = None,
):
    settings = settings or Settings.from_environment()
    events = configured_events("api")
    uses_local_backend = backend is None
    if backend is None:
        backend = _model_backend(settings)
    slots = (
        queue
        if queue is not None
        else FairQueue(
            settings.turn_slots, private_reserve=1, observe=mark_event
        )
    )
    engine = ConversationEngine(
        settings,
        backend,
        slots=slots,
        extensions=extensions_from_environment(),
    )
    if isinstance(backend, ConversationBackend):
        backend.summary = engine.extensions.summary
    # Keep legacy readiness placement at one turn. With pipelining, readiness
    # has its own request slot and priority at the contended embedding runner.
    overviews = OverviewEngine(settings, backend, slots=Slots(1), turns=slots)
    readiness = BackendReadiness(
        backend, slots=slots if settings.turn_slots == 1 else FairQueue()
    )

    @asynccontextmanager
    async def lifespan(_app: Application):
        if uses_local_backend:
            # Scope needs the verified key index before its stage timer starts.
            await asyncio.to_thread(public_keys, settings)
        engine.search.facets.start_preload()
        with events.running() if events is not None else nullcontext():
            yield

    app = application(
        [
            path("healthz", Health.as_view()),
            path("metrics", eligibility_metrics, {"settings": settings}),
            path("v1/version", Version.as_view(service_settings=settings)),
            path(
                "v1/eligibility",
                CheckEligibility.as_view(service_settings=settings),
            ),
            path(
                "readyz",
                Ready.as_view(readiness=readiness, retrieval=engine.search),
            ),
            path(
                "v1/turn",
                Turn.as_view(
                    engine=engine,
                    events=events,
                    public_plain_slots=Slots(PLAIN_SEARCH_SLOTS - 1),
                ),
            ),
            path("v1/overview", Overview.as_view(engine=overviews)),
            re_path(r"^", missing_endpoint),
        ],
        lifespan=lifespan,
        failure_response=internal_error,
    )
    return BoundaryMiddleware(
        app, key_file=settings.key_file, max_body_bytes=16 * 1024
    )
