"""Parse month and range wording and construct civil intervals."""

import re
from datetime import date

from search.planning.predicates import date_bounds

from .calendar_cache import _memoize_for_turn
from .calendar_eras import _NUMBER, number
from .calendar_masking import (
    DATE_CLAUSE,
    without_quoted_titles,
    without_titles,
)
from .civil_dates import (
    _COMPACT_MONTH_RANGE,
    _COVERAGE_LINK,
    _DATE,
    _RANGE_LINK,
    _SEASONS,
    _SHARED_YEAR_MONTH,
    _YEAR_PART,
    _dated_iso,
    _linked_date_pairs,
    _normalize_civil_matches,
    _stated_range_bounds,
    date_edit_text,
    stated_coverage_dates,
    stated_month_ranges,
    stated_years,
)


def _date_text(value):
    year, *parts = value.split("-")
    # Four digits distinguish a civil year from an unmarked short year.
    rest = [f"{int(part)} {unit}" for part, unit in zip(parts, "月日")]
    return " ".join([f"{year} 年", *rest])


def range_text(start, end):
    """A range of two checked dates, or one date, as a reply shows it."""
    for value in (start, end):
        date_bounds(value)
    if start == end:
        return _date_text(start)
    if len(start) == len(end) == 4:
        return f"{start}～{end} 年"
    return f"{_date_text(start)}～{_date_text(end)}"


def reversed_range_message(start, end):
    """Ask whether the user meant start～end; both are checked dates."""
    return (
        f"要搜尋 {range_text(start, end)}嗎？請回覆「是」，或輸入另一段期間。"
    )


def excluded_range_label(bounds):
    start, end = bounds
    if start and end:
        return f"排除 {range_text(start, end)}"
    if start:
        return f"排除 {_date_text(start)}起"
    return f"排除 {_date_text(end)}以前"


_RANGE_CLAUSE_BREAK = re.compile(rf"{DATE_CLAUSE.pattern}|\bbut\b|但是?", re.I)
_PARENTHETICAL = re.compile(r"\([^()]*\)|（[^（）]*）")
_RANGE_TAIL_JOIN = re.compile(
    r"[且並并和跟與与]|以及|同時|同时|\b(?:and|or|plus|also)\b", re.I
)
_RANGE_EXCLUSION_PREFIX = re.compile(
    r"\b(?:exclud(?:e|es|ing)|except|omit(?:ting)?|skip(?:ping)?|without|"
    r"(?:leave|leaving|filter|filtering|rule)\s+out|remove|drop|avoid|outside|"
    r"(?:do not|don['’]t|not(?!\s+(?:before|after)\b))(?!\s+only\b))\b"
    r"|排除|剔除|略[過过]|跳[過过]|排掉|避[開开]|不要(?!只)|不[計计]|"
    r"不(?:含|包括|包含|納入|收錄|列入|需要|用|必)|[無无毋][需須须]",
    re.I,
)
_RANGE_EXCLUSION_SUFFIX = re.compile(
    r"\b(?:excluded|omitted|skipped|(?:left|filtered)\s+out|"
    r"not\s+(?:be\s+)?(?:included|counted|needed|wanted|covered)|"
    r"(?:leave|keep)\s+(?:it|(?:that|this|the)\s+(?:period|range))\s+out)\b"
    r"|以外|之外|除外|(?:排除|剔除|略[過过]|跳[過过]|避[開开]|"
    r"不要(?!只)|不[計计]|"
    r"不(?:含|包括|包含|(?:用|必|需要)?(?:納入|收錄|列入|計入))"
    r"|(?:無須|無需)納入)\s*[吧呢]?\s*$",
    re.I,
)


def _range_clause_text(text):
    return _PARENTHETICAL.sub(
        lambda match: _RANGE_CLAUSE_BREAK.sub(" ", match[0]),
        without_quoted_titles(without_titles(text)),
    )


