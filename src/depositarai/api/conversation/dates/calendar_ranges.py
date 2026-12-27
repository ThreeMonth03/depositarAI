"""Parse month and range wording and construct civil intervals."""

import re
from collections.abc import Sequence

from depositarai.catalog.names import one_of, read_names, word_key
from depositarai.conditions.predicates import date_bounds

from .calendar_cache import _memoize_for_turn
from .calendar_masking import (
    DATE_CLAUSE,
    TOKEN_START,
    mask_parenthetical_breaks,
    without_quoted_titles,
    without_titles,
)
from .civil_dates import (
    _COVERAGE_LINK,
    _linked_date_pairs,
    _stated_range_bounds,
)


def _date_text(value: str):
    year, *parts = value.split("-")
    # Four digits distinguish a civil year from an unmarked short year.
    rest = [f"{int(part)} {unit}" for part, unit in zip(parts, "月日")]
    return " ".join([f"{year} 年", *rest])


def range_text(start: str, end: str):
    """A range of two checked dates, or one date, as a reply shows it."""
    for value in (start, end):
        date_bounds(value)
    if start == end:
        return _date_text(start)
    if len(start) == len(end) == 4:
        return f"{start}～{end} 年"
    return f"{_date_text(start)}～{_date_text(end)}"


def excluded_range_label(bounds: tuple[None, str] | tuple[str, str | None]):
    if bounds[0] is None:
        return f"排除 {_date_text(bounds[1])}以前"
    start, end = bounds
    if end:
        return f"排除 {range_text(start, end)}"
    return f"排除 {_date_text(start)}起"


_CONTRAST = re.compile(r"\bbut\b|但是?", re.I)
_RANGE_CLAUSE_BREAK = re.compile(
    rf"{DATE_CLAUSE.pattern}|{_CONTRAST.pattern}", re.I
)
_RANGE_TAIL_JOIN = re.compile(
    r"[且並并和跟與与]|以及|同時|同时|\b(?:and|or|plus|also)\b", re.I
)
_NOT = r"not(?!\s+(?:before|after|later|earlier|only|just)\b)"
_RANGE_EXCLUSION_PREFIX = re.compile(
    r"\b(?:exclud(?:e|es|ing)|except|omit(?:ting)?|skip(?:ping)?|without|"
    r"ignor(?:e|ing)|never|nothing(?!\s+(?:but|before|after)\b)|"
    r"(?:leave|leaving|filter|filtering|rule)\s+out|remove|drop|avoid|outside|"
    rf"(?:do not|don['’]t|{_NOT})"
    r"(?!\s+(?:only|just)\b))\b"
    r"|排除|剔除|略[過过]|跳[過过]|排掉|避[開开]|不要(?!只)|不[計计]|"
    r"不(?:含|包括|包含|納入|收錄|列入|需要|用|必)|[無无毋][需須须]"
    r"|扣[掉除]|忽略|[沒没]有?要(?!求)"
    # These negate the date only directly before it.
    r"|(?<!是)(?:不(?:是|想)?\s*(?:[看找查]|搜[尋寻索])|不是|非)\s*$"
    r"|\b(?:no|(?:apart|aside)\s+from"
    r"|no\s+(?:data(?:sets?)?|records?|results?)\s+(?:from|in|between|of|for))"
    r"(?:\s+the)?\s*$",
    re.I,
)
_RANGE_EXCLUSION_SUFFIX = re.compile(
    r"\b(?:excluded|omitted|skipped|(?:left|filtered)\s+out|"
    r"not\s+(?:be\s+)?(?:included|counted|needed|wanted|covered)|"
    r"(?:leave|keep)\s+(?:it|(?:that|this|the)\s+(?:period|range))\s+out)\b"
    r"|(?:is|are)(?:n['’]t|\s+not)\s+(?:what|the\s+ones?)\b[^,;]*"
    r"|以外|之外|除外|(?:(?:排除|剔除)掉?|[去拿扣]掉|略[過过]|跳[過过]|避[開开]|"
    r"不要(?!只)|不需要|不[計计算]|"
    r"不(?:含|包括|包含|(?:用|必|需要)?(?:納入|收錄|列入|計入))"
    r"|(?:無須|無需)納入)\s*[吧呢]?\s*$",
    re.I,
)


