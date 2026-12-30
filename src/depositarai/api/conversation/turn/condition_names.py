"""Read named conditions, their values and requests to keep or lift them."""

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from typing import Literal

from depositarai.api.conversation.dates.calendar_cache import _memoize_for_turn
from depositarai.api.conversation.dates.calendar_masking import DATE_CLAUSE
from depositarai.api.conversation.format_wording import (
    _EXTENSION_WORD,
    _FORMAT_SCOPE,
    _OR,
    _PREVIOUS_GROUP,
    _TIME_SCOPE,
    FORMAT_WORD,
    mask_spans,
)
from depositarai.api.conversation.places.romanizations import (
    PLAIN_PUNCTUATION,
)
from depositarai.catalog.choices import CHOICES, CatalogField
from depositarai.catalog.names import language_names, one_of
from depositarai.catalog.policy import INFERRED_LANGUAGES
from depositarai.catalog.search_terms import word_edges

from .file_polarity import _LIST
from .wording import (
    _CANCEL,
    _KEEP,
    _LINK,
    _NEGATED,
    _REST,
    is_connecting,
    refusal,
)

_LIMIT = (
    r"(?:限制|[條条]件|[範范][圍围]|[篩筛][選选]|要求|"
    r"\b(?:limit(?:ation)?s?|restrictions?|filters?|conditions?|"
    r"requirements?|preferences?|range)\b)"
)
_WHOLE = (
    r"(?:全(?:[臺台][灣湾]?(?![語语])|[國国島岛])|\b(?:nation|island|country)-?wide\b"
    r"|\b(?:all|whole|entire|across|throughout)\s+(?:(?:of|over|the)\s+)*"
    r"(?:taiwan|country|island)\b)"
)
# 所有年份 lifts a limit by itself; 所有條件 needs 取消.
_ALL_OF = (
    rf"(?:所有|全部|\ball\b)(?=\s*(?:的\s*)?(?:{_TIME_SCOPE}|{_FORMAT_SCOPE}))"
)
_BOTH_SIDES = rf"不限制?|不拘|不[設设]限|[隨随][便意]|{_CANCEL}"
_LIFT_BEFORE = (
    rf"(?:{_BOTH_SIDES}|不[管論论分]|[無无][論论]|任[何意]|{_ALL_OF}|{_WHOLE}"
    rf"|(?:[沒没]有|不[要用需]要?(?!\s*(?:{_CANCEL})))"
    rf"(?=[^,;。]{{0,12}}{_LIMIT})"
    r"|\b(?:clear|remove|drop|lift|reset|any|whatever|whichever|anytime"
    r"|anywhere|no\s+particular|regardless\s+of|don['’]t\s+care)\b"
    rf"|\b(?:no|without)\b(?=[\w\s/-]{{0,30}}{_LIMIT}))"
)
_LIFT_AFTER = (
    rf"(?:都?\s*(?:{_BOTH_SIDES})|都(?:可以?|行|好)|皆可|[無无]所[謂谓]|[沒没]差|不重要|不[管論论]"
    rf"|不[要用需必]要?\s*{_LIMIT}"
    r"|\bdoes(?:n['’]t|\s+not)\s+matter\b)"
)
# An area noun belongs to the name before it: 宜蘭地區, 南部任何地區.
# Then 不限 may keep the region or lift it, but 都可以 keeps it.
_AFTER_NAME = re.compile(
    r"(?:\s*(?:任[何意])?(?:地[區区]|[區区]域|[縣县]?市|(?:area|region)s?\b))?\s*"
    rf"(?P<lift>(?!都[可行好]|皆){_LIFT_AFTER}(?!\w))?",
    re.I,
)
_EVERY = (
    rf"(?:(?:所有|全部|任何|一切|\b(?:all|any|every)\b)\s*+(?:的\s*+)?{_LIMIT}"
    r"|\beverything\b)"
)
# 限制都取消 lifts every limit, but 格式限制都取消 lifts only one.
_EACH = rf"(?:{_LIMIT}\s*(?:全部|全都|都)|\bno\s+{_LIMIT})"


