"""Build bilingual feature names from wd2.csv and names.csv offline."""

import argparse
import csv
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

# Class, Chinese ending and English form must describe the same feature.
# The endings also keep short aliases (e.g. Taiwan, Lanyu) out of the table.
_KINDS = {
    "river": ("4022 47521", "溪 河 川", "River Creek Stream Xi He"),
    "lake": ("23397 3215290 131681", "湖 潭 埤", "Lake Pond Lagoon"),
    "reservoir": ("131681 12323 2551525", "水庫", "Reservoir"),
    "island": ("23442 1065592", "島 嶼", "Island Islet Isle"),
    "islands": ("33837 15239622", "群島 列島 列嶼", "Islands"),
    "bay": ("39594 17018380 10952797", "灣", "Bay"),
    "wetland": ("170321 1376406", "濕地 溼地", "Wetland Wetlands"),
    "peninsula": ("34763", "半島", "Peninsula"),
    "plain": ("160091", "平原", "Plain"),
    "park": ("46169", "國家公園", "National Park"),
    "range": ("46831", "山脈", "Range Mountains"),
    "mountain": ("8502", "山", "Mountain"),
}
# Spellings that are in use but missing in this snapshot.
_SPELLINGS = {
    "Q699075": {"Pachang River"},
    "Q278671": {"Daan River"},
    "Q707996": {"Sheipa National Park", "Shei Pa National Park"},
}
# The Ministry writes Puzi for 朴子市 and Puzixi for 朴子溪大橋.
_PREFERRED = {"Q11094995": "Puzi River"}
# Keep rejected rows in the collision check.
_EXCLUDE = {
    "Q29460",  # Disputed island group with competing names.
    "Q5354192",  # Disputed island
    "Q101250952",  # Tai Lake
    "Q49386101",  # South Bay
    "Q11109617",  # Willow River is a canal.
    "Q68630636",  # Mysterious Little Bay
    "Q15925377",  # Green Bay
    "Q11084208",  # The lake has disappeared.
    "Q10936565",  # 大溪川 and 大溪溪
    "Q11064256",  # 廍子溪 and 朴子溪 have overlapping romanizations.
    # Guanyin Creek and Guanyin River are two streams, both 觀音溪.
    "Q16929341",
    "Q17059245",
}
# In this extract these simplified characters occur in labels and aliases.
_SIMPLIFIED = re.compile(
    "[湾岛屿国园库湿兰绿龙鱼汉浊势头后云门广东关峦峡双长]"
)
_ENGLISH = re.compile(r"[A-Za-z]+(?:[ .'-][A-Za-z]+)*")


@dataclass
class Feature:
    item: str
    links: int
    kind: str
    zh: str
    en: str
    chinese: set[str]
    english: set[str]


