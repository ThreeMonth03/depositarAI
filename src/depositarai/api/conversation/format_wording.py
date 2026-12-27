"""Ground file-format and extension conditions in a turn's wording."""

import re
import unicodedata
from collections.abc import Iterable, Sequence

from depositarai.catalog.formats import EXTENSION_FORMATS, literal_extension
from depositarai.catalog.names import one_of, read_names
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.conditions.query import FORMATS

from .dates.calendar import calendar_text
from .dates.calendar_masking import TOKEN_START
from .dates.civil_dates import stated_civil_periods
from .dates.time import literal_spec, relative_literals
from .wire.file_edits import (
    FORMAT_ALIASES,
    FORMAT_SPECIFIER,
    FORMAT_WORDS,
    NEGATIVE_OPERATION,
    REPLACEMENT,
    exclusion_pattern,
    format_word_values,
    specifies_spreadsheet,
)

MAX_FORMAT_CANDIDATES = 32


# A bare value is stated only in the list right after an extension word:
# 「副檔名不要 zip、rar」, "extension: csv". Linking words may come only
# between the word and the first value; values are separated by commas
# or conjunctions. Text is NFKC-normalized, so "，" and "：" are ASCII.
SUFFIX_MEMBER = r"\.?[a-z0-9]+(?:\.[a-z0-9]+)*"
_LIST_SEPARATOR = (
    r"\s*(?:,\s*(?:and|or)\b|[,、/]|和|與|与|及|或|\band\b|\bor\b)\s*"
)
_EXTENSION_WORD = (
    r"(?:副檔名|副档名|延伸檔名|擴展名|扩展名|"
    r"\bextensions?\b|\bsuffix(?:es)?\b)"
)
_EXTENSION_LINK = r"(?:\s|[:=]|是|為|为|不是|不要|只要|要|\bis\b)*"
_EXTENSION_VALUES = rf"{SUFFIX_MEMBER}(?:{_LIST_SEPARATOR}{SUFFIX_MEMBER})*"
_EXTENSION_LIST = re.compile(
    rf"{_EXTENSION_WORD}(?P<link>{_EXTENSION_LINK})"
    rf"(?P<values>{_EXTENSION_VALUES})",
    re.I,
)


_FORMAT_NAMES = (*FORMATS, *FORMAT_WORDS["bare"])
_BARE_FORMAT_WORDS = one_of(_FORMAT_NAMES)
_FORMAT_NAME = rf"(?<![a-z0-9]){_BARE_FORMAT_WORDS}(?![a-z0-9])"
_FORMAT_WORDS = one_of((*_FORMAT_NAMES, *FORMAT_WORDS["names"])).replace(
    r"\ ", r"[-\s]++"
)
_OR = re.compile(r"或(?:者是?|是)?(?![許许])|[還还]是|\bor\b", re.IGNORECASE)
_AND = re.compile(r"[和與与及跟]|\band\b", re.IGNORECASE)
_DOTTED_SUFFIX = r"\.[a-z0-9]+(?:\.[a-z0-9]+)*"
_STANDALONE_SUFFIX = re.compile(rf"(?<![a-z0-9.]){_DOTTED_SUFFIX}")
_SUFFIX_EXCLUDE = (
    rf"{NEGATIVE_OPERATION}|\bdrop\b|\b(?:do not|don['’]t)\s+keep\b"
)
_SUFFIX_FILTER = re.compile(
    rf"(?:(?:(?P<negative>{_SUFFIX_EXCLUDE})|"
    r"只要|保留|要|only\b|keep\b|retain\b|include\b)\s*)?"
    rf"(?:{_EXTENSION_WORD}(?P<link>{_EXTENSION_LINK})"
    rf"(?P<listed>{_EXTENSION_VALUES})|"
    rf"(?P<dotted>{_DOTTED_SUFFIX}(?:{_LIST_SEPARATOR}{_DOTTED_SUFFIX})*))"
)


