"""Decide what the visitor wants."""

import asyncio
import logging
import re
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
from depositarai.api.shared.model_calls import planner_attempt
from depositarai.api.shared.stages import Action, record_planning, stage_status
from depositarai.catalog.choices import CHOICES
from depositarai.catalog.policy import catalog_label
from depositarai.http_server.request_audit import log_diagnostic

from . import catalog_answers, cues
from .context import TurnContext
from .execute.periods import count_catalog
from .execute.search import topic_forms
from .execute.shown_record import (
    ANSWER_TIMEOUT_S,
    answer_record_question,
    earlier_search_notice,
)
from .flow import MessagePiece
from .message import Judged, MessageReading, rejected
from .translation import needs_translation
from .turn.apply import apply_roles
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
    says_more,
)
from .turn.roles import (
    COUNT_KINDS,
    KINDS,
    SEARCH_KINDS,
    plain_roles,
)
from .wire.public_replies import MESSAGES
from .wire.turn_replies import TurnResponse
from .wire.types import SearchState, ShownRecord, TurnRequest

LOGGER = logging.getLogger(__name__)
# One planner generation; well under the turn deadline.
PLAN_TIMEOUT_S = 60
LIST_TIMEOUT_S = 15
MIN_RETRY_S = 5
# Kept back for a plain search.
PLAIN_RESERVE_S = 10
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


class NoPlan(NamedTuple):
    """Why planning failed, or None when the queue was full."""

    cause: str | None


class PlannerDecision(NamedTuple):
    """The allowed searches and the planner's topic and condition roles."""

    judged: Judged
    plan: Reply


class Question(NamedTuple):
    records: list[ShownRecord]
    rank: int | None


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
    possible_models = ("answer",)

    async def run(self, turn: TurnContext[TurnRequest], value: Judged):
        if not value.allowed_kinds:
            return "refused", rejected(turn, "off_topic")
        request, state = turn.request, value.read.state
        # Once the subject check accepts a dataset ID, its identity is
        # settled by the catalog. No planner needs to interpret its digits.
        if (
            "new_search" in value.allowed_kinds
            and not value.refusal_if_no_plan
            and (ids := value.read.reference_ids)
        ):
            topic = ids[0] if len(ids) == 1 else request.query
            return "planned", PlannerDecision(
                value._replace(exact_ids=ids),
                Reply(kind="new_search", topic=topic),
            )
        if (
            state.topic
            and cues.requests_file_rows(request.query)
            and (not request.previous_dataset_ids)
        ):
            return "refused", turn.response(
                "rejected",
                "",
                reason="file_contents_unavailable",
                followup_notice=MESSAGES["file_contents_unavailable"],
            )
        if value.allowed_kinds == KINDS and "count" in self.connected:
            value = value._replace(
                allowed_kinds=catalog_kinds(
                    state, request.previous_dataset_ids
                )
            )
        records = await asyncio.to_thread(
            catalog_answers.shown_records, turn.settings, request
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
            reply = await self._reply(turn, value, records)
        except PlanUnavailableError as error:
            if value.refusal_if_no_plan:
                return "refused", rejected(turn, value.refusal_if_no_plan)
            return "no_plan", NoPlan(str(error))
        if reply.kind == "unsafe":
            return "refused", rejected(turn, reply.kind)
        # Asking what the files say isn't a change of the search.
        about_files = (
            reply.kind == "refine"
            and records
            and not value.read.condition_mentions
            and cues.asks_file_contents(request.query)
        )
        if reply.kind == "record_question" or about_files:
            rank = cues.stated_rank(request.query) or reply.record
            return "about_a_dataset", Question(records, rank)
        outcome = "count" if reply.kind in COUNT_KINDS else "planned"
        return outcome, PlannerDecision(value, reply)

    async def _reply(
        self,
        turn: TurnContext[TurnRequest],
        judged: Judged,
        records: list[ShownRecord],
    ) -> Reply:
        """Ask the planner. An edit that is only conditions can do without."""
        read = judged.read
        try:
            reply = await self._propose(turn, judged, records)
            record_planning("Propose", _ACTIONS[reply.kind])
        except PlanUnavailableError as error:
            if not (read.edits_only and read.state.has_search):
                raise
            log_diagnostic(
                LOGGER,
                "conversation_unplanned",
                turn.request_id,
                cause=str(error),
            )
            known = read.condition_mentions[:MAX_MENTIONS]
            roles = plain_roles(turn.request.query, known, read.state)
            return Reply("refine", roles=roles)
        return _as_edit(reply, read.state, read.edits_only)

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
        ask = partial(self._try, turn, judged, titles)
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
        judged: Judged,
        titles: dict[int, str],
        asked: _Try,
    ):
        """Return a reply and why it is in doubt, if it is."""
        state, mentions = judged.read.state, judged.read.condition_mentions
        query = turn.request.query
        question = planner_request(
            query,
            state,
            mentions,
            asked.shown,
            open_question=turn.request.record_question if titles else None,
            allowed=judged.allowed_kinds,
        )
        output = await _ask(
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
                Reading(
                    judged.allowed_kinds,
                    asked.own_topic,
                    question.open_question,
                ),
            )
        except (ValueError, TypeError, KeyError):
            return None, PlannerRetry.UNREADABLE
        return reply, _doubt(reply, asked, query, state, mentions)


