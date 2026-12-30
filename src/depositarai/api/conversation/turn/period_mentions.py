"""Read periods in a message and keep their original offsets."""

import re
from collections.abc import Iterable, Sequence
from dataclasses import replace
from itertools import pairwise

from depositarai.api.conversation import cues
from depositarai.api.conversation.dates.calendar import checked_calendar
from depositarai.api.conversation.dates.calendar_eras import _ERA
from depositarai.api.conversation.dates.calendar_masking import (
    catalog_date_clause,
    same_clause,
    without_titles,
)
from depositarai.api.conversation.dates.calendar_ranges import (
    _MONTH_WORD,
    open_bound_parts,
)
from depositarai.api.conversation.dates.civil_dates import (
    _RANGE_LINK,
    _RELATIVE_PREFIX,
    YEAR_PART,
    _date_matches,
    _resolve_short_years,
    lunar_date_text,
    stated_years,
)
from depositarai.api.conversation.dates.time import (
    _E,
    _N,
    _NAMED_RE,
    _PERIODS,
    _TO_DATE,
    RelativeTime,
    literal_spec,
    relative_spans,
    resolve_relative,
)
from depositarai.api.conversation.wire.types import (
    MAX_CONDITION_YEAR,
    MIN_CONDITION_YEAR,
)
from depositarai.api.shared.dates import Interval
from depositarai.catalog.names import one_of, word_key

from .condition_names import lifts_value
from .file_polarity import continues_list
from .mention_parts import (
    MAX_MENTIONS,
    Cue,
    Found,
    _without_values,
    kept_or,
    unread,
)
from .operands import Operand, bare_recent_spans
from .time_cues import (
    _COMPOUND_PERIOD_SUFFIX,
    Guard,
    near_time_bound,
    range_operands,
    replaces_period,
    time_guard,
)
from .wording import adds_period, refusal

_YEARS = range(MIN_CONDITION_YEAR, MAX_CONDITION_YEAR + 1)