def extension_filter_operand(text: str):
    """Read a labelled extension filter or a standalone dotted list."""
    text = text.strip().casefold()
    stripped = re.sub(
        r"\s*(?:副[檔档]名|(?:file\s+)?(?:suffix|extension)(?:es|s)?)$",
        "",
        text,
    )
    match = _SUFFIX_FILTER.fullmatch(text) or _SUFFIX_FILTER.fullmatch(
        stripped
    )
    if not match:
        return None
    values = re.split(_LIST_SEPARATOR, match["listed"] or match["dotted"])
    negated = bool(match["negative"]) or (match["link"] or "").strip() in {
        "不是",
        "不要",
    }
    return values, negated


_OFFICE_SUFFIX = (
    r"\s*(?:的(?=\s*(?:[版檔档]|[文表]件|有[嗎吗]|[/,;。!?]|$))|"
    r"[版檔档]|格式|[紀記纪记][錄录]|[文表]件|表格|"
    r"\b(?:format|files?|documents?|records?|spreadsheets?|workbooks?)\b|"
    r"[/,;。!?)）]|$)"
)
_OFFICE = one_of(FORMAT_WORDS["office"])
_SPREADSHEET = (
    "|".join(
        rf"\b{re.escape(name)}S?\b" if name.isascii() else re.escape(name)
        for name in FORMAT_WORDS["spreadsheet"]
    )
    or "(?!)"
)
_EDITABLE = (
    "|".join(
        r"\b" + re.escape(name).replace(r"\ ", r"\s+") + r"S?\b"
        if name.isascii()
        else re.escape(name).replace("文件", r"\s*文件")
        for name in (*FORMAT_WORDS["editable"], *FORMAT_WORDS["mixed"])
    )
    or "(?!)"
)
_OFFICE_WORD = (
    rf"(?:{_OFFICE})(?={_OFFICE_SUFFIX})"
    rf"|(?:{_SPREADSHEET})|(?:{_EDITABLE})"
)
_FORMAT_TOKEN = (
    rf"{_FORMAT_WORDS}s?+"
    rf"|{one_of(FORMAT_WORDS['literal'])}|{_OFFICE_WORD}"
)
_FORMAT_WORD = re.compile(
    rf"(?<![a-z0-9.])(?:{_FORMAT_TOKEN})(?![a-z0-9])", re.I
)
FORMAT_LABEL = re.compile(
    rf"(?:{TOKEN_START}-?(?:filetype|format)|-?格式):\s*-?$", re.I
)
# Dotted canonical names still count against the candidate budget.
_FORMAT_CANDIDATE = re.compile(
    rf"{_FORMAT_WORD.pattern}|(?<=\.){_BARE_FORMAT_WORDS}(?![a-z0-9])",
    re.IGNORECASE,
)


def _bounded_format_text(text: str):
    if len(text) > MAX_QUERY_CHARS:
        return None
    text = unicodedata.normalize("NFKC", text)
    if len(text) > MAX_QUERY_CHARS:
        return None
    for count, _ in enumerate(_FORMAT_CANDIDATE.finditer(text), 1):
        if count > MAX_FORMAT_CANDIDATES:
            return None
    return text


def stated_formats(text: str) -> set[str]:
    """Read recognized format words, with their canonical spelling."""
    text = _EXTENSION_LIST.sub(" ", _file_format_text(text).casefold())
    # An adjacent member specifies the family, as in "XLSX spreadsheet".
    # Parentheses around one term can also mark this relationship.
    mentions = [
        (match, set(format_word_values(match[0])))
        for match in _FORMAT_WORD.finditer(text)
    ]
    narrowed = set()
    for index, ((first, left), (second, right)) in enumerate(
        zip(mentions, mentions[1:], strict=False)
    ):
        between = text[first.end() : second.start()].strip()
        if between == "(" and text[second.end() :].lstrip().startswith(")"):
            between = ""
        if between != ")" and not FORMAT_SPECIFIER.fullmatch(between):
            continue
        if specifies_spreadsheet(left, right):
            narrowed.add(index)
        if specifies_spreadsheet(right, left):
            narrowed.add(index + 1)
    return {
        value
        for index, (_, values) in enumerate(mentions)
        if index not in narrowed
        for value in values
    }


def _stated_branch_times(text: str):
    values = set(stated_civil_periods(text))
    for literal in relative_literals(text):
        try:
            values.add(literal_spec(literal))
        except ValueError:
            continue
    return frozenset(values)


