"""Extract spatial intent from the user's words and resolve pinned areas."""

import os
import re
from dataclasses import dataclass
from functools import lru_cache

from search.catalog import spatial
from search.catalog.formats import EXTENSION_FORMATS
from search.catalog.query import MAX_QUERY_CHARS
from search.catalog.regions import current_place_code, lookup_query_place
from search.planning.conditions import FORMATS, is_area_preference

from ..shared.stages import ConditionOutcome
from . import cues, english_regions
from . import notices as condition_notices
from .calendar_eras import number
from .check import ConditionResult
from .condition_edits import ConditionEditRequest
from .decisions import MAX_SHOWN_TITLE_CHARS, PlaceAnchor, ShownPlace
from .file_grounding import _file_exclusion_evidence, _mask_file_edits
from .notice_codes import coded


@dataclass(frozen=True)
class PlaceNotice:
    text: str


DIRECTION_CONDITION = condition_notices.DIRECTION_CONDITION
_DIRECTION_OMISSIONS = {DIRECTION_CONDITION, english_regions.WEST_REGION}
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
    rf"(?:[([]\s*+)?{_PAIR}\s*+[,、]\s*+{_PAIR}(?![\d.])",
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
    r"改成|改為|只要|僅限|限於|位於|來自|關於|在|從|的|\s)+"
)
_CLAUSE_SEPARATOR = r",，。！？?!;；:"
_CLAUSE_BREAK = re.compile(rf"[{_CLAUSE_SEPARATOR}]")
_YEAR = re.compile(r"(?:民國\s*)?\d{2,4}\s*年\s*的?\s*")
_FILE_FORMATS = frozenset((*FORMATS, *EXTENSION_FORMATS.values()))
_AREA_PARENS = re.compile(r"[（(]([^）)]+)[）)]")
_QUALIFIER = re.compile(r"^(?:[臺台][灣湾](?:地[區区])?\s*的?\s*)?$")
_NEAR_BEFORE = re.compile(
    rf"(?<![^{_CLAUSE_SEPARATOR}])(?P<prefix>[^{_CLAUSE_SEPARATOR}]*)"
    rf"(?:{_NEAR})"
)
_ADJACENT_BEFORE = re.compile(
    rf"(?P<prefix>[^{_CLAUSE_SEPARATOR}]*?)(?P<near>{_ADJACENT})"
    rf"|[^{_CLAUSE_SEPARATOR}]++"
)
_NEAREST = re.compile(r"最近\s*的?")
_NEAREST_FEATURE = re.compile(
    r"\s*(?:(?:[氣气]象|水文|雨量|水位|空[氣气]品[質质])?[測测]站"
    r"|[車车]站|公[園园]|[碼码][頭头])"
)
_DISTANCE_FROM = re.compile(r"^(?:距[離离]|[離离]|距)\s*")
_EN_NEAR = re.compile(
    r"\b(?:near|nearby|around)\s+([\w -]+?)(?=\s+(?:for|with|about)\b|$)",
    re.I,
)
_EN_NEAR_PLACE = re.compile(
    rf"\b(?:near|nearby|around)\s+({cues._ENGLISH_PLACE.pattern})",
    re.I,
)
_EN_DISTANCE_ANCHOR = re.compile(
    rf"\b(?:near|nearby|around)\s+{cues._ENGLISH_PLACE.pattern}"
    rf"|{cues._ENGLISH_PLACE.pattern}\s+nearby\b",
    re.I,
)
_NAMED_FEATURE = re.compile(
    r"[\u3400-\u9fff]{1,7}(?:市|縣|县|鎮|镇|鄉|乡|區|区|"
    r"山|河|溪|湖|島|岛|灣|湾|港|站|橋|桥)(?:[上下]游)?"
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
_TRADITIONAL_SUFFIX = str.maketrans("县乡镇区", "縣鄉鎮區")
_ADMIN_SUFFIX = re.compile(r"[市縣县鄉乡鎮镇區区](?![域間间段])")
_PLACE_JOIN = re.compile(r"\s*(?:和|跟|與|与|及|或|、|\band\b|\bor\b)", re.I)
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
_AREA_ITEM_END = re.compile(r"(?:[\s的]|[.!?。！？;；:：]|$)")
_UNKNOWN_AREA = re.compile(
    r"(?:[\u3400-\u9fff]{1,8}?[市縣县鄉乡鎮镇區区]"
    r"|(?i:(?:[a-z][a-z-]+\s+){1,3}(?:city|county|district)\b))"
)
_UNRESOLVED_NAME = re.compile(r"[A-Z][a-z-]+(?=[.!?。！？]*$)")
_NAME_AT_END = re.compile(r"[\u3400-\u9fff]{2,12}$")


def _lon_lat(match):
    a, b = (float(value) for value in match.groups())
    if abs(a) <= 90 < abs(b):
        return b, a
    return a, b


def _radius(text):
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


def invalid_coordinate_radius(text):
    text = cues._TITLE_OR_QUOTE.sub(" ", text)
    radius = _radius(text)
    return (
        radius is not None
        and not spatial.valid_radius(radius)
        and bool(_SEPARATE_AXES.search(text) or _COORDINATES.search(text))
    )


def _coordinates(text):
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
        ):
            return None
        lon, lat = _lon_lat(pair)
    else:
        return None
    return spatial.coordinate_area(lon, lat, _radius(text))


