"""Read closed-vocabulary operands and recency wording."""

import re
import unicodedata
from calendar import monthrange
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
    STANDALONE_SUFFIX,
    split_clauses,
    stated_formats,
)
from .mention_slots import Mention
from .time import durations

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


def _format_mentions(query):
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
    offset = 0
    for clause in split_clauses(masked):
        quoted = tuple(QUOTED_TITLE.finditer(clause))
        active = stated_formats(clause) if quoted else stated
        for match in FORMAT_WORD.finditer(clause):
            values = sorted(active.intersection(format_word_values(match[0])))
            if values and _valid_file_span(match, quoted):
                yield (
                    (offset + match.start(), offset + match.end()),
                    tuple(values),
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


def condition_mentions(query):
    """Detect written operands for the planner to classify."""
    query = unicodedata.normalize("NFKC", query)
    dates = tuple(_date_mentions(query))
    formats = (
        Mention("formats", span, query[slice(*span)], values)
        for span, values in _format_mentions(query)
    )
    suffixes = (
        Mention("extensions", match.span(), match[0], (match[0][1:].lower(),))
        for match in re.finditer(STANDALONE_SUFFIX.pattern, query, re.I)
        if not any(
            item.span[0] <= match.start() < item.span[1] for item in dates
        )
    )
    return tuple(
        sorted((*dates, *formats, *suffixes), key=lambda item: item.span)
    )
