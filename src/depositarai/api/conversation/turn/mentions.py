"""Find the conditions written in one turn, each with its stored value.

The planner sees them only by number. A mention without values names
something that the committed state cannot hold.
"""

import dataclasses
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import batched, pairwise
from typing import Literal, NamedTuple

from depositarai.api.conversation import cues
from depositarai.api.conversation.dates.calendar import calendar_text
from depositarai.api.conversation.dates.calendar_cache import parser_cache
from depositarai.api.conversation.dates.calendar_masking import (
    DATE_CLAUSE,
    catalog_date_clause,
    without_titles,
)
from depositarai.api.conversation.dates.calendar_ranges import (
    excludes_period,
    open_bound_parts,
)
from depositarai.api.conversation.dates.civil_dates import (
    _COMPACT_MONTH_RANGE,
    _RELATIVE_PREFIX,
    _YEAR_PART,
    _date_matches,
    lunar_date_text,
    stated_years,
)
from depositarai.api.conversation.dates.time import (
    _FROM_YEAR,
    _NAMED_RE,
    _TO_DATE,
    RelativeTime,
    _year_to_present,
    literal_spec,
    relative_spans,
    resolve_relative,
)
from depositarai.api.conversation.file_grounding import (
    paired_fields,
    required_together,
    split_clauses,
)
from depositarai.api.conversation.places import matching as places
from depositarai.api.conversation.wire.condition_edits import (
    MAX_CONDITION_YEAR,
    MIN_CONDITION_YEAR,
)
from depositarai.api.shared.dates import Interval
from depositarai.catalog.choices import CHOICES, CatalogField
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.conditions.predicates import date_bounds
from depositarai.query_text import checked_query

from .file_polarity import (
    continues_list,
    file_polarity,
    nearby_refusal,
    optional_members,
    overriding_cue,
    refused_twice,
    refuses_run,
    separates_values,
    suffix_operation,
)
from .operands import Operand, has_bare_recent, written_operands
from .time_cues import (
    asks_only_for_period,
    near_time_bound,
    replaces_period,
    time_guard,
    written_ranges,
)
from .wording import (
    APPROXIMATE,
    BACK_LINK,
    COUNT_FROM_DATE,
    INFORMAL_REGION,
    NEAR_OTHER,
    OF_THAT_YEAR,
    OPEN_SYMBOL,
    PERIOD,
    RANGE_LINK,
    THAT_YEAR,
    YEAR_PART,
    YEARLESS,
    adds_period,
    bound_noun,
    choice_words,
    era_forms,
    is_connecting,
    keeps_value,
    kept_fields,
    language_values,
    latest_words,
    lifted_fields,
    lifts_value,
    plain_forms,
    publishers,
    refusal,
    replaces_others,
    tool_operands,
    unknown_limits,
)

# "all" lifts every limit; "other" has no field in the committed state.
Field = Literal[
    "time", "formats", "extensions", "place", CatalogField, "all", "other"
]
# What the wording around a mention settles without the planner.
Cue = Literal[
    "",
    "from",
    "until",
    # Names one end of the period, so the other end stays.
    "start",
    "end",
    "unclear_bound",
    # Two refusals stand around a value, so neither rejects it.
    "refused_twice",
    # A word beside a file value may reject it, but no rule reads it.
    "unclear_refusal",
    # A refusal in the clause may be about it, so the planner must agree.
    "undecided",
    # Asks for this value beside the one in force: 也要 2016.
    "added",
    # 改成 2016 replaces the whole period, not one end of it. 改成 CSV
    # replaces the format.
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
    # Around something that no area describes: 學校附近.
    "beside",
    # Lifts the whole restriction on the field, or keeps it.
    "any",
    "keep",
]


MAX_MENTIONS = 12
_BEFORE_NEAR = re.compile(
    r"(?P<other>\w*?)"
    r"(?:[這这那](?:[裡裏里兒儿邊边]|[個个]?地[區区方點点])?的?)?$"
)
_QUOTED_VALUE = re.compile(r"\s*[「『“\"][^」』”\"]{1,16}[」』”\"]")
# A distance or a coordinate, and not only 附近.
_MEASURED = re.compile(r"\d|公[里尺]|km|met(?:er|re)|mile", re.I)
# The conditions whose values the table names in words.
_WORDED = {choice.name: choice for choice in CHOICES if choice.words}
_YEARS = range(MIN_CONDITION_YEAR, MAX_CONDITION_YEAR + 1)


