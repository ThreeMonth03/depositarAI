"""Find the conditions written in one turn, each with its stored value.

The planner sees them only by number. A mention without values names
something that the committed state cannot hold.
"""

import re
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Literal, NamedTuple

from search.catalog.query import MAX_QUERY_CHARS
from search.planning.contract import checked_query
from search.planning.predicates import date_bounds

from .. import cues, places
from ..calendar import calendar_text
from ..calendar_cache import parser_cache
from ..calendar_masking import DATE_CLAUSE, catalog_date_clause, without_titles
from ..check.file_polarity import optional_members, suffix_operation
from ..civil_dates import (
    _RELATIVE_PREFIX,
    _YEAR_PART,
    _date_matches,
    date_edit_text,
    lunar_date_text,
    stated_years,
)
from ..file_grounding import (
    cross_field_alternatives,
    required_together,
    split_clauses,
)
from ..mention_edits import (
    _FROM_PREFIX,
    _PERIOD_REPLACEMENT_PREFIX,
    _file_member_polarity,
    _near_time_bound,
    _time_guard,
    _written_endpoints,
)
from ..mention_read import all_condition_mentions, has_bare_recent
from ..mention_slots import MAX_MENTION_SLOTS
from ..mention_slots import Mention as WrittenOperand
from ..time import (
    _FROM_YEAR,
    _NAMED_RE,
    _TO_DATE,
    RelativeTime,
    _year_to_present,
    literal_spec,
    relative_spans,
    resolve_relative,
)
from .wording import (
    APPROXIMATE,
    BACK_LINK,
    INFORMAL_REGION,
    OPEN_SYMBOL,
    PERIOD,
    RANGE_LINK,
    YEAR_PART,
    YEARLESS,
    bound_noun,
    era_forms,
    kept_fields,
    language_values,
    latest_words,
    lifted_fields,
    lifts_value,
    plain_forms,
    publishers,
    tool_operands,
    unknown_limits,
)

# "all" lifts every limit; "other" has no field in the committed state.
Field = Literal[
    "time", "formats", "extensions", "place", "language", "all", "other"
]
# What the wording around a mention settles without the planner.
Cue = Literal[
    "",
    "from",
    "until",
    "unclear_bound",
    # 改成 2016 replaces the whole period, not one end of it.
    "whole",
    "exclude",
    "remove",
    # Inside a quoted title.
    "topic",
    # Results must lie in the place.
    "only",
    # Every file value with this cue is required at once.
    "together",
    # Data with or without it is fine: 不論有沒有 CSV.
    "optional",
    "lunar",
    # Asks for the newest data first, which is an order and no limit.
    "latest",
    # Around the named place, or around the area in force, as in 那附近.
    "nearby",
    # Lifts the whole restriction on the field, or keeps it.
    "any",
    "keep",
]


# An earlier number is often an age, as in 千年神木.
_YEARS = range(1700, 2101)


@dataclass(frozen=True)
class Mention:
    field: Field
    text: str
    # Two endpoints, file values, or the area keys that the name may mean.
    values: tuple[str, ...] = ()
    cue: Cue = ""


class _Found(NamedTuple):
    span: tuple[int, int]
    field: Field
    values: tuple[str, ...] = ()
    cue: Cue = ""


@parser_cache()
def read_mentions(
    query: str,
    context: dict[str, str] | None = None,
    year: str | None = None,
) -> tuple[Mention, ...]:
    """Read every recognized condition in written order.

    A repeated date or file value gets one number each time, because each
    may have its own role; a repeated place name gets one. The context is
    the caller's verified clock. Without it, a relative period has no values.
    The year is the one in force, which 第二季 or 3月 refers to.
    """
    query = checked_query(query)
    text, origin = _with_civil_dates(query, context, year)
    found = _found(text, context)
    if cross_field_alternatives(text):
        # 2015 CSV or 2018 PDF: one state cannot pair dates with formats.
        found = [
            item if item.field == "place" else item._replace(values=())
            for item in found
        ]
    return tuple(
        Mention(
            item.field,
            query[origin[item.span[0]] : origin[item.span[1] - 1] + 1],
            item.values,
            item.cue,
        )
        for item in sorted(found)
    )