_MONTH_NUMBER = r"(?:1[0-2]|[1-9]|十[一二]?|[一二三四五六七八九])"
THAT_YEAR = r"(?:同一?|那一?|[該该當当])年度?\s*的?\s*"
OF_THAT_YEAR = r"\s+of\s+(?:that|the(?:\s+same)?)\s+year\b"
_HALVES = one_of(word for word, rank in cues._ORDINALS.items() if rank <= 2)
# A part of a year that takes its year from the search in force.
YEARLESS = re.compile(
    rf"(?:{THAT_YEAR}|(?<![\d年]))"
    rf"(?:(?P<first_month>{_MONTH_NUMBER})\s*(?P<link>[到至~～-])\s*)?"
    rf"{_MONTH_NUMBER}\s*月"
    rf"|(?:{THAT_YEAR})?{YEAR_PART.pattern}(?:{OF_THAT_YEAR})?"
    rf"|(?!may\s+(?!to\b|through\b|until\b|of\b)\w){_MONTH_WORD}(?:{OF_THAT_YEAR})?"
    rf"|(?:the\s+)?(?P<english_half>{_HALVES})\s+half{OF_THAT_YEAR}",
    re.I,
)
_OTHER_NUMBER = re.compile(r"\d|[一二三四五六七八九十][日號号]")
_TO_MONTH = re.compile(
    rf"(?:\s*\d{{1,2}}\s*[日號号])?{_RANGE_LINK.pattern}", re.I
)
_WITHIN = r"\s*(?:以?[內内]|[間间]?以?[來来])"
_YEAR_NAMES = one_of(_PERIODS["year_part"]).replace(r"\ ", r"\s+")
_NAMED_YEAR = rf"(?:{_YEAR_NAMES}|(?:1[6-9]|20)\d\d)"
_PAST = (
    r"\b(?:past|last|previous|preceding|prior|trailing|within)\s+(?:the\s+)?"
)
_ROC_YEAR = re.compile(r"(?<![\d國国])(?<![國国]\s)1\d\d(?!\d)")
_ROC_RANGE_START = re.compile(
    rf"{_ROC_YEAR.pattern}(?:{_RANGE_LINK.pattern})$", re.I
)
_TO_NOW = (
    r"\s*(?:[至迄]今(?![天年月週周])|[到至]\s*(?:[現现]在|目前)"
    r"|\b(?:to|until|till|through)\s+(?:now|(?:the\s+)?present)\b"
    r"|\bto\s+date\b(?!\s+of\b))"
)
# The last words of a period that ends today.
UNTIL_NOW = re.compile(rf"(?:{_TO_NOW}|[到至]今[天日]|\btoday)\s*$", re.I)
# Only "from" makes a period of "last year on". 去年到現在的比較 can compare
# two moments.
_RELATIVE_TO_NOW = re.compile(
    rf"(?P<unsure>\s+on(?=\s*(?:[,.!?;]|$))|{_TO_NOW}(?=\s*的?\s*比[較较]))"
    rf"|{_TO_NOW}",
    re.I,
)
_FROM = re.compile(r"(?:\bfrom|[從从自])\s*$", re.I)
_OF_YEAR = (
    r"\s+(?:of\s+)?(?P<year>(?:1[6-9]|20)\d\d)(?![a-z\d]|\s*年|[-–~/]\d)"
)
_QUARTERS = re.compile(
    rf"(?<![a-z0-9])Q(?P<first>[1-4])(?P<link>{_RANGE_LINK.pattern})"
    rf"Q(?P<last>[1-4]){_OF_YEAR}",
    re.I,
)
# 去年底, 今年年初 and 2019年底 give the whole year, and 上月底 the month. The
# word behind them must be one of these, because 底泥 and 初級 are subjects.
_EDGE = re.compile(
    rf"(?P<period>{_NAMED_RE.pattern}|{_N}\s*[年月])\s*年?[初底末]"
    r"(?=[的到至及和與与或前後后以之起開开\Wa-z]|$)",
    re.I,
)
# What stands before the last period of a range: 去年底到, 2018至民國.
_RANGE_START = re.compile(
    rf"(?:{_N}|[年月起初底末]){_RANGE_LINK.pattern}(?:{_ERA}|[\w\s]*年)?\s*$",
    re.I,
)
# Each wording has a plain form that the shared readers know.
_PLAIN_FORMS = tuple(
    (re.compile(pattern, re.I), form)
    for pattern, form in (
        (
            # 民國110年內 and 2015年內 name a year, not a duration.
            rf"(?<![近去第每數数幾几多國国\d])(?<![國国]\s)(?P<this>[這这]\s*)?"
            rf"(?!\d{{3}})(?P<number>{_N})\s*(?:[個个]\s*)?"
            rf"(?P<unit>[年月週周天])(?(this)(?:{_WITHIN})?|{_WITHIN})",
            r"近\g<number>\g<unit>",
        ),
        (rf"{_PAST}(?P<n>{_E})\s+yrs?\b", r"past \g<n> years"),
        (r"\ba\s+year\s+ago\b", "1 year ago"),
        (r"\b(?:the\s+)?year\s+before\s+last\b", "2 years ago"),
        (r"\bcurrent\s+year\b", "this year"),
        (
            rf"(?<![a-z0-9])Q(?P<quarter>[1-4]){_OF_YEAR}",
            r"\g<year> Q\g<quarter>",
        ),
        *(
            (
                rf"\b(?:the\s+)?{re.escape(ordinal)}\s+quarter\s+of\s+"
                rf"(?P<year>{_NAMED_YEAR})\b",
                rf"\g<year>年第{index}季",
            )
            for ordinal, index in cues._ORDINALS.items()
            if index <= 4
        ),
        *(
            (
                rf"\b(?:the\s+)?{re.escape(ordinal)}\s+half\s+of\s+"
                rf"(?P<year>{_NAMED_YEAR})\b",
                rf"\g<year>年{'上下'[index - 1]}半年",
            )
            for ordinal, index in cues._ORDINALS.items()
            if index <= 2
        ),
        (
            rf"{_PAST}(?P<n>{_E})\s+(?P<unit>year|month|week|day)s?\b",
            r"past \g<n> \g<unit>s",
        ),
        (r"\bpast\s+(?P<unit>year|month)\b", r"past 1 \g<unit>"),
        (r"\b(?:past|last)\s+decade\b", "past 10 years"),
        ("大前年", "三年前"),
        # 那2016年呢 opens with a particle; 那3年 is a duration.
        (r"(?<!\w)那(?:[麼么])?(?=\s*[0-9]{3,4}\s*[年/-])", ","),
        # After a written day, the week before it needs no clock.
        (r"(?<![\d日號号])(?<![\d日號号]\s)前\s*[一1]\s*[週周]", "上週"),
        (rf"(?<=[年度前])[\s的(]+(?={YEARLESS.pattern})", " "),
        (
            rf"\b(?P<year>{_NAMED_YEAR})\s+in\s+(?P<month>{_MONTH_WORD})",
            r"\g<month> \g<year>",
        ),
        (
            rf"(?P<month>{_MONTH_WORD})\s+of\s+(?={_NAMED_YEAR}\b)",
            r"\g<month> ",
        ),
        (
            r"(?:(?<=\d)|(?<=\d[年月日號号])|(?<=\d\s[年月日號号]))"
            rf"{_TO_NOW}",
            "到今天",
        ),
        (
            r"(?<!\d)(?P<ten>[12]\d\d)0(?:\s*年代|s\b)"
            r"(?!\s*(?:[到至~–-]|(?:to|through|until)\b))",
            r"\g<ten>0年到\g<ten>9年",
        ),
        # The calendar reads 為 2015 and 為2015年 as a year, but not 為2015.
        (r"(?<=[是為为])[12]\d{3}(?!\s*[\d年/.-])", r"\g<0>年"),
        (
            # Reserve YYYY-01 through YYYY-31 for months, even invalid ones.
            rf"(?<![\w-])(?P<first>(?P<century>(?P<old>1[6-9])|20)\d\d(?:\s*年)?"
            rf"(?:{_RANGE_LINK.pattern}))(?!(?<=-)(?:[0-2]\d|3[01])"
            r"(?!\s*(?:年|[學学]年度)))"
            r"(?P<last>(?(old)[3-9]|\d)\d)"
            r"(?=\s*(?:年|[學学]年度)|(?<=1[3-9]|[2-9]\d)(?![a-z\d%-]|\s*[月個个]))",
            r"\g<first>\g<century>\g<last>",
        ),
    )
)
# Pointing words, an amount and a unit make a period, in any combination.
_HAN = (
    r"(?:\d{1,2}(?!\d)"
    r"|[〇零一二三四五六七八九十百兩两幾几數数多好半餘余]{1,5})"
)
_UNIT = (
    r"(?:年代|[學学]?年度?|[學学]?期(?![間间刊末望限待貨货])|季度?|月|[週周]"
    r"|世[紀纪])"
)
_EN_UNIT = (
    r"(?:years?|yrs?|quarters?|months?|weeks?|decades?|centur(?:y|ies)"
    r"|spring|summer|autumn|winter)\b"
)
_EN_AMOUNT = (
    rf"(?:(?:{_E}|an?|the|few|several|couple|of|half|dozen|calendar"
    r"|fiscal|[a-z]+teen|[a-z]+ty|eleven|twelve)[\s-]+)"
)
# Consume even an unfinished run so no suffix starts a second scan.
_PERIOD = re.compile(
    r"(?:(?:最近|[過过]去|大前|(?<![提以之])前|[上下後后這这那本當当隔同去今明近]"
    rf"|(?<![這这那本每上下第一\d])次)(?:\s*+的)?\s*+)++(?P<unit>(?:{_HAN}\s*"
    rf"(?:[至到~-]\s*{_HAN}\s*)?)?(?:[個个]\s*)?{_UNIT}(?![齡龄級级輕轻])[初底來来]?)?"
    rf"|(?P<plain>(?<![\d第])(?:\d{{3,4}}|{_HAN})\s*(?:[個个]\s*)?"
    rf"(?:年代|世[紀纪]|{_UNIT}\s*(?:多|[以之]?[內内來来前後后間间])+)"
    r"|(?<![\d年])年[初底]"
    r"|\b(?:past|last|previous|preceding|prior|trailing|recent|next|following"
    rf"|coming|this|current|within)[\s-]+{_EN_AMOUNT}{{0,4}}{_EN_UNIT}"
    rf"|\b{_EN_AMOUNT}{{1,4}}{_EN_UNIT}\s+(?:ago|back|before|earlier|later)\b"
    r"|\b\w+(?:st|nd|rd|th)[\s-]+centur(?:y|ies)\b|(?<!\w)['’]?\d{1,3}0s\b"
    r"|(?<!\w)['’]\d\d\b)",
    re.I | re.A,
)