@dataclass(frozen=True)
class Mention:
    field: Field
    text: str
    # Two endpoints, file values, or the area keys that the name may mean.
    values: tuple[str, ...] = ()
    cue: Cue = ""
    # The values of one list, as in "CSV or PDF", have the same number.
    run: int = dataclasses.field(default=0, compare=False)
    # Whether the message asks for this period and says nothing else.
    alone: bool = dataclasses.field(default=False, compare=False)
    # Relative dates can reveal a reversed range only after conversion.
    reversed_range: bool = dataclasses.field(default=False, compare=False)


class _Found(NamedTuple):
    span: tuple[int, int]
    field: Field
    values: tuple[str, ...] = ()
    cue: Cue = ""


def names_place(mention: Mention) -> bool:
    """Whether the phrase is a place name, and no distance or 那附近."""
    return mention.field == "place" and (
        bool(mention.values)
        or not (mention.cue or _MEASURED.search(mention.text))
    )


def only_conditions(query: str, mentions: tuple[Mention, ...]) -> bool:
    """Whether the message has nothing but conditions, as in 那 2016 年呢.

    Such a message changes the search in force and never names a subject.
    """
    return bool(mentions) and not own_words(query, mentions)


def says_more(query: str, subject: str, mentions: Sequence[Mention]) -> bool:
    """Whether the message has words beside its conditions and the subject.

    The planner can overlook 沙丘 in 改找沙丘，年份照舊.
    """
    return not is_connecting(own_words(query, mentions).replace(subject, ""))


def words_beside(query: str, conditions: Sequence[Mention]) -> list[str]:
    """Return the parts of the message between these conditions."""
    parts, start = [], 0
    for mention in conditions:
        if (at := query.find(mention.text, start)) >= 0:
            parts.append(query[start:at])
            start = at + len(mention.text)
    return [*parts, query[start:]]


def own_words(query: str, conditions: Sequence[Mention]) -> str:
    """Return the message without these conditions and what connects them."""
    parts = words_beside(query, conditions)
    # Without PDF, the clause 只要 of 改找沙丘，只要 PDF says nothing.
    clauses = [re.split(r"(?<=[,，;；])", part) for part in parts]
    kept = ("".join(c for c in p if not is_connecting(c)) for p in clauses)
    return " ".join(part.strip(" ,，;；.。") for part in kept if part)


def numbered(mentions: Sequence[Mention]) -> dict[str, Mention]:
    """Give each mention the number that the planner knows it by."""
    return {str(number): item for number, item in enumerate(mentions, 1)}


def committed_year(time: Interval | None) -> str | None:
    """Return the year in force, when the period lies in a single year."""
    if time and time.start and time.end and time.start[:4] == time.end[:4]:
        return time.start[:4]
    return None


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
    text = places.with_traditional_names(query)
    text, origin = _with_civil_dates(text, context, year)
    found = _found(text, context)
    if (paired := paired_fields(text)) and not _is_one_period(found):
        found = [
            item._replace(values=()) if item.field in paired else item
            for item in found
        ]
    found = [*_with_directions(text, sorted(found))]
    joined = [
        first.field == last.field
        and separates_values(text[first.span[1] : last.span[0]])
        for first, last in pairwise(found)
    ]
    return tuple(
        Mention(
            item.field,
            query[origin[item.span[0]] : origin[item.span[1] - 1] + 1],
            item.values,
            item.cue,
            run=joined[:index].count(False),
            alone=len(found) == 1 and _is_whole_wish(text, item),
            reversed_range=item.field == "time"
            and bool(item.values)
            and text != query
            and bool(calendar_text(text[slice(*item.span)]).reversed_range),
        )
        for index, item in enumerate(found)
    )


def _is_whole_wish(text, item):
    start, end = item.span
    return (
        item.field == "time"
        and item.cue == "whole"
        and asks_only_for_period(text[:start], text[end:])
    )


