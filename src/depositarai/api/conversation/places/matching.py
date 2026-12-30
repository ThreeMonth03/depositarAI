"""Extract spatial intent from the user's words and resolve pinned areas."""

import re
from collections.abc import Iterable
from functools import lru_cache
from typing import NamedTuple

from depositarai.api.conversation import cues
from depositarai.api.conversation.dates.calendar_cache import _memoize_for_turn
from depositarai.api.conversation.dates.calendar_eras import number
from depositarai.api.conversation.dates.calendar_masking import (
    without_quoted_titles,
)
from depositarai.api.conversation.dates.civil_dates import stated_years
from depositarai.api.conversation.format_wording import (
    _exclusion_clauses,
    mask_spans,
)
from depositarai.catalog import spatial
from depositarai.catalog.formats import EXTENSION_FORMATS
from depositarai.catalog.names import one_of
from depositarai.catalog.regions import (
    _Hit,
    lookup_query_place,
    place_spans,
    shared_place_names,
    with_traditional_names,
)
from depositarai.conditions.query import FORMATS, is_area_preference

from . import english_regions, features, romanizations
from . import names as place_names

DIRECTION_CONDITION = "地區篩選"
_DIRECTIONS = re.compile(cues.CHINESE_REGIONS)
_ADJACENT = r"附近|[鄰邻]近|周[邊边]|周遭"
_NEAR = rf"{_ADJACENT}|一[帶带]"
_PAIR = r"([+-]?\d{1,3}(?:\.\d+)?)"
_SEPARATE_AXES = re.compile(
    rf"北[緯纬]\s*{_PAIR}[^0-9]{{0,8}}[東东][經经]\s*{_PAIR}|"
    rf"[東东][經经]\s*{_PAIR}[^0-9]{{0,8}}北[緯纬]\s*{_PAIR}"
)
_COORDINATES = re.compile(
    r"(?:(?:座[標标]|[經经][緯纬]度|coordinates?)\s*+|(?<!\s)\s++|)"
    rf"(?:[([]\s*+)?{_PAIR}\s*+[,、]\s*+{_PAIR}(?!\.?\d)",
    re.I,
)
_RADIUS = re.compile(
    r"(?P<amount>(?:[+−-]\s*+|(?<!\s)\s++|)"
    r"(?:(?<!\d)\d++(?:\.\d++)?|\.\d++"
    rf"|(?<![{cues._DISTANCE_HAN}])[{cues._DISTANCE_HAN}]++))"
    r"\s*+(?P<unit>公里|公尺|km\b|meters?\b|kilomet(?:er|re)s?\b)",
    re.I,
)
_PREFIX = re.compile(
    r"^(?:我想|想|請|请|幫我|帮我|替我|希望|想要|要|有沒有|有没有|"
    r"找找|找|尋找|寻找|查查|查詢|查询|查|搜尋|搜索|"
    r"改成|改為|只要|只限|僅限|限於|位於|來自|關於|在|從|的|\s)+"
)
_CLAUSE_SEPARATOR = r",，。！？?!;；:"
_CLAUSE_BREAK = re.compile(rf"[{_CLAUSE_SEPARATOR}]")
_REREAD_REGIONS = 12
_FEATURE_NAME = re.compile(
    r"[\u3400-\u9fff]{2,}(?:[溪河川湖潭島嶼灣山港站]|水庫|公園)"
)
NOT_NEAR = re.compile(r"\bnot\s+(?:near|around)\s+", re.I)
_IN = re.compile(r"\s+in\s+", re.I)
_YEAR = re.compile(r"(?:民國\s*)?\d{2,4}\s*年\s*的?\s*")
_FILE_FORMATS = frozenset((*FORMATS, *EXTENSION_FORMATS.values()))
_AREA_PARENS = re.compile(r"[（(]([^）)]+)[）)]")
_QUALIFIER = re.compile(r"^(?:[臺台][灣湾](?:地[區区])?\s*的?\s*)?$")
_NEAR_BEFORE = re.compile(
    rf"(?<![^{_CLAUSE_SEPARATOR}])(?P<prefix>[^{_CLAUSE_SEPARATOR}]*)"
    rf"(?:{_NEAR})"
)
_NEAREST = re.compile(r"(?P<recent>最近)\s*的?")
_NEAREST_FEATURE = re.compile(
    r"\s*(?:(?:[氣气]象|水文|雨量|水位|空[氣气]品[質质])?[測测]站"
    r"|[車车]站|公[園园]|[碼码][頭头])"
)
_DISTANCE_FROM = re.compile(r"^(?:距[離离]|[離离]|距)\s*")
# A long quotation is a run of spaces here, so the run is read once.
_EN_NEAR = re.compile(
    r"\b(?:near|nearby|around)\s++(\w[\w -]*?)"
    r"(?=\s+(?:in|for|with|about)\b|[,，。！？?!;；.]|$)",
    re.I,
)
_EN_NEAR_PLACE = re.compile(
    rf"\b(?:near|nearby|around)\s+({cues._ENGLISH_PLACE.pattern})",
    re.I,
)
_EN_NEAREST = re.compile(r"(?a:\bnearest\s+to)(?=\s)", re.I)
_RELATIVE_LOCATION = re.compile(
    rf"{cues._EN_NEARBY}|(?a:\b(?:near|around)\s+(?:here|there)\b"
    r"|\b(?:closest|nearest)\b[^,!?;]{0,80}\bto\s+"
    r"(?:me|us|here|there)\b)"
    r"|(?:這|这|那)(?:裡|裏|里|兒|儿)?(?:附近|周[邊边])"
    r"|同一[帶带]",
    re.I,
)
_EXCLUSION = re.compile(
    r"排除|不含|不要|除了|以外|不在|\b(?:except|exclude)\b"
)
_COORD_LEAD = re.compile(r"座[標标]|[經经][緯纬]|北[緯纬]|coordinates?", re.I)
_ADMIN_PREFIX = re.compile(r"[\u3400-\u9fff]{2,12}")
_ADMIN_SUFFIX = re.compile(r"[市縣县鄉乡鎮镇區区](?![域間间段])")
_PLACE_JOIN = re.compile(r"\s*(?:和|跟|與|与|及|或|、|\band\b|\bor\b)", re.I)
_SMALL_ISLAND = re.compile(
    r"(?<![和跟與与及或、])(?:屏東縣?)?小琉球(?![和跟與与及或、])"
)
_NAMED_PLACE = re.compile(cues._KNOWN_PLACE)
_EN_SEARCH_PREFIX = re.compile(
    r"^(?:please\s+)?(?:find|search for|look for|show me|give me)\s+", re.I
)
_EN_ADMIN_SUFFIX = re.compile(r"\s+(city|county)$", re.I)
_AREA_LIST_CONJUNCTION = (
    r"以及|[還还]有|或者是?|或是|[還还]是|"
    r"\b(?:and/or|and|or|plus|as well as)\b"
)
_AREA_LIST_JOIN = re.compile(
    rf"\s*(?:[,，、;；](?:\s*(?:{_AREA_LIST_CONJUNCTION}))?|"
    rf"{_AREA_LIST_CONJUNCTION}|[和跟與与及或/&])\s*",
    re.I,
)


