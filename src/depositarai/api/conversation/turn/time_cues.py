"""Read what the wording around a written period says about it."""

import re
from collections.abc import Sequence
from itertools import pairwise
from typing import Literal

from depositarai.api.conversation.dates.calendar_cache import _memoize_for_turn
from depositarai.api.conversation.dates.calendar_masking import (
    DATE_CLAUSE,
    QUOTED_TITLE,
    catalog_date_clause,
    same_clause,
)
from depositarai.api.conversation.dates.calendar_ranges import (
    PERIOD_REPLACEMENT,
    coverage_bound,
    excludes_period,
    stated_range_parts,
)
from depositarai.api.conversation.dates.civil_dates import (
    _RANGE_LINK,
    date_edit_text,
    stated_month_ranges,
)
from depositarai.api.conversation.format_wording import (
    excludes_formats,
    split_clauses,
)
from depositarai.conditions.predicates import date_bounds

from .file_polarity import UNNEEDED, file_polarity
from .operands import Operand
from .wording import refusal

# Joins two dates such as 2015年底到2019年初.
RANGE_LINK = re.compile(r"\s*(?:年\s*)?[初中底末]\s*[到至]\s*")
# Leads from a date to an earlier one: 2018 往回看到 2012.
BACK_LINK = re.compile(
    r"\s*[^\d.;。；]{0,12}?(?:往[前回]|回[溯推]|倒推"
    r"|\bback(?:wards?)?\s+(?:to|through|until)\b)[^\d.;。；]{0,8}",
    re.I,
)

# Adjacent cues can rule out a bare date without proving either endpoint.
_BOUND_CLAUSE = re.compile(rf"{DATE_CLAUSE.pattern}|\n", re.I)
_PERIOD_REPLACEMENT_PREFIX = re.compile(
    rf"^(?:{PERIOD_REPLACEMENT}|only|just)\b\s*", re.I
)
# In 改成2018年的資料就好, the words behind the date add nothing to it.
_NOTHING_ELSE = re.compile(
    r"\s*的?\s*(?:[資资]料|[數数][據据])?\s*(?:就(?:[好行]|可以))?[了吧]?"
    r"(?:\s+(?:data|only))?(?:,?\s+please)?[\s.!。]*",
    re.I,
)
_DATE_GAP = r"(?:\s|[年月]|\b(?:the|year)\b)*"
_BOUND_LIKE_PREFIX = re.compile(
    r"(?:(?<![找看查得收])到|至|(?<![來来出源])自|[從从]|截[至止]|早[於于]|晚[於于]|最早|最晚"
    r"|\b(?:to|till|by|(?:pre|post)[-–—]?|(?:earlier|later|newer|older)\s+than"
    r"|ending\s+in|(?:start|beginn)ing(?:\s+(?:on|in|from))?"
    r"|(?:starts?|started|begins?)\s+(?:on|in|from)|available\s+from"
    r"|since|after|before|until|through|as\s+(?:of|early\s+as|late\s+as))"
    r"(?:\s+(?:the\s+)?(?:start|beginning|end|close)\s+of)?"
    rf"){_DATE_GAP}$",
    re.I,
)
# A direction near the date leaves its role to the planner. Reading too many
# phrases as directions is safe: only a clear single year is overruled.
_BOUND_LIKE_SUFFIX = re.compile(
    rf"{_DATE_GAP}(?:[初底末]\s*)?(?:[前後后]|起|[-–—]\s*present\b|to\b)"
    r"|[^的]{0,12}?(?:[以之往][前後后來来降]|更[早晚新舊旧]|[開开]始"
    r"|[及至到]\s*(?:[現现]在|今|目前|[當当]前|最近|近[期年])"
    r"|[為为](?:止|起[點点])|迄今|未[來来])"
    r"|(?:[^\w\n,;]*\b(?:and|or|the|years?|all|any(?:thing)?|every(?:thing)?"
    r"|right|(?:ex|in)clusive)\b){0,4}[^\w\n,;]*\b(?:onwards?|forwards?"
    r"|earlier|later|older|newer|before|after|beyond|up|subsequent|following"
    r"|since|until|till|through)\b",
    re.I,
)
FROM_PREFIX = re.compile(rf"\bfrom{_DATE_GAP}$", re.I)
_FROM_CONTINUATION = re.compile(
    rf"{_DATE_GAP}\b(?:on|to|until|through)\b",
    re.I,
)
_COMPOUND_PERIOD_SUFFIX = re.compile(
    r"\s*(?:年\s*)?(?:前\s*(?:[後后半]|"
    r"[0-9零〇○一二三四五六七八九十百千兩两]+\s*(?:[個个]\s*)?[季月])"
    r"|[後后]半(?![導导])|之?前\s*(?:或|[還还]是)\s*之?[後后])"
)
_COMPOUND_PERIOD_PREFIX = re.compile(
    r"\bbefore\s+(?:and|or)\s+after\s*$", re.I
)


