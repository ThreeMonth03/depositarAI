"""Validate written catalog operands against the conditions ready to search."""

from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
import re
import unicodedata

from search.catalog.policy import CATALOG_FIELDS

from .calendar import without_titles


# Resolve a synonym only to an actual, unambiguous catalog value.
ALIASES = {
    "language": (
        ("英文", "英語", "英语", "english", "en"),
        (
            "中文",
            "華語",
            "华语",
            "漢語",
            "汉语",
            "chinese",
            "mandarin",
            "zh",
            "zh_tw",
            "zh-tw",
        ),
        ("日文", "日語", "日语", "japanese", "ja"),
        ("荷蘭文", "荷蘭語", "荷兰语", "dutch", "nl"),
    ),
    "data_type": (
        ("影像", "image", "images"),
        ("文件", "document", "documents"),
        ("科學資料", "scientific data"),
        ("結構化資料", "structured data"),
    ),
}

_NAMES = {
    "publisher": (
        r"發布者|发布者|出版單位|出版单位|發布機構|发布机构|機關|机关"
        r"|\bpublishers?\b"
    ),
    "data_type": r"資料類型|资料类型|数据类型|類型|类型|\b(?:data )?types?\b",
    "language": r"資料語言|资料语言|数据语言|語言|语言|\blanguages?\b",
}
_FIELD = "(?:" + "|".join(_NAMES.values()) + ")"
_CLAUSE_PUNCTUATION = re.compile(r"[,。.;!?\n]")
_OPERATORS = {
    "exclude": (
        r"(?:排除|剔除|除了|去掉|[別别非]|"
        r"不(?:要|接受|用|是|含)?(?![再限]))\s*(?:包含|只要|採用|采用)?"
        r"|(?<![a-z0-9])(?:exclude|without|except|not)(?![a-z0-9])"
        r"(?:\s+(?:include|including|for)\b)?"
    ),
    "include": (
        r"(?<![非不])只要|僅限|仅限|限定|包含"
        r"|\b(?:only|include)\b"
    ),
    "replace": r"改成|改為|改为|改用|\b(?:switch|change) to\b",
    "add": r"加上|還要|还要|也要|\balso include\b",
    "clear": r"不再限制|不限|不限制|取消|清除|解除|\b(?:clear|any)\b",
}
_OPERATOR = re.compile(
    "|".join(rf"(?P<{name}>{pattern})" for name, pattern in _OPERATORS.items())
)
_ASSIGN = r"[:=]|為|为|是|要|限於|限于|\bis\b"
_VALUE_PREFIX = {
    field: re.compile(rf"(?:{name})\s*(?:{_ASSIGN})?\s*$")
    for field, name in _NAMES.items()
}
_FIELD_PREPOSITION = {
    "publisher": re.compile(r"\bby\s*$|(?:由|取自)\s*$"),
    "data_type": re.compile(r"格式\s*[:=]?\s*$"),
    "language": re.compile(r"\bin\s*$"),
}
_CLAUSE = re.compile(
    rf"{_CLAUSE_PUNCTUATION.pattern}|"
    r"(?:而且|另外|同時|同时|並且|并且|並|并|但|\bbut\b)"
    rf"(?=\s*(?:{_OPERATOR.pattern}|{_FIELD}))"
)
_OR = re.compile(r"或者|或是|或|/|\bor\b")
_LINK = re.compile(
    rf"(?:,\s*)?(?:{_OR.pattern}|以及|及|與|与|和|跟|、|\band\b)(?:\s*,)?"
)
_OPEN_QUOTE = r"[「『“‘\x22']"
_CLOSE_QUOTE = r"[」』”’\x22']"
_VALUE_END = re.compile(
    rf"\s*{_CLOSE_QUOTE}?\s*(?:的\s*)?"
    r"(?:$|(?:資料集?|资料集?|數據|数据|檔案|档案)(?=$|\s|的)"
    r"|版(?=$|\s|的|資料|资料)|-language|\b(?:data|datasets?)\b)"
)
_PUBLISHER_END = re.compile(
    rf"\s*{_CLOSE_QUOTE}?\s*"
    r"(?:所?(?:發布|发布|出版|提供|出品)的|的(?:資料|资料|$)"
    r"|(?:聯合|联合)?(?:編製|编制))"
)
_PUBLISHER_SUFFIX = re.compile(
    rf"\s*{_CLOSE_QUOTE}?\s*所?(?:發布|发布|出版|提供|出品)的"
)
_LANGUAGE_SUFFIX = re.compile(
    r"\s*(?:版(?=$|\s|的|資料|资料|數據|数据)|[語语]的(?:資料|资料))"
)
_OPERAND_PREFIX = re.compile(
    rf"\s*(?:(?:{_FIELD})\s*)?(?:(?:{_ASSIGN})\s*)?"
    rf"(?:由|採用|采用|使用|用|要)?\s*{_OPEN_QUOTE}?\s*"
)
_LOOKUP_PREFIX = re.compile(
    rf"(?:^|找|搜尋|搜索|查詢|用|以|由|\b(?:find|with|in|using)\b)"
    rf"\s*{_OPEN_QUOTE}?\s*$"
)
_LINK_LEFT = re.compile(rf"\s*{_CLOSE_QUOTE}?\s*")
_LINK_RIGHT = re.compile(rf"\s*{_OPEN_QUOTE}?\s*")
_POSTFIX_EXCLUDE = re.compile(
    rf"\s*{_CLOSE_QUOTE}?\s*"
    r"(?:所?(?:發布|发布|出版)的\s*)?"
    r"(?:(?:的\s*)?(?:資料|资料|data)\s*)?"
    r"(?:一律|一概|都|也|則)?\s*"
    r"(?:以外|之外|除外|(?:不算|不要|\bexcluded|\bexcept)(?=\s*(?:$|的)))"
)
_UNKNOWN_LANGUAGE = re.compile(
    r"(?:法|德|西班牙|葡萄牙|阿拉伯|俄|韓|韩|義大利|意大利)(?:文|語|语)"
)