def _range_clause_text(text: str):
    return mask_parenthetical_breaks(
        without_quoted_titles(without_titles(text)), _RANGE_CLAUSE_BREAK
    )


def excludes_period(before: str, after: str):
    """Read negation of the period within its own clause."""
    before = _RANGE_CLAUSE_BREAK.split(_range_clause_text(before))[-1]
    after = _RANGE_CLAUSE_BREAK.split(_range_clause_text(after), maxsplit=1)[0]
    before = re.split(
        r"\band\s+(?=(?:use|set|keep|include|limit|change|show|find|list)\b)",
        before,
        flags=re.I,
    )[-1]
    after = _RANGE_TAIL_JOIN.split(after, maxsplit=1)[0]
    # 2022年除了台北以外 excludes the place.
    other = re.search(r"除了|\b(?:except|other than)\b", after, re.I)
    return bool(
        _RANGE_EXCLUSION_PREFIX.search(before)
        or not other
        and _RANGE_EXCLUSION_SUFFIX.search(after)
    )


def stated_range_parts(query: str):
    """Yield each literal civil range with the wording before and after it."""
    text, _ = english_month_text(query)
    masked = without_titles(text)
    for first, last in _linked_date_pairs(masked, _COVERAGE_LINK):
        before, after = text[: first.start()], text[last.end() :]
        connector = masked[first.end() : last.start()]
        if connector.strip().casefold() == "and" and not re.search(
            r"\bbetween\s*$", before, re.I
        ):
            continue
        yield before, after, _stated_range_bounds(masked, first, last)


OPEN_TIME_PREFIX = re.compile(
    r"(?:從|从|自|(?P<upper>截至|截止[至於于]|早[於于]|"
    r"不[能可要得]?晚[於于])|晚[於于])\s*"
    r"|(?P<lower>不[能可要得]?早[於于]|\b(?:after|since|not?\s+earlier\s+than|"
    r"(?:not|nothing)\s+before|(?:start|beginn)ing\s+(?:in|on|from))\b)\s*"
    r"|\b(?:(?P<earlier>before|as\s+of|(?P<inclusive_upper>"
    r"until|up\s+to|not?\s+later\s+than|(?:not|nothing)\s+after))"
    r"|from|starting(?: on)?)\s+",
    re.I,
)
# "After 2018 and before 2021" has one word before each date.
_NO_DATE = r"(?!\s+(?:the\s+)?(?:[a-z]+\s+)?\d)"
OPEN_BOUND_SUFFIX = (
    r"\s*(?:[(（]含[^()（）]{0,4}[)）]\s*)?(?:(?P<year_bound>"
    r"(?P<upper>以前|之前|底?[為为]止|底?止(?=的|\W|$)"
    rf"|\b(?:or|and)\s+(?:earlier|before{_NO_DATE})\b)"
    rf"|以[後后]|之[後后]|\b(?:or|and)\s+(?:later|after{_NO_DATE})\b)"
    r"|(?P<earlier>前)|"
    r"至今|迄今|起|開始|开始|[後后]|\bonwards?\b)的?"
)
_BOUND_BEFORE_DATE = re.compile(rf"(?:{OPEN_TIME_PREFIX.pattern})$", re.I)
_BOUND_AFTER_DATE = re.compile(OPEN_BOUND_SUFFIX, re.I)
_LABEL = re.compile(rf"{TOKEN_START}[^\W\d_]+:\s*$")


def upper_bound(word: re.Match[str]):
    return bool(word["upper"] or word["earlier"])


def bound_label(before: str):
    """Read a single bound word followed by a colon at a token edge."""
    if not (label := _LABEL.search(before)):
        return None
    # The ordinary bound reader already distinguishes the two ends.
    return _BOUND_BEFORE_DATE.fullmatch(
        before.rstrip()[:-1] + " ", label.start()
    )


def open_bound_parts(before: str, after: str):
    """Return one-ended date markers immediately before and after a date."""
    return _BOUND_BEFORE_DATE.search(before), _BOUND_AFTER_DATE.match(after)


