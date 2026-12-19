"""Parse civil date literals, scope, and period endpoints."""

import re
from dataclasses import dataclass
from datetime import date
from typing import NamedTuple

from search.planning.contract import checked_query
from search.planning.predicates import date_bounds

from .calendar_cache import _memoize_for_turn
from .calendar_eras import (
    _CE,
    _DIGITS,
    _ERA,
    _JAPANESE_ERAS,
    _NUMBER,
    _ROC,
    FISCAL_YEAR,
    _checked_civil_value,
    _civil_value,
    _gregorian_year,
    number,
)
from .calendar_masking import (
    _NUMERIC_COMPARISON,
    BOOK_TITLE,
    _quantity_spans,
    without_quantities,
    without_quoted_titles,
    without_titled_fiscal_years,
    without_titles,
)
from .notice_codes import coded

_MALFORMED_ERA_YEAR = re.compile(
    rf"(?:{'|'.join(_JAPANESE_ERAS)})\s*(?:[-−]\s*{_NUMBER}|[0-9]{{5,}})\s*年"
)
# Reject the whole invalid operand before scanning can read its suffix as a
# separate, unmarked Gregorian year.
_MALFORMED_CIVIL_YEAR = re.compile(
    rf"(?:{_ROC}|{_CE})\s*(?:[-−]\s*(?:[0-9]+|{_NUMBER})|[0-9]{{5,}})"
    r"(?=\s*年(?!\s*[級级])|$)",
    re.IGNORECASE,
)
_DATE = re.compile(
    rf"(?:(?P<leading_month>{_NUMBER})\s*月(?:份)?\s*,?\s*)?"
    rf"(?:(?P<era>{_ERA})\s*)?(?P<year>{_NUMBER})"
    rf"(?:\s*年(?!\s*[級级])|(?(era)(?!{_NUMBER})|"
    r"(?(leading_month)(?<=[0-9]{4})(?![0-9])|(?!))))"
    rf"(?(leading_month)|(?:\s*(?P<month>{_NUMBER})\s*月"
    rf"(?:\s*(?P<day>{_NUMBER})\s*[日號号])?)?)"
    r"|(?<![0-9])(?P<iso>[0-9]{4}(?:-[0-9]{1,2}(?:-[0-9]{1,2})?"
    r"|/[0-9]{1,2}(?:/[0-9]{1,2})?)?)(?![0-9])",
    re.IGNORECASE,
)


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
    r"(?:最近|近期|過去|过去|未來|未来|近|前|後|后|每|連續|连续|第|"
    r"[這这那同某該该本上下]|為期|为期|長達|长达|相隔|至少|至多|最多|"
    r"超[過过]|不到|不足|[須须][滿满]|[約约])\s*$"
)
_RELATIVE_SUFFIX = re.compile(r"\s*(?:前|後|后|來|来|內|内)")
# The whole text between two dates of one range: 2025年到2020年, 2020-2025年.
_RANGE_LINK = re.compile(
    r"\s*(?:起\s*)?(?:倒推到|到|至|~|〜|—|–|-|"
    r"\b(?:(?:back|down)\s+to|to|through|until)\b)\s*",
    re.I,
)