def _qualified_region(lead, tail):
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


def _english_region(text):
    match = english_regions.TAIWAN_REGION.search(text)
    if not match:
        return "" if english_regions.foreign_direction(text) else None
    lead = _CLAUSE_BREAK.split(text[: match.end()])[-1]
    tail = _CLAUSE_BREAK.split(text[match.end() :], maxsplit=1)[0]
    if cues._FOREIGN_QUALIFIER.search(lead + tail) or _qualified_region(
        "", tail
    ):
        return ""
    return match.lastgroup


def _broad_region(text):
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
    if cues._FOREIGN_QUALIFIER.search(lead + match[0] + tail) or (
        _qualified_region(prefix, tail)
    ):
        return ""
    return region


@lru_cache(maxsize=1)
def _turn_place_names():
    towns = {
        name for code, (name, _) in spatial.areas().items() if len(code) == 8
    }
    towns |= {
        name.replace("臺", "台").translate(
            str.maketrans("縣鄉鎮區", "县乡镇区")
        )
        for name in towns
    }
    names = "|".join(map(re.escape, sorted(towns, key=lambda n: (-len(n), n))))
    aliases = "|".join(sorted({name[:-1] for name in towns if len(name) > 2}))
    return re.compile(
        rf"(?P<town>(?:{cues._KNOWN_PLACE})?(?:{names}))(?!域|間|间|段)|"
        rf"(?P<region>{english_regions.TAIWAN_REGION.pattern}|"
        rf"{cues.CHINESE_REGIONS})|"
        rf"{cues._ENGLISH_PLACE.pattern}|{cues._KNOWN_PLACE}|"
        rf"(?:{aliases})(?=$|[\s、的]|附近|一[帶带]|周[邊边])",
        re.I,
    )


def _unexcluded_place_text(query):
    text = cues._without_quoted_text(query)
    name = _turn_place_names()
    spans = [
        match.span("x")
        for pattern, _ in cues._PLACE_EXCLUSIONS
        for match in pattern.finditer(text)
        if match["x"]
        and (name.search(match["x"]) or _UNKNOWN_AREA.search(match["x"]))
    ]
    return _mask_file_edits(text, ((span, True) for span in spans))


def stated_places(query):
    """Read place names throughout the turn, with their possible area keys."""
    found = {}
    text = _unexcluded_place_text(query)
    for part in re.finditer(rf"[^{_CLAUSE_SEPARATOR}]+", text):
        if cues._FOREIGN_QUALIFIER.search(part[0]):
            continue
        found.update(_place_mentions(part[0], text[part.start() :]))
    return found


def _place_mentions(clause, rest):
    names = _turn_place_names()
    for match in names.finditer(clause):
        options = _list_name(match[0])
        if (options or match["region"]) and not _foreign_qualifies_place(
            rest[match.end() :]
        ):
            yield match[0], options
    for match in _EXPLICIT_UNKNOWN_PLACE.finditer(clause):
        name = match["place"] or match["english"]
        if not names.search(name) and not _foreign_qualifies_place(
            rest[match.end() :]
        ):
            yield name, ()


_EXPLICIT_UNKNOWN_PLACE = re.compile(
    r"(?:地點(?:是|在|為)?|位於|位于|限於|限于|範圍在|范围在)"
    r"\s*(?P<place>[\u3400-\u9fff]{1,8}?[市縣县鄉乡鎮镇區区](?!域|間|间|段))"
    r"|(?:(?i:\bin|\bwithin|\bnear|\brestrict (?:it )?to)\s+)"
    r"(?P<english>[A-Z][a-z-]+(?:\s+[A-Z][a-z-]+){0,2}\s+"
    r"(?:City|County|District|Township))"
)


