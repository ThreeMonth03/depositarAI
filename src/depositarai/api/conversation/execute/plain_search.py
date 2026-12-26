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
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.schemas import (
    RetrievalRequest,
    RetrievalResponse,
    RetrievalText,
)
from depositarai.api.shared.backend import observe_stage
from depositarai.api.shared.stages import Action
from depositarai.conditions.clock import normalize_context
from depositarai.http_server.request_audit import log_diagnostic

from .search import retrieval_failure

LOGGER = logging.getLogger(__name__)


class PlainSearch(MessagePiece[NoPlan]):
    """Find datasets without any filter. Leave an existing search alone."""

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
            if turn.request.state.has_search:
                return "reply", turn.response("unavailable", UNAVAILABLE)
            reason = "plan_unavailable"
        # Search for the literal text on the CPU, without conditions.
        turn.stage = "plain_search"
        text, previous = turn.request.query, turn.request.state
        state = SearchState(topic=text)
        result = await turn.retrieval.plain_search(
            RetrievalRequest(query=text, top_k=turn.request.top_k),
            turn.request_id,
            admitted=turn.crowded,
            network=turn.network,
        )
        result["context_used"] = normalize_context(turn.clock)
        search = RetrievalResponse.model_validate(result)
        turn.timing |= {"search_" + k: v for k, v in search.timing_ms.items()}
        if search.status != "ok":
            return "reply", retrieval_failure(turn, search)
        with observe_stage("Commit"):
            dropped = [field for field, *_ in conditions(previous)]
            record_commit(Action.NEW_SEARCH, previous, state, dropped)
        return "reply", turn.response(
            "degraded",
            MESSAGES["degraded" if reason == "none" else reason],
            state=state,
            search=search,
            reason=reason,
            retrieval_text=RetrievalText(query=text),
        )