_SHARED_ERA_LINK = re.compile(
    rf"{_RANGE_LINK.pattern}|\s*(?:、|以及|及|和|與|与|或)\s*"
)
_EXACT_ERA_QUALIFIERS = (
    r"最近|近期|過去|过去|未來|未来|"
    r"更新|發布|发布|上架|建立|出版|學年|学年|"
    r"\b(?:last|past|next)\b"
)
_COMPLEX_TIME_QUALIFIERS = (
    rf"{_EXACT_ERA_QUALIFIERS}|半年|初|底|末|春|夏|秋|冬|季"
)
_COMPLEX_TIME = re.compile(
    rf"{_COMPLEX_TIME_QUALIFIERS}|"
    r"以前|以後|以后|之前|之後|之后|截至|截止[於于]|"
    r"起|至|到|從|从|不|排除|取消|移除|清除|去掉|以外|前|後|后|"
    r"[~～—]|\b(?:before|after|since|until|from|between|except|not)\b",
    re.IGNORECASE,
)
_EXACT_TIME_QUALIFIERS = re.compile(_COMPLEX_TIME_QUALIFIERS, re.I)
_ERA_QUALIFIERS = re.compile(_EXACT_ERA_QUALIFIERS, re.I)
_DATE_PREFIX = re.compile(
    r"(?:起|至|(?<![得不縮缩改換换])到|從|从|自|始[於于]|截至|截止[於于]|"
    r"排除|取消|移除|清除|去掉|以外|"
    r"\b(?i:before|after|since|until|from|between|except|not)|"
    r"(?:最早|最[晚遲迟]|起算(?:年|日)?|起[點点])\s*(?:是|[為为]|在|:)?|"
    r"不(?:受)?限(?:制|定)?\s*[於于在]?|"
    r"(?:不[要必用須须需]|[別别]|毋[須须]|无需)\s*"
    r"(?:再\s*)?(?:只|[僅仅])?\s*(?:限(?:制|定)?|局限)\s*(?:在|[於于])?|"
    r"(?:不(?:要|想|用|必)?|[別别])\s*(?:再|只)?\s*"
    r"(?:查(?:找|[詢询]|看)?|找|搜(?:[尋寻]|索)|看|[納纳]入|使用)?)\s*$"
)
_DATE_SUFFIX = re.compile(
    rf"\s*(?:{_NUMBER}\s*[月日]|[-/～~—–]|"
    rf"(?:的\s*)?[前後后]\s*{_NUMBER}\s*(?:個|个)?\s*[年月日週周天]|"
    r"(?:以|之)[前後后来來內内]|以外|"
    r"(?:或(?:者)?|及|以及|和)\s*(?:(?:再|其)\s*)?"
    r"(?:更[早晚遲迟]|往[前後后]|[前後后]|更(?=\s|$))|"
    r"(?:[並并]?(?:非|不是)|不[必用須须需]|毋[須须]|无需)\s*(?:是\s*)?唯一|"
    r"起|[前後后]|[再另]?\s*到(?=\s*(?:[0-9]|今|[現现]在|目前|更))|"
    r"再\s*往[前後后]|"
    r"至(?:今|少|(?=的|\W|$))|"
    r"[初底末春夏秋冬季](?=的|\W|$)|[上下]?半年|季度|"
    r"\b(?:before|after|onwards?|or (?:earlier|later))\b)",
    re.IGNORECASE,
)
_PERIOD_REFERENCE = (
    rf"(?:(?:[這这那該该此])\s*(?:(?:一|1)\s*(?:[個个]\s*)?)?|"
    rf"(?:[單单]\s*)?{_NUMBER}\s*)"
    r"(?:年(?:份|度)?|月|日|天|[週周]|季)"
)
_SCOPE_GAP = r"[\s,.;。!?:、()]*"
# Scope wording can refer to a period from elsewhere in the turn.
_NONEXCLUSIVE_PERIOD = re.compile(
    r"(?:(?:[並并]?(?:非|不是)|[別别]|不[要必用須须需]|毋[須须]|无需)"
    r"\s*(?:再\s*)?(?:只|[僅仅]|光)?|不(?:只|[僅仅]|光|[單单])|不(?:受)?限)"
    rf"{_SCOPE_GAP}(?:(?:限(?:制|定)?|局限)(?:\s*[於于在])?|[於于在]|"
    rf"有|要|用|查(?:找|[詢询]|看)?|找|看|[納纳]入)?{_SCOPE_GAP}"
    rf"(?:{_PERIOD_REFERENCE})"
    rf"|{_PERIOD_REFERENCE}{_SCOPE_GAP}"
    r"(?:[並并]?(?:非|不是)|不[要必用須须需]|毋[須须]|无需)"
    r"\s*(?:是\s*)?唯一"
    r"|(?:[時时][間间]|日期|年份|年度|期[間间]|[範范][圍围])\s*不限"
    r"|(?:只|[僅仅])(?:是|算)\s*其中(?:的)?\s*一\s*(?:[個个]\s*)?年"
    r"|(?:(?:亦|也|都)?(?:可以?|能)|或(?:者)?(?:是)?)\s*(?:再\s*)?更[早晚遲迟]"
    r"|更[早晚遲迟]的?(?:年份|年度|日期|[時时][間间])"
    r"|(?:還|还|也|都|再)\s*(?:要|納入|纳入|涵[蓋盖]|包括)\s*"
    r"(?:其他|其[餘余])(?:年份|日期|期別|期别|[時时]段)"
    r"|\b(?:not (?:only|just|limited to) (?:the year |that year|\d{4})"
    r"|earlier or later)\b",
    re.IGNORECASE,
)
_UNRESOLVED_ONE_YEAR = re.compile(
    r"(?:[這这那該该此單单]|其中(?:的)?)\s*(?:一|1)\s*(?:[個个]\s*)?年"
)
_DETACHED_DATE_SCOPE = re.compile(
    r"(?:^|[,.;。!?:、()])\s*(?:也|都|另外)?\s*"
    r"(?:以前|之前|以[後后]|之[後后]|不限|不只|或\s*更[早晚遲迟]?)"
    r"\s*(?:也|都)?\s*(?:要|算|可以|可|納入|纳入)?\s*(?=[,.;。!?:、()]|$)"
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
_YEAR_TEXT = rf"(?:{_ERA}\s*)?{_NUMBER}\s*年"
_LUNAR_MONTH = rf"(?:(?:閏|闰)\s*)?(?:正|冬|臘|腊|{_NUMBER})\s*月"
_LUNAR_DAY = (
    rf"(?:初[一二三四五六七八九十]|(?:二十|三十|十|廿)[一二三四五六七八九]?|{_NUMBER})"
    r"(?:[日號号])?"
)
_LUNAR_ENDPOINT = (
    rf"(?:{_NUMERIC_DATE}|(?:{_YEAR_TEXT}\s*)?{_LUNAR_MONTH}"
    rf"(?:\s*{_LUNAR_DAY})?|{_YEAR_TEXT}|{_LUNAR_DAY})"
)
_LUNAR_RANGE_LINK = rf"(?:{_RANGE_LINK.pattern}|\s+to\s+)"
_LUNAR_RANGE = re.compile(
    rf"(?:{_YEAR_TEXT}\s*)?{_LUNAR}\s*(?:的\s*)?"
    rf"{_LUNAR_ENDPOINT}{_LUNAR_RANGE_LINK}"
    rf"(?:{_LUNAR}\s*)?{_LUNAR_ENDPOINT}"
    rf"|{_LUNAR_ENDPOINT}{_LUNAR_RANGE_LINK}{_LUNAR_ENDPOINT}\s*"
    rf"(?:[（(]\s*{_LUNAR}\s*[）)]|{_LUNAR}(?=\s|$))",
    re.IGNORECASE,
)
_LUNAR_SPAN = re.compile(
    rf"(?:{_YEAR_TEXT}\s*)?{_LUNAR}\s*(?:{_YEAR_TEXT}\s*)?"
    rf"{_LUNAR_MONTH}(?:\s*{_LUNAR_DAY})?"
    rf"|(?:{_YEAR_TEXT}\s*{_LUNAR}|{_LUNAR}\s*{_YEAR_TEXT})(?:全年|整年)?"
    rf"|{_YEAR_TEXT}(?:\s*{_NUMBER}\s*月(?:\s*{_NUMBER}\s*[日號号])?)?"
    rf"\s*[（(]\s*{_LUNAR}\s*[）)]",
    re.IGNORECASE,
)


def lunar_date_text(query):
    """Read literal lunar wording without converting it to a civil date."""
    spans = BOOK_TITLE.split(query)
    for pattern in (_LUNAR_RANGE, _LUNAR_SPAN, _LUNAR_DATE):
        for span in spans:
            if match := pattern.search(span):
                return match[0]
    return None


@dataclass(frozen=True)
class RangeCorrection:
    query: str
    bounds: tuple[str, str]
    before: str
    after: str
    coverage_only: bool


class _ReversedRange(NamedTuple):
    span: tuple[int, int]
    start: str
    end: str


@dataclass(frozen=True)
class CalendarText:
    query: str
    reason: str = ""
    message: str = ""
    notices: tuple[str, ...] = ()
    exact: str | None = None
    exact_context: tuple[str, str] | None = None
    literal: bool = False
    lunar_date: bool = False
    lunar_fallback_query: str | None = None
    english_range: tuple[str, str] | None = None
    edit_range: tuple[str, str] | None = None
    assumed_range: tuple[str, str] | None = None
    condition_text: str | None = None
    range_correction: RangeCorrection | None = None
    excluded_range: tuple[str, str] | None = None
    reversed_range: _ReversedRange | None = None


def _duration(query, match):
    """Whether an unmarked year is a duration, as in 近3年 or 5年前."""
    return bool(
        _RELATIVE_PREFIX.search(query[: match.start()])
        or _RELATIVE_SUFFIX.match(query, match.end())
    )


@_memoize_for_turn
def _date_matches(query):
    # Keep the original matches and offsets for date scopes and corrections.
    quantities = _quantity_spans(query)
    matches = []
    for match in _DATE.finditer(query):
        if (
            match["iso"]
            and not _dated_iso(match)
            and any(
                start <= match.start() and match.end() <= end
                for start, end in quantities
            )
        ):
            continue
        matches.append(match)
    return tuple(matches)


def _civil_matches(query, inferred=()):
    matches = []
    for match in _date_matches(query):
        if match["year"] and (
            match["era"] or match.span() in inferred or _unmarked_year(match)
        ):
            matches.append(match)
        elif match["iso"] and (_dated_iso(match) or match[0] == query):
            matches.append(match)
    return matches


def _unmarked_year(match):
    try:
        written = match["year"]
        return (written.isascii() and len(written) == 4) or (
            number(written) >= 1000
        )
    except ValueError:
        return False


def _dated_iso(match):
    return "-" in match["iso"] or "/" in match["iso"]


def _short_year_value(query, match):
    raw = match["year"]
    year = number(raw)
    if year == 0:
        raise ValueError("zero year")
    if year < 10 and not (match["month"] or match["leading_month"]):
        # A small unmarked count of years commonly names a duration.
        return None
    if (
        len(raw) == 2
        and all(char in _DIGITS for char in raw)
        and _DIGITS[raw[0]] > 0
        and _DIGITS[raw[0]] + 1 == _DIGITS[raw[1]]
        and not (match["month"] or match["leading_month"])
    ):
        return None  # Adjacent counts such as 兩三年 describe a duration.
    if raw in {"百", "千", "一百", "一千"} and re.match(
        r"(?:古蹟|古迹|歷史|历史|老|樹|树|傳統|传统)", query[match.end() :]
    ):
        return None
    return year


def _short_year_eras(match):
    eras = []
    for era in ("roc", "ce"):
        try:
            _checked_civil_value(match, era)
        except ValueError:
            continue
        eras.append(era)
    return eras


def _inherited_eras(query):
    inferred = {}
    for first, last in _linked_date_pairs(query, _SHARED_ERA_LINK):
        for match, other in ((first, last), (last, first)):
            era = _inherited_era(query, match, other)
            if era:
                inferred[match.span()] = era
    return inferred


def _inherited_era(query, match, other):
    era = _era(other)
    if (
        not match["year"]
        or match["era"]
        or era is None
        or _unmarked_year(match)
        or _duration(query, match)
    ):
        return None
    if era in _JAPANESE_ERAS:
        if _RANGE_LINK.fullmatch(query, other.end(), match.start()):
            return era
        return None
    try:
        _checked_civil_value(other, era)
    except ValueError:
        return None
    return era


def _catalog_era(year, eras, coverage_years):
    if not coverage_years or "roc" not in eras:
        return None
    first, last = coverage_years
    if first <= year + 1911 <= last and not first <= year <= last:
        return "roc"
    return None


def _resolve_short_years(query, series_era=None, coverage_years=None):
    inferred = _inherited_eras(query)
    fiscal_years = list(FISCAL_YEAR.finditer(query))
    for match in _date_matches(query):
        if (
            not match["year"]
            or match["era"]
            or match.span() in inferred
            or _duration(query, match)
        ):
            continue
        if any(
            span.start() <= match.start() < span.end() for span in fiscal_years
        ):
            continue
        try:
            year = _short_year_value(query, match)
        except ValueError as error:
            return inferred, _invalid_short_year(query, error)
        if year is None or _unmarked_year(match):
            continue
        eras = _short_year_eras(match)
        era = series_era or _catalog_era(year, eras, coverage_years)
        if era in eras:
            inferred[match.span()] = era
        elif len(eras) == 1:
            inferred[match.span()] = eras[0]
        else:
            return inferred, _short_year_question(query, match, year, eras)
    return inferred, None


def _invalid_short_year(query, error):
    message = (
        "年份不能為零。請寫出民國或西元年份。"
        if str(error) == "zero year"
        else "年份是哪一年？請用數字寫出民國或西元年份。"
    )
    return CalendarText(query, "invalid_date", message)


def _short_year_question(query, match, year, eras):
    if not eras:
        return CalendarText(query, "invalid_date", "日期無效。請確認年月日。")
    return CalendarText(
        query,
        "ambiguous_era",
        f"「{match['year']}年」是民國還是西元？"
        f"請回覆「民國{year}年」（西元{year + 1911}年）"
        f"或「西元{year}年」。",
    )


def _normalize_civil_matches(query, matches, inferred=None):
    replacements, dates, notices = [], [], []
    for match in matches:
        if match["iso"]:
            value = _civil_value(match, None)
            if value != match[0]:
                replacements.append((match.start(), match.end(), value))
        else:
            era = _era(match) or (inferred or {}).get(match.span())
            value = _checked_civil_value(match, era)
            if era == "roc" or era in _JAPANESE_ERAS:
                notices.append(
                    coded(
                        "calendar_converted",
                        f"{match[0]}已換算為西元 {value}；"
                        "月份與日期按國曆處理。",
                        value=match[0],
                        date=value,
                        inferred=False,
                    )
                )
            text = value + ("年" if len(value) == 4 else "")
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
    if era or (
        _unmarked_year(match)
        and not _RELATIVE_PREFIX.search(query[: match.start()])
    ):
        return _gregorian_year(year, era)
    return None


def stated_years(query):
    """Find whole year/date literals, keeping their spans for range wording."""
    found = []
    for match in _date_matches(query):
        try:
            year = _civil_year(query, match)
        except ValueError:
            continue
        if year is not None and 1 <= year <= 9999:
            found.append((match, year))
    return found


def compares_quantities(query, *, evidence=None):
    """Recognize numeric limits outside stated dates and titled works."""
    text = without_titles(query)
    for match, _ in reversed(stated_years(text)):
        text = text[: match.start()] + "#" + text[match.end() :]
    if evidence is None:
        return bool(_NUMERIC_COMPARISON.search(text))
    quoted = re.compile(rf"(?<!\d){re.escape(evidence)}(?!\d)")
    return any(
        quoted.search(match[0]) for match in _NUMERIC_COMPARISON.finditer(text)
    )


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


_DATE_EDIT = (
    r"(?:改查|改看|改成|改[為为]|[換换]成|[縮缩]到|只查|只要|"
    r"(?:把\s*)?(?:日期|時間|时间)\s*(?:改[為为成]|[縮缩]到))"
)
_DATE_EDIT_PREFIX = re.compile(rf"^{_DATE_EDIT}\s*")
_BEFORE_DATE_EDIT = re.compile(rf"{_DATE_EDIT}\s*$")


def date_edit_text(query):
    """Remove only the prefix and punctuation of a possible date reply."""
    return _DATE_EDIT_PREFIX.sub("", query.rstrip(" .!?。")).strip()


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


def _civil_period(query, match, year):
    value = _civil_value(match, year)
    start, end, precision = date_bounds(value)
    if precision == "year":
        return _stated_year_subperiod(query, match, year) or (start, end)
    return start, end


def _stated_year_subperiod(query, match, year):
    if part := _YEAR_PART.match(query, match.end()):
        return _year_part_bounds(year, part)
    if not match["year"]:
        return None
    if bounds := _compact_month_bounds(query, match, year):
        return bounds
    if season := _SEASON_AFTER_YEAR.match(query, match.end()):
        return _month_bounds(year, *_SEASONS[season[1]])
    return None


def _compact_month_bounds(query, match, year):
    if not match["year"] or match["month"]:
        return None
    months = _COMPACT_MONTH_RANGE.match(query, match.end())
    if months and not months["day"]:
        return _month_bounds(
            year, number(months["first"]), number(months["month"])
        )
    return None


def _month_bounds(year, first, last):
    if 1 <= first <= last <= 12:
        return date_bounds(f"{year:04d}-{first:02d}")[0], date_bounds(
            f"{year:04d}-{last:02d}"
        )[1]
    return None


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
        if bounds := _compact_month_bounds(query, match, year):
            ranges.add(bounds)
        end = _SHARED_YEAR_MONTH.match(query, match.end())
        if not end:
            continue
        try:
            start, _, precision = date_bounds(_civil_value(match, year))
            last = date_bounds(_civil_value(end, year))[1]
        except ValueError:
            continue
        if precision == "month" and start <= last:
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
    """Read explicit civil dates and periods as ordinal bounds."""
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


def stated_date_literals(query):
    """Return the written civil dates with their individual ordinal bounds."""
    years = {
        match.span(): (match, year)
        for match, year in stated_years(query)
        if _written_date(query, match)
    }
    inferred, _ = _resolve_short_years(query)
    for match in _DATE.finditer(query) if inferred else ():
        span = match.span()
        if (era := inferred.get(span)) is None:
            continue
        try:
            years[span] = match, _gregorian_year(number(match["year"]), era)
        except ValueError:
            continue
    for _, (match, year) in sorted(years.items()):
        try:
            yield match, _civil_period(query, match, year)
        except ValueError:
            continue
        if (match["month"] or "-" in (match["iso"] or "")) and (
            end := _SHARED_YEAR_MONTH.match(query, match.end())
        ):
            try:
                yield end, date_bounds(_civil_value(end, year))[:2]
            except ValueError:
                continue


def _written_date(query, match):
    if match["year"] or _dated_iso(match) or match.start() == 0:
        return True
    # A bare number glued to a topic can be part of its name.
    return (
        not query[match.start() - 1].isalnum()
        or query[match.end() :].startswith("的")
        or _adjacent_date_modifier(without_quantities(query), match)
    )


def _range_pairs(query):
    """Yield consecutive date matches joined only by a range connector."""
    return _linked_date_pairs(query, _RANGE_LINK)


def _linked_date_pairs(query, connector):
    matches = _date_matches(query)
    for first, second in zip(matches, matches[1:]):
        if connector.fullmatch(query, first.end(), second.start()):
            yield first, second


def _era(match):
    era = match["era"]
    if not era or era in _JAPANESE_ERAS:
        return era
    return "roc" if re.fullmatch(_ROC, era, re.IGNORECASE) else "ce"


def _range_endpoint(query, match, other):
    """One endpoint as a Gregorian date, or None when it is not one.

    An unmarked short year takes the other endpoint's explicit civil era.
    A bare four-digit number needs a marked date at the other endpoint.
    """
    if match["iso"]:
        marked = other["year"] or _dated_iso(other)
        if not _dated_iso(match) and not marked:
            return None
        value = _civil_value(match, None)
    else:
        era, year = _era(match), number(match["year"])
        if era is None and _duration(query, match):
            return None
        if era is None:
            era = _inherited_era(query, match, other)
        if year < 1 or (era is None and not _unmarked_year(match)):
            return None
        return _checked_civil_value(match, era)
    date_bounds(value)
    return value


def _reversed_range(query: str) -> _ReversedRange | None:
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
        connector = " ".join(
            query[first.end() : second.start()].lower().split()
        )
        if connector in {"back to", "down to"}:
            later, earlier = _stated_range_bounds(query, first, second) or (
                None,
                None,
            )
        if (
            later
            and earlier
            and date_bounds(later)[0] > date_bounds(earlier)[1]
        ):
            return _ReversedRange(
                (first.start(), second.end()), earlier, later
            )
    return None


def _bare_range_year(match):
    text = match[0]
    return text if re.fullmatch(r"[12][0-9]{3}", text) else None


def _stated_range_bounds(text, first, last):
    try:
        low = _range_endpoint(text, first, last) or _bare_range_year(first)
        high = _range_endpoint(text, last, first) or _bare_range_year(last)
    except ValueError:
        return None
    return (low, high) if low and high else None


def _adjacent_date_modifier(query, match):
    prefix = query[: match.start()].rstrip(" ,;。!?、:()「」『』")
    prefix = _BEFORE_DATE_EDIT.sub("", prefix).strip()
    suffix = query[match.end() :].lstrip(" ,;。!?、:()「」『』")
    return (
        _DATE_PREFIX.search(prefix)
        or _DATE_SUFFIX.match(suffix)
        or _YEAR_PART.match(suffix)
        or _SHARED_YEAR_MONTH.match(suffix)
        or _start_word(query, match)
    )


def references_period(text):
    """Whether the clause refers to an identified period."""
    return bool(
        time_wording(text)
        or re.search(_PERIOD_REFERENCE, text)
        or re.search(
            r"[這这那該该此](?:個|个|段)?(?:[年月日季]|期[間间])", text
        )
    )


def modified_date_scope(query, matches):
    """Recognize temporal modifiers next to a date or in a scope clause."""
    scope = without_quantities(query)
    return bool(
        _NONEXCLUSIVE_PERIOD.search(scope)
        or _DETACHED_DATE_SCOPE.search(scope)
        or next(_range_pairs(query), None) is not None
        or any(
            _adjacent_date_modifier(scope, match)
            or _COMPACT_MONTH_RANGE.match(scope, match.end())
            for match in matches
        )
    )


def _exact_date_context(query, source, matches):
    if len(matches) != 1:
        return None
    match = matches[0]
    scope = without_quantities(query)
    prefix = scope[: match.start()]
    suffix = scope[match.end() :]
    qualifiers = (
        _ERA_QUALIFIERS
        if match["era"] in _JAPANESE_ERAS
        else _EXACT_TIME_QUALIFIERS
    )
    if qualifiers.search(prefix + " " + suffix) or modified_date_scope(
        query, matches
    ):
        return None
    return source[: match.start()].strip(), source[match.end() :].strip(
        " .!?。"
    )


def _civil_calendar(query, unquoted, normalized, dates, matches, notices):
    if len(matches) == 1 and any(
        _UNRESOLVED_ONE_YEAR.search(modifier[0])
        for modifier in _NONEXCLUSIVE_PERIOD.finditer(
            without_quantities(unquoted)
        )
    ):
        return CalendarText(
            query,
            "ambiguous_time",
            f"「{matches[0][0]}」應涵蓋哪一段期間？請提供起訖年份。",
        )
    context = _exact_date_context(unquoted, query, matches)
    return CalendarText(
        normalized,
        notices=tuple(notices[:4]),
        exact=dates[0] if context is not None else None,
        exact_context=context,
        literal=len(matches) == 1 and matches[0].span() == (0, len(unquoted)),
    )


_COMPACT_MONTH_RANGE = re.compile(
    rf"\s*(?P<first>{_NUMBER}){_SHARED_YEAR_MONTH.pattern}"
)
_SEASON_AFTER_YEAR = re.compile(
    rf"\s*([春夏秋])(?:季|天)(?!{_RANGE_LINK.pattern})"
)
_SEASONS = {
    "春": (3, 5),
    "spring": (3, 5),
    "夏": (6, 8),
    "summer": (6, 8),
    "秋": (9, 11),
    "autumn": (9, 11),
    "fall": (9, 11),
    "冬": (12, 2),
    "winter": (12, 2),
}


_CATALOG_DATE_ROLE = re.compile(
    r"更新|發布|发布|上架|建立|出版|"
    r"\b(?:published|released|updated|modified|created|publication)\b",
    re.IGNORECASE,
)
_DATE_CLAUSE = re.compile(r"[,;。!?！？；，]")


def stated_coverage_dates(query):
    text = without_quoted_titles(query)
    for match, bounds in stated_date_literals(text):
        prefix = _DATE_CLAUSE.split(text[: match.start()])[-1]
        suffix = _DATE_CLAUSE.split(text[match.end() :], maxsplit=1)[0]
        if not _CATALOG_DATE_ROLE.search(prefix + " " + suffix):
            yield match, bounds