def _lon_lat(match: re.Match[str]):
    a, b = (float(value) for value in match.groups())
    if abs(a) <= 90 < abs(b):
        return b, a
    return a, b


def _radius(text: str):
    if not (match := _RADIUS.search(text)):
        return None
    raw, unit = match.group("amount", "unit")
    raw = re.sub(r"\s+", "", raw).replace("−", "-")
    try:
        magnitude = raw.lstrip("+-")
        amount = (
            float(magnitude)
            if magnitude[0].isascii()
            else number(magnitude.replace("两", "兩"))
        )
    except ValueError:
        return 0
    sign = -1 if raw.startswith("-") else 1
    return (
        sign
        * (amount or 0)
        / (1000 if unit.lower() in {"公尺", "meter", "meters"} else 1)
    )


def _coordinates(text: str):
    match = _SEPARATE_AXES.search(text)
    if match:
        values = match.groups()
        lat, lon = (
            (float(values[0]), float(values[1]))
            if values[0]
            else (float(values[3]), float(values[2]))
        )
    elif pair := _COORDINATES.search(text):
        if not (
            _COORD_LEAD.search(text)
            or _RADIUS.search(text)
            or re.search(_NEAR, text)
            or _near_point(pair)
        ):
            return None
        lon, lat = _lon_lat(pair)
    else:
        return None
    return spatial.coordinate_area(lon, lat, _radius(text))


