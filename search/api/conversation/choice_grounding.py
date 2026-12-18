"""Ground clarification choices in the user's own words."""

import re
import unicodedata
from dataclasses import dataclass

from .calendar_eras import number
from .civil_dates import stated_civil_periods
from .file_edits import MAX_FORMAT_VALUES
from .file_grounding import (
    _FILE_CONDITION,
    _FORMAT_CHOICE,
    _FORMAT_EDIT_PREFIX,
    _FORMAT_ITEM,
    _FORMAT_ITEM_RE,
    _FORMAT_SCOPE,
    _FORMAT_WORD,
    _OR,
    _REPLACEMENT,
    format_parse_within_budget,
    stated_formats,
)
from .planner_models import ClarificationOptions
from .time import relative_literals

NUMBER_WORD = r"[0-9一二兩两三四五六七八九十]+"
_PREVIOUS_CONDITIONS = re.compile(
    r"(?:請\s*|请\s*)?(?:(?:改回|換回|换回|切回|恢復|恢复|還原|还原|回到)\s*)?"
    r"(?:上(?:一)?|前一)\s*(?:(?:個|个)\s*)?版(?:本)?"
    r"(?:\s*的?\s*(?:搜尋條件|搜索条件|條件|条件|格式|日期|時間|时间))?"
    r"|(?:please\s+)?(?:go back to|switch back to|revert to|restore)\s+"
    r"(?:the\s+)?(?:previous|last)\s+(?:version|(?:search\s+)?conditions)",
    re.IGNORECASE,
)
_OPTION = r"(?:選項|选项)"
_OPTION_REFERENCE = re.compile(
    r"(?:請\s*|请\s*)?(?:(?:我\s*)?(?:選擇?|选择?|用|要)\s*)?"
    r"(?:(?:剛才|刚才|剛剛|刚刚|上面)的?\s*)?"
    rf"(?:第\s*({NUMBER_WORD})\s*(?:個|个)(?:\s*{_OPTION})?"
    rf"|第\s*({NUMBER_WORD})\s*(?:項|项|{_OPTION})|{_OPTION}\s*({NUMBER_WORD})"
    rf"|(?:那|這|这)\s*(?:個|个)\s*{_OPTION})"
    r"|(?:(?:choose|pick|select|use)\s+)?(?:the\s+)?"
    r"(?:(first|second|third|fourth|fifth|([1-9][0-9]*)(?:st|nd|rd|th))"
    r"\s+(?:one|option)|option\s+([1-9][0-9]*))",
    re.IGNORECASE,
)
_REFERENCE_ENDING = re.compile(r"\s*(?:吧|就好|好了|即可|啦)$")
_PAIR_POSITIONS = {
    "前者": 1,
    "後者": 2,
    "后者": 2,
    "the former": 1,
    "the latter": 2,
}
_ORDINAL_WORDS = ("first", "second", "third", "fourth", "fifth")


def unresolved_reference(query):
    """Read a whole reply referring to an earlier state or option.

    These references are interpreted against session state.
    Dataset topics and time periods with ordinal wording still go to planning.
    """
    text = _reference_text(query)
    if _PREVIOUS_CONDITIONS.fullmatch(text):
        return "previous_conditions"
    if text in _PAIR_POSITIONS or _OPTION_REFERENCE.fullmatch(text):
        return "option_reference"
    return None


def _reference_text(query):
    return _REFERENCE_ENDING.sub(
        "", unicodedata.normalize("NFKC", query).casefold().rstrip(" .!?。")
    )


def _option_position(text, count):
    if text in _PAIR_POSITIONS:
        return _PAIR_POSITIONS[text] if count == 2 else 0
    if match := _OPTION_REFERENCE.fullmatch(text):
        *han, word, ordinal, index = match.groups()
        if word in _ORDINAL_WORDS:
            return _ORDINAL_WORDS.index(word) + 1
        numeral = ordinal or index or next((n for n in han if n), None)
        if numeral:
            try:
                return number(numeral)
            except ValueError:
                pass
    return 0


def selected_option(query, options):
    """Resolve a whole reply against the offered labels and their order."""
    if query in options:
        return query
    position = _option_position(_reference_text(query), len(options))
    return options[position - 1] if 1 <= position <= len(options) else None


