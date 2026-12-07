"""Bounded calendar normalization, not a general natural-language date parser.

Era conversion is arithmetic; lunar conversion is deliberately unsupported.
Never edits the original text used by the scope classifier. A single, ordinary
date can supply an exact interval; ranges/relative/excluded dates stay with the
planner. Ambiguity is a normal clarification, never a backend exception.
"""

from dataclasses import dataclass
from datetime import date
import re

from search.planning.contract import checked_query
from search.planning.predicates import date_bounds

_DIGITS = {c: i for i, c in enumerate("零一二三四五六七八九")}
_DIGITS.update({"〇": 0, "○": 0, "兩": 2, "两": 2})
_NUMBER = r"(?:[0-9]{1,4}|[零〇○一二三四五六七八九十百千兩两元]{1,7})"
_ROC = r"(?:中華民國|中华民国|民國|民国|R\.?O\.?C\.?)"
_CE = r"(?:西元|公元|西曆|西历|國曆|国历|公曆|公历)"
_DATE = re.compile(
    rf"(?:(?P<era>{_ROC}|{_CE})\s*)?(?P<year>{_NUMBER})"
    rf"(?:\s*年(?!\s*[級级])|(?(era)(?!{_NUMBER})|(?!)))"
    rf"(?:\s*(?P<month>{_NUMBER})\s*月(?:\s*(?P<day>{_NUMBER})\s*[日號号])?)?"
    r"|(?<![0-9])(?P<iso>[0-9]{4}(?:-[0-9]{1,2}(?:-[0-9]{1,2})?)?)(?![0-9])",
    re.IGNORECASE,
)
_SHORT_YEAR = re.compile(rf"(?P<number>{_NUMBER})\s*年(?!\s*[級级])")
_FISCAL_YEAR_OFFSETS = {
    "上一年度": -1,
    "上年度": -1,
    "去年度": -1,
    "前一年度": -1,
    "本年度": 0,
    "今年度": 0,
    "下一年度": 1,
    "下年度": 1,
}
FISCAL_YEAR = re.compile(
    "|".join(r"\s*".join(text) for text in _FISCAL_YEAR_OFFSETS)
)
BOOK_TITLE = re.compile(r"《[^》]+》|〈[^〉]+〉")
_LUNAR = r"(?:農曆|农历|陰曆|阴历|舊曆|旧历|lunar(?:\s+calendar)?)"
_NUMERIC_DATE = r"[0-9]{4}(?:[-/][0-9]{1,2}){1,2}"
_LUNAR_DATE = re.compile(
    rf"{_LUNAR}\s*(?:的\s*)?(?:{_ROC}\s*)?"
    rf"(?:{_NUMBER}\s*(?:年|月|日)|{_NUMERIC_DATE}|正月|冬月|臘月|腊月|初[一二三四五六七八九十]|閏|闰)"
    rf"|(?:年|月|日|號|号)\s*[（(]?\s*{_LUNAR}(?=[）)\s]|$)"
    rf"|{_NUMERIC_DATE}\s*[（(]?\s*{_LUNAR}(?=[）)\s]|$)"
    rf"|(?:{_NUMBER})\s*年\s*{_LUNAR}\s*(?:全年|整年|資料|资料|期間|期间|$)",
    re.IGNORECASE,
)
_RELATIVE_PREFIX = re.compile(
    r"(?:最近|近期|過去|过去|未來|未来|近|前|後|后|每|連續|连续|第)\s*$"
)
_RELATIVE_SUFFIX = re.compile(r"\s*(?:前|後|后|來|来|內|内)")
# The whole text between two dates of one range: 2025年到2020年, 2020-2025年.
_RANGE_LINK = re.compile(r"\s*(?:起\s*)?(?:到|至|~|〜|—|–|-)\s*")
_COMPLEX_TIME = re.compile(
    r"以前|以後|以后|之前|之後|之后|截至|截止[於于]|最近|近期|過去|过去|未來|未来|"
    r"起|至|到|從|从|不|排除|取消|移除|清除|去掉|以外|前|後|后|"
    r"半年|季|初|底|末|春|夏|秋|冬|更新|發布|发布|上架|建立|出版|學年|学年|"
    r"[~～—]|\b(?:before|after|since|until|from|between|except|not|last|past|next)\b",
    re.IGNORECASE,
)
_CUTOFF_CLAUSE = re.compile(
    r"(?:^|[,;。!?])\s*(?:資料涵蓋|资料涵盖)?\s*(?:截至|截止[至於于])\s*"
)
_CUTOFF_END = re.compile(r"\s*(?P<end_of_period>[底末])?\s*(?=[,;。!?]|$)")
_EXCLUDE_EARLIER_YEARS = re.compile(
    r"(?:^|[,;。!?])\s*(?:也|並|并|且|但)?\s*(?:不要|排除|不含)\s*"
    r"(?P<year>[0-9]{4})\s*年\s*(?:以前|之前)\s*的?\s*(?=[,;。!?]|$)"
)
_START_PREFIX = re.compile(
    r"(?:從|从|自|始於|始于|\b(?:since|from|starting(?:\s+on)?))\s*$",
    re.IGNORECASE,
)
_START_SUFFIX = re.compile(
    r"\s*(?:起|開始|开始|以後|以后|之後|之后|後|后|\bonward[s]?\b)",
    re.IGNORECASE,
)
_START_WORDS = re.compile(
    rf"(?:元旦|{_NUMBER}\s*[月日])\s*(?:起|開始|开始)|"
    r"\b(?:since|starting)\s+",
    re.IGNORECASE,
)
_TIME_WORDS = re.compile(
    rf"{_NUMBER}\s*(?:個|个)?\s*[月季週周天]|{_NUMBER}\s*[日號号]"
    rf"|元旦|年初|年[底末]|上半年|下半年|上一?年份|{FISCAL_YEAR.pattern}"
    r"|(?:農曆|农历|陰曆|阴历)\s*(?:正月|區間|区间|期間|期间)"
    r"|(?:取消|移除|清除|不限|不限制)\s*(?:時間|时间|日期|年份|期間|期间)"
    r"|(?:時間|时间|日期|年份|期間|期间)\s*(?:不限|不限制)"
    r"|\b(?:date range|any time|all years|no (?:date|time) limit|"
    r"(?:remove|clear) (?:the )?(?:time|date|year)(?: range| filter)?|"
    r"(?:first|second|third|fourth|last|this|next) quarter)\b",
    re.IGNORECASE,
)
YEAR_PART = re.compile(
    r"\s*(?:第?\s*(?P<quarter>[1-4一二三四])\s*季|(?P<half>[上下])半年)"
)
_YEAR_PART = re.compile(
    rf"{YEAR_PART.pattern}|\s*(?<![a-z0-9])Q(?P<quarter_code>[1-4])(?![a-z0-9])",
    re.IGNORECASE,
)
_SHARED_YEAR_MONTH = re.compile(
    rf"\s*(?:到|至|~|〜|–|—)\s*(?P<month>{_NUMBER})\s*月"
    rf"(?:\s*(?P<day>{_NUMBER})\s*[日號号])?"
)
_YEAR_TEXT = rf"(?:(?:{_ROC}|{_CE})\s*)?{_NUMBER}\s*年"
_LUNAR_MONTH = rf"(?:(?:閏|闰)\s*)?(?:正|冬|臘|腊|{_NUMBER})\s*月"
_LUNAR_DAY = (
    rf"(?:初[一二三四五六七八九十]|(?:二十|三十|十|廿)[一二三四五六七八九]?|{_NUMBER})"
    r"(?:[日號号])?"
)
_LUNAR_SPAN = re.compile(
    rf"(?:{_YEAR_TEXT}\s*)?{_LUNAR}\s*(?:{_YEAR_TEXT}\s*)?"
    rf"{_LUNAR_MONTH}(?:\s*{_LUNAR_DAY})?"
    rf"|(?:{_YEAR_TEXT}\s*{_LUNAR}|{_LUNAR}\s*{_YEAR_TEXT})(?:全年|整年)?"
    rf"|{_YEAR_TEXT}(?:\s*{_NUMBER}\s*月(?:\s*{_NUMBER}\s*[日號号])?)?"
    rf"\s*[（(]\s*{_LUNAR}\s*[）)]",
    re.IGNORECASE,
)