def two_points(text: str):
    """Whether a text names two points. The site can search near only one."""
    first = _COORDINATES.search(text)
    return bool(first and _COORDINATES.search(text, first.end()))


def _near_point(pair: re.Match[str]):
    """Whether "near" leads to one point. "24, 121" can be a list.

    "Not near" is no search around a point.
    """
    text = pair.string
    return (
        _NEAR_PREFIX.search(text[: pair.start()] + " ")
        and "." in pair[1]
        and "." in pair[2]
        and not two_points(text)
        and not NOT_NEAR.search(text)
    )


def _qualified_region(lead: str, tail: str):
    prefix = _PREFIX.sub("", lead)
    prefix = _YEAR.sub("", prefix)
    if not _QUALIFIER.fullmatch(prefix):
        return True
    last_close = max(tail.rfind(")"), tail.rfind("）"))
    for qualifier in _AREA_PARENS.findall(tail, 0, last_close + 1):
        qualifier = qualifier.strip()
        if qualifier.upper() in _FILE_FORMATS:
            continue
        if not _QUALIFIER.fullmatch(_YEAR.sub("", qualifier)):
            return True
    return False


def _english_region(text: str):
    match = english_regions.TAIWAN_REGION.search(text)
    if not match:
        return "" if english_regions.foreign_direction(text) else None
    lead = _CLAUSE_BREAK.split(text[: match.end()])[-1]
    tail = _CLAUSE_BREAK.split(text[match.end() :], maxsplit=1)[0]
    if cues.stated_foreign_places(lead + tail) or _qualified_region("", tail):
        return ""
    return match.lastgroup


def _broad_region(text: str):
    if (key := _english_region(text)) is not None:
        return key
    if not (match := _DIRECTIONS.search(text)):
        return None
    if _DIRECTIONS.search(text, match.end()):
        return ""
    lead = _CLAUSE_BREAK.split(text[: match.start()])[-1]
    tail = _CLAUSE_BREAK.split(text[match.end() :], maxsplit=1)[0]
    name = match[0].removesuffix("地區").removesuffix("地区")
    region = english_regions.stated_region_name(name)
    if re.search(r"[臺台][灣湾]", match[0]):
        return "" if _foreign_qualifies_place(tail) else region
    prefix = lead if len(name) == 2 and name.endswith("部") else ""
    if cues.stated_foreign_places(lead + match[0] + tail) or (
        _qualified_region(prefix, tail)
    ):
        return ""
    return region


@lru_cache(maxsize=1)
def _town_aliases():
    names: dict[str, set[str]] = {}
    for code, (name, _) in spatial.areas().items():
        if len(code) == 8 and len(name) > 2:
            names.setdefault(name[:-1], set()).add(code)
    return names


@lru_cache(maxsize=1)
def _turn_place_names():
    towns = {
        name for code, (name, _) in spatial.areas().items() if len(code) == 8
    }
    towns |= {name.replace("臺", "台") for name in towns}
    stems = _town_aliases().keys()
    aliases = stems | {name.replace("臺", "台") for name in stems}
    return re.compile(
        rf"(?P<town>(?:{cues._KNOWN_PLACE})?{one_of(towns)})(?!域|間|间|段)|"
        rf"(?P<region>{english_regions.TAIWAN_REGION.pattern}|"
        rf"{cues.CHINESE_REGIONS})|"
        rf"(?P<english>{cues._ENGLISH_PLACE.pattern})|{cues._KNOWN_PLACE}|"
        rf"{one_of(shared_place_names())}(?=的|{_NEAR})|"
        rf"{one_of(aliases)}(?=$|[\s、的]|附近|一[帶带]|周[邊边]|"
        rf"{place_names.HISTORICAL_SUFFIX})",
        re.I,
    )


@_memoize_for_turn
def _place_words(text: str):
    names = _turn_place_names()
    text = place_names.mask_across_words(without_quoted_titles(text))
    text = place_names.mask_historical_places(text, names)
    masked = list(text)
    for match in names.finditer(text):
        end = _name_end(text, match)
        if end:
            masked[match.start() : end] = " " * (end - match.start())
    return "".join(masked)


