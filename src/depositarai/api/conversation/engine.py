"""Run one conversation turn: read it, plan it, commit it once and search."""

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
    BackendFailure,
    LocalBackend,
    observe_stage,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.stages import Action
from depositarai.catalog.errors import BundleError
from depositarai.conditions.clock import normalize_context
from depositarai.eligibility import EligibilityError

from .agents.load import Extensions, extensions_from_environment
from .changes import conditions
from .commit import (
    record_commit,
)
from .context import TurnContext
from .dates.calendar_cache import calendar_turn_cache
from .execute.answer import finish_reply
from .flow import Piece, run
from .message import Judged
from .planning import NoPlan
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
        self.extensions = extensions or extensions_from_environment()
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

    def _observe(self, turn: TurnContext, value: object):
        """Record the judges' decisions and protect private messages."""
        if isinstance(value, Judged):
            turn.verdicts = value.verdicts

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
                    turn.step = "plain"
                    _, reply = await PlainSearch().run(turn, NoPlan(None))
                    return reply
                reply = await run(self.extensions.steps, turn, self._observe)
                assert isinstance(reply, TurnResponse)
                return reply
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
                "conversation_failed request_id=%s stage=%s kind=%s step=%s%s",
                turn.request_id,
                turn.stage,
                type(error).__name__,
                turn.step,
                f" {turn.failure}" if turn.failure else "",
            )
            return turn.response("unavailable", UNAVAILABLE)


class PlainSearch(Piece):
    """Search literally for a first message, keeping any existing search."""

    Input = NoPlan
    Output: ClassVar[dict[str, type]] = {"reply": TurnResponse}

    async def run(self, turn: TurnContext, value: NoPlan):
        reason: Literal["none", "plan_unavailable"] = "none"
        if value.cause is not None:
            LOGGER.warning(
                "conversation_degraded request_id=%s cause=%s",
                turn.request_id,
                value.cause,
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
        )
        result["context_used"] = normalize_context(turn.clock)
        search = RetrievalResponse.model_validate(result)
        turn.timing |= {"search_" + k: v for k, v in search.timing_ms.items()}
        if search.status != "ok":
            LOGGER.warning(
                "conversation_failed request_id=%s stage=plain_search step=%s",
                turn.request_id,
                turn.step,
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
