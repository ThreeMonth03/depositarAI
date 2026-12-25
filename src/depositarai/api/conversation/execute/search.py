"""Run the search that a turn committed."""

import asyncio
import logging
from dataclasses import replace

from depositarai.api.conversation import cues
from depositarai.api.conversation import notices as condition_notices
from depositarai.api.conversation.commit import CommittedTurn
from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.translation import needs_translation
from depositarai.api.conversation.turn.apply import without_area
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
    RestoreCondition,
)
from depositarai.api.conversation.wire.public_replies import UNAVAILABLE
from depositarai.api.conversation.wire.turn_plan import executed_plan
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval.candidates import SearchHints
from depositarai.api.retrieval.conditions import public_conditions
from depositarai.api.retrieval.schemas import (
    Conditions,
    RetrievalRequest,
    RetrievalResponse,
    RetrievalText,
)
from depositarai.api.shared.catalog import withdrawals
from depositarai.conditions.clock import normalize_context

from .periods import BrowseAreaUnavailableError, browse_search
from .ranking_text import subject_text, with_preferred_area
from .resources import link_resources

LOGGER = logging.getLogger(__name__)


async def execute_search(
    turn: TurnContext, committed: CommittedTurn
) -> TurnResponse:
    """List the newest matches without a subject, or rank by the subject."""
    if committed.state.browse:
        try:
            return await _browse(turn, committed)
        except BrowseAreaUnavailableError:
            state = committed.state
            if state.has_map_area or not isinstance(turn.request, TurnRequest):
                return turn.response("unavailable", UNAVAILABLE)
        committed = _without_area(turn, committed)
        turn.plan = committed.plan
        if committed.state.browse:
            return await _browse(turn, committed)
    return await _rank(turn, committed)


def _without_area(turn: TurnContext, committed: CommittedTurn):
    """Drop an area that cannot be checked, and say so."""
    state = committed.state.with_place(None)
    if state == SearchState(browse=True):
        # The name of the area is then the only subject.
        state = SearchState(topic=turn.request.query)
    return replace(
        committed,
        state=state,
        plan=executed_plan(turn.request.state, state, committed.plan.action),
        notices=[
            condition_notices.omitted_notice(["地區"]),
            *committed.notices,
        ],
        omitted=[*committed.omitted, "place"],
    )


async def _browse(turn: TurnContext, committed: CommittedTurn):
    search = await asyncio.to_thread(
        browse_search,
        turn.settings,
        turn.request,
        committed.state,
        turn.request_id,
        normalize_context(turn.clock),
    )
    if search is None:
        return turn.response("unavailable", UNAVAILABLE)
    return await _found(turn, committed, search)


async def _rank(turn: TurnContext, committed: CommittedTurn):
    request, state = turn.request, committed.state
    message = request.message
    text = await _subject_text(request, committed)
    ranked = with_preferred_area(text, state.place)
    result = await turn.retrieval.search(
        RetrievalRequest(
            **ranked.model_dump(),
            top_k=request.top_k,
            conditions=Conditions.model_validate(
                public_conditions(state.model_dump())
            ),
        ),
        turn.request_id,
        turn.session,
        capture_replay=turn.capture_replay,
        request_deadline=turn.deadline,
        hints=SearchHints(
            literal_query=message or request.query,
            exact_ids=turn.exact_ids,
            exclude_version=cues.version_exclusion(message)
            if message
            else None,
        ),
    )
    result["context_used"] = normalize_context(turn.clock)
    replay = result.pop("rerank_replay", None)
    pinned = result.pop("_pinned_first", None)
    search = RetrievalResponse.model_validate(result)
    search._rerank_replay = replay
    search._pinned_first = pinned
    turn.timing |= {"search_" + k: v for k, v in search.timing_ms.items()}
    if search.status != "ok":
        LOGGER.warning(
            "conversation_failed request_id=%s stage=retrieval_pipeline",
            turn.request_id,
        )
        return turn.response("unavailable", UNAVAILABLE)
    return await _found(turn, committed, search, text, ranked.query)


async def _found(
    turn: TurnContext,
    committed: CommittedTurn,
    search: RetrievalResponse,
    text: RetrievalText | None = None,
    ranking_query: str | None = None,
):
    search = await link_resources(
        turn.settings, turn.request, search, committed.state
    )
    if ranking_query == committed.state.topic:
        ranking_query = None
    if not withdrawals(turn.settings).ids.isdisjoint(
        card.dataset_id for card in search.cards
    ):
        return turn.response("unavailable", UNAVAILABLE)
    return turn.response(
        "ok",
        f"找到 {len(search.cards)} 筆資料集。",
        state=committed.state,
        search=search,
        notices=list(committed.notices),
        retrieval_text=text,
        ranking_query=ranking_query,
    )


async def _subject_text(
    request: TurnRequest | ConditionEditRequest, committed: CommittedTurn
) -> RetrievalText:
    state = committed.state
    if isinstance(request, ConditionEditRequest):
        # A condition edit keeps the subject, so its translation stands.
        saved = request.retrieval_text or RetrievalText(query=state.topic)
        if isinstance(request.edit, RestoreCondition):
            # These forms already belong to the restored area and lunar date.
            return saved
        forms = [saved.query_zh or "", *saved.query_en]
        if (area := request.state.place) != state.place:
            forms = [without_area(form, area) for form in forms]
        chinese, *english = forms
        return subject_text(
            state, chinese or None, list(filter(None, english))
        )
    forms = (
        await committed.translate(state.topic) if committed.translate else ()
    )
    if needs_translation(state.topic):
        return subject_text(state, next(iter(forms), None), [])
    return subject_text(state, None, forms)
