"""Run one admitted website turn, preserving commit and failure semantics."""

import asyncio
import time

from rest_framework.response import Response

from search.api.conversation import cues
from search.api.conversation.calendar import ordered_range
from search.api.conversation.contract import (
    MAX_OVERVIEW_DATASETS,
    CatalogTurnPlan,
    ClarificationOptions,
    OverviewRequest,
    SearchState,
    TRACE_ONLY,
    cross_field_alternatives,
    displayed_choice_answer,
    format_parse_within_budget,
    grounded_choice_source,
    selected_option,
    unresolved_reference,
)
from search.api.shared.admission import Busy
from search.http.abuse import mark_event
from search.planning.clock import normalize_context
from search.web.upstream import UpstreamError


def _commit(session, result, query):
    if _is_catalog_turn(result):
        _commit_catalog_turn(session, result, query)
        return
    session.record_question = None
    if result.status == "ok":
        plan = result.plan
        if (
            plan is None
            or plan.action == "new_search"
            or plan.topic is not None
        ):
            session.topic_generation = None
        session.state, session.pending = result.state, None
        session.pending_choice = None
        session.retrieval_text = result.retrieval_text
        if (
            result.followup_notice
            or unresolved_reference(query) == "option_reference"
        ):
            query = result.state.topic
    elif not _commit_withdrawal(session, result, query):
        _commit_unresolved_turn(session, result, query)
    session.condition_choices = result.condition_choices
    session.version += 1
    session.overview, session.overview_version = None, None
    session.overview_trace = None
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
    if result.status == "ok" and search is not None and search.relevant_count:
        session.overview = _overview_request(search, query)
        session.overview_version = session.version


def _is_catalog_turn(result):
    return isinstance(result.plan, CatalogTurnPlan) or result.reason in {
        "catalog_metadata",
        "catalog_reference",
    }


def _commit_catalog_turn(session, result, query):
    if result.catalog_record_id in session.previous_dataset_ids:
        session.focused_dataset_id = result.catalog_record_id
    if result.reason == "catalog_reference":
        if not session.record_question or not (
            result.plan and result.plan.continue_record_question
        ):
            session.record_question = query
    else:
        session.record_question = None
    session.version += 1


def _overview_request(search, query):
    cards = search.cards[: min(search.relevant_count, MAX_OVERVIEW_DATASETS)]
    confirmed = None
    # A retrieval reply labels every card for the same applied conditions.
    if cards[0].condition_status != "not_checked":
        confirmed = [
            source
            for source, card in enumerate(cards, 1)
            if card.condition_status == "match"
        ]
    return OverviewRequest(
        query=query,
        catalog_manifest_sha256=search.catalog_manifest_sha256,
        dataset_ids=[card.dataset_id for card in cards],
        confirmed_sources=confirmed,
    )


def _commit_unresolved_turn(session, result, query):
    if result.status == "clarification_required":
        _commit_question(session, result, query)
    elif (
        session.pending_choice
        and unresolved_reference(query) != "option_reference"
        and selected_option(query, session.pending_choice.options) is None
    ):
        session.pending_choice = None


def _commit_withdrawal(session, result, query):
    if (
        result.status not in {"clarification_required", "degraded"}
        or not query
    ):
        return False
    withdrawal = cues.topic_withdrawal(query, session.state.topic)
    if withdrawal is None:
        return False
    # The response can still describe the last search. Subsequent turns
    # start without its subject, conditions or result references.
    session.state = SearchState()
    session.pending, session.pending_choice = None, None
    session.retrieval_text, session.topic_generation = None, None
    session.previous_dataset_ids, session.focused_dataset_id = (), None
    if source := grounded_choice_source(
        result.plan, withdrawal.choice_prompt, None
    ):
        session.pending = source
        session.pending_choice = result.plan.clarification
    return True


def _commit_question(session, result, query):
    if not format_parse_within_budget(query):
        return
    if session.pending and not format_parse_within_budget(session.pending):
        session.pending, session.pending_choice = None, None
    if source := grounded_choice_source(result.plan, query, session.pending):
        session.pending = source
        session.pending_choice = result.plan.clarification
        return
    if session.pending_choice is not None:
        if unresolved_reference(query) == "option_reference":
            return
        session.pending = None
    detail = result.plan.clarification if result.plan else None
    session.pending_choice = (
        detail if isinstance(detail, ClarificationOptions) else None
    )
    if (
        session.pending is None
        or cross_field_alternatives(query)
        or result.reason == "reversed_time"
        and ordered_range(query)
    ):
        session.pending = query