def _rows(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def _clean(name: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", name).split())


def _chinese(name: str) -> str:
    return _clean(name).replace("台", "臺").replace("溼", "濕")


def _key(name: str) -> str:
    return _chinese(name).casefold().replace("’", "'")


def _kind(classes: str, zh: str) -> str:
    ids = set(classes.split("|"))
    for kind, (codes, endings, _) in _KINDS.items():
        if ids.intersection("Q" + code for code in codes.split()) and (
            zh.endswith(tuple(endings.split()))
        ):
            return kind
    return ""


def _river_forms(names: set[str]) -> set[str]:
    # A named stream can use either English term or the romanized 溪.
    # Expand before checking collisions, including for the low-link rows.
    forms = set()
    for name in names:
        stem, _, ending = name.rpartition(" ")
        if ending in {"River", "Creek", "Xi"}:
            forms.update(f"{stem} {end}" for end in ("River", "Creek", "Xi"))
    return forms


def _features(path: Path):
    for row in _rows(path):
        item = row["item"].rsplit("/", 1)[-1]
        if not re.fullmatch(r"Q[1-9][0-9]*", item):
            raise ValueError("expected a Wikidata item ID")
        labels = [_chinese(label) for label in row["zh"].split("|")]
        # Labels may repeat across language tags. Prefer the traditional
        # form and break ties independently of the query's row order.
        zh = min(
            labels,
            key=lambda name: (
                bool(_SIMPLIFIED.search(name)),
                -labels.count(name),
                name,
            ),
        )
        en = _clean(row["en"])
        chinese = set(labels)
        chinese.update(map(_chinese, row["zhalias"].split("|")))
        english = {en, *map(_clean, row["enalias"].split("|"))}
        english.update(_SPELLINGS.get(item, set()))
        english.add(_PREFERRED.get(item, ""))
        kind = _kind(row["classes"], zh)
        yield Feature(
            item,
            int(row["links"]),
            kind,
            zh,
            en,
            chinese,
            english,
        )


def _ministry(path: Path):
    forms = defaultdict(set)
    suggestions = defaultdict(set)
    areas = set()
    for row in _rows(path):
        zh = _chinese(row["PlaceName"])
        spellings = {
            _clean(row[field])
            for field in ("CommonPhonetic", "ChinesePhonetic", "Suggestion")
        }
        if row["Type"] == "行政區域":
            areas.update(map(_key, (zh, *spellings)))
            if zh.endswith(("鄉", "鎮", "市", "區", "縣")):
                areas.add(_key(zh[:-1]))
        if row["Type"] in {"自然地理實體", "具有地標意義公共設施"}:
            forms[zh].update(spellings)
            suggestions[zh].add(_clean(row["Suggestion"]))
    return forms, suggestions, areas


def _english(name: str, kind: str) -> bool:
    if not _ENGLISH.fullmatch(name):
        return False
    if kind == "mountain" and name.startswith(("Mount ", "Mt. ")):
        return True
    endings = _KINDS[kind][2]
    if kind == "park":
        return name.endswith(" National Park")
    return name.endswith(tuple(" " + end for end in endings.split()))


def _choose(feature: Feature, suggestions: set[str]) -> str:
    kind = feature.kind
    reviewed = {name for name in suggestions if _english(name, kind)}
    if feature.item in _PREFERRED:
        return _PREFERRED[feature.item]
    if len(reviewed) == 1:
        return reviewed.pop()
    if _english(feature.en, kind):
        return feature.en
    # Some labels are transliterations, e.g. Mudan Shuiku.
    options = {name for name in feature.english if _english(name, kind)}
    return options.pop() if len(options) == 1 else ""


def _eligible(feature: Feature) -> bool:
    if not feature.kind or feature.item in _EXCLUDE:
        return False
    minimum = 10 if feature.kind in {"mountain", "range"} else 3
    return (
        feature.links >= minimum
        and re.fullmatch(r"[㐀-鿿]{2,40}", feature.zh) is not None
        and not _SIMPLIFIED.search(feature.zh)
    )


def _group(path: Path):
    # Repeated records with the same pair give the same translation.
    # Different pairs compete even if one fails the inclusion threshold.
    groups: dict[tuple[str, str], Feature] = {}
    for feature in sorted(_features(path), key=lambda f: (-f.links, f.item)):
        key = (feature.zh, _key(feature.en))
        first = groups.setdefault(key, feature)
        if first is not feature and feature.links > 1:
            # Two independent articles may describe distinct locations.
            first.kind = ""
        if first is not feature:
            first.chinese.update(feature.chinese)
            first.english.update(feature.english)
    return list(groups.values())


def _owners(features: list[Feature], areas: set[str]):
    owners = defaultdict(set)
    for name in areas:
        owners[name].add("area")
    for feature in features:
        for name in feature.chinese | feature.english:
            owners[_key(name)].add(feature.item)
    return owners


def _chinese_alias(name: str, main: str) -> bool:
    """A shared geographic ending alone cannot identify the place."""
    return bool(set(name[:-1]) & set(main[:-1]))


def _aliases(names: set[str], main: str, allowed: set[str]) -> str:
    return "|".join(
        sorted(name for name in names & allowed if _key(name) != _key(main))
    )


def build(source: Path):
    features = _group(source / "wd2.csv")
    forms, suggestions, areas = _ministry(source / "names.csv")
    for feature in features:
        feature.english.update(forms.get(feature.zh, set()))
        if feature.kind == "river" and feature.zh.endswith("溪"):
            feature.english.update(_river_forms(feature.english))
    owners = _owners(features, areas)
    for feature in sorted(features, key=lambda f: f.zh):
        if not _eligible(feature):
            continue
        zh, kind = feature.zh, feature.kind
        en = _choose(feature, suggestions.get(zh, set()))
        if not en or any(len(owners[_key(n)]) != 1 for n in (zh, en)):
            continue
        unique = {
            name
            for name in feature.chinese | feature.english
            if len(owners[_key(name)]) == 1
        }
        chinese = {
            name
            for name in feature.chinese
            if _chinese_alias(name, zh)
            and re.fullmatch(r"[㐀-鿿]{2,40}", name)
            and name.endswith(tuple(_KINDS[kind][1].split()))
        }
        english = {n for n in feature.english if _english(n, kind)}
        yield (
            feature.item,
            kind,
            zh,
            en,
            _aliases(chinese, zh, unique),
            _aliases(english, en, unique),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with args.output.open("w", encoding="utf-8", newline="\n") as stream:
        for row in build(args.source):
            stream.write("\t".join(row) + "\n")


if __name__ == "__main__":
    main()