_REFUSAL = (
    "請你另開新搜尋，寫出要統計的資料集主題或條件。",
    "Start a new search and specify the dataset topic or filters to count.",
)


def _count_topic(topic: str, kind: str):
    """Count by the subject, leaving the grouping field out of the text."""
    if kind == "top_publisher":
        label = next(
            choice.label for choice in CHOICES if choice.name == "publisher"
        )
        if cues.literal_text(topic) in map(cues.literal_text, label):
            return ""
    subject = re.sub(r"(?:資料集?|\s+data(?:sets?)?)$", "", topic, flags=re.I)
    return subject.rstrip() or topic


def catalog_kinds(state: SearchState, previous: Sequence[object]):
    """Offer counts when the catalog step can answer them."""
    return (
        (*KINDS, *COUNT_KINDS)
        if independent_search(state, previous)
        else KINDS
    )


def independent_search(state: SearchState, previous: Sequence[object]):
    """A catalog question can only start a search of its own."""
    return state == SearchState() and not previous


def _scope(request: TurnRequest, read: MessageReading, reply: Reply):
    """Require an independent question with every filter accounted for."""
    if reply.record or not independent_search(
        read.state, request.previous_dataset_ids
    ):
        return None
    topic = reply.topic or ""
    if topic and (
        not catalog_label(topic)
        or cues.literal_text(topic) not in cues.literal_text(request.query)
    ):
        return None
    topic = _count_topic(topic, reply.kind)
    mentions = read.condition_mentions
    if not mentions:
        return SearchState(topic=topic)
    applied = apply_roles(
        read.state, mentions, reply.roles, topic, "new_search"
    )
    if applied.needs_topic or "notice" in applied.placed.values():
        return None
    if (
        set(reply.roles.values()) <= {"include", "only"}
        and len({m.field for m in mentions}) == len(mentions)
        and applied.state.topic == topic
        and not applied.state.unapplied_time
        and set(applied.placed.values()) == {"state"}
    ):
        return applied.state
    return replace(reply, kind="new_search", topic=topic or None)


async def _count_forms(turn: TurnContext[TurnRequest], topic: str):
    """Count only the subject and its main translation, in that order."""
    if not topic:
        return ()
    if turn.settings.literal_search:
        return (topic,)
    forms = await topic_forms(turn, topic)
    return (topic, *forms[:1])


def _topic_basis(forms: tuple[str, ...], lang: int):
    if lang:
        words = " or ".join(f"“{form}”" for form in forms)
        return f"title or description contains {words}"
    words = "或".join(f"「{form}」" for form in forms)
    return f"標題或描述包含{words}"


def _basis(
    state: SearchState,
    forms: tuple[str, ...],
    mentions: tuple[Mention, ...],
    lang: int,
):
    """Name the topic and the filters of a count in one line."""
    parts = []
    if forms:
        parts.append(_topic_basis(forms, lang))
    for item in mentions:
        if item.field == "formats" and state.formats:
            label = ("格式", "format")[lang]
            parts.append(f"{label} {' / '.join(state.formats.include)}")
        elif item.field == "time" and state.time:
            label = ("時間", "period")[lang]
            start, end = state.time.start or "…", state.time.end or "…"
            parts.append(
                f"{label} {start}" + (f"–{end}" if end != start else "")
            )
        else:
            parts.append(item.text)
    return ("，", ", ")[lang].join(parts)


class CountCatalog(MessagePiece[PlannerDecision, TurnRequest]):
    """Say how many datasets match."""

    Input = PlannerDecision
    possible_models = ("answer",)
    Output: ClassVar[dict[str, type]] = {
        "answered": TurnResponse,
        "search": PlannerDecision,
    }

    async def run(
        self, turn: TurnContext[TurnRequest], value: PlannerDecision
    ):
        if value.plan.kind not in COUNT_KINDS:
            return "search", value
        read, reply = value.judged.read, value.plan
        lang = int(
            turn.locale == "en"
            if turn.locale
            else needs_translation(turn.request.query)
        )
        scope = _scope(turn.request, read, reply)
        if isinstance(scope, Reply):
            return "search", value._replace(plan=scope)
        if scope is None:
            record_planning("Check", {"action": Action.CLARIFY, "fields": []})
            return "answered", turn.response(
                "clarification_required",
                _REFUSAL[lang],
                reason="catalog_count",
            )
        fields = [item.field for item in read.condition_mentions]
        record_planning("Check", {"action": Action.COUNT, "fields": fields})
        forms = await _count_forms(turn, scope.topic)
        answer = await asyncio.to_thread(
            count_catalog,
            turn.settings,
            scope,
            forms,
            reply.kind,
            lang,
            _basis(scope, forms, read.condition_mentions, lang),
        )
        return "answered", turn.response(
            "ok",
            answer,
            reason="catalog_count",
        )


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
        request, spare = turn.request, _left(turn) - ANSWER_TIMEOUT_S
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