def _is_one_period(found):
    """Whether two dates are its ends: from 2018 in CSV and PDF until 2020."""
    cues = {item.cue for item in found if item.field == "time"}
    return not cues.isdisjoint({"until", "end"}) and not cues.isdisjoint(
        {"from", "start", "unclear_bound"}
    )


def _found(text, context):
    operands = written_operands(text)
    unquoted = cues._without_quoted_text(text)
    files = [item for item in operands if item.field != "time"]
    # The NC in CC BY-NC-SA is no file format.
    chosen = [_Found(*item) for item in choice_words(unquoted)]
    # Excel 試算表 is more specific than 試算表, so the longer name wins.
    files = _unread(_longest([*files, *tool_operands(unquoted)]), chosen)
    dates = [_with_year_part(text, m) for m in operands if m.field == "time"]
    kept = [_Found(*item, cue="keep") for item in kept_fields(unquoted)]
    times = _times(_without_files(text, files), dates, context)
    places_named = _named_places(text, unquoted)
    refused = [*times, *places_named, *_apart(text, chosen, files)]
    # 沿用原本的年份 names the period in force, and no year.
    found = [*times, *_files(text, files, refused)]
    found = [item for item in found if item.values or _unread([item], kept)]
    found += _unread([*chosen, *_other_conditions(unquoted)], found)
    named = _unread(places_named, [*found, *kept])
    lifted = lifted_fields(unquoted, [item.span for item in named])
    found += named
    for span, field in lifted:
        # 清除格式「PDF」 lifts one value and not the whole limit.
        if quoted := _QUOTED_VALUE.match(text, span[1]):
            found.append(_Found((span[0], quoted.end()), field))
        else:
            found.append(_Found(span, field, cue="any"))
    found += kept
    found = [_without_owned_doubt(text, item, found) for item in found]
    return found + _without_values(unknown_limits(unquoted), found, "other")


def _apart(text, chosen, files):
    """In 不要 CC BY，但要 PDF, a refusal of CC BY is no refusal of PDF.

    In "no CC BY, PDF" only the planner can tell what the comma separates.
    """
    for item in chosen:
        gaps = [
            text[min(item.span[1], last) : max(item.span[0], first)]
            for first, last in (file.span for file in files)
        ]
        if all(
            DATE_CLAUSE.search(gap) and not separates_values(gap.strip())
            for gap in gaps
        ):
            yield item._replace(cue="exclude")


def _without_owned_doubt(text, item, found):
    """In 不要 CSV 的台北公廁, the refusal belongs to CSV and not to 台北."""
    clause = "".join(_same_clause(text, item.span))
    owned = item.cue == "undecided" and any(
        other.cue == "exclude" and text[slice(*other.span)] in clause
        for other in found
    )
    return item._replace(cue="") if owned else item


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
    # Even an unsupported period such as 明年 owns its quarter.
    dated = relative or stated_years(text)
    # Without a year in force, a quarter is one of this year.
    parts = YEARLESS if year else YEAR_PART
    unquoted = "" if dated else without_titles(text)
    period = PERIOD.search(unquoted)
    for part in parts.finditer(unquoted):
        if period and period.end() <= part.start():
            continue
        before = text[: part.start()]
        if year:
            yield part.span(), _part_of_year(part, year)
        elif re.search(rf"{THAT_YEAR}$", before):
            continue
        elif literal := _civil_literal("今年", context, before):
            yield part.span(), literal + part[0]


def _part_of_year(part, year):
    """Write 那年3到6月 with the year in force instead of 那年."""
    literal = f"西元{year}年"
    if half := part["english_half"]:
        return literal + ("上半年" if half.lower() == "first" else "下半年")
    text = re.sub(rf"^{THAT_YEAR}|{OF_THAT_YEAR}$", "", part[0], flags=re.I)
    if text.isascii() and text.isalpha():
        return f"{text} {year}"
    if first := part["first_month"]:
        last = text.partition(part["link"])[2].strip()
        return f"{literal}{first}月到{literal}{last}"
    return literal + text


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
    """Include the quarter or the months that the values already reflect."""
    end = item.span[1]
    months = any("-" in value for value in item.values)
    if part := (
        _YEAR_PART.match(text, end)
        or months
        and _COMPACT_MONTH_RANGE.match(text, end)
    ):
        span = item.span[0], part.end()
        return replace(item, span=span, text=text[slice(*span)])
    return item


