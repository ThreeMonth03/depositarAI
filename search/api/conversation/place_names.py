"""Recognize place words that form part of a longer proper name."""

import re
from collections.abc import Iterable
from functools import lru_cache

from .decisions import PlaceDecision
from .territory_names import TERRITORY_NAMES

EXPLICIT_UNKNOWN_PLACE = re.compile(
    r"(?:地點(?:是|在|為)?|位於|位于|限於|限于|範圍在|范围在)"
    r"\s*(?P<place>[\u3400-\u9fff]{1,8}?[市縣县鄉乡鎮镇區区](?!域|間|间|段))"
    r"|(?:(?i:\bin|\bwithin|\bnear|\brestrict (?:it )?to)\s+)"
    r"(?P<english>[A-Z][a-z-]+(?:\s+[A-Z][a-z-]+){0,2}\s+"
    r"(?:City|County|District|Township))"
)
_NUMBERED_NAME = re.compile(
    r"\s*(?:(?:\d+|[〇零一二三四五六七八九十百]+)\s*[號号]"
    r"|(?:no\.?|number)\s*\d+\b)",
    re.I,
)
_CHINESE_NAME = re.compile(
    r"\s*(?:[號号](?![誌志碼码牌])|品[系種种]|蟑螂|"
    r"(?:(?![的之與与和及或在])[\u3400-\u9fff]){0,6}?"
    r"(?:政府|公司|大[學学]|[協协][會会]|基金[會会]|"
    r"[商產产]品名|牌|蜻蜓|[號号蛙蝶魚鱼貝贝蜥鰍鳅])"
    r"(?![類类]))"
)
_ENGLISH_NAME = re.compile(
    r"\s+(?:cultivar|variety|line)\b"
    r"|\s+(?:(?!(?:of|for|from|in|and|or|the|an?)\b)"
    r"[a-z][a-z'-]*\s+){1,4}"
    r"(?:cultivar|variety|line|vessel|freighter|ferry|ship|species|"
    r"frog|moth|loach|butterfly|lizard|salamander|brand(?:ed)?|"
    r"product(?!\s+[a-z])|"
    r"inc|ltd|laboratories|university|association|foundation|cooperative)\b",
    re.I,
)
_ENGLISH_INSTITUTION = re.compile(
    r"\s+(?:University|Association|Foundation|Airlines|Government)\b"
    r"|\s+(?:[A-Z][a-z-]+\s+){1,2}(?:Survey\b|\d+\b)"
)
_GENERIC_MODIFIER = re.compile(
    r"\s*(?:各|附近|[鄰邻]近|周[邊边]|外海|沿[岸海]|[產产]|"
    r"(?i:(?:local|nearby|area|regional|public|private|coast(?:al)?|"
    r"shore|offshore|hills|county|city|wild|marine|terrestrial|freshwater)\b))"
)
_GENERIC_INSTITUTION = re.compile(
    r"\s*(?:大[學学]|[學学]校|研究所|[圖图][書书][館馆]|"
    r"(?i:universities|colleges?|schools?|libraries|institutes?)\b)"
)
# Country labels also occur as temporal qualifiers.
_ERA_SUFFIX = re.compile(
    r"\s*(?:[時时][代期]|(?:[統统]治|殖民|[佔占][領领]|[佔占]?[據据]|[協协]防|保[護护][國国])"
    r"[^,，。;；!?！？]{0,12}[時时]期)"
    r"|[ -]+(?:(?:colonial|occupation)\s+)?(?:era|period)\b"
    r"|['’]s\s+(?:rule|occupation)\b",
    re.I,
)
_TERRITORIES = set(TERRITORY_NAMES.replace("\n", "|").strip("|").split("|"))
_FOREIGN_WORD = re.compile(
    "|".join(
        rf"(?<!\w){re.escape(name)}(?!\w)"
        if name[0].isascii()
        else re.escape(name)
        for name in sorted(_TERRITORIES, key=lambda name: (-len(name), name))
    ),
    re.I,
)

# Capitalization is evidence for an otherwise unknown English toponym only
# when it is the object of a locative or immediately qualifies a coast.
EXPLICIT_LOCATION = re.compile(
    r"(?i:\bfrom\s+(?:the\s+)?)"
    r"(?P<coastal>[A-Z][a-z-]+(?:\s+[A-Z][a-z-]+){0,2})"
    r"(?=\s+(?i:coasts?|shores?|beaches)\b)|"
    r"(?i:\b(?:near|around|off|along|within|across|in)\s+(?:the\s+)?)"
    r"(?P<name>[A-Z][a-z-]+(?:\s+[A-Z][a-z-]+){0,2})"
    r"(?=\s*(?i:coasts?\b|shores?\b|beaches\b|[,.;!?]|$))"
)


