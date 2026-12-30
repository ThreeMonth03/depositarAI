"""Decide what the visitor wants."""

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from functools import partial
from typing import ClassVar, NamedTuple

from depositarai.api.shared.admission import Busy
from depositarai.api.shared.backend import (
    BackendFailure,
    observe_stage,
)
from depositarai.api.shared.backend_contract import before_deadline
from depositarai.api.shared.model_calls import planner_attempt
from depositarai.api.shared.stages import Action, record_planning, stage_status

from . import catalog_records, cues
from .catalog_counts import CountCatalog as CountCatalog
from .catalog_counts import (
    NoPlan,
    PlannerDecision,
    can_search,
    catalog_kinds,
    misread_count,
    searched_if_uncountable,
)
from .catalog_counts import count_scope as count_scope
from .context import PLAIN_RESERVE_S, TurnContext
from .execute.shown_record import (
    ANSWER_TIMEOUT_S,
    answer_record_question,
    earlier_search_notice,
)
from .flow import MessagePiece
from .message import Judged, MessageReading, ReadMessage, rejected
from .turn.ask import Before, PlannerRequest, list_request, planner_request
from .turn.mention_parts import MAX_MENTIONS, Mention
from .turn.reply import (
    Reading,
    Reply,
    fitted_roles,
    read_list,
    read_reply,
    with_last_subject,
)
from .turn.roles import (
    COUNT_KINDS,
    KINDS,
    SEARCH_KINDS,
    narrowed,
    plain_roles,
)
from .turn.topic_text import may_name_subject, says_more
from .wire.public_replies import MESSAGES
from .wire.turn_replies import TurnResponse
from .wire.types import (
    SearchState,
    ShownRecord,
    TurnRequest,
)

# One planner generation; well under the turn deadline.
PLAN_TIMEOUT_S = 60
LIST_TIMEOUT_S = 15
MIN_RETRY_S = 5
_ACTIONS = {
    **dict.fromkeys(COUNT_KINDS, Action.COUNT),
    "clarify": Action.CLARIFY,
    "new_search": Action.NEW_SEARCH,
    "refine": Action.CONTINUE,
    "record_question": Action.ASK_SHOWN_RECORD,
    "unsafe": Action.REJECT,
}


class PlanUnavailableError(Exception):
    """The planner gave no usable reply, so the turn searches plainly."""


class PlannerRetry(StrEnum):
    POSSIBLE_SEARCH = "place and period without a subject"
    NO_TOPIC = "filters without a topic"
    UNREADABLE = "unreadable reply"
    NO_CHANGE = "refinement without a change"
    FOREIGN_TOPIC = "topic from elsewhere"
    REFUSED_WITH_TITLES = "refused beside titles"
    UNUSABLE_COUNT = "unusable count"
    ASKED_BACK = "asked for a subject"
    REFUSED_ALONE = "refused by the plan alone"


@dataclass(frozen=True)
class _Attempt:
    """How to ask the planner, and what was wrong with its first reply."""

    shown: dict[int, str]
    own_topic: bool = False
    note: str | None = None
    search_only: bool = False
    retry_counts: bool = False


def _retry_options(doubt: str, titles: dict[int, str], state: SearchState):
    if doubt in {PlannerRetry.POSSIBLE_SEARCH, PlannerRetry.ASKED_BACK}:
        return _Attempt(titles, note="possible_search")
    if doubt == PlannerRetry.REFUSED_ALONE:
        return _Attempt(titles, note="refused")
    if doubt == PlannerRetry.NO_TOPIC:
        return _Attempt(titles, note="no_topic")
    if doubt == PlannerRetry.NO_CHANGE:
        return _Attempt(titles, note="unchanged")
    if doubt == PlannerRetry.UNUSABLE_COUNT:
        return _Attempt(titles, note="unusable", search_only=True)
    if doubt == PlannerRetry.UNREADABLE:
        return _Attempt(titles, note="unusable")
    # A title may have steered the whole reply, so the second question only
    # numbers the datasets. Its topic often lacks the old subject or the new
    # words, so the message is the topic.
    return _Attempt(dict.fromkeys(titles, ""), state.has_search, "unusable")