def _phrase(text: str):
    """Match a text of the choices. In English it can be a plural."""
    words = r"[\s-]+".join(map(re.escape, re.split(r"[\s-]+", text)))
    if not text.isascii():
        return words
    return rf"(?<![a-z0-9_]){words}s?(?![a-z0-9_])"


LimitField = Literal[
    "time", "formats", "extensions", "place", CatalogField, "all"
]
_NAMES: dict[LimitField, str] = {
    **{
        choice.name: "|".join(map(_phrase, (*choice.aliases, *choice.label)))
        for choice in CHOICES
    },
    "time": rf"(?:{_TIME_SCOPE}|什[麼么][時时][候间間]|哪一?年"
    r"|\b(?:periods?|anytime)\b)",
    "formats": _FORMAT_SCOPE,
    "extensions": _EXTENSION_WORD,
    "place": rf"(?:{_WHOLE}|不限[範范][圍围]|(?<!\w)[範范][圍围](?=不限)"
    r"|地[區区點点方]|[區区]域|[縣县]市|哪[裡里兒儿]"
    r"|\b(?:areas?|regions?|locations?|places?|count(?:y|ies)|anywhere)\b)",
    "all": _EVERY,
}


_NAME = "|".join([*_NAMES.values(), _EACH])
_ITEM = rf"(?:{_NAME}|{_LIMIT}|{_LINK})"
# 任何 and 什麼 govern what follows: 中部地區任何年份 keeps the place.
_GOVERNS = rf"(?:什[麼么]|哪|任[何意]|{_ALL_OF}|\b(?:any|what|which))"
_GOVERNED = rf"\s*+{_ITEM}?(?:(?!{_GOVERNS}){_ITEM}\s*+)*+"
# The second 不限 of 不限格式和不限年份 belongs to the name behind it.
_COMMAND = (
    rf"(?:{_LIFT_BEFORE}\s*+)++{_GOVERNED}"
    rf"(?:(?!(?:{_BOTH_SIDES})\s*(?:{_NAME})){_LIFT_AFTER})*+"
)
_LIFT_RUN = re.compile(
    rf"{_COMMAND}"
    rf"(?!\d)(?=$|[^\w\s]|[^\x00-\x7f]|(?<![\x00-\x7f])|(?<=\s)"
    rf"(?:(?:for|in|of|from|with|but|except)\b|{_LIFT_BEFORE}))"
    rf"|{_WHOLE}|(?P<open>{_COMMAND})"
    rf"|(?P<names>(?:(?!{_ALL_OF}){_LINK}){{0,4}}(?:{_NAME}){_GOVERNED})"
    rf"(?P<after>{_LIFT_AFTER}++)?",
    re.I,
)
_EDGE = r"(?:\s|[的了和跟與与及、請请]|\b(?:the|and|or|please|on|is|are)\b)+"
_EDGES = re.compile(rf"^{_EDGE}|(?<!\s){_EDGE}$", re.I)


_AND = r"(?:以及|[並并]且?|而且?)"
_KEPT_RUN = re.compile(
    rf"(?>{_KEEP}|{_PREVIOUS_GROUP}|{_REST}|{_ITEM}|{_AND}|都|皆|就好){{1,24}}"
    rf"(?=\s*(?:$|[,;、。!?]|\.(?!\w)|{_AND})|(?<=\s)(?:but|for|with)\b)",
    re.I,
)
_CANCELS = re.compile(rf"{_CANCEL}|\b(?:clear|remove|drop|lift)\b", re.I)


_EVERY_LIMIT = re.compile(
    r"(?<!\w)(?:其[他它餘余])?(?:全?都|全部)不限制?(?!\w)"
)
_LIFTED_VALUE = re.compile(
    rf"(?:[請请]|please\b)?\s*(?:{_CANCEL}|\b(?:clear|remove|drop|lift)\b)"
    rf"(?:\s|的|\bthe\b)*+(?:{_TIME_SCOPE})?(?:\s|的)*+{_LIMIT}?\s*",
    re.I,
)


