"""Find the places and distances in a message."""

import re
from collections.abc import Iterable, Mapping, Sequence

from depositarai.api.conversation import cues
from depositarai.api.conversation.dates.calendar_ranges import (
    excludes_period,
)
from depositarai.api.conversation.places import matching as places

from .file_polarity import (
    continues_list,
)
from .mention_parts import Cue, Found, Mention, kept_or, same_clause
from .wording import (
    NEAR_OTHER,
    exclusion_spans,
    is_connecting,
    is_language_name,
    lifts_value,
    refusal,
)

_BEFORE_NEAR = re.compile(
    r"(?P<other>\w*?)"
    r"(?:[這这那](?:[裡裏里兒儿邊边]|[個个]?地[區区方點点])?的?)?$"
)
# A distance or a coordinate, and not only 附近.
_MEASURED = re.compile(r"\d|公[里尺]|km|met(?:er|re)|mile", re.I)


def names_place(mention: Mention) -> bool:
    """Whether the phrase is a place name, and no distance or 那附近."""
    return mention.field == "place" and (
        bool(mention.values)
        or not (mention.cue or _MEASURED.search(mention.text))
    )


def read_places(text: str):
    (area, omission, choices), nearest = places.read_area(text)
    return _place_mentions(text, area, omission, choices), nearest


def _place_mentions(
    text: str, area: str | None, omission: str | None, choices: tuple[str, ...]
):
    named = places.stated_places(text)
    kind, _, around = (area or "").partition(":")
    words = places._place_words(text)
    nearby_keys = {f"county:{code}" for code in choices or (around,)}
    if choices:
        # A locality can be the whole operand of "near" without being
        # a township name that we would recognize elsewhere in a sentence.
        word = places._near_place(words)
        if word and not nearby_keys.intersection(
            key for keys in named.values() for key in keys
        ):
            named[word] = tuple(f"county:{code}" for code in choices)
        kind = places.nearby_kind(text)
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
    # A repeated name has one mention but can still end a list.
    spans = sorted(
        span for matches in occurrences.values() for span in matches
    )
    for name, keys in named.items():
        # "In English" can look like an unknown place.
        if not keys and is_language_name(name):
            continue
        nearby = kind == "near" and nearby_keys.issuperset(keys) and bool(keys)
        first = occurrences[name][0]
        end = _list_end(text, first, spans)
        cue = _place_cue(text, occurrences[name], end, nearby)
        yield Found(first, "place", keys, cue)
    yield from _distances(text, named, area, omission)


def _place_occurrences(
    text: str,
    words: str,
    tokens: Sequence[tuple[re.Match[str], tuple[str, ...]]],
    named: Mapping[str, tuple[str, ...]],
):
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


def _list_end(
    text: str, span: tuple[int, int], spans: Sequence[tuple[int, int]]
):
    """Return the end of the list, because 都不要 after it means each name."""
    _, end = span
    for start, last in spans:
        if start >= end and continues_list(text[end:start]):
            end = last
    return end


def _place_cue(
    text: str, occurrences: Sequence[tuple[int, int]], end: int, nearby: bool
) -> Cue:
    span = occurrences[0]
    name = text[slice(*span)]
    if lifts_value(" ".join(same_clause(text, span))):
        return "remove"
    start = span[0]
    exclusions = exclusion_spans(text)
    if listed := _holding(exclusions.place_lists, occurrences):
        # In "neither A nor B" count refusals around the whole list.
        start, end = listed
    exclusion = _holding(exclusions.rejected, occurrences)
    around = text[:start], text[end:]
    if exclusion or excludes_period("", around[1]):
        return kept_or("exclude", *around)
    # A refusal with a separate operand can precede the location.
    # "without injuries in Taipei" still names Taipei.
    before = re.sub(r"\b(?:without|not)\s+(?=\S)", " ", around[0], flags=re.I)
    if rejected := refusal(before, around[1]):
        return kept_or(rejected, *around)
    if nearby:
        return "nearby"
    cue: Cue = "only" if places.restricts_place(text, (name,)) else ""
    return kept_or(cue, *around)


def _holding(
    spans: Iterable[tuple[int, int]], occurrences: Sequence[tuple[int, int]]
):
    """Find the exclusion holding a whole place, not just part of its name.

    "Taipei, not New Taipei City" and "Taipei, not Taipei City Government
    data" both keep Taipei.
    """
    for first, last in spans:
        if any(first <= start < last for start, _ in occurrences):
            return first, last
    return None


def _distances(
    text: str,
    named: Mapping[str, tuple[str, ...]],
    area: str | None,
    omission: str | None,
):
    """Read coordinates as an area and keep other distances unresolved."""
    spatial = [m for m in cues._SPATIAL_WORDING.finditer(text) if m["spatial"]]
    if spatial and area and (area.startswith("radius:") or not named):
        span = _phrase(spatial[0])[0], _phrase(spatial[-1])[1]
        yield Found(span, "place", (area,))
        return
    # A named place already carries an adjacency cue such as 附近.
    spatial = [m for m in spatial if not named or _MEASURED.search(m[0])]
    if not (named or spatial):
        spatial = _unnamed_neighbours(text, omission)
    for match in spatial:
        yield Found(_phrase(match), "place", cue=_distance_cue(text, match))


def _unnamed_neighbours(text: str, omission: str | None):
    """Find "near there" or 安平周邊. 周邊商品 is near no place."""
    patterns = (places._RELATIVE_LOCATION, places._EN_NEAR)
    for pattern in patterns if omission else ():
        if match := pattern.search(text):
            return [match]
    match = NEAR_OTHER.search(text)
    return [match] if match and _distance_cue(text, match) == "beside" else []


def _distance_cue(text: str, match: re.Match[str]) -> Cue:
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


def _phrase(match: re.Match[str]):
    """Return the span without the spaces and 的 around the wording."""
    start = match.start() + len(match[0]) - len(match[0].lstrip())
    return start, match.start() + len(match[0].rstrip(" 的"))