def _without_files(text, files):
    """End a clause at each file value, so its wording stays with it.

    In "2018 年不要 .zip" the x keeps 不要 away from the end of the clause.
    """
    for item in files:
        start, end = item.span
        blank = "x,".rjust(end - start)[start - end :]
        text = text[:start] + blank + text[end:]
    return text


def _times(text, dates, context):
    unquoted = cues._without_quoted_text(text)
    # 3 到 6 月 names months, but 三五年內 is an approximate duration.
    months = [match.span() for match in YEARLESS.finditer(unquoted)]
    periods = [
        match.span()
        for pattern in (PERIOD, _TO_DATE, _NAMED_RE)
        for match in pattern.finditer(unquoted)
    ]
    vague = [at for at in periods if APPROXIMATE.search(text[slice(*at)])]
    counted = [
        (item.span[0], count.end())
        for item in dates
        if (count := COUNT_FROM_DATE.match(text, item.span[1]))
    ]
    found = _without_values([*counted, *vague, *_recency_spans(text)], ())
    if phrase := lunar_date_text(text):
        span = (at := text.find(phrase)), at + len(phrase)
        lunar = _time(text, Operand("time", span, phrase, ()))
        found += _unread([lunar._replace(cue=lunar.cue or "lunar")], found)
    dates = _unread([*dates, *_relative_periods(text, context)], found)
    dates.sort(key=lambda item: item.span)
    found += _dates(text, unquoted, dates[:MAX_MENTIONS])
    # Keep a number for every other period, without reading its wording.
    spans = [item.span for item in dates[MAX_MENTIONS:]]
    if calendar_text(text).reason in {"ambiguous_era", "invalid_date"}:
        spans += (m.span() for m in _date_matches(without_titles(text)))
    return found + _without_values([*spans, *months, *periods], found)


def _without_values(spans, found, field: Field = "time"):
    return _unread((_Found(span, field) for span in spans), found)


def _recency_spans(text):
    # 淡水區最近的測站 asks for the nearest station, not for recent data.
    nearest = places._nearest_as_nearby(text) != text
    if has_bare_recent(text) and not nearest:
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
    found = [_time(text, item, max(apart, 1)) for item in singles]
    yield from _with_shared_refusal(text, found)


def _with_shared_refusal(text, found):
    """Reject both years of 2018、2020 年都不要, not only the last one."""
    for one, other in [*pairwise(found), *pairwise(found[::-1])]:
        first, last = sorted((one.span, other.span))
        between = text[first[1] : last[0]].strip(" 的年")
        if one.cue in {"exclude", "remove"} and continues_list(between):
            found[found.index(other)] = other._replace(cue=one.cue)
    return found


def _relative_periods(text, context):
    """Resolve the periods that have no single civil literal."""
    spans = relative_spans(text)
    for index, match in enumerate(spans):
        # The resolver rejects 近三年以前, so it needs the words around it.
        alone = list(text if index < MAX_MENTIONS else "")
        for other in spans if alone else ():
            if other is not match:
                alone[slice(*other.span())] = " " * len(other[0])
        bounds = _relative_bounds(match[0], context, "".join(alone))
        start, end = match.span()
        if now := _year_to_present(text, match):
            start, end = len(_FROM_YEAR.sub("", text[:start])), now.end()
        yield Operand("time", (start, end), text[start:end], bounds)


def _written_ranges(text, dates):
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


def _joined(first, between, last):
    """Whether the words between two dates make them one period."""
    if not (first.values and last.values):
        return False
    starts = [date_bounds(item.values[0])[0] for item in (first, last)]
    # "2015 report on back pain, 2019" does not go back.
    back = starts[0] > starts[1] and BACK_LINK.fullmatch(between)
    return bool(RANGE_LINK.fullmatch(between) or back)


def _envelope(dates):
    """Let the last date set the end unless the chain goes back in time."""
    starts = [date_bounds(item.values[0])[0] for item in dates]
    first = dates[starts.index(min(starts))]
    last = dates[-1]
    if date_bounds(last.values[1])[1] < max(starts):
        last = max(dates, key=lambda item: date_bounds(item.values[1])[1])
    return first.values[0], last.values[1]