# 取消格式排除 lifts one half of a file limit, which no role can say.
_HALF = r"(?:排除|包含|\bexclu\w+|\binclu\w+|\brequired\b)"
# 清除格式「PDF」 lifts one value.
_PART_OF_LIMIT = re.compile(
    rf"\s*+(?:{_HALF}|(?:[「『“\"]\s*+)?(?:{FORMAT_WORD.pattern}))", re.I
)
_UNKNOWN_LIMIT = re.compile(
    rf"(?:{_CANCEL})[^\s,;。]{{1,12}}?{_LIMIT}"
    rf"|\b(?:clear|remove|drop|lift)\s+(?:\w+\s+){{1,3}}?{_LIMIT}"
    rf"|(?:{_CANCEL}|\b(?:clear|remove|drop|lift)\b)"
    r"(?=[^,;。]{0,24}(?:格式|副[檔档]名|\b(?:formats?|extensions?)\b))"
    rf"[^,;。]{{0,16}}?{_HALF}(?:\s*(?:的?格式|副[檔档]名|formats?|extensions?))?"
    rf"|(?:{_CANCEL})[^\s,;。a-z]{{0,6}}{_HALF}(?=\s*(?:$|[,;。!?]))"
    # 只保留實驗區東南角內的測點 names an area that no reader knows.
    r"|只(?:保留|要|看|限)[^\s,;。]{2,20}?[內内](?=的|\s*(?:$|[,;。!?]))",
    re.I,
)


def lifts_value(clause: str):
    """Whether the words around a value take that value away."""
    return bool(_LIFTED_VALUE.fullmatch(clause.strip(" .!?。")))


def lifted_fields(
    query: str, places: Iterable[tuple[int, int]] = ()
) -> Iterator[tuple[tuple[int, int], LimitField]]:
    """Yield each span that lifts limits, with every field it names."""
    # The words of a named place lift nothing: 南部地區不限年份 is any year.
    for start, end in places:
        after = _AFTER_NAME.match(query, end)
        if after and after["lift"]:
            yield after.span("lift"), "place"
        end = after.end() if after else end
        query = query[:start] + "," * (end - start) + query[end:]
    for match in _EVERY_LIMIT.finditer(query):
        yield match.span(), "all"
    for run in _lift_runs(query):
        text = _EDGES.sub("", run[0])
        start = query.index(text, run.start())
        half = _PART_OF_LIMIT.match(query, run.end())
        if not half and not _negated(query[:start]):
            for field in _named_fields(text):
                yield (start, start + len(text)), field


def kept_fields(query: str) -> Iterator[tuple[tuple[int, int], LimitField]]:
    """Yield each span that keeps limits in force: 年份照舊, 其他不變."""
    for run in [*_KEPT_RUN.finditer(query), *_lift_runs(query)]:
        text = _EDGES.sub("", run[0])
        start = query.index(text, run.start())
        # 不取消格式限制 keeps a limit too.
        command = _CANCELS.search(text) or re.search(_KEEP, text, re.I)
        if not command or _negated(query[:start]) != bool(
            _CANCELS.search(text)
        ):
            continue
        # Without a name, the words must be a clause: 水質保留 keeps nothing.
        before = query[: run.start()].rstrip()
        named = _named_fields(text)
        if (
            named
            or re.search(rf"{_REST}|{_LIMIT}", text, re.I)
            or not before
            or DATE_CLAUSE.match(before[-1])
        ):
            for field in named or ["all"]:
                yield (start, start + len(text)), field


@_memoize_for_turn
def _lift_runs(query: str):
    # Consume names without a command once, even when nothing is lifted.
    return tuple(
        run
        for run in _LIFT_RUN.finditer(query)
        if not run["open"] and (not run["names"] or run["after"])
    )


def _negated(before: str):
    match = _NEGATED.search(before)
    return bool(match and match["not"])


def _named_fields(text: str) -> list[LimitField]:
    """Name each limit in a run; "no limits" alone names every one."""
    named: list[LimitField] = [
        field
        for field, scope in _NAMES.items()
        if re.search(scope, text, re.I)
    ]
    if not named and re.search(_EACH, text, re.I):
        named.append("all")
    return named


def unknown_limits(query: str):
    """Find lifted limits on something that no other reader knows."""
    for match in _UNKNOWN_LIMIT.finditer(query):
        if not _negated(query[: match.start()]):
            yield match.span()


