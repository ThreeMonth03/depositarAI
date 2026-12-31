"""Understand the message."""

import asyncio
import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from typing import ClassVar, NamedTuple

from depositarai.api.shared.admission import Busy
from depositarai.api.shared.backend import (
    BackendFailure,
    LocalBackend,
    observe_stage,
)
from depositarai.api.shared.model_service import checked_by_answer_model
from depositarai.api.shared.model_slots import ModelSlots
from depositarai.api.shared.stages import Action, record_planning, stage_status
from depositarai.http_server.request_audit import log_diagnostic

from . import (
    references,
    scope,
    second_opinion,
    site_section,
)
from .agents import answer as agents
from .agents.catalog_search import SEARCH_MODELS
from .context import TurnContext
from .flow import MessagePiece
from .turn.mention_parts import Mention, conditions_of, numbered
from .turn.mentions import read_mentions
from .turn.period_mentions import committed_year
from .turn.roles import (
    KINDS,
    OVERRULED_KINDS,
)
from .turn.topic_text import only_conditions
from .wire.public_replies import MESSAGES
from .wire.turn_replies import TurnResponse
from .wire.types import SearchState, TurnRequest

LOGGER = logging.getLogger(__name__)
CROWDED_CHECK_SECONDS = 2


class MessageReading(NamedTuple):
    """Candidate conditions in written order, before the planner assigns roles.

    State includes the map selection. edits_only means the words give
    conditions alone, without a new topic.
    """

    state: SearchState
    condition_mentions: tuple[Mention, ...]
    edits_only: bool
    reference_ids: tuple[str, ...] = ()

    def with_mentions(self, query: str, mentions: tuple[Mention, ...]):
        """Go on with the conditions that the planner's reply leaves."""
        return self._replace(
            condition_mentions=mentions,
            edits_only=only_conditions(query, mentions),
        )


class Judged(NamedTuple):
    """Carry the permitted plans. An empty list allows only an agent reply."""

    read: MessageReading
    allowed_kinds: Sequence[str]
    exact_ids: Sequence[str] = ()
    # If the planner fails, nothing is searched. This refusal stays, unless
    # the second opinion saw a question about data.
    refusal_if_no_plan: str | None = None


