"""Find the conditions written in one turn, each with its stored value.

The planner sees them only by number. A mention without values names
something that the committed state cannot hold.
"""

import re
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from itertools import batched, pairwise
from typing import TypeVar

from depositarai.api.conversation import cues
from depositarai.api.conversation.dates.calendar import calendar_text
from depositarai.api.conversation.dates.calendar_cache import parser_cache
from depositarai.api.conversation.dates.calendar_masking import (
    DATE_CLAUSE,
    TOKEN_END,
    TOKEN_START,
    catalog_date_clause,
    without_titles,
)
from depositarai.api.conversation.dates.calendar_ranges import (
    bound_label,
    excludes_period,
    open_bound_parts,
    upper_bound,
)
from depositarai.api.conversation.dates.civil_dates import (
    _RELATIVE_PREFIX,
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
from depositarai.api.conversation.format_wording import (
    FORMAT_LABEL,
    paired_fields,
    required_together,
    split_clauses,
)
from depositarai.api.conversation.places import matching as places
from depositarai.api.conversation.wire.types import (
    MAX_CONDITION_YEAR,
    MIN_CONDITION_YEAR,
)
from depositarai.api.shared.dates import Interval
from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.catalog.policy import catalog_label
from depositarai.catalog.query import HAN, MAX_QUERY_CHARS
from depositarai.ckan_ids import CKAN_UUID, citation_id
from depositarai.query_text import checked_query

from .file_polarity import (
    continues_list,
    file_polarity,
    nearby_refusal,
    optional_members,
    overriding_cue,
    refuses_run,
    separates_values,
    suffix_operation,
)
from .mention_parts import (
    Cue,
    Field,
    Found,
    Mention,
    kept_or,
    same_clause,
)
from .operands import Operand, bare_recent_spans, written_operands
from .place_mentions import read_places
from .time_cues import (
    Guard,
    asks_only_for_period,
    near_time_bound,
    range_operands,
    replaces_period,
    time_guard,
)
from .wording import (
    APPROXIMATE,
    COUNT_FROM_DATE,
    INFORMAL_REGION,
    OF_THAT_YEAR,
    OPEN_SYMBOL,
    PERIOD,
    THAT_YEAR,
    YEAR_PART,
    YEARLESS,
    adds_period,
    bound_noun,
    choice_words,
    era_forms,
    is_connecting,
    kept_fields,
    language_values,
    latest_words,
    lifted_fields,
    lifts_value,
    plain_forms,
    publisher_tail,
    publishers,
    refusal,
    replaces_others,
    tool_operands,
    unknown_limits,
)

MAX_MENTIONS = 12
_QUOTED_VALUE = re.compile(r"\s*[「『“\"][^」』”\"]{1,16}[」』”\"]")
_YEARS = range(MIN_CONDITION_YEAR, MAX_CONDITION_YEAR + 1)


_Item = TypeVar("_Item", Operand, Found)


def only_conditions(query: str, mentions: tuple[Mention, ...]) -> bool:
    """Whether the message has nothing but conditions, as in 那 2016 年呢.

    Such a message changes the search in force and never names a subject.
    """
    return bool(mentions) and not own_words(query, mentions)


def says_more(query: str, subject: str, mentions: Sequence[Mention]) -> bool:
    """Whether the message has words beside its conditions and the subject.

    The planner can overlook 沙丘 in 改找沙丘，年份照舊.
    """
    words = own_words(query, mentions)
    if subject:
        # Han words can touch their neighbours, as in 2012 年的水鳥.
        start = "" if HAN.fullmatch(subject[0]) else r"(?<!\w)"
        end = "" if HAN.fullmatch(subject[-1]) else r"(?!\w)"
        pattern = start + re.escape(subject) + end
        words = re.sub(pattern, "", words, flags=re.IGNORECASE).strip()
    return not is_connecting(words)


def words_beside(
    query: str, conditions: Sequence[Mention], *, keep: Collection[str] = ()
) -> list[str]:
    """Keep numbered phrases in place, even when a later one repeats them."""
    if conditions and conditions[0].source and query != conditions[0].source:
        query = checked_query(query)
    parts, start, cursor = [], 0, 0
    for key, mention in numbered(conditions).items():
        at = (
            mention.span[0]
            if mention.source == query
            else query.find(mention.text, cursor)
        )
        if at < 0:
            continue
        cursor = at + len(mention.text)
        if key not in keep:
            before = query[start:at]
            if mention.field == "formats":
                before = FORMAT_LABEL.sub("", before)
            parts.append(before)
            start = cursor
    return [*parts, query[start:]]


def own_words(
    query: str, conditions: Sequence[Mention], *, keep: Collection[str] = ()
) -> str:
    """Return the message without these conditions and what connects them."""
    parts = words_beside(query, conditions, keep=keep)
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
    *,
    publisher_labels: Iterable[str] = (),
) -> tuple[Mention, ...]:
    """Read every recognized condition in written order.

    A repeated date or file value gets one number each time, because each
    may have its own role; a repeated place name gets one. The context is
    the caller's verified clock. Without it, a relative period has no values.
    The year is the one in force, which 第二季 or 3月 refers to.
    Only a publisher phrase can use the current catalog labels.
    """
    # A citation's access date and the groups of a UUID are metadata.
    if citation_id(query) or CKAN_UUID.fullmatch(query.lower()):
        return ()
    query = checked_query(query)
    text = places.with_traditional_names(query)
    text, origin = _with_civil_dates(text, context, year)
    found = _found(text, context, publisher_labels)
    if (paired := paired_fields(text)) and not _is_one_period(found):
        found = [
            item._replace(values=()) if item.field in paired else item
            for item in found
        ]
    unquoted = cues._without_quoted_text(text)
    found = list(_with_directions(text, sorted(found)))
    found = [
        _signed(unquoted, item, following)
        for item, following in zip(found, [*found[1:], None], strict=False)
    ]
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
            source=query,
            span=(origin[item.span[0]], origin[item.span[1] - 1] + 1),
            run=joined[:index].count(False),
            signed=item.signed,
            alone=len(found) == 1 and _is_whole_wish(text, item),
            reversed_range=item.field == "time"
            and bool(item.values)
            and text != query
            and bool(calendar_text(text[slice(*item.span)]).reversed_range),
        )
        for index, item in enumerate(found)
    )