def periods(text: str):
    for match in _PERIOD.finditer(text):
        if match["unit"] or match["plain"]:
            yield match


# 2020年前五年 is five years, not every year before 2020.
COUNT_FROM_DATE = re.compile(
    rf"\s*[以之]?[前後后]\s*(?:\d{{1,3}}|{_HAN})\s*(?:[個个]\s*)?[年月日天週周]"
)
# The shared readers take 兩三年 for 23 years.
APPROXIMATE = re.compile(
    r"[幾几數数多好餘余]|近[年月]|^recent\s+(?:years|months|weeks)|年代|世[紀纪]|\ds$|[至到~-](?!今|to\b|date)"
    r"|(?<![一二三四五六七八九〇零])[一二三四五六七八九兩两]{2}\s*[個个]?\s*[年月週周]"
)
_START = (
    r"(?P<start>起始|[開开]始|起[點点]|下限|"
    r"(?<![-\w])(?:start|beginning|lower)\b)"
)
_END = r"(?:[結结]束|[終终][止點点]|上限|(?<![-\w])(?:end|upper)\b)"
_BOUND_BEFORE = re.compile(
    rf"(?:{_START}|{_END})(?:\s|年份?|日期?|[時时][間间]|[的改挪移延定]|"
    r"[設设調调]整?|[成到至為为是在:=]|"
    r"\b(?:date|year|bound(?:ary)?|it|should|be|is|to|in|at|on|as)\b)*$",
    re.I,
)
_BOUND_AFTER = re.compile(
    rf"\s*年?\s*(?:[當当]作?|[作做]?[為为]|\bas\b)?\s*(?:the\s+)?(?:new\s+)?"
    rf"(?:{_START}|{_END})(?:\s*(?:date|year|日期?|年份?))?\s*"
    r"(?=$|[,;.。!?])",
    re.I,
)