# A bare name can set only an inferred language. A dataset phrase can
# also name an unsupported language, which reaches a notice.
LANGUAGES = language_names()
_LANGUAGE_NAMES = {
    word: values
    for names in LANGUAGES.values()
    for word, values in names.items()
}
_LANGUAGE_CODES = {
    code: re.compile(
        one_of(w for w, codes in _LANGUAGE_NAMES.items() if codes == (code,)),
        re.I,
    )
    for code in INFERRED_LANGUAGES
}
_LANGUAGE_NAME = re.compile(
    "|".join(word_edges(word, re.escape(word)) for word in _LANGUAGE_NAMES)
    or "(?!)",
    re.I,
)
_PREFIX = one_of(LANGUAGES["prefix"])
_WRITING = one_of(LANGUAGES["writing"])
_LABEL = one_of(LANGUAGES["label"])
# The catalog can't tell which datasets are in these.
_WITHOUT_CODE = re.compile(
    one_of(word for word, codes in _LANGUAGE_NAMES.items() if not codes), re.I
)


def _choice(name: str):
    """One language, or several as in 中文或英文 and "English or Chinese"."""
    return rf"{name}(?:\s*(?:{_OR.pattern})\s*(?:in\s+)?{name})*"


def _listed(name: str):
    """Several can also be joined by 和 or "and".

    A comma can start something else, as in 不要中文，英文資料.
    """
    return rf"{name}(?:(?!\s*,){_LIST.pattern}{name})*"


def _open_list(name: str):
    """A list that a subject can follow, as in "in English or Chinese, tea".

    "In English and Chinese medicine" names only one language.
    """
    return rf"(?:{_listed(name)}(?=\s*(?:[^\w\s-]|$))|{_choice(name)})"


_LANGUAGE_LABELS = _open_list(rf"(?:{_PREFIX}|{_WRITING}|{_LABEL})")
_HAN_LANGUAGES = _listed(
    one_of(
        word
        for word in _LANGUAGE_NAMES
        if not word.isascii() and word not in LANGUAGES["standalone"]
    )
    + "(?:版本?)?"
)
_EN_LANGUAGE = one_of(filter(str.isascii, _LANGUAGE_NAMES))
_LANGUAGE_CONDITION = re.compile(
    rf"{_HAN_LANGUAGES}的?\s*"
    r"(?:資料集|资料集|資料|资料|數據|数据)"
    rf"|(?:語言|语言)(?:是|為|为|要|限|限定)?\s*{_LANGUAGE_LABELS}"
    rf"|(?:以|用)({_PREFIX}|{_WRITING})(?:撰寫|撰写|寫成|写成|書寫|描述|呈現)"
    rf"|\b{_listed(rf'{_EN_LANGUAGE}(?:-language)?')}\s+"
    r"(?:datasets?|data|metadata)\b"
    r"|\b(?:datasets?|data)\s+(?:written\s+)?in\s+"
    rf"{_open_list(_EN_LANGUAGE)}\b",
    re.IGNORECASE,
)
_DATASET_LANGUAGE_PREFIX = re.compile(
    r"^(?P<request>(?:請|请)?\s*(?:幫我|帮我)?\s*(?:我?想\s*)?"
    r"(?:查找|搜尋|搜索|找)\s*)?"
    rf"(?P<language>{_choice(_PREFIX)})的\s*(?![或和及與与且、])(?=\S)"
    r"(?(request)|(?=[^,;。!?]*[資资]料))"
)


def _language_codes(query: str, start: int, end: int):
    return tuple(
        code
        for code, name in _LANGUAGE_CODES.items()
        if name.search(query, start, end)
    )


def _standalone_language(query: str):
    """Read "English only" but leave requests about the reply alone."""
    for name in _LANGUAGE_CODES.values():
        if not (match := name.search(query)):
            continue
        before, after = query[: match.start()], query[match.end() :]
        if re.search(r"用\s*$", before):
            continue
        if re.search(r"\bin\s*$", before, re.I) and not re.search(
            r"\bonly\b", query, re.I
        ):
            continue
        if is_connecting(before) and is_connecting(after):
            yield match.span(), _language_codes(query, *match.span())


