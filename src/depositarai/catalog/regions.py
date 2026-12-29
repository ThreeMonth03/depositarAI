"""Infer administrative areas from evidence in public catalog text."""

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
from itertools import chain, takewhile
from pathlib import Path
from typing import Any

from depositarai.catalog.policy import MAX_INFERRED_REGIONS

from .names import read_names
from .spatial import areas

_TABLE = Path(__file__).with_name("region_data") / "places.tsv"
_SENTENCE = re.compile(r"[。!?！？;；\n]+")
_CONTACT_DETAILS = re.compile(
    r"地址|住址|郵遞區號|聯絡(?:人|方式|電話|資訊)|聯繫|電話"
)
_CONTACT = re.compile(
    _CONTACT_DETAILS.pattern + r"|"
    r"(?:委託|委辦|承辦|承攬|執行|主辦|協辦|施工|設計|監造|出版)單位|"
    r"承包商|(?:承包|得標|施工|受託)廠商|(?:委託|主管)機關|"
    r"資料提供(?:者|單位)|縣政府|市政府|[區鄉鎮市]公所|"
    r"辦公室|事務所|有限公司|公司\s*[,，]|工程顧問|https?://|www\.|@"
)
_CUE = re.compile(
    r"(?:(?:工程|工區|工址|基地|場址|樣區|測站|計畫|研究(?:區域|範圍)?|"
    r"採樣點|施作範圍|(?:工程|施工|調查|採樣|觀測|研究)地點)\s*"
    r"(?:位於|座落於|坐落於|設於|為|在|[:：])"
    r"|(?:^|(?<=[,，、]))\s*(?:位於|地點\s*[:：]))[\s:：「(（]*"
)
_LOCATION_END = re.compile(r"[,，、]")
_COUNTY_CUE = re.compile(
    r"(?:(?:位置|地點|資料範圍|地理範圍|空間範圍|涵蓋區域)\s*[:：]"
    r"|位於|位在|座落於|坐落於|分布於|分佈於|涵蓋地區[:：]?)"
    r"[\s:：「(（]*(?:臺灣[\s,，、]*)?"
)
_COUNTY_ATTRIBUTION = re.compile(
    r"(?:資料來源|來源單位|出版(?:者|單位)?|發行(?:者|單位)?|"
    r"發布(?:者|單位)?|(?:委託|承辦|主辦|執行)(?:機關|單位)|"
    r"機關|署名|publisher)\s*[:：]",
    re.IGNORECASE,
)
_COUNTY_ASIDE_TOKEN = re.compile(
    rf"(?P<aside>[(（]\s*{_COUNTY_ATTRIBUTION.pattern})|[()（）]",
    re.IGNORECASE,
)
_COUNTY_CONTACT_LABEL = re.compile(
    r"(?:^|[\s,，、(（])\s*(?:聯絡(?:窗口|單位|人|方式|電話|資訊|地址)?|"
    r"通訊(?:處|地址)|地址|住址|郵遞區號|聯繫|電話)\s*[:：]"
)
_COUNTY_COVERAGE_CLAUSE = re.compile(
    r"[,，、]\s*(?=(?:資料範圍|地理範圍|空間範圍|涵蓋區域|涵蓋地區)\s*[:：])"
)
_COUNTY_ORGANIZATION = re.compile(
    r"農會|漁會|"
    r"(?:縣|市)(?:府|議會|警察局|消防局|教育局|文化局|水利局|環保局|"
    r"環境保護局|工務局|衛生局|地政局|民政局|社會局|農業局|交通局|"
    r"觀光局|都市發展局)|"
    r"委員會|研究院|研究所|研究中心|大學|學院|學校|基金會|"
    r"協會|公司|農田水利會",
    re.IGNORECASE,
)
_GENERIC_TOWNS = frozenset(
    (
        *("新社區", "新市區", "大社區", "山上區", "中區"),
        *("東區", "西區", "北區", "南區"),
    )
)
_LOCATION_PREFIXES = "於在到至與及和沿的以經由"
_SETTLEMENT_SUFFIXES = (
    "部落",
    "聚落",
    "地區",
    "聯絡道",
    "聯外道路",
    "社區",
)


_Hit = tuple[int, int, str, tuple[str, ...]]


def _insert(
    trie: dict[str, Any], name: str, value: tuple[str, tuple[str, ...]]
):
    for char in name:
        trie = trie.setdefault(char, {})
    trie[""] = value


@lru_cache(maxsize=1)
def _table():
    return _TABLE.read_text(encoding="utf-8").split("\n\n", 1)


