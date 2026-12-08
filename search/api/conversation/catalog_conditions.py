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
    "publisher": r"發布者|发布者|發布機構|发布机构|\bpublishers?\b",
    "data_type": r"資料類型|资料类型|数据类型|\bdata types?\b",
    "language": r"資料語言|资料语言|数据语言|語言|语言|\blanguages?\b",
}
_FIELD = "(?:" + "|".join(_NAMES.values()) + ")"
_CLAUSE_PUNCTUATION = re.compile(r"[,。.;!?\n]")
_NEGATION = re.compile(
    r"不|[別别非]|排除|剔除|除了|去掉"
    r"|(?<![a-z0-9])(?:not|except|without|exclude)(?![a-z0-9])"
)
_OPERATORS = {
    "exclude": (
        r"(?:排除|剔除|除了|去掉|[別别非]|"
        r"不(?:要|接受|用|是|含)?(?![再限]))\s*(?:包含|只要|採用|采用)?"
        r"|(?<![a-z0-9])(?:exclude|without|except|not)(?![a-z0-9])"
        r"(?:\s+(?:include|including|for)\b)?"
    ),
    "include": (
        r"(?<![非不])只要|僅限|仅限|限定|包含"
        r"|\b(?:only|include|published by|from)\b"
    ),
    "replace": r"改成|改為|改为|改用|\b(?:switch|change) to\b",
    "add": r"加上|還要|还要|也要|\balso include\b",
    "clear": r"不再限制|不限|不限制|取消|清除|解除|\b(?:clear|any)\b",
}
_OPERATOR = re.compile(
    "|".join(rf"(?P<{name}>{pattern})" for name, pattern in _OPERATORS.items())
)
_ASSIGN = r"[:=]|為|为|是|要|限於|限于|\bis\b"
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
    r"(?:$|資料|资料|數據|数据|版|撰寫|撰写|呈現|檔案|档案"
    r"|(?:以|之)外|-language|\b(?:data|datasets?)\b)"
)
_PUBLISHER_END = re.compile(
    rf"\s*{_CLOSE_QUOTE}?\s*"
    r"(?:所?(?:發布|发布|提供|出品)的|的(?:資料|资料|$))"
)
_PUBLISHER_SOURCE = re.compile(
    r"(?:找|由|所|只要|不要|排除|除了|不接受).*(?:發布|发布|提供|出品)的"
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
_POSTFIX = re.compile(
    rf"\s*{_CLOSE_QUOTE}?\s*(?:一律|一概|都|也|則|要)?\s*"
    rf"{_OPERATOR.pattern}\s*$"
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


def _mention_operations(text, vocabulary):
    """Collect every facet value directly from the submitted wording."""
    mentions = tuple(_mentions(text, vocabulary))
    punctuation = iter(_outside_mentions(text, _CLAUSE_PUNCTUATION, mentions))
    boundary = next(punctuation, None)
    start = previous = 0
    negative = affirmative = False
    for (_, end), group in groupby(
        mentions, key=lambda item: (item.start, item.end)
    ):
        items = tuple(group)
        offset = items[0].start
        while boundary and boundary.start() < offset:
            start = boundary.end()
            boundary = next(punctuation, None)
            negative = affirmative = False
        prefix = text[max(start, previous) : offset]
        local_negative = bool(_NEGATION.search(prefix))
        negative = negative or local_negative
        affirmative = (affirmative and not local_negative) or any(
            op.lastgroup in {"include", "add", "replace"}
            for op in _OPERATOR.finditer(prefix)
        )
        for item in items:
            if item.labels:
                operation = "exclude" if negative else "mention"
                yield item.field, operation, item.labels
                if affirmative:
                    yield item.field, "include", item.labels
        previous = end


def _field_mentions(text):
    return {
        field
        for field, name in _NAMES.items()
        if re.search(rf"(?:{name})\s*(?:{_ASSIGN}|{_OPERATOR.pattern})", text)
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


def _parts(text, mentions, named):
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
        if named or adjacent:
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


def _explicit(text, item, named, operators, prior):
    prefix = text[: item.start]
    tail = text[item.end :]
    if named and item.field not in named:
        return False
    publisher_phrase = item.field == "publisher" and _PUBLISHER_END.match(tail)
    if not (
        publisher_phrase
        or _VALUE_END.match(tail)
        or _OPERATOR.match(tail.lstrip())
        or _POSTFIX.fullmatch(tail)
    ):
        return False
    if operators:
        return bool(
            _OPERAND_PREFIX.fullmatch(text[operators[-1].end() : item.start])
            or prior
        )
    return bool(
        _LOOKUP_PREFIX.search(prefix)
        or (item.field in named and _OPERAND_PREFIX.fullmatch(prefix))
        or (
            item.field != "publisher"
            and (prior or prefix.rstrip().endswith("的"))
        )
    )


def _part_operands(text, mentions, named, inherited):
    operators = tuple(_outside_mentions(text, _OPERATOR, mentions))
    previous = 0
    operation = inherited
    for item in sorted(mentions, key=lambda item: (item.start, item.end)):
        local = [op for op in operators if previous <= op.start() < item.start]
        if _explicit(text, item, named, local, previous):
            if postfix := _POSTFIX.fullmatch(text[item.end :]):
                local.append(postfix)
            operation = _operation(local) if local else operation
            yield item.field, operation, item.labels
            previous = item.end


def _reads_clause(text, vocabulary):
    mentions = tuple(_mentions(text, vocabulary))
    named = _field_mentions(text)
    inherited = "include"
    scopes = []
    for part, alternative in _parts(text, mentions, named):
        part_mentions = tuple(_mentions(part, vocabulary))
        operands = list(_part_operands(part, part_mentions, named, inherited))
        operations = tuple(_outside_mentions(part, _OPERATOR, part_mentions))
        operation = _operation(operations)
        if operation == "clear":
            operands.extend(
                (name, "clear", None) for name in _cleared_fields(part)
            )
        if operations:
            inherited = operands[-1][1] if operands else operation
        scopes.append((operands, alternative))
    return scopes, named


def _written_clause(text, vocabulary):
    scopes, named = _reads_clause(text, vocabulary)
    operands = [item for group, _ in scopes for item in group]
    fields = {field for field, _, _ in operands}
    if not operands:
        if named or (
            catalog_wording(text) and not tuple(_mentions(text, vocabulary))
        ):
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


def catalog_wording(text, *, publisher_lookup=True):
    """Recognize explicit edits even before a catalog value is resolved."""
    if _field_mentions(text) or (
        publisher_lookup and _PUBLISHER_SOURCE.search(text)
    ):
        return True
    for edit in _OPERATOR.finditer(text):
        operand = text[edit.end() :].lstrip()
        if re.search(r"(?:發布|发布|提供|出品)的", operand):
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
        side = _operand_side(op, labels, new)
        written[side].update(labels)
    return _directions_match(written, old, new, operations, vocabulary)


def _operand_side(operation, labels, candidate):
    if operation == "mention" and labels.issubset(
        getattr(candidate, "exclude", ())
    ):
        return "exclude"
    return "exclude" if operation == "exclude" else "include"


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


def _written_edits(query, vocabulary, evidence):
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
        operands = _written_clause(label_key(text[start:end]), vocabulary)
        if operands is None:
            return False
        for name, operation, labels in operands:
            evidence[name].append((operation, labels))
        start = next_start
    return True


def catalog_state_matches(query, previous, candidate, values):
    """Require all written facet values and directions at submission."""
    vocabulary = {
        name: _words(name, frozenset(values[name])) for name in CATALOG_FIELDS
    }
    evidence = {name: [] for name in CATALOG_FIELDS}
    text = "\n".join(label_key(line) for line in query.splitlines())
    known_words = {
        name: {word: labels for word, labels in words.items() if labels}
        for name, words in vocabulary.items()
    }
    for name, operation, labels in _mention_operations(text, known_words):
        evidence[name].append((operation, labels))
    if not _written_edits(query, vocabulary, evidence):
        return False
    return all(
        _field_satisfies(
            name, evidence[name], previous, candidate, values[name]
        )
        for name in CATALOG_FIELDS
    )