_CHOICE_REQUEST = re.compile(
    r"(?P<body>.+?)[,;，；]?\s*+(?:等我|讓我|让我|先讓我|先让我)"
    r"(?:先)?(?:選擇?|选择?|挑)(?:一個|一个|一項|一项)?\s*[.!?。]?$"
)
_CHOICE_FORMAT_EDIT = re.compile(
    rf"{_FORMAT_EDIT_PREFIX}(?:{_REPLACEMENT})\s*", re.I
)
_CHOICE_SUBJECT = re.compile(r"[\w \-]{1,120}")
_CHOICE_SEARCH = re.compile(r"(?:請|请)?(?:改)?(?:找|查|搜尋|搜索)\s*")
_SUBJECT_FORMAT_CHOICE = re.compile(
    rf"(?P<head>[^,;，；。!?]+[,;，；])\s*+{_FORMAT_SCOPE}\s*+"
    r"(?:[請请]\s*+)?(?:先\s*+)?[在從从]\s*+"
    rf"(?P<first>{_FORMAT_ITEM}){_FORMAT_CHOICE}(?P<second>{_FORMAT_ITEM})"
    r"\s*+(?:之?[中內内]|[裡里])\s*+(?:先\s*+)?"
    r"(?:[選选][擇择]?|挑)\s*+一[個个項项種种]\s*+[.!?。]?$",
    re.I,
)


@dataclass(frozen=True)
class ChoiceReply:
    query: str
    topic: str
    format: str | None
    refine: bool = False


def _choice_parts(source):
    """Read a literal list in a request that explicitly asks to choose."""
    if not source or not format_parse_within_budget(source):
        return "", []
    if match := _SUBJECT_FORMAT_CHOICE.fullmatch(source):
        head = match["head"]
        if _stated_choice_topic(head):
            return head, [match["first"], match["second"]]
        return "", []
    match = _CHOICE_REQUEST.fullmatch(source)
    if match is None:
        return "", []
    body = match["body"]
    head = _CHOICE_FORMAT_EDIT.match(body) or _CHOICE_SEARCH.match(body)
    start = head.end() if head else 0
    if file := _FORMAT_WORD.search(body, start):
        start = file.start()
    return body[:start], [part.strip() for part in _OR.split(body[start:])]


def choice_answer(query, pending, options, state):
    """Encode a resumable choice for API peers that recognize ordinals."""
    head, written = _choice_parts(pending)
    if written == options and (selected := selected_option(query, options)):
        if _resolved_choice(head, options, selected, state):
            return f"選項 {options.index(selected) + 1}", pending
    if unresolved_reference(query) == "option_reference":
        return query, None
    return query, pending


def displayed_choice_answer(query, pending, options, state):
    """Resolve a displayed label when a literal choice cannot be resumed."""
    answer, source = choice_answer(query, pending, options, state)
    if (
        source is not None
        or (selected := selected_option(query, options)) is None
    ):
        return answer, source
    if pending and all(option in pending for option in options):
        # Preserve the literal checks for listed condition combinations and
        # disagreeing option order. Free-form topic lists can use the planner.
        if (
            _choice_parts(pending)[1]
            or not _ordered_options(pending, options)
            or not all(map(_plain_choice_subject, options))
        ):
            return answer, source
    return selected, pending


def resume_choice(request):
    """Rebuild supported requests after discarding the other alternatives."""
    head, options = _choice_parts(request.pending)
    if selected := selected_option(request.query, options):
        return _resolved_choice(head, options, selected, request.state)
    return None


def _resolved_choice(head, options, selected, state):
    if not 2 <= len(options) <= MAX_FORMAT_VALUES:
        return None
    if len(set(options)) != len(options):
        return None
    if all(_FORMAT_ITEM_RE.fullmatch(option) for option in options):
        if len(set().union(*map(stated_formats, options))) != len(options):
            return None
        return _resume_format_choice(head, selected, state)
    if not (not head or _CHOICE_SEARCH.fullmatch(head)):
        return None
    if all(_plain_choice_subject(option) for option in options):
        return ChoiceReply(head + selected, selected, None)
    return None


def _plain_choice_subject(text):
    return (
        _CHOICE_SUBJECT.fullmatch(text)
        and not _FILE_CONDITION.search(text)
        and not stated_civil_periods(text)
        and not relative_literals(text)
    )


def _resume_format_choice(head, selected, state):
    (name,) = stated_formats(selected)
    if _CHOICE_FORMAT_EDIT.fullmatch(head) and state.topic:
        return ChoiceReply(head + selected, state.topic, name, True)
    if topic := _stated_choice_topic(head):
        return ChoiceReply(head + selected, topic, name)
    return None


def _stated_choice_topic(head):
    search = _CHOICE_SEARCH.match(head)
    if search is None:
        return None
    topic = head[search.end() :].strip(" ,，;；").removesuffix("的").strip()
    return topic if _plain_choice_subject(topic) else None


def grounded_choice_source(plan, query, pending):
    """Find the user turn that contains the complete set of offered choices."""
    if plan is None or not isinstance(
        plan.clarification, ClarificationOptions
    ):
        return None
    for text in (query, pending):
        if text and _ordered_options(text, plan.clarification.options):
            return text
    return None


def _ordered_options(text, options):
    end = 0
    for option in options:
        start = text.find(option, end)
        if start == -1:
            return False
        end = start + len(option)
    return True