def _place_prefix(text):
    part = _PREFIX.sub("", text.strip())
    # Time preceding a place clause does not form part of its name.
    part = re.sub(r"^(?:民國\s*)?\d{2,4}\s*年\s*的?\s*", "", part)
    return part.strip(" \"'「」『』")


def _nearest_as_nearby(text):
    """Use the same area for a grounded nearest request as for nearby."""
    masked = cues._TITLE_OR_QUOTE.sub(lambda m: " " * len(m[0]), text)
    for cue in _NEAREST.finditer(masked):
        lead = _CLAUSE_BREAK.split(masked[: cue.start()])[-1]
        name = _place_prefix(lead)
        distance_from = _DISTANCE_FROM.match(name)
        if not distance_from and not _NEAREST_FEATURE.match(masked, cue.end()):
            continue
        tail = "附近" + text[cue.end() :]
        if _coordinates(masked[: cue.start()] + "附近" + masked[cue.end() :]):
            return text[: cue.start()] + tail
        anchor = _DISTANCE_FROM.sub("", name)
        if lookup_query_place(anchor):
            start = cue.start() - len(lead) + lead.rfind(name)
            return text[:start] + anchor + tail
    for cue in _EN_NEAREST.finditer(masked):
        nearby = "near" + masked[cue.end() :]
        match = _EN_NEAR.match(nearby) or _EN_NEAR_PLACE.match(nearby)
        if match and _english_admin(match[1]):
            return text[: cue.start()] + "near" + text[cue.end() :]
    return text


def without_distance(text):
    return cues.without_distance(_nearest_as_nearby(text))


def distance_evidence(text):
    """Recognize an expressed distance operand or a named nearby anchor."""
    text = cues._TITLE_OR_QUOTE.sub(" ", _nearest_as_nearby(text))
    for match in cues._SPATIAL_WORDING.finditer(text):
        if re.search(r"\d", match[0]) or _RADIUS.search(match[0]):
            return True
    for match in _ADJACENT_BEFORE.finditer(text):
        if match["near"] is None:
            continue
        anchor = _place_prefix(match["prefix"])
        if _named_anchor(anchor) or (
            match["near"] == "附近"
            and re.fullmatch(r"[\u3400-\u9fff]{2,8}", anchor)
            and _NAMED_PLACE.match(text, match.end())
        ):
            return True
    if _EN_DISTANCE_ANCHOR.search(text):
        return True
    match = _EN_NEAR.search(text.rstrip(" .!?"))
    return bool(match and _named_anchor(match[1]))


def _named_anchor(name):
    return bool(
        _english_admin(name)
        or _NAMED_PLACE.fullmatch(name)
        or cues._FOREIGN_QUALIFIER.fullmatch(name)
        or _NAMED_FEATURE.fullmatch(name)
    )


def _foreign_qualifies_place(tail):
    tail = tail.lstrip(" ,，")
    if qualifier := _AREA_PARENS.match(tail):
        return bool(cues._FOREIGN_QUALIFIER.search(qualifier[1]))
    return bool(cues._FOREIGN_QUALIFIER.match(tail))


def _near_place(text):
    if match := _NEAR_BEFORE.search(text):
        return _place_prefix(match["prefix"])
    # Apply an English cue only when its full anchored location phrase agrees.
    if match := _EN_NEAR.search(text):
        return match[1]
    if match := _EN_NEAR_PLACE.search(text):
        if _foreign_qualifies_place(text[match.end() :]):
            return text[match.start(1) :]
        return match[1]
    return None


def _administrative_text(text):
    return _EN_SEARCH_PREFIX.sub("", _place_prefix(text))


def _query_area_codes(name: str) -> tuple[str, ...]:
    codes = lookup_query_place(name)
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
    name = _administrative_text(text)
    if match := cues._ENGLISH_PLACE.match(name):
        word = match[0]
        codes = _english_admin(word)
        return codes, name[match.end() :]
    if match := _ADMIN_PREFIX.match(name):
        ends = [suffix.end() for suffix in _ADMIN_SUFFIX.finditer(match[0])]
        for end in reversed(ends):
            if codes := _query_area_codes(
                name[:end].translate(_TRADITIONAL_SUFFIX)
            ):
                return codes, name[end:]
    if match := _NAMED_PLACE.match(name):
        tail = name[match.end() :]
        if not tail or tail.startswith(("的", " ")) or _PLACE_JOIN.match(tail):
            return _query_area_codes(match[0]), tail
    return (), ""


