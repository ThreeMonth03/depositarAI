"""Count datasets that match the visitor’s question."""

import asyncio
import re
from collections.abc import Sequence
from dataclasses import replace
from typing import ClassVar, Literal, NamedTuple, cast

from pydantic import ValidationError

from depositarai.api.retrieval.schemas import (
    CatalogCondition,
    ExtensionCondition,
    FormatCondition,
)
from depositarai.api.retrieval.search_run import RetrievalFailure
from depositarai.api.shared.dates import Interval
from depositarai.api.shared.stages import Action, record_planning
from depositarai.catalog.choices import CATALOG_FIELDS, CHOICES, Choice
from depositarai.catalog.policy import catalog_label
from depositarai.catalog.query import HAN
from depositarai.catalog.search_terms import (
    _DATA_NOUN,
    _WORD,
    TopicPart,
    _topic_pattern,
    count_subject,
    names_data,
    phrase_core,
    whole_quotation,
)
from depositarai.conditions.query import is_area_preference
from depositarai.eligibility import EligibilityError

from . import cues, references
from .commit import PlannedSearch, unread_exclusions
from .context import TurnContext
from .dates.calendar_masking import QUOTED_TITLE, with_breaks
from .execute.periods import (
    CountScan,
    CountSummary,
    CountTopic,
    count_catalog,
    scan_count,
)
from .execute.ranking_text import area_names, quoted_phrases
from .execute.search import topic_forms
from .flow import MessagePiece
from .message import Judged, MessageReading
from .notices import area_label, omitted_notice
from .places.matching import stated_places
from .translation import needs_translation
from .turn.apply import (
    apply_roles,
)
from .turn.ask import Reply, planner_slots
from .turn.mention_parts import MAX_MENTIONS
from .turn.roles import (
    COUNT_KINDS,
    KINDS,
)
from .turn.subjects import as_browse, topic_anchors, with_anchor_names
from .turn.topic_text import own_words, says_more, words_beside
from .turn.wording import refusal
from .wire.turn_plan import executed_plan
from .wire.turn_replies import TurnResponse
from .wire.types import (
    PLACE_FIELDS,
    CountField,
    CountKind,
    CountSelection,
    SearchState,
    TurnRequest,
    translation_note,
)


class NoPlan(NamedTuple):
    """Why a plain search is needed, or None when the queue was full."""

    cause: str | None
    count_notice: str | None = None


class PlannerDecision(NamedTuple):
    """The allowed searches and the planner's topic and condition roles."""

    judged: Judged
    plan: Reply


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
_DATASETS = r"\bdata(?:sets?)?\b|資料集?"
# What a question for the whole catalog says beside its subject and its
# conditions. Any other word can point at the datasets on the page.
_ASKS_ONLY = re.compile(
    rf"(?:\bhow many\b|{_DATASETS}|"
    r"\b(?:are|there|about|on|do|you|have)\b|"
    r"(?:幾|多少)\s*[筆個]?|[有是共的]|[\s\W])+"
)
_TOTAL = re.compile(
    rf"{_WHOLE_CATALOG.pattern}|"
    r"目錄|你們|這個網站|一共|總共|目前|資料(?!庫)集?|"
    r"\b(?:catalog|site|here|total(?: number)?|datasets?)\b",
    re.I,
)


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
    if reply.topic and {"place", "time"} <= fields:
        return True
    return _new_subject(request.query, read, reply)


def _new_subject(query: str, read: MessageReading, reply: Reply):
    """Tell "how many tide datasets?" from "how many of these?"."""
    if QUOTED_TITLE.search(query):
        return False
    if _scope_topic(query, read.state, reply) is not None:
        return False
    if _scope_topic(query, None, reply) in {None, ""}:
        return False
    beside = " ".join(words_beside(query, read.condition_mentions))
    beside = cues.literal_text(beside)
    for word in _subject_words(count_subject(reply.topic or "")):
        beside = _topic_pattern(word).sub(" ", beside, count=1)
    # 「有幾筆觀測值？」 can ask for the rows of a file.
    of_datasets = re.search(_DATASETS, beside) or re.search(r"筆\W*$", query)
    return bool(_ASKS_ONLY.fullmatch(beside) and of_datasets)