_MINUS = re.compile(rf"{TOKEN_START}-$")
_TOKEN_END = re.compile(TOKEN_END)


def _signed(text: str, item: Found, following: Found | None):
    """Attach a sign only to the value it touches, outside quoted titles."""
    start, end = item.span
    if not item.values or not _TOKEN_END.match(text, end):
        return item
    before = text[:start]
    if item.field in {"formats", "extensions", "place"} and _MINUS.search(
        before
    ):
        return _negative(item, start - 1)
    if item.field == "formats" and (label := FORMAT_LABEL.search(before)):
        if "-" in label[0]:
            return _negative(item, label.start())
        # A single heading for a list, as in 格式:PDF 或 XLSX, belongs
        # to the list. Its members keep their separate planner phrases.
        if (
            following
            and following.field == item.field
            and separates_values(text[end : following.span[0]])
        ):
            return item
        return item._replace(span=(label.start(), end), signed=True)
    if item.field == "time" and (bound := bound_label(before)):
        return _signed_bound(item, before, bound)
    return item


def _signed_bound(item: Found, before: str, bound: re.Match[str]):
    cue = item.cue
    if cue in {"", "unclear_bound", "added", "whole", "from", "until"}:
        cue = "until" if upper_bound(bound) else "from"
    if excludes_period(before[: bound.start()], ""):
        cue = "exclude"
    return item._replace(
        span=(bound.start(), item.span[1]), cue=cue, signed=True
    )


def _negative(item: Found, start: int):
    """A second refusal cannot make the first one a requirement."""
    cue: Cue = "refused_twice" if item.cue else "exclude"
    return item._replace(span=(start, item.span[1]), cue=cue, signed=True)


def _is_whole_wish(text: str, item: Found):
    start, end = item.span
    return (
        item.field == "time"
        and item.cue == "whole"
        and asks_only_for_period(text[:start], text[end:])
    )


def _is_one_period(found: Sequence[Found]):
    """Whether two dates are its ends: from 2018 in CSV and PDF until 2020."""
    cues = {item.cue for item in found if item.field == "time"}
    return not cues.isdisjoint({"until", "end"}) and not cues.isdisjoint(
        {"from", "start", "unclear_bound"}
    )