class ReadMessage(MessagePiece[TurnRequest, TurnRequest]):
    """Find dates, places, formats and other filters in the message.

    Return a replacement TurnRequest before this step. Here it becomes
    turn.request for later steps. After this point change the value passed
    along the edge, since a new request would leave the reading stale.
    """

    Input = TurnRequest
    Output: ClassVar[dict[str, type]] = {"read": MessageReading}

    async def run(self, turn: TurnContext[TurnRequest], value: TurnRequest):
        turn.use_message(value)
        with observe_stage("Read"):
            ids = await references.reference(turn.settings, value.query)
            return "read", self._read(turn, value, ids)

    @staticmethod
    def read_again(
        turn: TurnContext[TurnRequest],
        read: MessageReading,
        roles: Mapping[str, str],
        state: SearchState,
    ) -> tuple[MessageReading, dict[str, str]]:
        """Read the message as a change of an earlier search.

        3月 is then March of the year of that search, and 3月到5月 is one
        condition instead of two. It takes the role of the words it overlaps.
        Words that mean nothing there stay as they were read, for a notice.
        """
        request = turn.request.model_copy(update={"state": state})
        again = ReadMessage._read(turn, request)
        found = [item for item in again.condition_mentions if item.values]
        unused = (
            replace(item, values=())
            for item in read.condition_mentions
            if not any(item.overlaps(other) for other in found)
        )
        mentions = tuple(sorted((*found, *unused), key=lambda it: it.span))
        planned = numbered(read.condition_mentions)
        fitting = {}
        for key, item in numbered(mentions).items():
            given = {
                role
                for old, role in roles.items()
                if planned[old].overlaps(item)
            }
            if len(given) == 1:
                fitting[key] = given.pop()
        mentions, fitting = conditions_of(mentions, fitting)
        return again._replace(condition_mentions=mentions), fitting

    @staticmethod
    def _read(
        turn: TurnContext[TurnRequest],
        request: TurnRequest,
        reference_ids: tuple[str, ...] = (),
    ):
        facets = turn.retrieval.facets
        bundle = facets.bundle
        return ReadMessage.read_conditions(
            request,
            supports_place=facets.supports_place,
            empty_choices=facets.empty_choices,
            publisher_names=bundle.publishers.by_name if bundle else None,
            reference_ids=reference_ids,
        )

    @staticmethod
    def read_conditions(
        request: TurnRequest,
        *,
        supports_place: bool,
        empty_choices: Collection[str],
        publisher_names: Mapping[str, tuple[str, ...]] | None,
        reference_ids: tuple[str, ...] = (),
    ) -> MessageReading:
        """Read the conditions with the choices available on this turn."""
        state = request.state
        if request.map_area:
            state = state.with_place(request.map_area, source="map")
        if reference_ids:
            record_planning("Read", ["text"])
            return MessageReading(state, (), False, reference_ids)

        clock = request.context.model_dump() if request.context else None
        mentions = read_mentions(
            request.query,
            clock,
            committed_year(state.time, request.query),
            publisher_names=publisher_names,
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
        applicable = tuple(
            ReadMessage._applicable(m, supports_place, empty_choices)
            for m in mentions
        )
        # A bare name can be the subject until the planner has replied.
        conditions, _ = conditions_of(applicable, {})
        return MessageReading(
            state, applicable, only_conditions(request.query, conditions)
        )

    @staticmethod
    def _applicable(
        mention: Mention, supports_place: bool, empty_choices: Collection[str]
    ):
        """Keep only the words if the catalog has no data for the condition."""
        if mention.cue in {"any", "keep"}:
            return mention
        if mention.field == "place" and not supports_place:
            # A missing facet label cannot rule out an explicit restriction.
            if mention.cue == "only" and mention.values:
                return mention
            return _without_area(mention)
        if mention.field in empty_choices:
            return replace(mention, field="other", values=())
        return mention


def has_separate_subject(backend: LocalBackend | None = None):
    """Overflow may use only a subject model independent of the answer."""
    # The diagram has no running backend. Group the site's servers as at start.
    slots = (
        ModelSlots()
        if backend is None
        else getattr(backend, "model_slots", None)
    )
    return not checked_by_answer_model() and (
        not slots or slots.separate_scope()
    )


class JudgeMessage(MessagePiece[MessageReading, TurnRequest]):
    """Decide whether the site may answer."""

    Input = MessageReading
    Output: ClassVar[dict[str, type]] = {
        "judged": Judged,
        "agents": Judged,
        "refused": TurnResponse,
    }

    optional = ("agents",)
    usual = "judged"

    def __init__(self):
        self._answer_only = checked_by_answer_model()
        self.possible_models = (
            ("answer",) if self._answer_only else ("scope", "answer")
        )

    async def run(self, turn: TurnContext[TurnRequest], value: MessageReading):
        if turn.crowded:
            decision = await self._crowded(turn, value)
        else:
            decision = await self._judge(turn, value)
        if isinstance(decision, TurnResponse):
            return "refused", decision
        if turn.about_site:
            return "refused", rejected(turn, "off_topic")
        turn.let_through = bool(decision.allowed_kinds)
        site = turn.extensions
        if "agents" in self.connected and site and site.agents:
            return "agents", decision
        return "judged", decision

    async def _crowded(
        self, turn: TurnContext[TurnRequest], read: MessageReading
    ):
        """Ask only the independent subject model, once, or return busy."""
        try:
            with observe_stage("Check"):
                async with asyncio.timeout(CROWDED_CHECK_SECONDS):
                    opinion = await second_opinion.asks_for(
                        turn.request,
                        turn.call,
                        CROWDED_CHECK_SECONDS,
                        subject_only=True,
                    )
        except (BackendFailure, TimeoutError, ValueError):
            raise Busy() from None
        if opinion == "distress":
            return rejected(turn, opinion)
        verdict = scope.Verdict(decision=scope.DECISIONS[opinion])
        decision = scope.corrected(turn.request, verdict).decision
        if decision == "out_of_scope" and read.edits_only:
            raise Busy()
        turn.verdicts["scope_verdict"] = decision
        if decision != "search":
            return rejected(turn, decision)
        return Judged(read, KINDS)

    async def _judge(
        self, turn: TurnContext[TurnRequest], read: MessageReading
    ):
        """End final refusals here and limit what the planner may do."""
        ask = self._ask_answer_model if self._answer_only else self._ask_both
        # Keep partial evidence if the other model fails.
        opinion, verdict = await ask(turn)
        if verdict is None:
            return rejected(turn, opinion)
        turn.verdicts["scope_verdict"] = refusal = verdict.decision
        if refusal == "search":
            return await _allowed(turn, read, verdict)
        # A short follow-up such as 2016 年呢 can look out of scope.
        if read.edits_only and refusal == "out_of_scope":
            return Judged(read, KINDS, refusal_if_no_plan=refusal)
        if opinion is None:
            opinion = await self._second_opinion(turn)
        if opinion == "distress":
            return rejected(turn, opinion)
        if not opinion and not verdict.final:
            stage_status("Check", "failed")
        # The user can search anyway for what is only off topic.
        if opinion == "data" and not verdict.final:
            return Judged(read, OVERRULED_KINDS, refusal_if_no_plan=refusal)
        if opinion == "this_site":
            turn.about_site = (
                await site_section.find(turn) or site_section.GENERAL
            )
        # "Is this free? And where does she live?" gets the answer about the
        # site, but the reason keeps the page from offering a search.
        if opinion == "forbidden" or refusal == "unsafe":
            return rejected(turn, "unsafe")
        return Judged(read, ())

    async def _ask_both(self, turn: TurnContext[TurnRequest]):
        """Ask both models at once. Distress needs no verdict on the scope."""
        request = turn.request
        if request.scope_override:
            return None, await scope.classify(request, turn.call)
        scoped = asyncio.ensure_future(scope.classify(request, turn.call))
        # Read an unused failure, which asyncio would report.
        scoped.add_done_callback(lambda t: t.cancelled() or t.exception())
        try:
            opinion = await self._second_opinion(turn)
            return opinion, None if opinion == "distress" else await scoped
        finally:
            scoped.cancel()

    async def _ask_answer_model(self, turn: TurnContext[TurnRequest]):
        """Let the answer model decide alone.

        :raises BackendFailure: without a usable answer, because nobody else
            checks the message.
        """
        request = turn.request
        if request.scope_override:
            return None, scope.Verdict(decision="search")
        with observe_stage("Check"):
            opinion = await self._second_opinion(turn)
            if not opinion:
                raise BackendFailure("nobody has checked the message")
        if opinion == "distress":
            return opinion, None
        ids = await references.named(turn.settings, request.query)
        # An ID alone can look like a text without a meaning.
        unclear = opinion in {"nothing", "this_site"}
        decision = "search" if ids and unclear else ""
        verdict = scope.corrected(
            request,
            scope.Verdict(decision=decision or scope.DECISIONS[opinion]),
        )
        if verdict.decision == "search":
            verdict = scope.Verdict(decision="search", exact_ids=ids)
        return opinion, verdict

    async def _second_opinion(self, turn: TurnContext[TurnRequest]) -> str:
        """Ask the planner model about a message; no answer gives ""."""
        request = turn.request
        turn.verdicts["second_opinion"] = "failed"
        try:
            opinion = await second_opinion.asks_for(
                request, turn.call, scope.CHECK_TIMEOUT_S
            )
        except (BackendFailure, Busy, TimeoutError, ValueError) as error:
            log_diagnostic(
                LOGGER,
                "conversation_second_opinion_failed",
                turn.request_id,
                kind=type(error).__name__,
            )
            return ""
        # Whoever asks to search anyway wants data.
        if opinion == "this_site" and request.scope_override:
            opinion = "data"
        turn.verdicts["second_opinion"] = opinion
        return opinion


class AskAgents(MessagePiece[Judged, TurnRequest]):
    """Let an agent of this site answer, if one fits the question."""

    Input = Judged
    usual = "search"
    Output: ClassVar[dict[str, type]] = {
        "answered": TurnResponse,
        "search": Judged,
    }
    possible_models = ("answer", *SEARCH_MODELS)

    async def run(self, turn: TurnContext[TurnRequest], value: Judged):
        assert turn.extensions is not None
        if reply := await agents.answer(
            turn, turn.extensions, value.read.edits_only
        ):
            return "answered", reply
        return "search", value


async def _allowed(
    turn: TurnContext, read: MessageReading, verdict: scope.Verdict
):
    """Let the planner read what the scope model takes for a search.

    A first message about the site gets its answer, unless it names a place, a
    period or a dataset. "Only CSV, please" can start a search, too, while
    "Do you read the whole PDF?" asks only about the site. If no section is
    found for a message with a filter, the filter counts.
    """
    fields = {item.field for item in read.condition_mentions}
    if (
        turn.verdicts.get("second_opinion") == "this_site"
        and read.state == SearchState()
        and not read.reference_ids
        and not verdict.exact_ids
        and not fields & {"time", "place"}
    ):
        section = await site_section.find(turn)
        if not fields or section not in {None, "help#conditions"}:
            turn.about_site = section or site_section.GENERAL
            return Judged(read, ())
    return Judged(read, KINDS, verdict.exact_ids)


def _without_area(mention: Mention):
    """Leave only the name of a place, and whether the user rejects it."""
    cue = "" if mention.cue in {"only", "nearby"} else mention.cue
    named = mention.values or mention.anchor
    return replace(mention, values=(), cue=cue if named else "nearby")


def rejected(turn: TurnContext, decision: str | None):
    if turn.let_through is None:
        turn.let_through = False
    reason = decision if decision in {"unsafe", "distress"} else "off_topic"
    record_planning("Check", {"action": Action.REJECT, "fields": []})
    return turn.response(
        "rejected",
        MESSAGES[reason],
        reason=reason,
        about_site=turn.about_site,
    )