# Without an administrative suffix, a spelling can begin a person's name
# or an institution. Keep a bare name, a locative or a measured subject.
_NEAR_PREFIX = re.compile(r"\b(?:near|nearby|around)\s+$", re.I)
_LOCATIVE = re.compile(place_names.LOCATIVE + "$")
_TOPIC = re.compile(rf"\s+(?:{cues._COMPARISON_METRIC})", re.I)
_CONTINUATION = re.compile(r"\s+[a-z]", re.I)


def _name_end(text: str, match: re.Match[str]):
    start, end = match.span()
    if _NEAR_PREFIX.search(text, 0, start) and (
        place_names.feature_suffix(text, match.span())
        or place_names.generic_institution(text, end)
    ):
        return None
    if not romanizations.codes(match[0]):
        return end if place_names.is_proper_name(text, match.span()) else None
    if suffix := place_names.feature_suffix(text, match.span()):
        return suffix.end()
    if institution := place_names._GENERIC_INSTITUTION.match(text, end):
        return institution.end()
    if place_names.is_proper_name(text, match.span()):
        return end
    if place_names._ADMINISTRATIVE_NAME.search(match[0]):
        return None
    if not _CONTINUATION.match(text, end):
        return None
    if _AREA_LIST_JOIN.match(text, end) or _TOPIC.match(text, end):
        return None
    if _LOCATIVE.search(text, 0, start):
        return None
    return end


def stated_places(query: str, words: str | None = None):
    """Read place names throughout the turn, with their possible area keys."""
    names = _turn_place_names()
    found = place_names.historical_mentions(
        without_quoted_titles(query), names
    )
    text = words if words is not None else _place_words(query)
    for part in re.finditer(rf"[^{_CLAUSE_SEPARATOR}]+", text):
        for operand in _area_list_parts(part[0]):
            if not place_names.foreign_areas(operand):
                found.update(_place_mentions(operand, text[part.end() :]))
            found.update(place_names.unknown_areas(operand, names))
    return found


def _place_mentions(clause: str, following: str):
    for match, options in _place_tokens(clause):
        if _measured_from_feature(clause, match):
            continue
        if not _foreign_qualifies_place(clause[match.end() :] + following):
            yield match[0], options


def _measured_from_feature(text: str, place: re.Match[str]):
    # A distance from a station does not restrict the city it is named for.
    feature = place_names._FEATURE_SUFFIX.match(text, place.end())
    if not feature or not place_names.names_feature(text, place.span()):
        return False
    spatial = cues._SPATIAL_WORDING.match(text[feature.end() :].lstrip())
    return bool(spatial and spatial["spatial"] and _radius(spatial[0]))


def with_township(text: str):
    """Write 小琉球 as 琉球鄉, its township, unless the text has other places.

    Every character keeps its position. In 馬祖和小琉球, 馬祖 has no area, and
    the search would prefer one of the two islands.
    """
    if _turn_place_names().search(_SMALL_ISLAND.sub("", text)):
        return text
    return text.replace("小琉球", "琉球鄉")


def _place_tokens(text: str):
    for match in _turn_place_names().finditer(text):
        word = match[0]
        if match["region"]:
            key = english_regions.stated_region_key(word)
            yield match, (key,) if key else ()
        elif codes := _english_admin(word):
            yield match, tuple(f"county:{code}" for code in codes)


@lru_cache(maxsize=1)
def _short_towns():
    return re.compile(
        "|".join(sorted(_town_aliases(), key=lambda s: (-len(s), s)))
    )


def _town_context(text: str, start: int, end: int):
    """A bare stem can be an ordinary word. Look for a location or feature."""
    return bool(
        place_names._FEATURE_SUFFIX.match(text, end)
        or re.match(_NEAR, text[end:])
        or (start and text[start - 1] in "在於從到")
        or (not start and end == len(text))
    )


_REGION_OR_COUNTY = re.compile(
    rf"(?P<region>{english_regions.TAIWAN_REGION.pattern}|"
    rf"{cues.CHINESE_REGIONS})|{cues._ENGLISH_PLACE.pattern}|"
    rf"{cues._KNOWN_PLACE}",
    re.I,
)


def _regions_abroad(text: str, ends: Iterable[int]):
    """Yield the end of each region with a foreign name in its clause."""
    start = read = regions = 0
    foreign = False
    for end in ends:
        *ended, clause = _CLAUSE_BREAK.split(text[read:end])
        if ended:
            start, regions = end - len(clause), 0
        # The words after a foreign name can make it a part of another name.
        # A long list of regions needs only the words after the last one.
        if regions < _REREAD_REGIONS:
            foreign, clause = False, text[start:end]
        foreign = foreign or bool(place_names.foreign_areas(clause))
        regions += 1
        read = end
        if foreign:
            yield end


