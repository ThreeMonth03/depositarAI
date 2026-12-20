"""Recognize place words that form part of a longer proper name."""

import re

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
    r"[號号][貨货]輪|[商產产]品名|牌|[蛙蝶魚鱼貝贝蜥鰍鳅])"
    r"(?![類类]))"
)
_ENGLISH_NAME = re.compile(
    r"\s+(?:cultivar|variety|line)\b"
    r"|\s+(?:[a-z][a-z'-]*\s+){1,4}"
    r"(?:cultivar|variety|line|vessel|freighter|ferry|ship|species|"
    r"frog|moth|loach|butterfly|lizard|brand(?:ed)?|product|"
    r"inc|ltd|laboratories|university|association|foundation|cooperative)\b",
    re.I,
)
_ENGLISH_INSTITUTION = re.compile(
    r"\s+(?:University|Association|Foundation|Airlines|Government)\b"
    r"|\s+(?:[A-Z][a-z]+\s+){1,2}Survey\b"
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

_LITERAL_NAME_PREFIX = re.compile(
    r"(?:(?<!不)包含|[寫写]到|提到|"
    r"\b(?:contains?|mentions?|m\.?v\.?|s\.?s\.?|hms|"
    r"cultivars?|species|brands?))\s*$",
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
    if _LITERAL_NAME_PREFIX.search(text, 0, start):
        return True
    if _GENERIC_MODIFIER.match(text, end) or generic_institution(text, end):
        return False
    return bool(
        _NUMBERED_NAME.match(text, end)
        or _CHINESE_NAME.match(text, end)
        or _ENGLISH_NAME.match(text, end)
        or _ENGLISH_INSTITUTION.match(text, end)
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