_BOUND_EDIT = re.compile(
    r"^(?:please\s+)?(?:change|move|set|shift|update|extend|push|advance)\s+(?:only\s+)?(?:the\s+)?"
    r"(?:(?:coverage|date|time)\s+)?(?:(?P<start>start|lower)|end|upper)"
    r"(?:\s+(?:date|bound|boundary))?\s+to\s+(?P<value>.+)"
    r"|^(?:請\s*)?(?:只\s*)?(?:把|將|将)?\s*(?:涵蓋|覆蓋|期間|時間)?"
    r"(?:(?P<first>起始|[開开]始|起[點点]|下限)|[結结]束|[終终][止點点]|上限)(?:日期|日|[時时][間间])?"
    r"\s*(?:改[到成為为]|[挪移]到|[調调]整[到成為为]|[設设][為为]|延[到至])\s*(?P<literal>.+)"
    r"|^(?:let|have)\s+(?:the\s+)?(?:coverage|range|period)\s+"
    r"(?:(?P<begin>begin|start)|end)\s+(?:in|at)\s+(?P<year>.+)",
    re.I,
)


_NEW_COVERAGE_CLAUSE = re.compile(
    r"(?:[，,;；]|\band\b|並且?|以及)\s*"
    r"(?=(?:(?:show|use|keep)\s+)?coverage\b|涵[蓋盖]|覆[蓋盖])",
    re.I,
)


def _without_file_prefix(before: str):
    prefix, *rest = _NEW_COVERAGE_CLAUSE.split(before)
    if rest and excludes_formats(prefix):
        return rest[-1]
    return before


_LOCAL_EXCLUSION = re.compile(
    r"\b(?:minus|other\s+than)\s+(?:the\s+)?"
    r"(?:(?:interval|span|period)\s+)?$|除[開开]\s*$",
    re.I,
)


def _excludes_range(before: str, after: str):
    before = _without_file_prefix(before)
    return excludes_period(before, after) or bool(
        _LOCAL_EXCLUSION.search(before)
    )


def range_operands(text: str, dates: Sequence[Operand]):
    """Give a written range one number, so that it needs only one role."""
    ranges = written_ranges(text, dates)
    chains = [[item] for item in dates[:1]]
    for first, last in pairwise(dates):
        between = text[first.span[1] : last.span[0]]
        linked = (first.span, last.span) in ranges
        if linked or _joined(first, between, last):
            chains[-1].append(last)
        else:
            chains.append([last])
    for first, *rest in chains:
        if rest:
            span = first.span[0], rest[-1].span[1]
            values = _envelope((first, *rest))
            yield Operand("time", span, text[slice(*span)], values)


def _joined(first: Operand, between: str, last: Operand):
    """Whether the words between two dates make them one period."""
    if not (first.values and last.values):
        return False
    starts = [date_bounds(item.values[0])[0] for item in (first, last)]
    expanded = [item.values[0] != item.values[1] for item in (first, last)]
    # A descending year and quarter can have separate exclusion roles.
    if starts[0] > starts[1] and not all(expanded):
        # "2015 report on back pain, 2019" does not go back.
        return bool(
            RANGE_LINK.fullmatch(between) or BACK_LINK.fullmatch(between)
        )
    # The civil range reader sees only the year of a quarter or a half-year.
    linked = any(expanded) and _RANGE_LINK.fullmatch(between)
    return bool(linked or RANGE_LINK.fullmatch(between))