@lru_cache(maxsize=1)
def _gazetteer():
    admin, places = _table()
    areas = {}
    trie = {}
    for row in admin.splitlines():
        county_code, county, town_code, town = row.split("\t")
        areas[town_code] = (county_code, county, town_code, town)
        _insert(trie, county, ("county", (county_code,)))
    for row in places.splitlines():
        name, kind, codes = row.split("\t")
        _insert(trie, name, (kind, tuple(codes.split(","))))
    return areas, trie


def _longest_at(text: str, start: int, trie: Mapping[str, Any]):
    found = None
    for offset in range(start, len(text)):
        child = trie.get(text[offset])
        if child is None:
            break
        trie = child
        if "" in trie:
            found = (offset + 1, *trie[""])
    return found


def _matches(text: str, trie: Mapping[str, Any], *, anchored: bool):
    start = 0
    parent_end = 0
    while start < len(text):
        match = _longest_at(text, start, trie)
        if match is None:
            if anchored and not text[start].isspace():
                break
            start += 1
            continue
        end, kind, codes = match
        if _location_shape(text, start, end, kind, parent_end):
            yield start, end, kind, codes
            if kind in ("county", "town"):
                parent_end = end
        elif anchored:
            break
        start = end


def _location_shape(
    text: str, start: int, end: int, kind: str, parent_end: int
):
    if kind == "settlement":
        return (
            start == parent_end
            or not text[start - 1].isalpha()
            or location_prefix(text[start - 1])
            or text.startswith(_SETTLEMENT_SUFFIXES, end)
        )
    return not (
        kind == "town" and text[end - 1 : end + 1] in ("區域", "區間", "區段")
    )


def location_prefix(char: str) -> bool:
    return char in _LOCATION_PREFIXES


def generic_town(name: str) -> bool:
    return name in _GENERIC_TOWNS


def place_spans(text: str) -> Iterable[_Hit]:
    """Read whole gazetteer names, including features that span towns.

    The codes are candidates. A river's registered point alone cannot
    establish its county.
    """
    _, trie = _gazetteer()
    for start, end, kind, codes in _matches(
        text.replace("台", "臺"), trie, anchored=False
    ):
        yield start, end, kind, tuple(map(current_place_code, codes))


def _spans(text: str, *, description: bool):
    for sentence in _SENTENCE.split(text):
        if _CONTACT.search(sentence):
            continue
        if not description:
            yield sentence, False
            continue
        for cue in _CUE.finditer(sentence):
            yield (
                _LOCATION_END.split(sentence[cue.end() :], maxsplit=1)[0],
                True,
            )


def _scoped_matches(
    text: str,
    hits: Sequence[_Hit],
    areas: Mapping[str, tuple[str, str, str, str]],
    counties: set[str],
):
    for start, end, kind, codes in hits:
        if kind == "county":
            continue
        if kind == "town" and not counties and generic_town(text[start:end]):
            continue
        parents = {c for c in codes if not counties or areas[c][0] in counties}
        if parents:
            yield start, end, kind, parents


def _resolve(
    text: str,
    hits: Sequence[_Hit],
    areas: Mapping[str, tuple[str, str, str, str]],
    counties: set[str],
):
    if len(counties) > 1:
        return
    matches = list(_scoped_matches(text, hits, areas, counties))
    town_pins = {
        next(iter(codes))
        for _, _, kind, codes in matches
        if kind == "town" and len(codes) == 1
    }
    for start, end, kind, codes in matches:
        # A point in the register does not locate a whole linear feature.
        if kind == "linear" or len(codes) > 1:
            codes = codes & town_pins
        if len(codes) == 1:
            yield start, end, kind, next(iter(codes))


def _infer(text: str, field: str):
    areas, trie = _gazetteer()
    derived = {}
    explicit = set()
    kinds = set()
    for span, anchored in _spans(text, description=field == "notes"):
        normalized = span.replace("台", "臺")
        hits = list(_matches(normalized, trie, anchored=anchored))
        counties = {codes[0] for _, _, kind, codes in hits if kind == "county"}
        explicit.update(counties)
        # A town counts here even if several counties have one of this name.
        if any(kind == "town" for _, _, kind, _ in hits):
            kinds.add("town")
        for start, end, kind, code in _resolve(
            normalized, hits, areas, counties
        ):
            kinds.add(kind)
            county_code, county, town_code, town = areas[code]
            derived.setdefault(
                code,
                {
                    "place": span[start:end],
                    "source": field,
                    "county_code": county_code,
                    "county": county,
                    "town_code": town_code,
                    "town": town,
                },
            )
    return derived, explicit, kinds