_COVERAGE_UPPER = re.compile(
    r"\b(?:on or before|through|ending\s+(?:in|on)"
    r"|(?:through|until|by|up\s+to)\s+the\s+end\s+of|up\s+to\s+and\s+including)\s*$|(?:截止|直|最晚)[到至]?\s*$",
    re.I,
)


def coverage_bound(before: str, after: str):
    """Read the direction of an explicit open coverage bound."""
    prefix, suffix = open_bound_parts(before, after)
    if suffix and suffix[0].strip() not in {"至今", "迄今"}:
        return "until" if upper_bound(suffix) else "from"
    if prefix and upper_bound(prefix) or _COVERAGE_UPPER.search(before):
        return "until"
    if prefix and prefix["lower"]:
        return "from"
    return None


_ENGLISH_MONTHS = {
    word_key(name): int(value)
    for name, (value,) in read_names(
        "month",
        {str(n) for n in range(1, 13)},
    )["names"].items()
}
_MONTH_WORD = rf"(?<![a-z]){one_of(_ENGLISH_MONTHS)}(?![a-z])"
_MONTH_YEAR = r"[0-9]{4}(?![0-9])"
_ENGLISH_MONTH_RANGE = re.compile(
    rf"(?P<first>{_MONTH_WORD})(?:\s+(?P<first_year>{_MONTH_YEAR}))?\s*"
    rf"(?:\b(?:through|to|until)\b|[-–—])\s*"
    rf"(?P<last>{_MONTH_WORD})(?:\s+(?P<last_year>{_MONTH_YEAR}))?"
    r"(?!\s+[0-9])",
    re.I,
)
# Without an installed name, "January 2020" reads like "Foobar 2020".
# A topic word beside a year cannot tell us that a month file is missing.
_ENGLISH_MONTH_DATE = re.compile(
    rf"(?P<month>{_MONTH_WORD})\s+(?P<year>{_MONTH_YEAR})", re.I
)
_ENGLISH_DAY_DATE = re.compile(
    rf"(?<![\w/-])(?:(?P<day>[0-9]{{1,2}})\s+(?P<month>{_MONTH_WORD})"
    rf"|(?P<leading>{_MONTH_WORD})\s+(?P<last_day>[0-9]{{1,2}}),?)"
    rf"\s+(?P<year>{_MONTH_YEAR})",
    re.I,
)
_ENGLISH_YEAR_ENDPOINT = rf"(?<![\w/-]){_MONTH_YEAR}(?![\w/-])"
_ENGLISH_RANGE_CONNECTOR = r"\s+(?:through|to|until)\s+|\s*[–—]\s*"
_ENGLISH_MIXED_RANGE = re.compile(
    rf"(?P<first>{_MONTH_WORD}\s+{_ENGLISH_YEAR_ENDPOINT}|{_ENGLISH_YEAR_ENDPOINT})"
    rf"(?:{_ENGLISH_RANGE_CONNECTOR})"
    rf"(?P<last>{_ENGLISH_YEAR_ENDPOINT}|{_MONTH_WORD}\s+{_ENGLISH_YEAR_ENDPOINT})",
    re.I,
)
_ENGLISH_DATE_QUOTES = re.compile(
    r"""「[^」]*」|『[^』]*』|“[^”]*”|"[^"]*"|‘[^’]*’|(?<!\w)'[^']*'(?!\w)"""
)
_OPEN_ENGLISH_MONTH = re.compile(
    r"\b(?:not|except|excluding|before|after|since|until|earlier|later|"
    r"updated|published|clear|remove)\b",
    re.I,
)


def _month_matches(pattern: re.Pattern[str], query: str):
    for match in pattern.finditer(query):
        if all(
            word_key(word) in _ENGLISH_MONTHS
            for word in match.groups()
            if word and not word.rstrip(",").isdecimal()
        ):
            yield match


def _english_month_value(month: str, year: str):
    return f"{year}-{_ENGLISH_MONTHS[word_key(month)]:02d}"


def _english_day_value(match: re.Match[str]):
    month = _english_month_value(
        match["month"] or match["leading"], match["year"]
    )
    day = match["day"] or match["last_day"]
    return f"{month}-{int(day):02d}"