# An open end such as 2012+ or ~2012, around the date itself.
OPEN_SYMBOL = re.compile(
    r"(?:[<>≤≥~～〜→]\s*|(?<!\w)[–—-])\0"
    r"|\0\s*年?\s*(?:[+~～〜→]|[–—-](?!\s+\w))(?!\s*\d)"
)


def plain_forms(query: str):
    """Yield spans such as 五年內 with a form that the shared readers know."""
    # 民國九十九年 is a written year, not the end of 十九年內.
    years = [match.span() for match, _ in stated_years(query)]
    for pattern, form in _PLAIN_FORMS:
        for match in pattern.finditer(query):
            start, end = match.span()
            if "number" not in form or not any(
                start < last and first < end for first, last in years
            ):
                yield (start, end), match.expand(form)
    yield from _shared_years(query)


def _shared_years(query: str):
    """Give the year behind a range to both quarters: Q2 to Q4 of 2020.

    "Q4 to Q1 2021" is in two years. A year before the range, in any form, can
    be that of the first quarter, and "or earlier" leaves one end open.
    """
    for match in _QUARTERS.finditer(query):
        before, after = query[: match.start()], query[match.end() :]
        if (
            match["first"] <= match["last"]
            and not (names_year(before) or re.search(r"\d{3}|年", before))
            and not any(open_bound_parts(_FROM.sub("", before), after))
        ):
            form = r"\g<year> Q\g<first>\g<link>\g<year> Q\g<last>"
            yield match.span(), match.expand(form)


def era_forms(query: str, years: Sequence[int]):
    """Yield each year such as 113年 that only the ROC calendar explains.

    With fewer than three digits, 30年 is more often a duration.
    """
    inferred, _ = _resolve_short_years(
        without_titles(query), (years[0], years[-1])
    )
    for start, _ in inferred:
        if _ROC_YEAR.match(query, start):
            if first := _ROC_RANGE_START.search(query[:start]):
                yield (first.start(), first.start() + 1), "民國1"
            yield (start, start + 1), "民國1"