def _doubt(
    reply: Reply,
    asked: _Attempt,
    query: str,
    state: SearchState,
    mentions: tuple[Mention, ...],
):
    """Return why a reply isn't used at once, or nothing."""
    if reply.foreign_topic:
        return PlannerRetry.FOREIGN_TOPIC
    # Without a topic, the page lists every dataset that the filters let
    # through. Only a second reply with a topic is better than that.
    lists_all = reply.kind == "new_search" and not state.has_search
    if not reply.topic and (
        asked.note == "no_topic"
        or (
            lists_all
            and mentions
            and may_name_subject(query, reply.conditions)
        )
    ):
        return PlannerRetry.NO_TOPIC
    if reply.reread:
        return PlannerRetry.POSSIBLE_SEARCH
    # Only the message can get itself refused, not a title.
    if reply.kind == "unsafe" and any(asked.shown.values()):
        return PlannerRetry.REFUSED_WITH_TITLES
    # The second question asked only for a topic. 謝謝 has none.
    if asked.note == "unchanged" and reply.kind not in SEARCH_KINDS:
        return PlannerRetry.NO_CHANGE
    changes = reply.kind != "refine" or reply.topic or reply.conditions
    changes = changes or reply.base or reply.left_out or reply.lifts
    if not changes and says_more(query, state.topic, ()):
        return PlannerRetry.NO_CHANGE
    return ""


def _against_check(
    turn: TurnContext[TurnRequest],
    reply: Reply,
    asked: _Attempt,
    mentions: Sequence[Mention],
):
    """Doubt a reply without a search if a check read a question about data.

    With another opinion or none, nobody contradicts the planner.
    """
    if turn.verdicts.get("second_opinion") != "data":
        return ""
    if reply.kind == "unsafe":
        # A second refusal is final, and so is one that the other check shares.
        final = asked.note or turn.verdicts.get("scope_verdict") == "unsafe"
        return "" if final else PlannerRetry.REFUSED_ALONE
    asks_back = reply.kind == "clarify" and not turn.request.state.has_search
    # The planner can overlook the subject of a long first message.
    if asks_back and may_name_subject(turn.request.query, mentions):
        return PlannerRetry.ASKED_BACK
    return ""


def _spare(reply: Reply | None, doubt: str, asked: _Attempt):
    """Return a reply that still counts if no better one comes.

    A title may have steered its kind and its roles as well as its topic.
    """
    harmless = doubt in {
        PlannerRetry.NO_CHANGE,
        PlannerRetry.POSSIBLE_SEARCH,
        PlannerRetry.NO_TOPIC,
    } or not any(asked.shown.values())
    return reply if harmless else None


def _seconds_left(turn: TurnContext):
    """Return the seconds for the planner before a plain search must start."""
    return turn.deadline - time.monotonic() - PLAIN_RESERVE_S


class Question(NamedTuple):
    records: list[ShownRecord]
    rank: int | None


def reference_plan(query: str, value: Judged):
    """Settle a catalog reference without interpreting its digits."""
    if (
        "new_search" in value.allowed_kinds
        and not value.refusal_if_no_plan
        and (ids := value.read.reference_ids)
    ):
        return PlannerDecision(
            value._replace(exact_ids=ids),
            Reply(kind="new_search", topic=query),
        )
    return None