def _stated_branch_file_values(text: str):
    values = stated_formats(text)
    text = text.casefold()
    suffixes = set(_STANDALONE_SUFFIX.findall(text))
    suffixes.update(
        item
        for listed in _EXTENSION_LIST.finditer(text)
        for item in re.split(_LIST_SEPARATOR, listed["values"])
    )
    for suffix in suffixes:
        try:
            values.add("." + literal_extension(suffix))
        except ValueError:
            continue
    return frozenset(values)


def paired_fields(text: str):
    """Name the fields that one search cannot combine as written.

    In "2015 CSV and 2018 PDF" each format has its own period, and the
    search can only hold both formats. With "or", as in "2015 CSV or 2018
    without PDF", the formats exclude each other too.
    """
    if _has_pairs(_OR.split(text)):
        return {"time", "formats", "extensions"}
    return {"time"} if _has_pairs(_AND.split(text)) else set()


def _has_pairs(branches: Sequence[str]):
    """Whether two branches differ in their dates and in their files."""
    parts = [
        (_stated_branch_times(part), _stated_branch_file_values(part))
        for part in branches
    ]
    pairs = [(times, files) for times, files in parts if times and files]
    return bool(pairs) and all(
        len(set(values)) > 1 for values in zip(*pairs, strict=True)
    )


# Each item and separator has one way to consume input. A list can try
# shorter prefixes at clause boundaries, up to the fixed candidate limit.
_FORMAT_AND = (
    r"\s*+(?:(?:和|跟|與|与|及|以及|還有|还有|、|/|,|&|\band\b)\s*+)?+"
)
_FORMAT_DESCRIPTION = (
    r"(?:\s*+(?:格式|(?:[壓压][縮缩]|[圖图])?[檔档]案?+|"
    r"(?:[電电]子)?文件|原[圖图]|影像|版本?|"
    r"的(?!\s*[檔档])|\b(?:(?:archive|document)\s+files?|"
    r"files?|archives?|documents?|formats?|versions?)\b))?+"
)
_FORMAT_ITEM = rf"(?:{_FORMAT_WORD.pattern}){_FORMAT_DESCRIPTION}"
_MORE_FORMATS = f"{{0,{MAX_FORMAT_CANDIDATES - 1}}}"
_MULTIPLE_FORMATS = f"{{1,{MAX_FORMAT_CANDIDATES - 1}}}"
_FORMAT_LIST = rf"{_FORMAT_ITEM}(?:{_FORMAT_AND}{_FORMAT_ITEM}){_MORE_FORMATS}"
_FORMAT_CHOICE = rf"\s*+(?:{_OR.pattern})\s*+"
_WRITTEN_FORMAT_INCLUDE = re.compile(
    r"(?:(?:[檔档]案)?格式\s*+:\s*+|(?:只要|只收|要有|包含|包括)\s*+)"
    rf"(?:(?P<all>{_FORMAT_LIST})\s*+都要"
    rf"|{_FORMAT_ITEM}(?:{_FORMAT_CHOICE}{_FORMAT_ITEM}){_MULTIPLE_FORMATS}"
    rf"|{_FORMAT_LIST})(?:\s*+的\s*+[檔档]案?)?"
    rf"|(?:{_FORMAT_WORD.pattern})\s*+[檔档]案?",
    re.IGNORECASE,
)
_FORMAT_EDIT_PREFIX = r"(?:格式\s*+)?(?:[請请]\s*+)?"
_REPLACE_FORMATS = re.compile(
    rf"(?:不要\s*+{_FORMAT_LIST}\s*+(?:,\s*+)?)?"
    rf"(?:{_FORMAT_EDIT_PREFIX}(?:{REPLACEMENT})|(?:change|switch)\s++to)\s*+"
    r"(?:只要\s*+)?"
    rf"(?:(?P<all>{_FORMAT_LIST})\s*+都要|"
    rf"(?P<any>{_FORMAT_ITEM}(?:{_FORMAT_CHOICE}{_FORMAT_ITEM}){_MORE_FORMATS}|"
    rf"(?P<joined>{_FORMAT_LIST}))"
    r"(?:\s*+(?:任一(?:即可|就好)?|都可(?:以)?))?)",
    re.IGNORECASE,
)
_OTHER_KNOWN_FORMATS = {*EXTENSION_FORMATS.values(), "PARQUET"} - set(FORMATS)
_KNOWN_OTHER = "|".join(sorted(_OTHER_KNOWN_FORMATS, key=len, reverse=True))
_OTHER_EXCLUSION_NAME = re.compile(
    rf"(?<![a-z0-9.])({_KNOWN_OTHER})s?(?![a-z0-9])", re.I
)
_EXCLUSION_ITEM = (
    rf"(?<![a-z0-9.])(?:{_FORMAT_TOKEN}|(?:{_KNOWN_OTHER})s?)"
    rf"(?![a-z0-9]){_FORMAT_DESCRIPTION}"
)
_EXCLUSION_LIST = (
    rf"{_EXCLUSION_ITEM}(?:(?:{_FORMAT_CHOICE}|{_FORMAT_AND})"
    rf"{_EXCLUSION_ITEM}){_MORE_FORMATS}(?:\s*(?:以外|之外|除外))?"
)
_EXCLUSION_EDIT = exclusion_pattern(_EXCLUSION_LIST)
_QUOTED = re.compile(
    r'《[^》]*》|〈[^〉]*〉|「[^」]*」|『[^』]*』|“[^”]*”|"[^"]*"'
)
# Wording that requires each listed format: 要有 CSV 也要有 PDF, CSV 和 PDF
# 都要, 同時有 CSV 和 PDF, both CSV and PDF. Naming formats is not enough.
_ALL_FORMATS = re.compile(
    rf"(?<!不)要有?\s*+{_FORMAT_NAME}"
    rf"(?:\s*+(?:,\s*+)?(?:也|還|还)(?:要|需要)有?\s*+{_FORMAT_NAME})"
    rf"{_MULTIPLE_FORMATS}+"
    rf"|{_FORMAT_NAME}(?:{_FORMAT_AND}{_FORMAT_NAME}){_MULTIPLE_FORMATS}+\s*+"
    r"(?:兩種|两种|兩個|两个|全部)?\s*+都\s*+(?:要|需要|必須|必须|得)"
    r"(?!排除|去掉|移除|剔除)"
    rf"|同[時时]\s*+(?:(?:要|需要)\s*+)?(?:(?:有|包含|包括|列有)\s*+)?"
    rf"{_FORMAT_NAME}(?:{_FORMAT_AND}{_FORMAT_NAME}){_MULTIPLE_FORMATS}+"
    rf"|\bboth\s++{_FORMAT_NAME}(?:{_FORMAT_AND}{_FORMAT_NAME}){_MULTIPLE_FORMATS}+",
    re.IGNORECASE,
)