def bound_noun(before: str, after: str):
    """Read which end of the period the wording names, if any."""
    if match := _BOUND_BEFORE.search(before) or _BOUND_AFTER.match(after):
        return "start" if match["start"] else "end"
    return None


def committed_year(time: Interval | None, query: str) -> str | None:
    """Return the year of the period in force.

    If the period crosses New Year, only a month alone gets a year from it.
    January of 2021-12 to 2022-02 is January 2022. A list, a range, a day or
    a month that the period has twice or never gets none.
    """
    if not (time and time.start and time.end):
        return None
    first, last = time.start[:4], time.end[:4]
    if first == last:
        return first
    parts = [*YEARLESS.finditer(without_titles(query))]
    if int(last) - int(first) > 1 or len(parts) != 1:
        return None
    [part] = parts
    around = f"{query[: part.start()]} {query[part.end() :]}"
    if _OTHER_NUMBER.search(around) or _TO_MONTH.match(query, part.end()):
        return None
    start, end = time.start[:7], time.end[:7]
    years = [
        year
        for year in (first, last)
        if (month := checked_calendar(_part_of_year(part, year)).exact)
        and start <= month
        and month[: len(end)] <= end
    ]
    return years[0] if len(years) == 1 else None


def names_year(text: str):
    """Whether a month or a quarter takes its year from the text itself.

    Even an unsupported period such as 明年 owns its quarter.
    """
    return bool(relative_spans(text) or stated_years(text))


def _edges(query: str):
    """Yield 去年底 or 上月初 with its whole period, outside a title.

    去年底到今年底前 stays, because 今年前 would be every year until this one.
    """
    unquoted = cues._without_quoted_text(query)
    for edge in _EDGE.finditer(query):
        start, end = edge.span()
        bare = re.match("[前後后]", query[end:])
        if unquoted[start:end] != edge[0]:
            continue
        if bare and (
            _RANGE_START.search(query[:start])
            or _COMPOUND_PERIOD_SUFFIX.match(query, end)
        ):
            continue
        yield (start, end), edge["period"]
        # Keep the bound distinct from a duration such as 110年前.
        if bare and _ROC_YEAR.match(edge["period"]):
            yield (end, end + 1), "以" + bare[0]


def _with_civil_dates(
    query: str, context: dict[str, str] | None, year: str | None
):
    """Write 五年內 as 近五年 and 去年 as its civil year.

    One reader then serves every wording. Also return the original offset
    of every character.
    """
    text, origin = _rewritten(query, range(len(query)), _edges(query))
    text, origin = _rewritten(text, origin, sorted(plain_forms(text)))
    text, origin = _rewritten(text, origin, era_forms(text, _YEARS))
    text, origin = _rewritten(text, origin, _civil_forms(text, context, year))
    return text, origin


def _civil_forms(text: str, context: dict[str, str] | None, year: str | None):
    for match in relative_spans(text):
        end, literal = _relative_form(text, match, context)
        if literal:
            yield (match.start(), end), literal
    # Without a year in force, a quarter is one of this year.
    pattern = YEARLESS if year else YEAR_PART
    unquoted = "" if names_year(text) else without_titles(text)
    period = next(periods(unquoted), None)
    parts = [
        part
        for part in pattern.finditer(unquoted)
        if not period or part.start() < period.end()
    ]
    if year:
        yield from _parts_of_year(text, parts, year)
        return
    for part in parts:
        before = text[: part.start()]
        if re.search(rf"{THAT_YEAR}$", before):
            continue
        if literal := _civil_literal("今年", context, before):
            yield part.span(), literal + part[0]


def _relative_form(
    text: str, match: re.Match[str], context: dict[str, str] | None
):
    before = text[: match.start()]
    now = _RELATIVE_TO_NOW.match(text, match.end())
    if not now or (now["unsure"] and not _FROM.search(before)):
        return match.end(), _civil_literal(match[0], context, before)
    bounds = _relative_bounds(match[0], context, match[0])
    today = _relative_bounds("今天", context, "今天")
    if not (bounds and today):
        return now.end(), None
    return now.end(), f" {bounds[0]}到{today[0]}"