def number(value):
    """Arabic, digit-by-digit Chinese, and
    ordinary Chinese numbers up to 9999.
    """
    if value == "元":
        return 1
    if value.isascii() and value.isdecimal():
        return int(value)
    if all(c in _DIGITS for c in value):
        return int("".join(str(_DIGITS[c]) for c in value))
    total, digit, previous_unit = 0, None, 10000
    for char in value:
        if char in _DIGITS:
            if digit not in (None, 0):
                raise ValueError("ambiguous numeral")
            digit = _DIGITS[char]
        elif char in "十百千":
            unit = {"十": 10, "百": 100, "千": 1000}[char]
            if unit >= previous_unit:
                raise ValueError("invalid numeral order")
            total += (1 if digit is None else digit) * unit
            digit, previous_unit = None, unit
        else:
            raise ValueError("unsupported numeral")
    return total + (digit or 0)


def fiscal_year_offset(text):
    """Return the calendar-year offset of a whole fiscal-year phrase."""
    return _FISCAL_YEAR_OFFSETS.get("".join(text.split()))


def without_titled_fiscal_years(query):
    """Mask fiscal years in titles for cue detection while preserving spans."""
    return BOOK_TITLE.sub(
        lambda title: FISCAL_YEAR.sub(
            lambda year: " " * len(year[0]), title[0]
        ),
        query,
    )