def language_words(query: str):
    """Find each language name, which can also belong to the subject.

    English alone would hide the datasets of "English or Japanese". So a list
    with a language that has no code is one condition that no filter can hold.
    If the message names one of the languages again, or refuses each known one,
    the names stand for themselves.
    """
    lists = [
        [
            (n.span(), _language_codes(query, *n.span()) or (n[0].lower(),))
            for n in names
        ]
        for names in _language_lists(query)
    ]
    named = Counter(code for names in lists for _, c in names for code in c)
    for names in lists:
        known = [n for n in names if _LANGUAGE_CODES.keys() >= {*n[1]}]
        once = all(named[code] == 1 for _, codes in names for code in codes)
        refused = all(refusal(query[:a], query[b:]) for (a, b), _ in known)
        if len(known) < len(names) and once and not refused:
            yield (names[0][0][0], names[-1][0][1]), ()
        else:
            yield from known


def _language_lists(query: str):
    """Keep the names together that a list joins, as in A, B or C.

    A comma alone can start something else, as in 不要中文，英文資料.
    """
    lists: list[list[re.Match[str]]] = []
    for name in reversed([*_LANGUAGE_NAME.finditer(query)]):
        behind = lists[-1] if lists else [name]
        between = query[name.end() : behind[0].start()].removeprefix("版")
        comma = between.strip() == ","
        if _LIST.fullmatch(between) and (
            not comma or (len(behind) > 1 and name[0].isascii())
        ):
            behind.insert(0, name)
        else:
            lists.append([name])
    return reversed(lists)


def is_language_name(text: str):
    return any(name.fullmatch(text) for name in _LANGUAGE_CODES.values())


def language_values(query: str, conditions: Iterable[tuple[int, int]]):
    """Yield each dataset language with the code that the catalog uses."""
    prefix = _DATASET_LANGUAGE_PREFIX.match(query)
    spans = [match.span() for match in _LANGUAGE_CONDITION.finditer(query)]
    if prefix and not _LANGUAGE_CONDITION.match(
        query, prefix.start("language")
    ):
        spans.insert(0, prefix.span("language"))
    if not spans:
        yield from _standalone_language(mask_spans(query, conditions))
        return
    for start, end in spans:
        codes = _language_codes(query, start, end)
        # English alone would hide the datasets of "English or Japanese".
        if _WITHOUT_CODE.search(query, start, end):
            codes = ()
        yield (start, end), codes


_CHOICE_WORDS: list[tuple[str, CatalogField, tuple[str, ...]]] = [
    (word, choice.name, values)
    for choice in CHOICES
    for word, values in choice.words.items()
]
# The longest one wins, so CC BY-NC-SA is not CC BY. A name for several values
# comes last, so 創用 CC BY is not 創用 CC.
_CHOICE_WORDS.sort(key=lambda item: (len(item[2]) > 1, -len(item[0])))
# People also leave out CC, and then only a hyphen shows a licence.
_CC_BY = (
    r"(?:(?:(?:創用\s*|Creative[\s-]+Commons[\s-]+)?CC"
    r"|Creative[\s-]+Commons)[\s-]*"
    r"|(?=BY-(?:NC|ND|SA)(?![a-z0-9_])))BY"
)
_CHOICE_WORD = re.compile(
    "|".join(
        f"({_phrase(word)})".replace(r"CC[\s-]+BY", _CC_BY)
        for word, *_ in _CHOICE_WORDS
    )
    or "(?!)",
    re.I,
)


# In "5 cc by mouth", cc is a unit. In "2019 CC BY photos", it is not.
_CUBIC = re.compile(
    r"(?<=\d)\s*(?:cc|CC)\s+by\b(?!-(?i:nc|nd|sa)\b|\s+\d\.\d)"
)


def choice_words(query: str):
    """Yield each phrase that names values of a choice."""
    query = query.translate(PLAIN_PUNCTUATION)
    query = _CUBIC.sub(lambda match: " " * len(match[0]), query)
    for match in _CHOICE_WORD.finditer(query):
        for found, (_, name, values) in zip(match.groups(), _CHOICE_WORDS):
            if found:
                yield match.span(), name, values


def names_choice(text: str, name: CatalogField):
    """Whether a text names this choice, as in 授權, or one of its values."""
    return bool(re.search(_NAMES[name], text, re.I)) or any(
        found == name for _, found, _ in choice_words(text)
    )
