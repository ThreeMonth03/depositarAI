"""Run one admitted website turn, preserving commit and failure semantics."""

import time
from collections.abc import Mapping
from typing import Any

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
    ScoreCacheSessionKey,
)
from depositarai.conditions.clock import normalize_context
from depositarai.http_server.app_events import TurnEvent
from depositarai.http_server.request_audit import mark_event

from .boundary import WebsiteResponse, problem, upstream_problem
from .overview import overview_query, overview_request
from .sessions import Session
from .trace import SearchTrace
from .upstream import Upstream, UpstreamError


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
