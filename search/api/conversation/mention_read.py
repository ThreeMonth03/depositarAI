"""Read closed-vocabulary operands and recency wording."""

import re
import unicodedata
from calendar import monthrange
from dataclasses import replace
from datetime import date

from search.planning.predicates import date_bounds

from . import cues
from .calendar_masking import QUOTED_TITLE
from .calendar_ranges import english_date_mentions
from .civil_dates import stated_date_literals, stated_years
from .file_edits import format_word_values
from .file_grounding import (
    EXTENSION_LIST,
    FORMAT_WORD,
    LIST_SEPARATOR,
    STANDALONE_SUFFIX,
    SUFFIX_MEMBER,
    split_clauses,
    stated_formats,
)
from .mention_slots import MAX_MENTION_SLOTS, Mention
from .time import durations

_EXTENSION_MEMBER = re.compile(SUFFIX_MEMBER, re.I)
_EXTENSION_SEPARATOR = re.compile(LIST_SEPARATOR, re.I)
_UNLABELLED_EXTENSION_LIST = re.compile(
    rf"(?<![a-z0-9.]){SUFFIX_MEMBER}(?:{LIST_SEPARATOR}{SUFFIX_MEMBER})+",
    re.I,
)

_NARRATIVE_RECENT = re.compile(
    r"(?:^|(?<=[,.;!?。、\s])|(?<=我|們|们|師|师|授))最近"
    r"(?:都|也|一直)?(?:正在|在|忙著|忙着|忙|開始|开始|打算|準備|准备)"
    r"(?=寫|写|做|讀|读|研究|整理|撰寫|撰写|規劃|规划|進行|进行|修|學|学"
    r"|上課|上课|趕|赶|處理|处理|分析|找|查|蒐集|收集|搜集|看)"
)


_ENGLISH_NARRATIVE_RECENT = re.compile(
    r"^(I|we)\s+recently\s+"
    r"(?=(?:[a-z]+ed|began|left|went|took|wrote)\b"
    r"[^,.;!?。]*[,.;!?。]\s*(?:please\s+)?"
    r"(?:(?:find|search for|look for|show me)\b|請?找))",
    re.IGNORECASE,
)


def has_bare_recent(query):
    """Conservative lexical guard, not a general natural-language date parser.

    A quantified duration still goes to the planner. Unqualified recency must
    be clarified even if the model would silently drop it or invent a range.
    A rolling duration in the same text (近十年) is the time the user
    means: it ends today, so it keeps the recent data bare recency asks
    for. A named period or a date could leave that out and is still asked
    about. 最近 telling the user's own activity is no time condition.
    Inspect only this turn, so an explicit answer can resolve pending recency.


    T09.
    """
    if durations(query):
        return False
    text = _ENGLISH_NARRATIVE_RECENT.sub(r"\1 ", query)
    return cues.bare_recency(_NARRATIVE_RECENT.sub("", text))


def _civil_slot_values(bounds):
    start, end = (date.fromordinal(value) for value in bounds)
    if (start.month, start.day, end.month, end.day) == (1, 1, 12, 31):
        return f"{start.year:04d}", f"{end.year:04d}"
    if (
        start != end
        and start.day == 1
        and end.day == monthrange(end.year, end.month)[1]
    ):
        return start.isoformat()[:7], end.isoformat()[:7]
    return start.isoformat(), end.isoformat()


def _date_mentions(query):
    english = dict(english_date_mentions(query))
    civil: dict[tuple[int, int], tuple[str, ...]] = {
        match.span(): _civil_slot_values(bounds)
        for match, bounds in stated_date_literals(query)
    }
    for match, _ in stated_years(query):
        civil.setdefault(match.span(), ())
    for span, values in civil.items():
        if not any(start <= span[0] < end for start, end in english):
            yield Mention("time", span, query[slice(*span)], values)
    for span, value in english.items():
        try:
            date_bounds(value)
        except ValueError:
            values = ()
        else:
            values = value, value
        yield Mention("time", span, query[slice(*span)], values)