def _english_admin(word: str) -> tuple[str, ...]:
    codes = _query_area_codes(word)
    if not codes and (suffix := _EN_ADMIN_SUFFIX.search(word)):
        ending = "縣" if suffix[1].lower() == "county" else "市"
        codes = tuple(
            code
            for code in lookup_query_place(word[: suffix.start()])
            if spatial.area_name(code).endswith(ending)
        )
    return codes


def _place_codes(text):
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


def _preferred_area(text):
    codes = _place_codes(text)
    if len(codes) == 1:
        return "prefer:" + codes.pop()
    return None


def filter_operand(text):
    """Read a whole administrative place as a filter, without a subject."""
    text = text.rstrip(" .!?。")
    if key := english_regions.stated_region_key(text):
        return key
    codes, tail = _administrative_prefix(text)
    if len(codes) == 1 and not tail.strip():
        return f"county:{codes[0]}"
    return None


def ambiguous_area_operand(text):
    """Whether the whole operand is a shared administrative place name."""
    codes, tail = _administrative_prefix(text.rstrip(" .!?。"))
    return len(codes) > 1 and not tail.strip()


def _area_list_item(text, *, at_end):
    text = text.strip().strip("()（）").strip()
    if _EXCLUSION.search(text):
        return None
    if not at_end:
        return _area_list_head(text)
    candidates = [
        match[0]
        for match in cues._ENGLISH_PLACE.finditer(text)
        if match.end() == len(text)
    ]
    if match := _NAME_AT_END.search(text):
        part = match[0]
        candidates.extend(part[start:] for start in range(len(part) - 1))
    for name in candidates:
        if area := _list_name(name):
            return name, area
    return next(
        (
            (m[0], ())
            for m in _UNKNOWN_AREA.finditer(text)
            if m.end() == len(text)
        ),
        _bare_list_name(text),
    )


def _list_name(name):
    if key := english_regions.stated_region_key(name):
        return (key,)
    return tuple(
        f"county:{code}"
        for code in _english_admin(name.translate(_TRADITIONAL_SUFFIX))
    )


def _area_list_head(text):
    for pattern in (cues._ENGLISH_PLACE, _NAMED_PLACE, _UNKNOWN_AREA):
        if not (match := pattern.match(text)):
            continue
        end = match.end()
        if pattern is cues._ENGLISH_PLACE:
            explicit = _UNKNOWN_AREA.match(text)
            if explicit and explicit.end() > end:
                return explicit[0], _list_name(explicit[0])
        if pattern is not cues._ENGLISH_PLACE:
            # Prefer a qualified township over its leading county name.
            ends = (m.end() for m in _ADMIN_SUFFIX.finditer(text[:12]))
            for extended in sorted(ends, reverse=True):
                if extended > end and (area := _list_name(text[:extended])):
                    return text[:extended], area
        if pattern is not _NAMED_PLACE or _AREA_ITEM_END.match(text, end):
            return match[0], _list_name(match[0])
    return _bare_list_name(text)


def _bare_list_name(text):
    match = _UNRESOLVED_NAME.match(text)
    return (match[0], ()) if match else None


@lru_cache(maxsize=1)
def _names_with_joiners():
    names = {
        name
        for name, _ in spatial.areas().values()
        if _AREA_LIST_JOIN.search(name)
    }
    return re.compile("|".join(map(re.escape, sorted(names))))


def _area_list_parts(text):
    # 和 in 中和區 and 永和區 is part of the name.
    masked = _names_with_joiners().sub(lambda match: "_" * len(match[0]), text)
    start = 0
    for join in _AREA_LIST_JOIN.finditer(masked):
        yield text[start : join.start()]
        start = join.end()
    yield text[start:]


def _listed_areas(query):
    # A separator joins places only when both adjacent fragments name a place.
    # Examine both sides so a search subject can surround the list.
    text = cues._TITLE_OR_QUOTE.sub(" ", query)
    parts = tuple(_area_list_parts(text))
    runs, run = [], {}
    preceding = None
    for left, right in zip(parts, parts[1:]):
        first = _area_list_item(left, at_end=True)
        last = _area_list_item(right, at_end=False)
        if not first or first != preceding:
            runs.append(run)
            run = {}
        if first and last:
            run.update((first, last))
        preceding = last
    return {
        name: options
        for group in (*runs, run)
        if any(group.values())
        for name, options in group.items()
    }


