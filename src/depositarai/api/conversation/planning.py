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

from depositarai.api.retrieval.schemas import (
    CatalogCondition,
    ExtensionCondition,
    FormatCondition,
)
from depositarai.api.shared.admission import Busy
from depositarai.api.shared.backend import (
    BackendFailure,
    observe_stage,
)
from depositarai.api.shared.dates import Interval
from depositarai.api.shared.model_calls import planner_attempt
from depositarai.api.shared.stages import Action, record_planning, stage_status
from depositarai.catalog.choices import CHOICES, Choice
from depositarai.catalog.policy import catalog_label
from depositarai.catalog.search_terms import count_subject, phrase_core
from depositarai.conditions.query import is_area_preference
from depositarai.http_server.request_audit import log_diagnostic

from . import catalog_answers, cues
from .context import TurnContext
from .execute.periods import CountTopic, count_catalog
from .execute.ranking_text import area_names
from .execute.search import topic_forms
from .execute.shown_record import (
    ANSWER_TIMEOUT_S,
    answer_record_question,
    earlier_search_notice,
)
from .flow import MessagePiece
from .message import Judged, MessageReading, rejected
from .notices import area_label
from .translation import needs_translation
from .turn.apply import apply_roles
from .turn.ask import (
    PlannerRequest,
    Reading,
    Reply,
    list_request,
    planner_request,
    planner_slots,
    read_list,
    read_reply,
)
from .turn.mentions import (
    MAX_MENTIONS,
    Mention,
    says_more,
    words_beside,
)
from .turn.roles import (
    COUNT_KINDS,
    KINDS,
    SEARCH_KINDS,
    plain_roles,
)
from .turn.wording import refusal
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
    POSSIBLE_SEARCH = "place and period without a subject"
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
    if doubt == PlannerRetry.POSSIBLE_SEARCH:
        return _Try(titles)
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
    if reply.reread:
        return PlannerRetry.POSSIBLE_SEARCH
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
    harmless = doubt in {
        PlannerRetry.NO_CHANGE,
        PlannerRetry.POSSIBLE_SEARCH,
    } or not any(asked.shown.values())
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
            return "planned", PlannerDecision(
                value._replace(exact_ids=ids),
                Reply(kind="new_search", topic=request.query),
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
            if reply and (not doubt or doubt == PlannerRetry.POSSIBLE_SEARCH):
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
    "我無法依「{}」計算有幾筆資料集。請開始新的搜尋，重新說明主題和條件。",
    "I can’t count datasets by “{}”. Please start a new search and give "
    "the topic and the filters again.",
)


def _count_topic(topic: str, kind: str):
    """Count by the subject, leaving the grouping field out of the text."""
    if kind == "top_publisher":
        label = next(
            choice.label for choice in CHOICES if choice.name == "publisher"
        )
        if cues.literal_text(topic) in map(cues.literal_text, label):
            return ""
    return count_subject(topic)


def catalog_kinds(state: SearchState, previous: Sequence[object]):
    """Offer counts when the catalog step can answer them."""
    if state.has_search:
        return (*KINDS, "count")
    return (
        (*KINDS, *COUNT_KINDS)
        if state == SearchState() and not previous
        else KINDS
    )


def _independent_count(
    request: TurnRequest, read: MessageReading, reply: Reply
):
    """A complete question can set its own scope without changing the page."""
    if not read.state.has_search:
        return False
    query = cues.literal_text(request.query)
    if re.search(r"\bwhole catalog\b|整個資料集目錄", query):
        return True
    fields = {
        item.field
        for key, item in planner_slots(
            read.condition_mentions, read.state
        ).items()
        if item.values and reply.roles.get(key) in {"include", "from", "until"}
    }
    return bool(reply.topic and {"place", "time"} <= fields)


def _refuses_topic(query: str, read: MessageReading, topic: str):
    """Check the subject outside numbered conditions, even when copied back."""
    if not topic:
        return False
    subject = cues.literal_text(phrase_core(topic))
    for part in words_beside(query, read.condition_mentions):
        text = cues.literal_text(part)
        for match in re.finditer(re.escape(subject), text):
            if (
                refusal(text[: match.start()], text[match.end() :])
                == "exclude"
            ):
                return True
    return False


def count_scope(request: TurnRequest, read: MessageReading, reply: Reply):
    """Build the count topic and filters, or refuse an unsafe scope."""
    current = read.state
    if (
        reply.record
        or request.record_question
        or cues.stated_rank(request.query)
    ):
        return None
    if not current.has_search and request.previous_dataset_ids:
        return None
    topic = _scope_topic(request, read, reply)
    if topic is None:
        return None
    if _refuses_topic(request.query, read, topic):
        return None
    return _count_filters(read, reply, _count_topic(topic, reply.kind))


def _scope_topic(request: TurnRequest, read: MessageReading, reply: Reply):
    current = read.state
    topic = reply.topic or ""
    if not current.has_search or _independent_count(request, read, reply):
        if topic and (
            not catalog_label(topic)
            or cues.literal_text(topic) not in cues.literal_text(request.query)
        ):
            return None
        return topic
    if current.unapplied_time or current.place_choices:
        return None
    if topic and cues.literal_text(phrase_core(topic)) != cues.literal_text(
        phrase_core(current.topic)
    ):
        return None
    return current.topic