def english_date_mentions(query: str):
    """Read English month/day dates without replacing their written spans."""
    used = []
    for match in _month_matches(_ENGLISH_DAY_DATE, query):
        yield match.span(), _english_day_value(match)
        used.append(match.span())
    for match in _month_matches(_ENGLISH_MONTH_RANGE, query):
        yield from _english_range_mentions(match, used)
        used.append(match.span())
    for match in _month_matches(_ENGLISH_MONTH_DATE, query):
        if not _within_any(match.start(), used):
            yield match.span(), _english_month_value(*match.groups())


def _english_range_mentions(
    match: re.Match[str], used: Sequence[tuple[int, int]]
):
    first = match["first_year"] or match["last_year"]
    if first is None:
        return
    last = match["last_year"] or first
    for side, year in (("first", first), ("last", last)):
        start = match.start(side)
        if _within_any(start, used):
            continue
        end = match.end(side + "_year")
        span = start, match.end(side) if end == -1 else end
        yield span, _english_month_value(match[side], year)


def _within_any(position: int, spans: Sequence[tuple[int, int]]):
    return any(start <= position < end for start, end in spans)


def _english_mixed_endpoint(text: str):
    parts = text.split()
    if len(parts) == 1:
        return f"{text}年"
    if word_key(parts[0]) in _ENGLISH_MONTHS:
        return _english_month_value(*parts)
    return None


@_memoize_for_turn
def english_month_text(query: str) -> tuple[str, tuple[str, str] | None]:
    """Give explicit English dates the same tokens as numeric dates."""
    unquoted = _ENGLISH_DATE_QUOTES.sub(
        lambda match: " " * len(match[0]), without_titles(query)
    )
    if days := list(_month_matches(_ENGLISH_DAY_DATE, unquoted)):
        for match in reversed(days):
            literal = _english_day_value(match)
            query = query[: match.start()] + literal + query[match.end() :]
        return english_month_text(query)
    edits, ranges = [], []
    for match in _month_matches(_ENGLISH_MONTH_RANGE, unquoted):
        first = match["first_year"] or match["last_year"]
        last = match["last_year"] or first
        if first:
            low = _english_month_value(match["first"], first)
            high = _english_month_value(match["last"], last)
            edits.append((*match.span(), f"{low} 到 {high}"))
            ranges.append((low, high))
    edits.extend(_english_mixed_edits(unquoted))
    for match in _month_matches(_ENGLISH_MONTH_DATE, unquoted):
        if not any(start <= match.start() < end for start, end, _ in edits):
            edits.append(
                (*match.span(), _english_month_value(*match.groups()))
            )
    for start, end, value in sorted(edits, reverse=True):
        query = query[:start] + value + query[end:]
    if (
        len(ranges) == 1
        and len(edits) == 1
        and not _OPEN_ENGLISH_MONTH.search(unquoted)
    ):
        return query, ranges[0]
    return query, None


def _mark_year(value: str):
    return value + "年" if len(value) == 4 else value


def _english_mixed_edits(text: str):
    open_period = _OPEN_ENGLISH_MONTH.search(text)
    for match in _ENGLISH_MIXED_RANGE.finditer(text):
        first, last = match.groups()
        low, high = map(_english_mixed_endpoint, (first, last))
        if not low or not high:
            continue
        mixed = first.isdigit() != last.isdigit()
        before, after = text[: match.start()], text[match.end() :]
        if (
            low[:4] > high[:4]
            and _RANGE_EXCLUSION_PREFIX.search(after)
            and not excludes_period(before, after)
        ):
            low, high = _mark_year(low), _mark_year(high)
            yield (*match.span(), f"{low} 到 {high}")
        elif (mixed and not open_period) or (
            (mixed or first.isdigit())
            and low[:4] > high[:4]
            and excludes_period(before, after)
        ):
            yield (*match.span(), f"{low} 到 {high}")


_PERIOD_EDIT_NAME = r"(?:coverage|(?:date\s+|time\s+)?range|period)"
PERIOD_REPLACEMENT = (
    r"(?:please\s+)?(?:change|switch|set|limit)\s+"
    rf"(?:(?:it|(?:the\s+)?{_PERIOD_EDIT_NAME})"
    r"\s+)?to"
)