def area_list_operand(query):
    """Recognize a list whose entire clause supplies area names."""
    names = _listed_areas(query)
    parts = tuple(_area_list_parts(query.rstrip(" .!?。！？")))
    return len(parts) > 1 and all(part.strip() in names for part in parts)


def _area_list_query(request):
    query = request.query
    parts = _CLAUSE_BREAK.split(query)
    for index in range(len(parts) - 1, -1, -1):
        if cues.topic_switch_target(parts[index].strip(), request.state.topic):
            return ", ".join(parts[index:])
    return query


def _exact_list_area(areas):
    if any(len(options) != 1 for options in areas.values()):
        return None
    keys = {options[0] for options in areas.values()}
    towns = set().union(*map(_area_codes, keys))
    for key in (*sorted(keys), *(f"region:{r}" for r in spatial.regions())):
        if _area_codes(key) == towns:
            return key
    return None


def listed_place(request, state, supported):
    """Apply an entire area list, or preserve each name for relevance."""
    if isinstance(request, ConditionEditRequest) or request.map_area:
        return None
    query = _area_list_query(request)
    if not (areas := _listed_areas(query)):
        return None
    found = cues.read(query)
    if found.value_question or found.places:
        return None
    if supported and (key := _exact_list_area(areas)):
        return state.with_place(key), None
    names = tuple(areas)
    topic = state.topic.casefold()
    missing = " ".join(name for name in names if name.casefold() not in topic)
    omission = ConditionResult(
        "place",
        ConditionOutcome.DROPPED_WITH_NOTICE,
        (f"地區（{'、'.join(names)}）",),
    )
    return with_keyword(state, missing).with_place(None), omission


def ambiguous_keyword(
    query: str, choices: tuple[str, ...] = ()
) -> tuple[str, PlaceNotice]:
    prefixed, tail = _administrative_prefix(query)
    codes = tuple(dict.fromkeys(choices or prefixed))
    if len(codes) < 2:
        return "", PlaceNotice(condition_notices.omitted_notice(["附近地區"]))
    labels = [spatial.area_name(code) for code in codes]
    if shared := condition_notices.shared_town_notice(codes, labels):
        name, notice = shared
        return name, PlaceNotice(notice)
    if set(codes).issubset(prefixed):
        name = _administrative_text(query).removesuffix(tail).strip()
        options = "、".join(dict.fromkeys(labels))
    else:
        name = os.path.commonprefix(labels)
        options = "或".join(dict.fromkeys(labels))
    return name, PlaceNotice(
        coded(
            "ambiguous_place",
            f"{name or '地區'}可指{options}，可在地區選單指定。",
            value=name,
            options=list(dict.fromkeys(labels)),
            count=len(set(labels)),
        )
    )


def with_keyword(state, keyword):
    if not keyword or keyword in state.topic:
        return state
    return state.model_copy(
        update={
            "topic": f"{keyword} {state.topic}"[:MAX_QUERY_CHARS].rstrip(),
            "browse": False,
        }
    ).with_place(None)


def relative_location(text):
    text = cues._TITLE_OR_QUOTE.sub(" ", text)
    if _RELATIVE_LOCATION.search(text):
        return True
    match = _NEAR_BEFORE.search(text)
    return bool(match and not _place_prefix(match["prefix"]))


def _anchor_codes(text, *, from_topic=False):
    text = (
        cues.without_independent_place_exclusion(
            text, cues.excluded_places(text)
        )
        or text
    )
    text = cues._TITLE_OR_QUOTE.sub(" ", text)
    if cues._FOREIGN_QUALIFIER.search(text):
        return set()
    codes = _place_codes(text)
    # A county inside a saved topic may only qualify an unresolved locality.
    if not from_topic:
        for place in cues._ENGLISH_PLACE.finditer(text):
            codes.update(_english_admin(place[0]))
    return codes - {code[:5] for code in codes if len(code) == 8}


def _relative_area(text, anchor, topic):
    if _radius(text) is not None or cues._FOREIGN_QUALIFIER.search(text):
        return None
    codes = _anchor_codes(text)
    if not codes:
        kind, _, value = (anchor or "").partition(":")
        if kind == "radius":
            area = spatial.coordinate_area(*map(float, value.split(",")))
            return area if area == anchor else None
        if kind in {"near", "prefer", "county"}:
            code = current_place_code(value)
            return "near:" + code if code in spatial.areas() else None
        codes = _anchor_codes(topic, from_topic=True)
    return "near:" + codes.pop() if len(codes) == 1 else None


