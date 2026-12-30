"""Assemble the conditions of one turn in the order the visitor wrote them."""

import re
from collections.abc import Iterable, Mapping, Sequence
from itertools import pairwise

from depositarai.api.conversation import cues
from depositarai.api.conversation.cues import _LATEST
from depositarai.api.conversation.dates.calendar import calendar_text
from depositarai.api.conversation.dates.calendar_cache import parser_cache
from depositarai.api.conversation.dates.calendar_masking import (
    DATE_CLAUSE,
    same_clause,
    with_breaks,
)
from depositarai.api.conversation.format_wording import (
    mask_spans,
    paired_fields,
)
from depositarai.api.conversation.places import matching as places
from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.catalog.publishers import names_from_labels
from depositarai.ckan_ids import CKAN_UUID, citation_id
from depositarai.query_text import checked_query

from .condition_names import (
    choice_words,
    kept_fields,
    language_values,
    language_words,
    lifted_fields,
    unknown_limits,
)
from .file_mentions import _apart, _files, tool_operands
from .file_polarity import separates_values
from .mention_parts import (
    Found,
    Item,
    Mention,
    _direction,
    _signed,
    _without_values,
    choice_refusal,
    unread,
)
from .operands import Operand, written_operands
from .period_mentions import _times, _with_civil_dates
from .place_mentions import INFORMAL_REGION, read_places
from .publisher_mentions import (
    joined,
    listed_publishers,
    read_publishers,
    standing,
)
from .time_cues import asks_only_for_period
from .wording import exclusion_spans

_NOT_THE_NAME = re.compile(r"^偏好(?:(?:in|by)\s+)?|版$", re.I)
_QUOTED_VALUE = re.compile(r"\s*[「『“\"][^」』”\"]{1,16}[」』”\"]")


@parser_cache()
def read_mentions(
    query: str,
    context: dict[str, str] | None = None,
    year: str | None = None,
    *,
    publisher_labels: Iterable[str] = (),
    publisher_names: Mapping[str, tuple[str, ...]] | None = None,
) -> tuple[Mention, ...]:
    """Read every recognized condition in written order.

    A repeated date or file value gets one number each time, because each
    may have its own role; a repeated place name gets one. The context is
    the caller's verified clock. Without it, a relative period has no values.
    The year is the one in force, which 第二季 or 3月 refers to.
    A name from the catalog counts wherever it stands. Without publishing
    words it is bare, and only the planner can say that it is a condition.
    """
    # A citation's access date and the groups of a UUID are metadata.
    if citation_id(query) or CKAN_UUID.fullmatch(query.lower()):
        return ()
    query = checked_query(query)
    text = places.with_traditional_names(query)
    text, origin = _with_civil_dates(with_breaks(text), context, year)
    if publisher_names is None:
        publisher_names = names_from_labels(publisher_labels)
    unquoted = cues._without_quoted_text(text)
    names = [*listed_publishers(query, unquoted, origin, publisher_names)]
    found = _found(text, context, names)
    if (paired := paired_fields(text)) and not _is_one_period(found):
        found = [
            item._replace(values=()) if item.field in paired else item
            for item in found
        ]
    found = list(_with_directions(text, sorted(found)))
    # The period and place readers also recognize 以外 as a suffix.
    # In 除了 X 以外，也要 Y it introduces a second value.
    if added := exclusion_spans(text).added:
        found = [
            item._replace(cue="")
            if item.field in {"time", "place"}
            and item.cue == "exclude"
            and any(a <= item.span[0] < b for a, b in added)
            else item
            for item in found
        ]
    found = [
        _signed(unquoted, item, following)
        for item, following in zip(found, [*found[1:], None], strict=False)
    ]
    listed = [
        first.field == last.field
        and separates_values(text[first.span[1] : last.span[0]])
        for first, last in pairwise(found)
    ]
    mentions = tuple(
        Mention(
            item.field,
            query[origin[item.span[0]] : origin[item.span[1] - 1] + 1],
            item.values,
            item.cue,
            anchor=item.anchor,
            bare=item.bare,
            source=query,
            span=(origin[item.span[0]], origin[item.span[1] - 1] + 1),
            run=listed[:index].count(False),
            signed=item.signed,
            alone=len(found) == 1 and _is_whole_wish(text, item),
            reversed_range=item.field == "time"
            and bool(item.values)
            and text != query
            and bool(calendar_text(text[slice(*item.span)]).reversed_range),
        )
        for index, item in enumerate(found)
    )
    return _without_wishes(query, mentions)