class PlanSearch(MessagePiece[Judged, TurnRequest]):
    """Choose the subject of the search and the role of each filter."""

    Input = Judged
    Output: ClassVar[dict[str, type]] = {
        "planned": PlannerDecision,
        "refused": TurnResponse,
        "about_a_dataset": Question,
        "count": PlannerDecision,
        "no_plan": NoPlan,
    }
    optional = ("count",)
    usual = "planned"
    retry_counts = True
    possible_models = ("answer",)

    async def run(self, turn: TurnContext[TurnRequest], value: Judged):
        if not value.allowed_kinds:
            return "refused", rejected(turn, "off_topic")
        request, state = turn.request, value.read.state
        if exact := reference_plan(request.query, value):
            return "planned", exact
        if (
            state.topic
            and cues.requests_file_rows(request.query)
            and (not request.previous_dataset_ids)
        ):
            return "refused", turn.response(
                "rejected",
                MESSAGES["file_contents_unavailable"],
                reason="file_contents_unavailable",
            )
        if value.allowed_kinds == KINDS and "count" in self.connected:
            value = value._replace(
                allowed_kinds=catalog_kinds(
                    state, request.previous_dataset_ids
                )
            )
        records = []
        if request.previous_dataset_ids:
            records = await asyncio.to_thread(
                catalog_records.shown_records, turn.settings, request
            )
        return await self.decide(turn, value, records)

    async def decide(
        self,
        turn: TurnContext[TurnRequest],
        value: Judged,
        records: list[ShownRecord],
    ):
        """Plan with the records already on the page."""
        request = turn.request
        try:
            read, reply = await self._reply(turn, value, records)
        except PlanUnavailableError as error:
            if value.refusal_if_no_plan:
                # One check saw a question about data. So the site failed here.
                if turn.verdicts.get("second_opinion") == "data":
                    raise
                return "refused", rejected(turn, value.refusal_if_no_plan)
            return "no_plan", NoPlan(str(error))
        if reply.kind == "unsafe":
            return "refused", rejected(turn, reply.kind)
        value = value._replace(read=read)
        # Asking what the files say isn't a change of the search.
        about_files = (
            reply.kind == "refine"
            and records
            and not reply.conditions
            and cues.asks_file_contents(request.query)
        )
        rank = cues.stated_rank(request.query) if records else None
        if (
            rank
            and reply.kind in {"count", "refine"}
            and cues.file_count_format(request.query) is not None
        ):
            return "about_a_dataset", Question(records, rank)
        if reply.kind == "record_question" or about_files:
            return "about_a_dataset", Question(records, rank or reply.record)
        value, reply = _for_its_search(turn, value, reply)
        outcome = "count" if reply.kind in COUNT_KINDS else "planned"
        return outcome, PlannerDecision(value, reply)

    async def _reply(
        self,
        turn: TurnContext[TurnRequest],
        judged: Judged,
        records: list[ShownRecord],
    ) -> tuple[MessageReading, Reply]:
        """Ask the planner. An edit that is only conditions can do without."""
        read = judged.read
        try:
            reply = await self._propose(turn, judged, records)
            record_planning("Propose", _ACTIONS[reply.kind])
        except PlanUnavailableError as error:
            if not (read.edits_only and read.state.has_search):
                raise
            turn.log_failure("conversation_unplanned", cause=str(error))
            known = read.condition_mentions[:MAX_MENTIONS]
            roles = plain_roles(turn.request.query, known, read.state)
            return read, Reply("refine", roles=roles, mentions=known)
        if bundle := turn.retrieval.facets.bundle:
            titles = bundle.publishers.subjects
            reply = with_last_subject(reply, read.state, titles)
        read = read.with_mentions(turn.request.query, reply.mentions)
        return read, _as_edit(reply, read.state, read.edits_only)

    async def _propose(
        self,
        turn: TurnContext[TurnRequest],
        judged: Judged,
        records: list[ShownRecord],
    ) -> Reply:
        """Ask the planner, and once more if the first reply is in doubt."""
        state = judged.read.state
        titles = {record.rank: record.title for record in records}
        begun = time.monotonic()
        ask = partial(self._ask_and_check, turn, judged, titles)
        first = _Attempt(titles, retry_counts=self.retry_counts)
        with planner_attempt(None):
            reply, doubt = await ask(first)
        if reply and not doubt:
            return reply
        spare = _spare(reply, doubt, first)
        spent = time.monotonic() - begun
        if _seconds_left(turn) >= max(MIN_RETRY_S, spent):
            retry = _retry_options(doubt, titles, state)
            try:
                with planner_attempt(doubt):
                    reply, doubt = await ask(retry)
            except PlanUnavailableError:
                if not spare:
                    raise
                return spare
            settled = not doubt or doubt == PlannerRetry.POSSIBLE_SEARCH
            # Any reply is better than the refusal before it.
            if reply and (settled or retry.note == "refused"):
                return reply
            spare = spare or _spare(reply, doubt, retry)
        if spare:
            return spare
        raise PlanUnavailableError(doubt)

    async def _ask_and_check(
        self,
        turn: TurnContext[TurnRequest],
        judged: Judged,
        titles: dict[int, str],
        asked: _Attempt,
    ):
        """Return a reply and why it is in doubt, if it is."""
        state, mentions = judged.read.state, judged.read.condition_mentions
        request = turn.request
        query, earlier = request.query, request.earlier_searches
        # A message that is no longer refused may lack a subject.
        if asked.search_only or asked.note == "refused":
            judged = judged._replace(allowed_kinds=KINDS)
        question = planner_request(
            query,
            state,
            mentions,
            asked.shown,
            before=Before(
                request.record_question if titles else None, earlier
            ),
            allowed=judged.allowed_kinds,
        )
        with before_deadline(turn.deadline - PLAIN_RESERVE_S):
            output = await _ask(
                turn,
                question.model_copy(update={"second_try": asked.note}),
                PLAN_TIMEOUT_S,
            )
        try:
            reply = read_reply(
                output["reply"],
                query,
                state,
                mentions,
                titles,
                Reading(
                    judged.allowed_kinds,
                    asked.own_topic,
                    question.open_question,
                    earlier,
                ),
            )
        except (ValueError, TypeError, KeyError):
            return None, PlannerRetry.UNREADABLE
        read = judged.read.with_mentions(query, reply.mentions)
        judged = judged._replace(read=read)
        if asked.search_only:
            valid = can_search(judged, reply, query)
            return reply, "" if valid else PlannerRetry.UNUSABLE_COUNT
        if asked.retry_counts and misread_count(
            turn.request, judged.read, reply
        ):
            return reply, PlannerRetry.UNUSABLE_COUNT
        doubt = _doubt(reply, asked, query, state, mentions)
        return reply, doubt or _against_check(turn, reply, asked, mentions)