def administrative_spans(text: str, *, record: bool):
    """Read known areas without treating a quoted name as a search filter."""
    # Full town names already come from the gazetteer trie. Avoid running
    # the turn's large pattern for every character of a publisher's notes.
    found = [*_REGION_OR_COUNTY.finditer(text)]
    abroad = {*_regions_abroad(text, (m.end() for m in found if m["region"]))}
    for match in found:
        word = match[0]
        if match["region"]:
            name = english_regions.stated_region_name(word)
            if name in spatial.regions() and match.end() not in abroad:
                yield *match.span(), "region", (name,)
        elif codes := _english_admin(word):
            kind = "county" if len(codes[0]) == 5 else "town"
            yield *match.span(), kind, codes
    for match in _short_towns().finditer(text):
        start, end = match.span()
        codes = _town_aliases()[match[0]]
        if record or _town_context(text, start, end):
            yield start, end, "town", tuple(codes)


def _place_prefix(text: str):
    part = _PREFIX.sub("", text.strip())
    # Time preceding a place clause does not form part of its name.
    if year := _YEAR.match(part):
        part = part[year.end() :]
    return part.strip(" \"'「」『』")


def _nearest(text: str):
    """Yield each spatial cue and its replacement, in the original offsets."""
    masked = without_quoted_titles(text)
    for cue in _NEAREST.finditer(masked):
        lead = _CLAUSE_BREAK.split(masked[: cue.start()])[-1]
        name = _place_prefix(lead)
        distance_from = _DISTANCE_FROM.match(name)
        if not distance_from and not _NEAREST_FEATURE.match(masked, cue.end()):
            continue
        if _coordinates(masked[: cue.start()] + "附近" + masked[cue.end() :]):
            yield cue, cue.start(), "附近"
            continue
        anchor = _DISTANCE_FROM.sub("", name)
        if lookup_query_place(with_traditional_names(anchor)):
            start = cue.start() - len(lead) + lead.rfind(name)
            yield cue, start, anchor + "附近"
    for cue in _EN_NEAREST.finditer(masked):
        nearby = "near" + masked[cue.end() :]
        if (word := _near_place(nearby)) and _english_admin(word):
            yield cue, cue.start(), "near"


def _nearest_as_nearby(text: str):
    """Use the same area for a grounded nearest request as for nearby."""
    for cue, start, replacement in _nearest(text):
        changed = text[:start] + replacement + text[cue.end() :]
        return changed, cue.end()
    return text, len(text)


def _foreign_qualifies_place(tail: str):
    tail = re.sub(r"^(?:in\s+)?the\s+", "", tail.lstrip(" ,，"), flags=re.I)
    if qualifier := _AREA_PARENS.match(tail):
        return bool(cues.stated_foreign_places(qualifier[1]))
    return place_names.foreign_starts_at(tail)


def _near_place(text: str):
    if match := _NEAR_BEFORE.search(text):
        return _place_prefix(match["prefix"])
    phrase = _EN_NEAR.search(text)
    named = _EN_NEAR_PLACE.search(text)
    if not named or (phrase and phrase.start() < named.start()):
        return phrase[1] if phrase else None
    tail = text[named.end() :]
    inside = re.match(
        r"\s+in\s+(.+?)(?=\s+(?:for|with|about)\b|[,，。！？?!;；.]|$)",
        tail,
        re.I,
    )
    if _foreign_qualifies_place(inside[1] if inside else tail) or (
        # In "near Taipei in 2021" the year is a separate condition, but
        # "near Taipei in the mountains" names another place.
        inside
        and inside[1].upper() not in _FILE_FORMATS
        and not _english_admin(inside[1])
        and not any(m[0] == inside[1] for m, _ in stated_years(inside[1]))
    ):
        return text[named.start(1) :]
    return phrase[1] if phrase and phrase.end() > named.end() else named[1]


class Anchor(NamedTuple):
    """The place that a question names, as in 新竹市青石湖附近.

    The feature (青石湖) stays a search word, and the codes give the area.
    They are the codes of the parent (新竹市) if no table has the feature.
    An area such as 板橋區 has no feature.
    """

    name: str
    codes: tuple[str, ...]
    feature: str = ""
    parent: str = ""