def _time(text, item, singles=0):
    """Read one period; singles counts the separate dates of the message."""
    around = _same_clause(text, item.span)
    guard = time_guard(text, item)
    cue = _time_cue(text, item, around, guard, singles)
    cue = _kept_or(cue, *around)
    known = {int(value[:4]) in _YEARS for value in item.values} == {True}
    if cue == "exclude" and len({*item.values}) == 1:
        item = replace(item, span=_with_bound_words(text, item.span))
    if singles and guard == "ambiguous" or not known:
        return _Found(item.span, "time", cue=cue)
    # The state holds coverage, not a date of publication or update.
    values = () if catalog_date_clause(*around) else item.values
    return _Found(item.span, "time", values, cue)


def _with_bound_words(text, span):
    """Take 以前 into the phrase: 不要 2020 年以前的 does not reject 2020."""
    start, end = span
    before, after = open_bound_parts(text[:start], text[end:])
    bound = after[0].rstrip(" 的") if after else ""
    return (before.start() if before else start), end + len(bound)


def _same_clause(text, span):
    """Return the words of the clause on both sides of a mention."""
    before, after = text[: span[0]], text[span[1] :]
    return (
        DATE_CLAUSE.split(before)[-1],
        DATE_CLAUSE.split(after, maxsplit=1)[0],
    )


# 從 2022 年開始 is an open period, not only a new start.
_OPEN_ENDS: dict[tuple[str, Cue], Cue] = {
    ("from", "start"): "from",
    ("until", "end"): "until",
}


def _kept_or(cue, before, after) -> Cue:
    """In 不要拿掉台北, the refusal is about the removal."""
    refused = {"exclude", "undecided", "remove"}
    if cue in {"", "unclear_bound", *refused} and keeps_value(before, after):
        return "keep"
    twice = cue in refused and refused_twice(before, after)
    return "refused_twice" if twice else cue


def _time_cue(text, item, around, guard, singles) -> Cue:
    """Read the wording around one period; a range has both its bounds."""
    if lifts_value(" ".join(around)):
        return "remove"
    if guard in {"topic", "exclude"}:
        return "" if catalog_date_clause(*around) else guard
    if refusal(*around):
        return "undecided"
    added: Cue = "added" if adds_period(*around) else ""
    if guard == "ambiguous" or not singles:
        return added
    if bound := bound_noun(*around):
        return _OPEN_ENDS.get((guard, bound), bound)
    if guard is None:
        doubt = _may_be_bound(text, item, around, singles)
        whole: Cue = "whole" if replaces_period(around[0].strip()) else added
        return "unclear_bound" if doubt else whole
    return "" if catalog_date_clause(*around) else guard


def _may_be_bound(text, item, around, singles):
    single = len(set(item.values)) == 1
    return (
        near_time_bound(text, item)
        or around[0].rstrip().endswith("到")
        or single
        and (singles > 1 or bool(OPEN_SYMBOL.search("\0".join(around))))
    )


def _files(text, operands, others):
    together = {
        "formats": required_together(text),
        "extensions": frozenset(_suffixes_together(text)),
    }
    groups: dict[Cue, dict] = {
        "together": together,
        "optional": {key: optional_members(text, key) for key in together},
    }
    lists = _lists(text, sorted(operands, key=lambda item: item.span))
    spans = [(items[0].span[0], items[-1].span[1]) for items in lists]
    own = _without_refused(text, others, spans)
    edges = [0, *(edge for span in spans for edge in span), len(text)]
    gaps = [own[slice(*at)] for at in batched(edges, 2, strict=True)]
    # The words of a value, and whether no other value follows them.
    around = [
        (*sides, index == len(spans))
        for index, sides in enumerate(pairwise(gaps), 1)
    ]
    polarities: list[Cue | None] = [
        overriding_cue(before, after, is_last=is_last)
        or file_polarity(own[:start], own[end:])
        for (before, after, is_last), (start, end) in zip(
            around, spans, strict=True
        )
    ]
    refusals = _refusals(gaps, around, polarities)
    end = 0
    for items, polarity, refused in zip(
        lists, polarities, refusals, strict=True
    ):
        for item in items:
            cue = polarity or _group_cue(item, groups) or refused
            if item.values and cue in {None, "", "keep"}:
                # In "add CSV without dropping PDF", only PDF is to stay.
                cue = _direction(text, item, end, ends=cue != "keep") or cue
            end = item.span[1]
            yield _Found(item.span, item.field, item.values, cue)