def _found(text, context):
    operands = [
        replace(item, span=span, text=text[slice(*span)], repeated_spans=())
        for item in all_condition_mentions(text)
        for span in item.spans
    ]
    unquoted = cues._without_quoted_text(text)
    files = [item for item in operands if item.field != "time"]
    # Excel 試算表 is more specific than 試算表, so the longer name wins.
    files = _unread(_longest([*files, *tool_operands(unquoted)]), ())
    dates = [_with_year_part(text, m) for m in operands if m.field == "time"]
    kept = [_Found(*item, cue="keep") for item in kept_fields(unquoted)]
    times = _times(_without_files(text, files), dates, context)
    # 沿用原本的年份 names the period in force, and no year.
    found = [*times, *_files(text, files)]
    found = [item for item in found if item.values or _unread([item], kept)]
    found += _unread(_other_conditions(unquoted), found)
    named = _unread(_named_places(text, unquoted), found)
    lifted = lifted_fields(unquoted, [item.span for item in named])
    found += [*named, *(_Found(*item, cue="any") for item in lifted)]
    found += kept
    return found + _without_values(unknown_limits(unquoted), found, "other")


def _other_conditions(text):
    for span in latest_words(text):
        yield _Found(span, "other", cue="latest")
    for span, codes in language_values(text):
        yield _Found(span, "language", codes)
    for span in publishers(text):
        yield _Found(span, "other")


def _named_places(text, unquoted):
    """Read places, also right after a lifted limit: 全台南部 has 南部."""
    regions = INFORMAL_REGION.finditer(unquoted)
    named = [_Found(match.span(), "place") for match in regions]
    limits = (_Found(*item) for item in lifted_fields(unquoted))
    named += [*_places(_without_files(text, limits)), *_places(text)]
    # 台南 is no part of 全台南部地區.
    return _longest(named)


def _longest(items):
    return sorted(items, key=lambda item: item.span[0] - item.span[1])


def _unread(items, found):
    """Read the words of each item once; repeated readings are dropped."""
    fresh = []
    for item in items:
        start, end = item.span
        used = (other.span for other in (*found, *fresh))
        if not any(start < last and first < end for first, last in used):
            fresh.append(item)
    return fresh


def _with_civil_dates(query, context, year):
    """Write 五年內 as 近五年 and 去年 as its civil year.

    One reader then serves every wording. Also return the original offset
    of every character.
    """
    unchanged = query, range(len(query))
    text, origin = _rewritten(*unchanged, sorted(plain_forms(query)))
    text, origin = _rewritten(text, origin, era_forms(text, _YEARS))
    text, origin = _rewritten(text, origin, _civil_forms(text, context, year))
    if len(text) > MAX_QUERY_CHARS:
        return unchanged
    return text, origin


def _civil_forms(text, context, year):
    relative = relative_spans(text)
    for match in relative:
        literal = _civil_literal(match[0], context, text[: match.start()])
        if literal and not _year_to_present(text, match):
            yield match.span(), literal
    dated = relative or stated_years(text)
    # Without a year in force, a quarter is one of this year.
    parts = YEARLESS if year else YEAR_PART
    for part in parts.finditer("" if dated else without_titles(text)):
        this_year = _civil_literal("今年", context, text[: part.start()])
        if year and part[0].isascii() and part[0].isalpha():
            yield part.span(), f"{part[0]} {year}"
        elif literal := f"西元{year}年" if year else this_year:
            yield part.span(), literal + part[0]


def _rewritten(text, origin, edits):
    result, offsets, end = "", [], 0
    for (first, last), literal in edits:
        if first < end:
            continue
        result += text[end:first] + literal
        offsets += origin[end:first]
        offsets += [origin[first]] * (len(literal) - 1) + [origin[last - 1]]
        end = last
    return result + text[end:], [*offsets, *origin[end:]]


def _civil_literal(phrase, context, before):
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


def _relative_bounds(phrase, context, query):
    try:
        fields = zip(("mode", "unit", "value"), literal_spec(phrase))
        spec = RelativeTime.model_validate(
            {"kind": "relative", "text": phrase, **dict(fields)}
        )
        bounds = resolve_relative(spec, context, query)
    except (ValueError, OverflowError):
        return ()
    return bounds["start"], bounds["end"]


def _with_year_part(text, item):
    """Include the quarter or half-year that the values already reflect."""
    if part := _YEAR_PART.match(text, item.span[1]):
        span = item.span[0], part.end()
        return replace(item, span=span, text=text[slice(*span)])
    return item


def _without_files(text, files):
    """End a clause at each file value, so its wording stays with it."""
    for item in files:
        start, end = item.span
        text = text[:start] + " " * (end - start - 1) + "," + text[end:]
    return text


