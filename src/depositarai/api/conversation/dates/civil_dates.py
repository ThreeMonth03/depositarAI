"""Parse civil date literals, scope, and period endpoints."""

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from depositarai.api.conversation.wire.notice_codes import coded
from depositarai.catalog.names import one_of, read_names, word_key
from depositarai.conditions.predicates import date_bounds

from .calendar_cache import _memoize_for_turn
from .calendar_eras import (
    _CE,
    _DIGITS,
    _ERA,
    _ERA_NAMES,
    _JAPANESE,
    _JAPANESE_ERAS,
    _NUMBER,
    _ROC,
    FISCAL_YEAR,
    _checked_civil_value,
    _civil_value,
    _gregorian_year,
    era_key,
    number,
)
from .calendar_masking import (
    _NUMERIC_COMPARISON,
    BOOK_TITLE,
    _quantity_spans,
    without_quantities,
    without_titles,
)

_MALFORMED_ERA_YEAR = re.compile(
    rf"(?:{_JAPANESE})\s*(?:[-−]\s*{_NUMBER}|[0-9]{{5,}})\s*年"
)
# Reject the whole invalid operand before scanning can read its suffix as a
# separate, unmarked Gregorian year.
_MALFORMED_CIVIL_YEAR = re.compile(
    rf"(?:{_ROC}|{_CE})\s*(?:[-−]\s*(?:[0-9]+|{_NUMBER})|[0-9]{{5,}})"
    r"(?=\s*年(?!\s*[級级])|$)",
    re.IGNORECASE,
)
_DATE = re.compile(
    rf"(?:(?P<leading_month>{_NUMBER})\s*月(?:份)?\s*+(?:,\s*+)?)?"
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
    r"(?:最近|近期|過去|过去|未來|未来|(?<!附)近|前|後|后|每|連續|连续|第|"
    r"[這这那同某該该本下]|(?<!加)上|為期|为期|長達|长达|相隔|至少|至多|最多|"
    r"超[過过]|不到|不足|[須须][滿满]|[約约])\s*$"
)
_RELATIVE_SUFFIX = re.compile(r"\s*(?:前|後|后|來|来|內|内)")
# The whole text between two dates of one range: 2025年到2020年, 2020-2025年.
_RANGE_LINK = re.compile(
    r"\s*(?:起\s*)?(?:倒推到|往回到|回溯至|到|至|~|〜|—|–|-|"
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
_HALF_YEAR = r"半\s*年"
_COMPLEX_TIME_QUALIFIERS = (
    rf"{_EXACT_ERA_QUALIFIERS}|{_HALF_YEAR}|初|底|末|春|夏|秋|冬|季"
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
    rf"[初底末春夏秋冬季](?=的|\W|$)|(?:[上下]\s*)?{_HALF_YEAR}|季度|"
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
_START_PREFIX = re.compile(
    r"(?:從|从|自|始於|始于|\b(?:since|from|starting(?:\s+on)?))\s*$",
    re.IGNORECASE,
)
_START_SUFFIX = re.compile(
    r"\s*(?:起|開始|开始|以後|以后|之後|之后|後|后|\bonward[s]?\b)",
    re.IGNORECASE,
)
# 四季 means all four seasons. Only 第 can make 四 an ordinal here.
_YEAR_PART = re.compile(
    rf"\s*(?:(?:第\s*|(?=[1-4一二三]))(?P<quarter>[1-4一二三四])\s*季度?|"
    rf"(?P<half>[上下])\s*{_HALF_YEAR}|"
    r"(?<![a-z0-9])Q(?P<quarter_code>[1-4])(?![a-z0-9]))",
    re.I,
)
# A bare 一季 can also be the end of 上一季. Keep its relative reading.
YEAR_PART = re.compile(rf"(?![\s一二三]){_YEAR_PART.pattern}", re.I)
# Name winter by its December. Winter 2023 ends in February 2024.
_SEASONS = {
    word_key(name): (int(start), int(end))
    for name, (start, end) in read_names(
        "season",
        {"3", "5", "6", "8", "9", "11", "12", "2"},
    )["names"].items()
}
_SEASON = re.compile(
    rf"\s*(?:的\s*)?({one_of(_SEASONS)})(?:季|天)(?!{_RANGE_LINK.pattern})",
    re.I,
)
_SHARED_YEAR_MONTH = re.compile(
    rf"\s*(?:到|至|~|〜|–|—)\s*(?P<month>{_NUMBER})\s*月"
    rf"(?:\s*(?P<day>{_NUMBER})\s*[日號号])?"
)
_SHARED_MONTH_DAY = re.compile(
    rf"\s*(?:到|至|~|～|〜|–|—|-)\s*(?P<day>{_NUMBER})\s*[日號号]"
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


def lunar_date_text(query: str):
    """Read literal lunar wording without converting it to a civil date."""
    spans = BOOK_TITLE.split(query)
    for pattern in (_LUNAR_RANGE, _LUNAR_SPAN, _LUNAR_DATE):
        for span in spans:
            if match := pattern.search(span):
                return match[0]
    return None


class _ReversedRange(NamedTuple):
    span: tuple[int, int]
    start: str
    end: str


@dataclass(frozen=True)
class CalendarText:
    reason: str = ""
    notices: tuple[str, ...] = ()
    exact: str | None = None
    # The words before and after the exact date.
    exact_context: tuple[str, str] | None = None
    reversed_range: _ReversedRange | None = None


def _duration(query: str, match: re.Match[str]):
    """Whether an unmarked year is a duration, as in 近3年 or 5年前."""
    return bool(
        _RELATIVE_PREFIX.search(query[: match.start()])
        or _RELATIVE_SUFFIX.match(query, match.end())
    )


def _date_end(query: str, match: re.Match[str]):
    # In 2024年1月至3月,2025年 the 3月 already belongs to 2024.
    at = match.end()
    if match["month"] or _dated_iso(match):
        end = _shared_end(query, match)
    elif match["year"] and not match["leading_month"]:
        end = _COMPACT_MONTH_RANGE.match(query, at)
    else:
        end = None
    return end.end() if end else at


def _quantity_year(
    match: re.Match[str], quantities: Iterable[tuple[int, int]]
):
    return (
        match["iso"]
        and not _dated_iso(match)
        and any(
            start <= match.start() and match.end() <= end
            for start, end in quantities
        )
    )


@_memoize_for_turn
def _date_matches(query: str):
    # Keep the original matches and offsets for date scopes and corrections.
    quantities = _quantity_spans(query)
    matches = []
    at = 0
    while match := _DATE.search(query, at):
        at = match.end()
        if match["era"] and _era(match) is None:
            continue
        at = _date_end(query, match)
        if _quantity_year(match, quantities):
            continue
        matches.append(match)
    return tuple(matches)


def _civil_matches(query: str, inferred: Collection[tuple[int, int]] = ()):
    return [
        match
        for match in _date_matches(query)
        if (
            match["year"]
            and (
                match["era"]
                or match.span() in inferred
                or _unmarked_year(match)
            )
        )
        or (match["iso"] and (_dated_iso(match) or match[0] == query))
    ]


def _unmarked_year(match: re.Match[str]):
    try:
        written = match["year"]
        return (written.isascii() and len(written) == 4) or (
            number(written) >= 1000
        )
    except ValueError:
        return False


def _dated_iso(match: re.Match[str]):
    value = match["iso"] or ""
    return "-" in value or "/" in value


def _short_year_value(query: str, match: re.Match[str]):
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


def _short_year_eras(match: re.Match[str]):
    eras = []
    for era in ("roc", "ce"):
        try:
            _checked_civil_value(match, era)
        except ValueError:
            continue
        eras.append(era)
    return eras


def _inherited_eras(query: str):
    inferred = {}
    for first, last in _linked_date_pairs(query, _SHARED_ERA_LINK):
        for match, other in ((first, last), (last, first)):
            era = _inherited_era(query, match, other)
            if era:
                inferred[match.span()] = era
    return inferred


def _inherited_era(query: str, match: re.Match[str], other: re.Match[str]):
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


def _catalog_era(
    year: int, eras: Sequence[str], coverage_years: tuple[int, int] | None
):
    if not coverage_years or "roc" not in eras:
        return None
    first, last = coverage_years
    if first <= year + 1911 <= last and not first <= year <= last:
        return "roc"
    return None


def _short_year_era(
    match: re.Match[str], year: int, coverage_years: tuple[int, int] | None
):
    eras = _short_year_eras(match)
    era = _catalog_era(year, eras, coverage_years)
    if era in eras:
        return era, ""
    if len(eras) == 1:
        return eras[0], ""
    return None, "ambiguous_era" if eras else "invalid_date"


def _resolve_short_years(
    query: str, coverage_years: tuple[int, int] | None = None
):
    """Return the era of each short year, or the reason that one has none."""
    inferred = _inherited_eras(query)
    fiscal_years = list(FISCAL_YEAR.finditer(query))
    for match in _date_matches(query):
        if (
            not match["year"]
            or match["era"]
            or match.span() in inferred
            or _duration(query, match)
            or _within(match, fiscal_years)
        ):
            continue
        try:
            year = _short_year_value(query, match)
        except ValueError:
            return inferred, "invalid_date"
        if year is None or _unmarked_year(match):
            continue
        era, reason = _short_year_era(match, year, coverage_years)
        if reason:
            return inferred, reason
        inferred[match.span()] = era
    return inferred, ""


def _within(match: re.Match[str], spans: Sequence[re.Match[str]]):
    return any(span.start() <= match.start() < span.end() for span in spans)


def _civil_dates(
    matches: Sequence[re.Match[str]], inferred: Mapping[tuple[int, int], str]
):
    """Return the Gregorian dates and a notice for each converted year."""
    dates, notices = [], []
    for match in matches:
        if match["iso"]:
            value = _civil_value(match, None)
        else:
            era = _era(match) or inferred.get(match.span())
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
        date_bounds(value)
        dates.append(value)
    return dates, notices


def _start_word(text: str, match: re.Match[str]):
    return _START_PREFIX.search(text[: match.start()]) or _START_SUFFIX.match(
        text, match.end()
    )


def _civil_year(query: str, match: re.Match[str]):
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


@_memoize_for_turn
def stated_years(query: str):
    """Find whole year/date literals, keeping their spans for range wording."""
    found = []
    for match in _date_matches(query):
        try:
            year = _civil_year(query, match)
        except ValueError:
            continue
        if year is not None and 1 <= year <= 9999:
            found.append((match, year))
    return tuple(found)


def compares_quantities(query: str):
    """Recognize numeric limits outside stated dates and titled works."""
    text = without_titles(query)
    for match, _ in reversed(stated_years(text)):
        text = text[: match.start()] + "#" + text[match.end() :]
    return bool(_NUMERIC_COMPARISON.search(text))


_DATE_EDIT = (
    r"(?:改查|改看|改成|改[為为]|[換换]成|[縮缩]到|只查|只要|"
    r"(?:把\s*)?(?:日期|時間|时间)\s*(?:改[為为成]|[縮缩]到))"
)
_DATE_EDIT_PREFIX = re.compile(rf"^(?:[請请]\s*)?{_DATE_EDIT}\s*")
_BEFORE_DATE_EDIT = re.compile(rf"{_DATE_EDIT}\s*$")


def date_edit_text(query: str):
    """Remove only the prefix and punctuation of a possible date reply."""
    return _DATE_EDIT_PREFIX.sub("", query.rstrip(" .!?。")).strip()


def _year_part_bounds(year: int, part: re.Match[str]):
    quarter = part["quarter"] or part["quarter_code"]
    if quarter:
        first = 3 * number(quarter) - 2
        last = first + 2
    else:
        first = 1 if part["half"] == "上" else 7
        last = first + 5
    return _month_bounds(year, first, last)


def _civil_period(query: str, match: re.Match[str], year: int):
    era = _era(match) if match["year"] else None
    value = (
        _checked_civil_value(match, era)
        if era in _JAPANESE_ERAS
        else _civil_value(match, year)
    )
    start, end, precision = date_bounds(value)
    span = match.span()
    if precision != "year":
        return span, (start, end)
    if part := _YEAR_PART.match(query, match.end()):
        return (span[0], part.end()), _year_part_bounds(year, part)
    if match["year"] and (season := _SEASON.match(query, match.end())):
        months = _SEASONS.get(word_key(season[1]))
        if months is None:
            raise ValueError("unknown season")
        bounds = _month_bounds(year, *months)
        return (span[0], season.end()), bounds
    if (
        not _SEASONS
        and match["year"]
        and re.match(r"\s*(?:的\s*)?(?!四季)[^\W\d_]季", query[match.end() :])
    ):
        raise ValueError("unknown season")
    if months := _compact_months(query, match, year):
        return (span[0], months[0]), months[1]
    return span, (start, end)


def _compact_months(query: str, match: re.Match[str], year: int):
    if not match["year"] or match["month"]:
        return None
    months = _COMPACT_MONTH_RANGE.match(query, match.end())
    if not months or months["day"]:
        return None
    try:
        first, last = number(months["first"]), number(months["month"])
    except ValueError:
        return None
    if 1 <= first <= last <= 12:
        return months.end(), _month_bounds(year, first, last)
    return None


def _month_bounds(year: int, first: int, last: int):
    start = date_bounds(f"{year:04d}-{first:02d}")[0]
    end = date_bounds(f"{year + (last < first):04d}-{last:02d}")[1]
    return start, end


def _shared_end(query: str, match: re.Match[str]):
    """Find an end that leaves out the year, or the year and the month."""
    end = _SHARED_YEAR_MONTH.match(query, match.end())
    iso = match["iso"] or ""
    has_day = match["day"] or iso.count("-") == 2 or iso.count("/") == 2
    if end is None and has_day:
        end = _SHARED_MONTH_DAY.match(query, match.end())
        # 5月1日-5號測站 names station 5, and 5月1號到5號 a range.
        if end and end[0][-1] in "號号" and match[0][-1] not in "號号":
            return None
    return end


def _shared_end_value(match: re.Match[str], end: re.Match[str], year: int):
    if end.re is _SHARED_YEAR_MONTH:
        return _civil_value(end, year)
    month = _civil_value(match, year).rsplit("-", 1)[0]
    return f"{month}-{number(end['day']):02d}"


def _shared_month_range(query: str, match: re.Match[str], year: int):
    """Use the written year and month for an end that leaves them out."""
    end = _shared_end(query, match)
    if not end:
        return None
    try:
        start, _, precision = date_bounds(_civil_value(match, year))
        last = date_bounds(_shared_end_value(match, end, year))[1]
    except ValueError:
        return None
    if precision in {"month", "day"} and start <= last:
        return start, last
    return None


def stated_month_ranges(query: str):
    ranges = set()
    for match, year in stated_years(query):
        if months := _compact_months(query, match, year):
            ranges.add(months[1])
        if shared := _shared_month_range(query, match, year):
            ranges.add(shared)
    return ranges


def _period_bounds(
    query: str,
    first: re.Match[str],
    last: re.Match[str],
    dates: Mapping[tuple[int, int], tuple[int, int]],
):
    if first.span() in dates and last.span() in dates:
        low, first_end = dates[first.span()]
        last_start, high = dates[last.span()]
        if high < low:
            return last_start, first_end
        return low, high
    start = _range_endpoint(query, first, last)
    end = _range_endpoint(query, last, first)
    if start is None or end is None:
        return None
    return date_bounds(start)[0], date_bounds(end)[1]


def stated_civil_periods(query: str):
    """Read explicit civil dates and periods as ordinal bounds."""
    years = stated_years(query)
    dates = {}
    ends = {}
    for match, year in years:
        try:
            span, bounds = _civil_period(query, match, year)
        except ValueError:
            continue
        dates[match.span()] = bounds
        ends[match.span()] = span[1]

    periods, endpoints = set(), set()
    for first, last in _linked_date_pairs(query, _RANGE_LINK, ends):
        try:
            bounds = _period_bounds(query, first, last, dates)
        except ValueError:
            continue
        if bounds is not None:
            periods.add(bounds)
            endpoints.update((first.span(), last.span()))
    for match, year in years:
        if match.span() in dates and match.span() not in endpoints:
            bounds = dates[match.span()]
            periods.add(_shared_month_range(query, match, year) or bounds)
    return periods


def _literal_years(query: str):
    years = {
        match.span(): (match, year)
        for match, year in stated_years(query)
        if _written_date(query, match)
    }
    inferred, _ = _resolve_short_years(query)
    for match in _date_matches(query) if inferred else ():
        span = match.span()
        if (era := inferred.get(span)) is None:
            continue
        try:
            years[span] = match, _gregorian_year(number(match["year"]), era)
        except ValueError:
            continue
    return sorted(years.items())


def stated_date_literals(query: str):
    """Return each full literal's span and its inclusive ordinal bounds."""
    for _, (match, year) in _literal_years(query):
        try:
            yield _civil_period(query, match, year)
        except ValueError:
            continue
        if (match["month"] or _dated_iso(match)) and (
            end := _shared_end(query, match)
        ):
            try:
                value = _shared_end_value(match, end, year)
                yield end.span(), date_bounds(value)[:2]
            except ValueError:
                continue


def _written_date(query: str, match: re.Match[str]):
    if match["year"] or _dated_iso(match) or match.start() == 0:
        return True
    # A bare number glued to a topic can be part of its name.
    return (
        not query[match.start() - 1].isalnum()
        or query[match.end() :].startswith("的")
        or _adjacent_date_modifier(without_quantities(query), match)
    )


def _range_pairs(query: str):
    """Yield consecutive date matches joined only by a range connector."""
    return _linked_date_pairs(query, _RANGE_LINK)


def _linked_date_pairs(
    query: str,
    connector: re.Pattern[str],
    ends: Mapping[tuple[int, int], int] | None = None,
):
    matches = _date_matches(query)
    for first, second in zip(matches, matches[1:]):
        end = ends.get(first.span(), first.end()) if ends else first.end()
        if connector.fullmatch(query, end, second.start()):
            yield first, second


def _era(match: re.Match[str]):
    era = match["era"]
    if not era:
        return None
    return _ERA_NAMES.get(era_key(era))


def _range_endpoint(query: str, match: re.Match[str], other: re.Match[str]):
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


_COVERAGE_LINK = re.compile(rf"{_RANGE_LINK.pattern}|\s+and\s+", re.I)


def _reversed_range(query: str) -> _ReversedRange | None:
    """Return the span and ordered endpoints of a descending civil range."""
    for first, second in _linked_date_pairs(query, _COVERAGE_LINK):
        connector = " ".join(
            query[first.end() : second.start()].lower().split()
        )
        # "2025 and 2020" can name two years for comparison.
        # "Between 2025 and 2020" needs a correction notice.
        if connector == "and" and not re.search(
            r"\bbetween\s*$", query[: first.start()], re.I
        ):
            continue
        if (bounds := _stated_range_bounds(query, first, second)) and (
            date_bounds(bounds[0])[0] > date_bounds(bounds[1])[1]
        ):
            return _ReversedRange(
                (first.start(), second.end()), bounds[1], bounds[0]
            )
    return None


def _bare_range_year(match: re.Match[str]):
    text = match[0]
    return text if re.fullmatch(r"[12][0-9]{3}", text) else None


def _stated_range_bounds(text: str, first: re.Match[str], last: re.Match[str]):
    try:
        low = _range_endpoint(text, first, last) or _bare_range_year(first)
        high = _range_endpoint(text, last, first) or _bare_range_year(last)
    except ValueError:
        return None
    return (low, high) if low and high else None


def _adjacent_date_modifier(query: str, match: re.Match[str]):
    prefix = query[: match.start()].rstrip(" ,;。!?、:()「」『』")
    prefix = _BEFORE_DATE_EDIT.sub("", prefix).strip()
    suffix = query[match.end() :].lstrip(" ,;。!?、:()「」『』")
    return (
        _DATE_PREFIX.search(prefix)
        or _DATE_SUFFIX.match(suffix)
        or _YEAR_PART.match(suffix)
        or _SEASON.match(suffix)
        or _SHARED_YEAR_MONTH.match(suffix)
        or _start_word(query, match)
    )


def modified_date_scope(query: str, matches: Sequence[re.Match[str]]):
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


def _exact_date_context(
    query: str, source: str, matches: Sequence[re.Match[str]]
):
    if len(matches) != 1:
        return None
    match = matches[0]
    scope = without_quantities(query)
    prefix = scope[: match.start()]
    suffix = scope[match.end() :]
    qualifiers = (
        _ERA_QUALIFIERS
        if _era(match) in _JAPANESE_ERAS
        else _EXACT_TIME_QUALIFIERS
    )
    if qualifiers.search(prefix + " " + suffix) or modified_date_scope(
        query, matches
    ):
        return None
    return source[: match.start()].strip(), source[match.end() :].strip(
        " .!?。"
    )


def _civil_calendar(
    query: str,
    unquoted: str,
    dates: Sequence[str],
    matches: Sequence[re.Match[str]],
    notices: Sequence[str],
):
    if len(matches) == 1 and any(
        _UNRESOLVED_ONE_YEAR.search(modifier[0])
        for modifier in _NONEXCLUSIVE_PERIOD.finditer(
            without_quantities(unquoted)
        )
    ):
        return CalendarText("ambiguous_time")
    context = _exact_date_context(unquoted, query, matches)
    return CalendarText(
        notices=tuple(notices[:4]),
        exact=dates[0] if context is not None else None,
        exact_context=context,
    )


_COMPACT_MONTH_RANGE = re.compile(
    rf"\s*(?P<first>{_NUMBER}){_SHARED_YEAR_MONTH.pattern}"
)