def _qualified(text: str):
    """A county beside a name narrows its candidates, even without 'near'."""
    hits = tuple(place_spans(text))
    for match, keys in _place_tokens(text):
        if len(keys) > 1:
            yield from _longer_villages(text, match, hits)
        county = keys[0].removeprefix("county:") if len(keys) == 1 else ""
        if len(county) != 5:
            continue
        if match["english"] and (child := _english_child(text, match.start())):
            known = _codes(text, child)
            yield child, _in_county(match[0], county, child, known)
        for hit in hits:
            if item := _beside(match, county, hit):
                yield item


def _codes(text: str, name: str):
    """Give the towns of a feature only if the table has the whole name.

    "Not near" is no search around the feature.
    """
    found, codes = _table_name(name)
    return () if found != name or NOT_NEAR.search(text) else codes


def _longer_villages(text: str, county: re.Match[str], hits: Iterable[_Hit]):
    """新竹圍仔 is a village in Chiayi City, not a part of 新竹.

    With a second 新竹 in the text, the site still asks which one is meant.
    """
    if text.count(county[0]) > 1:
        return
    for start, end, kind, codes in hits:
        longer = start == county.start() and end > county.end()
        if longer and kind == "settlement":
            name = text[start:end]
            yield name, Anchor(name, tuple(sorted(codes)), name)


def _beside(parent: re.Match[str], county: str, hit: _Hit):
    start, end, kind, codes = hit
    if kind == "county":
        return None
    text = parent.string
    child = text[start:end]
    if start >= parent.end() and text[parent.end() : start].strip() in "的":
        word = text[parent.start() : end]
    elif end <= parent.start() and _IN.fullmatch(text, end, parent.start()):
        word = child
    else:
        return None
    if kind == "town":
        towns = tuple(sorted(c for c in codes if c.startswith(county)))
        return (word, Anchor(child, towns, "", parent[0])) if towns else None
    known = () if kind == "linear" else codes
    return word, _in_county(parent[0], county, child, known)


def _in_county(parent: str, county: str, feature: str, codes: tuple[str, ...]):
    """Place a feature in its towns of the county, or in the whole county."""
    if towns := tuple(sorted(c for c in codes if c.startswith(county))):
        return Anchor(feature, towns, feature, parent)
    return Anchor(parent, (county,), feature, parent)


def _english_child(text: str, end: int):
    """Return the unknown name in "Zhongshan Park in Hsinchu City"."""
    start = len(text[:end].rstrip().removesuffix("in").rstrip())
    if _IN.fullmatch(text, start, end):
        for match in place_names.EXPLICIT_LOCATION.finditer(text[:start]):
            name = match["name"]
            if match.end() == start and name:
                known = _turn_place_names().fullmatch(name)
                return "" if known else name
    return ""


def _city_feature(word: str):
    """Read the city in 臺中車站, or the city before the name of a lake."""
    match = _turn_place_names().search(word)
    codes = _english_admin(match[0]) if match else ()
    if not match or not codes or len(codes[0]) != 5:
        return None
    rest = word[match.end() :].removeprefix("的")
    if _PLACE_JOIN.match(rest) or _turn_place_names().search(rest):
        return None
    if place_names.feature_suffix(word, match.span()) or (
        place_names.generic_institution(word, match.end())
    ):
        return Anchor(match[0], codes, word[match.start() :])
    if _FEATURE_NAME.fullmatch(rest):
        return Anchor(match[0], codes, rest, match[0])
    if re.fullmatch(r"(?: [A-Z][a-z]+)+", rest):
        return Anchor(match[0], codes, word[match.start() :])
    return None


def _nearby(word: str, *, short_town: bool):
    """Look up the name before 附近 or after near."""
    if anchor := _city_feature(word) or _known_feature(word):
        return anchor
    codes = _english_admin(word)
    if not codes and short_town and word in _town_aliases():
        codes = tuple(sorted(_town_aliases()[word]))
    if codes:
        return Anchor(word, codes)
    # The tables have no area for Orchid Island.
    if cues._ENGLISH_PLACE.fullmatch(word):
        return Anchor(word, (), word)
    return None