def _parts_of_year(text: str, parts: Iterable[re.Match[str]], year: str):
    end = None
    for part in parts:
        # A quarter, a half and a range of months have groups.
        month = part.lastgroup is None
        if month and end and _TO_MONTH.fullmatch(text, end, part.start()):
            # The reader of 12月25日到1月5日 finds the second year itself.
            end = None
            continue
        yield part.span(), _part_of_year(part, year)
        end = part.end() if month else None


def _part_of_year(part: re.Match[str], year: str):
    """Write 那年3到6月 with the year in force instead of 那年."""
    literal = f"西元{year}年"
    if half := part["english_half"]:
        rank = cues._ORDINALS.get(word_key(half))
        if rank is None:
            return part[0]
        return literal + ("上半年" if rank == 1 else "下半年")
    text = re.sub(rf"^{THAT_YEAR}|{OF_THAT_YEAR}$", "", part[0], flags=re.I)
    if text.isascii() and text.isalpha():
        return f"{text} {year}"
    if first := part["first_month"]:
        last = text.partition(part["link"])[2].strip()
        return f"{literal}{first}月到{last}"
    return literal + text


def _rewritten(
    text: str,
    origin: Sequence[int],
    edits: Iterable[tuple[tuple[int, int], str]],
):
    result, offsets, end = "", [], 0
    for (first, last), literal in edits:
        if first < end:
            continue
        result += text[end:first] + literal
        offsets += origin[end:first]
        # A year can stand for "last year". Its first and last characters
        # must still point to the ends of the phrase the visitor writes.
        offsets += [origin[first]] * (len(literal) - 1) + [origin[last - 1]]
        end = last
    return result + text[end:], [*offsets, *origin[end:]]


def _civil_literal(phrase: str, context: dict[str, str] | None, before: str):
    bounds = _relative_bounds(phrase, context, phrase)
    if not bounds:
        return None
    mode, unit, _ = literal_spec(phrase)
    if mode != "calendar" or unit == "week":
        return None
    parts = bounds[0].split("-")[: ("year", "month", "day").index(unit) + 1]
    if phrase.isascii():
        return " " + "-".join(parts)
    # 加上 2024年 would be a number of years; an era keeps it a date.
    mark = "西元" if _RELATIVE_PREFIX.search(before) else " "
    return mark + "".join(map("".join, zip(parts, "年月日")))


def _relative_bounds(phrase: str, context: dict[str, str] | None, query: str):
    try:
        fields = zip(("mode", "unit", "value"), literal_spec(phrase))
        spec = RelativeTime.model_validate(
            {"kind": "relative", "text": phrase, **dict(fields)}
        )
        bounds = resolve_relative(spec, context, query)
    except (ValueError, OverflowError):
        return ()
    return bounds["start"], bounds["end"]


def _times(
    text: str,
    dates: Sequence[Operand],
    context: dict[str, str] | None,
    nearest: Sequence[tuple[int, int]],
):
    unquoted = cues._without_quoted_text(text)
    # 3 到 6 月 names months, but 三五年內 is an approximate duration.
    months = [match.span() for match in YEARLESS.finditer(unquoted)]
    ranges = [m.span() for m in periods(unquoted)]
    vague = [at for at in ranges if APPROXIMATE.search(text[slice(*at)])]
    # The dashes of a named period are part of its name.
    for pattern in (_TO_DATE, _NAMED_RE):
        ranges.extend(m.span() for m in pattern.finditer(unquoted))
    counted = [
        (item.span[0], count.end())
        for item in dates
        if (count := COUNT_FROM_DATE.match(text, item.span[1]))
    ]
    recent = (span for span in bare_recent_spans(text) if span not in nearest)
    found = _without_values([*counted, *vague, *recent], ())
    if phrase := lunar_date_text(text):
        span = (at := text.find(phrase)), at + len(phrase)
        lunar = _time(text, Operand("time", span, phrase, ()))
        found += unread([lunar._replace(cue=lunar.cue or "lunar")], found)
    dates = unread([*dates, *_relative_periods(text, context)], found)
    dates.sort(key=lambda item: item.span)
    found += _dates(text, unquoted, dates[:MAX_MENTIONS])
    # Keep a number for every other period, without reading its wording.
    spans = [item.span for item in dates[MAX_MENTIONS:]]
    if checked_calendar(text).reason in {"ambiguous_era", "invalid_date"}:
        spans += (m.span() for m in _date_matches(without_titles(text)))
    return found + _without_values([*spans, *months, *ranges], found)