def without_titles(query):
    """Mask book titles without shifting the offsets of surrounding text."""
    return BOOK_TITLE.sub(lambda title: " " * len(title[0]), query)


@dataclass(frozen=True)
class CalendarText:
    query: str
    reason: str = ""
    message: str = ""
    notices: tuple[str, ...] = ()
    exact: str | None = None
    literal: bool = False
    lunar_date: bool = False


def _duration(query, match):
    """Whether an unmarked year is a duration, as in 近3年 or 5年前."""
    return bool(
        _RELATIVE_PREFIX.search(query[: match.start()])
        or _RELATIVE_SUFFIX.match(query, match.end())
    )


def _civil_matches(query):
    matches = []
    for match in _DATE.finditer(query):
        if match["year"] and not match["era"]:
            if _duration(query, match):
                continue
            try:
                if number(match["year"]) < 1000:
                    continue
            except ValueError:
                continue
        if match["year"] or "-" in match["iso"] or match[0] == query:
            matches.append(match)
    return matches


def _short_year_clarification(query, matches):
    covered = [*matches, *FISCAL_YEAR.finditer(query)]
    for match in _SHORT_YEAR.finditer(query):
        if any(span.start() <= match.start() < span.end() for span in covered):
            continue
        if match["number"] in {"百", "千", "一百", "一千"} and re.match(
            r"(?:古蹟|古迹|歷史|历史|老|樹|树|傳統|传统)", query[match.end() :]
        ):
            continue
        if _duration(query, match):
            continue
        try:
            year = number(match["number"])
        except ValueError:
            return CalendarText(
                query,
                "invalid_date",
                "年份是哪一年？請用數字寫出民國或西元年份。",
            )
        if year < 1:
            return CalendarText(
                query,
                "invalid_date",
                "年份不能為零。請寫出民國或西元年份。",
            )
        if 0 < year < 1000:
            return CalendarText(
                query,
                "ambiguous_era",
                f"「{match['number']}年」是民國還是西元？"
                f"請回覆「民國{year}年」（西元{year + 1911}年）"
                f"或「西元{year}年」。",
            )
    return None