def _found(
    text: str, context: dict[str, str] | None, publisher_labels: Iterable[str]
):
    operands = written_operands(text)
    unquoted = cues._without_quoted_text(text)
    files = [item for item in operands if item.field != "time"]
    # The NC in CC BY-NC-SA is no file format.
    chosen = [Found(*item) for item in choice_words(unquoted)]
    # Excel 試算表 is more specific than 試算表, so the longer name wins.
    files = _unread(_longest([*files, *tool_operands(unquoted)]), chosen)
    dates = [item for item in operands if item.field == "time"]
    kept = [Found(*item, cue="keep") for item in kept_fields(unquoted)]
    places_named, nearest = _named_places(text, unquoted)
    times = _times(_without_files(text, files), dates, context, nearest)
    refused = [*times, *places_named, *_apart(text, chosen, files)]
    # 沿用原本的年份 names the period in force, and no year.
    found = [*times, *_files(text, files, refused)]
    found = [item for item in found if item.values or _unread([item], kept)]
    conditions = [*found, *chosen, *places_named, *kept]
    phrases = _publishers(unquoted, conditions, publisher_labels)
    # A place or format inside the label belongs to the publisher.
    found = _unread(found, phrases)
    found += phrases
    found += _unread(
        [*chosen, *_other_conditions(unquoted, conditions)], found
    )
    named = _unread(places_named, [*found, *kept])
    lifted = lifted_fields(unquoted, [item.span for item in named])
    found += named
    for span, field in lifted:
        # 清除格式「PDF」 lifts one value and not the whole limit.
        if quoted := _QUOTED_VALUE.match(text, span[1]):
            found.append(Found((span[0], quoted.end()), field))
        else:
            found.append(Found(span, field, cue="any"))
    found += kept
    found = [_without_owned_doubt(text, item, found) for item in found]
    return found + _without_values(unknown_limits(unquoted), found, "other")


def _apart(
    text: str, chosen: Sequence[Found], files: Iterable[Operand | Found]
):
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


def _without_owned_doubt(text: str, item: Found, found: Sequence[Found]):
    """In 不要 CSV 的台北公廁, the refusal belongs to CSV and not to 台北."""
    clause = "".join(same_clause(text, item.span))
    owned = item.cue == "undecided" and any(
        other.cue == "exclude" and text[slice(*other.span)] in clause
        for other in found
    )
    return item._replace(cue="") if owned else item


def _other_conditions(text: str, conditions: Sequence[Found]):
    for span in latest_words(text):
        yield Found(span, "other", cue="latest")
    # "In English" can also look like a place with no catalog value.
    spans = (
        item.span
        for item in conditions
        if item.cue != "topic" and (item.values or item.cue == "keep")
    )
    for span, codes in language_values(text, spans):
        yield Found(span, "language", codes)


def _publishers(
    text: str, conditions: Sequence[Found], publisher_labels: Iterable[str]
):
    phrases = list(publishers(text))
    if not phrases:
        return []
    labels = _publisher_names(publisher_labels)
    found = []
    for start, match in phrases:
        if match["en"]:
            item = _english_publisher(text, start, match, conditions, labels)
        else:
            item = Found((start, match.end()), "other")
            if not _unread([item], conditions):
                continue
            item = _publisher(match["zh"], item, labels)
        found.append(item)
    return _unread(found, [])


def _english_publisher(
    text: str,
    start: int,
    match: re.Match[str],
    conditions: Sequence[Found],
    labels: Mapping[str, set[str]],
):
    begin = match.start("en")
    end = match.end()
    for item in conditions:
        if (
            item.field in {"formats", "extensions"}
            and begin < item.span[0] < end
        ):
            end = item.span[0]
    name = text[begin:end].rstrip("?!？！ ")
    if end < match.end():
        name = re.sub(r"\s+(?:and|or)$", "", name, flags=re.I)
    limit = begin + len(name)
    if label := _longest_label(text, begin, limit, labels):
        stop, values = label
        item = Found((start, stop), "other")
        if len(values) == 1:
            return item._replace(field="publisher", values=tuple(values))
        return item
    if not name:
        return Found((start, begin), "other")
    return _publisher(name, Found((start, limit), "other"), labels)


