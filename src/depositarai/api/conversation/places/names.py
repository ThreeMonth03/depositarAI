"""Recognize place words that form part of a longer proper name."""

import re
from collections.abc import Iterable
from functools import lru_cache

from depositarai.api.conversation.dates.calendar_masking import (
    FULL_STOP,
    mask_parenthetical_breaks,
)
from depositarai.catalog.names import one_of, territories
from depositarai.catalog.regions import PLACE_NAMES
from depositarai.catalog.spatial import areas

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
    r"\s+(?:University|Association|Foundation|Airlines|(?i:government))\b"
    r"|\s+(?:[A-Z][a-z-]+\s+){1,2}(?:Survey\b|\d+\b)"
)
_GENERIC_MODIFIER = re.compile(
    r"\s*(?:各|附近|[鄰邻]近|周[邊边]|外海|沿[岸海]|[產产]|"
    r"(?i:(?:local|nearby|area|regional|public|private|coast(?:al)?|"
    r"shore|offshore|hills|county|city|wild|marine|terrestrial|freshwater)\b))"
)
_GENERIC_INSTITUTION = re.compile(
    r"\s*(?:大[學学]|[學学]校|研究所|[圖图][書书][館馆]|"
    r"(?i:universit(?:y|ies)|colleges?|schools?|libraries|institutes?)\b)"
)
# Country labels also occur as temporal qualifiers.
_ERA_SUFFIX = re.compile(
    r"\s*(?:[時时][代期]|(?:[統统]治|殖民|[佔占][領领]|[佔占]?[據据]|[協协]防|保[護护][國国])"
    r"[^,，。;；!?！？]{0,12}[時时]期)"
    r"|[ -]+(?:(?:colonial|occupation)\s+)?(?:era|period)\b"
    r"|['’]s\s+(?:rule|occupation)\b",
    re.I,
)


_TERRITORIES = set(territories())
_ENGLISH_TERRITORIES = {name for name in _TERRITORIES if name[0].isascii()}
# These words can end within a foreign name of two characters: 臺中國小 is not
# about 中國, nor 沿海地區 about 海地. But 臺灣和美國 and 南澳洲 name no town.
_WORDS_BEFORE = {
    *PLACE_NAMES["names"],
    *(name[:-1] for name, _ in areas().values() if len(name) == 3),
    *("沿海", "近海", "外海", "國中"),
} - {"和美", "南澳", *_TERRITORIES}
_TOWNS_IN_PING = "".join(n[0] for n in _WORDS_BEFORE if n[1:] == "平")
# Two other words can meet in the characters of a place: 東海地區, 相關島嶼
# and 平台中的資料. In 想看海地區劃圖, no sea ends before 地. In 太平台中線,
# 平 ends a town.
_ACROSS_WORDS = (
    r"(?<=[東东南北內内濱滨臨临])海地(?=[區区形帶带])"
    r"|(?<=[相有])[關关][島岛](?=[嶼屿])"
    rf"|(?<=平)(?<![{_TOWNS_IN_PING}]平)[台臺]中(?!市)"
)
_FOREIGN_WORD = re.compile(
    rf"(?<!\w){one_of(_ENGLISH_TERRITORIES)}(?!\w)"
    # 琉球 is abroad, and 琉球鄉 a township in Taiwan.
    rf"|(?!琉球[鄉乡]|{_ACROSS_WORDS})"
    rf"{one_of(_TERRITORIES - _ENGLISH_TERRITORIES)}",
    re.I,
)