def _normalize_civil_matches(query, matches):
    replacements, dates, notices = [], [], []
    for match in matches:
        if match["iso"]:
            value = match["iso"]
        else:
            year = number(match["year"])
            if year < 1:
                raise ValueError("nonpositive year")
            roc = re.fullmatch(_ROC, match["era"] or "", re.IGNORECASE)
            if roc:
                year += 1911
            value = f"{year:04d}"
            for part in ("month", "day"):
                if match[part]:
                    value += f"-{number(match[part]):02d}"
            if roc:
                notices.append(
                    f"{match[0]}已換算為西元 {value}；月份與日期按國曆處理。"
                )
            text = value + ("年" if not match["month"] else "")
            replacements.append((match.start(), match.end(), text))
        date_bounds(value)
        dates.append(value)
    normalized = query
    for start, end, value in reversed(replacements):
        normalized = normalized[:start] + value + normalized[end:]
    normalized = checked_query(normalized)
    return normalized, dates, notices


def coverage_cutoff(calendar):
    """Read a civil coverage cutoff independently of its lower bound."""
    if calendar.reason or calendar.lunar_date:
        return None
    text = calendar.query
    prefix = _CUTOFF_CLAUSE.search(text)
    if prefix is None:
        return None
    match = _DATE.match(text, prefix.end())
    suffix = match and _CUTOFF_END.match(text, match.end())
    if not suffix:
        return None
    try:
        _, dates, _ = _normalize_civil_matches(text, [match])
        _, high, precision = date_bounds(dates[0])
    except ValueError:
        return None
    if suffix["end_of_period"] and precision == "day":
        return None
    return date.fromordinal(high).isoformat()


def exclusion_lower_bound(calendar, *, standalone=False):
    """Read a single, explicitly negated before-year coverage clause."""
    if calendar.reason or calendar.lunar_date:
        return None
    query = without_titles(calendar.query)
    if standalone:
        match = _EXCLUDE_EARLIER_YEARS.fullmatch(
            calendar.query.rstrip(" .!?。")
        )
    else:
        match = _EXCLUDE_EARLIER_YEARS.search(query)
    if match and len(stated_years(query)) == 1:
        return match["year"]
    return None


def coverage_start(calendar, planned_start, committed_start, cutoff):
    """Read the cutoff's start, including a separately worded lower bound."""
    text = calendar.query
    for match, _ in stated_years(text):
        if _start_word(text, match):
            _, dates, _ = _normalize_civil_matches(text, [match])
            return dates[0]
    if _START_WORDS.search(text):
        # The cutoff supplies the year for a named New Year's Day start.
        new_year = cutoff[:4] + "-01-01"
        if (
            re.search(r"元旦\s*(?:起|開始|开始)", text)
            and planned_start is not None
            and date_bounds(planned_start)[0] == date_bounds(new_year)[0]
        ):
            return planned_start
        raise ValueError("the coverage start must resolve to an explicit date")
    return committed_start


def _start_word(text, match):
    return _START_PREFIX.search(text[: match.start()]) or _START_SUFFIX.match(
        text, match.end()
    )


def _civil_year(query, match):
    if match["iso"]:
        # Skip serials and suffix tokens with a four-digit component.
        if re.search(r"[a-z0-9_.]$", query[: match.start()], re.I) or re.match(
            r"[a-z0-9_]", query[match.end() :], re.I
        ):
            return None
        return int(match["iso"][:4])
    era, year = _era(match), number(match["year"])
    if era == "roc":
        return year + 1911
    if era == "ce" or (
        year >= 1000 and not _RELATIVE_PREFIX.search(query[: match.start()])
    ):
        return year
    return None


def stated_years(query):
    """Find whole year/date literals, keeping their spans for range wording."""
    found = []
    for match in _DATE.finditer(query):
        try:
            year = _civil_year(query, match)
        except ValueError:
            continue
        if year is not None and 1 <= year <= 9999:
            found.append((match, year))
    return found


def time_wording(query):
    """Whether the latest text supplies literal or calendar time wording."""
    return bool(
        stated_years(query)
        or _TIME_WORDS.search(without_titled_fiscal_years(query))
        or _YEAR_PART.search(query)
    )