def _longest_label(
    text: str, begin: int, limit: int, labels: Mapping[str, set[str]]
):
    # A comma or a trailing cue can belong to a longer catalog label.
    # Try whole labels from the same start, longest first.
    for stop in range(len(text), begin, -1):
        if stop < len(text) and text[stop] not in " ,;.!?":
            continue
        if stop < limit and not publisher_tail(text[stop:limit]):
            continue
        if values := labels.get(_publisher_key(text[begin:stop])):
            return stop, values
    return None


def _publisher_key(name: str):
    return places.with_traditional_names(name).replace("臺", "台").lower()


def _publisher_spellings(label: str):
    name = _publisher_key(label)
    yield name
    for suffix in ("股份有限公司", "有限公司"):
        if name.endswith(suffix):
            if short := name.removesuffix(suffix).rstrip():
                yield short
            break


def _publisher_names(labels: Iterable[str]):
    names: dict[str, set[str]] = defaultdict(set)
    for label in set(labels):
        if catalog_label(label):
            for key in _publisher_spellings(label):
                names[key].add(label)
    return names


def _publisher(phrase: str, item: Found, names: Mapping[str, set[str]]):
    """Keep the notice unless a whole name identifies one catalog value."""
    name = _publisher_key(phrase)
    for start in range(len(name)):
        if values := names.get(name[start:]):
            prefix = name[:start]
            if len(values) != 1 or not _publisher_lead(prefix):
                return item
            # 不要臺南市政府發布 includes the refusal in the notice span.
            return item._replace(
                field="publisher",
                values=tuple(values),
                cue=_choice_refusal(prefix, ""),
            )
    return item


def _publisher_lead(prefix: str):
    """Allow connecting words before the name, but never a partial word."""
    return (
        not re.search(r"[a-z0-9_]$", prefix)
        and is_connecting(prefix)
        and not separates_values(prefix)
    )


def _named_places(text: str, unquoted: str):
    """Read places, also right after a lifted limit: 全台南部 has 南部."""
    regions = INFORMAL_REGION.finditer(unquoted)
    named = [Found(match.span(), "place") for match in regions]
    limits = [Found(*item) for item in lifted_fields(unquoted)]
    if limits:
        named.extend(read_places(_without_files(text, limits))[0])
    places_found, nearest = read_places(text)
    named.extend(places_found)
    # 台南 is no part of 全台南部地區.
    return _longest(named), nearest


def _longest(items: Iterable[_Item]):
    return sorted(items, key=lambda item: item.span[0] - item.span[1])


def _unread(items: Iterable[_Item], found: Sequence[Operand | Found]):
    """Read the words of each item once; repeated readings are dropped."""
    fresh = []
    for item in items:
        start, end = item.span
        used = (other.span for other in (*found, *fresh))
        if not any(start < last and first < end for first, last in used):
            fresh.append(item)
    return fresh


def _with_civil_dates(
    query: str, context: dict[str, str] | None, year: str | None
):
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


def _civil_forms(text: str, context: dict[str, str] | None, year: str | None):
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


def _part_of_year(part: re.Match[str], year: str):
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


def _without_files(text: str, files: Iterable[Operand | Found]):
    """End a clause at each file value, so its wording stays with it.

    In "2018 年不要 .zip" the x keeps 不要 away from the end of the clause.
    """
    for item in files:
        start, end = item.span
        blank = "x,".rjust(end - start)[start - end :]
        text = text[:start] + blank + text[end:]
    return text


def _times(
    text: str,
    dates: Sequence[Operand],
    context: dict[str, str] | None,
    nearest: Sequence[tuple[int, int]],
):
    unquoted = cues._without_quoted_text(text)
    # 3 到 6 月 names months, but 三五年內 is an approximate duration.
    months = [match.span() for match in YEARLESS.finditer(unquoted)]
    periods = [m.span() for m in PERIOD.finditer(unquoted)]
    vague = [at for at in periods if APPROXIMATE.search(text[slice(*at)])]
    # The dashes of a named period are part of its name.
    for pattern in (_TO_DATE, _NAMED_RE):
        periods.extend(m.span() for m in pattern.finditer(unquoted))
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
        found += _unread([lunar._replace(cue=lunar.cue or "lunar")], found)
    dates = _unread([*dates, *_relative_periods(text, context)], found)
    dates.sort(key=lambda item: item.span)
    found += _dates(text, unquoted, dates[:MAX_MENTIONS])
    # Keep a number for every other period, without reading its wording.
    spans = [item.span for item in dates[MAX_MENTIONS:]]
    if calendar_text(text).reason in {"ambiguous_era", "invalid_date"}:
        spans += (m.span() for m in _date_matches(without_titles(text)))
    return found + _without_values([*spans, *months, *periods], found)


