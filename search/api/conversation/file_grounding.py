"""Ground file-format and extension conditions in a turn's wording."""

import re
import unicodedata
from datetime import date
from typing import Literal

from search.catalog.formats import EXTENSION_FORMATS, literal_extension
from search.planning.conditions import (
    ADDED_FORMATS,
    FORMAT_SPELLINGS,
    FORMATS,
)

from ..shared.dates import Interval
from .calendar import calendar_text
from .civil_dates import stated_civil_periods
from .condition_edits import ConditionChoice
from .file_edits import (
    MAX_FORMAT_VALUES,
    ConditionFormatEdit,
    ConditionIncludeEdit,
    ExtensionEdit,
    ExtensionInclude,
    ExtensionValues,
    FormatConflict,
    FormatEdit,
    IncludeEdit,
    canonical_format_edit,
)
from .planner_models import TurnPlan
from .time import literal_spec, relative_literals

_MAX_FORMAT_TEXT_CHARS = 512
_MAX_FORMAT_CANDIDATES = 32


# A bare value is stated only in the list right after an extension word:
# 「副檔名不要 zip、rar」, "extension: csv". Linking words may come only
# between the word and the first value; values are separated by commas
# or conjunctions. Text is NFKC-normalized, so "，" and "：" are ASCII.
_LISTED = r"\.?[a-z0-9]+(?:\.[a-z0-9]+)*"
_LIST_SEPARATOR = r"\s*(?:[,、/]|和|與|与|及|或|\band\b|\bor\b)\s*"
_EXTENSION_WORD = (
    r"(?:副檔名|副档名|延伸檔名|擴展名|扩展名|"
    r"\bextensions?\b|\bsuffix(?:es)?\b)"
)
_EXTENSION_LINK = r"(?:\s|[:=]|是|為|为|不是|不要|只要|要|\bis\b)*"
_EXTENSION_VALUES = rf"{_LISTED}(?:{_LIST_SEPARATOR}{_LISTED})*"
_EXTENSION_LIST = re.compile(
    rf"{_EXTENSION_WORD}(?P<link>{_EXTENSION_LINK})"
    rf"(?P<values>{_EXTENSION_VALUES})"
)


def stated_extension(value, text):
    """Whether text states one canonical extension.

    Dotted anywhere (".abc123", "monitoring.csv.gz"), or bare in the list
    right after an extension word. Elsewhere a bare word may be a format
    or topic, as in 「CSV 格式」. Model output alone never grounds one.
    """
    text = unicodedata.normalize("NFKC", text).casefold()
    # Whole suffix only: "csv" is not stated by ".csv.gz" or ".csv2".
    body = re.escape(value) + r"(?![a-z0-9]|\.[a-z0-9])"
    if re.search(r"\." + body, text):
        return True
    return any(
        value == item.removeprefix(".")
        for listed in _EXTENSION_LIST.finditer(text)
        for item in re.split(_LIST_SEPARATOR, listed["values"])
    )


def names_extension(text):
    """Recognize a literal suffix or a labelled extension list."""
    text = unicodedata.normalize("NFKC", text).casefold()
    return bool(
        _STANDALONE_SUFFIX.search(text) or _EXTENSION_LIST.search(text)
    )


def ungrounded_extensions(plan, state, texts):
    """Check changed extension conditions against the user's wording."""
    return _ungrounded_file_groups(
        plan,
        state.extensions,
        texts,
        "extensions",
        stated_extension,
    )


def _format_tokens(names):
    """Group the fixed format vocabulary by initial for repeated scans."""
    groups = {}
    for name in sorted(names, key=len, reverse=True):
        groups.setdefault(name[0], []).append(name[1:])
    alternatives = "|".join(
        first + "(?:" + "|".join(suffixes) + ")"
        for first, suffixes in groups.items()
    )
    return "(?=[" + "".join(groups) + "])(?:" + alternatives + ")"


_FORMAT_NAME = (
    rf"(?<![a-z0-9])(?:{_format_tokens((*FORMATS, *FORMAT_SPELLINGS))})"
    r"(?![a-z0-9])"
)
_OR = re.compile(r"或(?:者是?|是)?(?![許许])|[還还]是|\bor\b", re.IGNORECASE)
_DOTTED_SUFFIX = r"\.[a-z0-9]+(?:\.[a-z0-9]+)*"
_STANDALONE_SUFFIX = re.compile(rf"(?<![a-z0-9.]){_DOTTED_SUFFIX}")
_SUFFIX_EXCLUDE = (
    r"不含|不要|排除|剔除|exclude\b|excluding\b|without\b|except\b|"
    r"drop\b|omit\b|(?:do not|don['’]t)\s+(?:include|keep)\b"
)
_SUFFIX_FILTER = re.compile(
    rf"(?:(?:(?P<negative>{_SUFFIX_EXCLUDE})|"
    r"只要|保留|要|only\b|keep\b|retain\b|include\b)\s*)?"
    rf"(?:{_EXTENSION_WORD}(?P<link>{_EXTENSION_LINK})"
    rf"(?P<listed>{_EXTENSION_VALUES})|"
    rf"(?P<dotted>{_DOTTED_SUFFIX}(?:{_LIST_SEPARATOR}{_DOTTED_SUFFIX})*))"
)


def extension_filter_operand(text):
    """Read a labelled extension filter or a standalone dotted list."""
    match = _SUFFIX_FILTER.fullmatch(text.strip().casefold())
    if not match:
        return None
    values = re.split(_LIST_SEPARATOR, match["listed"] or match["dotted"])
    negated = bool(match["negative"]) or (match["link"] or "").strip() in {
        "不是",
        "不要",
    }
    return values, negated


_FORMAT_ALIASES = {
    **{
        suffix.upper(): name
        for suffix, name in EXTENSION_FORMATS.items()
        if suffix.upper() != name and name in FORMATS
    },
    **FORMAT_SPELLINGS,
    "SHAPEFILE": "SHP",
    "EXCEL": "XLSX",
    "WORD": "DOCX",
    "逗號分隔": "CSV",
    "逗号分隔": "CSV",
    "COMMA SEPARATED VALUES": "CSV",
}
_OFFICE_SUFFIX = (
    r"\s*(?:的(?=\s*(?:[版檔档]|[文表]件|有[嗎吗]|[/,;。!?]|$))|"
    r"[版檔档]|格式|[紀記纪记][錄录]|[文表]件|表格|"
    r"\b(?:format|files?|documents?|records?|spreadsheets?|workbooks?)\b|"
    r"[/,;。!?)）]|$)"
)
_OFFICE_WORD = (
    rf"(?:EXCEL|WORD)(?={_OFFICE_SUFFIX})"
    r"|(?:\bSPREADSHEETS?\b|[試试]算表)"
    r"|(?:可[編编][輯辑]的?\s*文件|\bEDITABLE\s+DOCUMENTS?\b)"
)
_OFFICE_FORMAT = re.compile(rf"(?<![a-z0-9.])(?:{_OFFICE_WORD})", re.I)
_FORMAT_WORD = re.compile(
    rf"(?<!\.){_FORMAT_NAME}"
    r"|(?<![a-z0-9.])(?:JPG|TIF|HTM|YML|SHAPEFILE|逗[號号]分隔"
    r"|COMMA(?:-|\s++)SEPARATED\s++VALUES"
    rf"|{_OFFICE_WORD})(?![a-z0-9])"
    rf"|(?<![a-z0-9.])(?:{_format_tokens((*FORMATS, *FORMAT_SPELLINGS))}"
    r"|JPG|TIF|HTM|YML|SHAPEFILE)s(?![a-z0-9])",
    re.IGNORECASE,
)
_FILE_CONDITION = re.compile(
    rf"{_FORMAT_WORD.pattern}|{_DOTTED_SUFFIX}|副[檔档]名|\bextensions?\b",
    re.IGNORECASE,
)
_FORMAT_CANDIDATE = re.compile(
    rf"{_FORMAT_WORD.pattern}|{_FORMAT_NAME}", re.IGNORECASE
)