_TIME_ONLY_PART = re.compile(
    rf"(?:的\s*)?(?P<open>\(\s*)?(?:{_YEAR_PART.pattern})"
    r"(?(open)\s*\))",
    re.IGNORECASE,
)
_TIME_ONLY_OTHER = re.compile(
    rf"(?:第|上(?:一)?|下(?:一)?)\s*{_NUMBER}\s*年|上一?年"
    rf"|(?:前|後|后)\s*{_NUMBER}\s*[年月日週周天]"
    rf"|{_NUMBER}\s*月(?:\s*{_NUMBER}\s*[日號号])?|最近|近期"
)


def time_qualifier(text):
    """Whether an entire suffix is a quarter or half-year qualifier."""
    return bool(_TIME_ONLY_PART.fullmatch(text.strip()))


def half_year_qualifier(text):
    match = _TIME_ONLY_PART.fullmatch(text)
    return bool(match and match["half"])


_DATE_EDIT_PREFIX = re.compile(
    r"^(?:改查|改成|改[為为]|只查|只要|(?:日期|時間|时间)\s*改[為为成])\s*"
)


def date_edit_text(query):
    """Remove only the prefix and punctuation of a possible date reply."""
    return _DATE_EDIT_PREFIX.sub("", query.rstrip(" .!?。")).strip()


def civil_day_edit(query):
    """Parse a whole calendar day reply, including a nonexistent day."""
    text = date_edit_text(query)
    match = _DATE.fullmatch(text)
    if match and (match["day"] or (match["iso"] or "").count("-") == 2):
        return calendar_text(text)
    return None


def civil_time_only(text):
    """Whether the entire text names a civil period, without a subject."""
    if (
        literal_interval(text)
        or time_qualifier(text)
        or _LUNAR_SPAN.fullmatch(text)
    ):
        return True
    match = _DATE.match(text)
    if match and time_qualifier(text[match.end() :]):
        return True
    return bool(
        (match and match.end() == len(text))
        or _TIME_ONLY_OTHER.fullmatch(text)
    )


def _civil_value(match, year):
    if value := match.groupdict().get("iso"):
        return value
    parts = [f"{year:04d}"]
    parts.extend(
        f"{number(match[part]):02d}"
        for part in ("month", "day")
        if match[part]
    )
    return "-".join(parts)


def _year_part_bounds(year, part):
    quarter = part["quarter"] or part["quarter_code"]
    if quarter:
        first = 3 * number(quarter) - 2
        last = first + 2
    else:
        first = 1 if part["half"] == "上" else 7
        last = first + 5
    return date_bounds(f"{year:04d}-{first}")[0], date_bounds(
        f"{year:04d}-{last}"
    )[1]


def half_year_reply(pending, reply):
    """Resolve a pending half-year with an explicit civil year."""
    part = _TIME_ONLY_PART.fullmatch(date_edit_text(pending))
    text = date_edit_text(reply)
    if part is None or not part["half"] or not _DATE.fullmatch(text):
        return None
    year = calendar_text(text)
    if not year.literal or not year.exact or len(year.exact) != 4:
        return None
    return tuple(
        date.fromordinal(bound).isoformat()
        for bound in _year_part_bounds(int(year.exact), part)
    )


def _civil_period(query, match, year):
    value = _civil_value(match, year)
    start, end, precision = date_bounds(value)
    part = _YEAR_PART.match(query, match.end())
    if precision == "year" and part is not None:
        return _year_part_bounds(year, part)
    return start, end


def stated_year_parts(query, year):
    """Use the reference year for quarter or half-year cues without a year."""
    date_ends = {match.end() for match, _ in stated_years(query)}
    return {
        _year_part_bounds(year, part)
        for part in _YEAR_PART.finditer(query)
        if part.start() not in date_ends
    }


def stated_month_ranges(query):
    """Use the written year for an end month that shares the start year."""
    ranges = set()
    for match, year in stated_years(query):
        end = _SHARED_YEAR_MONTH.match(query, match.end())
        if not end or not match["month"]:
            continue
        try:
            start = date_bounds(_civil_value(match, year))[0]
            last = date_bounds(_civil_value(end, year))[1]
        except ValueError:
            continue
        if start <= last:
            ranges.add((start, last))
    return ranges


