"""Read the message, check its subject and let an agent answer."""

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import replace
from typing import ClassVar, NamedTuple

from depositarai.api.shared.admission import Busy
from depositarai.api.shared.backend import (
    BackendFailure,
    observe_stage,
)
from depositarai.api.shared.model_service import checked_by_answer_model
from depositarai.api.shared.stages import Action, record_planning, stage_status

from . import catalog_answers, scope, second_opinion
from .agents import answer as agents
from .context import Request, TurnContext
from .flow import Piece
from .turn.mentions import (
    Mention,
    committed_year,
    only_conditions,
    read_mentions,
)
from .turn.roles import (
    KINDS,
    OVERRULED_KINDS,
)
from .wire.condition_edits import (
    ConditionEditRequest,
)
from .wire.public_replies import MESSAGES
from .wire.turn_replies import TurnResponse
from .wire.types import SearchState, TurnRequest

LOGGER = logging.getLogger(__name__)


class Read(NamedTuple):
    state: SearchState
    mentions: tuple[Mention, ...]
    edits_only: bool


class Judged(NamedTuple):
    """Carry the decision and its evidence, including distress.

    Include second_opinion for the answer model and scope_verdict if the
    scope model decided. Without a harmless second opinion no agent may
    answer. For distress use refusal="distress" and no allowed kinds.
    """

    read: Read
    refusal: str | None
    allowed_kinds: Sequence[str]
    verdicts: dict[str, str]
    exact_ids: Sequence[str] = ()


class Dispatch(Piece):
    """Distinguish a message from an edit in the condition row."""

    Input = Request
    Output: ClassVar[dict[str, type]] = {
        "message": TurnRequest,
        "edit": ConditionEditRequest,
    }

    async def run(self, turn: TurnContext, value: Request):
        if isinstance(value, ConditionEditRequest):
            return "edit", value
        return "message", value


class ReadMessage(Piece):
    """Find conditions in the words and on the map."""

    Input = TurnRequest
    Output: ClassVar[dict[str, type]] = {"read": Read}

    async def run(self, turn: TurnContext[TurnRequest], value: TurnRequest):
        state = value.state
        if value.map_area:
            state = state.with_place(value.map_area, source="map")
        with observe_stage("Read"):
            mentions = self._read(turn, value, state)
        return "read", Read(
            state, mentions, only_conditions(value.query, mentions)
        )

    def _read(
        self,
        turn: TurnContext[TurnRequest],
        request: TurnRequest,
        state: SearchState,
    ):
        clock = request.context.model_dump() if request.context else None
        mentions = read_mentions(
            request.query, clock, committed_year(state.time)
        )
        found = [
            name
            for name, present in (
                ("text", True),
                ("map_area", request.map_area),
                ("language", any(m.field == "language" for m in mentions)),
                ("date", any(m.field == "time" for m in mentions)),
            )
            if present
        ]
        record_planning("Read", found)
        return tuple(self._applicable(turn, m) for m in mentions)

    def _applicable(self, turn: TurnContext, mention: Mention):
        """Keep only the words if the catalog has no data for the condition."""
        if mention.cue in {"any", "keep"}:
            return mention
        if (
            mention.field == "place"
            and not turn.retrieval.facets.supports_place
        ):
            return _without_area(mention)
        if mention.field in turn.retrieval.facets.empty_choices:
            return replace(mention, field="other", values=())
        return mention