def required_together(text: str):
    """Formats the text says are each required, by fixed wording only."""
    bounded = _bounded_format_text(text)
    if bounded is None:
        return frozenset()
    return frozenset(
        value
        for match in _ALL_FORMATS.finditer(bounded)
        for name in re.findall(_FORMAT_NAME, match[0], re.IGNORECASE)
        for value in format_word_values(name)
    )


def _unquote_format(match: re.Match[str]):
    text = match[0]
    value = text[1:-1].strip()
    if text[0] not in "《〈" and _FORMAT_ITEM_RE.fullmatch(value):
        return value
    return text


_FORMAT_ITEM_RE = re.compile(_FORMAT_ITEM, re.I)


def _file_format_text(query: str):
    """Read quoted format names only as operands of an explicit edit."""
    text = _bounded_format_text(query)
    return "" if text is None else _file_format_clause(text)


def _file_format_clause(text: str):
    if not _QUOTED.search(text):
        return text
    unquoted = _QUOTED.sub(_unquote_format, text)
    if unquoted != text and _replacement_match(unquoted):
        return unquoted
    return "".join(_format_clause(part) for part in _split_clauses(text))


def _format_clause(text: str):
    unquoted = _QUOTED.sub(_unquote_format, text)
    if unquoted != text and (
        _replacement_match(unquoted)
        or _WRITTEN_FORMAT_INCLUDE.fullmatch(unquoted.strip())
        or _EXCLUSION_EDIT.fullmatch(unquoted.strip(" .!?。"))
    ):
        return unquoted
    return _QUOTED.sub(" ", text)