def _dates(text: str, unquoted: str, dates: Sequence[Operand]):
    ranges = list(range_operands(text, dates))
    singles = unread(dates, ranges)
    # Two or more dates outside titles may be the ends of one period.
    apart = sum(
        len(set(item.values)) == 1 and unquoted[slice(*item.span)] == item.text
        for item in singles
    )
    yield from (_time(text, item) for item in ranges)
    found = [_time(text, item, max(apart, 1)) for item in singles]
    yield from _with_shared_refusal(text, found)


def _with_shared_refusal(text: str, found: list[Found]):
    """Reject both years of 2018、2020 年都不要, not only the last one."""
    # Read each updated cue before passing it to the next year.
    indices = range(len(found))
    for order in (indices, reversed(indices)):
        for i, j in pairwise(order):
            one, other = found[i], found[j]
            first, last = sorted((one.span, other.span))
            between = text[first[1] : last[0]].strip(" 的年")
            if one.cue in {"exclude", "remove"} and continues_list(between):
                found[j] = other._replace(cue=one.cue)
    return found


def _relative_periods(text: str, context: dict[str, str] | None):
    """Resolve the periods that have no single civil literal."""
    spans = relative_spans(text)
    for index, match in enumerate(spans):
        bounds = ()
        if index < MAX_MENTIONS:
            # The resolver rejects 近三年以前, so it needs the words around it.
            alone = list(text)
            for other in spans:
                if other is not match:
                    alone[slice(*other.span())] = " " * len(other[0])
            bounds = _relative_bounds(match[0], context, "".join(alone))
        yield Operand("time", match.span(), match[0], bounds)


def _time(text: str, item: Operand, singles: int = 0):
    """Read one period; singles counts the separate dates of the message."""
    start, end = item.span
    around = same_clause(text[:start], text[end:])
    guard = time_guard(text, item)
    cue = _time_cue(text, item, around, guard, singles)
    cue = kept_or(cue, *around)
    known = {int(value[:4]) in _YEARS for value in item.values} == {True}
    if cue == "exclude" and len({*item.values}) == 1:
        item = replace(item, span=_with_bound_words(text, item.span))
    if singles and guard == "ambiguous" or not known:
        return Found(item.span, "time", cue=cue)
    # The state holds coverage, not a date of publication or update.
    values = () if catalog_date_clause(*around) else item.values
    return Found(item.span, "time", values, cue)


def _with_bound_words(text: str, span: tuple[int, int]):
    """Take 以前 into the phrase: 不要 2020 年以前的 does not reject 2020."""
    start, end = span
    before, after = open_bound_parts(text[:start], text[end:])
    bound = after[0].rstrip(" 的") if after else ""
    return (before.start() if before else start), end + len(bound)


# 從 2022 年開始 is an open period, not only a new start.
_OPEN_ENDS: dict[tuple[Guard | None, Cue], Cue] = {
    ("from", "start"): "from",
    ("until", "end"): "until",
}


def _time_cue(
    text: str,
    item: Operand,
    around: tuple[str, str],
    guard: Guard | None,
    singles: int,
) -> Cue:
    """Read the wording around one period; a range has both its bounds."""
    if lifts_value(" ".join(around)):
        return "remove"
    if guard in ("topic", "exclude"):
        return "" if catalog_date_clause(*around) else guard
    if refusal(*around):
        return "undecided"
    added: Cue = "added" if adds_period(*around) else ""
    if guard == "ambiguous" or not singles:
        return added
    if bound := bound_noun(*around):
        return _OPEN_ENDS.get((guard, bound), bound)
    if guard is not None:
        return "" if catalog_date_clause(*around) else guard
    if _may_be_bound(text, item, around, singles):
        return "unclear_bound"
    return "whole" if replaces_period(around[0].strip()) else added


def _may_be_bound(
    text: str, item: Operand, around: tuple[str, str], singles: int
):
    single = len(set(item.values)) == 1
    return (
        near_time_bound(text, item)
        or around[0].rstrip().endswith("到")
        or single
        and (singles > 1 or bool(OPEN_SYMBOL.search("\0".join(around))))
    )
