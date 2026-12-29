"""Private conversation API with bounded, authenticated search turns."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import (
    asynccontextmanager,
    nullcontext,
)
from pathlib import Path
from typing import Any, ClassVar, TypeVar

from django.core.handlers.asgi import ASGIRequest
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import path, re_path
from pydantic import TypeAdapter, ValidationError
from rest_framework.exceptions import APIException
from rest_framework.request import Request
from rest_framework.response import Response

from depositarai.api.backend_operations import model_residency
from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.facets import bounded_facets
from depositarai.api.retrieval.schemas import selected_labels
from depositarai.api.shared.admission import (
    CHARGED_HEADER,
    CLIENT_HEADER,
    MAX_REPLAY_BYTES,
    NETWORK_HEADER,
    RERANK_REPLAY_FIELD,
    RERANK_REPLAY_HEADER,
    SEARCH_PRIVATE_RESERVE,
    SESSION_EXPIRY_HEADER,
    SESSION_HEADER,
    SESSION_TTL_SECONDS,
    Busy,
    ConcurrencyLimit,
    FairQueue,
    ScoreCacheSessionKey,
)
from depositarai.api.shared.backend import BackendFailure, LocalBackend
from depositarai.api.shared.catalog import public_keys, withdrawals
from depositarai.api.shared.catalog_limits import MAX_TOP_K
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
from depositarai.api.shared.model_slots import ModelSlots, model_caller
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
from depositarai.conditions.predicates import combine
from depositarai.eligibility import CHECKED_AT, EligibilityError
from depositarai.http_server.app_events import (
    EVENT_SESSION_HEADER,
    EVENT_SESSION_PATTERN,
    TurnEvent,
    configured_events,
    observe_turn,
)
from depositarai.http_server.application import (
    Application,
    application,
    route_classes,
)
from depositarai.http_server.request_audit import mark_event, mark_refusal
from depositarai.http_server.responses import retry_headers
from depositarai.http_server.views import APIView, JSONRenderer
from depositarai.query_text import message_refusal
from depositarai.serialization import canonical_json
from depositarai.transport.version import (
    ALTERNATIVES_VERSION,
    CITATION_VERSION,
    COUNT_PAGE_VERSION,
    COUNT_SELECTION_VERSION,
    FORMAT_MATCH_VERSION,
    FOUND_FACTS_VERSION,
    OLDEST_VERSION,
    OVERVIEW_FIELDS_VERSION,
    PLACE_CHOICES_VERSION,
    PLACE_RELATION_VERSION,
    REMOVAL_OFFERS_VERSION,
    RESULT_NOTE_VERSION,
    SEARCH_WORDS_VERSION,
    TURN_LOCALE_VERSION,
)

from .conversation_backend import ConversationBackend
from .dataset_check import check_dataset
from .engine import ConversationEngine
from .explain import ExplainRequest, explain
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
    turn_response_budget,
    turn_response_limit,
)
from .wire.types import (
    DatasetRequest,
    EligibilityCheck,
    EligibilityReply,
    TurnRequest,
    downgrade_count,
)

_Payload = TypeVar(
    "_Payload", TurnRequest | ConditionEditRequest, OverviewRequest
)
_TURN_REQUEST = TypeAdapter(TurnRequest | ConditionEditRequest)
_OVERVIEW_REQUEST = TypeAdapter(OverviewRequest)


def _busy_response(busy: Busy, request_id: str):
    response = error_response(429, request_id, busy.retry_after)
    if busy.charged:
        response[CHARGED_HEADER] = "1"
    return response


def error_response(status: int, request_id: str, retry_after: int = 2):
    data, headers = error_details(status, request_id, retry_after)
    return Response(data, status=status, headers=headers)


def _downgrade_offers(search: dict[str, Any], version: int):
    for card in search.get("cards", ()):
        if version < FORMAT_MATCH_VERSION:
            card.pop("format_match", None)
            presentation = card.get("presentation") or {}
            if presentation.pop("file_names", None) and not presentation:
                del card["presentation"]
        if version < PLACE_RELATION_VERSION:
            card.pop("place_relation", None)
    if version < ALTERNATIVES_VERSION:
        search.pop("alternatives", None)
    # Older readers only know the two short-list suggestions.
    if version < REMOVAL_OFFERS_VERSION:
        if not search.get("cards"):
            search.pop("filter_suggestions", None)
        elif "filter_suggestions" in search:
            search["filter_suggestions"] = [
                {"group": item["group"], "count": item["count"]}
                for item in search["filter_suggestions"]
                if item["count"] <= MAX_TOP_K
            ]


def _downgrade_selection(data: dict[str, Any], version: int):
    if version < COUNT_SELECTION_VERSION or (
        version < COUNT_PAGE_VERSION and data.get("search")
    ):
        data.pop("count_selection", None)
    elif version < COUNT_PAGE_VERSION:
        downgrade_count(data)


def _downgrade_turn(data: dict[str, Any], version: int):
    _downgrade_selection(data, version)
    search = data.get("search") or {}
    _downgrade_offers(search, version)
    if version < RESULT_NOTE_VERSION:
        data.pop("result_note", None)
    if version < SEARCH_WORDS_VERSION:
        data.pop("search_words", None)
    if version >= TURN_LOCALE_VERSION:
        return
    if data["reason"] == "catalog_count":
        data["reason"] = (
            "catalog_metadata" if data["status"] == "ok" else "missing_topic"
        )
    if text := data.get("retrieval_text"):
        text.pop("search_words", None)
    search.pop("more_relevant", None)
    for card in search.get("cards", ()):
        card.pop("snippet_truncated", None)
    if version < PLACE_CHOICES_VERSION:
        _downgrade_search(search, version)
        _downgrade_places(data)
    if version <= OLDEST_VERSION:
        _downgrade_oldest_turn(data, search)


def _downgrade_places(data: dict[str, Any]):
    for state in (data["state"], *data.get("changes", {}).values()):
        state.pop("place_choices", None)
    place = (data.get("plan") or {}).get("place") or {}
    place.pop("place_choices", None)
    details = data.get("notice_details", {})
    for notice in (
        details.get("message", {}),
        details.get("followup_notice", {}),
        *details.get("notices", ()),
    ):
        if notice.get("code") == "ambiguous_place":
            notice["params"].pop("codes", None)


def _downgrade_oldest_turn(data: dict[str, Any], search: dict[str, Any]):
    if "log_without_question" in data:
        data["private"] = data.pop("log_without_question")
    if data["reason"] == "earlier_search":
        data.update(reason="catalog_reference", plan=None)
    for state in (data["state"], *data.get("changes", {}).values()):
        state.pop("file_access", None)
    if plan := data.get("plan"):
        plan.pop("file_access", None)
    if search:
        search["api_version"] = "1-draft"
        for field in ("parsed_conditions", "applied_conditions", "facets"):
            (search.get(field) or {}).pop("file_access", None)


def _downgrade_search(search: dict[str, Any], version: int):
    # Version 35 readers differ on citations and filter suggestions.
    # Omit both so either reader can validate the reply.
    search.pop("filter_suggestions", None)
    for card in search.get("cards", ()):
        card.pop("citation", None)
        presentation = card.get("presentation") or {}
        if files := presentation.pop("file_descriptions", None):
            presentation["summary"] = {
                "source": "resource_description",
                "text": files[0]["text"],
            }
        for resource in card["resource_context"]:
            resource.pop("csv_layout", None)
            resource.pop("one_row", None)
        if version <= OLDEST_VERSION:
            _downgrade_oldest_card(card, presentation)


def _downgrade_oldest_card(card: dict[str, Any], presentation: dict[str, Any]):
    for field in ("file_access", "time_relation", "coverage_source", "notes"):
        card.pop(field, None)
    presentation.pop("process_step", None)
    for resource in card["resource_context"]:
        resource.pop("matching_columns", None)
    parts = card["condition_parts"]
    if parts.pop("file_access", None):
        card["condition_status"] = (
            combine(parts.values()) if parts else "not_checked"
        )


def _fit_turn_facets(data: dict[str, Any]):
    search = data.get("search") or {}
    if not search.get("facets") and not search.get("alternatives"):
        return
    renderer = JSONRenderer()
    remaining = turn_response_budget(data) - len(renderer.render(data))
    if remaining >= 0:
        return
    # Extra choices must never displace selected labels or card details.
    if search.pop("alternatives", None):
        remaining = turn_response_budget(data) - len(renderer.render(data))
    if remaining >= 0 or not (facets := search.get("facets")):
        return
    del search["facets"]
    hard_room = turn_response_limit(search.get("cards", ())) - len(
        renderer.render(data)
    )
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

    # Even without facets, this reply exceeds the website server limit.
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
        labels = selected_labels((applied or {}).get(field))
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


def score_session(
    request: Request, key: str | None
) -> ScoreCacheSessionKey | None:
    expiry = request.headers.get(SESSION_EXPIRY_HEADER)
    if expiry is None:
        return None
    if key is None or re.fullmatch(r"[0-9]{1,13}", expiry) is None:
        raise ValueError("invalid session expiry")
    session = ScoreCacheSessionKey(key, int(expiry))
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


async def eligibility_metrics(
    request: HttpRequest, settings: Settings, slots: ModelSlots | None
):
    if request.method != "GET":
        return HttpResponse(status=405, headers={"Allow": "GET"})
    try:
        count = len(withdrawals(settings).datasets)
    except EligibilityError:
        return HttpResponse(status=503, headers=retry_headers(503))
    checked = checked_timestamp(settings.eligibility_root)
    metrics = (
        "# TYPE depositar_eligibility_checked_timestamp_seconds gauge\n"
        f"depositar_eligibility_checked_timestamp_seconds {checked}\n"
        "# TYPE depositar_withdrawn_datasets gauge\n"
        f"depositar_withdrawn_datasets {count}\n"
    )
    if slots is not None:
        if not settings.literal_search:
            # A stuck status read must not hide a stuck exchange.
            try:
                metrics += await asyncio.wait_for(
                    asyncio.to_thread(model_residency), timeout=5
                )
            except TimeoutError:
                metrics += model_residency(failed=True)
        metrics += slots.metrics()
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


class CheckDataset(PrivateView):
    http_method_names: ClassVar[list[str]] = ["post"]
    service_settings: Settings | None = None

    async def post(self, request: Request):
        settings = self.service_settings
        assert settings is not None
        try:
            asked = DatasetRequest.model_validate(request.data)
        except ValidationError:
            return error_response(422, request.scope["state"]["request_id"])
        # An older website refuses a field that it doesn't know.
        found = _reader_version(request.headers) >= FOUND_FACTS_VERSION
        reply = await asyncio.to_thread(
            check_dataset, settings, asked.dataset_id, found=found
        )
        if reply.status == "unavailable":
            return Response(
                reply.model_dump(), status=503, headers=retry_headers(503)
            )
        return Response(reply.model_dump())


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
            return Response(
                reply.model_dump(), status=503, headers=retry_headers(503)
            )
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
            limit = turn_response_budget(data)
        if len(JSONRenderer().render(stages)) > MAX_STAGE_BYTES:
            return
        data = {**data, "stage_trace": stages}
        if len(JSONRenderer().render(data)) <= limit:
            response.data = data
    except (ValueError, TypeError, RecursionError):
        # Capture projection is independent of admitting or returning a turn.
        pass


def _validate_request(request: Request, adapter: TypeAdapter[_Payload]):
    request_id = request.scope["state"]["request_id"]
    try:
        keys = admission_keys(request)
    except ValueError:
        return error_response(400, request_id)
    try:
        payload = adapter.validate_python(request.data)
    except ValidationError:
        data: Any = request.data
        mark_refusal(message_refusal(data))
        return error_response(422, request_id)
    return payload, request_id, keys


async def _run_with_stage_capture(
    request: Request,
    payload: TurnRequest | ConditionEditRequest | OverviewRequest,
    request_id: str,
    network: str | None,
    run: Callable[[], Awaitable[TurnResponse | OverviewResponse]],
    event: TurnEvent | None = None,
):
    value = None
    calls = ModelCalls() if event is not None else None
    with (
        capture_stages(
            request.headers.get(STAGE_TRACE_HEADER) == "1",
            metrics=request.headers.get(STAGE_METRICS_HEADER) == "1",
        ) as trace,
        model_caller(network, calls),
    ):
        try:
            value = await run()
        except Busy as busy:
            response = _busy_response(busy, request_id)
        except InvalidCatalogConditionError:
            response = error_response(422, request_id)
        except BackendFailure:
            response = error_response(503, request_id)
        else:
            response = _respond(value, request.headers)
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
        elif isinstance(value, TurnResponse):
            event.returned(value)
    return response


def _respond(
    value: TurnResponse | OverviewResponse, headers: Mapping[str, str]
):
    if value.status == "degraded":
        mark_event("degraded")
    data = value.model_dump()
    if isinstance(value, TurnResponse):
        if details := notice_details(value):
            data["notice_details"] = details
        data = _turn_response_data(value, data, headers)
    else:
        version = _reader_version(headers)
        if version < OVERVIEW_FIELDS_VERSION:
            data.pop("output_language", None)
            for sentence in data["sentences"]:
                sentence.pop("field", None)
                sentence.pop("resource_id", None)
    status = 503 if value.status == "unavailable" else 200
    response = Response(data, status=status, headers=retry_headers(status))
    if (
        isinstance(value, OverviewResponse)
        and value._sentence_counts is not None
    ):
        response[OVERVIEW_COUNTS_HEADER] = json.dumps(value._sentence_counts)
    return response


class Turn(PrivateView):
    http_method_names: ClassVar[list[str]] = ["post"]
    engine: ConversationEngine | None = None
    events = None

    async def post(self, request: Request):
        validated = _validate_request(request, _TURN_REQUEST)
        if isinstance(validated, Response):
            return validated
        payload, request_id, keys = validated
        with self.observe(request, payload, request_id) as event:
            return await _run_with_stage_capture(
                request,
                payload,
                request_id,
                keys[1],
                lambda: self.run_turn(payload, request_id, keys),
                event,
            )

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

    async def run_turn(
        self,
        payload: TurnRequest | ConditionEditRequest,
        request_id: str,
        keys: tuple[str | None, str | None, ScoreCacheSessionKey | None],
    ):
        engine = self.engine
        assert engine is not None
        if isinstance(payload, TurnRequest):
            payload._count_pages = (
                _reader_version(self.request.headers) >= COUNT_PAGE_VERSION
            )
        return await engine.turn(
            payload,
            request_id,
            *keys,
            capture_replay=self.request.headers.get(RERANK_REPLAY_HEADER)
            == "1",
        )


def _reader_version(headers: Mapping[str, str]):
    version = headers.get(TURN_CONTRACT_HEADER)
    if version is None and headers.get(OVERVIEW_PUBLISHER_HEADER) == "1":
        # The oldest website sends only the publisher header.
        return OLDEST_VERSION
    if (
        version
        and version.isascii()
        and version.isdigit()
        and len(version) <= 3
    ):
        return int(version)
    return CITATION_VERSION


def _turn_response_data(
    value: TurnResponse, data: dict[str, Any], headers: Mapping[str, str]
):
    if headers.get(OVERVIEW_PUBLISHER_HEADER) != "1" and data["search"]:
        for card in data["search"]["cards"]:
            card.pop("organization_id", None)
    _downgrade_turn(data, _reader_version(headers))
    _fit_turn_facets(data)
    replay = value.search._rerank_replay if value.search else None
    if replay is not None and len(canonical_json(replay)) <= MAX_REPLAY_BYTES:
        proposed = {**data, RERANK_REPLAY_FIELD: replay}
        renderer = JSONRenderer()
        if len(renderer.render(proposed)) <= turn_response_budget(proposed):
            return proposed
    return data


class Explain(PrivateView):
    """An operator's new search has no visitor keys, events or replay."""

    http_method_names: ClassVar[list[str]] = ["post"]
    engine: ConversationEngine | None = None

    async def post(self, request: Request):
        request_id = request.scope["state"]["request_id"]
        assert self.engine is not None
        try:
            payload = ExplainRequest.model_validate(request.data)
            with model_caller(None):
                report = await explain(self.engine, payload, request_id)
        except ValidationError:
            return error_response(422, request_id)
        except Busy as busy:
            return error_response(429, request_id, busy.retry_after)
        except EligibilityError:
            return error_response(503, request_id)
        return Response(report)


