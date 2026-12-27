"""Find written dates, formats and suffixes with their stored values."""

import re
import unicodedata
from calendar import monthrange
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from depositarai.api.conversation import cues
from depositarai.api.conversation.dates.calendar_masking import QUOTED_TITLE
from depositarai.api.conversation.dates.calendar_ranges import (
    english_date_mentions,
)
from depositarai.api.conversation.dates.civil_dates import (
    stated_date_literals,
    stated_years,
)
from depositarai.api.conversation.dates.time import durations
from depositarai.api.conversation.format_wording import (
    EXTENSION_LIST,
    FORMAT_WORD,
    LIST_SEPARATOR,
    MAX_FORMAT_CANDIDATES,
    STANDALONE_SUFFIX,
    SUFFIX_MEMBER,
    split_clauses,
    stated_formats,
)
from depositarai.api.conversation.wire.file_edits import format_word_values
from depositarai.conditions.predicates import date_bounds


@dataclass(frozen=True)
class Operand:
    """One written value. A date has two civil endpoints."""

    field: Literal["time", "formats", "extensions"]
    span: tuple[int, int]
    text: str
    values: tuple[str, ...] = ()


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


def bare_recent_spans(query: str):
    """Recognize 最近 and "recent" without a number of years or months.

    近十年 already says how recent the data must be, and 我最近在寫論文 tells
    about the user.
    """
    if durations(query):
        return
    text = _ENGLISH_NARRATIVE_RECENT.sub(
        lambda m: m[1].ljust(len(m[0])), query
    )
    text = _NARRATIVE_RECENT.sub(lambda m: " " * len(m[0]), text)
    yield from cues.bare_recency_spans(text)


def _civil_slot_values(bounds: tuple[int, int]):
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


def _date_mentions(query: str):
    english = dict(english_date_mentions(query))
    civil: dict[tuple[int, int], tuple[str, ...]] = {
        span: _civil_slot_values(bounds)
        for span, bounds in stated_date_literals(query)
    }
    starts = {start for start, _ in civil}
    for match, year in stated_years(query):
        # 氣候2024 is a year or a name, which the planner's role settles.
        if match.start() not in starts:
            civil[match.span()] = (
                (f"{year:04d}",) * 2 if match[0].isdigit() else ()
            )
    for span, values in civil.items():
        if not any(start <= span[0] < end for start, end in english):
            yield Operand("time", span, query[slice(*span)], values)
    for span, value in english.items():
        try:
            date_bounds(value)
        except ValueError:
            values = ()
        else:
            values = value, value
        yield Operand("time", span, query[slice(*span)], values)


def _format_mentions(query: str, suffix_spans: Sequence[tuple[int, int]]):
    """Reuse stated_formats for aliases and explicit quoted edits."""
    stated = stated_formats(query)
    if not stated:
        # Above its limit, that reader returns nothing.
        words = list(FORMAT_WORD.finditer(query))
        if len(words) > MAX_FORMAT_CANDIDATES:
            yield words[0].span(), ()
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
            if (
                values
                and set(values) <= active
                and _stands_alone(match.start(), match[0], quoted)
            ):
                yield (
                    (offset + match.start(), offset + match.end()),
                    tuple(sorted(values)),
                )
        offset += len(clause)


def _stands_alone(start: int, text: str, quoted: Sequence[re.Match[str]]):
    """Whether a file word is outside titles, or quoted by itself."""
    for title in quoted:
        if title.start() <= start < title.end():
            return title[0][1:-1].strip() == text and title[0][0] not in "《〈"
    return True


def _extension_mentions(query: str, dates: Sequence[Operand]):
    suffixes = {
        match.span(): match[0]
        for match in re.finditer(STANDALONE_SUFFIX.pattern, query, re.I)
        # .5 is a number.
        if not match[0].strip(". ").isdigit()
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
    quoted = tuple(QUOTED_TITLE.finditer(query))
    return [
        Operand(
            "extensions",
            span,
            query[slice(*span)],
            (value.lower().lstrip("."),),
        )
        for span, value in sorted(suffixes.items())
        if not any(item.span[0] <= span[0] < item.span[1] for item in dates)
        and _stands_alone(span[0], query[slice(*span)], quoted)
    ]


def _extension_members(values: str):
    start = 0
    while member := _EXTENSION_MEMBER.match(values, start):
        yield member.span()
        separator = _EXTENSION_SEPARATOR.match(values, member.end())
        if separator is None:
            break
        start = separator.end()


def _mixed_extension_members(
    listed: re.Match[str], suffixes: dict[tuple[int, int], str]
):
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


def written_operands(query: str):
    """Read every operand in written order, repeated ones too."""
    query = unicodedata.normalize("NFKC", query)
    dates = tuple(_date_mentions(query))
    suffixes = _extension_mentions(query, dates)
    formats = (
        Operand("formats", span, query[slice(*span)], values)
        for span, values in _format_mentions(query, [m.span for m in suffixes])
    )
    return sorted((*dates, *formats, *suffixes), key=lambda item: item.span)
