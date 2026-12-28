"""Decide what the visitor wants."""

import asyncio
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from functools import partial
from typing import ClassVar, Literal, NamedTuple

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
from depositarai.api.shared.backend_contract import before_deadline
from depositarai.api.shared.dates import Interval
from depositarai.api.shared.model_calls import planner_attempt
from depositarai.api.shared.stages import Action, record_planning, stage_status
from depositarai.catalog.choices import CATALOG_FIELDS, CHOICES, Choice
from depositarai.catalog.policy import catalog_label
from depositarai.catalog.search_terms import (
    _DATA_NOUN,
    TopicPart,
    count_subject,
    names_data,
    phrase_core,
    whole_quotation,
)
from depositarai.conditions.query import is_area_preference
from depositarai.eligibility import EligibilityError
from depositarai.http_server.request_audit import log_diagnostic

from . import catalog_answers, cues
from .commit import unread_exclusions
from .context import PLAIN_RESERVE_S, TurnContext
from .dates.calendar_masking import QUOTED_TITLE
from .execute.periods import CountTopic, count_catalog
from .execute.ranking_text import area_names, quoted_phrases
from .execute.search import topic_forms
from .execute.shown_record import (
    ANSWER_TIMEOUT_S,
    answer_record_question,
    earlier_search_notice,
)
from .flow import MessagePiece
from .message import Judged, MessageReading, rejected
from .notices import area_label, omitted_notice
from .places.matching import stated_places
from .translation import needs_translation
from .turn.apply import apply_roles, as_browse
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
    may_name_subject,
    own_words,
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
from .wire.types import (
    PLACE_FIELDS,
    CountSelection,
    SearchState,
    ShownRecord,
    TurnRequest,
)

LOGGER = logging.getLogger(__name__)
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


@dataclass(frozen=True)
class _Try:
    """How to ask the planner, and what was wrong with its first reply."""

    shown: dict[int, str]
    own_topic: bool = False
    note: str | None = None


def _second_try(doubt: str, titles: dict[int, str], state: SearchState):
    if doubt == PlannerRetry.POSSIBLE_SEARCH:
        return _Try(titles)
    if doubt == PlannerRetry.NO_TOPIC:
        return _Try(titles, note="no_topic")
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
    # Without a topic, the page lists every dataset that the filters let
    # through. Only a second reply with a topic is better than that.
    lists_all = reply.kind == "new_search" and not state.has_search
    if not reply.topic and (
        asked.note == "no_topic"
        or (lists_all and mentions and may_name_subject(query, mentions))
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
        PlannerRetry.NO_TOPIC,
    } or not any(asked.shown.values())
    return reply if harmless else None


def _left(turn: TurnContext):
    """Return the seconds for the planner before a plain search must start."""
    return turn.deadline - time.monotonic() - PLAIN_RESERVE_S


class NoPlan(NamedTuple):
    """Why a plain search is needed, or None when the queue was full."""

    cause: str | None
    count_notice: str | None = None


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
        records = []
        if request.previous_dataset_ids:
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
                ),
            )
        except (ValueError, TypeError, KeyError):
            return None, PlannerRetry.UNREADABLE
        return reply, _doubt(reply, asked, query, state, mentions)


_REFUSAL = (
    "我無法依「{}」計算有幾筆資料集。請開始新搜尋，並重新說明主題和條件。",
    "I can’t count datasets by “{}”. Please start a new search and give "
    "the topic and the filters again.",
)


_SEARCH_INSTEAD = (
    "這次為你搜尋資料集，沒有統計筆數。",
    "I searched for datasets without counting them.",
)
_COUNT_UNAVAILABLE = (
    "暫時無法確認哪些資料集可以統計。請你稍後再試。",
    "I can’t verify which datasets to count. Please try again later.",
)
_WHOLE_CATALOG = re.compile(r"\bwhole catalog\b|整個資料集目錄")