def _known_feature(word: str):
    """Find the name at the end of the words, as in 只看日月潭附近."""
    name, found = _table_name(word)
    if not name or word.isascii():
        return Anchor(name, found, name) if name else None
    # The words before the name can say which one: 新北市板橋區大漢溪.
    area, codes, rest = _named_before(word.removesuffix(name))
    if not codes:
        return Anchor(name, found, name)
    inside = tuple(code for code in found if code.startswith(codes))
    if inside and not rest:
        return Anchor(name, inside, name)
    if found and area in _town_aliases():
        # 大安森林公園 is not the 森林公園 of the table.
        rest = area + rest
    return Anchor(area, codes, rest + name, area)


def _table_name(word: str) -> tuple[str, tuple[str, ...]]:
    names = features.feature_names(word, to_chinese=word.isascii())
    name = next((name for name in names if word.endswith(name)), "")
    local = names[name] if name and word.isascii() else name or word
    for start, end, kind, codes in place_spans(local):
        if end == len(local) and kind not in {"county", "town"}:
            # A registered point cannot locate a whole river.
            found = () if kind == "linear" else tuple(sorted(codes))
            return name if word.isascii() else local[start:], found
    return name, ()


def _named_before(words: str) -> tuple[str, tuple[str, ...], str]:
    """Split 水質在臺北市大安區大安 into the last area, its codes and the
    words that follow it."""
    spans = [
        (start, end)
        for start, end, kind, _ in place_spans(words)
        if kind in {"county", "town"}
    ]
    if spans:
        start, end = spans[-1]
        if len(spans) > 1 and spans[-2][1] == start:
            start = spans[-2][0]
        area, rest = words[start:end], words[end:].removeprefix("的")
        return area, _query_area_codes(area), rest
    for size in (3, 2):
        if codes := _town_aliases().get(words[-size:]):
            return words[-size:], tuple(sorted(codes)), ""
    area = words.removesuffix("的")
    return area, _query_area_codes(area), ""


def _query_area_codes(name: str) -> tuple[str, ...]:
    codes = lookup_query_place(name)
    if not codes and _NAMED_PLACE.fullmatch(name):
        # The short form of an island can name the township on it.
        return tuple(
            code
            for code, (town, _) in spatial.areas().items()
            if len(code) == 8 and town[:-1] == name
        )
    if len(codes) <= 1:
        return codes
    # A full official name identifies the administrative area even when a
    # locality in the same county shares its short name.
    normalized = "".join(name.replace("台", "臺").split())
    return (
        tuple(code for code in codes if spatial.area_name(code) == normalized)
        or codes
    )


def _administrative_prefix(text: str) -> tuple[tuple[str, ...], str]:
    name = _EN_SEARCH_PREFIX.sub("", _place_prefix(text))
    match = _turn_place_names().match(name)
    if match and match["english"]:
        return _english_admin(match[0]), name[match.end() :]
    if match := _ADMIN_PREFIX.match(name):
        ends = [suffix.end() for suffix in _ADMIN_SUFFIX.finditer(match[0])]
        for end in reversed(ends):
            if codes := _query_area_codes(name[:end]):
                return codes, name[end:]
    if match := _NAMED_PLACE.match(name):
        tail = name[match.end() :]
        if not tail or tail.startswith(("的", " ")) or _PLACE_JOIN.match(tail):
            return _query_area_codes(match[0]), tail
    return (), ""


def _english_admin(word: str) -> tuple[str, ...]:
    if alternate := romanizations.codes(word):
        return alternate
    codes = _query_area_codes(word)
    if not codes and (suffix := _EN_ADMIN_SUFFIX.search(word)):
        ending = "縣" if suffix[1].lower() == "county" else "市"
        codes = tuple(
            code
            for code in lookup_query_place(word[: suffix.start()])
            if spatial.area_name(code).endswith(ending)
        )
    return codes


def _place_codes(text: str):
    resolved = set()
    for clause in _CLAUSE_BREAK.split(text):
        while clause:
            codes, tail = _administrative_prefix(clause)
            qualifier = (
                tail
                if codes
                else _EN_SEARCH_PREFIX.sub("", _place_prefix(clause))
            )
            if _foreign_qualifies_place(qualifier):
                return set()
            resolved.update(codes)
            join = _PLACE_JOIN.match(tail)
            clause = tail[join.end() :] if join else ""
    return resolved