def excludes_period(before, after):
    """Read negation of the period within its own clause."""
    before = _RANGE_CLAUSE_BREAK.split(_range_clause_text(before))[-1]
    after = _RANGE_CLAUSE_BREAK.split(_range_clause_text(after), maxsplit=1)[0]
    before = re.split(
        r"\band\s+(?=(?:use|set|keep|include|limit|change|show|find|list)\b)",
        before,
        flags=re.I,
    )[-1]
    after = _RANGE_TAIL_JOIN.split(after, maxsplit=1)[0]
    return bool(
        _RANGE_EXCLUSION_PREFIX.search(before)
        or _RANGE_EXCLUSION_SUFFIX.search(after)
    )


def stated_range_parts(query):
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
    r"(?:從|从|自|(?P<upper>截至|截止[至於于]|早[於于]|不晚[於于])|晚[於于])\s*"
    r"|(?P<lower>不早[於于]|\b(?:after|since|no\s+earlier\s+than|not\s+before)\b)\s*"
    r"|\b(?:(?P<earlier>before|as\s+of|(?P<inclusive_upper>"
    r"until|up\s+to|no\s+later\s+than|not\s+after))|from|starting(?: on)?)\s+",
    re.I,
)
OPEN_BOUND_SUFFIX = (
    r"\s*(?:(?P<year_bound>"
    r"(?P<upper>以前|之前|[為为]止|\b(?:or|and)\s+(?:earlier|before)\b)"
    r"|以[後后]|之[後后]|\b(?:or|and)\s+(?:later|after)\b)"
    r"|(?P<earlier>前)|"
    r"至今|迄今|起|開始|开始|[後后]|\bonwards?\b)的?"
)
_BOUND_BEFORE_DATE = re.compile(rf"(?:{OPEN_TIME_PREFIX.pattern})$", re.I)
_BOUND_AFTER_DATE = re.compile(OPEN_BOUND_SUFFIX, re.I)


def upper_bound(word):
    return bool(word["upper"] or word["earlier"])


def open_bound_parts(before, after):
    """Return one-ended date markers immediately before and after a date."""
    return _BOUND_BEFORE_DATE.search(before), _BOUND_AFTER_DATE.match(after)


_COVERAGE_UPPER = re.compile(
    r"\b(?:on or before|through)\s*$|截止\s*$",
    re.I,
)


def coverage_bound(before, after):
    """Read an explicit open coverage bound and year-end precision."""
    prefix, suffix = open_bound_parts(before, after)
    if suffix and suffix[0].strip() not in {"至今", "迄今"}:
        return upper_bound(suffix), False
    year_end = bool(re.match(r"\s*年?[底末]", after))
    if prefix and upper_bound(prefix) or _COVERAGE_UPPER.search(before):
        return True, year_end
    if prefix and prefix["lower"]:
        return False, False
    return None


def excluded_open_bound(query):
    """Read an explicitly excluded one-ended civil period outside titles."""
    text = without_quoted_titles(without_titles(query))
    dates = list(stated_coverage_dates(text))
    if len(dates) != 1:
        return None
    ((match, _),) = dates
    before, after = text[: match.start()], text[match.end() :]
    prefix, suffix = open_bound_parts(before, after)
    if suffix:
        after = after[suffix.end() :]
    if (bound := suffix or prefix) and excludes_period(before, after):
        _, (value,), _ = _normalize_civil_matches(text, (match,))
        return (None, value) if upper_bound(bound) else (value, None)
    return None