def _envelope(dates: Sequence[Operand]):
    """Let the last date set the end unless the chain goes back in time."""
    starts = [date_bounds(item.values[0])[0] for item in dates]
    first = dates[starts.index(min(starts))]
    last = dates[-1]
    if date_bounds(last.values[1])[1] < max(starts):
        last = max(dates, key=lambda item: date_bounds(item.values[1])[1])
    return first.values[0], last.values[1]


def written_ranges(query: str, dates: Sequence[Operand]):
    """Return the pairs of dates that the shared readers take as a range."""
    pairs = set()
    for index, (first, last) in enumerate(pairwise(dates)):
        if not (first.values and last.values):
            continue
        start = dates[index - 1].span[1] if index else 0
        tail = dates[index + 2 :]
        end = tail[0].span[0] if tail else len(query)
        if _written_range(query[start:end], first, last):
            pairs.add((first.span, last.span))
    return pairs


def _written_range(text: str, first: Operand, last: Operand):
    days = date_bounds(first.values[0])[0], date_bounds(last.values[1])[1]
    return any(
        days == (date_bounds(bounds[0])[0], date_bounds(bounds[1])[1])
        for _, _, bounds in stated_range_parts(text)
        if bounds
    ) or days in stated_month_ranges(text)


def replaces_period(before: str):
    """Whether 改成 or "change it to" leads to the date."""
    named = _PERIOD_REPLACEMENT_PREFIX.sub("", date_edit_text(before))
    return bool(before) and not named


def asks_only_for_period(before: str, after: str):
    """Whether the whole message asks for the date and says nothing else.

    In 只要2018年，取消就好 the last words take the year away.
    """
    before = before.rstrip()
    return (
        before[-1:].isalnum()
        and replaces_period(before)
        and bool(_NOTHING_ELSE.fullmatch(after))
    )


def near_time_bound(query: str, mention: Operand):
    start, end = mention.span
    before = date_edit_text(_BOUND_CLAUSE.split(query[:start])[-1].strip())
    before = _PERIOD_REPLACEMENT_PREFIX.sub("", before, count=1)
    after = query[end:]
    # 從 2019 年的資料裡找 names the data of one year.
    if re.match(r"\s*的", after):
        before = re.sub(r"[從从自]\s*$", "", before)
    return bool(
        _BOUND_LIKE_PREFIX.search(before)
        or _BOUND_LIKE_SUFFIX.match(after)
        or FROM_PREFIX.search(before)
        and _FROM_CONTINUATION.match(after)
    )


Guard = Literal[
    "topic", "exclude", "ambiguous", "from", "until", "start", "end"
]


def time_guard(query: str, mention: Operand) -> Guard | None:
    """Return what the wording settles about a date, or None."""
    start, end = mention.span
    before, after = query[:start], query[end:]
    if catalog_date_clause(before, after) or any(
        match.start() <= start
        and end <= match.end()
        and match[0][1:-1].strip() != mention.text
        for match in QUOTED_TITLE.finditer(query)
    ):
        return "topic"
    if _excluded_date(query, mention):
        return "exclude"
    if _COMPOUND_PERIOD_PREFIX.search(before) or _COMPOUND_PERIOD_SUFFIX.match(
        after
    ):
        return "ambiguous"
    if bound := coverage_bound(before, after):
        return bound
    clause = mention.text.join(same_clause(before, after))
    if edit := _BOUND_EDIT.fullmatch(clause.strip(" .!?。")):
        return (
            "start"
            if edit["start"] or edit["first"] or edit["begin"]
            else "end"
        )
    return None


@_memoize_for_turn
def _excluded_ranges(query: str):
    """Read the excluded ranges of a turn once, for every date in it."""
    return tuple(
        (clause, bounds)
        for clause in list(split_clauses(query))[::2]
        for before, after, bounds in stated_range_parts(clause)
        if bounds and _excludes_range(before, after)
    )


def _excluded_date(query: str, mention: Operand):
    start, end = mention.span
    before, after = around = query[:start], query[end:]
    # A date that is not necessary is not needed either.
    unneeded = re.sub(UNNEEDED, "not needed", after, flags=re.I)
    if (
        excludes_period(*around)
        or file_polarity(before, unneeded) == "exclude"
        or refusal(*around) == "exclude"
    ):
        return True
    return any(
        mention.text in clause
        and any(value in mention.values for value in bounds)
        for clause, bounds in _excluded_ranges(query)
    )