def _count_topic(
    query: str, topic: str, kind: str, within: SearchState | None
):
    """Count by the subject, leaving the grouping field out of the text."""
    if kind == "top_publisher":
        label = next(
            choice.label for choice in CHOICES if choice.name == "publisher"
        )
        if cues.literal_text(topic) in map(cues.literal_text, label):
            return "", ()
    text = _unquoted(topic)
    quoted = quoted_phrases(query, text)
    if within:
        quoted.extend(quoted_phrases(within.topic, text))
    if whole_quotation(text, quoted):
        return topic, tuple(quoted)
    return count_subject(topic, quoted), tuple(quoted)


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
    query = cues.literal_text(request.query)
    if _WHOLE_CATALOG.search(query):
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


def _copied_place(read: MessageReading, reply: Reply):
    """A place can appear in both fields, even with a shortened name."""
    topic = reply.topic
    if not topic:
        return False
    places = stated_places(topic)
    return any(
        item.field == "place"
        and reply.roles.get(key) in {"include", "near"}
        and item.values
        and places.get(topic) == item.values
        and cues.literal_text(topic) in cues.literal_text(item.text)
        for key, item in planner_slots(
            read.condition_mentions, read.state
        ).items()
    )


def _missing_subject(query: str, read: MessageReading, topic: str):
    """Look for unused words, even if the planner repeated the old subject."""
    # "How many of those come in XLSX?" can have other words of asking.
    if read.condition_mentions and cues.asks_direct_value(query):
        if read.state.has_search:
            return False
        if all(item.cue == "together" for item in read.condition_mentions):
            return False
    words = _unquoted(own_words(query, read.condition_mentions))
    # Removing the condition can leave a gap before the dataset noun.
    # Keep 個 in subjects such as 個人所得 and 個案研究.
    words = re.sub(
        r"幾筆|(?:有)?(?:幾|多少)\s*[個个筆笔](?=\s*(?:資料集?|是|\W|$))",
        " ",
        words,
    )
    words = cues.without_number_question(words)
    return says_more(_WHOLE_CATALOG.sub("", words), _unquoted(topic), ())


def _unquoted(text: str):
    return QUOTED_TITLE.sub(lambda match: match[0][1:-1], text)


def _scope_topic(query: str, current: SearchState | None, reply: Reply):
    topic = reply.topic or ""
    if current is None:
        if topic and (
            not catalog_label(topic)
            or cues.literal_text(_unquoted(topic))
            not in cues.literal_text(_unquoted(query))
        ):
            return None
        return topic
    if topic and cues.literal_text(phrase_core(_unquoted(topic))) != (
        cues.literal_text(phrase_core(_unquoted(current.topic)))
    ):
        return None
    return current.topic


class _CountScope(NamedTuple):
    filters: SearchState
    within: SearchState | None
    quoted: tuple[str, ...]


def _record_request(request: TurnRequest, read: MessageReading, reply: Reply):
    return bool(
        reply.record
        or request.record_question
        or cues.stated_rank(request.query)
        or (not read.state.has_search and request.previous_dataset_ids)
    )


def _count_decision(
    request: TurnRequest, read: MessageReading, reply: Reply
) -> _CountScope | Literal["search", "refuse"]:
    """Count a supported scope, including a total with no subject.

    Refuse a record, a rejected subject or conditions that cannot be
    checked. Search the message when the plan loses the subject, supplies
    only a place, asks for a value in the data or leaves a role undecided.
    """
    current = read.state
    query = request.query
    if _record_request(request, read, reply):
        return "refuse"
    if _copied_place(read, reply):
        reply = replace(reply, topic=None)
    within = None
    if current.has_search and not _independent_count(request, read, reply):
        within = current
    if within and (within.unapplied_time or within.place_choices):
        return "refuse"
    if _refuses_topic(query, read, reply.topic or current.topic):
        return "refuse"
    topic = _scope_topic(query, within, reply)
    subject, quoted = _count_topic(query, topic or "", reply.kind, within)
    scope = _count_filters(read, reply, subject)
    if isinstance(scope, str):
        return scope
    if topic is None or _needs_search(query, read, reply, topic):
        return "search"
    return _CountScope(scope, within, quoted)


