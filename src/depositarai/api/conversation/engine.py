"""Run one conversation turn: read it, plan it, commit it once and search."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from enum import StrEnum
from functools import partial
from typing import Any, Literal, TypeIs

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
from depositarai.api.shared.catalog import sealed_bundle
from depositarai.api.shared.config import Settings
from depositarai.api.shared.model_calls import planner_attempt
from depositarai.api.shared.model_service import checked_by_answer_model
from depositarai.api.shared.session_cache import has_time_left
from depositarai.api.shared.stages import Action, record_planning, stage_status
from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.catalog.errors import BundleError
from depositarai.conditions.clock import normalize_context
from depositarai.eligibility import EligibilityError

from . import catalog_answers, cues, scope, second_opinion
from .agents import answer as agents
from .agents.load import Extensions
from .changes import conditions
from .commit import (
    CommittedTurn,
    pack_notices,
    record_commit,
    turn_notices,
)
from .context import TurnContext
from .dates.calendar_cache import calendar_turn_cache
from .execute.answer import finish_reply
from .execute.search import execute_search
from .execute.shown_record import (
    ANSWER_TIMEOUT_S,
    answer_record_question,
    earlier_search_notice,
)
from .translation import TranslationReplyError, call_adapter, checked_forms
from .turn.apply import Applied, apply_roles, without_area
from .turn.ask import (
    PlannerRequest,
    Reading,
    Reply,
    list_request,
    planner_request,
    read_list,
    read_reply,
)
from .turn.mentions import (
    MAX_MENTIONS,
    Mention,
    committed_year,
    only_conditions,
    read_mentions,
    says_more,
)
from .turn.roles import (
    OVERRULED_KINDS,
    SEARCH_KINDS,
    narrowed,
    plain_roles,
)
from .wire.condition_edits import (
    ConditionEdit,
    ConditionEditRequest,
    InvalidCatalogConditionError,
    RepeatCondition,
    RestoreCondition,
    SetCatalogCondition,
    SetCondition,
)
from .wire.public_replies import MESSAGES, UNAVAILABLE
from .wire.turn_plan import TurnPlan, executed_plan
from .wire.turn_replies import TurnResponse
from .wire.types import SearchState, ShownRecord, TurnRequest

LOGGER = logging.getLogger(__name__)
# One planner generation; well under the turn deadline.
PLAN_TIMEOUT_S = 60
LIST_TIMEOUT_S = 15
# Kept back from a second try, so that a plain search still fits after it.
PLAIN_RESERVE_S = 10
MIN_RETRY_S = 5
# One short generation, usually 2-5 s; a slower one searches without it.
TRANSLATION_DEADLINE_S = 15
_ACTIONS = {
    "clarify": Action.CLARIFY,
    "new_search": Action.NEW_SEARCH,
    "refine": Action.CONTINUE,
    "record_question": Action.ASK_SHOWN_RECORD,
    "unsafe": Action.REJECT,
}


class PlanUnavailableError(Exception):
    """The planner gave no usable reply, so the turn searches plainly."""


class PlannerRetry(StrEnum):
    UNREADABLE = "unreadable reply"
    NO_CHANGE = "refinement without a change"
    FOREIGN_TOPIC = "topic from elsewhere"
    REFUSED_WITH_TITLES = "refused beside titles"


@dataclass(frozen=True)
class _Try:
    """How to ask the planner, and what was wrong with its first reply."""

    shown: dict[int, str]
    own_topic: bool = False
    note: str | None = None


def _second_try(doubt: str, titles: dict[int, str], state: SearchState):
    if doubt == PlannerRetry.NO_CHANGE:
        return _Try(titles, note="unchanged")
    if doubt == PlannerRetry.UNREADABLE:
        return _Try(titles, note="unusable")
    # A title may have steered the whole reply, so the second question only
    # numbers the datasets. Its topic often lacks the old subject or the new
    # words, so the message is the topic.
    return _Try(dict.fromkeys(titles, ""), state.has_search, "unusable")


def _doubt(
    reply: Reply,
    asked: _Try,
    query: str,
    state: SearchState,
    mentions: tuple[Mention, ...],
):
    """Return why a reply isn't used at once, or nothing."""
    if reply.foreign_topic:
        return PlannerRetry.FOREIGN_TOPIC
    # Only the message can get itself refused, not a title.
    if reply.kind == "unsafe" and any(asked.shown.values()):
        return PlannerRetry.REFUSED_WITH_TITLES
    # The second question asked only for a topic. 謝謝 has none.
    if asked.note == "unchanged" and reply.kind not in SEARCH_KINDS:
        return PlannerRetry.NO_CHANGE
    changes = reply.kind != "refine" or reply.topic or mentions
    if not changes and says_more(query, state.topic, ()):
        return PlannerRetry.NO_CHANGE
    return ""


