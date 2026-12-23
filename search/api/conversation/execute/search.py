"""Run the search that a turn committed."""

import asyncio
import logging
from dataclasses import replace

from search.planning.clock import normalize_context

from ...retrieval.engine import public_conditions
from ...retrieval.schemas import (
    Conditions,
    RetrievalRequest,
    RetrievalResponse,
    RetrievalText,
)
from .. import cues
from .. import notices as condition_notices
from ..commit import CommittedTurn, executed_plan
from ..condition_edits import ConditionEditRequest
from ..context import TurnContext
from ..periods import BrowseAreaUnavailableError, browse_search
from ..public_replies import UNAVAILABLE
from ..translation import needs_translation
from ..turn.apply import without_area
from ..turn_replies import TurnResponse
from ..wire_types import SearchState, TurnRequest
from .ranking_text import subject_text, with_preferred_area
from .resources import link_resources

LOGGER = logging.getLogger("search.api.conversation.engine")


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


def _without_area(turn, committed):
    """Drop an area that cannot be checked, and say so."""
    state = committed.state.with_place(None)
    if state == SearchState(browse=True):
        # The name of the area is then the only subject.
        state = SearchState(topic=turn.request.query)
    label = condition_notices.area_label(committed.state.place)
    return replace(
        committed,
        state=state,
        plan=executed_plan(turn.request.state, state, committed.plan.action),
        notices=[
            condition_notices.omitted_notice([label]),
            *committed.notices,
        ],
        omitted=[*committed.omitted, "place"],
    )


async def _browse(turn, committed):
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
    return _found(turn, committed, search)


async def _rank(turn, committed):
    request, state = turn.request, committed.state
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
        literal_query=request.query,
        exact_ids=turn.exact_ids,
        exclude_version=cues.version_exclusion(request.query)
        if isinstance(request, TurnRequest)
        else None,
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
    search = await link_resources(turn.settings, request, search, state)
    return _found(turn, committed, search, text, ranked.query)


def _found(turn, committed, search, text=None, ranking_query=None):
    if ranking_query == committed.state.topic:
        ranking_query = None
    return turn.response(
        "ok",
        f"找到 {len(search.cards)} 筆資料集。",
        state=committed.state,
        search=search,
        notices=list(committed.notices),
        retrieval_text=text,
        ranking_query=ranking_query,
    )


async def _subject_text(request, committed) -> RetrievalText:
    state = committed.state
    if isinstance(request, ConditionEditRequest):
        # A condition edit keeps the subject, so its translation stands.
        saved = request.retrieval_text or RetrievalText(query=state.topic)
        forms = [saved.query_zh or "", *saved.query_en]
        if (area := request.state.place) != state.place:
            forms = [without_area(form, area) for form in forms]
        chinese, *english = forms
        return subject_text(
            state, chinese or None, list(filter(None, english))
        )
    forms = await committed.translate(state.topic)
    if needs_translation(state.topic):
        return subject_text(state, next(iter(forms), None), [])
    return subject_text(state, None, forms)