def _without_wishes(query: str, mentions: tuple[Mention, ...]):
    """In "preferably English", the name is no filter. A notice says so.

    The wish must be nothing but this name, and the message must have no other
    language or publisher.
    """
    wishes = {
        _NOT_THE_NAME.sub("", wish).casefold()
        for wish in cues.preferences(query)
    }
    fields = [mention.field for mention in mentions]
    return tuple(
        mention
        for mention in mentions
        if mention.field not in {"language", "publisher"}
        or mention.text.casefold() not in wishes
        or mention.cue
        or len(mention.values) != 1
        or fields.count(mention.field) > 1
        or query.casefold().count(mention.text.casefold()) > 1
    )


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
    text: str,
    context: dict[str, str] | None,
    names: Sequence[Found],
):
    operands = written_operands(text)
    unquoted = cues._without_quoted_text(text)
    files = [item for item in operands if item.field != "time"]
    # The NC in CC BY-NC-SA is no file format.
    chosen = [Found(*item) for item in choice_words(unquoted)]
    # Excel 試算表 is more specific than 試算表, so the longer name wins.
    files = unread(_longest([*files, *tool_operands(unquoted)]), chosen)
    dates = [item for item in operands if item.field == "time"]
    kept = [Found(*item, cue="keep") for item in kept_fields(unquoted)]
    places_named, nearest = _named_places(text, unquoted)
    times = _times(_without_files(text, files), dates, context, nearest)
    refused = [*times, *places_named, *_apart(text, chosen, files)]
    # 沿用原本的年份 names the period in force, and no year.
    found = [*times, *_files(text, files, refused)]
    found = [item for item in found if item.values or unread([item], kept)]
    conditions = [*found, *chosen, *places_named, *kept]
    languages = [
        Found(span, "language", codes, bare=True)
        for span, codes in language_words(unquoted)
    ]
    asked = [*_other_conditions(unquoted, conditions)]
    # "In Japanese" can look like a place, so such a list goes before it.
    unknown = [item for item in languages if not item.values]
    languages = [item for item in languages if item.values]
    phrases = read_publishers(unquoted, conditions, names)
    others = [*phrases, *conditions, *asked, *languages]
    bare = joined(text, standing(text, names, others))
    phrases += [item for item in bare if item.bare]
    places_named = _beside_titles(text, places_named, names, phrases)
    # A place or format inside the label belongs to the publisher.
    found = unread(found, phrases)
    found += phrases
    found += unread([*chosen, *asked, *unknown], found)
    named = unread(places_named, [*found, *kept])
    # Like a place name, a publisher's title can contain a lift of its own.
    rest = mask_spans(unquoted, (item.span for item in phrases))
    lifted = lifted_fields(rest, [item.span for item in named])
    found += named
    for span, field in lifted:
        # 清除格式「PDF」 lifts one value and not the whole limit.
        if quoted := _QUOTED_VALUE.match(text, span[1]):
            found.append(Found((span[0], quoted.end()), field))
        else:
            found.append(Found(span, field, cue="any"))
    found += kept
    found = [_without_owned_doubt(text, item, found) for item in found]
    found += _without_values(unknown_limits(unquoted), found, "other")
    return found + [*standing(text, languages, found)]


def _beside_titles(
    text: str,
    named: Sequence[Found],
    names: Sequence[Found],
    phrases: Sequence[Found],
):
    """Read a place again if a publisher has it: 宜蘭縣漁會在宜蘭縣的調查.

    A repeated place has one number, and its first copy can be in the title.
    """
    hidden = {
        text[slice(*item.span)]
        for item in named
        if not unread([item], phrases)
    }
    if not hidden:
        return named
    titles = {value for item in phrases for value in item.values}
    copies = [item for item in names if titles.issuperset(item.values)]
    rest = mask_spans(text, [item.span for item in (*phrases, *copies)])
    again, _ = read_places(rest)
    return [*named, *(i for i in again if rest[slice(*i.span)] in hidden)]


def _without_owned_doubt(text: str, item: Found, found: Sequence[Found]):
    """In 不要 CSV 的台北公廁, the refusal belongs to CSV and not to 台北."""
    start, end = item.span
    clause = "".join(same_clause(text[:start], text[end:]))
    owned = item.cue == "undecided" and any(
        other.cue == "exclude" and text[slice(*other.span)] in clause
        for other in found
    )
    return item._replace(cue="") if owned else item


def latest_words(query: str):
    """Find the words that ask for the newest data first."""
    return (match.span() for match in _LATEST.finditer(query))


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


def _longest(items: Iterable[Item]):
    return sorted(items, key=lambda item: item.span[0] - item.span[1])


def _without_files(text: str, files: Iterable[Operand | Found]):
    """End a clause at each file value, so its wording stays with it.

    In "2018 年不要 .zip" the x keeps 不要 away from the end of the clause.
    """
    for item in files:
        start, end = item.span
        blank = "x,".rjust(end - start)[start - end :]
        text = text[:start] + blank + text[end:]
    return text


def _with_directions(text: str, found: Sequence[Found]):
    """In 授權改成 CC BY, the phrase replaces the values in force.

    Only the words up to the next condition count. In "CC BY as well as PDF",
    they join the two.
    """
    ends = [0, *(item.span[1] for item in found)]
    starts = [*(item.span[0] for item in found[1:]), None]
    fields = [item.field for item in found]
    for index, (item, end, start) in enumerate(zip(found, ends, starts)):
        if item.field in CATALOG_FIELDS and item.values:
            between = text[item.span[1] : start]
            last = start is None or bool(DATE_CLAUSE.search(between))
            before = text[end : item.span[0]]
            after = between if last else ""
            cue = (
                item.cue
                or choice_refusal(before, after)
                or _direction(
                    text,
                    item,
                    end,
                    ends=last,
                    first=item.field not in fields[:index],
                )
            )
            yield item._replace(cue=cue)
        else:
            yield item
