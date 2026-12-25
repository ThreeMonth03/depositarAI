"""Private conversation API with bounded, authenticated search turns."""

import asyncio
import re
from contextlib import (
    AbstractContextManager,
    asynccontextmanager,
    nullcontext,
)
from typing import ClassVar

from django.http import HttpResponse, JsonResponse
from django.urls import path, re_path
from pydantic import TypeAdapter, ValidationError
from rest_framework.exceptions import APIException
from rest_framework.response import Response

from depositarai.api.retrieval.engine import RetrievalEngine, bounded_facets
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
from depositarai.api.shared.backend import BackendFailure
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
from depositarai.api.shared.model_slots import model_caller
from depositarai.api.shared.readiness import BackendReadiness
from depositarai.api.shared.stage_contract import OverviewStage, TurnStages
from depositarai.api.shared.stages import (
    MAX_OVERVIEW_RESPONSE_BYTES,
    MAX_STAGE_BYTES,
    STAGE_METRICS_HEADER,
    STAGE_TRACE_HEADER,
    capture_stages,
)
from depositarai.eligibility import CHECKED_AT, EligibilityError
from depositarai.http_server.app_events import (
    EVENT_SESSION_HEADER,
    EVENT_SESSION_PATTERN,
    ModelExchangeEvent,
    TurnEvent,
    configured_events,
    observe_turn,
)
from depositarai.http_server.application import application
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
from .wire.public_replies import OverviewRequest
from .wire.turn_replies import (
    OVERVIEW_PUBLISHER_HEADER,
    TURN_CONTRACT_HEADER,
    TurnResponse,
)
from .wire.types import EligibilityCheck, EligibilityReply, TurnRequest


def error_response(status, request_id, retry_after=2):
    data, headers = error_details(status, request_id, retry_after)
    return Response(data, status=status, headers=headers)


def _turn_response_limit(data):
    cards = (data.get("search") or {}).get("cards", ())
    return MAX_TURN_RESPONSE_BYTES + sum(
        published_language_bytes(card.get("language", []))
        + card_presentation_bytes(card.get("presentation"))
        for card in cards
    )


def _turn_response_budget(data):
    limit = _turn_response_limit(data)
    if (data.get("search") or {}).get("facets"):
        return limit - 32 * 1024
    return limit


def _fit_turn_facets(data):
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


def _compact_selected_facets(facets, applied):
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


def _fit_card_details(cards, available, reserve):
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


def score_session(request, key) -> ScoreSession | None:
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


def admission_keys(request):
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

    def handle_exception(self, exc):
        if not isinstance(exc, APIException):
            raise exc
        return error_response(
            exc.status_code, self.request.scope["state"]["request_id"]
        )


class Health(PrivateView):
    http_method_names: ClassVar[list[str]] = ["get"]

    async def get(self, _request):
        return Response({"status": "ok"})


def checked_timestamp(root):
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


async def eligibility_metrics(request, settings):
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

    async def get(self, request):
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
    service_settings = None

    async def post(self, request):
        try:
            check = EligibilityCheck.model_validate(request.data)
        except ValidationError:
            return error_response(422, request.scope["state"]["request_id"])
        try:
            eligible = withdrawals(self.service_settings).ids.isdisjoint(
                check.dataset_ids
            )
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

    async def get(self, request):
        readiness, retrieval = self.readiness, self.retrieval
        assert readiness is not None and retrieval is not None
        try:
            with model_caller(request.scope["state"]["request_id"]):
                report, _ = await asyncio.gather(
                    readiness.check(), retrieval.preload_facets()
                )
            return Response(report)
        except (BackendFailure, Busy):
            return error_response(503, request.scope["state"]["request_id"])


def _attach_stages(response, trace, payload):
    if trace is None:
        return
    try:
        if isinstance(payload, OverviewRequest):
            stages = OverviewStage.model_validate(
                trace.overview_data(
                    payload.dataset_ids,
                    response.data["status"],
                    response.data["timing_ms"],
                )
            ).model_dump()
            limit = MAX_OVERVIEW_RESPONSE_BYTES
        else:
            stages = TurnStages.model_validate(trace.turn_data()).model_dump()
            limit = _turn_response_budget(response.data)
        if len(JSONRenderer().render(stages)) > MAX_STAGE_BYTES:
            return
        data = {**response.data, "stage_trace": stages}
        if len(JSONRenderer().render(data)) <= limit:
            response.data = data
    except (ValueError, TypeError, RecursionError):
        # Capture projection is independent of admitting or returning a turn.
        pass