def _format_mentions(query, suffix_spans):
    """Reuse stated_formats for aliases and explicit quoted edits."""
    stated = stated_formats(query)
    if not stated:
        return
    masked = re.sub(
        EXTENSION_LIST.pattern,
        lambda match: " " * len(match[0]),
        query,
        flags=re.I,
    )
    for start, end in reversed(suffix_spans):
        masked = masked[:start] + " " * (end - start) + masked[end:]
    offset = 0
    for clause in split_clauses(masked):
        quoted = tuple(QUOTED_TITLE.finditer(clause))
        active = stated_formats(clause) if quoted else stated
        for match in FORMAT_WORD.finditer(clause):
            values = format_word_values(match[0])
            if set(values) <= active and _valid_file_span(match, quoted):
                yield (
                    (offset + match.start(), offset + match.end()),
                    tuple(sorted(values)),
                )
        offset += len(clause)


def _valid_file_span(match, quoted):
    for title in quoted:
        if title.start() <= match.start() < title.end():
            return (
                title[0][1:-1].strip() == match[0]
                and title[0][0] not in "《〈"
            )
    return True


def _extension_mentions(query, dates):
    suffixes = {
        match.span(): match[0]
        for match in re.finditer(STANDALONE_SUFFIX.pattern, query, re.I)
    }
    for listed in re.finditer(EXTENSION_LIST.pattern, query, re.I):
        values = listed["values"]
        offset = listed.start("values")
        for start, end in _extension_members(values):
            suffixes[offset + start, offset + end] = values[start:end]
    # A dotted member makes a list of otherwise bare file-type words an
    # extension list. Ordinary words need an explicit extension label.
    for listed in _UNLABELLED_EXTENSION_LIST.finditer(query):
        _mixed_extension_members(listed, suffixes)
    return [
        Mention(
            "extensions",
            span,
            query[slice(*span)],
            (value.lower().lstrip("."),),
        )
        for span, value in sorted(suffixes.items())
        if not any(item.span[0] <= span[0] < item.span[1] for item in dates)
    ]


def _extension_members(values):
    start = 0
    while member := _EXTENSION_MEMBER.match(values, start):
        yield member.span()
        separator = _EXTENSION_SEPARATOR.match(values, member.end())
        if separator is None:
            break
        start = separator.end()


def _mixed_extension_members(listed, suffixes):
    offset = listed.start()
    values = {
        (offset + start, offset + end): listed[0][start:end]
        for start, end in _extension_members(listed[0])
    }
    dotted = [span for span in values if span in suffixes]
    bare = {
        span: value
        for span, value in values.items()
        if FORMAT_WORD.fullmatch(value)
    }
    if dotted and (
        re.search(r"\bor\b|或", listed[0], re.I)
        or len(bare) > 1
        and all(FORMAT_WORD.fullmatch(values[span][1:]) for span in dotted)
    ):
        suffixes.update(bare)


def all_condition_mentions(query):
    """Read canonical operands in written order and retain every occurrence."""
    query = unicodedata.normalize("NFKC", query)
    dates = tuple(_date_mentions(query))
    suffixes = _extension_mentions(query, dates)
    formats = (
        Mention("formats", span, query[slice(*span)], values)
        for span, values in _format_mentions(query, [m.span for m in suffixes])
    )
    unique = {}
    for item in sorted(
        (*dates, *formats, *suffixes), key=lambda item: item.span
    ):
        key = (item.field, item.values or item.text.casefold())
        if first := unique.get(key):
            item = replace(
                first, repeated_spans=(*first.repeated_spans, item.span)
            )
        unique[key] = item
    return tuple(unique.values())


def condition_mentions(query):
    """Detect written operands for the planner to classify."""
    return all_condition_mentions(query)[:MAX_MENTION_SLOTS]
