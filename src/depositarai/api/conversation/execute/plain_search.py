"""Search for the words as typed."""

import logging
from typing import ClassVar, Literal

from depositarai.api.conversation.changes import conditions
from depositarai.api.conversation.commit import record_commit
from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.flow import MessagePiece
from depositarai.api.conversation.planning import NoPlan
from depositarai.api.conversation.wire.public_replies import (
    MESSAGES,
    UNAVAILABLE,
)
from depositarai.api.conversation.wire.turn_plan import executed_plan
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.conditions import public_conditions
from depositarai.api.retrieval.schemas import (
    Conditions,
    RetrievalRequest,
    RetrievalResponse,
    RetrievalText,
)
from depositarai.api.shared.backend import observe_stage
from depositarai.api.shared.stages import Action
from depositarai.conditions.clock import normalize_context
from depositarai.http_server.request_audit import log_diagnostic

from .ranking_text import (
    missing_phrases,
    search_words,
    with_preferred_area,
)
from .search import retrieval_failure

LOGGER = logging.getLogger(__name__)


class PlainSearch(MessagePiece[NoPlan]):
    """Search for the words of the message as they stand."""

    Input = NoPlan
    possible_models = ("embedding",)
    Output: ClassVar[dict[str, type]] = {"reply": TurnResponse}

    async def run(self, turn: TurnContext, value: NoPlan):
        reason: Literal["none", "plan_unavailable"] = "none"
        if value.cause is not None:
            log_diagnostic(
                LOGGER,
                "conversation_degraded",
                turn.request_id,
                cause=value.cause,
            )
            if turn.request.state.has_search and not value.count_notice:
                return "reply", turn.response("unavailable", UNAVAILABLE)
            reason = "plan_unavailable"
        turn.stage = "plain_search"
        text, previous = turn.request.query, turn.request.state
        continuing = bool(value.count_notice and previous.has_search)
        state = (
            previous.updated({"topic": text, "browse": False})
            if continuing
            else SearchState(topic=text)
        )
        retrieval = RetrievalText(query=text)
        ranked = with_preferred_area(retrieval, state.place)
        result = await turn.retrieval.plain_search(
            RetrievalRequest(
                query=ranked.query,
                top_k=turn.request.top_k,
                conditions=Conditions.model_validate(
                    public_conditions(state.model_dump())
                ),
            ),
            turn.request_id,
            admitted=turn.crowded,
            network=turn.network,
            request_deadline=turn.deadline,
        )
        result["context_used"] = normalize_context(turn.clock)
        search = RetrievalResponse.model_validate(result)
        turn.timing |= {"search_" + k: v for k, v in search.timing_ms.items()}
        if search.status != "ok":
            return "reply", retrieval_failure(turn, search)
        if continuing:
            with observe_stage("Commit"):
                turn.plan = executed_plan(previous, state, "refine")
                record_commit(Action.CONTINUE, previous, state, [])
            return "reply", turn.response(
                "ok",
                f"找到 {len(search.cards)} 筆資料集。",
                state=state,
                search=search,
                followup_notice=value.count_notice,
                retrieval_text=retrieval,
                ranking_query=ranked.query if ranked.query != text else None,
            )
        with observe_stage("Commit"):
            dropped = [field for field, *_ in conditions(previous)]
            record_commit(Action.NEW_SEARCH, previous, state, dropped)
        words = search_words(
            retrieval,
            retrieval,
            {},
            translation_failed=False,
            missing=await missing_phrases(turn.settings, text, text),
        )
        return "reply", turn.response(
            "degraded",
            value.count_notice
            or MESSAGES["degraded" if reason == "none" else reason],
            state=state,
            search=search,
            reason=reason,
            retrieval_text=retrieval,
            search_words=words,
        )