def stated_days(query):
    """Yield explicit civil days and the literal wording that follows."""
    for match, year in stated_years(query):
        try:
            start, _, precision = date_bounds(_civil_value(match, year))
        except ValueError:
            continue
        if precision == "day":
            yield start, query[match.end() :]


def stated_civil_periods(query):
    """Read explicit Gregorian or ROC dates and periods as ordinal bounds."""
    dates = stated_years(query)
    years = {match.span(): year for match, year in dates}
    periods, endpoints = set(), set()
    for first, last in _range_pairs(query):
        first_span, last_span = first.span(), last.span()
        try:
            if first_span in years and last_span in years:
                low = _civil_period(query, first, years[first_span])[0]
                high = _civil_period(query, last, years[last_span])[1]
            else:
                start = _range_endpoint(query, first, last)
                end = _range_endpoint(query, last, first)
                if start is None or end is None:
                    continue
                low, high = date_bounds(start)[0], date_bounds(end)[1]
        except ValueError:
            continue
        periods.add((low, high))
        endpoints.update((first_span, last_span))
    for match, year in dates:
        if match.span() in endpoints:
            continue
        try:
            periods.add(_civil_period(query, match, year))
        except ValueError:
            continue
    return periods


def _range_pairs(query):
    """Yield consecutive date matches joined only by a range connector."""
    matches = list(_DATE.finditer(query))
    for first, second in zip(matches, matches[1:]):
        if _RANGE_LINK.fullmatch(query, first.end(), second.start()):
            yield first, second


def _era(match):
    if not match["era"]:
        return None
    return "roc" if re.fullmatch(_ROC, match["era"], re.IGNORECASE) else "ce"


def _range_endpoint(query, match, other):
    """One endpoint as a Gregorian date, or None when it is not one.

    An unmarked short year takes the other endpoint's ROC era, as in
    民國114年至109年. A bare four-digit number counts only beside a 年 date.
    """
    if match["iso"]:
        if "-" not in match["iso"] and not other["year"]:
            return None
        value = match["iso"]
    else:
        era, year = _era(match), number(match["year"])
        if era is None and _duration(query, match):
            return None
        if era is None and year < 1000 and _era(other) == "roc":
            era = "roc"
        if year < 1 or (era is None and year < 1000):
            return None
        value = f"{year + 1911 if era == 'roc' else year:04d}"
        for part in ("month", "day"):
            if match[part]:
                value += f"-{number(match[part]):02d}"
    date_bounds(value)
    return value


def _reversed_range(query):
    """Return (span, start, end) of the first range written later first.

    The span covers both dates; start and end are the Gregorian endpoints
    in the order the user most likely meant. Invalid dates are left to the
    ordinary date checks.
    """
    for first, second in _range_pairs(query):
        try:
            later = _range_endpoint(query, first, second)
            earlier = _range_endpoint(query, second, first)
        except ValueError:
            continue
        if (
            later
            and earlier
            and date_bounds(later)[0] > date_bounds(earlier)[1]
        ):
            return (first.start(), second.end()), earlier, later
    return None


def _date_text(value):
    return " ".join(
        f"{int(part)} {unit}" for part, unit in zip(value.split("-"), "年月日")
    )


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


def literal_interval(text):
    """(start, end) when text is entirely one date or one ordered range.

    Dates are Gregorian, as the calendar rules read them; anything else,
    including a reversed range, returns None.
    """
    try:
        calendar = calendar_text(text)
    except ValueError:
        return None
    if calendar.reason:
        return None
    if calendar.literal and calendar.exact:
        return calendar.exact, calendar.exact
    matches = list(_DATE.finditer(text))
    if (
        len(matches) != 2
        or matches[0].start() != 0
        or matches[1].end() != len(text)
        or not _RANGE_LINK.fullmatch(
            text, matches[0].end(), matches[1].start()
        )
    ):
        return None
    first, second = matches
    try:
        start = _range_endpoint(text, first, second)
        end = _range_endpoint(text, second, first)
    except ValueError:
        return None
    return (start, end) if start and end else None