def _replacement_match(text: str):
    text = text.strip(" .!?。")
    if match := _REPLACE_FORMATS.fullmatch(text):
        return match
    context = calendar_text(text).exact_context
    edit = _dated_format_edit_text(*context) if context else None
    return _REPLACE_FORMATS.fullmatch(edit) if edit else None


_DATE_BEFORE_FORMAT = re.compile(
    r"(?:的\s*)?(?:原[圖图]|原始[檔档]|[資资]料(?:集)?|影像|[檔档]案)?\s*"
    rf"[,;]?\s*(?P<edit>{_FORMAT_EDIT_PREFIX}(?:改|[換换]).+)"
)
_COVERAGE_REQUEST = re.compile(
    r"(?:(?:我)?(?:想|要|請|请|只)?(?:找|查|看)\s*)?"
    r"(?:[資资]料)?涵蓋"
)
_FORMAT_SCOPE = (
    r"(?:(?:[檔档]案|[資资]料)?格式|[檔档]案[類类]型|"
    r"\b(?:(?:file )?formats?|file types?)\b)"
)
_KEEP_FILE_GROUP = (
    r"沿用|保留|照[舊旧]|(?:維持|维持|保持)(?:\s*(?:原[樣样]|不[變变]))?"
    r"|不[變变]|同[樣样]|\b(?:keep|retain|same)\b"
)
_TIME_SCOPE = (
    r"(?:(?:涵[蓋盖])?(?:日[期子]|時間|时间|年份|年代|期間|期间)"
    r"|涵[蓋盖]年|\b(?:coverage|dates?|time|years?)\b)"
)
_PREVIOUS_GROUP = r"(?:剛才|刚才|剛剛|刚刚|原本|原[來来]|先前|之前)的?"


def _dated_format_edit_text(head: str, tail: str):
    if re.fullmatch(REPLACEMENT, head):
        return head + " " + re.sub(r"^的\s*", "", tail)
    if head and not _COVERAGE_REQUEST.fullmatch(head):
        return None
    if match := _DATE_BEFORE_FORMAT.fullmatch(tail):
        return re.sub(r"^改(?![成為为])\s*", "改成 ", match["edit"])
    return None


_CLAUSE_PARTS = re.compile(
    rf"{_QUOTED.pattern}|(?<![0-9]),|,(?![0-9]{{3}}(?![0-9]))|[;。!?]"
    r"|\.(?=\s|[^\x00-\x7f]|$)"
)


def _split_clauses(text: str):
    """Split outside quoted text, keeping separators for reconstruction."""
    start = 0
    for match in _CLAUSE_PARTS.finditer(text):
        if len(match[0]) == 1:
            yield text[start : match.start()]
            yield match[0]
            start = match.end()
    yield text[start:]


def _file_evidence_text(text: str, field: str):
    if field == "formats":
        return _EXTENSION_LIST.sub(" ", _file_format_text(text).casefold())
    return _QUOTED.sub(" ", unicodedata.normalize("NFKC", text).casefold())


def _mask_spans(text: str, spans: Iterable[tuple[int, int]]):
    masked = list(text)
    for start, end in spans:
        masked[start:end] = " " * (end - start)
    return "".join(masked)


def _exclusion_clauses(text: str):
    """Read exclusion operands outside titles and labelled suffix lists."""
    if _REPLACE_FORMATS.fullmatch(text.strip(" .!?。")):
        return
    text = _QUOTED.sub(lambda title: " " * len(title[0]), text)
    labelled = _EXTENSION_LIST.finditer(text)
    text = _mask_spans(text, [match.span() for match in labelled])
    yield from _EXCLUSION_EDIT.finditer(text)


