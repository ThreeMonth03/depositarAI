"""Ground wording about prior choices and changes of subject."""

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from .calendar_eras import number
from .calendar_masking import without_quoted_titles
from .civil_dates import stated_civil_periods
from .file_edits import MAX_FORMAT_VALUES, REPLACEMENT
from .file_grounding import (
    _FILE_CONDITION,
    _FORMAT_CHOICE,
    _FORMAT_EDIT_PREFIX,
    _FORMAT_ITEM,
    _FORMAT_ITEM_RE,
    _FORMAT_SCOPE,
    _FORMAT_WORD,
    _OR,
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
    rf"{_FORMAT_EDIT_PREFIX}(?:{REPLACEMENT})\s*", re.I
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


_SWITCH_SEARCH = r"(?:find|(?:search|look) for|show(?: me)?)"
_TOPIC_SWITCH = re.compile(
    rf"^(?:(?:(?:不要[這这][個个]了|先不(?:找|查|看)[^,，、。]+了)\s*[,，、。]\s*)?"
    rf"(?:(?:那)?[請请]?\s*)(?:改(?:[為为](?:查[詢询]|搜[尋寻索]|查)"
    rf"|成查|[找查搜看])|[換换]找)\s*"
    rf"|(?:please\s+)?(?:switch (?:over )?to|(?:search|look) instead for"
    rf"|instead,?\s+{_SWITCH_SEARCH})\s+)",
    re.I,
)
_SWITCH_SUFFIX = re.compile(
    rf"^(?:please\s+)?{_SWITCH_SEARCH}\s+(?P<target>.+?)\s+instead"
    rf"(?=\s*(?:[,.!?;]|$))",
    re.I,
)
_KEEP_FILTERS = re.compile(
    r"(?:[,，;；]\s*|\s+)(?:(?:keep(?:ing)?|with)\s+the same "
    r"(?:filters|conditions)|(?:其他)?[條条]件(?:不[變变]|沿用)"
    r"|保留原本的?[條条]件)[\s.!?。]*$",
    re.I,
)
_KEEP_SWITCH_AREA = re.compile(
    r"(?:\s+in the same (?:area|region)|"
    r"[,，、]\s*(?:同[樣样]地[區区]|同一[個个]?地[區区]|地[區区]不[變变]))"
    r"[\s.!?。]*$",
    re.I,
)
_EN_RESOLUTION = r"(?:hourly|daily|weekly|monthly|yearly|annual)"
_HAN_RESOLUTION = rf"每(?:{NUMBER_WORD})?(?:小[時时]|[日天週周月年])"
_RESULT_REFERENCE = re.compile(
    r"(?:(?:[\w-]+\s+)*ones|(?:only\s+)?"
    r"(?:(?:the|this|that)\s+(?:[\w-]+\s+)*)?one)"
    r"(?:\s+(?P<relation>about|from|before|after|in|with|without)\s+.+)?"
    r"(?:\s+please)?"
    r"|(?:only\s+)?(?:english|chinese)(?:[- ]language)?"
    r"\s+(?:data\s*sets?|files?)"
    rf"|(?:只[看找要]\s*)?(?:(?:最|更|比?[較较])?[新舊旧](?:一[點点])?"
    rf"|{_HAN_RESOLUTION}"
    r"|(?:英|中)(?:文|[語语])(?:版(?:本)?)?)"
    r"的?(?:[資资]料集?|[數数][據据](?:集)?)?",
    re.I,
)
_RESULT_RESOLUTION = re.compile(
    rf"(?:only\s+)?(?:the\s+)?({_EN_RESOLUTION})"
    r"\s+ones?|"
    rf"(?:只[看找要]\s*)?({_HAN_RESOLUTION})的?",
    re.I,
)
# An unqualified cadence describes the data's temporal resolution. A cadence
# explicitly attached to updates describes a separate facet. A unit that
# begins a longer word, as in 每年度 or 每週期, is not a cadence.
_HAN_CADENCE = (
    rf"{_HAN_RESOLUTION}(?![度級级份齡龄]|(?<=[週周])[期年]|(?<=天)然)"
)
_QUALIFIER = (
    rf"(?P<update>(?<![\w-])(?:updated\s+{_EN_RESOLUTION}"
    rf"|{_EN_RESOLUTION}\s+updates?)(?![\w-])|{_HAN_RESOLUTION}更新)"
    rf"|(?P<resolution>(?<![\w-]){_EN_RESOLUTION}(?:\s+resolution)?(?![\w-])"
    rf"|{_HAN_CADENCE}(?:解析度|分辨率)?)"
)
_TOPIC_QUALIFIER = re.compile(_QUALIFIER, re.I)
_QUALIFIER_OPERAND = re.compile(
    rf"(?:(?:only\s+)?(?:the\s+)?(?:ones?\s+)?|(?:只[看找要]\s*)?)"
    rf"(?:{_QUALIFIER})(?:\s+ones?|的)?",
    re.I,
)
_QUALIFIER_SWITCH = re.compile(rf"(?:{REPLACEMENT})\s*")
_SWITCH_CLAUSE_BREAK = re.compile(r"[,、;。!?]|\.(?![a-zA-Z0-9])")
_RETAIN_CONDITIONS = re.compile(
    r"沿用|照[舊旧]|保留|維持|维持|不[變变]|原[樣样]|照之前"
    r"|(?:之前|先前|上次|前次|原[本先])[^,。;]{0,30}(?:一[樣样]|相同|一致)"
)


_TOPIC_CONTRAST = re.compile(
    r"^(?P<target>.+?)\s+rather than\s+(?P<prior>.+?)[.!?]*$",
    re.I,
)
_INDEPENDENT = re.compile(
    r"^(?:unrelated(?: question| search)?|(?:a )?separate search)\s*[:：]\s*|"
    r"^另(?:外|行)?查\s*",
    re.I,
)


_SWITCH_QUESTION = re.compile(
    r"(?:那[麼么]?+\s*(?P<zh>.+?)\s*呢|(?:what|how) about\s+(?P<en>.+?))"
    r"[?？]?",
    re.I,
)


def question_switch_operand(query):
    """Read a complete follow-up question with a possible new subject."""
    if match := _SWITCH_QUESTION.fullmatch(query.strip()):
        return (match["zh"] or match["en"]).strip()
    return None


def switch_operand(query):
    """Read the text after a replacement cue or before postfix instead."""
    if match := _TOPIC_SWITCH.match(query) or _INDEPENDENT.match(query):
        return query[match.end() :]
    if match := _SWITCH_SUFFIX.match(without_quoted_titles(query)):
        start, end = match.span("target")
        return query[start:end] + query[match.end() :]
    return None


def keeps_switch_area(query):
    return bool(_KEEP_SWITCH_AREA.search(without_quoted_titles(query)))


def keeps_switch_filters(query):
    return bool(
        switch_operand(query)
        and _KEEP_FILTERS.search(without_quoted_titles(query))
    )


def _result_reference(text):
    target = without_quoted_titles(text).strip(" .!?。！？")
    return _RESULT_REFERENCE.fullmatch(target)


def is_result_reference(text):
    return _result_reference(text) is not None


def _result_subset_target(query):
    return switch_operand(query) or (
        query if query.startswith(("只看", "只找", "只要")) else ""
    )


def refers_to_result_subset(query):
    return is_result_reference(_result_subset_target(query))


def stated_result_resolution(query):
    """Read a standalone data resolution from a result refinement."""
    target = _result_subset_target(query).strip(" .!?。！？")
    if match := _RESULT_RESOLUTION.fullmatch(target):
        return match[1] or match[2]
    return None


def qualifier_edit(
    query, subject
) -> tuple[Literal["update", "resolution"], str] | None:
    """Read a literal qualifier operand for a replacement or subject set."""
    target = switch_operand(query)
    if target is None and (cue := _QUALIFIER_SWITCH.match(query)):
        target = query[cue.end() :]
    if target is None:
        if subject is None or subject.operation != "set":
            return None
        # A subject set can provide the edit type. The whole turn must still
        # name a qualifier, so a new title mentioning a cadence stays a title.
        target = query
    match = _QUALIFIER_OPERAND.fullmatch(target.strip(" .!?。！？"))
    if match is None:
        return None
    if update := match["update"]:
        return "update", update
    return "resolution", match["resolution"]


def topic_qualifiers(topic, *, trailing):
    """Yield the contiguous modifiers at one edge, from outside in."""
    matches = list(_TOPIC_QUALIFIER.finditer(without_quoted_titles(topic)))
    edge = len(topic) if trailing else 0
    for match in reversed(matches) if trailing else matches:
        start, end = match.span()
        gap = topic[end:edge] if trailing else topic[edge:start]
        if gap.strip():
            break
        yield match
        edge = start if trailing else end


def names_result_subject(query):
    """Whether a result reference names a subject, as in "the ones about X".

    Such wording can narrow the results or replace them, so the planner's
    action decides. Other references only narrow the current results.
    """
    match = _result_reference(_result_subset_target(query))
    relation = match and match["relation"]
    return bool(relation) and relation.casefold() in {"about", "with"}


def replacement_subject(query, previous=""):
    """Return the explicit replacement topic apart from trailing conditions."""
    target = switch_operand(query)
    if not target and previous:
        contrast = _TOPIC_CONTRAST.fullmatch(query)
        if contrast and contrast["prior"].casefold() == previous.casefold():
            target = contrast["target"]
    if not target:
        return None
    unquoted = without_quoted_titles(target)
    if suffix := _KEEP_FILTERS.search(unquoted) or _KEEP_SWITCH_AREA.search(
        unquoted
    ):
        target, unquoted = target[: suffix.start()], unquoted[: suffix.start()]
    if clause_break := _SWITCH_CLAUSE_BREAK.search(unquoted):
        if _RETAIN_CONDITIONS.search(unquoted, clause_break.end()):
            return None
        target = target[: clause_break.start()]
    return None if is_result_reference(target) else target.strip()


def retains_conditions(query):
    return bool(_RETAIN_CONDITIONS.search(without_quoted_titles(query)))