def _subject_words(topic: str):
    return cues.literal_text(_unquoted(topic)).split()


def _refuses_topic(query: str, read: MessageReading, topic: str):
    """Check the subject outside numbered conditions, even when copied back."""
    if not topic:
        return False
    subject = cues.literal_text(phrase_core(topic))
    for part in words_beside(query, read.condition_mentions):
        text = with_breaks(cues.literal_text(part))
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
    words = own_words(query, read.condition_mentions)
    if not topic and not read.state.has_search and names_data(query):
        words = _TOTAL.sub(" ", QUOTED_TITLE.sub("x", words))
    words = _unquoted(words)
    # Removing the condition can leave a gap before the dataset noun.
    # Keep 個 in subjects such as 個人所得 and 個案研究.
    words = re.sub(
        r"(?:(?:其中|這些)\s*有?\s*)?(?:(?:幾|多少)\s*筆|"
        r"有?(?:幾|多少)\s*[個个筆笔](?=\s*(?:資料集?|是|\W|$)))",
        " ",
        words,
    )
    words = cues.without_number_question(words)
    return says_more(_WHOLE_CATALOG.sub("", words), _unquoted(topic), ())


def _unquoted(text: str):
    return QUOTED_TITLE.sub(lambda match: match[0][1:-1], text)


def _scope_topic(query: str, current: SearchState | None, reply: Reply):
    topic = reply.topic or ""
    quoted = bool(quoted_phrases(query, _unquoted(topic)))
    if current is None:
        if _TOTAL.fullmatch(topic):
            return ""
        asked = cues.literal_text(_unquoted(query))
        if topic and (
            not catalog_label(topic)
            or not all(
                _topic_pattern(word, exact=quoted).search(asked)
                for word in _subject_words(topic)
            )
        ):
            return None
        return topic
    if not topic:
        return current.topic
    given = cues.literal_text(count_subject(phrase_core(_unquoted(topic))))
    saved = count_subject(phrase_core(_unquoted(current.topic)))
    pattern = _topic_pattern(given, exact=quoted)
    if pattern.fullmatch(cues.literal_text(saved)):
        return current.topic
    return None


class _CountScope(NamedTuple):
    filters: SearchState
    within: SearchState | None
    quoted: tuple[str, ...]
    # The count on the page, if this one goes on with it.
    saved: CountSelection | None = None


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
    within = _search_to_count_in(request, read, reply)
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
    saved = request.previous_count if within and not reply.base else None
    if within and saved:
        within = _replace_counted_fields(saved, within, scope, read, reply)
    return _CountScope(scope, within, quoted, saved)


def _search_to_count_in(
    request: TurnRequest, read: MessageReading, reply: Reply
) -> SearchState | None:
    if read.state.has_search and not _independent_count(request, read, reply):
        return read.state
    return None


def _replace_counted_fields(
    saved: CountSelection,
    within: SearchState,
    scope: SearchState,
    read: MessageReading,
    reply: Reply,
):
    """Keep the original limits and any explicit intersection."""
    slots = planner_slots(read.condition_mentions, read.state)
    together = {
        item.field
        for key, item in slots.items()
        if reply.roles[key] == "also" or item.cue in {"added", "together"}
    }
    for field in saved.added_fields:
        if field in together or not getattr(scope, field):
            continue
        if field == "place":
            within = within.with_place(None)
        else:
            within = within.updated({field: None})
    return within