def unknown_areas(text: str, known: re.Pattern[str]):
    for pattern in (EXPLICIT_UNKNOWN_PLACE, EXPLICIT_LOCATION):
        for match in pattern.finditer(text):
            start, end = match.span(match.lastgroup or 0)
            name = text[start:end]
            if not (
                known.search(name)
                or _FOREIGN_WORD.search(name)
                or _ERA_SUFFIX.match(text, end)
                or is_proper_name(text, (start, end))
            ):
                yield name, ()


HISTORICAL_SUFFIX = r"[州廳厅府](?![城前後后])|\s+prefecture\b"


@lru_cache(maxsize=1)
def historical_places(places: re.Pattern[str]) -> re.Pattern[str]:
    return re.compile(
        rf"(?:{places.pattern})(?:{HISTORICAL_SUFFIX})",
        re.I,
    )


def historical_mentions(
    text: str, places: re.Pattern[str]
) -> dict[str, tuple[str, ...]]:
    return dict.fromkeys(
        (m[0] for m in historical_places(places).finditer(text)), ()
    )


def mask_historical_places(text: str, places: re.Pattern[str]) -> str:
    return historical_places(places).sub(lambda m: " " * len(m[0]), text)


_LITERAL_NAME_PREFIX = re.compile(
    r"(?:(?<!不)包含|[寫写]到|提到|"
    r"\b(?:contains?|mentions?|m\.?v\b\.?|s\.?s\b\.?|hms\b|"
    r"(?:vessel|freighter|ferry|ship|cultivars?|species|brands?)\b))\s*$",
    re.I,
)


# A place prefix can begin a feature's name rather than stand for its
# administrative area. Longer or differently worded names use catalog
# and quoted-title evidence. 溪流, 河川 and 山區 are generic words, but
# 溪流域 is one river's basin.
_FEATURE_SUFFIX = re.compile(
    r"河(?!川)|溪(?!流(?!域))|山(?![區区])|公[園园]|[車车測测]?站|"
    r"港|盆地|[縱纵]谷|(?:立)?[動动]物[園园]|捷[運运](?:路[網网])?|"
    r"(?:[監监][測测]|[觀观][測测])[網网]"
    r"|\s+(?:River|Creek|Mountain|Park|Station|Network)\b"
)
# A county can also qualify a named feature, as in <County><Name>溪 or
# "<County> <Name> River". A Chinese name part has two or three
# characters without a feature word. A generic word such as 野溪, 登山,
# 高山, 淺山, 運河, 山區河流 or 溪流河口 names a kind of place, not one.
_QUALIFIED_FEATURE = re.compile(
    r"(?:(?![的之與与和及或在河溪山])[\u3400-\u9fff]){2,3}?"
    r"(?<![野登爬高深淺浅運运火冰江大小上下])"
    r"(?:河(?!川)|溪(?!流(?!域))|山(?![區区]))"
    r"|\s+(?:[A-Z][a-z]+\s+){1,2}"
    r"(?:River|Creek|Mountain|Park|Station|Network)\b"
)
_DIRECT_ENGLISH_FEATURE = re.compile(
    r"\s+(?:harbou?r|basin|zoo|river|creek|metro(?: network)?|mrt)\b", re.I
)
_ADMINISTRATIVE_NAME = re.compile(
    r"[市縣县鄉乡鎮镇區区]$|\s+(?:city|county|district|township)$", re.I
)
# After a full administrative name these begin generic words, as in
# <County>山崩 or <County>河道, not a feature named after the place.
_GENERIC_START = re.compile(r"山[崩坡洪]|河[濱滨道岸床堤]")


def generic_institution(text: str, start: int) -> bool:
    return bool(_GENERIC_INSTITUTION.match(text, start))


def is_proper_name(text: str, span: tuple[int, int]) -> bool:
    """Check for a cultivar, vessel or other name around a place span."""
    start, end = span
    if _LITERAL_NAME_PREFIX.search(text, 0, start) or (
        _ENGLISH_INSTITUTION.match(text, end)
    ):
        return True
    if _GENERIC_MODIFIER.match(text, end) or generic_institution(text, end):
        return False
    return bool(
        _NUMBERED_NAME.match(text, end)
        or _CHINESE_NAME.match(text, end)
        or _ENGLISH_NAME.match(text, end)
    )


def names_feature(text: str, span: tuple[int, int], *, stale=False) -> bool:
    if is_proper_name(text, span):
        return True
    start, end = span
    administrative = _ADMINISTRATIVE_NAME.search(text, start, end)
    if administrative and _GENERIC_START.match(text, end):
        return False
    return bool(
        _FEATURE_SUFFIX.match(text, end)
        or (not stale and _QUALIFIED_FEATURE.match(text, end))
        or (not administrative and _DIRECT_ENGLISH_FEATURE.match(text, end))
    )