def _bounded_format_text(text):
    if len(text) > _MAX_FORMAT_TEXT_CHARS:
        return None
    text = unicodedata.normalize("NFKC", text)
    if len(text) > _MAX_FORMAT_TEXT_CHARS:
        return None
    for count, _ in enumerate(_FORMAT_CANDIDATE.finditer(text), 1):
        if count > _MAX_FORMAT_CANDIDATES:
            return None
    return text


def format_parse_within_budget(text):
    """Check the format parser's input and candidate limits."""
    return _bounded_format_text(text) is not None


def stated_formats(text: str) -> set[str]:
    """Read recognized format words, with their canonical spelling."""
    stated, _ = _format_evidence(text)
    return stated


def _format_evidence(text: str) -> tuple[set[str], set[str]]:
    text = _EXTENSION_LIST.sub(" ", _file_format_text(text).casefold())
    # An adjacent member specifies the family, as in "XLSX spreadsheet".
    # Parentheses around one term can also mark this relationship.
    mentions = [
        (match, set(_format_values(re.sub(r"[-\s]+", " ", match[0].upper()))))
        for match in _FORMAT_WORD.finditer(text)
    ]
    narrowed = set()
    alternatives = set()
    for index, ((first, left), (second, right)) in enumerate(
        zip(mentions, mentions[1:], strict=False)
    ):
        between = text[first.end() : second.start()].strip()
        if between not in {"", ")"} and not (
            between == "(" and text[second.end() :].lstrip().startswith(")")
        ):
            continue
        if right < left:
            narrowed.add(index)
            alternatives.update(left - right)
        if left < right:
            narrowed.add(index + 1)
            alternatives.update(right - left)
    stated = {
        value
        for index, (_, values) in enumerate(mentions)
        if index not in narrowed
        for value in values
    }
    return stated, alternatives - stated


def narrow_adjacent_format_inclusion(plan, state, texts):
    """Remove alternatives authorized only by an adjacent family word."""
    edit = plan.formats
    if not isinstance(edit, FormatEdit) or not isinstance(
        edit.include, IncludeEdit
    ):
        return None
    _, alternatives = _format_evidence(texts[0])
    values = [
        value for value in edit.include.values if value not in alternatives
    ]
    if not values or values == edit.include.values:
        return None
    include = edit.include.model_copy(update={"values": values})
    formats = edit.model_copy(update={"include": include})
    narrowed = plan.model_copy(update={"formats": formats})
    return None if ungrounded_formats(narrowed, state, texts) else narrowed


def _format_values(word: str) -> tuple[str, ...]:
    if word.startswith("SPREADSHEET") or word.endswith(("試算表", "试算表")):
        return ("CSV", "XLSX")
    if word.startswith(("可編輯", "可编辑", "EDITABLE ")):
        return ("DOCX",)
    if (
        word.endswith("S")
        and word not in FORMATS
        and (word[:-1] in FORMATS or word[:-1] in _FORMAT_ALIASES)
    ):
        word = word[:-1]
    return (_FORMAT_ALIASES[word] if word in _FORMAT_ALIASES else word,)


def ungrounded_formats(plan, state, texts):
    """Check both format groups against the stated and committed values."""
    return _ungrounded_file_groups(
        plan, state.formats, texts, "formats", _states_format
    )


def _states_format(value, text):
    return value in stated_formats(text)


def _ungrounded_file_groups(plan, current, texts, field, stated):
    edit = getattr(plan, field)
    if isinstance(edit, str):
        return False
    commands = _group_commands(texts, field)
    clearing = "clear" in commands.values()
    for group, other in (("include", "exclude"), ("exclude", "include")):
        planned = getattr(edit, group)
        command = commands.get(group)
        if command == "keep" or isinstance(planned, str):
            continue
        values = planned.values if group == "include" else planned
        held = (
            getattr(current, other)
            if current and commands.get(other) == "keep"
            else ()
        )
        committed = _committed_file_values(
            current,
            planned,
            group,
            values,
            allow_subset=plan.action == "refine" and not clearing,
        )
        if command == "clear" or (clearing and not committed):
            # Pending wording and old values cannot authorize a replacement.
            if not _grounded_after_clear(
                planned, group, texts[0], field, stated
            ):
                return True
            continue
        sources = tuple(_file_group_sources(texts, field, group))
        if any(
            _ungrounded_value(v, held, committed, sources, stated)
            for v in values
        ):
            return True
    return False


def _grounded_after_clear(planned, group, text, field, stated):
    if group == "include":
        return _stated_inclusion_after_clear(planned, text, field)
    sources = tuple(_file_group_sources((text,), field, group, strict=True))
    return all(any(stated(v, source) for source in sources) for v in planned)


def _stated_inclusion_after_clear(planned, text, field):
    value_set = set(planned.values)
    for clause in _file_group_sources((text,), field, "include"):
        for part in _split_clauses(clause):
            part = part.strip()
            if field == "extensions":
                if (
                    _EXTENSION_LIST.fullmatch(part)
                    and (len(value_set) == 1 or planned.mode == "any")
                    and all(
                        stated_extension(value, part) for value in value_set
                    )
                ):
                    return True
            elif _stated_format_inclusion(part, value_set, planned.mode):
                return True
    return False


def _stated_format_inclusion(clause, values, mode):
    edit = (
        _required_format_replacement(clause)
        or _format_addition(clause, None)
        or _written_format_inclusion(clause)
    )
    if edit:
        return set(edit["values"]) == values and (
            len(values) == 1 or edit["mode"] == mode
        )
    return mode == "all" and required_together(clause) == values


def _written_format_inclusion(clause):
    match = _WRITTEN_FORMAT_INCLUDE.fullmatch(
        _affirmative_format_text(clause).strip()
    )
    if match is None:
        return None
    return {
        "mode": "all" if match["all"] else "any",
        "values": sorted(stated_formats(match[0])),
    }


def _committed_file_values(current, planned, group, values, *, allow_subset):
    if not current or (group == "include" and planned.mode != current.mode):
        return ()
    committed = getattr(current, group)
    # A restatement has the same meaning even when the topic changes.
    if allow_subset or set(values) == set(committed):
        return committed
    return ()


def _ungrounded_value(value, held, committed, sources, stated):
    return value in held or (
        value not in committed
        and not any(stated(value, text) for text in sources)
    )