class JudgeMessage(Piece):
    """Decide what the message may ask for."""

    Input = Read
    Output: ClassVar[dict[str, type]] = {"judged": Judged}

    def __init__(self):
        self._answer_only = checked_by_answer_model()
        self.possible_models = (
            ("answer",) if self._answer_only else ("scope", "answer")
        )

    async def run(self, turn: TurnContext[TurnRequest], value: Read):
        return "judged", await self._judge(turn, value)

    async def _judge(self, turn: TurnContext[TurnRequest], read: Read):
        """Return the refusal of a message and limit what may follow it."""
        ask = self._ask_answer_model if self._answer_only else self._ask_both
        # Keep partial evidence if the other model fails.
        verdicts = turn.verdicts
        opinion, verdict = await ask(turn, verdicts)
        if verdict is None:
            return Judged(read, opinion, (), verdicts)
        verdicts["scope_verdict"] = refusal = verdict.decision
        if refusal == "search":
            return Judged(read, None, KINDS, verdicts, verdict.exact_ids)
        # A short follow-up such as 2016 年呢 can look out of scope.
        if read.edits_only and refusal == "out_of_scope":
            return Judged(read, refusal, KINDS, verdicts)
        if opinion is None:
            opinion = await self._second_opinion(turn, verdicts)
        if opinion == "distress":
            return Judged(read, opinion, (), verdicts)
        if verdict.final:
            return Judged(read, refusal, (), verdicts)
        if not opinion:
            stage_status("Check", "failed")
        # The user can search anyway for what is only off topic.
        decision = "unsafe" if opinion == "forbidden" else refusal
        return Judged(
            read,
            decision,
            OVERRULED_KINDS if opinion == "data" else (),
            verdicts,
        )

    async def _ask_both(
        self, turn: TurnContext[TurnRequest], verdicts: dict[str, str]
    ):
        """Ask both models at once. Distress needs no verdict on the scope."""
        request = turn.request
        if request.scope_override:
            return None, await scope.classify(request, turn.call)
        scoped = asyncio.ensure_future(scope.classify(request, turn.call))
        # Read an unused failure, which asyncio would report.
        scoped.add_done_callback(lambda t: t.cancelled() or t.exception())
        try:
            opinion = await self._second_opinion(turn, verdicts)
            return opinion, None if opinion == "distress" else await scoped
        finally:
            scoped.cancel()

    async def _ask_answer_model(
        self, turn: TurnContext[TurnRequest], verdicts: dict[str, str]
    ):
        """Let the answer model decide alone.

        :raises BackendFailure: without a usable answer, because nobody else
            checks the message.
        """
        request = turn.request
        if request.scope_override:
            return None, scope.Verdict(decision="search")
        with observe_stage("Check"):
            opinion = await self._second_opinion(
                turn, verdicts, scope.SCOPE_TIMEOUT_S
            )
            if not opinion:
                raise BackendFailure("nobody has checked the message")
        if opinion == "distress":
            return opinion, None
        ids = await catalog_answers.named(turn.settings, request.query)
        # An ID alone can look like a text without a meaning.
        decision = "search" if ids and opinion == "nothing" else ""
        verdict = scope.corrected(
            request,
            scope.Verdict(decision=decision or scope.DECISIONS[opinion]),
        )
        if verdict.decision == "search":
            verdict = scope.Verdict(decision="search", exact_ids=ids)
        return opinion, verdict

    async def _second_opinion(
        self,
        turn: TurnContext[TurnRequest],
        verdicts: dict[str, str],
        timeout: float = second_opinion.SECOND_OPINION_TIMEOUT_S,
    ) -> str:
        """Ask the planner model about a message; no answer gives ""."""
        request = turn.request
        verdicts["second_opinion"] = "failed"
        try:
            opinion = await second_opinion.asks_for(
                request, turn.call, timeout
            )
        except (BackendFailure, Busy, TimeoutError, ValueError) as error:
            LOGGER.warning(
                "conversation_second_opinion_failed request_id=%s kind=%s",
                turn.request_id,
                type(error).__name__,
            )
            return ""
        verdicts["second_opinion"] = opinion
        return opinion


class AskAgents(Piece):
    """Offer a harmless message to the operator's agents."""

    Input = Judged
    Output: ClassVar[dict[str, type]] = {
        "answered": TurnResponse,
        "refused": TurnResponse,
        "search": Judged,
    }
    possible_models = ("answer",)

    async def run(self, turn: TurnContext[TurnRequest], value: Judged):
        assert turn.extensions is not None
        if reply := await agents.answer(
            turn, turn.extensions, value.read.edits_only, value.verdicts
        ):
            return "answered", reply
        if not value.allowed_kinds:
            return "refused", rejected(turn, value.refusal)
        return "search", value


def _without_area(mention: Mention):
    """Leave only the name of a place, and whether the user rejects it."""
    cue = "" if mention.cue in {"only", "nearby"} else mention.cue
    return replace(mention, values=(), cue=cue if mention.values else "nearby")


def rejected(turn: TurnContext, decision: str | None):
    reason = decision if decision in {"unsafe", "distress"} else "off_topic"
    record_planning("Check", {"action": Action.REJECT, "fields": []})
    return turn.response("rejected", MESSAGES[reason], reason=reason)