def _direction(text, item, end, *, ends) -> Cue:
    """Say whether the value replaces the formats in force or joins them."""
    before = text[end : item.span[0]]
    # After another value, as in 把 PDF 換成 CSV, 換成 replaces only that one.
    first = not end or DATE_CLAUSE.search(before)
    if first and replaces_others(before):
        return "whole"
    after = _same_clause(text, item.span)[1] if ends else ""
    return "added" if adds_period(before, after) else ""


def _with_directions(text, found):
    """In 授權改成 CC BY, the phrase replaces the values in force.

    Only the words up to the next condition count. In "CC BY as well as PDF",
    they join the two.
    """
    ends = [0, *(item.span[1] for item in found)]
    starts = [*(item.span[0] for item in found[1:]), None]
    for item, end, start in zip(found, ends, starts):
        if item.field in _WORDED and item.values:
            between = text[item.span[1] : start]
            last = start is None or bool(DATE_CLAUSE.search(between))
            before = text[end : item.span[0]]
            after = between if last else ""
            cue = _choice_refusal(item, before, after) or _direction(
                text, item, end, ends=last
            )
            yield item._replace(cue=cue)
        else:
            yield item


def _choice_refusal(item, before, after):
    cue = _kept_or(refusal(before, after), before, after)
    # A refusal can lift a limit even when the table only lets
    # a question set the positive value.
    if cue == "exclude" and "exclude" not in _WORDED[item.field].from_question:
        return "undecided"
    return cue


def _without_refused(text, others, spans):
    """Blank each refused period or place with the refusal that it owns.

    In "CSV, not from 2019" nothing rejects CSV. A list shares its refusal.
    """
    for item in others:
        start, end = item.span
        first = max((b for _, b in spans if b <= start), default=0)
        last = min((a for a, _ in spans if a >= end), default=len(text))
        gaps = text[first:start], text[end:last]
        if item.cue != "exclude" or any(
            continues_list(gap.strip(" 的")) for gap in gaps
        ):
            continue
        start -= len(DATE_CLAUSE.split(gaps[0])[-1])
        end += len(DATE_CLAUSE.split(gaps[1], maxsplit=1)[0])
        text = text[:start] + " " * (end - start) + text[end:]
    return text


def _refusals(gaps, around, polarities) -> list[Cue]:
    """Say for each list whether a word near it rejects it or could do so.

    In "no CSV, PDF" only the planner can tell what the comma separates.
    """
    found: list[Cue] = [
        nearby_refusal(before, after, is_last=is_last)
        for before, after, is_last in around
    ]
    first = 0
    for last, gap in enumerate(gaps[1:]):
        if last + 1 < len(polarities) and separates_values(gap):
            continue
        ends = [polarities[index] or found[index] for index in (first, last)]
        shared = refuses_run(gaps[first], gap, *ends)
        for index in range(first, last + 1):
            if found[index] not in {"exclude", "undecided"}:
                found[index] = shared or found[index]
        first = last + 1
    return found


def _group_cue(item, groups) -> Cue:
    """Say whether the message requires the value with others or waives it."""
    for cue, values in groups.items():
        if item.values and values[item.field].issuperset(item.values):
            return cue
    return ""


def _lists(text, operands):
    """Group the values of one list, which share the words around them."""
    lists: list[list[Operand]] = []
    for item in operands:
        if lists and continues_list(
            text[lists[-1][-1].span[1] : item.span[0]]
        ):
            lists[-1].append(item)
        else:
            lists.append([item])
    return lists


def _suffixes_together(text):
    for _, mode, operand in map(suffix_operation, split_clauses(text)):
        if mode == "all" and operand and not operand[1]:
            yield from (value.lstrip(".") for value in operand[0])


