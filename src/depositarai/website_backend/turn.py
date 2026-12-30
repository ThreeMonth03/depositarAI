"""Run one admitted website turn, preserving commit and failure semantics."""

import time
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError
from rest_framework.request import Request

from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.notice_codes import notice_details
from depositarai.api.conversation.wire.turn_plan import CatalogTurnPlan
from depositarai.api.conversation.wire.turn_replies import (
    TRACE_ONLY,
    TurnResponse,
    as_shown,
)
from depositarai.api.conversation.wire.types import PreviousAnswer, TurnRequest
from depositarai.api.shared.admission import (
    Busy,
    ConcurrencyLimit,
    ScoreCacheSessionKey,
)
from depositarai.conditions.clock import normalize_context
from depositarai.http_server.app_events import (
    AppEventSink,
    TurnEvent,
    observe_turn,
)
from depositarai.http_server.body import TURN_HEADER
from depositarai.http_server.request_audit import (
    mark_event,
    mark_refusal,
)
from depositarai.query_text import message_refusal

from .boundary import WebsiteResponse, problem, upstream_problem
from .interactions import interaction_proofs
from .overview import overview_query, overview_request
from .session_status import (
    add_turn_metadata,
    admission_keys,
    needs_same_catalog,
    read_attempt,
    session_token,
)
from .sessions import (
    SavedReply,
    Session,
    SessionError,
    Sessions,
    encode_session,
)
from .trace import SearchTrace, utc_now
from .upstream import Upstream, UpstreamError, turn_budget
from .user_turn import UserConditionTurn, UserTurn, upstream_turn, user_turn


def _settle(
    session: Session,
    result: TurnResponse,
    turn: TurnRequest | ConditionEditRequest,
):
    if result.reason == "distress":
        # Release the admission without advancing the conversation.
        # Only the fixed reply can be recovered, never the question.
        session.upstream_busy = True
        return
    if result.log_without_question and session.capture_enabled:
        # Later records would repeat what nobody judged.
        session.trace_paused, session.capture_status = True, "unavailable"
    _commit(session, result, turn)


def _commit(
    session: Session,
    result: TurnResponse,
    turn: TurnRequest | ConditionEditRequest,
):
    query = turn.query
    # Remove after 2027-03-31: older pages can still open a text count
    # from contract 39 or a site's own flow.
    session.pending_count = (
        result.count_selection
        if session.deletion_status == "none" and result.search is None
        else None
    )
    session.previous_answer = result.answer and PreviousAnswer(
        message=query, agent=result.answer.agent
    )
    if result.is_catalog_turn:
        _commit_catalog_turn(session, result, query)
        return
    session.record_question = None
    committed = result.status == "ok" or (
        result.status == "degraded" and result.retrieval_text is not None
    )
    if committed:
        session.state = result.state
        session.retrieval_text = result.retrieval_text
        # A replay of a count uses its saved scope, just like a restore.
        session.message = None if result.is_catalog_count else turn.message
    session.advance_turn()
    if committed and result.search is not None:
        session.remember_search(
            result.count_selection
            or (
                turn.count_selection
                if isinstance(turn, ConditionEditRequest)
                else None
            )
        )
    _commit_results(session, result, query)


def _commit_results(session: Session, result: TurnResponse, query: str):
    search = result.search
    if result.status in {"ok", "degraded"}:
        session.focused_dataset_id = None
        session.previous_dataset_ids = (
            tuple(card.dataset_id for card in search.cards)
            if search is not None
            else ()
        )
    if result.reason != "file_contents_unavailable":
        session.has_previous_results = (
            result.status == "ok" and search is not None and bool(search.cards)
        )
    if (
        result.status == "ok"
        and search is not None
        and search.relevant_count
        and "condition_filter_unavailable" not in search.warnings
    ):
        asked = overview_query(result, query)
        session.overview = overview_request(search, asked, query)
        session.overview_version = session.version


def _commit_catalog_turn(session: Session, result: TurnResponse, query: str):
    if result.catalog_record_id in session.previous_dataset_ids:
        session.focused_dataset_id = result.catalog_record_id
    if result.reason == "catalog_reference":
        if not session.record_question or not (
            isinstance(result.plan, CatalogTurnPlan)
            and result.plan.continue_record_question
        ):
            session.record_question = query
    else:
        session.record_question = None
    session.advance_turn()


async def send_turn_and_update_session(
    turn: TurnRequest | ConditionEditRequest,
    session: Session,
    upstream: Upstream,
    trace: SearchTrace,
    context: dict[str, str],
    *,
    client: str | None = None,
    network: str | None = None,
    score_session: ScoreCacheSessionKey | None = None,
    event: TurnEvent,
):
    started, result = time.monotonic(), None
    snapshot, response = None, None
    try:
        data = turn.model_dump()
        try:
            snapshot = trace.begin(session, {**data, "query": turn.query})
        except Exception:  # noqa: BLE001
            # Capture setup failure must allow the admitted turn to continue.
            trace.gap(session, "projection_invalid")
        trace_options = (
            {"capture_replay": True} if snapshot is not None else {}
        )
        result = as_shown(
            await upstream.turn(
                data, client, network, score_session, **trace_options
            )
        )
        event.returned(result)
        # During an upgrade the API may still report a judged question.
        event.log_without_question |= trace.settings.literal_search
        if result.status == "degraded":
            mark_event("degraded")
        if result.status == "unavailable":
            response = problem(503, "upstream_unavailable")
        else:
            _settle(session, result, turn)
            if not result.log_without_question:
                _link_overview(session, snapshot)
            projected = _project_result(session, result)
            response = WebsiteResponse(
                {
                    "version": session.version,
                    # Plan and scores serve consented traces only.
                    "result": projected,
                    "context_used": normalize_context(context),
                }
            )
    except UpstreamError as error:
        # A charged refusal ran the subject check. Keep its attempt so
        # a lost reply cannot authorize another submission.
        session.upstream_busy = error.status == 429 and not error.charged
        response = upstream_problem(error)
        response.charged = error.charged
    finally:
        trace.finish(session, snapshot, result, started)
    response.data["trace"] = trace.status(session)
    return response, result


def _project_result(session: Session, result: TurnResponse):
    """Keep private plans in the trace and expose the kind of text reply."""
    projected = result.model_dump(exclude=TRACE_ONLY)
    if result.is_catalog_count and result.search is None:
        projected["catalog_count"] = True
        if session.pending_count:
            projected["count_version"] = session.version
    if isinstance(result.plan, CatalogTurnPlan) and (
        number := result.plan.earlier_search
    ):
        # Withdrawal can clear the history while the API answers.
        earlier = session.earlier_searches()
        if number <= len(earlier):
            projected["earlier_search_version"] = earlier[number - 1].version
    if not result.notice_details and (details := notice_details(result)):
        projected["notice_details"] = details
    return projected


def _link_overview(session: Session, snapshot: Mapping[str, Any] | None):
    if session.overview is not None and snapshot is not None:
        session.overview_trace = (
            snapshot["turn"],
            snapshot["epoch"],
            snapshot["request_id"],
        )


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
                    score_session=sessions.score_session(session),
                    event=event,
                    **admission_keys(request, session, admission),
                )
                count_snapshot = None
                if (
                    before is not None
                    and needs_same_catalog(response.data.get("result", {}))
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


async def observe_website_turn(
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