def _needs_search(query: str, read: MessageReading, reply: Reply, topic: str):
    # The search that comes back has the subject. The words that name it are
    # no other one.
    if reply.kind != "count" or reply.base:
        return False
    if reply.topic and stated_places(reply.topic).get(reply.topic):
        return True
    if not topic or topic == read.state.topic:
        return _missing_subject(query, read, topic and (reply.topic or topic))
    # A quantity in the data does not become a dataset count just because
    # the planner supplied the words of the quantity as the topic.
    return bool(
        read.condition_mentions
        and not names_data(query)
        and cues.asks_direct_value(query)
        and _missing_subject(query, read, "")
    )


def misread_count(request: TurnRequest, read: MessageReading, reply: Reply):
    """Whether the first message probably asks for data and not a count."""
    if reply.kind not in COUNT_KINDS or read.state.has_search:
        return False
    scope = _count_decision(request, read, reply)
    query = request.query
    return scope == "search" or (
        scope == "refuse"
        and reply.kind == "count"
        and not _record_request(request, read, reply)
        and not names_data(query)
        and cues.asks_direct_value(query)
        and sum(m.field == "place" for m in read.condition_mentions) < 2
    )


def searched_if_uncountable(
    request: TurnRequest, read: MessageReading, reply: Reply
):
    """Show the search that comes back, even if its count is unclear."""
    counts = reply.kind in COUNT_KINDS and reply.base
    if counts and _count_decision(request, read, reply) == "search":
        return replace(reply, kind="refine")
    return reply


def can_search(judged: Judged, reply: Reply, query: str):
    """Whether the second plan is a search for words of the message."""
    if reply.kind != "new_search" or reply.foreign_topic:
        return False
    read = judged.read
    state, slots = read.state, read.condition_mentions
    applied = apply_roles(state, slots, reply.roles, reply.topic, reply.kind)
    if applied.needs_topic:
        return False
    if not applied.state.topic:
        return not _missing_subject(query, read, "")
    words = cues.without_number_question(applied.state.topic)
    if not says_more(words, "", ()):
        return False
    given = cues.literal_text(query)
    return all(
        _topic_pattern(word).search(given) or _joined_from(given, word)
        for word in _WORD.findall(cues.literal_text(words))
    )


def _joined_from(given: str, word: str):
    """The planner may leave out words between two parts of a Han name."""
    while HAN.match(word):
        size = next(
            (n for n in range(len(word), 1, -1) if word[:n] in given), 0
        )
        if not size:
            return False
        given = given.partition(word[:size])[2]
        word = word[size:]
    return not word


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
    # Read the new tests separately. Only a previous count's own filters
    # can be replaced when the two scopes are combined.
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
    # Only the names that a search adds may extend the checked subject.
    # Compare before truncation so that no part of the subject can disappear.
    anchors = topic_anchors(mentions.values())
    if applied.state.topic != with_anchor_names(core, anchors):
        return "refuse"
    return applied.state.updated({"topic": with_anchor_names(topic, anchors)})


async def _count_subject(turn: TurnContext[TurnRequest], count: _CountScope):
    """Keep the same interpretation of the subject across dependent counts."""
    saved = count.saved
    quoted = saved.quoted if saved and not count.quoted else count.quoted
    if not saved or saved.reference:
        ids = await references.reference(turn.settings, count.filters.topic)
        if ids is None or (saved and not ids):
            raise EligibilityError("the catalog can't be read")
        if ids:
            return CountTopic(reference_ids=ids, quoted=quoted), False
    forms, failed = await _count_forms(turn, count)
    return CountTopic(forms, quoted=quoted), failed


async def _count_forms(turn: TurnContext[TurnRequest], count: _CountScope):
    """Return the forms actually counted and whether translation failed."""
    if (saved := count.saved) and (
        not count.quoted or set(count.quoted) <= set(saved.quoted)
    ):
        return tuple(saved.forms), saved.translation_failed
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
    try:
        return scope.updated(inherited)
    except ValidationError:
        # The two groups can fit separately but exceed the saved search
        # budget together. The count has already checked both.
        return None