def _without_values(
    spans: Iterable[tuple[int, int]],
    found: Sequence[Found],
    field: Field = "time",
):
    return _unread((Found(span, field) for span in spans), found)


def _dates(text: str, unquoted: str, dates: Sequence[Operand]):
    ranges = list(range_operands(text, dates))
    singles = _unread(dates, ranges)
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
    for one, other in [*pairwise(found), *pairwise(found[::-1])]:
        first, last = sorted((one.span, other.span))
        between = text[first[1] : last[0]].strip(" 的年")
        if one.cue in {"exclude", "remove"} and continues_list(between):
            found[found.index(other)] = other._replace(cue=one.cue)
    return found


def _relative_periods(text: str, context: dict[str, str] | None):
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


def _time(text: str, item: Operand, singles: int = 0):
    """Read one period; singles counts the separate dates of the message."""
    around = same_clause(text, item.span)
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


def _files(text: str, operands: Sequence[Operand], others: Sequence[Found]):
    # A label belongs to its value, even for the readers of "both" and "not".
    for item in operands:
        start = item.span[0]
        if item.field == "formats" and (
            label := FORMAT_LABEL.search(text[:start])
        ):
            text = text[: label.start()] + " " * len(label[0]) + text[start:]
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
            yield Found(item.span, item.field, item.values, cue)


def _direction(
    text: str, item: Operand | Found, end: int, *, ends: bool
) -> Cue:
    """Say whether the value replaces the formats in force or joins them."""
    before = text[end : item.span[0]]
    # After another value, as in 把 PDF 換成 CSV, 換成 replaces only that one.
    first = not end or DATE_CLAUSE.search(before)
    if first and replaces_others(before):
        return "whole"
    after = same_clause(text, item.span)[1] if ends else ""
    return "added" if adds_period(before, after) else ""


def _with_directions(text: str, found: Sequence[Found]):
    """In 授權改成 CC BY, the phrase replaces the values in force.

    Only the words up to the next condition count. In "CC BY as well as PDF",
    they join the two.
    """
    ends = [0, *(item.span[1] for item in found)]
    starts = [*(item.span[0] for item in found[1:]), None]
    for item, end, start in zip(found, ends, starts):
        if item.field in CATALOG_FIELDS and item.values:
            between = text[item.span[1] : start]
            last = start is None or bool(DATE_CLAUSE.search(between))
            before = text[end : item.span[0]]
            after = between if last else ""
            cue = (
                item.cue
                or _choice_refusal(before, after)
                or _direction(text, item, end, ends=last)
            )
            yield item._replace(cue=cue)
        else:
            yield item


def _choice_refusal(before: str, after: str):
    # The planner still decides whether to exclude, lift a limit or
    # keep the phrase in the topic. A refusal rules out a request.
    cue = "undecided" if refusal(before, after) else ""
    return kept_or(cue, before, after)


def _without_refused(
    text: str, others: Sequence[Found], spans: Sequence[tuple[int, int]]
):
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


def _refusals(
    gaps: Sequence[str],
    around: Sequence[tuple[str, str, bool]],
    polarities: Sequence[Cue | None],
) -> list[Cue]:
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


def _group_cue(
    item: Operand,
    groups: Mapping[Cue, Mapping[str, set[str] | frozenset[str]]],
) -> Cue:
    """Say whether the message requires the value with others or waives it."""
    for cue, values in groups.items():
        if item.values and values[item.field].issuperset(item.values):
            return cue
    return ""


def _lists(text: str, operands: Sequence[Operand]):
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


def _suffixes_together(text: str):
    for _, mode, operand in map(suffix_operation, split_clauses(text)):
        if mode == "all" and operand and not operand[1]:
            yield from (value.lstrip(".") for value in operand[0])