def _choice_reply(session, data):
    query = data.get("query")
    if query is None or session.pending_choice is None:
        return
    data["query"], data["pending"] = displayed_choice_answer(
        query, session.pending, session.pending_choice.options, session.state
    )


def _upstream_problem(error, problem):
    """A 429 means the API did not admit the turn: the browser may wait."""
    if error.status == 429:
        return problem(429, "busy", error.retry_after)
    if error.status == 422:
        return problem(422, "invalid_condition_edit")
    return problem(error.status, "upstream_unavailable")


async def admitted_turn(
    turn,
    session,
    upstream,
    trace,
    context,
    problem,
    *,
    client=None,
    network=None,
    score_session=None,
    event=None,
):
    started, result, reason = time.monotonic(), None, "upstream_unavailable"
    snapshot, response = None, None
    try:
        data = turn.model_dump()
        try:
            snapshot = trace.begin(session, {**data, "query": turn.query})
        except Exception:
            trace.gap(session, "projection_invalid")
        _choice_reply(session, data)
        trace_options = (
            {"capture_replay": True} if snapshot is not None else {}
        )
        result = await upstream.turn(
            data, client, network, score_session, **trace_options
        )
        if event is not None:
            event.returned(result)
        if result.status == "degraded":
            mark_event("degraded")
        if result.status == "unavailable":
            reason = "result_unavailable"
            response = problem(503, "upstream_unavailable")
        else:
            _commit(session, result, data.get("query", turn.query))
            if not _is_catalog_turn(result):
                _link_overview(session, snapshot)
            response = Response(
                {
                    "version": session.version,
                    # Plan and scores serve consented traces only.
                    "result": result.model_dump(exclude=TRACE_ONLY),
                    "context_used": normalize_context(context),
                }
            )
    except UpstreamError as error:
        session.upstream_busy = error.status == 429
        response = _upstream_problem(error, problem)
    except asyncio.CancelledError:
        reason = "cancelled"
        raise
    finally:
        trace.finish(session, snapshot, result, started, reason)
    response.data["trace"] = trace.status(session)
    return response


def _link_overview(session, snapshot):
    if session.overview is not None and snapshot is not None:
        session.overview_trace = (
            snapshot["turn"],
            snapshot["epoch"],
            snapshot["request_id"],
        )


def _overview_link(trace, session):
    if trace is not None and session.capture_enabled:
        return session.overview_trace
    return None


def _finish_overview(trace, session, link, request, result):
    if trace is not None:
        trace.finish_overview(session, link, request, result)


def _restore_overview(session, version, request):
    if (
        session.version == version == session.overview_version
        and session.overview is None
    ):
        session.overview = request


async def admitted_overview(
    session,
    version,
    upstream,
    line,
    problem,
    *,
    trace=None,
    client=None,
    network=None,
):
    """Summarize the latest turn once; never change the search session.

    :param line: the website's fair overview line, claimed with the
        session's admission ``client`` and source ``network`` keys.
    """
    if version != session.overview_version or session.overview is None:
        return problem(409, "overview_unavailable")
    request, session.overview = session.overview, None
    link = _overview_link(trace, session)
    try:
        async with line.claim(client, network):
            options = (
                {"capture_stages": True}
                if link is not None and session.capture_enabled
                else {}
            )
            if client is not None:
                options["client"] = client
            if network is not None:
                options["network"] = network
            result = await upstream.overview(request.model_dump(), **options)
    except Busy as busy:
        _restore_overview(session, version, request)
        return problem(429, "busy", busy.retry_after)
    except UpstreamError as error:
        if error.status == 429:
            # Not admitted upstream: keep the request for a retry.
            _restore_overview(session, version, request)
        else:
            _finish_overview(trace, session, link, request, None)
        return _upstream_problem(error, problem)
    except asyncio.CancelledError:
        _finish_overview(trace, session, link, request, None)
        raise
    _finish_overview(trace, session, link, request, result)
    if result.status == "unavailable":
        return problem(503, "upstream_unavailable")
    return Response(
        {
            "version": version,
            "overview": {
                "status": result.status,
                "sentences": [
                    sentence.model_dump() for sentence in result.sentences
                ],
            },
        }
    )