def _places(text):
    named = places.stated_places(text)
    area, omission, _ = places.resolve_area(text)
    kind, _, around = (area or "").partition(":")
    words = places._place_words(text)
    tokens = list(places._place_tokens(words))
    beside = {
        match[0]: keys for match, keys in tokens if f"county:{around}" in keys
    }
    if beside.keys() <= named.keys():
        for name in cues.stated_foreign_places(text):
            named.setdefault(name, ())
    # In 花蓮的日本旅客, the country belongs to the subject.
    named = {**beside, **named}
    occurrences = _place_occurrences(text, words, tokens, named)
    spans = {name: matches[0] for name, matches in occurrences.items()}
    for name, keys in named.items():
        nearby = kind == "near" and f"county:{around}" in keys
        end = _list_end(text, spans[name], sorted(spans.values()))
        cue = _place_cue(text, occurrences[name], end, nearby)
        cue = _kept_or(cue, text[: spans[name][0]], text[end:])
        yield _Found(spans[name], "place", keys, cue)
    yield from _distances(text, named, area, omission)


def _place_occurrences(text, words, tokens, named):
    """Use whole place tokens for both the first mention and later refusals."""
    found = {}
    for match, _ in tokens:
        if match[0] in named:
            found.setdefault(match[0], []).append(match.span())
    for name in named.keys() - found.keys():
        # Unknown and historical names need not be in the place vocabulary.
        source = next(
            part
            for part in (words, cues._without_quoted_text(text), text)
            if name in part
        )
        found[name] = [m.span() for m in re.finditer(re.escape(name), source)]
    return found


def _list_end(text, span, spans):
    """Return the end of the list, because 都不要 after it means each name."""
    _, end = span
    for start, last in spans:
        if start >= end and continues_list(text[end:start]):
            end = last
    return end


def _place_cue(text, occurrences, end, nearby) -> Cue:
    span = occurrences[0]
    name = text[slice(*span)]
    if lifts_value(" ".join(_same_clause(text, span))):
        return "remove"
    around = text[: span[0]], text[end:]
    rejected = refusal(*around)
    if _is_excluded(text, occurrences) or excludes_period("", around[1]):
        rejected = "exclude"
    if rejected:
        return rejected
    if nearby:
        return "nearby"
    return "only" if places.restricts_place(text, (name,)) else ""


def _is_excluded(text, occurrences):
    """Whether an exclusion holds the place, and not only a part of a name.

    "Taipei, not New Taipei City" and "Taipei, not Taipei City Government
    data" both keep Taipei.
    """
    return any(
        match["x"] and match.start("x") <= start < match.end("x")
        for pattern, _ in cues._PLACE_EXCLUSIONS
        for match in pattern.finditer(text)
        for start, _ in occurrences
    )


def _distances(text, named, area, omission):
    """Read coordinates as an area and keep other distances unresolved."""
    spatial = [m for m in cues._SPATIAL_WORDING.finditer(text) if m["spatial"]]
    if spatial and area and (area.startswith("radius:") or not named):
        span = _phrase(spatial[0])[0], _phrase(spatial[-1])[1]
        yield _Found(span, "place", (area,))
        return
    # A named place already carries an adjacency cue such as 附近.
    spatial = [m for m in spatial if not named or _MEASURED.search(m[0])]
    if not (named or spatial):
        spatial = _unnamed_neighbours(text, omission)
    for match in spatial:
        yield _Found(_phrase(match), "place", cue=_distance_cue(text, match))


def _unnamed_neighbours(text, omission):
    """Find "near there" or 安平周邊. 周邊商品 is near no place."""
    patterns = (places._RELATIVE_LOCATION, places._EN_NEAR)
    for pattern in patterns if omission else ():
        if match := pattern.search(text):
            return [match]
    match = NEAR_OTHER.search(text)
    beside = match and _distance_cue(text, match) == "beside"
    return [match] if beside else []


def _distance_cue(text, match) -> Cue:
    """Say whether 附近 means the area in force, as in 那附近.

    學校附近 and "near the second result" are near something else.
    """
    if _MEASURED.search(match[0]):
        return ""
    other = match[1] if match.re in {places._EN_NEAR, NEAR_OTHER} else None
    if other is None and (
        before := _BEFORE_NEAR.search(text[: match.start()])
    ):
        other = before["other"]
    return "nearby" if is_connecting(other or "") else "beside"


def _phrase(match):
    """Return the span without the spaces and 的 around the wording."""
    start = match.start() + len(match[0]) - len(match[0].lstrip())
    return start, match.start() + len(match[0].rstrip(" 的"))