_OTHER_FORMAT_NAME = r"[A-Za-z][A-Za-z0-9]{1,15}"
_OTHER_FORMAT = re.compile(
    rf"(?:(?:格式|file type|format)\s*"
    rf"(?:要|用|[為为]|(?:再)?(?:[換换改]|切)(?:[成用為为])|is|[:=])\s*"
    rf"(?P<after>{_OTHER_FORMAT_NAME})(?![a-z0-9])|"
    rf"(?<![.a-z0-9])(?P<before>{_OTHER_FORMAT_NAME})\s*(?:格式|圖檔|圖档|"
    r"[檔档]案?|format\b(?!\s*:)|files?\b))",
    re.I,
)
_PROGRAM_NAMES = read_names(
    "program",
    {"notice"},
    "names",
    "file",
)
_PROGRAMS = (*_PROGRAM_NAMES["names"], *_PROGRAM_NAMES["file"])
_FILE_PROGRAMS = one_of(_PROGRAM_NAMES["file"])
_NAMED_OTHER_FORMAT = re.compile(
    rf"(?<![a-z0-9.])(?:(?P<program>{_FILE_PROGRAMS})"
    r"(?=\s+(?:files?|formats?|data)\b|\s*[檔档格式])|"
    r"R\s+(?:(?:analysis\s+)?scripts?)\b|R\s*(?:腳本|指令碼))"
    r"(?![a-z0-9])",
    re.I,
)
_OTHER_FORMAT_CLAUSE = re.compile(
    rf"(?:(?:另|也|只|還|还|想|需|優先|优先)*要|限(?:定)?|(?:[改換换]成))"
    rf"\s*({_KNOWN_OTHER})(?:\s*(?:即可|就好|也可))?",
    re.IGNORECASE,
)
_OTHER_ALONGSIDE_FORMAT = re.compile(
    rf"{_FORMAT_NAME}\s*(?:以及|[和與与及或、]|\b(?:and|or)\b)"
    rf"\s*({_KNOWN_OTHER})(?![a-z0-9])",
    re.IGNORECASE,
)
_PLAIN_TEXT_FORMAT = re.compile(r"(?:[純纯]文字|plain text)\s*(TXT)\b", re.I)
_ARCHIVE_NAMES = read_names(
    "archive",
    {"notice"},
)["names"]
_ARCHIVE = (
    "|".join(
        rf"\b{re.escape(word)}s?" if word.isascii() else re.escape(word)
        for word in _ARCHIVE_NAMES
    )
    or "(?!)"
)
_ARCHIVE_FORMAT = re.compile(rf"(?:{_ARCHIVE})\s*(?=[,;.!?。]|$)", re.I)


def _other_format_names(text: str):
    for match in _NAMED_OTHER_FORMAT.finditer(text):
        name = match[0].upper()
        yield name if match["program"] else "R SCRIPT"
    for match in _OTHER_FORMAT.finditer(text):
        value = match["after"] or match["before"]
        name = value.upper()
        if value.isupper() or name in _OTHER_KNOWN_FORMATS:
            yield name
    for match in _OTHER_ALONGSIDE_FORMAT.finditer(text):
        yield match[1].upper()
    for match in _PLAIN_TEXT_FORMAT.finditer(text):
        yield match[1].upper()
    for clause in list(_split_clauses(text))[::2]:
        if match := _OTHER_FORMAT_CLAUSE.fullmatch(clause.strip()):
            yield match[1].upper()


def omitted_file_formats(query: str):
    """Read named file requirements with no corresponding format filter."""
    text = _QUOTED.sub(" ", _file_format_text(query))
    names = (
        set(_other_format_names(text)) - set(FORMATS) - FORMAT_ALIASES.keys()
    )
    names.update(
        name[1].upper()
        for edit in _exclusion_clauses(text)
        for name in _OTHER_EXCLUSION_NAME.finditer(edit[0])
    )
    if _ARCHIVE_FORMAT.search(text) and "ZIP" not in stated_formats(text):
        names.add("壓縮檔")
    return sorted(names)


def excludes_formats(query: str):
    """Whether the text rejects a supported format."""
    return any(
        edit.lastgroup in {"add", "replace", "postposed"}
        and stated_formats(edit[edit.lastgroup])
        for edit in _exclusion_clauses(_file_format_text(query))
    )


split_clauses = _split_clauses
file_evidence_text = _file_evidence_text
EXTENSION_LIST = _EXTENSION_LIST
FORMAT_WORD = _FORMAT_WORD
LIST_SEPARATOR = _LIST_SEPARATOR
STANDALONE_SUFFIX = _STANDALONE_SUFFIX
