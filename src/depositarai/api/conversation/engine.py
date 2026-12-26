"""Run one conversation turn: read it, plan the search and run it."""

import asyncio
import logging
import time
from contextlib import AsyncExitStack
from typing import ClassVar, Literal

from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.schemas import (
    RetrievalRequest,
    RetrievalResponse,
    RetrievalText,
)
from depositarai.api.shared.admission import Busy, FairQueue, ScoreSession
from depositarai.api.shared.backend import (
    LocalBackend,
    observe_stage,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.stages import Action
from depositarai.conditions.clock import normalize_context
from depositarai.http_server.request_audit import log_diagnostic

from .agents.load import Extensions, extensions_from_environment
from .changes import conditions
from .commit import (
    record_commit,
)
from .context import TurnContext
from .dates.calendar_cache import calendar_turn_cache
from .execute.answer import finish_reply
from .execute.search import retrieval_failure
from .flow import MessagePiece, run
from .message import Judged, rejected
from .planning import NoPlan
from .wire.condition_edits import (
    ConditionEditRequest,
    InvalidCatalogConditionError,
)
from .wire.public_replies import MESSAGES, UNAVAILABLE
from .wire.turn_replies import TurnResponse
from .wire.types import SearchState, TurnRequest

LOGGER = logging.getLogger(__name__)
_QUEUE_CAUSES = {
    "client already admitted",
    "network already waiting",
    "waiting line full",
    "waited too long",
}


class ConversationEngine:
    def __init__(
        self,
        settings: Settings,
        backend: LocalBackend,
        *,
        slots: FairQueue | None = None,
        extensions: Extensions | None = None,
    ):
        self.settings, self.backend = settings, backend
        self.search = RetrievalEngine(backend, settings)
        self.slots = slots if slots is not None else FairQueue()
        self.extensions = extensions or extensions_from_environment(
            literal=settings.literal_search
        )
        # Admission keys with a plain search running: one each, so one
        # network or client cannot hold every plain search.
        self.plain_keys = set()

    @calendar_turn_cache()
    async def turn(
        self,
        request: TurnRequest | ConditionEditRequest,
        request_id: str,
        client: str | None = None,
        network: str | None = None,
        session: ScoreSession | None = None,
        *,
        capture_replay: bool = False,
        require_slot: bool = False,
    ) -> TurnResponse:
        """Plan and search one turn. Without a search in force, fall back
        to a plain search if the line is full or the planner fails.

        :raises Busy: when neither the queue nor a plain search can take
            the turn. With require_slot, refuse instead of overflowing to
            a plain search. After admission, lost capacity yields unavailable.
        """
        now = time.monotonic()
        services = (self.settings, self.backend, self.search)
        options = (request_id, session, capture_replay)
        turn = TurnContext(
            *services,
            request,
            *options,
            arrived=now,
            started=now,
            extensions=self.extensions,
        )
        async with AsyncExitStack() as claims:
            turn.crowded = await self._claim_turn_or_reserve_plain_search(
                turn, client, network, claims, require_slot=require_slot
            )
            turn.started = time.monotonic()
            turn.timing["queue"] = round(
                (turn.started - turn.arrived) * 1000, 3
            )
            reply = await self._run_with_deadline(turn)
        # Nothing of a search belongs to the answer of an agent.
        if (
            self.settings.literal_search
            or turn.crowded
            or reply.status == "degraded"
            or reply.answer
            or reply.reason == "catalog_count"
        ):
            return reply
        return await finish_reply(turn, reply)

    async def _claim_turn_or_reserve_plain_search(
        self,
        turn: TurnContext,
        client: str | None,
        network: str | None,
        stack: AsyncExitStack,
        *,
        require_slot: bool,
    ):
        """Return True for a plain search outside the queue.

        A refused turn raises Busy before the planner can change its state.
        """
        try:
            await stack.enter_async_context(self.slots.claim(client, network))
        except Busy as busy:
            request = turn.request
            if (
                require_slot
                or self.settings.literal_search
                or isinstance(request, ConditionEditRequest)
                or request.scope_override
                # Only the planner can distinguish a new topic from a
                # follow-up. A plain search would replace the whole state.
                or request.state.has_search
            ):
                raise
            log_diagnostic(
                LOGGER,
                "conversation_degraded",
                turn.request_id,
                cause=str(busy) if str(busy) in _QUEUE_CAUSES else "busy",
            )
            await stack.enter_async_context(self.search.plain_capacity())
            key = client if network is None else network
            if key in self.plain_keys:
                raise Busy("plain search already running") from None
            if key is not None:
                self.plain_keys.add(key)
                stack.callback(self.plain_keys.discard, key)
            return True
        return False

    async def _run_with_deadline(
        self,
        turn: TurnContext,
    ):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + turn.deadline - time.monotonic()
        try:
            async with asyncio.timeout_at(deadline):
                reply = await run(
                    self.extensions.steps,
                    turn,
                    until=Judged if turn.crowded else None,
                )
                if isinstance(reply, Judged):
                    if not reply.allowed_kinds:
                        return rejected(turn, "off_topic")
                    reply = await run(
                        self.extensions.steps, turn, start=NoPlan(None)
                    )
                assert isinstance(reply, TurnResponse)
                return reply
        except InvalidCatalogConditionError:
            raise
        except Exception as error:
            if turn.crowded and isinstance(error, Busy):
                error.charged = turn.scope_started
                raise
            # After admission, a 429 would refund an attempt that already ran.
            # Exception text can contain the question or model output.
            log_diagnostic(
                LOGGER,
                "conversation_failed",
                turn.request_id,
                stage=turn.stage,
                kind=type(error).__name__,
                step=turn.step,
                failure=turn.failure or None,
            )
            return turn.response("unavailable", UNAVAILABLE)


class PlainSearch(MessagePiece[NoPlan]):
    """Search literally for a first message, keeping any existing search."""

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
        return "reply", await self._plain(turn, reason)

    async def _plain(
        self, turn: TurnContext, reason: Literal["none", "plan_unavailable"]
    ):
        """Search for the literal text on the CPU, without conditions."""
        turn.stage = "plain_search"
        text, previous = turn.request.query, turn.request.state
        state = SearchState(topic=text)
        result = await turn.retrieval.plain_search(
            RetrievalRequest(query=text, top_k=turn.request.top_k),
            turn.request_id,
            admitted=turn.crowded,
        )
        result["context_used"] = normalize_context(turn.clock)
        search = RetrievalResponse.model_validate(result)
        turn.timing |= {"search_" + k: v for k, v in search.timing_ms.items()}
        if search.status != "ok":
            return retrieval_failure(turn, search)
        with observe_stage("Commit"):
            dropped = [field for field, *_ in conditions(previous)]
            record_commit(Action.NEW_SEARCH, previous, state, dropped)
        return turn.response(
            "degraded",
            MESSAGES["degraded" if reason == "none" else reason],
            state=state,
            search=search,
            reason=reason,
            retrieval_text=RetrievalText(query=text),
        )