def mask_proper_names(text: str, places: re.Pattern[str]) -> str:
    """Blank guarded place words without changing the surrounding offsets."""
    return places.sub(
        lambda m: " " * len(m[0]) if is_proper_name(text, m.span()) else m[0],
        text,
    )


def guards_operand(
    text: str, operand: str | None, places: re.Pattern[str]
) -> bool:
    """Check whether a planner operand points only to guarded words."""
    if not operand or operand.casefold() not in text.casefold():
        return False
    names = {m[0].casefold() for m in places.finditer(operand)}
    foreign = {m[0].casefold() for m in _FOREIGN_WORD.finditer(operand)}
    masked = mask_proper_names(
        mask_historical_places(text, places), places
    ).casefold()
    overseas_areas = {name.casefold() for name in foreign_areas(text)}
    return bool(names or foreign) and not (
        any(name in masked for name in names) or foreign & overseas_areas
    )


def foreign_areas(text: str) -> tuple[str, ...]:
    """Find foreign areas in text with quoted titles already masked."""
    return unique_labels(
        m[0] for m in _FOREIGN_WORD.finditer(text) if _is_foreign_place(m)
    )


def _is_foreign_place(match: re.Match[str]) -> bool:
    return not (
        _ERA_SUFFIX.match(match.string, match.end())
        or is_proper_name(match.string, match.span())
    )


def foreign_starts_at(text: str, start: int = 0) -> bool:
    match = _FOREIGN_WORD.match(text, start)
    return bool(match and _is_foreign_place(match))


def without_foreign_places(text: str) -> str:
    return _FOREIGN_WORD.sub(
        lambda match: " " if _is_foreign_place(match) else match[0], text
    )


def unique_labels(labels: Iterable[str]) -> tuple[str, ...]:
    folded = {}
    for label in labels:
        folded.setdefault(label.casefold(), label)
    return tuple(folded.values())


_RESTRICT = (
    r"(?:只[限看查找要]|[僅仅](?:限|看|查|要)|限[於于]|放[寬宽][^,，。！？?!;；:]{0,8}(?:到|至))\s*(?:在|於|于)?\s*"
    r"|\b(?:only(?:\s+(?:show|include|use|in|from|within))?"
    r"|(?:restrict|limit|narrow)(?:\s+[\w-]+){0,6}?\s+to)"
    r"\s+(?:the\s+)?"
)
_NEGATED_RESTRICTION = re.compile(
    r"不\s*(?:[只僅仅限]|一定要|要限)|"
    r"\b(?:not|never|don['’]t|without)\b",
    re.I,
)
# Commas can enclose parentheticals inside the same negated clause.
_RESTRICTION_CLAUSE = re.compile(
    r"[.。！？?!;；:]|\b(?:but|however|instead)\b|但是|但|而是", re.I
)
_WAIVE_AREA = re.compile(
    r"不限(?:地[區区點点]|範圍|范围)|\bany\s+(?:county|area|region)\b",
    re.I,
)


def waives_area(text: str) -> bool:
    return bool(_WAIVE_AREA.search(text))


def positive_area_mention(text: str, name: str) -> bool:
    if waives_area(text):
        return False
    return any(
        not _NEGATED_RESTRICTION.search(clause, 0, match.end())
        for clause in _RESTRICTION_CLAUSE.split(text)
        for match in re.finditer(re.escape(name), clause, re.I)
    )


def decided_area_role(
    text: str, decision: PlaceDecision, key: str | None, distance: bool
):
    name = decision.text or ""
    if decision.reference != "unresolved" and restricts_place(text, (name,)):
        return "area"
    if decision.role != "area" or positive_distance(
        text, decision.reference, distance
    ):
        return decision.role
    # A region or unique township can ground an area selected by the planner.
    kind, _, code = (key or "").partition(":")
    if (
        decision.reference == "named"
        and (kind == "region" or kind == "county" and len(code) == 8)
        and positive_area_mention(text, name)
    ):
        return "area"
    return "preference"


def restricts_place(text: str, names: Iterable[str]) -> bool:
    """Match positive restriction wording adjacent to a stated place."""
    operand = "|".join(
        rf"(?<!\w){re.escape(name)}(?!\w)"
        if name.isascii()
        else re.escape(name)
        for name in names
        if name
    )
    if not operand or _WAIVE_AREA.search(text):
        return False
    pattern = rf"(?:{_RESTRICT})(?:{operand})|(?:{operand})\s+only\s*$"
    return any(
        not _NEGATED_RESTRICTION.search(clause, 0, match.end())
        for clause in _RESTRICTION_CLAUSE.split(text)
        for match in re.finditer(pattern, clause, re.I)
    )


def positive_distance(text, reference, distance):
    spatial_operand = distance or (
        reference in {"previous", "record"}
        and re.search(r"\b(?:near|around|within)\b|附近|周[邊边]", text, re.I)
    )
    return bool(spatial_operand and not _NEGATED_RESTRICTION.search(text))