def ordered_range(query):
    """Return the corrected query and offered bounds, or None.

    Only text that calendar_text asks about is rewritten, never a lunar
    date. Endpoints become Gregorian dates, so a confirmed ROC range needs
    no second era question.
    """
    query = checked_query(query)
    if calendar_text(query).reason != "reversed_time":
        return None
    (low, high), start, end = _reversed_range(query)
    first, last = (v + ("年" if len(v) == 4 else "") for v in (start, end))
    try:
        revised = checked_query(f"{query[:low]}{first}到{last}{query[high:]}")
    except ValueError:
        # Rewriting may lengthen text already at the query limit.
        return None
    return revised, (start, end)


def calendar_text(query):
    query = checked_query(query)
    # A calendar name may be the subject. Never block it or apply Gregorian
    # arithmetic to its numbers; the planner separates topic from literal time.
    lunar_mentioned = bool(re.search(_LUNAR, query, re.IGNORECASE))
    if lunar_mentioned and _LUNAR_DATE.search(query):
        return CalendarText(query, lunar_date=True)
    # Before era checks, so 民國114年至109年 is one ROC range, not a
    # question about 109年.
    reversed_range = _reversed_range(query)
    if reversed_range is not None:
        message = reversed_range_message(*reversed_range[1:])
        return CalendarText(query, "reversed_time", message)
    matches = _civil_matches(query)
    clarification = _short_year_clarification(query, matches)
    if clarification is not None:
        return clarification
    try:
        normalized, dates, notices = _normalize_civil_matches(query, matches)
    except ValueError:
        return CalendarText(
            query,
            "invalid_date",
            "日期無效。請確認年月日，並註明民國或西元。",
        )
    # Never widen an unconsumed month/day or an incomplete slash date to a
    # year.
    suffix = query[matches[0].end() :] if len(matches) == 1 else ""
    exact = (
        dates[0]
        if len(dates) == 1
        and not _COMPLEX_TIME.search(query)
        and not _YEAR_PART.match(suffix)
        and not re.match(rf"\s*{_NUMBER}\s*(?:月|日)|\s*[-/]", suffix)
        # A bare first year (2020-2025年) is a range, not its last year.
        and next(_range_pairs(query), None) is None
        else None
    )
    literal = len(matches) == 1 and matches[0].span() == (0, len(query))
    return CalendarText(
        # Keep source text for semantic calendar classification. An independent
        # civil year may still apply when lunar words name the research
        # subject.
        query if lunar_mentioned else normalized,
        notices=tuple(notices[:4]),
        exact=exact,
        literal=literal,
    )


def corrected_pending(pending, latest):
    """Replace one superseded date in a planner-only copy of pending text.

    Only an entire date reply can resolve this narrow adapter. Keep all
    subject, format and instruction text; do not erase other constraints or
    convert lunar dates ourselves. Complex/unrecognized corrections stay with
    the planner. The session's pending/state are not mutated before a
    successful search.
    """
    if not pending or not latest.literal or not latest.exact:
        return pending
    old = calendar_text(pending)
    if not old.reason and not old.lunar_date:
        return pending
    pattern = _LUNAR_SPAN if old.lunar_date else _DATE
    matches = list(pattern.finditer(old.query))
    if len(matches) != 1:
        return pending
    match = matches[0]
    remainder = old.query[: match.start()] + old.query[match.end() :]
    # Never collapse a range/exclusion or consume an incomplete lunar date.
    if (
        _COMPLEX_TIME.search(remainder)
        or _DATE.search(remainder)
        or re.match(rf"\s*(?:{_NUMBER}|初|廿|閏|闰)", old.query[match.end() :])
    ):
        return pending
    replacement = latest.exact + ("年" if len(latest.exact) == 4 else "")
    revised = (
        old.query[: match.start()] + replacement + old.query[match.end() :]
    )
    try:
        parsed = calendar_text(revised)
    except ValueError:
        return pending
    return (
        revised
        if not parsed.reason and parsed.exact == latest.exact
        else pending
    )