class Overview(PrivateView):
    http_method_names: ClassVar[list[str]] = ["post"]
    engine: OverviewEngine | None = None

    async def post(self, request: Request):
        validated = _validate_request(request, _OVERVIEW_REQUEST)
        if isinstance(validated, Response):
            return validated
        payload, request_id, (_, network, _) = validated
        engine = self.engine
        assert engine is not None
        return await _run_with_stage_capture(
            request,
            payload,
            request_id,
            network,
            lambda: engine.overview(payload, request_id),
        )


async def missing_endpoint(request: ASGIRequest):
    data, headers = error_details(404, request.scope["state"]["request_id"])
    return JsonResponse(data, status=404, headers=headers)


def create_app(
    settings: Settings | None = None,
    backend: LocalBackend | None = None,
    queue: FairQueue | None = None,
):
    settings = settings or Settings.from_environment()
    events = configured_events("api")
    uses_local_backend = backend is None
    if backend is None:
        backend = ConversationBackend(
            settings=settings,
            turn_slots=settings.turn_slots,
            scope_slots=settings.scope_slots,
            answer_slots=settings.answer_slots,
        )
    slots = (
        queue
        if queue is not None
        else FairQueue(
            settings.turn_slots,
            private_reserve=SEARCH_PRIVATE_RESERVE,
            observe=mark_event,
        )
    )
    engine = ConversationEngine(
        settings,
        backend,
        slots=slots,
    )
    if isinstance(backend, ConversationBackend):
        backend.summary = engine.extensions.summary
    # Keep legacy readiness placement at one turn. With pipelining, readiness
    # has its own request slot and priority at the contended embedding runner.
    overviews = OverviewEngine(
        settings, backend, slots=ConcurrencyLimit(1), turns=slots
    )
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
            try:
                yield
            finally:
                engine.search.public_plain.cancel_waiters()

    routes = {
        path("healthz", Health.as_view()): "health",
        path(
            "metrics",
            eligibility_metrics,
            {
                "settings": settings,
                "slots": getattr(backend, "model_slots", None),
            },
        ): "health",
        path(
            "v1/version", Version.as_view(service_settings=settings)
        ): "health",
        path(
            "v1/eligibility",
            CheckEligibility.as_view(service_settings=settings),
        ): "eligibility",
        path(
            "v1/dataset", CheckDataset.as_view(service_settings=settings)
        ): "dataset",
        path(
            "readyz",
            Ready.as_view(readiness=readiness, retrieval=engine.search),
        ): "health",
        path(
            "v1/turn",
            Turn.as_view(engine=engine, events=events),
        ): "turn",
        path("v1/overview", Overview.as_view(engine=overviews)): "overview",
        path(
            "v1/explain-search", Explain.as_view(engine=engine)
        ): "explain-search",
    }
    app = application(
        [*routes, re_path(r"^", missing_endpoint)],
        lifespan=lifespan,
        failure_response=internal_error,
    )
    return BoundaryMiddleware(
        app,
        key_file=settings.key_file,
        max_body_bytes=16 * 1024,
        routes=route_classes(routes),
        events=events,
    )