def _preferred_area(text: str):
    codes = _place_codes(text)
    if len(codes) == 1:
        return "prefer:" + codes.pop()
    return None


@lru_cache(maxsize=1)
def _names_with_joiners():
    names = {
        name
        for name, _ in spatial.areas().values()
        if _AREA_LIST_JOIN.search(name)
    }
    return re.compile("|".join(map(re.escape, sorted(names))))


def _area_list_parts(text: str):
    # 和 in 中和區 and 永和區 is part of the name.
    masked = _names_with_joiners().sub(lambda match: "_" * len(match[0]), text)
    start = 0
    for join in _AREA_LIST_JOIN.finditer(masked):
        yield text[start : join.start()]
        start = join.end()
    yield text[start:]


def restricts_place(query: str, names: Iterable[str]):
    return place_names.restricts_place(_place_words(query), names)


def _relative_area(text: str):
    if _radius(text) is not None or cues.stated_foreign_places(text):
        return None
    codes = _place_codes(text)
    for place in cues._ENGLISH_PLACE.finditer(text):
        codes.update(_english_admin(place[0]))
    codes -= {code[:5] for code in codes if len(code) == 8}
    return "near:" + codes.pop() if len(codes) == 1 else None


def resolve_area(text: str):
    """Return (area key, omission label, choices) for one message."""
    text = with_traditional_names(text)
    return read_area(_place_words(text))[0]


def read_area(words: str):
    """Read the area, nearest cues and names that also belong to the topic."""
    words = mask_spans(
        words, [edit.span() for edit in _exclusion_clauses(words)]
    )
    clauses = re.split(r"([,，。！？?!;；])", words)
    words = "".join(
        " " * len(part) if _EXCLUSION.search(part) else part
        for part in clauses
    )
    nearest = tuple(_nearest(words))
    if nearest:
        cue, start, replacement = nearest[0]
        words = words[:start] + replacement + words[cue.end() :]
    spans = [cue.span("recent") for cue, _, _ in nearest if cue.re is _NEAREST]
    word = _near_place(words)
    anchors = dict(_qualified(words))
    anchor = anchors.get(word or "")
    if word and not anchor:
        anchor = _nearby(word, short_town="附近" in words)
        if anchor and _radius(words) is None:
            anchors[word] = anchor
    area, omitted, choices = _resolve_literal_area(words, word, anchor)
    relative = word == "" or _RELATIVE_LOCATION.search(words)
    if relative and not choices and (not area or is_area_preference(area)):
        area = _relative_area(words)
        omitted = None if area else "附近或距離篩選"
    return (area, omitted, choices), spans, anchors, word


def _resolve_literal_area(text: str, word: str | None, anchor: Anchor | None):
    if key := _coordinates(text):
        return key, None, ()
    if _COORD_LEAD.search(text):
        return None, "附近或距離篩選", ()
    region = _broad_region(text)
    broad = f"region:{region}" if region in spatial.regions() else None
    if word is not None and (near := _nearby_area(text, anchor, broad)):
        return near
    if broad:
        return broad, None, ()
    if region is not None:
        label = english_regions.unsupported_name(text, region)
        return None, label or DIRECTION_CONDITION, ()
    return _preferred_area(text), None, ()


def _nearby_area(text: str, anchor: Anchor | None, broad: str | None):
    choices = anchor.codes if anchor and _radius(text) is None else ()
    if len(choices) == 1:
        kind = nearby_kind(text)
        if anchor and anchor.feature and anchor.name != anchor.feature:
            kind = "prefer"
        return kind + ":" + choices[0], None, ()
    return None if broad and not choices else (None, "附近或距離篩選", choices)


def nearby_kind(text: str):
    generic = re.search(_ADJACENT, text)
    if generic and place_names.generic_institution(text, generic.end()):
        return "prefer"
    return "near"


def supported_anchor(key: str | None):
    """Validate a previously resolved administrative or coordinate anchor."""
    if not key:
        return None
    kind, _, value = key.partition(":")
    if kind == "radius":
        try:
            return (
                key
                if spatial.coordinate_area(*map(float, value.split(",")))
                == key
                else None
            )
        except (TypeError, ValueError):
            return None
    if kind == "region" and value in spatial.regions():
        return key
    if kind in {"near", "county", "prefer"} and value in spatial.areas():
        return key
    return None