def area_label(key):
    if key.startswith("county:"):
        return spatial.area_name(key.removeprefix("county:"))
    if key.startswith("bbox:"):
        return "地圖框選"
    if is_area_preference(key):
        code = key.removeprefix("prefer:")
        return f"{spatial.area_name(code)}（優先排序）"
    return spatial.area_definition(key)[0]


def resolve_area(text, pending=None, *, anchor=None, topic=""):
    area, omitted, choices = _resolve_literal_area(text)
    if (
        relative_location(text)
        and not choices
        and (not area or is_area_preference(area))
    ):
        relative = _relative_area(text, anchor, topic)
        return relative, None if relative else "附近或距離篩選", ()
    if (area and not is_area_preference(area)) or omitted or not pending:
        return area, omitted, choices
    previous, _, options = _resolve_literal_area(pending)
    if relative_location(pending) and not previous and not options:
        codes = _english_admin(text)
        if len(codes) == 1:
            return "near:" + codes[0], None, ()
    if options:
        named = tuple(
            code for code in _query_area_codes(text) if code in options
        )
        if len(named) == 1:
            return "near:" + named[0], None, ()
        return None, None, options
    # A clarification about another condition keeps the literal area.
    return area or previous, None, ()


def _resolve_literal_area(text):
    """Return (area key, omission label, choices) for one literal turn."""
    # Literal dataset titles may contain geographic wording.
    text = cues._TITLE_OR_QUOTE.sub(" ", text)
    # An exclusion can constrain a different clause, for example a format.
    edits = tuple(_file_exclusion_evidence(text, "formats"))
    text = _mask_file_edits(text, edits)
    clauses = re.split(r"([,，。！？?!;；])", text)
    text = "".join(
        " " if _EXCLUSION.search(clause) else clause for clause in clauses
    )
    text = _nearest_as_nearby(text)
    if key := _coordinates(text):
        return key, None, ()
    if _COORD_LEAD.search(text):
        return None, "附近或距離篩選", ()
    region = _broad_region(text)
    broad = f"region:{region}" if region in spatial.regions() else None
    if (word := _near_place(text)) is not None and (
        near := _nearby_area(text, word, broad)
    ):
        return near
    if broad:
        return broad, None, ()
    if region is not None:
        label = english_regions.unsupported_name(text, region)
        return None, label or DIRECTION_CONDITION, ()
    return _preferred_area(text), None, ()


def _nearby_area(text, word, broad):
    # Named places use adjacency. A radius needs a point.
    choices = _english_admin(word) if _radius(text) is None else ()
    if len(choices) == 1:
        return "near:" + choices[0], None, ()
    if choices or not broad:
        return None, "附近或距離篩選", choices
    return None


_AREA_UPDATE = re.compile(
    r"(?:^|[，,。!?]\s*)(?:(?:那)?如果\s*)?"
    r"(?:改(?:成|找|查|為)|換成|放寬到)\s*(?:整個|全|隔壁一帶的)?"
    r"(?P<place>[\u3400-\u9fff]{2,8})\s*(?=[,，。!?？]|$)"
)
_UPDATE_SUBJECT = re.compile(r"(?:如果)?(?:只)?想(?:看|找|查)\s*([^,，。]+)")
_PLACE_TOPIC_PREFIX = re.compile(
    r"^[\u3400-\u9fff]{1,7}[鄉鎮區市縣村里港站]\s+"
)
_WEB_VIEW = re.compile(
    r"(?:網頁|网页|瀏覽器)(?:上|中)?(?:直接)?(?:看|開|浏览)"
)


def area_update(query, *, whole=False):
    """Resolve a closed replacement clause without consuming the subject."""
    find = _AREA_UPDATE.fullmatch if whole else _AREA_UPDATE.search
    if match := find(query):
        name = match["place"]
        codes = _query_area_codes(name) or _query_area_codes(f"{name}鄉")
    else:
        name = cues.place_replacement_target(query) or ""
        codes = _english_admin(name)
    if len(codes) == 1:
        return name, "prefer:" + codes[0]
    return None


def _without_leading_area(topic):
    codes, tail = _administrative_prefix(topic)
    return tail.lstrip(" 的") if codes else _PLACE_TOPIC_PREFIX.sub("", topic)


def area_update_topic(query, previous, planned, update):
    name, _ = update
    if match := _UPDATE_SUBJECT.search(query):
        return f"{name} {match[1].strip()}"
    subject = _without_leading_area(
        (planned or "").replace(name, "").strip()
    ) or (_without_leading_area(previous) or previous)
    if _WEB_VIEW.search(query) and "網頁" not in subject:
        subject += " 網頁"
    return f"{name} {subject}".strip()