class AnswerAboutDataset(MessagePiece[Question, TurnRequest]):
    """Answer a question about a dataset on the page."""

    Input = Question
    Output: ClassVar[dict[str, type]] = {"answered": TurnResponse}
    possible_models = ("answer",)

    async def run(self, turn: TurnContext[TurnRequest], value: Question):
        if number := await self._earlier_list(turn):
            return "answered", earlier_search_notice(
                turn, turn.request, number
            )
        return "answered", await answer_record_question(
            turn, turn.request, value.records, value.rank
        )

    async def _earlier_list(self, turn: TurnContext[TurnRequest]):
        """Return which earlier list a question about a dataset means, or 0.

        After "Which dataset do you mean?", it is the list on the page. So it
        is if the model gives no usable answer, or if the time is needed for
        the answer about the dataset.
        """
        request, spare = turn.request, _seconds_left(turn) - ANSWER_TIMEOUT_S
        topics = request.earlier_topics
        if not topics or request.record_question or spare < MIN_RETRY_S:
            return 0
        given = request.query, request.state.topic, topics
        try:
            output = await _ask(
                turn, list_request(*given), min(LIST_TIMEOUT_S, spare)
            )
            return read_list(output["reply"], *given)
        except (PlanUnavailableError, ValueError, TypeError, KeyError):
            return 0


async def _ask(turn: TurnContext, question: PlannerRequest, timeout: float):
    try:
        with observe_stage("Propose"):
            return await turn.call(
                "conversation_plan", question.model_dump(), timeout
            )
    except (BackendFailure, Busy, TimeoutError) as error:
        stage_status("Propose", "failed")
        raise PlanUnavailableError(type(error).__name__) from error


def _for_its_search(
    turn: TurnContext[TurnRequest], value: Judged, reply: Reply
):
    """Read the message for the search that it changes, and fit the roles.

    It can be the search in force or an earlier one that comes back.
    """
    read, roles = value.read, reply.roles
    if reply.base:
        read, roles = ReadMessage.read_again(turn, read, roles, reply.base)
    roles = fitted_roles(roles, read.condition_mentions, read.state)
    mentions = narrowed(
        read.condition_mentions, roles, turn.retrieval.facets.metadata or {}
    )
    read = read._replace(condition_mentions=mentions)
    reply = searched_if_uncountable(
        turn.request, read, replace(reply, roles=roles)
    )
    return value._replace(read=read), reply


def _as_edit(reply: Reply, state: SearchState, edits_only: bool):
    """Read a search without a subject as an edit of the one in force."""
    if reply.kind not in SEARCH_KINDS or _names_topic(reply):
        return reply
    topic = None if edits_only else reply.topic
    changes = edits_only or {*reply.roles.values()} - {"unsure"}
    changes = changes or reply.lifts
    refines = topic is None and state.has_search and changes
    return replace(
        reply, kind="refine" if refines else reply.kind, topic=topic
    )


def _names_topic(reply: Reply):
    """Whether a condition is the subject, as in a search for "1984"."""
    return reply.topic is not None and "topic" in reply.roles.values()
