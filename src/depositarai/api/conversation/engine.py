"""Run one conversation turn: read it, plan it, commit it once and search."""

import asyncio
import logging
import time
from contextlib import AsyncExitStack
from typing import Literal

from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.schemas import (
    RetrievalRequest,
    RetrievalResponse,
    RetrievalText,
)
from depositarai.api.shared.admission import Busy, FairQueue, ScoreSession
from depositarai.api.shared.backend import (
    BackendFailure,
    LocalBackend,
    observe_stage,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.stages import Action
from depositarai.catalog.errors import BundleError
from depositarai.conditions.clock import normalize_context
from depositarai.eligibility import EligibilityError

from .agents.load import Extensions
from .changes import conditions
from .commit import (
    record_commit,
)
from .context import TurnContext
from .dates.calendar_cache import calendar_turn_cache
from .execute.answer import finish_reply
from .flow import load, run
from .planning import PlanUnavailableError
from .wire.condition_edits import (
    ConditionEditRequest,
    InvalidCatalogConditionError,
)
from .wire.public_replies import MESSAGES, UNAVAILABLE
from .wire.turn_replies import TurnResponse
from .wire.types import SearchState, TurnRequest

LOGGER = logging.getLogger(__name__)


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
        self.extensions = extensions or Extensions()
        self.steps = load()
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
    ) -> TurnResponse:
        """Plan and search one turn. Without a search in force, fall back
        to a plain search if the line is full or the planner fails.

        :raises Busy: when the line refuses the turn and a plain search
            would replace a search in force or is otherwise unavailable.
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
        async with AsyncExitStack() as admitted:
            queue_busy = await self._admit_turn(
                turn, client, network, admitted
            )
            turn.started = time.monotonic()
            turn.timing["queue"] = round(
                (turn.started - turn.arrived) * 1000, 3
            )
            reply = await self._run(turn, queue_busy)
        # Nothing of a search belongs to the answer of an agent.
        if reply.status == "degraded" or reply.answer:
            return reply
        return await finish_reply(turn, reply)

    async def _admit_turn(
        self,
        turn: TurnContext,
        client: str | None,
        network: str | None,
        stack: AsyncExitStack,
    ):
        """Return whether the line is full and a plain search has room."""
        try:
            await stack.enter_async_context(self.slots.claim(client, network))
        except Busy as busy:
            request = turn.request
            if (
                isinstance(request, ConditionEditRequest)
                or request.scope_override
                # Only the planner can distinguish a new topic from a
                # follow-up. A plain search would replace the whole state.
                or request.state.has_search
            ):
                raise
            LOGGER.warning(
                "conversation_degraded request_id=%s cause=%s",
                turn.request_id,
                busy,
            )
            key = client if network is None else network
            if key in self.plain_keys:
                raise Busy("plain search already running") from None
            if key is not None:
                self.plain_keys.add(key)
                stack.callback(self.plain_keys.discard, key)
            return True
        return False

    async def _run(
        self,
        turn: TurnContext,
        queue_busy: bool,
    ):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + turn.deadline - time.monotonic()
        try:
            async with asyncio.timeout_at(deadline):
                if queue_busy:
                    return await self._plain(turn)
                try:
                    return await run(self.steps, turn)
                except PlanUnavailableError as error:
                    LOGGER.warning(
                        "conversation_degraded request_id=%s cause=%s",
                        turn.request_id,
                        error,
                    )
                    if turn.request.state.has_search:
                        # 地點跟前面一樣 is no subject, so the search stays.
                        return turn.response("unavailable", UNAVAILABLE)
                    return await self._plain(turn, reason="plan_unavailable")
        except InvalidCatalogConditionError:
            raise
        except (
            BackendFailure,
            BundleError,
            EligibilityError,
            # Capacity lost after admission: the turn already ran, so it
            # must not answer 429, which callers read as never admitted.
            Busy,
            ValueError,
            TypeError,
            KeyError,
            TimeoutError,
        ) as error:
            if queue_busy and isinstance(error, Busy):
                raise
            # No query, model output, credentials or exception text in
            # logs.
            LOGGER.warning(
                "conversation_failed request_id=%s stage=%s kind=%s",
                turn.request_id,
                turn.stage,
                type(error).__name__,
            )
            return turn.response("unavailable", UNAVAILABLE)

    async def _plain(
        self,
        turn: TurnContext,
        *,
        reason: Literal["none", "plan_unavailable"] = "none",
    ):
        """Search for the literal text on the CPU, without conditions."""
        turn.stage = "plain_search"
        text, previous = turn.request.query, turn.request.state
        state = SearchState(topic=text)
        result = await self.search.plain_search(
            RetrievalRequest(query=text, top_k=turn.request.top_k),
            turn.request_id,
        )
        result["context_used"] = normalize_context(turn.clock)
        search = RetrievalResponse.model_validate(result)
        turn.timing |= {"search_" + k: v for k, v in search.timing_ms.items()}
        if search.status != "ok":
            LOGGER.warning(
                "conversation_failed request_id=%s stage=plain_search",
                turn.request_id,
            )
            return turn.response("unavailable", UNAVAILABLE)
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