class SlotSearch(PrivateView):
    """Validate one request and run it within the engine's admission."""

    http_method_names: ClassVar[list[str]] = ["post"]
    request_model: TypeAdapter | None = None
    public_plain_slots = None

    async def run(self, payload, request_id, keys):
        raise NotImplementedError

    async def post(self, request):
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
        self, request, payload, request_id
    ) -> AbstractContextManager[TurnEvent | None]:
        return nullcontext()

    async def execute(self, request, payload, request_id, keys, event):
        value = None
        with (
            capture_stages(
                request.headers.get(STAGE_TRACE_HEADER) == "1",
                metrics=request.headers.get(STAGE_METRICS_HEADER) == "1",
            ) as trace,
            model_caller(request_id, keys[1]),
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
        if value is not None:
            _attach_stages(response, trace, payload)
        if event is not None:
            event.http_status = response.status_code
            if value is None:
                event.reason = ERRORS.get(response.status_code, ERRORS[500])[0]
            else:
                event.returned(value)
        return response

    def respond(self, value):
        if value.status == "degraded":
            mark_event("degraded")
        return Response(
            self.response_data(value),
            status=503 if value.status == "unavailable" else 200,
        )

    def response_data(self, value):
        data = value.model_dump()
        if isinstance(value, TurnResponse) and (
            details := notice_details(value)
        ):
            data["notice_details"] = details
        return data


class Turn(SlotSearch):
    engine: ConversationEngine | None = None
    request_model = TypeAdapter(TurnRequest | ConditionEditRequest)
    events = None

    def observe(self, request, payload, request_id):
        if self.events is None:
            return nullcontext()
        session_id = request.headers.get(EVENT_SESSION_HEADER, "")
        return observe_turn(
            self.events,
            request_id,
            request.data.get("query"),
            session_id=(
                session_id
                if EVENT_SESSION_PATTERN.fullmatch(session_id)
                else None
            ),
            scope_override=getattr(payload, "scope_override", False),
        )

    async def run(self, payload, request_id, keys):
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

    def response_data(self, value):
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


class Overview(SlotSearch):
    engine: OverviewEngine | None = None
    request_model = TypeAdapter(OverviewRequest)

    async def run(self, payload, request_id, keys):
        # Overviews follow admitted turns one to one, so turn fairness
        # already bounds them per client.
        engine = self.engine
        assert engine is not None
        return await engine.overview(payload, request_id)


async def missing_endpoint(request):
    data, headers = error_details(404, request.scope["state"]["request_id"])
    return JsonResponse(data, status=404, headers=headers)


def _model_backend(settings, events):
    def observe(*values):
        events.submit(ModelExchangeEvent(*values))

    tuned = max(
        settings.turn_slots, settings.scope_slots, settings.answer_slots
    )
    return ConversationBackend(
        settings=settings,
        turn_slots=settings.turn_slots,
        scope_slots=settings.scope_slots,
        answer_slots=settings.answer_slots,
        observe_model=observe if tuned > 1 and events is not None else None,
    )


def create_app(settings=None, backend=None, queue=None):
    settings = settings or Settings.from_environment()
    events = configured_events("api")
    uses_local_backend = backend is None
    if backend is None:
        backend = _model_backend(settings, events)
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
    # Keep legacy readiness placement at one turn. With pipelining, readiness
    # has its own request slot and priority at the contended embedding runner.
    overviews = OverviewEngine(settings, backend, slots=Slots(1))
    readiness = BackendReadiness(
        backend, slots=slots if settings.turn_slots == 1 else FairQueue()
    )

    @asynccontextmanager
    async def lifespan(_app):
        if uses_local_backend:
            # Scope needs the verified key index before its stage timer starts.
            await asyncio.to_thread(public_keys, settings)
        engine.search.start_facet_preload()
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