def supported_anchor(key):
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


def named_area(text, role):
    """Resolve a selected place span using the catalog's geographic index."""
    area, omission, choices = _resolve_literal_area(text)
    if choices:
        return None, choices
    if area and not is_area_preference(area) and role != "preference":
        return supported_anchor(area), ()
    if area and is_area_preference(area) and role == "preference":
        return supported_anchor(area), ()
    if omission and distance_evidence(text):
        return None, ()
    codes = _anchor_codes(text)
    if len(codes) != 1:
        return None, tuple(sorted(codes))
    kind = "prefer" if role == "preference" else "county"
    return supported_anchor(f"{kind}:{codes.pop()}"), ()


def shown_places(identifiers, metadata):
    return [
        ShownPlace(position=pos, title=title[:MAX_SHOWN_TITLE_CHARS], key=key)
        for pos, identifier in enumerate(identifiers, 1)
        if (row := metadata.get(identifier))
        and (title := row.get("title"))
        and (key := _record_anchor(row))
    ]


def _record_anchor(row):
    extent = row.get("extent", {})
    codes = extent.get("codes", ())
    if extent.get("provenance") != "geometry" or len(codes) != 1:
        return None
    return supported_anchor("near:" + codes[0])


def area_includes(outer, inner):
    """Check broadening for existing executable place representations."""
    if not outer or not inner or outer == inner:
        return True
    if outer.startswith("bbox:") or inner.startswith("bbox:"):
        return False
    if outer.startswith("radius:") and inner.startswith("radius:"):
        center, _, radius = outer.rpartition(",")
        origin, _, previous = inner.rpartition(",")
        return center == origin and float(radius) >= float(previous)
    return _area_codes(inner) <= _area_codes(outer)


def _area_codes(key):
    kind, _, area = key.partition(":")
    if kind == "county":
        return set(spatial.townships((area,)))
    if kind in {"near", "region"}:
        return set(spatial.area_definition(key)[1])
    # An unmatched radius or preference is not equivalent to an empty area.
    return {key}


_AREA_CLEAR = re.compile(
    r"不限地[區区]|(?:清除|取消)地[區区](?:篩選|筛选)?|"
    r"any (?:area|region)|(?:clear|remove) (?:the )?(?:area|region) filter",
    re.I,
)
_AREA_ONLY = re.compile(
    r"^(?:只看|只查|[僅仅]限|only\b|(?:focus on|narrow to)\s+)\s*", re.I
)


def area_edit(query):
    """Read a whole area change, including an explicit clear."""
    text = query.strip(" .!?。！？")
    if _AREA_CLEAR.fullmatch(text):
        return "clear", None
    target = _AREA_ONLY.sub("", text)
    if update := area_update(target, whole=True):
        return "set", update[1].replace("prefer:", "county:", 1)
    if area := filter_operand(target.removesuffix(" instead")):
        return "set", area
    return None


def state_area_edit(request):
    if request.pending or not request.state.has_search:
        return None
    edit = area_edit(request.query)
    if edit and (request.state.browse or edit[0] == "clear"):
        return edit
    return None


def manual_area(request, clears_all):
    if request.map_area:
        return request.map_area
    if request.state.has_map_area and not clears_all(request.query):
        return request.state.place
    return None


def _turn_area(request):
    if request.state.topic and (update := area_update(request.query)):
        return update[1], None, ()
    return resolve_area(
        request.query,
        request.pending,
        anchor=_prior_anchor(request.state),
        topic=request.state.topic,
    )


def missing_place_anchor(request, clears_all):
    if manual_area(request, clears_all) or not relative_location(
        request.query
    ):
        return False
    area, _, choices = _turn_area(request)
    return not (area or choices)


def legacy_place(
    request, state, response, supported, *, clears_all, unavailable
):
    if isinstance(request, ConditionEditRequest):
        return request.apply_area(state), None
    if area := manual_area(request, clears_all):
        if not supported:
            return response("unavailable", unavailable)
        return state.with_place(area, source="map"), None
    if state.browse and (browse := _browse_area(request.query, state)):
        return browse
    area, omitted, choices = _turn_area(request)
    if not supported:
        return state, omitted if omitted in _DIRECTION_OMISSIONS else None
    if state.has_map_area:
        return state.with_place(None), None
    return _literal_place_result(request, state, area, omitted, choices)


def _standalone_areas(query):
    return dict.fromkeys(
        area
        for clause in re.split(r"[,，、;；]", query)
        if (area := filter_operand(clause.strip()))
    )


