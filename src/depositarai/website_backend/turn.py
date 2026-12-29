"""Run one admitted website turn, preserving commit and failure semantics."""

import asyncio
import time
import unicodedata
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from rest_framework.response import Response

from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.notice_codes import notice_details
from depositarai.api.conversation.wire.public_replies import (
    MAX_OVERVIEW_DATASETS,
    OverviewLanguage,
    OverviewRequest,
    OverviewResponse,
)
from depositarai.api.conversation.wire.turn_plan import CatalogTurnPlan
from depositarai.api.conversation.wire.turn_replies import (
    TRACE_ONLY,
    TurnResponse,
    as_shown,
)
from depositarai.api.conversation.wire.types import PreviousAnswer, TurnRequest
from depositarai.api.retrieval.schemas import RetrievalResponse
from depositarai.api.shared.admission import (
    Busy,
    FairQueue,
    ScoreCacheSessionKey,
)
from depositarai.conditions.clock import normalize_context
from depositarai.http_server.app_events import OverviewEvent, TurnEvent
from depositarai.http_server.request_audit import mark_event
from depositarai.website_backend.upstream import UpstreamError

from .sessions import Session, SessionError
from .trace import SearchTrace
from .upstream import OVERVIEW_BUDGET, Upstream, turn_budget

_MAX_SOURCES_PER_ORGANIZATION = 2


class WebsiteResponse(Response):
    """Carry a JSON object that the website can enrich before rendering."""

    data: dict[str, Any]
    charged = False

    def __init__(
        self,
        data: dict[str, object],
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ):
        super().__init__(data, status=status, headers=headers)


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
        asked = _overview_query(result, query)
        session.overview = _overview_request(search, asked, query)
        session.overview_version = session.version


def _overview_query(result: TurnResponse, query: str):
    """Return the request that the summary answers.

    A new search names its own subject. A follow-up can leave it out, as in
    "PDF only", and a notice can already answer the message. Both send the
    text that ranked the datasets: the topic, and a place that the search
    prefers.
    """
    continues = result.plan is not None and result.plan.action == "refine"
    if continues or result.followup_notice:
        return result.ranking_query or result.state.topic or query
    return query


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


def _overview_cards(search: RetrievalResponse):
    organizations = Counter()
    selected = []
    # In the order of the page, confirmed records take a publisher's places.
    for card in search.cards[: search.relevant_count]:
        title = unicodedata.normalize("NFKC", card.organization_title)
        organization = (
            ("id", card.organization_id)
            if card.organization_id
            else ("title", " ".join(title.casefold().split()))
        )
        organizations[organization] += 1
        if organizations[organization] <= _MAX_SOURCES_PER_ORGANIZATION:
            selected.append(card)
    return selected


def _overview_request(
    search: RetrievalResponse, query: str, submitted_query: str
):
    # The summary takes up to five relevant cards after the publisher cap.
    cards = _overview_cards(search)[:MAX_OVERVIEW_DATASETS]
    confirmed = None
    # A retrieval reply labels every card for the same applied conditions.
    if cards[0].condition_status != "not_checked":
        confirmed = [
            source
            for source, card in enumerate(cards, 1)
            if card.condition_status == "match"
        ]
    place = search.applied_conditions and search.applied_conditions.place
    return OverviewRequest(
        query=query,
        place=place
        if place and place.startswith(("county:", "near:", "prefer:"))
        else None,
        submitted_query=submitted_query if submitted_query != query else None,
        catalog_manifest_sha256=search.catalog_manifest_sha256,
        dataset_ids=[card.dataset_id for card in cards],
        confirmed_sources=confirmed,
    )


def _upstream_problem(
    error: UpstreamError, problem: Callable[..., WebsiteResponse]
):
    """Only a 429 lets the browser retry as an unadmitted request."""
    if error.status == 429:
        return problem(429, "busy", error.retry_after)
    if error.status == 422:
        return problem(422, "invalid_condition_edit")
    return problem(error.status, "upstream_unavailable")