def _times(text, dates, context):
    unquoted = cues._without_quoted_text(text)
    periods = [
        match.span()
        for pattern in (PERIOD, YEAR_PART, _TO_DATE, _NAMED_RE)
        for match in pattern.finditer(unquoted)
    ]
    vague = [at for at in periods if APPROXIMATE.search(text[slice(*at)])]
    found = _without_values([*vague, *_recency_spans(text)], ())
    if phrase := lunar_date_text(text):
        span = (at := text.find(phrase)), at + len(phrase)
        lunar = _time(text, WrittenOperand("time", span, phrase, ()))
        found += _unread([lunar._replace(cue=lunar.cue or "lunar")], found)
    dates = _unread([*dates, *_relative_periods(text, context)], found)
    dates.sort(key=lambda item: item.span)
    found += _dates(text, unquoted, dates[:MAX_MENTION_SLOTS])
    # Keep a number for every other period, without reading its wording.
    spans = [item.span for item in dates[MAX_MENTION_SLOTS:]]
    if calendar_text(text).reason in {"ambiguous_era", "invalid_date"}:
        spans += (m.span() for m in _date_matches(without_titles(text)))
    return found + _without_values([*spans, *periods], found)


def _without_values(spans, found, field: Field = "time"):
    return _unread((_Found(span, field) for span in spans), found)


def _recency_spans(text):
    if has_bare_recent(text):
        for word in cues.bare_recency_words(text):
            yield (at := text.find(word)), at + len(word)


def _dates(text, unquoted, dates):
    ranges = list(_written_ranges(text, dates))
    singles = _unread(dates, ranges)
    # Two or more dates outside titles may be the ends of one period.
    apart = sum(
        len(set(item.values)) == 1 and unquoted[slice(*item.span)] == item.text
        for item in singles
    )
    yield from (_time(text, item) for item in ranges)
    yield from (_time(text, item, max(apart, 1)) for item in singles)


def _relative_periods(text, context):
    """Resolve the periods that have no single civil literal."""
    spans = relative_spans(text)
    for index, match in enumerate(spans):
        # The resolver rejects 近三年以前, so it needs the words around it.
        alone = list(text if index < MAX_MENTION_SLOTS else "")
        for other in spans if alone else ():
            if other is not match:
                alone[slice(*other.span())] = " " * len(other[0])
        bounds = _relative_bounds(match[0], context, "".join(alone))
        start, end = match.span()
        if now := _year_to_present(text, match):
            start, end = len(_FROM_YEAR.sub("", text[:start])), now.end()
        yield WrittenOperand("time", (start, end), text[start:end], bounds)


def _written_ranges(text, dates):
    """Give a written range one number, so that it needs only one role."""
    endpoints = _written_endpoints(text, [(item, "single") for item in dates])
    chains = [[item] for item in dates[:1]]
    for first, last in pairwise(dates):
        sides = endpoints.get(first.span), endpoints.get(last.span)
        between = text[first.span[1] : last.span[0]]
        if sides == ("start", "end") or _joined(first, between, last):
            chains[-1].append(last)
        else:
            chains.append([last])
    for first, *rest in chains:
        if rest:
            span = first.span[0], rest[-1].span[1]
            values = _envelope((first, *rest))
            yield WrittenOperand("time", span, text[slice(*span)], values)


def _joined(first, between, last):
    """Whether the words between two dates make them one period."""
    if not (first.values and last.values):
        return False
    starts = [date_bounds(item.values[0])[0] for item in (first, last)]
    # "2015 report on back pain, 2019" does not go back.
    back = starts[0] > starts[1] and BACK_LINK.fullmatch(between)
    return bool(RANGE_LINK.fullmatch(between) or back)


def _envelope(dates):
    """Return the outer endpoints: 2018 到 2012 means 2012 to 2018."""
    first = min(dates, key=lambda item: date_bounds(item.values[0])[0])
    last = max(dates, key=lambda item: date_bounds(item.values[1])[1])
    return first.values[0], last.values[1]


def _time(text, item, singles=0):
    """Read one period; singles counts the separate dates of the message."""
    around = _same_clause(text, item.span)
    guard = _time_guard(text, item, {})
    cue = _time_cue(text, item, around, guard, singles)
    known = {int(value[:4]) in _YEARS for value in item.values} == {True}
    if singles and guard == "ambiguous" or not known:
        return _Found(item.span, "time", cue=cue)
    # The state holds coverage, not a date of publication or update.
    values = () if catalog_date_clause(*around) else item.values
    return _Found(item.span, "time", values, cue)


def _same_clause(text, span):
    """Return the words of the clause on both sides of a mention."""
    before, after = text[: span[0]], text[span[1] :]
    return (
        DATE_CLAUSE.split(before)[-1],
        DATE_CLAUSE.split(after, maxsplit=1)[0],
    )