def label_key(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def label_pattern(label):
    # CJK values can touch particles, while Latin aliases need boundaries.
    start = (
        r"(?<![a-z0-9])" if label[0].isascii() and label[0].isalnum() else ""
    )
    end = (
        r"(?![a-z0-9])" if label[-1].isascii() and label[-1].isalnum() else ""
    )
    return re.compile(start + re.escape(label) + end)


_ALIAS_START = re.compile(
    "|".join(
        label_pattern(alias).pattern
        for groups in ALIASES.values()
        for group in groups
        for alias in group
    )
)


@lru_cache(maxsize=32)
def _words(field, labels):
    by_word = {}
    for label in labels:
        by_word.setdefault(label_key(label), set()).add(label)
    for synonyms in ALIASES.get(field, ()):
        matching = set().union(*(by_word.get(word, ()) for word in synonyms))
        for word in synonyms:
            by_word.setdefault(word, matching)
    return by_word


@dataclass(frozen=True)
class Mention:
    field: str
    start: int
    end: int
    labels: set[str]


def _mentions(text, vocabulary):
    matches = [
        Mention(field, match.start(), match.end(), labels)
        for field, words in vocabulary.items()
        for word, labels in words.items()
        if word and word in text
        for match in label_pattern(word).finditer(text)
    ]
    end = 0

    def span(item):
        return item.start, -item.end

    for (start, negative_end), items in groupby(
        sorted(matches, key=span), key=span
    ):
        if start >= end:
            yield from items
            end = -negative_end


def _field_mentions(text):
    return {
        field
        for field, name in _NAMES.items()
        if re.search(
            rf"(?:{name})\s*(?:[:=]|{_OPERATORS['replace']}|"
            rf"{_OPERATORS['add']}|排除|剔除|不要|\bexclude\b)",
            text,
        )
        or re.search(
            rf"(?:{_OPERATORS['clear']})\s*(?:{name})"
            r"(?:的?(?:限制|條件|条件)| filters?)?\s*(?=$|[,。;!?並并])",
            text,
        )
    }


def _cleared_fields(text):
    clear = _OPERATORS["clear"]
    for field, name in _NAMES.items():
        if re.fullmatch(
            rf"(?:請|请|please\s+)?\s*(?:(?:{clear})\s*(?:{name})"
            r"(?:的?(?:限制|條件|条件)| filters?)?"
            rf"|(?:{name})\s*(?:{clear}))\s*",
            text,
        ):
            yield field


def _outside_mentions(text, pattern, mentions):
    return (
        match
        for match in pattern.finditer(text)
        if not any(
            item.start < match.end() and match.start() < item.end
            for item in mentions
        )
    )


def _parts(text, mentions):
    """Split separately written operands while protecting complete labels."""
    start = 0
    alternatives = False
    for link in _outside_mentions(text, _LINK, mentions):
        adjacent = any(
            _LINK_LEFT.fullmatch(text[item.end : link.start()])
            if item.end <= link.start()
            else _LINK_RIGHT.fullmatch(text[link.end() : item.start])
            for item in mentions
        )
        if adjacent:
            yield text[start : link.start()], alternatives
            start = link.end()
            alternatives = bool(_OR.fullmatch(link[0].strip(" ,")))
    yield text[start:], alternatives


def _operation(operators):
    kinds = {item.lastgroup for item in operators}
    if len(kinds) > 1 and kinds - {"include", "replace", "add"}:
        return "ambiguous"
    return next(
        (
            kind
            for kind in ("clear", "exclude", "replace", "add")
            if kind in kinds
        ),
        "include",
    )


def _explicit_operation(text, item, named, operators, previous):
    prefix = text[: item.start].rstrip(" 「『“‘\x22'")
    tail = text[item.end :]
    if named and item.field not in named:
        return None
    if _POSTFIX_EXCLUDE.match(tail):
        return "exclude"
    operation = _operation(operators)
    bounded = (
        _VALUE_END.match(tail)
        or _OPERATOR.match(tail.lstrip())
        or (item.field == "publisher" and _PUBLISHER_END.match(tail))
    )
    if (
        bounded
        and operators
        and _OPERAND_PREFIX.fullmatch(text[operators[-1].end() : item.start])
    ):
        if operation not in {"add", "replace"} or named or previous:
            return operation
    word = text[item.start : item.end]
    if _adjacent_field(item.field, prefix, word, tail, bounded):
        return operation
    if previous and re.fullmatch(r"\s*的(?:資料|资料)", tail):
        if _LOOKUP_PREFIX.search(prefix):
            return "include"
    return None


def _adjacent_field(field, prefix, word, tail, bounded):
    if _VALUE_PREFIX[field].search(prefix) or _FIELD_PREPOSITION[field].search(
        prefix
    ):
        return bool(bounded or tail.startswith(" "))
    if field == "publisher":
        return bool(_PUBLISHER_SUFFIX.match(tail))
    return bool(
        field == "language"
        and (
            _LANGUAGE_SUFFIX.match(tail)
            or (
                word.endswith(("語", "语"))
                and re.fullmatch(r"\s*的(?:資料|资料)", tail)
            )
        )
    )


def _part_operands(text, mentions, named, previous):
    operators = tuple(_outside_mentions(text, _OPERATOR, mentions))
    end = 0
    for item in mentions:
        local = [op for op in operators if end <= op.start() < item.start]
        operation = _explicit_operation(
            text, item, named, local, getattr(previous, item.field)
        )
        if operation:
            yield item.field, operation, item.labels
        end = item.end


def _linked_operands(text, mentions, operation, fields):
    for item in mentions:
        if item.field not in fields:
            continue
        prefix = text[: item.start]
        tail = text[item.end :]
        if _LINK_RIGHT.fullmatch(prefix) and (
            _VALUE_END.match(tail)
            or (item.field == "publisher" and _PUBLISHER_END.match(tail))
        ):
            yield item.field, operation, item.labels


def _read_part(part, vocabulary, previous):
    mentions = tuple(_mentions(part, vocabulary))
    named = _field_mentions(part)
    operands = list(_part_operands(part, mentions, named, previous))
    operands.extend((name, "clear", None) for name in _cleared_fields(part))
    return part, mentions, operands, named


def _list_operands(parts):
    postfix = _list_postfix(parts)
    anchors = [
        (
            index,
            "exclude" if postfix else operands[-1][1],
            {field for field, _, _ in operands},
        )
        for index, (_, _, operands, _) in enumerate(parts)
        if operands
    ]
    for index, (part, mentions, operands, _) in enumerate(parts):
        if operands or not anchors:
            yield (
                [(field, "exclude", labels) for field, _, labels in operands]
                if postfix
                else operands
            )
            continue
        anchor, operation, fields = min(
            anchors, key=lambda item: abs(index - item[0])
        )
        if anchor < index and _OPERATOR.search(parts[anchor][0]):
            fields = CATALOG_FIELDS
        yield list(_linked_operands(part, mentions, operation, fields))


def _list_postfix(parts):
    # A terminal exclusion can qualify a list under one field or operator.
    if len(parts) < 2:
        return False
    last, mentions, operands, _ = parts[-1]
    if len(mentions) != 1 or len(operands) != 1:
        return False
    item = mentions[0]
    if not (
        _LINK_RIGHT.fullmatch(last[: item.start])
        and _POSTFIX_EXCLUDE.match(last[item.end :])
    ):
        return False
    return all(
        len(mentions) == 1
        and mentions[0].field == item.field
        and mentions[0].labels.isdisjoint(item.labels)
        and (index == 0 or _LINK_RIGHT.fullmatch(part[: mentions[0].start]))
        for index, (part, mentions, _, _) in enumerate(parts[:-1])
    )


def _reads_clause(text, vocabulary, previous):
    mentions = tuple(_mentions(text, vocabulary))
    sections = list(_parts(text, mentions))
    parts = [_read_part(part, vocabulary, previous) for part, _ in sections]
    scopes = [
        (operands, alternative)
        for operands, (_, alternative) in zip(_list_operands(parts), sections)
    ]
    named = set().union(*(names for _, _, _, names in parts))
    return scopes, named


def _written_clause(text, vocabulary, previous, *, available):
    scopes, named = _reads_clause(text, vocabulary, previous)
    operands = [item for group, _ in scopes for item in group]
    fields = {field for field, _, _ in operands}
    if not operands:
        if named or available and _unresolved_operand(text):
            return None
        return []
    if named - fields or any(not group for group, _ in scopes):
        return None
    if "除了" in text and any(op == "add" for _, op, _ in operands):
        return None
    if (
        any(alternative for _, alternative in scopes)
        and len(
            {
                (field, "exclude" if op == "exclude" else "include")
                for field, op, _ in operands
            }
        )
        != 1
    ):
        return None
    return operands


def _unresolved_operand(text):
    """Recognize explicit edits even before a catalog value is resolved."""
    for edit in _OPERATOR.finditer(text):
        operand = text[edit.end() :].lstrip()
        if re.search(
            r"(?:發布|发布|出版|提供|出品)的(?:$|資料|资料)", operand
        ):
            return True
        match = _ALIAS_START.match(operand) or _UNKNOWN_LANGUAGE.match(operand)
        if match and (
            _VALUE_END.match(operand, match.end())
            or _LINK.match(operand, match.end())
        ):
            return True
    return False


def _field_satisfies(name, operands, previous, candidate, vocabulary):
    old, new = getattr(previous, name), getattr(candidate, name)
    written = {side: set() for side in ("include", "exclude")}
    operations = {op for op, _ in operands}
    if "clear" in operations:
        return (
            new is None
            and operations == {"clear"}
            and all(
                labels is None or len(labels) == 1 for _, labels in operands
            )
        )
    for op, labels in operands:
        if op == "ambiguous" or len(labels) != 1:
            return False
        side = "exclude" if op == "exclude" else "include"
        written[side].update(labels)
    return _directions_match(written, old, new, operations, vocabulary)


def _directions_match(written, old, new, operations, vocabulary):
    if not written["include"].isdisjoint(written["exclude"]):
        return False
    for side, opposite in (("include", "exclude"), ("exclude", "include")):
        required = written[side]
        before = set(getattr(old, side, ()))
        after = set(getattr(new, side, ()))
        if not required <= after <= vocabulary:
            return False
        if after - before - required or (
            "replace" in operations and after != required
        ):
            return False
        if before - after - written[opposite] and (
            not required or "add" in operations
        ):
            if "replace" not in operations:
                return False
    return True


def _written_edits(query, vocabulary, previous, evidence, *, available):
    """Check explicit edits and unresolved operands with the edit grammar."""
    text = unicodedata.normalize("NFKC", without_titles(query)).casefold()
    mentions = tuple(_mentions(text, vocabulary))
    coordinated = tuple(match.span() for match in _LINK.finditer(text))
    start = 0
    endings = [
        match.span()
        for match in _outside_mentions(text, _CLAUSE, mentions)
        if not any(low <= match.start() < high for low, high in coordinated)
    ]
    for end, next_start in [*endings, (len(text), len(text))]:
        operands = _written_clause(
            label_key(text[start:end]),
            vocabulary,
            previous,
            available=available,
        )
        if operands is None:
            return False
        for name, operation, labels in operands:
            evidence[name].append((operation, labels))
        start = next_start
    return True


@dataclass(frozen=True)
class CatalogIntent:
    values: dict[str, frozenset[str]]
    evidence: dict[str, list]
    resolved: bool

    @property
    def stated(self):
        return not self.resolved or any(self.evidence.values())


def catalog_intent(query, previous, values):
    """Read facet operands only where the query states a filter."""
    available = values is not None
    values = (
        values if available else {name: frozenset() for name in CATALOG_FIELDS}
    )
    vocabulary = {
        name: _words(name, frozenset(values[name])) if available else {}
        for name in CATALOG_FIELDS
    }
    evidence = {name: [] for name in CATALOG_FIELDS}
    resolved = _written_edits(
        query, vocabulary, previous, evidence, available=available
    )
    return CatalogIntent(values, evidence, resolved)


def catalog_state_matches(intent, previous, candidate):
    """Require all written facet values and directions at submission."""
    return (
        not intent.stated
        or intent.resolved
        and all(
            _field_satisfies(
                name,
                intent.evidence[name],
                previous,
                candidate,
                intent.values[name],
            )
            for name in CATALOG_FIELDS
        )
    )