def _needs_search(query: str, read: MessageReading, reply: Reply, topic: str):
    if reply.kind != "count":
        return False
    if reply.topic and stated_places(reply.topic).get(reply.topic):
        return True
    if not reply.topic or topic == read.state.topic:
        return _missing_subject(query, read, topic)
    # A quantity in the data does not become a dataset count just because
    # the planner supplied the words of the quantity as the topic.
    return bool(
        read.condition_mentions
        and not names_data(query)
        and cues.asks_direct_value(query)
        and _missing_subject(query, read, "")
    )


def count_scope(request: TurnRequest, read: MessageReading, reply: Reply):
    """Return only a countable scope for planner replays."""
    decision = _count_decision(request, read, reply)
    return decision.filters if isinstance(decision, _CountScope) else None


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


def _count_filters(
    read: MessageReading, reply: Reply, topic: str
) -> SearchState | Literal["search", "refuse"]:
    # A count adds a test, even when an edit would replace an old filter
    # or join two formats with OR. Keep both tests for the catalog scan.
    if len(read.condition_mentions) > MAX_MENTIONS:
        return "refuse"
    mentions = planner_slots(read.condition_mentions, read.state)
    if mentions.keys() != reply.roles.keys():
        return "refuse"
    if not mentions:
        return SearchState(topic=topic)
    if "remove" in reply.roles.values():
        return "refuse"
    if "unsure" in reply.roles.values():
        # An undecided role cannot override an unavailable or conflicting one.
        if not all(item.values for item in mentions.values()):
            return "refuse"
        places = sum(item.field == "place" for item in mentions.values())
        return "search" if places <= 1 else "refuse"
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
        return "refuse"
    if set(applied.placed.values()) - {"state", "topic"}:
        return "refuse"
    if applied.state.topic != core:
        return "refuse"
    return applied.state.updated({"topic": topic})


async def _count_forms(turn: TurnContext[TurnRequest], count: _CountScope):
    """Return the forms actually counted and whether translation failed."""
    topic = _unquoted(count.filters.topic)
    if not topic:
        return (), False
    core = topic
    if not whole_quotation(topic, count.quoted):
        core = phrase_core(topic, count.quoted)
    translated = (
        () if turn.settings.literal_search else await topic_forms(turn, core)
    )
    if translated is None:
        return (core,), True
    return tuple(dict.fromkeys((core, *translated[:1]))), False


def _form_basis(form: tuple[TopicPart, ...], lang: int):
    words = []
    for part in form:
        phrase = part.exact and len(part.text.split()) > 1
        if lang:
            words.append(
                ("the exact phrase " if phrase else "") + f"“{part.text}”"
            )
        else:
            words.append(("完整詞組" if phrase else "") + f"「{part.text}」")
    if len(words) == 1:
        return words[0]
    if not lang:
        return "、".join(words[:-1]) + "和" + words[-1]
    if len(words) == 2:
        return "both " + " and ".join(words)
    return ", ".join(words[:-1]) + ", and " + words[-1]


def _topic_basis(subject: CountTopic, lang: int):
    forms = subject.patterns
    if not forms:
        return ""
    separate = any(len(form) > 1 for form in forms)
    fields = (
        ("標題和描述合起來包含", "title and description together contain ")
        if separate
        else ("標題或描述包含", "title or description contains ")
    )
    text = fields[lang] + _form_basis(forms[0], lang)
    if len(forms) > 1:
        other = (
            ("，或中文", " or, in Chinese, ")
            if needs_translation(subject.forms[0])
            else ("，或英文", " or, in English, ")
        )
        text += other[lang] + _form_basis(forms[1], lang)
    return text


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
    parts = [_topic_basis(subject, lang)] if subject.forms else []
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


