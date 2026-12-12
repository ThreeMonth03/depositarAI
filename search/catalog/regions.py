"""Infer administrative areas from evidence in public catalog text."""

from functools import lru_cache
from pathlib import Path
import re

from search.catalog.policy import MAX_INFERRED_REGIONS


_TABLE = Path(__file__).with_name("region_data") / "places.tsv"
_SENTENCE = re.compile(r"[。!?！？;；\n]+")
_CONTACT = re.compile(
    r"地址|住址|郵遞區號|聯絡(?:人|方式|電話|資訊)|聯繫|電話|"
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
_GENERIC_TOWNS = frozenset(
    "新社區 新市區 大社區 山上區 中區 東區 西區 北區 南區".split()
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


def _insert(trie, name, value):
    for char in name:
        trie = trie.setdefault(char, {})
    trie[""] = value


@lru_cache(maxsize=1)
def _gazetteer():
    admin, places = _TABLE.read_text(encoding="utf-8").split("\n\n", 1)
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


def _longest_at(text, start, trie):
    found = None
    for offset in range(start, len(text)):
        trie = trie.get(text[offset])
        if trie is None:
            break
        if "" in trie:
            found = (offset + 1, *trie[""])
    return found


def _matches(text, trie, *, anchored):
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


def _location_shape(text, start, end, kind, parent_end):
    if kind == "settlement":
        return (
            start == parent_end
            or not text[start - 1].isalpha()
            or text[start - 1] in _LOCATION_PREFIXES
            or text.startswith(_SETTLEMENT_SUFFIXES, end)
        )
    return not (
        kind == "town" and text[end - 1 : end + 1] in ("區域", "區間", "區段")
    )


def _spans(text, *, description):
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


def _scoped_matches(text, hits, areas, counties):
    for start, end, kind, codes in hits:
        if kind == "county":
            continue
        if kind == "town" and not counties:
            if text[start:end] in _GENERIC_TOWNS:
                continue
        parents = {c for c in codes if not counties or areas[c][0] in counties}
        if parents:
            yield start, end, kind, parents


def _resolve(text, hits, areas, counties):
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
            yield start, end, next(iter(codes))


def _infer(text, field):
    areas, trie = _gazetteer()
    derived = {}
    explicit = set()
    for span, anchored in _spans(text, description=field == "notes"):
        normalized = span.replace("台", "臺")
        hits = list(_matches(normalized, trie, anchored=anchored))
        counties = {codes[0] for _, _, kind, codes in hits if kind == "county"}
        explicit.update(counties)
        for start, end, code in _resolve(normalized, hits, areas, counties):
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
    return derived, explicit


def infer_regions(title, notes):
    """Match the title first, then explicit description locations."""
    derived, explicit = _infer(title, "title")
    if not derived and len(explicit) <= 1:
        derived, described = _infer(notes, "notes")
        explicit.update(described)
    counties = explicit | {
        region["county_code"] for region in derived.values()
    }
    if len(derived) > MAX_INFERRED_REGIONS or len(counties) > 1:
        return []
    return [derived[code] for code in sorted(derived)]


@lru_cache(maxsize=1)
def _query_counties():
    areas, _ = _gazetteer()
    return {
        name: code
        for code, full, _, _ in areas.values()
        for name in (full, full[:-1])
    } | {
        "taipei": "63000",
        "newtaipei": "65000",
        "keelung": "10017",
        "taoyuan": "68000",
        "hsinchucounty": "10004",
        "hsinchucity": "10018",
        "yilan": "10002",
        "miaoli": "10005",
        "taichung": "66000",
        "changhua": "10007",
        "nantou": "10008",
        "yunlin": "10009",
        "chiayicounty": "10010",
        "chiayicity": "10020",
        "tainan": "67000",
        "kaohsiung": "64000",
        "pingtung": "10013",
        "hualien": "10015",
        "taitung": "10014",
        "penghu": "10016",
        "kinmen": "09020",
        "matsu": "09007",
        "lienchiang": "09007",
    }


def _query_place(word, county=None):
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
    from .spatial import areas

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


def current_place_code(code):
    return _current_town_codes().get(code, code)


def lookup_query_place(word):
    """Resolve a complete location phrase and preserve ambiguous candidates."""
    word = "".join(word.casefold().replace("台", "臺").split())
    if word.startswith("臺灣") and len(word) > 2:
        word = word[2:]
    return tuple(
        sorted(
            {current_place_code(code) for code in _lookup_query_place(word)}
        )
    )


def _lookup_query_place(word):
    if not word:
        return ()
    counties = _query_counties()
    if word in ("hsinchu", "chiayi"):
        return tuple(counties[word + suffix] for suffix in ("county", "city"))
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