class CountCatalog(MessagePiece[PlannerDecision, TurnRequest]):
    """Say how many datasets match."""

    Input = PlannerDecision
    possible_models = ("answer",)
    # Remove after 2027-03-31: older flows of a site connect "search", or
    # "search_words" for no_count.
    optional = ("no_count", "search", "search_words", "list_matches")
    Output: ClassVar[dict[str, type]] = {
        "answered": TurnResponse,
        "list_matches": PlannedSearch,
        "no_count": NoPlan,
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
        port = "no_count" if "no_count" in self.connected else "search_words"
        if scope == "search" and port in self.connected:
            return port, NoPlan("unusable count", _SEARCH_INSTEAD[lang])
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
            answer, selection, scan = await self._answer(
                turn, read, reply, scope, lang
            )
        except EligibilityError:
            turn.log_failure(
                "conversation_failed", stage=RetrievalFailure.ELIGIBILITY
            )
            return "answered", turn.response(
                "unavailable", _COUNT_UNAVAILABLE[lang], reason="catalog_count"
            )
        return self._result(turn, value, scope, answer, selection, scan)

    def _result(
        self,
        turn: TurnContext[TurnRequest],
        value: PlannerDecision,
        scope: _CountScope,
        answer: str,
        selection: CountSelection | None,
        scan: CountScan | None,
    ):
        read = value.judged.read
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
        result = turn.response(
            "ok",
            answer,
            reason="catalog_count",
            notices=notices,
            count_selection=selection,
        )
        if not selection or not scan:
            return "answered", result
        turn.count_fallback = result
        previous = turn.request.state
        return "list_matches", PlannedSearch(
            executed_plan(previous, selection.scope, "new_search"),
            previous,
            notices=notices,
            count_selection=selection,
            count_answer=result,
            count_scan=scan,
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
        subject, failed = await _count_subject(turn, count)
        within = count.within
        if within and is_area_preference(within.place):
            within = within.with_place(None)
        states = (within, scope) if within else (scope,)
        basis = _basis(states, subject, lang)
        visible = _visible_scope(scope, within)
        summary = CountSummary(reply.kind, lang, basis)
        answer, confirmed, scan = await self._scan(
            turn, scope, within, subject, summary, visible
        )
        if not confirmed or visible is None:
            return answer + translation_note(failed, lang), None, None
        selection = CountSelection(
            scope=visible if visible.topic else as_browse(visible),
            forms=list(subject.forms),
            reference=bool(subject.reference_ids),
            quoted=list(subject.quoted),
            basis=basis,
            lang=lang,
            kind=cast(CountKind, reply.kind),
            translation_failed=failed,
            added_fields=_added_fields(scope, count.saved),
        )
        return answer + translation_note(failed, lang), selection, scan

    async def _scan(
        self,
        turn: TurnContext[TurnRequest],
        scope: SearchState,
        within: SearchState | None,
        subject: CountTopic,
        summary: CountSummary,
        visible: SearchState | None,
    ):
        if (
            visible is not None
            and turn.count_pages
            and "list_matches" in self.connected
        ):
            scan = await asyncio.to_thread(
                scan_count,
                turn.settings,
                scope,
                subject,
                summary,
                within=within,
                limit=turn.request.top_k,
            )
            return scan.answer, scan.confirmed, scan
        answer, confirmed = await asyncio.to_thread(
            count_catalog,
            turn.settings,
            scope,
            subject,
            *summary,
            within=within,
        )
        return answer, confirmed, None


def _added_fields(scope: SearchState, saved: CountSelection | None):
    fields: list[CountField] = list(saved.added_fields) if saved else []
    for name in ("time", "formats", "extensions", "place", *CATALOG_FIELDS):
        field = cast(CountField, name)
        if getattr(scope, field) and field not in fields:
            fields.append(field)
    return fields