_TIME_CUES: dict[str | None, Cue] = {
    "start": "from",
    "end": "until",
    "title": "topic",
    "excluded": "exclude",
}


def _time_cue(text, item, around, guard, singles) -> Cue:
    """Read the wording around one period; a range has both its bounds."""
    if lifts_value(" ".join(around)):
        return "remove"
    if not singles and guard not in {"title", "excluded"}:
        return ""
    if guard in {None, "start", "end"} and (bound := bound_noun(*around)):
        return bound
    if guard is None:
        single = len(set(item.values)) == 1
        if (
            _near_time_bound(text, item)
            or _FROM_PREFIX.match(around[0].strip())
            or around[0].rstrip().endswith("到")
            or single
            and (singles > 1 or OPEN_SYMBOL.search("\0".join(around)))
        ):
            return "unclear_bound"
        return "whole" if _replaces_period(around[0].strip()) else ""
    if catalog_date_clause(*around):
        return ""
    return _TIME_CUES.get(guard, "")


def _replaces_period(before):
    """Whether 改成 or "change it to" leads to the date."""
    named = _PERIOD_REPLACEMENT_PREFIX.sub("", date_edit_text(before))
    return bool(before) and not named


def _files(text, operands):
    together = {
        "formats": required_together(text),
        "extensions": frozenset(_suffixes_together(text)),
    }
    optional = {field: optional_members(text, field) for field in together}
    for item in operands:
        polarity = _file_member_polarity(text, item, ())
        cue: Cue = "remove" if polarity == "withdraw" else polarity or ""
        if not cue and item.values:
            if together[item.field].issuperset(item.values):
                cue = "together"
            elif optional[item.field].issuperset(item.values):
                cue = "optional"
        yield _Found(item.span, item.field, item.values, cue)


def _suffixes_together(text):
    for _, mode, operand in map(suffix_operation, split_clauses(text)):
        if mode == "all" and operand and not operand[1]:
            yield from (value.lstrip(".") for value in operand[0])


def _places(text):
    named = places.stated_places(text, include_excluded=True)
    for name in cues.stated_foreign_places(text):
        named.setdefault(name, ())
    # Prefer the occurrence that names the place over one inside a name.
    readings = places._place_words(text), cues._without_quoted_text(text), text
    area, omission, _ = places.resolve_area(text)
    kind, _, around = (area or "").partition(":")
    for name, keys in named.items():
        start = next(at for t in readings if (at := t.find(name)) >= 0)
        cue: Cue = ""
        if _is_excluded(text, name):
            cue = "exclude"
        elif kind == "near" and f"county:{around}" in keys:
            cue = "nearby"
        elif places.restricts_place(text, (name,)):
            cue = "only"
        span = start, start + len(name)
        if lifts_value(" ".join(_same_clause(text, span))):
            cue = "remove"
        yield _Found(span, "place", keys, cue)
    yield from _distances(text, named, area, omission)


def _is_excluded(text, name):
    """Whether an exclusion holds this name, and not only a part of it.

    To exclude Taipei does not exclude New Taipei City.
    """
    return any(
        match["x"] and match.start("x") <= found.start() < match.end("x")
        for pattern, _ in cues._PLACE_EXCLUSIONS
        for match in pattern.finditer(text)
        for found in re.finditer(re.escape(name), text)
    )


def _distances(text, named, area, omission):
    """Read coordinates as an area and keep other distances unresolved."""
    spatial = [m for m in cues._SPATIAL_WORDING.finditer(text) if m["spatial"]]
    if spatial and area and area.startswith("radius:"):
        span = _phrase(spatial[0])[0], _phrase(spatial[-1])[1]
        yield _Found(span, "place", (area,))
        return
    # A named place already carries an adjacency cue such as 附近.
    spatial = [m for m in spatial if not named or re.search(r"\d", m[0])]
    if omission and not (named or spatial):
        spatial = [
            match
            for pattern in (places._RELATIVE_LOCATION, places._EN_NEAR)
            if (match := pattern.search(text))
        ][:1]
    for match in spatial:
        cue: Cue = "" if re.search(r"\d", match[0]) else "nearby"
        yield _Found(_phrase(match), "place", cue=cue)


def _phrase(match):
    """Return the span without the spaces and 的 around the wording."""
    start = match.start() + len(match[0]) - len(match[0].lstrip())
    return start, match.start() + len(match[0].rstrip(" 的"))