async def send_turn_and_update_session(
    turn: TurnRequest | ConditionEditRequest,
    session: Session,
    upstream: Upstream,
    trace: SearchTrace,
    context: dict[str, str],
    problem: Callable[..., WebsiteResponse],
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
        response = _upstream_problem(error, problem)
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


def _overview_link(trace: SearchTrace | None, session: Session):
    if trace is not None and session.capture_enabled:
        return session.overview_trace
    return None


def _finish_overview(
    trace: SearchTrace | None,
    session: Session,
    link: tuple[int, int, str] | None,
    request: OverviewRequest,
    result: OverviewResponse | None,
):
    if trace is not None:
        trace.finish_overview(session, link, request, result)


def _page_ranks_for_sources(request: OverviewRequest, card_ids: Sequence[str]):
    """Map sources in request order to page ranks, or reject a stale list."""
    rank_by_id = {
        dataset_id: rank for rank, dataset_id in enumerate(card_ids, 1)
    }
    if len(rank_by_id) != len(card_ids) or not rank_by_id.keys() >= set(
        request.dataset_ids
    ):
        return []
    page_rank_by_source = [rank_by_id[key] for key in request.dataset_ids]
    if page_rank_by_source != sorted(page_rank_by_source):
        return []
    return page_rank_by_source


def _overview_sentences(
    result: OverviewResponse,
    page_rank_by_source: Sequence[int],
    include_fields: bool,
):
    return [
        {
            "text": sentence.text,
            **(
                sentence.model_dump(include={"field", "resource_id"})
                if include_fields
                else {}
            ),
            "sources": [
                page_rank_by_source[source - 1] for source in sentence.sources
            ],
        }
        for sentence in result.sentences
    ]


def _restore_overview(
    session: Session, version: int, request: OverviewRequest
):
    if (
        session.version == version == session.overview_version
        and session.overview is None
    ):
        session.overview = request


def _overview_options(
    session: Session,
    link: object,
    client: str | None,
    network: str | None,
):
    options: dict[str, Any] = {}
    if link is not None and session.capture_enabled:
        options["capture_stages"] = True
    if client is not None:
        options["client"] = client
    if network is not None:
        options["network"] = network
    return options


async def _still_current(
    session: Session,
    version: int,
    latest: Callable[[], Awaitable[Session]] | None,
):
    """Tell whether no newer turn, reset or expiry came during the wait.

    Redis gave us a detached copy of the session, so it has to be read again.
    """
    if latest is None:
        return session.version == version
    try:
        return (await latest()).version == version
    except SessionError as error:
        if error.status != 410:
            raise
        return False


async def queue_overview(
    session: Session,
    version: int,
    upstream: Upstream,
    line: FairQueue,
    problem: Callable[..., WebsiteResponse],
    event: OverviewEvent,
    *,
    latest: Callable[[], Awaitable[Session]] | None = None,
    trace: SearchTrace | None = None,
    locale: OverviewLanguage | None = None,
    include_fields: bool = False,
    client: str | None = None,
    network: str | None = None,
):
    """Summarize the latest turn once; never change the search session.

    :param line: the website's fair overview line, claimed with the
        session's admission ``client`` and source ``network`` keys.
    :param latest: read the committed session after waiting. A direct
        caller holding the live session can use that object instead.
    """
    if not session.can_overview(version) or session.overview is None:
        return problem(409, "overview_unavailable")
    saved, session.overview = session.overview, None
    request = saved.model_copy(update={"locale": locale})
    page_rank_by_source = _page_ranks_for_sources(
        request, session.previous_dataset_ids
    )
    if not page_rank_by_source:
        return problem(409, "overview_unavailable")
    link = _overview_link(trace, session)
    dispatched = False

    def mark_dispatched():
        nonlocal dispatched
        dispatched = True

    try:
        async with turn_budget(OVERVIEW_BUDGET), line.claim(client, network):
            if not await _still_current(session, version, latest):
                event.outcome = "cancelled"
                _finish_overview(trace, session, link, request, None)
                return problem(409, "overview_unavailable")
            options = _overview_options(session, link, client, network)
            result = await upstream.overview(
                request.model_dump(), on_dispatch=mark_dispatched, **options
            )
    except (Busy, UpstreamError) as error:
        if isinstance(error, Busy) or error.status == 429:
            event.outcome = "busy"
            # A refusal before the summary ran leaves it available to retry.
            _restore_overview(session, version, saved)
            return problem(429, "busy", error.retry_after)
        _finish_overview(trace, session, link, request, None)
        return _upstream_problem(error, problem)
    except asyncio.CancelledError:
        event.outcome = "cancelled"
        if not dispatched:
            # Leave the trace slot open for the restored offer's retry.
            _restore_overview(session, version, saved)
        else:
            _finish_overview(trace, session, link, request, None)
        raise
    _finish_overview(trace, session, link, request, result)
    return _overview_reply(
        result, page_rank_by_source, version, problem, event, include_fields
    )


def _overview_reply(
    result: OverviewResponse,
    page_rank_by_source: Sequence[int],
    version: int,
    problem: Callable[..., WebsiteResponse],
    event: OverviewEvent,
    include_fields: bool,
):
    event.sentence_counts = result.counts
    if result.status == "unavailable" or any(
        sentence.sources[-1] > len(page_rank_by_source)
        for sentence in result.sentences
    ):
        return problem(503, "upstream_unavailable")
    event.outcome = "shown" if result.sentences else "none"
    return Response(
        {
            "version": version,
            "overview": {
                "status": result.status,
                **(
                    {"output_language": result.output_language}
                    if include_fields and result.output_language
                    else {}
                ),
                "sentences": _overview_sentences(
                    result, page_rank_by_source, include_fields
                ),
            },
        }
    )