def infer_regions(title: str, notes: str, *, doubt_landmarks: bool = True):
    """Match the title first, then explicit description locations.

    :param doubt_landmarks: A lake can share its name with one elsewhere. So
        if the title names a landmark but no town, and the description says
        that the place is in another town, the description counts.
    """
    derived, explicit, kinds = _infer(title, "title")
    doubtful = doubt_landmarks and kinds == {"place"}
    if (doubtful or not derived) and len(explicit) <= 1:
        described, counties, _ = _infer(notes, "notes")
        if not derived or (described and derived.keys().isdisjoint(described)):
            derived = described
            explicit |= counties
    counties = explicit | {
        region["county_code"] for region in derived.values()
    }
    if len(derived) > MAX_INFERRED_REGIONS or len(counties) > 1:
        return []
    return [derived[code] for code in sorted(derived)]


@lru_cache(maxsize=1)
def _county_names():
    gazetteer, _ = _gazetteer()
    current = areas()
    names = {
        name: code
        for code, name, _, _ in gazetteer.values()
        if code in current and current[code][0] == name
    }
    alternatives = "|".join(map(re.escape, sorted(names)))
    agency = re.compile(
        rf"(?:{alternatives})"
        rf"(?:(?!{alternatives}|[及與和在於各]|涵蓋)[㐀-鿿]){{0,8}}?"
        r"(?:政府|局|處(?!理)|署|所(?!有|屬)|中心)"
    )
    return names, re.compile(alternatives), agency


def _county_location_clause(clause: str):
    return not (_CONTACT.search(clause) or _COUNTY_ORGANIZATION.search(clause))


def _without_county_attribution_asides(text: str):
    parts = []
    start = depth = 0
    for match in _COUNTY_ASIDE_TOKEN.finditer(text):
        if not depth and not match["aside"]:
            continue
        if match[0][0] in "(（":
            if not depth:
                parts.append(text[start : match.start()])
                start = match.start()
            depth += 1
        else:
            depth -= 1
            if not depth:
                start = match.end()
    return " ".join((*parts, text[start:]))


def _county_locations(text: str):
    # A labeled aside can interrupt a list without ending its coverage.
    text = _without_county_attribution_asides(text)
    for sentence in _SENTENCE.split(text):
        location = _COUNTY_ATTRIBUTION.split(sentence, maxsplit=1)[0]
        # Contact values can span comma-separated fragments.
        location = _COUNTY_CONTACT_LABEL.split(location, maxsplit=1)[0]
        if _CONTACT_DETAILS.search(location):
            continue
        # A clause after an agency mention can still describe that agency.
        clauses = (
            ",".join(
                takewhile(_county_location_clause, _LOCATION_END.split(s))
            )
            for s in _COUNTY_COVERAGE_CLAUSE.split(location)
        )
        yield location, ",".join(clauses)


def _county_evidence(
    text: str, pattern: re.Pattern[str], agency: re.Pattern[str]
):
    mentions = set()
    explicit = set()
    conflicts = set()
    for sentence, location in _county_locations(text):
        location = agency.sub(" ", location)
        counties = set(pattern.findall(location))
        if not counties:
            continue
        mentions.update(counties)
        # Keep the rest of a potential coverage list when checking ambiguity.
        conflicts.update(pattern.findall(agency.sub(" ", sentence)))
        explicit.update(
            match[0]
            for cue in chain(
                _CUE.finditer(location), _COUNTY_CUE.finditer(location)
            )
            if (match := pattern.match(location, cue.end()))
        )
    return mentions, explicit, conflicts


def infer_county(title: str, notes: str, labels: Iterable[str]):
    """Use corroborated exact county labels or explicit locations."""
    names, pattern, agency = _county_names()
    tagged = {label.replace("台", "臺") for label in labels} & names.keys()
    title_mentions, title_cues, title_counties = _county_evidence(
        title.replace("台", "臺"), pattern, agency
    )
    notes = notes.replace("台", "臺")
    notes_mentions, notes_cues, notes_counties = _county_evidence(
        notes, pattern, agency
    )
    # A county in the title and tag can both refer to the agency named in
    # the description. An independent location cue still supplies coverage.
    attribution_only = set(pattern.findall(notes)) - notes_mentions
    corroborated = (title_mentions - attribution_only) | notes_mentions
    supported = (tagged & corroborated) | title_cues | notes_cues
    if len(supported) == len(title_counties | notes_counties | tagged) == 1:
        return names[supported.pop()]
    return None


PLACE_NAMES = read_names(
    "place",
    {"places"},
    "names",
    "island",
    "main_island",
)


def county_key(word: str):
    word = unicodedata.normalize("NFKC", word)
    return "".join(word.casefold().replace("台", "臺").split())


