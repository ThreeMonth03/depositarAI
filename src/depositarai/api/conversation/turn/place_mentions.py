"""Find the places and distances in a message."""

import re
from collections.abc import Iterable, Mapping, Sequence

from depositarai.api.conversation import cues
from depositarai.api.conversation.dates.calendar_masking import same_clause
from depositarai.api.conversation.dates.calendar_ranges import (
    excludes_period,
)
from depositarai.api.conversation.places import matching as places
from depositarai.api.conversation.places.coordinates import ADJACENT, NOT_NEAR
from depositarai.catalog.names import read_names
from depositarai.catalog.search_terms import word_edges

from .condition_names import is_language_name, lifts_value
from .file_polarity import (
    continues_list,
    separates_values,
)
from .mention_parts import Cue, Found, Mention, kept_or
from .wording import (
    _CONNECTING,
    exclusion_spans,
    is_connecting,
    refusal,
)

# Names for several counties that match no catalog region.
_INFORMAL = (
    "|".join(
        word_edges(name, re.escape(name).replace(r"\ ", r"[-\s]+"))
        for name in sorted(
            read_names("informal", {"notice"})["names"], key=len, reverse=True
        )
    )
    or "(?!)"
)
INFORMAL_REGION = re.compile(
    rf"(?:{_INFORMAL})"
    r"(?!溪|大[圳橋桥學学]|[藥药縱纵])(?:地[區区]|平原|生活圈)?"
    r"|\b(?:north|south|east|west|central|mid)(?:ern)?[-\s]+"
    r"(?:region|area|part|side|coast|half|counties|cities)\b(?!\s+of\b)",
    re.I,
)


# Near something that is no place name: 安平周邊, around that site's area.
NEAR_OTHER = re.compile(
    rf"(?<=\w)(?:{ADJACENT})|\b(?:near|around)\s+(?=(?:the|that|this)\b)"
    rf"\w+(?P<other>(?:\s+(?!(?:{_CONNECTING.pattern})(?!['’]))[\w'’-]+)+)",
    re.I,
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
        or mention.cue in {"", "only"}
        and not _MEASURED.search(mention.text)
    )


def read_places(text: str):
    text = places.with_township(text)
    words = places._place_words(text)
    decision, nearest, anchors, word = places.read_area(words)
    area, omission, choices = decision
    named = places.stated_places(text, words)
    kind, _, around = (area or "").partition(":")
    nearby_keys = {f"county:{code}" for code in choices or (around,)}
    if choices:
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
    features = {item.name: item for item in anchors.values() if item.feature}
    for phrase, item in anchors.items():
        keys = tuple(f"county:{code}" for code in item.codes)
        # In 臺灣臺南附近, 臺南 is a mention already.
        if item.feature or item.parent or keys not in named.values():
            inside = f"{item.parent} {phrase}"
            named = {n: k for n, k in named.items() if n not in inside}
            named[item.name] = keys
    occurrences = _place_occurrences(text, words, tokens, named)
    # A repeated name has one mention but can still end a list.
    spans = sorted(
        span for matches in occurrences.values() for span in matches
    )
    found = []
    for name, keys in named.items():
        # "In English" can look like an unknown place.
        if not keys and is_language_name(name):
            continue
        nearby = kind == "near" and nearby_keys.issuperset(keys) and bool(keys)
        first = occurrences[name][0]
        cue = _place_cue(text, occurrences[name], spans, nearby)
        found.append(
            Found(first, "place", keys, cue, anchor=features.get(name))
        )
    distances = [*_distances(text, named, area, omission, word)]
    areas = [match.span() for match, _ in tokens]
    return _refused(text, found, distances, areas), nearest


def _refused(
    text: str,
    names: list[Found],
    distances: list[Found],
    areas: Iterable[tuple[int, int]],
):
    """Refuse every place if "not near" leads to one list of them all.

    With any other place in the message, "not near" changes nothing. A
    distance or a point beside a name is such a place, too.
    """
    found = names + distances
    lead = NOT_NEAR.search(text)
    if not lead or (names and distances):
        return found
    end = lead.end()
    for start, last in sorted({*areas, *(item.span for item in found)}):
        if start != lead.end() and not separates_values(text[end:start]):
            return found
        end = last
    return [item._replace(cue="exclude") for item in found]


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
    text: str,
    occurrences: Sequence[tuple[int, int]],
    spans: Sequence[tuple[int, int]],
    nearby: bool,
) -> Cue:
    span = start, end = occurrences[0]
    name = text[start:end]
    if lifts_value(" ".join(same_clause(text[:start], text[end:]))):
        return "remove"
    end = _list_end(text, span, spans)
    exclusions = exclusion_spans(text)
    if listed := _holding(exclusions.place_lists, occurrences):
        # In "neither A nor B" count refusals around the whole list.
        start, end = listed
    exclusion = _holding(exclusions.rejected, occurrences)
    around = text[:start], text[end:]
    if exclusion:
        return kept_or("exclude", *around)
    # A repeated name gets one number, but the refusal can follow its
    # last occurrence, as in 臺北，臺北和花蓮都不要.
    for later in occurrences[1:]:
        tail = _list_end(text, later, spans)
        cue = _place_refusal(text[: later[0]], text[tail:])
        if cue == "exclude":
            return cue
    if rejected := _place_refusal(*around):
        return rejected
    if nearby:
        return "nearby"
    cue = "only" if places.restricts_place(text, (name,)) else ""
    return kept_or(cue, *around)


def _place_refusal(before: str, after: str) -> Cue:
    if excludes_period("", after):
        return kept_or("exclude", before, after)
    # "without injuries in Taipei" still names Taipei.
    lead = re.sub(r"\b(?:without|not)\s+(?=\S)", " ", before, flags=re.I)
    if rejected := refusal(lead, after):
        return kept_or(rejected, before, after)
    return ""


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
    word: str | None,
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
        cue, phrase = _distance_cue(text, match), _phrase(match)
        if cue == "beside" and match.re is not NEAR_OTHER:
            yield from _noun_beside(text, word or "", phrase)
        yield Found(phrase, "place", cue=cue)


# 那學校附近 asks about the school, as 那座橋附近 does about the bridge.
_POINTING = re.compile(r"^[那這这][麼么座個个間间條条所]?")


def _noun_beside(text: str, word: str, phrase: tuple[int, int]):
    """Read 學校附近 as one phrase, because the school is a search word.

    In 去年附近, the date already has the word, so only 附近 remains. The
    second result (第二筆) is no search word either.
    """
    start, end = phrase
    word = _POINTING.sub("", word)
    at = text.rfind(word, 0, end)
    if (
        word
        and at >= 0
        and not text[at + len(word) : start].strip()
        and not cues._RESULT_RANK.search(word)
        and not cues._SHOWN_RESULT.search(word)
        and not cues._DATASET_REFERENCE.search(word)
    ):
        anchor = places.Anchor(word, (), word)
        span = min(at, start), end
        yield Found(span, "other", cue="topic", anchor=anchor)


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