def _stated_branch_times(text):
    values = set(stated_civil_periods(text))
    for literal in relative_literals(text):
        try:
            values.add(literal_spec(literal))
        except ValueError:
            continue
    return frozenset(values)


def _stated_branch_file_values(text):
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


def restates_alternative(text, pending):
    """A reply supplies the time and any file dimension of the question."""
    return bool(_stated_branch_times(text)) and (
        not _FILE_CONDITION.search(pending)
        or bool(_FILE_CONDITION.search(text))
    )


def cross_field_alternatives(text):
    """Detect alternatives with explicit differences in both dimensions."""
    branches = _OR.split(unicodedata.normalize("NFKC", text))
    if len(branches) < 2:
        return False
    return (
        len(
            {
                times
                for part in branches
                if (times := _stated_branch_times(part))
            }
        )
        > 1
        and len(
            {
                values
                for part in branches
                if (values := _stated_branch_file_values(part))
            }
        )
        > 1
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
_MORE_FORMATS = f"{{0,{_MAX_FORMAT_CANDIDATES - 1}}}"
_MULTIPLE_FORMATS = f"{{1,{_MAX_FORMAT_CANDIDATES - 1}}}"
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
_REPLACEMENT = r"改成|改[為为]|改拿|[換换]成"
_FORMAT_EDIT_PREFIX = r"(?:格式\s*+)?(?:[請请]\s*+)?"
_REPLACE_FORMATS = re.compile(
    rf"(?:不要\s*+{_FORMAT_LIST}\s*+(?:,\s*+)?)?"
    rf"(?:{_FORMAT_EDIT_PREFIX}(?:{_REPLACEMENT})|(?:change|switch)\s++to)\s*+"
    r"(?:只要\s*+)?"
    rf"(?:(?P<all>{_FORMAT_LIST})\s*+都要|"
    rf"(?P<any>{_FORMAT_ITEM}(?:{_FORMAT_CHOICE}{_FORMAT_ITEM}){_MORE_FORMATS}|"
    rf"(?P<joined>{_FORMAT_LIST}))"
    r"(?:\s*+(?:任一(?:即可|就好)?|都可(?:以)?))?)",
    re.IGNORECASE,
)
_ADD_FORMATS = re.compile(
    r"(?:(?P<required>(?:也|還|还)要有?)|(?:再|也|還|还)?\s*+(?:加上|加入)"
    r"|(?:also\s+allow|add)\b)"
    rf"\s*+{_FORMAT_LIST}",
    re.IGNORECASE,
)
_DROP_EXCLUSION = r"(?:取消|解除|移除)"
_REPLACE_EXCLUSION = (
    r"(?:只|僅|仅)\s*+排除|(?:把\s*+)?排除(?:清單|清单|群組|群组)?"
    rf"\s*+(?:{_REPLACEMENT})"
)
_ADD_EXCLUSION = (
    r"排除|剔除|不含|不要|不包括|不包含|不需要|不用|除了"
    r"|\b(?:exclud(?:e|ing)|except(?:\s++for)?|without|omit|skip|"
    r"no|not|(?:do not|don['’]t)\s+(?:include|use|want|need))\b"
)
_EXCLUSION_START = rf"{_DROP_EXCLUSION}|{_REPLACE_EXCLUSION}|{_ADD_EXCLUSION}"
_EXCLUSION_END = (
    rf"(?=(?:[嗎吗呢吧]\s*)?(?:$|[,;。!?]|\.(?:\s|$)|{_EXCLUSION_START}))"
)
_NEGATIVE_OPERATION = rf"{_ADD_EXCLUSION}|不[選选]|不使用|不是|避免"


def _exclusion_edit(operand):
    lists = (
        rf"(?:{_REPLACE_EXCLUSION})\s*+(?P<replace>{operand})"
        rf"|{_DROP_EXCLUSION}\s*+排除\s*+(?P<remove_prefix>{operand})"
        rf"|{_DROP_EXCLUSION}\s*+(?P<remove_suffix>{operand})\s*+(?:的\s*+)?排除"
        rf"|(?P<clear>{_DROP_EXCLUSION}\s*+(?:所有\s*+)?排除(?:清[單单])?)"
        rf"\s*{_EXCLUSION_END}"
    )
    forward = rf"(?:{_NEGATIVE_OPERATION})\s*+(?P<add>{operand})"
    ending = r"\s*+(?:的\s*+)?(?:都\s*+)?(?:[請请]\s*+)?"
    reverse = (
        rf"(?P<postposed>{operand}){ending}(?:{_NEGATIVE_OPERATION})"
        rf"\s*+{_EXCLUSION_END}"
    )
    join = r"(?:但(?:是)?|也|[並并且]|以及|\b(?:but|and)\b)\s*+"
    return re.compile(rf"(?:{join})?(?:{lists}|{forward}|{reverse})", re.I)


_OTHER_KNOWN_FORMATS = {*EXTENSION_FORMATS.values(), "PARQUET"} - set(FORMATS)
_KNOWN_OTHER = "|".join(sorted(_OTHER_KNOWN_FORMATS, key=len, reverse=True))
_OTHER_EXCLUSION_NAME = re.compile(
    rf"(?<![a-z0-9.])({_KNOWN_OTHER})s?(?![a-z0-9])", re.I
)
_EXCLUSION_ITEM = (
    rf"(?:{_FORMAT_WORD.pattern}|(?<![a-z0-9.])(?:{_KNOWN_OTHER})s?"
    rf"(?![a-z0-9])){_FORMAT_DESCRIPTION}"
)
_EXCLUSION_LIST = (
    rf"{_EXCLUSION_ITEM}(?:(?:{_FORMAT_CHOICE}|{_FORMAT_AND})"
    rf"{_EXCLUSION_ITEM}){_MORE_FORMATS}(?:\s*(?:以外|之外|除外))?"
)
_EXCLUSION_EDIT = _exclusion_edit(_EXCLUSION_LIST)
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


def required_together(text):
    """Formats the text says are each required, by fixed wording only."""
    text = _bounded_format_text(text)
    if text is None:
        return frozenset()
    return frozenset(
        _FORMAT_ALIASES.get(name.upper(), name.upper())
        for match in _ALL_FORMATS.finditer(text)
        for name in re.findall(_FORMAT_NAME, match[0], re.IGNORECASE)
    )


def _unquote_format(match):
    text = match[0]
    value = text[1:-1].strip()
    if text[0] not in "《〈" and _FORMAT_ITEM_RE.fullmatch(value):
        return value
    return text


_FORMAT_ITEM_RE = re.compile(_FORMAT_ITEM, re.I)


def _file_format_text(query):
    """Read quoted format names only as operands of an explicit edit."""
    text = _bounded_format_text(query)
    return "" if text is None else _file_format_clause(text)


def _file_format_clause(text):
    if not _QUOTED.search(text):
        return text
    unquoted = _QUOTED.sub(_unquote_format, text)
    if unquoted != text and _replacement_match(unquoted):
        return unquoted
    return "".join(_format_clause(part) for part in _split_clauses(text))


def _format_clause(text):
    unquoted = _QUOTED.sub(_unquote_format, text)
    if unquoted != text and (
        _replacement_match(unquoted)
        or _WRITTEN_FORMAT_INCLUDE.fullmatch(unquoted.strip())
        or _EXCLUSION_EDIT.fullmatch(unquoted.strip(" .!?。"))
    ):
        return unquoted
    return _QUOTED.sub(" ", text)


def _replacement_match(text):
    text = text.strip(" .!?。")
    if match := _REPLACE_FORMATS.fullmatch(text):
        return match
    context = calendar_text(text).exact_context
    edit = _dated_format_edit_text(*context) if context else None
    return _REPLACE_FORMATS.fullmatch(edit) if edit else None


_REPLACE_NAMED_FORMAT = re.compile(
    rf"replace\s+{_FORMAT_ITEM}\s+with\s+(?P<value>{_FORMAT_ITEM})"
    r"(?:\s+as\s+the\s+only\s+(?:file\s+)?format)?",
    re.I,
)
_REMOVE_INCLUDED_FORMAT = re.compile(
    rf"(?:從|从)?(?:可接受的|接受的)?(?:檔案)?格式(?:裡|內|中|清單)?"
    rf"(?:拿掉|移除|去掉)\s*(?P<zh>{_FORMAT_ITEM})"
    rf"|(?:remove|drop)\s+(?P<en>{_FORMAT_ITEM})\s+from\s+"
    r"(?:the\s+)?(?:accepted|allowed|required|included)\s+(?:file\s+)?formats?",
    re.I,
)


def _required_format_replacement(query, *, require_explicit_mode=False):
    text = _file_format_text(query).rstrip(" .!?。")
    if named := _REPLACE_NAMED_FORMAT.fullmatch(text):
        return {
            "mode": "any",
            "values": sorted(stated_formats(named["value"])),
        }
    match = _REPLACE_FORMATS.fullmatch(text)
    if match is None or (require_explicit_mode and match["joined"]):
        return None
    return {
        "mode": "all" if match["all"] else "any",
        "values": sorted(
            stated_formats(match["all"] or match["any"] or match["joined"])
        ),
    }


def format_replacement(query, *, allow_other_clauses=False):
    """Read a stated format replacement with an explicit operand."""
    if allow_other_clauses:
        replacement, _ = _format_replacement_sources((query,))
    else:
        replacement = _required_format_replacement(
            query, require_explicit_mode=True
        )
    if replacement and 0 < len(replacement["values"]) <= MAX_FORMAT_VALUES:
        return ConditionFormatEdit(
            include=ConditionIncludeEdit(**replacement), exclude="keep"
        )
    return None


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
_CLEAR_FILE_GROUP = r"不限(?:制)?|取消|清除|移除|解除|\b(?:clear|remove)\b"
_TIME_SCOPE = (
    r"(?:(?:涵[蓋盖])?(?:日[期子]|時間|时间|年份|年代|期間|期间)"
    r"|涵[蓋盖]年|\b(?:coverage|dates?|time|years?)\b)"
)
_PREVIOUS_GROUP = r"(?:剛才|刚才|剛剛|刚刚|原本|原[來来]|先前|之前)的?"
_FILE_GROUPS = ("include", "exclude")
_CONDITION_JOIN = re.compile(
    r"\s*(?:和|跟|與|与|及|以及|、|並且?|并且?|\band\b)\s*", re.I
)


def _file_group_command(scope):
    # Match a complete clause. Merely discussing formats or quoting a command
    # as part of a title does not authorize an edit to a committed group.
    operation = rf"{_KEEP_FILE_GROUP}|{_CLEAR_FILE_GROUP}"
    group = r"(?:包含|[必需]要|required|排除|exclude(?:d)?)"
    return re.compile(
        rf"\s*(?:[請请]\s*)?(?:(?:這|这)(?:次|回)\s*)?"
        rf"(?:用|(?:use|for)\s+(?:the\s+)?)?"
        rf"(?P<before>{operation})?\s*(?:(?:the|those)\s+|"
        rf"{_PREVIOUS_GROUP}\s*)?"
        rf"(?P<leading>{group})?\s*{scope}\s*"
        rf"(?(leading)|(?P<trailing>{group})?)"
        rf"\s*(?:限制|[條条]件|filters?)?\s*"
        rf"(?:(?:都|皆|一律)?\s*(?P<after>{operation}))?\s*了?\s*",
        re.I,
    )


_GROUP_COMMANDS = {
    "formats": _file_group_command(_FORMAT_SCOPE),
    "extensions": _file_group_command(_EXTENSION_WORD),
    "time": _file_group_command(_TIME_SCOPE),
}
_ANY_FILE = {
    field: re.compile(
        rf"(?:(?:任何|各[種种])\s*{scope}\s*(?:都|也)?可(?:以)?|"
        rf"\bany\s+{scope}\s*(?:will do|is fine)?)",
        re.I,
    )
    for field, scope in (
        ("formats", _FORMAT_SCOPE),
        ("extensions", _EXTENSION_WORD),
    )
}


def _dated_format_edit_text(head, tail):
    if re.fullmatch(_REPLACEMENT, head):
        return head + " " + re.sub(r"^的\s*", "", tail)
    if head and not _COVERAGE_REQUEST.fullmatch(head):
        return None
    if match := _DATE_BEFORE_FORMAT.fullmatch(tail):
        return re.sub(r"^改(?![成為为])\s*", "改成 ", match["edit"])
    return None


def dated_format_replacement(head, tail):
    """Read an explicit format replacement attached to one civil date."""
    edit = _dated_format_edit_text(head, tail)
    return format_replacement(edit) if edit else None


_CLAUSE_PARTS = re.compile(
    rf"{_QUOTED.pattern}|(?<![0-9]),|,(?![0-9]{{3}}(?![0-9]))|[;。!?]"
    r"|\.(?=\s|[^\x00-\x7f]|$)"
)


def _split_clauses(text):
    """Split outside quoted text, keeping separators for reconstruction."""
    start = 0
    for match in _CLAUSE_PARTS.finditer(text):
        if len(match[0]) == 1:
            yield text[start : match.start()]
            yield match[0]
            start = match.end()
    yield text[start:]


def _group_target(text):
    for field, pattern in _GROUP_COMMANDS.items():
        if match := pattern.fullmatch(text):
            if match["before"] and match["after"]:
                break
            group = match["leading"] or match["trailing"]
            groups = _FILE_GROUPS
            if group:
                groups = (
                    ("exclude",)
                    if re.match(r"排除|exclude", group, re.I)
                    else ("include",)
                )
            verb = match["before"] or match["after"]
            operation = None
            if verb:
                operation = (
                    "keep"
                    if re.fullmatch(_KEEP_FILE_GROUP, verb, re.I)
                    else "clear"
                )
            return field, groups, operation
    return None


def _clause_group_commands(clause):
    restated = re.fullmatch(
        r"(.+?)\s*(?:跟|與|与)\s*(?:前次|上次|剛才|刚才)\s*(?:一致|相同)",
        clause,
    )
    if restated:
        clause = "保留" + restated[1]
    parts = _CONDITION_JOIN.split(clause)
    targets = [target for part in parts if (target := _group_target(part))]
    operations = {op for _, _, op in targets if op}
    # Share a verb only across a list of recognized condition targets.
    shared = (
        next(iter(operations))
        if len(operations) == 1 and len(targets) == len(parts)
        else None
    )
    for field, groups, operation in targets:
        if operation or shared:
            yield field, groups, operation or shared


def _group_commands(texts, field):
    commands = {}
    for text in reversed(texts):
        if (text := _bounded_format_text(text)) is None:
            continue
        for clause in _split_clauses(_QUOTED.sub("「」", text)):
            clause = clause.strip(" .")
            if field in _ANY_FILE and _ANY_FILE[field].fullmatch(clause):
                commands.update(dict.fromkeys(_FILE_GROUPS, "clear"))
            for target, groups, op in _clause_group_commands(clause):
                if target == field:
                    commands.update(dict.fromkeys(groups, op))
    return commands


def carries_time(query):
    """Whether a complete current clause explicitly keeps coverage."""
    return _group_commands((query,), "time") == dict.fromkeys(
        _FILE_GROUPS, "keep"
    )


def carries_formats(query):
    """Whether a complete current clause explicitly keeps file formats."""
    return _group_commands((query,), "formats") == dict.fromkeys(
        _FILE_GROUPS, "keep"
    )


def clears_files(query):
    """Recognize a standalone file-filter cancellation."""
    text = _bounded_format_text(query)
    if not text:
        return False
    clause = text.strip(" .!?。")
    if re.fullmatch(r"[檔档]案(?:格式)?\s*(?:[隨随]意|不拘)", clause):
        return True
    if any(pattern.fullmatch(clause) for pattern in _ANY_FILE.values()):
        return True
    target = _group_target(clause)
    return bool(target and target[0] in _ANY_FILE and target[2] == "clear")


def _mentions_extension_values(query):
    text = query.casefold()
    return bool(
        _STANDALONE_SUFFIX.search(text) or _EXTENSION_LIST.search(text)
    )


_EXTENSION_TOKEN = "\0"
_EXTENSION_TOKEN_LIST = (
    rf"{_EXTENSION_TOKEN}(?:{_LIST_SEPARATOR}{_EXTENSION_TOKEN})*"
    r"(?:\s*+[檔档]案?+)?+"
)
_EXTENSION_EXCLUSION_WORDING = _exclusion_edit(_EXTENSION_TOKEN_LIST)
_EXCLUDED_LABEL_VALUE = re.compile(_NEGATIVE_OPERATION, re.I)


def _file_exclusion_evidence(text, field):
    if field == "formats":
        for edit in _exclusion_clauses(text):
            yield (
                edit.span(),
                edit.lastgroup in {"add", "replace", "postposed"},
            )
        return
    labelled = tuple(_EXTENSION_LIST.finditer(text))
    operands, starts = _extension_operands(text, labelled)
    for edit in _EXTENSION_EXCLUSION_WORDING.finditer(operands):
        start, end = edit.span()
        yield (
            (starts.get(start, start), end),
            edit.lastgroup in {"add", "replace", "postposed"},
        )
    for match in labelled:
        if _EXCLUDED_LABEL_VALUE.search(match["link"]):
            yield match.span(), True


def _extension_operands(text, labelled):
    # Keep offsets so the exclusion parser can return the original operands.
    # It sees file tokens after the extension parser has read their syntax.
    masked = _mask_file_edits(
        text, ((match.span(), True) for match in labelled)
    )
    spans = [*labelled, *_STANDALONE_SUFFIX.finditer(masked)]
    operands = list(text)
    starts = {}
    for match in spans:
        start, end = match.span()
        starts[end - 1] = start
        operands[start:end] = [" "] * (end - start - 1) + [_EXTENSION_TOKEN]
    return "".join(operands), starts


def _file_group_sources(texts, field, group, *, strict=False):
    """Use the parsed operands of file edits as evidence for each group."""
    for text in texts:
        text = _file_evidence_text(text, field)
        edits = tuple(_file_exclusion_evidence(text, field))
        if group == "include":
            yield _mask_file_edits(text, edits)
        else:
            yield from (text[a:b] for (a, b), active in edits if active)
            if not strict:
                # The planner also recognizes exclusions phrased outside a
                # complete explicit edit. Main accepts their stated values.
                yield _mask_file_edits(text, edits)


def _file_evidence_text(text, field):
    if field == "formats":
        return _EXTENSION_LIST.sub(" ", _file_format_text(text).casefold())
    return _QUOTED.sub(" ", unicodedata.normalize("NFKC", text).casefold())


def _mask_file_edits(text, edits):
    if not edits:
        return text
    masked = list(text)
    for (start, end), _ in edits:
        masked[start:end] = " " * (end - start)
    return "".join(masked)


def checked_file_groups(plan, state, texts, field):
    """Protect existing groups before applying the planner's file edits."""
    current = getattr(state, field)
    commands = _group_commands(texts, field)
    if not (current or commands):
        return plan
    planned = getattr(plan, field)
    edit: dict[str, object] = (
        dict.fromkeys(_FILE_GROUPS, planned)
        if isinstance(planned, str)
        else planned.model_dump()
    )
    mentions = (
        stated_formats if field == "formats" else (_mentions_extension_values)
    )
    for group in _FILE_GROUPS:
        mentioned = any(
            mentions(t) for t in _file_group_sources(texts, field, group)
        )
        edit[group] = _protected_file_group(
            edit[group],
            group,
            current,
            commands.get(group),
            mentioned,
            plan.action,
        )
    model = ConditionFormatEdit if field == "formats" else ExtensionEdit
    return plan.model_copy(
        update={field: canonical_format_edit(model.model_validate(edit))}
    )


def _protected_file_group(edit, group, current, command, mentioned, action):
    if command == "clear":
        return edit if mentioned and not isinstance(edit, str) else "clear"
    if command != "keep":
        if (
            action == "refine"
            and current
            and (edit == "clear" or not mentioned)
        ):
            return "keep"
        return edit
    values = getattr(current, group) if current else ()
    if not values:
        return "keep"
    return (
        {"mode": current.mode, "values": values}
        if group == "include"
        else values
    )


def _format_addition(text, current):
    match = _ADD_FORMATS.fullmatch(text.rstrip(" .!?。"))
    if match is None:
        return None
    stated = stated_formats(match[0])
    if not stated:
        return None
    existing = current.include if current else []
    added = sorted(stated - set(existing))
    mode = "all" if match["required"] else (current.mode if current else "any")
    return {"mode": mode, "values": [*existing, *added]}


def _exclusion_clauses(text):
    """Read exclusion operands outside titles and labelled suffix lists."""
    if _REPLACE_FORMATS.fullmatch(text.strip(" .!?。")):
        return
    text = _QUOTED.sub(lambda title: " " * len(title[0]), text)
    text = _mask_file_edits(
        text,
        (
            (match.span(), True)
            for match in _EXTENSION_LIST.finditer(text.casefold())
        ),
    )
    yield from _EXCLUSION_EDIT.finditer(text)


def _affirmative_format_text(text):
    return _mask_file_edits(
        text, ((edit.span(), True) for edit in _exclusion_clauses(text))
    )


def _apply_exclusion_clauses(values, clauses):
    for match in clauses:
        action = match.lastgroup
        names = sorted(stated_formats(match[action]))
        if not names and action != "clear":
            continue
        if action == "add":
            values = list(dict.fromkeys([*values, *names]))
        elif action.startswith("remove"):
            values = [value for value in values if value not in names]
        else:
            values = names
    return values


def stated_format_conditions(query):
    """Read values still requested after explicit file group edits."""
    if not format_parse_within_budget(query):
        return set()
    if replacement := _required_format_replacement(query):
        return set(replacement["values"])
    text = _file_format_text(query)
    values = set(_apply_exclusion_clauses([], _exclusion_clauses(text)))
    values.update(stated_formats(_affirmative_format_text(text)))
    return values


_NEW_FILE_WORD = re.compile(
    rf"(?<![a-z0-9.])(?:PNG|DOCX|TIFF?|GEOTIFF?|GPKG|GEOPACKAGE"
    rf"|SHAPEFILE|{_OFFICE_WORD})"
    r"(?![a-z0-9])",
    re.I,
)
_FORMAT_PREFERENCE = re.compile(
    r"最好|優先|优先|有就|\b(?:preferably|ideally|if possible)\b", re.I
)
_OTHER_FORMAT_NAME = r"[A-Za-z][A-Za-z0-9]{1,15}"
_OTHER_FORMAT = re.compile(
    rf"(?:(?:格式|file type|format)\s*"
    rf"(?:要|用|[為为]|(?:再)?(?:[換换改]|切)(?:[成用為为])|is|[:=])\s*"
    rf"(?P<after>{_OTHER_FORMAT_NAME})(?![a-z0-9])|"
    rf"(?<![.a-z0-9])(?P<before>{_OTHER_FORMAT_NAME})\s*(?:格式|圖檔|圖档|"
    r"[檔档]案?|format\b|files?\b))",
    re.I,
)
_NAMED_OTHER_FORMAT = re.compile(
    r"(?<![a-z0-9.])(?:MATLAB(?=\s+(?:files?|formats?|data)\b|\s*[檔档格式])|"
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
_ARCHIVE_FORMAT = re.compile(
    r"(?:[壓压][縮缩][檔档]|\barchive files?)\s*(?=[,;.!?。]|$)", re.I
)


def _other_format_names(text):
    for match in _NAMED_OTHER_FORMAT.finditer(text):
        name = match[0].upper()
        yield "R SCRIPT" if name.startswith("R") else name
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


def unsupported_format_only(query):
    """Match an unsupported file edit that supplies no search target."""
    text = _file_format_text(query).rstrip(" .!?。")
    return bool(
        (
            _OTHER_FORMAT_CLAUSE.fullmatch(text)
            or _OTHER_FORMAT.fullmatch(text)
            or _NAMED_OTHER_FORMAT.fullmatch(text)
        )
        and omitted_file_formats(text)
    )


def omitted_file_formats(query):
    """Read named file requirements with no corresponding format filter."""
    text = _QUOTED.sub(" ", _file_format_text(query))
    names = (
        set(_other_format_names(text)) - set(FORMATS) - _FORMAT_ALIASES.keys()
    )
    names.update(
        name[1].upper()
        for edit in _exclusion_clauses(text)
        for name in _OTHER_EXCLUSION_NAME.finditer(edit[edit.lastgroup])
    )
    if _ARCHIVE_FORMAT.search(text) and "ZIP" not in stated_formats(text):
        names.add("壓縮檔")
    return sorted(names)


def names_recoverable_file_format(query):
    text = _file_format_text(query)
    return bool(
        _OFFICE_FORMAT.search(_EXTENSION_LIST.sub(" ", text.casefold()))
        or stated_formats(text).intersection(ADDED_FORMATS)
    )


_FILE_DESCRIPTION = re.compile(
    r"\b(?:an?|the|and|with|need|want|preferably|editable|files?|formats?|"
    r"versions?|documents?|only|if available|for download)\b|可[編编][輯辑]|"
    r"[檔档]案?|格式|版本?|的|有就[給给]我|有[嗎吗]?|[嗎吗]|只要|"
    r"都可以|可下[載载]",
    re.I,
)
_FORMAT_PHRASE = re.compile(
    rf"{_QUOTED.pattern}|(?:\bonly\s+)?(?P<format>{_FORMAT_WORD.pattern})"
    r"(?:\s*(?:\bdocuments?\b|"
    r"(?:的\s*)?(?:[電电]子)?文件(?=[\s\W的和與与及或]|$)))?"
    r"(?:\s+only\b)?"
    rf"(?:\s+and\b(?=\s+(?:only\s+)?{_FORMAT_WORD.pattern}))?",
    re.IGNORECASE,
)


# Request verbs, pronouns, politeness and generic file nouns. English uses
# whole words. Chinese fillers are trimmed at the edges of residual text.
_FILE_REQUEST_EN = re.compile(
    r"\b(?:if (?:available|possible)|for download|search for|look for|"
    r"i['’](?:d|m)|you['’]d|"
    r"a|an|the|i|me|you|we|us|can|could|would|may|do|is|are|there|what|which|"
    r"please|kindly|thanks|want|need|like|to|have|give|show|list|find|search|"
    r"get|see|view|help|provide|download|available|all|any|some|only|and|"
    r"or|of|in|on|with|as|about|for|regarding|"
    r"every|files?|formats?|documents?|datasets?|data|records?|versions?)\b",
    re.I,
)
_FILE_REQUEST_ZH = (
    r"[請请][問问]|[請请]|麻[煩烦]|可不可以|能不能|是否|可以|能否|可否|"
    r"有[沒没]有|有哪些|哪[些種种]|有什[麼么]|"
    r"我?想[要看找拿]?|希望|我要|[給给]我看?|[幫帮]我|我|你|您|"
    r"[謝谢][謝谢]|提供|[顯显]示|列出|"
    r"查找|[尋寻]找|找|搜尋|搜索|查詢|查看|[關关][於于]|有[關关]|"
    r"所有|全部|任[何一]|只要|都要|都可以|就好|就行|也行|"
    r"下載|下载|"
    r"有的[話话]|如果有|有就|一下|[這这][裡里]|[嗎吗呢吧]|的|和|[與与]|以及|或"
)
_FILE_REQUEST_NOUNS = (
    r"[資资]料(?:集)?|[數数][據据](?:集)?|[檔档]案?|文件|格式|版本"
)
_FILE_REQUEST_HEAD = re.compile(
    rf"^(?:{_FILE_REQUEST_ZH}|(?:{_FILE_REQUEST_NOUNS})(?=\s|$))"
)
_FILE_REQUEST_TAIL = re.compile(
    rf"(?:{_FILE_REQUEST_ZH}|{_FILE_REQUEST_NOUNS})$"
)
_FILE_REQUEST_OPERAND = re.compile(
    rf"{_QUOTED.pattern}|{_EXTENSION_LIST.pattern}|"
    rf"{_STANDALONE_SUFFIX.pattern}|"
    rf"{_FORMAT_WORD.pattern}|{_NAMED_OTHER_FORMAT.pattern}",
    re.I,
)


def file_request_words(text: str) -> str:
    """Remove generic request words and punctuation around file operands."""
    text = _FILE_REQUEST_EN.sub(" ", text)
    text = "".join(
        " " if unicodedata.category(char).startswith("P") else char
        for char in text
    )
    while True:
        cleaned = _FILE_REQUEST_TAIL.sub("", text.strip())
        if cleaned in {"有", "看"}:
            return ""
        cleaned = _FILE_REQUEST_HEAD.sub("", cleaned).strip()
        if cleaned == text:
            return cleaned
        text = cleaned


def file_request_residual(query):
    """Return the topic left after the named file operands and filler."""
    text = _file_format_text(query)
    if unsupported_format_only(text):
        return ""
    if not (
        stated_formats(text)
        or omitted_file_formats(text)
        or _mentions_extension_values(text)
    ):
        return None
    remainder = _FILE_REQUEST_OPERAND.sub(
        lambda match: match[0] if _QUOTED.fullmatch(match[0]) else "\0",
        _affirmative_format_text(text),
    )
    return " ".join(
        part
        for span in remainder.split("\0")
        if (part := file_request_words(span))
    )


def request_extension_operand(query, *, with_topic=False):
    """Read suffix operands after removing generic request wording."""
    text = _file_format_text(query).casefold()
    if operand := extension_filter_operand(text):
        return operand
    if not with_topic and file_request_residual(query) != "":
        return None
    if stated_formats(text) or not _mentions_extension_values(text):
        return None
    operands = [
        match["values"] or match[0]
        for match in _FILE_REQUEST_OPERAND.finditer(text)
        if match["values"] or _STANDALONE_SUFFIX.fullmatch(match[0])
    ]
    if not operands:
        return None
    values = [v for item in operands for v in re.split(_LIST_SEPARATOR, item)]
    edits = tuple(_file_exclusion_evidence(text, "extensions"))
    if not edits:
        return values, False
    evidence = " ".join(text[a:b] for (a, b), active in edits if active)
    if all(stated_extension(value.lstrip("."), evidence) for value in values):
        return values, True
    return None


def without_format_phrase_words(text):
    """Remove generic words attached to format operands outside titles."""
    return _FORMAT_PHRASE.sub(lambda match: match["format"] or match[0], text)


def only_file_format(query):
    """Recognize a file operand without a separate search subject."""
    return bool(
        _required_format_replacement(query)
        or (
            not _mentions_extension_values(query)
            and file_request_residual(query) == ""
        )
    )


def file_format_filter(query):
    """Whether a clause is entirely a format requirement or exclusion."""
    return bool(
        only_file_format(query)
        or unsupported_format_only(query)
        or _EXCLUSION_EDIT.fullmatch(_file_format_text(query))
    )


def without_file_description(query):
    """Keep the unhandled part of a clause that also names a file format."""
    text = _file_format_text(query).strip()
    if not (stated_formats(text) or omitted_file_formats(text)):
        return query
    text = _OTHER_FORMAT.sub(" ", _NAMED_OTHER_FORMAT.sub(" ", text))
    text = _FORMAT_WORD.sub(" ", text)
    return " ".join(_FILE_DESCRIPTION.sub(" ", text).split()).strip(
        " ,。.!?;:以及與和"
    )


_NON_REQUIRED_FORMAT = re.compile(
    r"(?:確認|看看|查一下)(?:是否|有沒有|有没有)|"
    r"\b(?:check (?:if|whether)|do not require|don['’]t require|"
    r"not required|optional|(?:documents?|files?) about)\b",
    re.I,
)


def stated_format_operands(query):
    """Read current format requirements and exclusions."""
    clauses = _split_clauses(_file_format_text(query))
    text = "".join(
        _REPLACE_NAMED_FORMAT.sub(
            r"\g<value>", _REMOVE_INCLUDED_FORMAT.sub(" ", clause)
        )
        for clause in clauses
        if not _NON_REQUIRED_FORMAT.search(clause)
    )
    included = stated_format_edit(text, include_standard=True)
    excluded = _apply_exclusion_clauses([], _exclusion_clauses(text))
    return included, set(excluded)


def stated_format_exclusions(query):
    """Read supported exclusions requested by the latest wording."""
    return _apply_exclusion_clauses(
        [], _exclusion_clauses(_file_format_text(query))
    )


def stated_format_edit(query, *, include_standard=False):
    text = _file_format_text(query)
    parts = list(_split_clauses(text))
    for index in range(0, len(parts), 2):
        if _FORMAT_PREFERENCE.search(parts[index]):
            parts[index] = ""
    required = "".join(parts)
    if not include_standard and not _NEW_FILE_WORD.search(required):
        return None
    values = stated_formats(_affirmative_format_text(required))
    values.difference_update(
        _apply_exclusion_clauses([], _exclusion_clauses(text))
    )
    if 0 < len(values) <= MAX_FORMAT_VALUES:
        return {
            "mode": "all" if required_together(query) == values else "any",
            "values": sorted(values),
        }
    return None


_REQUIRED_FORMAT = re.compile(
    rf"^(?:find|list|browse|show(?: me)?)\s+{_FORMAT_LIST}\s+datasets?\b|"
    rf"(?:\b(?:only|require|must (?:be|have))\s+|只[要收需]|須為|格式[為为])"
    rf"\s*{_FORMAT_LIST}|{_FORMAT_LIST}\s+(?:files?\s+)?only\b|"
    rf"\bin\s+(?:{_FORMAT_ITEM}\s+or\s+in\s+)*{_FORMAT_LIST}"
    r"(?=\s*(?:format\b|[.!?,;]|$))",
    re.I,
)


def required_format_edit(query):
    """Read an affirmative file requirement independently of the topic."""
    clauses = []
    for clause in _split_clauses(
        _affirmative_format_text(_file_format_text(query))
    ):
        clause = clause.strip()
        if re.search(
            r"\b(?:not\s+only|do not require|don['’]t require)\b|不只",
            clause,
            re.I,
        ) or (_FORMAT_PREFERENCE.search(clause)):
            continue
        if only_file_format(clause):
            clauses.append(clause)
        elif match := _REQUIRED_FORMAT.search(clause):
            clauses.append(match[0])
    return stated_format_edit(",".join(clauses), include_standard=True)


def _format_spellings(query):
    mentioned = set(omitted_file_formats(query))
    stated = stated_formats(query)
    mentioned.update(stated.intersection(ADDED_FORMATS))
    if _NEW_FILE_WORD.search(query):
        mentioned.update(stated)
    aliases = {
        key.lower()
        for key, name in _FORMAT_ALIASES.items()
        if name in mentioned
    }
    for name, spellings in (
        ("XLSX", ("spreadsheet", "spreadsheets")),
        ("MATLAB", ("mat",)),
        ("R SCRIPT", ("r",)),
        ("GEOTIFF", ("tiff", "tif")),
    ):
        if name in mentioned:
            aliases.update(spellings)
    return aliases | {v.lower() for v in mentioned}


def discard_mistaken_format_extensions(plan, texts):
    """Remove inferred suffixes while preserving literal extension operands."""
    spellings = _format_spellings(texts[0])
    edit = plan.extensions
    evidence = tuple(_file_evidence_text(text, "extensions") for text in texts)

    def retain(values: list[str]) -> list[str]:
        return [
            value
            for value in values
            if value not in spellings
            or any(stated_extension(value, text) for text in evidence)
        ]

    include: ExtensionInclude | Literal["keep", "clear"] = edit.include
    exclude: ExtensionValues | Literal["keep", "clear"] = edit.exclude
    if not isinstance(include, str):
        values = retain(include.values)
        include = (
            include.model_copy(update={"values": values}) if values else "keep"
        )
    if not isinstance(exclude, str):
        exclude = retain(exclude) or "keep"
    return plan.model_copy(
        update={
            "extensions": ExtensionEdit.model_validate(
                {"include": include, "exclude": exclude}
            )
        }
    )


def _format_replacement_sources(texts):
    latest, *pending = texts
    if replacement := _required_format_replacement(latest):
        return replacement, pending
    parts = list(_split_clauses(unicodedata.normalize("NFKC", latest)))
    for index in reversed(range(0, len(parts), 2)):
        if replacement := _required_format_replacement(parts[index].strip()):
            parts[index] = ""
            return replacement, ["".join(parts), *pending]
    return None, texts


def _format_removal(text, current):
    if current and current.include:
        for clause in _split_clauses(_file_format_text(text)):
            if match := _REMOVE_INCLUDED_FORMAT.fullmatch(clause.strip()):
                values = stated_formats(match["zh"] or match["en"])
                remaining = [
                    value for value in current.include if value not in values
                ]
                return (
                    {"mode": current.mode, "values": remaining}
                    if remaining
                    else "clear"
                )
    return None


def checked_format_edit(plan, state, texts):
    """Apply explicit group edits with the same limits as a planned edit."""
    current = state.formats if plan.action == "refine" else None
    put, exclusion_sources = (
        _format_replacement_sources(texts)
        if plan.action == "refine"
        else (None, texts)
    )
    add = (
        _format_removal(texts[0], current)
        or _format_addition(texts[0], current)
        if plan.action == "refine"
        else None
    )
    exclusions = [
        clause
        for text in reversed(exclusion_sources)
        for clause in _exclusion_clauses(text)
    ]
    commands = _group_commands(texts, "formats")
    if commands.get("include") == "keep":
        put = add = None
    if commands.get("exclude") == "keep":
        exclusions = []
    if not (put or add or exclusions):
        return plan

    edit: dict[str, object] = (
        {"include": plan.formats, "exclude": plan.formats}
        if isinstance(plan.formats, str)
        else plan.formats.model_dump()
    )
    if put or add:
        edit["include"] = put or add
        if not exclusions and "exclude" not in commands:
            edit["exclude"] = "keep"
    if exclusions:
        values = (
            current.exclude
            if current and commands.get("exclude") != "clear"
            else []
        )
        proposed = edit["exclude"]
        if isinstance(proposed, list) and set(values) <= set(proposed):
            values = proposed
        excluded = _apply_exclusion_clauses(values, exclusions)
        edit["exclude"] = excluded or "clear"
        _remove_excluded_inclusion(edit, current, excluded)
    return _checked_format_groups(plan, edit)


def _remove_excluded_inclusion(edit, current, values):
    include = edit["include"]
    if include == "keep" and current:
        include = {"mode": current.mode, "values": current.include}
    if isinstance(include, dict):
        retained = [
            value for value in include["values"] if value not in values
        ]
        if retained != include["values"]:
            edit["include"] = (
                {**include, "values": retained} if retained else ("clear")
            )


def literal_format_patch(clause, state):
    """Read a complete supported format clause using the normal edit rules."""
    text = _file_format_text(clause)
    positive = _affirmative_format_text(text).strip()
    inclusion = _written_format_inclusion(positive)
    if not inclusion and _FORMAT_ITEM_RE.fullmatch(positive):
        inclusion = stated_format_edit(positive, include_standard=True)
    if not (
        inclusion
        or _required_format_replacement(text)
        or _format_addition(text, state.formats)
        or _format_removal(text, state.formats)
        or any(_exclusion_clauses(text))
        or _group_commands((clause,), "formats")
    ):
        return None
    plan = TurnPlan(
        action="refine",
        topic=None,
        time_op="keep",
        time=None,
        formats=(
            FormatEdit.model_validate(
                {"include": inclusion, "exclude": "keep"}
            )
            if inclusion
            else "keep"
        ),
        reason="none",
    )
    plan = checked_file_groups(plan, state, (clause,), "formats")
    checked = checked_format_edit(plan, state, (clause,))
    if checked is None:
        raise FormatConflict("format edit exceeds its limit")
    return checked.formats


def _checked_format_groups(plan, edit):
    include = edit["include"]
    exclude = edit["exclude"]
    if (
        isinstance(include, dict)
        and len(include["values"]) > MAX_FORMAT_VALUES
        or isinstance(exclude, list)
        and len(exclude) > MAX_FORMAT_VALUES
    ):
        return None
    return TurnPlan.model_validate({**plan.model_dump(), "formats": edit})


def stated_format_mode(plan, texts):
    """Require every listed format when the user's wording says so.

    A small model may read 「要有 CSV 也要有 PDF」 as any one of them. Only
    an edit listing exactly the formats such wording names changes, and
    only its mode; any other edit, and wording that merely names formats,
    stays as planned.
    """
    edit = plan.formats
    if isinstance(edit, str) or isinstance(edit.include, str):
        return plan
    if _group_commands(texts, "formats").get("include") == "keep":
        return plan
    stated = frozenset().union(*map(required_together, texts))
    if (
        edit.include.mode == "all"
        or len(stated) < 2
        or set(edit.include.values) != stated
    ):
        return plan
    formats = edit.model_dump()
    formats["include"]["mode"] = "all"
    return TurnPlan.model_validate({**plan.model_dump(), "formats": formats})


_PAIR_JOIN = re.compile(
    rf"{_OR.pattern}|以及|和|與|与|跟|、|\band\b", re.IGNORECASE
)
_NEGATED_BRANCH = re.compile(
    r"不要|排除|不含|除了|\b(?:except|without)\b", re.I
)


def _civil_bounds(start, end):
    first, last = date.fromordinal(start), date.fromordinal(end)
    if (first.month, first.day, last.month, last.day) == (1, 1, 12, 31):
        return Interval(start=f"{first.year:04}", end=f"{last.year:04}")
    return Interval(start=first.isoformat(), end=last.isoformat())


def _condition_branch(text):
    periods = stated_civil_periods(text)
    positive = _affirmative_format_text(_file_format_text(text))
    formats = stated_formats(positive)
    if len(periods) != 1 or len(formats) != 1 or _NEGATED_BRANCH.search(text):
        return None
    ((start, end),) = periods
    if start > end:
        return None
    return ConditionChoice.model_validate(
        {"time": _civil_bounds(start, end), "format": formats.pop()}
    )


def paired_conditions(text):
    """Only offer typed shortcuts when each branch supplies its own pair."""
    branches = _PAIR_JOIN.split(unicodedata.normalize("NFKC", text))
    if not 2 <= len(branches) <= MAX_FORMAT_VALUES:
        return []
    choices = [
        choice for part in branches if (choice := _condition_branch(part))
    ]
    if len(choices) != len(branches):
        return []
    if len({choice.format for choice in choices}) < 2:
        return []
    if len({(choice.time.start, choice.time.end) for choice in choices}) < 2:
        return []
    return choices