COUNTY_SOURCES: dict[str, tuple[tuple[str, ...], str]] = {}


def _county_names_from(pattern: str):
    return read_names(
        pattern,
        {"notice", *(code for code in areas() if len(code) == 5)},
        key=county_key,
        seen=COUNTY_SOURCES if pattern == "county" else None,
    )["names"]


COUNTY_NAMES = _county_names_from("county")
ENGLISH_COUNTIES = _county_names_from("en/county")
# The first unambiguous spelling is the name used for ranking and display.
ENGLISH_COUNTY_NAMES = {
    codes[0]: name
    for name, codes in reversed(ENGLISH_COUNTIES.items())
    if len(codes) == 1
}
_COUNTIES = {
    county_key(name): codes for name, codes in COUNTY_NAMES.items() if codes
}


@lru_cache(maxsize=1)
def _query_counties():
    areas, _ = _gazetteer()
    return {
        name: code
        for code, full, _, _ in areas.values()
        for name in (full, full[:-1])
    } | {
        name: codes[0] for name, codes in _COUNTIES.items() if len(codes) == 1
    }


def _query_place(word: str, county: str | None = None):
    areas, trie = _gazetteer()
    hit = _longest_at(word, 0, trie)
    if hit is None or hit[0] != len(word):
        return ()
    _, kind, codes = hit
    if kind == "county":
        return codes if county is None else ()
    return tuple(code for code in codes if county in (None, areas[code][0]))


@lru_cache(maxsize=1)
def _current_town_codes():
    table = areas()
    by_name = {
        (code[:5], name): code
        for code, (name, _) in table.items()
        if len(code) == 8
    }
    gazetteer, _ = _gazetteer()
    return {
        old: by_name[county, town]
        for old, (county, _, _, town) in gazetteer.items()
        if old not in table
    }


def shared_place_names():
    """Names with several entries, including localities outside the towns."""
    for row in _table()[1].splitlines():
        name, kind, codes = row.split("\t")
        if kind in {"place", "settlement"} and "," in codes:
            yield name


def current_place_code(code: str):
    return _current_town_codes().get(code, code)


_TRADITIONAL = str.maketrans(
    "县乡镇区云义东兰莲园门连马绿岛屿湾", "縣鄉鎮區雲義東蘭蓮園門連馬綠島嶼灣"
)


_ISLAND_NAMES = PLACE_NAMES["island"].keys()


@lru_cache(maxsize=1)
def _names_in_both_scripts():
    names: set[str] = set(_ISLAND_NAMES)
    for code, (name, _) in areas().items():
        names |= {name, name[:-1]} if len(code) == 5 else {name}
    scripts = {
        chr(char): f"[{chr(char)}{chr(simplified)}]"
        for simplified, char in _TRADITIONAL.items()
    }
    scripts["臺"] = "[臺台]"
    return re.compile(
        "|".join(
            "".join(scripts.get(char, char) for char in name)
            for name in sorted(names, key=lambda name: (-len(name), name))
        )
    )


def with_traditional_names(text: str) -> str:
    """Write 云林县 as 雲林縣, so that one set of rules reads both scripts.

    Every character keeps its position.
    """
    if _TRADITIONAL.keys().isdisjoint(map(ord, text)):
        return text
    return _names_in_both_scripts().sub(
        lambda match: match[0].translate(_TRADITIONAL), text
    )


def is_place_name(word: str):
    from .spatial import regions

    name = word.replace("台", "臺")
    base = re.sub(r"\s+(?:city|county)$", "", name, flags=re.I)
    return (
        name in _ISLAND_NAMES
        or name in regions()
        or bool(lookup_query_place(base))
    )


def lookup_query_place(word: str):
    """Resolve a complete location phrase and preserve ambiguous candidates."""
    word = county_key(word)
    if word.startswith("臺灣") and len(word) > 2:
        word = word[2:]
    return tuple(
        sorted(
            {current_place_code(code) for code in _lookup_query_place(word)}
        )
    )


def _lookup_query_place(word: str):
    if not word:
        return ()
    counties = _query_counties()
    if word in _COUNTIES:
        return _COUNTIES[word]
    if word in counties:
        # A short name shared by a city and a county needs clarification.
        candidates = sorted(
            {
                counties[key]
                for key in (word + "市", word + "縣")
                if key in counties
            }
        )
        return tuple(candidates or [counties[word]])
    if codes := _query_place(word):
        return codes
    for prefix in sorted(counties, key=len, reverse=True):
        if word.startswith(prefix) and word != prefix:
            return _query_place(word[len(prefix) :], counties[prefix])
    return ()