def _spare(reply: Reply | None, doubt: str, asked: _Try):
    """Return a reply that still counts if no better one comes.

    A title may have steered its kind and its roles as well as its topic.
    """
    harmless = doubt == PlannerRetry.NO_CHANGE or not any(asked.shown.values())
    return reply if harmless else None


def _left(turn: TurnContext):
    """Return the seconds for the planner before a plain search must start."""
    return turn.deadline - time.monotonic() - PLAIN_RESERVE_S


def _is_edit(
    turn: TurnContext[TurnRequest] | TurnContext[ConditionEditRequest],
) -> TypeIs[TurnContext[ConditionEditRequest]]:
    return isinstance(turn.request, ConditionEditRequest)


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
        # Admission keys with a plain search running: one each, so one
        # network or client cannot hold every plain search.
        self.plain_keys = set()

    async def topic_forms(
        self,
        topic: str,
        call: Callable[[str, dict[str, Any], float], Awaitable[Any]],
        request_id: str,
        session: ScoreSession | None,
    ):
        """Return checked forms, reusing only this session's translations.

        A failed or late call leaves this turn to search with the original
        topic. Later turns can try again.
        """
        key = (session.key if session else None, topic.casefold())
        cache = self.search.session_cache
        if (
            has_time_left(session)
            and (forms := cache.get("translation", key)) is not None
        ):
            return forms
        try:
            value = checked_forms(
                topic,
                await call_adapter(
                    call, {"topic": topic}, TRANSLATION_DEADLINE_S
                ),
            )
        except (BackendFailure, TimeoutError, TranslationReplyError) as error:
            LOGGER.warning(
                "conversation_translation_failed request_id=%s kind=%s",
                request_id,
                type(error).__name__,
            )
            return ()
        cache.put("translation", session, {key: value})
        return value

    async def catalog_values(self):
        try:
            bundle = await asyncio.to_thread(sealed_bundle, self.settings)
        except (BundleError, OSError):
            raise BackendFailure("condition catalog unavailable") from None
        return bundle.condition_values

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
        if isinstance(request, ConditionEditRequest):
            turn = TurnContext[ConditionEditRequest](
                *services, request, *options, arrived=now, started=now
            )
        else:
            turn = TurnContext[TurnRequest](
                *services, request, *options, arrived=now, started=now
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
        turn: TurnContext[TurnRequest] | TurnContext[ConditionEditRequest],
        queue_busy: bool,
    ):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + turn.deadline - time.monotonic()
        try:
            async with asyncio.timeout_at(deadline):
                if queue_busy:
                    return await self._plain(turn)
                try:
                    return await self._search_turn(turn)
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

    async def _search_turn(
        self,
        turn: TurnContext[TurnRequest] | TurnContext[ConditionEditRequest],
    ):
        if _is_edit(turn):
            committed = await self._edited(turn)
        else:
            committed = await self._planned(turn)
        if isinstance(committed, TurnResponse):
            return committed
        if turn.request.state.place != committed.state.place and (
            committed.state.has_map_area
            and not self.search.facets.supports_place
        ):
            return turn.response("unavailable", UNAVAILABLE)
        turn.plan = committed.plan
        turn.latest_first = committed.latest_first
        turn.stage = "retrieval_pipeline"
        reply = await execute_search(turn, committed)
        if reply.status == "ok":
            record_commit(
                committed.plan.action,
                turn.request.state,
                reply.state,
                committed.omitted,
            )
        return reply

    async def _edited(self, turn: TurnContext[ConditionEditRequest]):
        """Commit one edit from the condition row."""
        turn.private = False
        request = turn.request
        with observe_stage("Read"):
            record_planning("Read", ["condition_row"])
        with observe_stage("Check"):
            await self._check_catalog_values(request.edit)
        if isinstance(request.edit, RestoreCondition):
            state = request.edit.state
            return CommittedTurn(request.plan(), state)
        if isinstance(request.edit, RepeatCondition):
            turn.shown_ids = request.previous_dataset_ids
            # The ID that the visitor typed can be all that finds a card.
            turn.exact_ids = await catalog_answers.looked_up(
                self.settings, request.previous_message, turn.shown_ids
            )
        previous = request.state
        state = request.plan().apply(previous)
        if state.place != previous.place:
            topic = without_area(previous.topic, previous.place)
            state = state.updated({"topic": topic or previous.topic})
        return CommittedTurn(executed_plan(previous, state, "refine"), state)

    async def _check_catalog_values(self, edit: ConditionEdit):
        if isinstance(edit, SetCondition) and isinstance(
            edit.value, SetCatalogCondition
        ):
            field, _ = edit.value.group.rsplit("_", 1)
            known = (await self.catalog_values())[field]
            if not known.issuperset(edit.value.values):
                raise InvalidCatalogConditionError(
                    "unknown catalog condition value"
                )

    async def _planned(
        self, turn: TurnContext[TurnRequest]
    ) -> CommittedTurn | TurnResponse:
        """Read, plan and commit one message."""
        request = turn.request
        state = request.state
        if request.map_area:
            state = state.with_place(request.map_area, source="map")
        with observe_stage("Read"):
            mentions = self._read(turn, state)
        edits_only = only_conditions(request.query, mentions)
        refusal = await self._judge(turn, edits_only)
        if reply := await agents.answer(turn, self.extensions, edits_only):
            return reply
        if not turn.kinds:
            return _rejected(turn, refusal)
        if (
            state.topic
            and cues.requests_file_rows(request.query)
            and (not request.previous_dataset_ids)
        ):
            return turn.response(
                "rejected",
                "",
                reason="file_contents_unavailable",
                followup_notice=MESSAGES["file_contents_unavailable"],
            )
        records = await asyncio.to_thread(
            catalog_answers.shown_records, self.settings, request
        )
        try:
            reply = await self._reply(
                turn, state, mentions, records, edits_only
            )
        except PlanUnavailableError:
            if refusal:
                return _rejected(turn, refusal)
            raise
        if reply.kind == "unsafe":
            return _rejected(turn, reply.kind)
        # Asking what the files say isn't a change of the search.
        about_files = (
            reply.kind == "refine"
            and records
            and not mentions
            and cues.asks_file_contents(request.query)
        )
        if reply.kind == "record_question" or about_files:
            if number := await self._earlier_list(turn):
                return earlier_search_notice(turn, request, number)
            # The planner may take another card than the one in 第二筆.
            rank = cues.stated_rank(request.query) or reply.record
            return await answer_record_question(turn, request, records, rank)
        return self._commit(turn, state, mentions, reply)

    async def _judge(self, turn: TurnContext[TurnRequest], edits_only: bool):
        """Return the refusal of a message and limit what may follow it."""
        alone = checked_by_answer_model()
        ask = self._ask_answer_model if alone else self._ask_both
        opinion, verdict = await ask(turn)
        if verdict is None:
            turn.kinds = ()
            return opinion
        turn.exact_ids = verdict.exact_ids
        turn.verdicts["scope_verdict"] = refusal = verdict.decision
        if refusal == "search":
            return None
        # A short follow-up such as 2016 年呢 can look out of scope.
        if edits_only and refusal == "out_of_scope":
            return refusal
        turn.kinds = ()
        if opinion is None:
            opinion = await self._second_opinion(turn)
        if opinion == "distress":
            return opinion
        if verdict.final:
            return refusal
        if opinion == "data":
            turn.kinds = OVERRULED_KINDS
        elif not opinion:
            stage_status("Check", "failed")
        # The user can search anyway for what is only off topic.
        return "unsafe" if opinion == "forbidden" else refusal

    async def _ask_both(self, turn: TurnContext[TurnRequest]):
        """Ask both models at once. Distress needs no verdict on the scope."""
        request = turn.request
        if request.scope_override:
            # The judgment of the refused message goes on for "search anyway".
            turn.private = not request.judged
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
            # It has already refused these words, and the user goes on anyway.
            turn.private = not request.judged
            return None, scope.Verdict(decision="search")
        with observe_stage("Check"):
            opinion = await self._second_opinion(turn, scope.SCOPE_TIMEOUT_S)
            if not opinion:
                raise BackendFailure("nobody has checked the message")
        if opinion == "distress":
            return opinion, None
        ids = await catalog_answers.named(self.settings, request.query)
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
        timeout: float = second_opinion.SECOND_OPINION_TIMEOUT_S,
    ) -> str:
        """Ask the planner model about a message; no answer gives ""."""
        request = turn.request
        turn.verdicts["second_opinion"] = "failed"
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
        turn.verdicts["second_opinion"] = opinion
        # A second answer cannot allow what the first one did not.
        kept = request.scope_override and turn.private
        turn.private = kept or opinion == "distress"
        return opinion

    async def _reply(
        self,
        turn: TurnContext[TurnRequest],
        state: SearchState,
        mentions: tuple[Mention, ...],
        records: list[ShownRecord],
        edits_only: bool,
    ) -> Reply:
        """Ask the planner. An edit that is only conditions can do without."""
        try:
            reply = await self._propose(turn, state, mentions, records)
            record_planning("Propose", _ACTIONS[reply.kind])
        except PlanUnavailableError as error:
            if not (edits_only and state.has_search):
                raise
            LOGGER.warning(
                "conversation_unplanned request_id=%s cause=%s",
                turn.request_id,
                error,
            )
            known = mentions[:MAX_MENTIONS]
            roles = plain_roles(turn.request.query, known, state)
            return Reply("refine", roles=roles)
        return _as_edit(reply, state, edits_only)

    def _read(self, turn: TurnContext[TurnRequest], state: SearchState):
        request = turn.request
        mentions = read_mentions(
            request.query, turn.clock, committed_year(state.time)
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
        return tuple(map(self._applicable, mentions))

    def _applicable(self, mention: Mention):
        """Keep only the words if the catalog has no data for the condition."""
        if mention.cue in {"any", "keep"}:
            return mention
        if mention.field == "place" and not self.search.facets.supports_place:
            return _without_area(mention)
        if mention.field in self.search.facets.empty_choices:
            return replace(mention, field="other", values=())
        return mention

    async def _propose(
        self,
        turn: TurnContext[TurnRequest],
        state: SearchState,
        mentions: tuple[Mention, ...],
        records: list[ShownRecord],
    ) -> Reply:
        """Ask the planner, and once more if the first reply is in doubt."""
        titles = {record.rank: record.title for record in records}
        begun = time.monotonic()
        ask = partial(self._try, turn, state, mentions, titles)
        first = _Try(titles)
        with planner_attempt(None):
            reply, doubt = await ask(first)
        if reply and not doubt:
            return reply
        spare = _spare(reply, doubt, first)
        spent = time.monotonic() - begun
        if _left(turn) >= max(MIN_RETRY_S, spent):
            second = _second_try(doubt, titles, state)
            try:
                with planner_attempt(doubt):
                    reply, doubt = await ask(second)
            except PlanUnavailableError:
                if not spare:
                    raise
                return spare
            if reply and not doubt:
                return reply
            spare = spare or _spare(reply, doubt, second)
        if spare:
            return spare
        raise PlanUnavailableError(doubt)

    async def _try(
        self,
        turn: TurnContext[TurnRequest],
        state: SearchState,
        mentions: tuple[Mention, ...],
        titles: dict[int, str],
        asked: _Try,
    ):
        """Return a reply and why it is in doubt, if it is."""
        query, open_question = turn.request.query, None
        if titles:
            open_question = turn.request.record_question
        question = planner_request(
            query,
            state,
            mentions,
            asked.shown,
            open_question=open_question,
            allowed=turn.kinds,
        )
        output = await self._ask(
            turn,
            question.model_copy(update={"second_try": asked.note}),
            min(PLAN_TIMEOUT_S, max(MIN_RETRY_S, _left(turn))),
        )
        try:
            reply = read_reply(
                output["reply"],
                query,
                state,
                mentions,
                titles,
                Reading(turn.kinds, asked.own_topic, question.open_question),
            )
        except (ValueError, TypeError, KeyError):
            return None, PlannerRetry.UNREADABLE
        return reply, _doubt(reply, asked, query, state, mentions)

    async def _earlier_list(self, turn: TurnContext[TurnRequest]):
        """Return which earlier list a question about a dataset means, or 0.

        After "Which dataset do you mean?", it is the list on the page. So it
        is if the model gives no usable answer, or if the time is needed for
        the answer about the dataset.
        """
        request, spare = turn.request, _left(turn) - ANSWER_TIMEOUT_S
        topics = request.earlier_topics
        if not topics or request.record_question or spare < MIN_RETRY_S:
            return 0
        given = request.query, request.state.topic, topics
        try:
            output = await self._ask(
                turn, list_request(*given), min(LIST_TIMEOUT_S, spare)
            )
            return read_list(output["reply"], *given)
        except (PlanUnavailableError, ValueError, TypeError, KeyError):
            return 0

    async def _ask(
        self, turn: TurnContext, question: PlannerRequest, timeout: float
    ):
        try:
            with observe_stage("Propose"):
                return await turn.call(
                    "conversation_plan", question.model_dump(), timeout
                )
        except (BackendFailure, Busy, TimeoutError) as error:
            stage_status("Propose", "failed")
            raise PlanUnavailableError(type(error).__name__) from error

    def _commit(
        self,
        turn: TurnContext,
        state: SearchState,
        mentions: tuple[Mention, ...],
        reply: Reply,
    ):
        """Apply the planner's roles once; nothing else edits the search."""
        turn.stage = "state_application"
        request, previous = turn.request, turn.request.state
        with observe_stage("Commit"):
            labels = self.search.facets.metadata or {}
            mentions = narrowed(mentions, reply.roles, labels)
            applied = apply_roles(
                state, mentions, reply.roles, reply.topic, reply.kind
            )
            if applied.needs_topic or reply.kind not in SEARCH_KINDS:
                return _missing_topic(turn, applied)
            plan = executed_plan(previous, applied.state, reply.kind)
            omitted = [
                mention.field
                if mention.field not in {"all", "other"}
                else "unsupported"
                for mention in applied.named
            ]
            record_planning(
                "Check",
                {"action": plan.action, "fields": _edited_fields(plan)},
            )

        async def translate(topic: str):
            return await self.topic_forms(
                topic, turn.call, turn.request_id, turn.session
            )

        return CommittedTurn(
            plan,
            applied.state,
            turn_notices(request.query, previous, mentions, applied),
            omitted,
            latest_first="order" in applied.placed.values(),
            translate=translate,
        )


def _without_area(mention: Mention):
    """Leave only the name of a place, and whether the user rejects it."""
    cue = "" if mention.cue in {"only", "nearby"} else mention.cue
    return replace(mention, values=(), cue=cue if mention.values else "nearby")


def _rejected(turn: TurnContext, decision: str | None):
    reason = decision if decision in {"unsafe", "distress"} else "off_topic"
    record_planning("Check", {"action": Action.REJECT, "fields": []})
    return turn.response("rejected", MESSAGES[reason], reason=reason)


def _missing_topic(turn: TurnContext, applied: Applied):
    """Ask for a subject and name the conditions that wait for one."""
    record_planning("Check", {"action": Action.CLARIFY, "fields": []})
    return turn.response(
        "clarification_required",
        MESSAGES["missing_topic"],
        reason="missing_topic",
        notices=pack_notices(applied.notices),
    )


def _as_edit(reply: Reply, state: SearchState, edits_only: bool):
    """Read a search without a subject as an edit of the one in force."""
    if reply.kind not in SEARCH_KINDS or _names_topic(reply):
        return reply
    topic = None if edits_only else reply.topic
    changes = edits_only or {*reply.roles.values()} - {"unsure"}
    refines = topic is None and state.has_search and changes
    return replace(
        reply, kind="refine" if refines else reply.kind, topic=topic
    )


def _names_topic(reply: Reply):
    """Whether a condition is the subject, as in a search for "1984"."""
    return reply.topic is not None and "topic" in reply.roles.values()


def _edited_fields(plan: TurnPlan):
    return [
        field
        for field, edited in (
            ("time", plan.time_op != "keep"),
            ("formats", plan.formats != "keep"),
            ("extensions", plan.extensions != "keep"),
            ("place", plan.place),
            *((field, getattr(plan, field)) for field in CATALOG_FIELDS),
        )
        if edited
    ]
