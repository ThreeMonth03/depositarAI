"""Choose the records of a summary, ask for it, and reply to the page."""

import asyncio
import unicodedata
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from functools import partial
from time import monotonic

from pydantic import Field
from rest_framework.request import Request
from rest_framework.response import Response

from depositarai.api.conversation.wire.public_replies import (
    MAX_OVERVIEW_DATASETS,
    OverviewLanguage,
    OverviewRequest,
    OverviewResponse,
)
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.retrieval.schemas import RetrievalResponse
from depositarai.api.shared.admission import Busy, FairQueue
from depositarai.api.shared.schemas import StrictModel
from depositarai.http_server.app_events import AppEventSink, OverviewEvent
from depositarai.http_server.request_audit import mark_event

from .boundary import problem, upstream_problem
from .public_reply import current_page
from .session_limits import MAX_QUESTIONS
from .session_status import admission_keys, session_token
from .sessions import Session, SessionError, Sessions
from .trace import SearchTrace
from .upstream import OVERVIEW_BUDGET, Upstream, UpstreamError, turn_budget

# Overviews wait briefly in a fair line with one place per owner and per
# source network, so one network cannot keep the only overview running. The
# wait and the overview call together stay within the proxies' timeouts.
OVERVIEW_WAITING = 4
OVERVIEW_WAIT_SECONDS = 15
_MAX_SOURCES_PER_ORGANIZATION = 2


def waiting_line():
    """Overviews share the API answer runner and stay one per session turn."""
    return FairQueue(
        1,
        waiting=OVERVIEW_WAITING,
        private_reserve=1,
        wait_seconds=OVERVIEW_WAIT_SECONDS,
        observe=mark_event,
    )


class UserOverview(StrictModel):
    version: int = Field(ge=1, le=MAX_QUESTIONS)
    locale: OverviewLanguage | None = None
    manual: bool = False

    def suppressed(self, request: Request):
        return not self.manual and request.scope["state"]["summary_on_request"]


def overview_query(result: TurnResponse, query: str):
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


def overview_request(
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


async def _still_current(
    version: int, latest: Callable[[], Awaitable[Session]]
):
    """Tell whether no newer turn, reset or expiry came during the wait.

    Redis gave us a detached copy of the session, so it has to be read again.

    :raises UpstreamError: if nobody can tell now
    """
    try:
        return (await latest()).version == version
    except SessionError as error:
        if error.status != 410:
            raise UpstreamError from None
        return False


@dataclass(frozen=True)
class Overviews:
    """Answer the requests for a summary with what the whole site shares."""

    upstream: Upstream
    # One fair line, claimed with the session and its source network.
    line: FairQueue
    trace: SearchTrace
    # The ordinary store makes the keys for the sessions of both stores.
    admission: Sessions
    events: AppEventSink | None = None

    async def summarize(
        self,
        request: Request,
        session: Session,
        payload: UserOverview,
        store: Sessions,
    ):
        started = monotonic()
        event = OverviewEvent(
            request.scope["state"]["request_id"],
            store.event_session_id(session),
            payload.version,
        )
        try:
            return await self.queue(
                session,
                payload,
                event,
                latest=partial(
                    store.read,
                    session_token(request),
                    request.scope["state"]["owner"],
                ),
                include_fields=current_page(request),
                **admission_keys(request, session, self.admission),
            )
        finally:
            if self.events is not None:
                event.duration_ms = round((monotonic() - started) * 1000, 3)
                self.events.submit(event)

    async def queue(
        self,
        session: Session,
        payload: UserOverview,
        event: OverviewEvent,
        *,
        latest: Callable[[], Awaitable[Session]],
        include_fields: bool,
        client: str,
        network: str | None,
    ):
        """Summarize the latest turn once; never change the search session.

        :param latest: read the committed session after waiting.
        :param client: the session's admission key, for a place in the line.
        :param network: the key of its source network, for the same.
        """
        version = payload.version
        if not session.can_overview(version) or session.overview is None:
            return problem(409, "overview_unavailable")
        saved, session.overview = session.overview, None
        request = saved.model_copy(update={"locale": payload.locale})
        page_rank_by_source = _page_ranks_for_sources(
            request, session.previous_dataset_ids
        )
        if not page_rank_by_source:
            return problem(409, "overview_unavailable")
        link = session.overview_trace if session.capture_enabled else None
        dispatched = False

        def mark_dispatched():
            nonlocal dispatched
            dispatched = True

        try:
            async with (
                turn_budget(OVERVIEW_BUDGET),
                self.line.claim(client, network),
            ):
                if not await _still_current(version, latest):
                    event.outcome = "cancelled"
                    self.trace.finish_overview(session, link, request, None)
                    return problem(409, "overview_unavailable")
                result = await self.upstream.overview(
                    request.model_dump(),
                    on_dispatch=mark_dispatched,
                    capture_stages=link is not None
                    and session.capture_enabled,
                    client=client,
                    network=network,
                )
        except (Busy, UpstreamError) as error:
            reply = _failed_reply(error, dispatched, event)
            if reply.status_code == 429 or not dispatched:
                _restore_overview(session, version, saved)
            else:
                self.trace.finish_overview(session, link, request, None)
            return reply
        except asyncio.CancelledError:
            event.outcome = "cancelled"
            if not dispatched:
                # Leave the trace slot open for the restored offer's retry.
                _restore_overview(session, version, saved)
            else:
                self.trace.finish_overview(session, link, request, None)
            raise
        self.trace.finish_overview(session, link, request, result)
        return _overview_reply(
            result, page_rank_by_source, version, event, include_fields
        )


def _failed_reply(
    error: Busy | UpstreamError, dispatched: bool, event: OverviewEvent
):
    """Let the page ask again for a summary that didn't run."""
    if isinstance(error, Busy) or error.status == 429:
        event.outcome = "busy"
        return problem(429, "busy", error.retry_after)
    if not dispatched:
        return problem(503, "unavailable", error.retry_after)
    return upstream_problem(error)


def _overview_reply(
    result: OverviewResponse,
    page_rank_by_source: Sequence[int],
    version: int,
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