def _count_problem(request: TurnRequest, read: MessageReading, reply: Reply):
    """Name the unresolved condition in the visitor's own words."""
    topic = reply.topic or read.state.topic
    if _refuses_topic(request.query, read, topic):
        return topic
    if read.state.unapplied_time:
        return read.state.unapplied_time.text
    if read.state.place_choices:
        return "、".join(read.state.place_choices)
    for key, item in planner_slots(
        read.condition_mentions, read.state
    ).items():
        if (
            reply.roles.get(key) in {None, "unsure", "remove"}
            or not item.values
        ):
            return item.text
    if read.condition_mentions:
        return " / ".join(item.text for item in read.condition_mentions)
    return topic or request.query


def _count_filters(read: MessageReading, reply: Reply, topic: str):
    # A count adds a test, even when an edit would replace an old filter
    # or join two formats with OR. Keep both tests for the catalog scan.
    if len(read.condition_mentions) > MAX_MENTIONS:
        return None
    mentions = planner_slots(read.condition_mentions, read.state)
    if mentions.keys() != reply.roles.keys():
        return None
    if not mentions:
        return SearchState(topic=topic)
    if {"remove", "unsure"}.intersection(reply.roles.values()):
        return None
    roles = {
        str(n): "include"
        if reply.roles[key] in {"also", "only"}
        else reply.roles[key]
        for n, key in enumerate(mentions, 1)
    }
    core = phrase_core(topic)
    applied = apply_roles(
        SearchState(),
        tuple(mentions.values()),
        roles,
        core,
        "new_search",
    )
    if applied.needs_topic or applied.state.unapplied_time:
        return None
    if set(applied.placed.values()) - {"state", "topic"}:
        return None
    if applied.state.topic != core:
        return None
    return applied.state.updated({"topic": topic})


async def _count_forms(turn: TurnContext[TurnRequest], topic: str):
    """Keep the visitor’s spelling and the main translation for display."""
    if not topic:
        return ()
    core = phrase_core(topic)
    translated = (
        () if turn.settings.literal_search else await topic_forms(turn, core)
    )
    forms = (core, *translated[:1])
    return tuple(dict.fromkeys((topic, *forms)))


def _topic_basis(forms: tuple[str, ...], lang: int):
    if lang:
        words = " or ".join(f"“{form}”" for form in forms)
        return f"title or description contains {words}"
    words = "或".join(f"「{form}」" for form in forms)
    return f"標題或描述包含{words}"


def _group_basis(
    group: CatalogCondition | FormatCondition | ExtensionCondition,
    label: str,
    lang: int,
    choice: Choice | None = None,
):
    def display(value: str):
        if choice and value in choice.value_labels:
            return choice.value_labels[value][lang]
        return value

    joiner = (" 和 ", " and ")[lang] if group.mode == "all" else " / "
    included = joiner.join(map(display, group.include))
    without = label + ("不含 ", " not ")[lang]
    excluded = [without + display(value) for value in group.exclude]
    return [*([f"{label} {included}"] if included else []), *excluded]


def _period_basis(period: Interval, lang: int):
    start, end = period.start, period.end
    if start and end:
        value = start if start == end else f"{start}–{end}"
        return (f"時間 {value}", f"period {value}")[lang]
    if start:
        return (f"時間從 {start} 起", f"period from {start}")[lang]
    return (f"時間到 {end} 為止", f"period until {end}")[lang]


def _filters_basis(state: SearchState, lang: int):
    if state.time:
        yield _period_basis(state.time, lang)
    if state.place:
        area = state.place.replace("prefer:", "county:")
        name = area_label(area)
        if lang and area.startswith("county:"):
            _, english = area_names(area.partition(":")[2])
            name = english or name
        yield name
    if state.formats:
        yield from _group_basis(state.formats, ("格式", "format")[lang], lang)
    if state.extensions:
        yield from _group_basis(
            state.extensions, ("副檔名", "file suffix")[lang], lang
        )
    for choice in CHOICES:
        if group := getattr(state, choice.name):
            yield from _group_basis(group, choice.label[lang], lang, choice)


def _basis(
    states: tuple[SearchState, ...],
    subject: CountTopic,
    lang: int,
):
    """Name the topic and every condition used in the catalog scan."""
    parts = [_topic_basis(subject.forms, lang)] if subject.forms else []
    if subject.reference_ids:
        topic = states[-1].topic
        parts = [
            f"資料集識別碼「{topic}」"
            if not lang
            else f"dataset reference “{topic}”"
        ]
    for state in states:
        parts.extend(_filters_basis(state, lang))
    return ("，", ", ")[lang].join(dict.fromkeys(parts))


class CountCatalog(MessagePiece[PlannerDecision, TurnRequest]):
    """Say how many datasets match."""

    Input = PlannerDecision
    possible_models = ("answer",)
    # Older site flows still connect this former fallback.
    optional = ("search",)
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
        scope = count_scope(turn.request, read, reply)
        if scope is None:
            record_planning("Check", {"action": Action.CLARIFY, "fields": []})
            return "answered", turn.response(
                "clarification_required",
                _REFUSAL[lang].format(
                    _count_problem(turn.request, read, reply)
                ),
                reason="catalog_count",
            )
        fields = [item.field for item in read.condition_mentions]
        record_planning("Check", {"action": Action.COUNT, "fields": fields})
        reference_ids = await catalog_answers.reference(
            turn.settings, scope.topic
        )
        forms = () if reference_ids else await _count_forms(turn, scope.topic)
        subject = CountTopic(forms, reference_ids)
        within = None
        if read.state != SearchState() and not _independent_count(
            turn.request, read, reply
        ):
            within = read.state
            if is_area_preference(within.place):
                within = within.with_place(None)
        states = (within, scope) if within else (scope,)
        answer = await asyncio.to_thread(
            count_catalog,
            turn.settings,
            scope,
            subject,
            reply.kind,
            lang,
            _basis(states, subject, lang),
            within=within,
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