def _visible_scope(scope: SearchState, within: SearchState | None):
    """An intersection can open only if every filter fits on the page."""
    if within is None:
        return scope
    fields = ("time", "formats", "extensions", "place", *CATALOG_FIELDS)
    if any(
        getattr(scope, field) and getattr(within, field) for field in fields
    ):
        return None
    inherited = within.model_dump(exclude_none=True, include=set(fields))
    if within.place:
        inherited.update(within.model_dump(include=set(PLACE_FIELDS)))
    return scope.updated(inherited)


class CountCatalog(MessagePiece[PlannerDecision, TurnRequest]):
    """Say how many datasets match."""

    Input = PlannerDecision
    possible_models = ("answer",)
    # Older site flows still connect this former fallback.
    optional = ("search", "search_words")
    Output: ClassVar[dict[str, type]] = {
        "answered": TurnResponse,
        "search": PlannerDecision,
        "search_words": NoPlan,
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
        scope = _count_decision(turn.request, read, reply)
        if scope == "search" and "search_words" in self.connected:
            return "search_words", NoPlan(
                "unusable count", _SEARCH_INSTEAD[lang]
            )
        if not isinstance(scope, _CountScope):
            record_planning("Check", {"action": Action.CLARIFY, "fields": []})
            return "answered", turn.response(
                "clarification_required",
                _REFUSAL[lang].format(
                    _count_problem(turn.request, read, reply)
                ),
                reason="catalog_count",
            )
        try:
            answer, selection = await self._answer(
                turn, read, reply, scope, lang
            )
        except EligibilityError:
            return "answered", turn.response(
                "unavailable", _COUNT_UNAVAILABLE[lang], reason="catalog_count"
            )
        # The count ends at the dataset noun. Keep offsets for the
        # conditions in a following clause, as in "datasets except ...".
        query = re.sub(
            rf"({_DATA_NOUN})\s", r"\1,", turn.request.query, flags=re.I
        )
        rejected = unread_exclusions(
            query,
            read.condition_mentions,
            scope.filters.topic,
            read.state.topic,
        )
        notices = [omitted_notice(rejected)] if rejected else []
        return "answered", turn.response(
            "ok",
            answer,
            reason="catalog_count",
            notices=notices,
            count_selection=selection,
        )

    async def _answer(
        self,
        turn: TurnContext[TurnRequest],
        read: MessageReading,
        reply: Reply,
        count: _CountScope,
        lang: int,
    ):
        fields = [item.field for item in read.condition_mentions]
        record_planning("Check", {"action": Action.COUNT, "fields": fields})
        scope = count.filters
        if is_area_preference(scope.place):
            scope = scope.with_place(as_browse(scope).place)
        reference_ids = await catalog_answers.reference(
            turn.settings, scope.topic
        )
        forms, failed = (
            ((), False) if reference_ids else await _count_forms(turn, count)
        )
        subject = CountTopic(forms, reference_ids, count.quoted)
        within = count.within
        if within and is_area_preference(within.place):
            within = within.with_place(None)
        states = (within, scope) if within else (scope,)
        basis = _basis(states, subject, lang)
        answer, confirmed = await asyncio.to_thread(
            count_catalog,
            turn.settings,
            scope,
            subject,
            reply.kind,
            lang,
            basis,
            within=within,
        )
        if failed:
            answer += (
                "這次無法翻譯，只計算你寫的詞。",
                " Your words couldn't be translated this time, so only they"
                " were counted.",
            )[lang]
        visible = _visible_scope(scope, within)
        if not confirmed or visible is None:
            return answer, None
        return answer, CountSelection(
            scope=visible if visible.topic else as_browse(visible),
            forms=list(forms),
            reference=bool(reference_ids),
            quoted=list(count.quoted),
            basis=basis,
            lang=lang,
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