def _browse_area(query, state):
    areas = _standalone_areas(query)
    if not areas:
        return None
    if len(areas) == 1:
        return state.with_place(next(iter(areas))), None
    return None


def _literal_place_result(request, state, area, omitted, choices):
    if invalid_coordinate_radius(request.query):
        return state.with_place(None), PlaceNotice(
            coded("radius_out_of_range", "半徑超出範圍，未套用距離條件。")
        )
    keyword, notice = _ambiguous_turn_keyword(request.query, choices, area)
    if choices or (keyword and not area):
        state = with_keyword(state, keyword)
        return state.with_place(None), notice
    if area or omitted or cues.place_replacement_target(request.query):
        state = state.with_place(area)
    return state, omitted


def _ambiguous_turn_keyword(query, choices, area):
    keyword, notice = ambiguous_keyword(query, choices)
    if keyword or area:
        return keyword, notice
    for part in re.split(r"[,，、;；]", query):
        if ambiguous_area_operand(clause := part.strip()):
            return ambiguous_keyword(clause)
    return keyword, notice


def _prior_anchor(state):
    stored = state.place_anchor
    return supported_anchor(stored.key if stored else state.place)


def decided_place(plan, request, state, supported, *, keeps_condition):
    if supported and not request.state.has_search:
        if plan.decisions.place.operation in {"keep", "clear"}:
            if result := _browse_area(request.query, state):
                return result
    outcome = _apply_place_decision(
        plan, request, state, supported, keeps_condition
    )
    if request.state.has_map_area:
        return outcome
    candidate, _ = outcome
    if not (candidate.place or candidate.place_anchor):
        _, omitted, _ = _turn_area(request)
        if omitted in _DIRECTION_OMISSIONS:
            return candidate, omitted
    return outcome


def _apply_place_decision(plan, request, state, supported, keeps_condition):
    decision = plan.decisions.place
    previous = request.state
    prior = _prior_anchor(previous)
    saved = previous.place_anchor
    if saved is None and prior:
        saved = PlaceAnchor(key=prior, source="committed_area")
    if keeps_condition(plan, decision):
        if not supported and previous.place:
            return state.with_place(None, saved), decision.text
        return state.with_place(
            previous.place, saved, source=previous.place_source
        ), None
    if decision.operation in {"clear", "keep"}:
        return state.with_place(None), None
    outcome = _set_decided_place(
        decision, state, saved, plan.place_evidence, supported
    )
    if decision.operation != "relax":
        return outcome
    candidate, omission = outcome
    if isinstance(omission, PlaceNotice) or (
        area_includes(candidate.place, previous.place) and not omission
    ):
        return outcome
    return state.with_place(
        previous.place, saved, source=previous.place_source
    ), decision.text


def _decided_place_operand(decision, saved, record):
    area, choices = None, ()
    if decision.reference == "previous" and saved:
        area = saved.key
        if area.startswith(("prefer:", "county:")) and decision.role == "area":
            area = "near:" + area.split(":", 1)[1]
    elif decision.reference == "record" and record:
        area = record.key
    elif decision.reference == "named":
        area, choices = named_area(decision.text or "", decision.role)
    return area, choices


def _set_decided_place(decision, state, saved, record, supported):
    area, choices = _decided_place_operand(decision, saved, record)
    if (
        choices
        or decision.reference == "unresolved"
        or (not area and decision.reference in {"previous", "record"})
    ):
        keyword, notice = _unresolved_place(
            decision.text, state.topic, choices
        )
        return with_keyword(state.with_place(None), keyword), notice
    anchor = (saved if decision.reference == "previous" else record) or (
        PlaceAnchor(key=area, source="turn") if area else None
    )
    applied = (
        _applied_area(area, decision.role) if supported and area else None
    )
    omitted = (
        decision.text if not applied and decision.role == "area" else None
    )
    return state.with_place(applied, anchor), omitted


def _unresolved_place(text, topic, choices):
    keyword, notice = ambiguous_keyword(text or "", choices)
    if (
        not keyword
        and text
        and (
            _turn_place_names().search(text)
            or text.casefold() in topic.casefold()
        )
    ):
        notice = PlaceNotice(condition_notices.omitted_notice([text]))
    return keyword, notice


def _applied_area(area, role):
    if role == "anchor":
        return None
    if role == "preference":
        kind, value = area.split(":", 1)
        return (
            f"prefer:{value}" if kind in {"county", "near", "prefer"} else None
        )
    return area