_MONTH_NAMES = (
    "january february march april may june july august september "
    "october november december"
)
_ENGLISH_MONTHS = {name: n for n, name in enumerate(_MONTH_NAMES.split(), 1)}
_MONTH_WORD = r"(?<![a-z])(?:" + "|".join(_ENGLISH_MONTHS) + r")(?![a-z])"
_MONTH_YEAR = r"[0-9]{4}(?![0-9])"
_ENGLISH_MONTH_RANGE = re.compile(
    rf"(?P<first>{_MONTH_WORD})(?:\s+(?P<first_year>{_MONTH_YEAR}))?\s*"
    rf"(?:\b(?:through|to|until)\b|[-–—])\s*"
    rf"(?P<last>{_MONTH_WORD})(?:\s+(?P<last_year>{_MONTH_YEAR}))?"
    r"(?!\s+[0-9])",
    re.I,
)
_ENGLISH_MONTH_DATE = re.compile(
    rf"(?P<month>{_MONTH_WORD})\s+(?P<year>{_MONTH_YEAR})", re.I
)
_ENGLISH_DAY_DATE = re.compile(
    rf"(?<![\w/-])(?P<day>[0-9]{{1,2}})\s+"
    rf"(?P<month>{_MONTH_WORD})\s+(?P<year>{_MONTH_YEAR})",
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


def _english_month_value(month, year):
    return f"{year}-{_ENGLISH_MONTHS[month.lower()]:02d}"


def english_date_mentions(query):
    """Read English month/day dates without replacing their written spans."""
    used = []
    for match in _ENGLISH_DAY_DATE.finditer(query):
        value = _english_month_value(match["month"], match["year"])
        yield match.span(), f"{value}-{int(match['day']):02d}"
        used.append(match.span())
    for match in _ENGLISH_MONTH_RANGE.finditer(query):
        yield from _english_range_mentions(match, used)
        used.append(match.span())
    for match in _ENGLISH_MONTH_DATE.finditer(query):
        if not _within_any(match.start(), used):
            yield match.span(), _english_month_value(*match.groups())


def _english_range_mentions(match, used):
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


def _within_any(position, spans):
    return any(start <= position < end for start, end in spans)


def _english_mixed_endpoint(text):
    parts = text.split()
    return _english_month_value(*parts) if len(parts) == 2 else f"{text}年"


@_memoize_for_turn
def english_month_text(query: str) -> tuple[str, tuple[str, str] | None]:
    """Give explicit English dates the same tokens as numeric dates."""
    unquoted = _ENGLISH_DATE_QUOTES.sub(
        lambda match: " " * len(match[0]), without_titles(query)
    )
    if days := list(_ENGLISH_DAY_DATE.finditer(unquoted)):
        for match in reversed(days):
            month = _english_month_value(match["month"], match["year"])
            literal = f"{month}-{int(match['day']):02d}"
            query = query[: match.start()] + literal + query[match.end() :]
        return english_month_text(query)
    edits, ranges = [], []
    for match in _ENGLISH_MONTH_RANGE.finditer(unquoted):
        first = match["first_year"] or match["last_year"]
        last = match["last_year"] or first
        if first:
            low = _english_month_value(match["first"], first)
            high = _english_month_value(match["last"], last)
            edits.append((*match.span(), f"{low} 到 {high}"))
            ranges.append((low, high))
    edits.extend(_english_mixed_edits(unquoted))
    for match in _ENGLISH_MONTH_DATE.finditer(unquoted):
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


def _english_mixed_edits(text):
    open_period = _OPEN_ENGLISH_MONTH.search(text)
    for match in _ENGLISH_MIXED_RANGE.finditer(text):
        first, last = match.groups()
        low, high = map(_english_mixed_endpoint, (first, last))
        mixed = first.isdigit() != last.isdigit()
        before, after = text[: match.start()], text[match.end() :]
        if (
            low[:4] > high[:4]
            and _RANGE_EXCLUSION_PREFIX.search(after)
            and not excludes_period(before, after)
        ):
            low, high = (v + "年" if len(v) == 4 else v for v in (low, high))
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
_PERIOD_EDIT_PREFIX = re.compile(
    rf"^(?:{PERIOD_REPLACEMENT}\s+)?"
    rf"(?:(?:the\s+)?{_PERIOD_EDIT_NAME}\s+)?"
    r"(?:(?:從|从)\s*|from\s+)?"
    r"(?:(?:期間|期间|時間|时间|日期)\s*)?"
    r"(?:(?:改[成為为]|限(?:定|於|于)?)\s*)?"
    r"(?:(?:同一?年|[該该那]一?年)\s*)?",
    re.I,
)
_PERIOD_EDIT_SUFFIX = re.compile(
    r"\s*(?:的?\s*[資资]料(?:集)?|\b(?:data|datasets?))$", re.I
)


def _period_edit_text(query):
    text = _PERIOD_EDIT_PREFIX.sub("", date_edit_text(query), count=1)
    return _PERIOD_EDIT_SUFFIX.sub("", text).strip()


_MONTH_EDIT_RANGE = re.compile(
    rf"(?P<first>{_NUMBER})\s*月(?:份)?{_SHARED_YEAR_MONTH.pattern}"
)


_SEASON = re.compile(
    r"([春夏秋冬])(?:天|季)?|(spring|summer|autumn|fall|winter)", re.I
)
_SEASON_LINK = re.compile(
    rf"{_RANGE_LINK.pattern}|\s*\b(?:to|through|until)\b\s*", re.I
)


def _season_months(text):
    if season := _SEASON.fullmatch(text):
        return _SEASONS[(season[1] or season[2]).lower()]
    part = _YEAR_PART.fullmatch(text)
    if part and not part["half"]:
        first = 3 * number(part["quarter"] or part["quarter_code"]) - 2
        return first, first + 2
    return None


def _season_edit(text, year):
    if (match := _DATE.match(text)) and (
        match["year"] or not _dated_iso(match)
    ):
        years = stated_years(text)
        if len(years) == 1:
            year = f"{years[0][1]:04d}"
            text = text[match.end() :].strip()
    parts = _SEASON_LINK.split(text)
    if len(parts) != 2:
        return None
    start, end = map(_season_months, parts)
    if start is None or end is None:
        return None
    first, last = start[0], end[1]
    if first > start[1] or end[0] > last:
        return ()
    return _month_edit_bounds(year, first, last)


def _month_edit_bounds(year, first, last):
    if year and 1 <= first <= last <= 12:
        return f"{year}-{first:02d}", f"{year}-{last:02d}"
    return ()


def month_or_season_edit(
    text: str, year: str | None
) -> tuple[str, str] | tuple[()] | None:
    """Match a complete month or season operand in a coverage edit."""
    if ranges := stated_month_ranges(text):
        first = _DATE.match(text)
        if (
            len(ranges) == 1
            and first
            and (
                _SHARED_YEAR_MONTH.fullmatch(text, first.end())
                or _COMPACT_MONTH_RANGE.fullmatch(text, first.end())
            )
        ):
            start, end = ranges.pop()
            return (
                date.fromordinal(start).isoformat()[:7],
                date.fromordinal(end).isoformat()[:7],
            )
    if match := _MONTH_EDIT_RANGE.fullmatch(text):
        if not match["day"]:
            return _month_edit_bounds(
                year, number(match["first"]), number(match["month"])
            )
    if match := _ENGLISH_MONTH_RANGE.fullmatch(text):
        if not (match["first_year"] or match["last_year"]):
            return _month_edit_bounds(
                year,
                _ENGLISH_MONTHS[match["first"].lower()],
                _ENGLISH_MONTHS[match["last"].lower()],
            )
    return _season_edit(text, year)


def covering_range(time, added):
    """The one range covering the current interval and an added period.

    An open end of the current interval stays open.
    """
    start, end = time.start, time.end
    if start is not None and date_bounds(added[0])[0] < date_bounds(start)[0]:
        start = added[0]
    if end is not None and date_bounds(added[1])[1] > date_bounds(end)[1]:
        end = added[1]
    return start, end


def period_touches(time, added):
    """Include overlap and adjacency at the dates' stated precision."""
    low, high = date_bounds(added[0])[0], date_bounds(added[1])[1]
    return (time.end is None or low <= date_bounds(time.end)[1] + 1) and (
        time.start is None or high >= date_bounds(time.start)[0] - 1
    )