# Capitalization is evidence for an otherwise unknown English toponym only
# when it is the object of a locative or immediately qualifies a coast.
LOCATIVE = r"(?i:\b(?:near|around|off|along|within|across|in)\s+(?:the\s+)?)"
EXPLICIT_LOCATION = re.compile(
    r"(?i:\bfrom\s+(?:the\s+)?)"
    r"(?P<coastal>[A-Z][a-z-]+(?:\s+[A-Z][a-z-]+){0,2})"
    r"(?=\s+(?i:coasts?|shores?|beaches)\b)|"
    + LOCATIVE
    + r"(?P<name>[A-Z][a-z-]+(?:\s+[A-Z][a-z-]+){0,2})"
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


def mask_across_words(text: str) -> str:
    return re.sub(_ACROSS_WORDS, lambda m: " " * len(m[0]), text)


_LITERAL_NAME_PREFIX = re.compile(
    r"(?:(?<!不)包含|[寫写]到|提到|"
    r"\b(?:contains?|mentions?|m\.?v\b\.?|s\.?s\b\.?|hms\b|"
    r"(?:vessel|freighter|ferry|ship|cultivars?|species|brands?)\b))\s*$",
    re.I,
)
# Longer than each word above, without the spaces after it.
_LITERAL_NAME_PREFIX_CHARS = 16


# A place can begin the name of a feature: 雲林溪流域 is one basin. 溪流, 河川
# and 山區 are generic words.
_FEATURE_SUFFIX = re.compile(
    r"河(?!川)|溪(?!流(?!域))|山(?![區区])|公[園园]|[車车測测]?站|"
    r"港|盆地|[縱纵]谷|(?:立)?[動动]物[園园]|捷[運运](?:路[網网])?|"
    r"(?:[監监][測测]|[觀观][測测])[網网]"
    r"|\s+(?:River|Creek|Mountain|Park|Station|Network)\b"
)
# "Yilan County river levels" are the levels of every river in the county.
_ENGLISH_FEATURE = re.compile(
    r"\s+(?:harbou?r|basin|zoo|river|creek|metro(?: network)?|mrt)\b", re.I
)
_ADMINISTRATIVE_NAME = re.compile(
    r"[市縣县鄉乡鎮镇區区]$|\s+(?:city|county|district|township)$", re.I
)
# After a full administrative name these begin generic words: 花蓮縣山崩.
_GENERIC_START = re.compile(r"山[崩坡洪]|河[濱滨道岸床堤]")


def generic_institution(text: str, start: int) -> bool:
    return bool(_GENERIC_INSTITUTION.match(text, start))


def is_proper_name(text: str, span: tuple[int, int]) -> bool:
    """Check for a cultivar, vessel or other name around a place span."""
    start, end = span
    word = start
    while word and text[word - 1].isspace():
        word -= 1
    # Each place of a long record needs only the word before it.
    word = max(0, word - _LITERAL_NAME_PREFIX_CHARS)
    return bool(
        _LITERAL_NAME_PREFIX.search(text, word, start)
        or has_name_suffix(text, end)
    )


def has_name_suffix(text: str, end: int) -> bool:
    """A name can continue beyond a place, as in a university's name."""
    if _ENGLISH_INSTITUTION.match(text, end):
        return True
    if _GENERIC_MODIFIER.match(text, end) or generic_institution(text, end):
        return False
    return bool(
        _NUMBERED_NAME.match(text, end)
        or _CHINESE_NAME.match(text, end)
        or _ENGLISH_NAME.match(text, end)
    )


def names_feature(text: str, span: tuple[int, int]) -> bool:
    """Whether the place begins the name of a river, a station or a park."""
    start, end = span
    if is_proper_name(text, span):
        return True
    full = _ADMINISTRATIVE_NAME.search(text, start, end)
    if full and _GENERIC_START.match(text, end):
        return False
    return feature_suffix(text, span) is not None


def feature_suffix(text: str, span: tuple[int, int]):
    start, end = span
    if suffix := _FEATURE_SUFFIX.match(text, end):
        return suffix
    if not _ADMINISTRATIVE_NAME.search(text, start, end):
        return _ENGLISH_FEATURE.match(text, end)
    return None


def foreign_areas(text: str) -> tuple[str, ...]:
    """Find foreign areas in text with quoted titles already masked."""
    names, last, position = [], 0, 0
    while match := _FOREIGN_WORD.search(text, position):
        position = match.end()
        if _is_foreign_place(match, last):
            names.append(match[0])
            last = position
        elif _within_other_words(match, last):
            # 台北韓國 has no 北韓, but it has 韓國.
            position = match.start() + 1
    return unique_labels(names)


def _within_other_words(match: re.Match[str], last: int) -> bool:
    text, (start, end) = match.string, match.span()
    # A longer name is no accident: 有關西班牙 isn't about 關西. And if a word
    # ends here, no other goes on: 台中寮國 isn't about 中寮.
    if end - start > 2 or text[max(0, start - 2) : start] in _WORDS_BEFORE:
        return False
    # 美國中國 has no 國中, because 美國 is a name.
    before = max(last, start - 1)
    return not _WORDS_BEFORE.isdisjoint(
        (text[before : start + 1], text[before:end])
    )


def _is_foreign_place(match: re.Match[str], last: int = 0) -> bool:
    return not (
        _within_other_words(match, last)
        or _ERA_SUFFIX.match(match.string, match.end())
        or is_proper_name(match.string, match.span())
    )


def foreign_starts_at(text: str, start: int = 0) -> bool:
    match = _FOREIGN_WORD.match(text, start)
    return bool(match and _is_foreign_place(match))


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
    rf"{FULL_STOP}|[。！？?!;；:]|\b(?:however|instead)\b|而是",
    re.I,
)
_WAIVE_AREA = re.compile(
    r"不限(?:地[區区點点]|範圍|范围)|\bany\s+(?:county|area|region)\b",
    re.I,
)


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
    # A comma can end the restriction without ending the scope of "not".
    suffix = r"\s+only(?=\s*(?:[)）]\s*)?(?:$|[,，]|\band\b))"
    pattern = rf"(?:{_RESTRICT})(?:{operand})|(?:{operand}){suffix}"
    text = mask_parenthetical_breaks(text, _RESTRICTION_CLAUSE)
    return any(
        not _NEGATED_RESTRICTION.search(clause, 0, match.end())
        for clause in _RESTRICTION_CLAUSE.split(text)
        for match in re.finditer(pattern, clause, re.I)
    )
