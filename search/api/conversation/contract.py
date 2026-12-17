"""Search-session state is typed data,
never a transcript or a model summary.
"""

import copy
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal, get_args

from pydantic import (
    AfterValidator,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)

from search.catalog.formats import (
    EXTENSION_FORMATS,
    MAX_EXTENSION_CHARS,
    literal_extension,
)
from search.catalog.policy import CATALOG_FIELDS, catalog_label
from search.catalog.resources import (
    MAX_RESOURCE_NAME_CHARS,
    MAX_URL_CHARS,
    resource_url,
)
from search.planning.conditions import (
    ADDED_FORMATS,
    FORMAT_SPELLINGS,
    FORMATS,
    MAP_AREA,
    PLACE_KEY,
    FormatName,
    checked_map_area,
    is_map_area,
)
from search.planning.contract import checked_query
from search.planning.predicates import (
    MAX_CATALOG_VALUES,
)

from ..retrieval.schemas import (
    CatalogCondition,
    CatalogConditions,
    CatalogLabel,
    ExtensionCondition,
    FormatCondition,
    QueryContext,
    ResourceLink,
    RetrievalResponse,
    RetrievalText,
)
from ..shared.dates import Interval as Interval
from ..shared.schemas import StrictModel
from ..shared.stages import Action
from .calendar import (
    calendar_text,
    fiscal_year_offset,
    number,
    range_text,
    stated_civil_periods,
)
from .decisions import (
    STATE_FIELD_IDS,
    ConditionDecisions,
    PeriodSelection,
    PlaceAnchor,
    ShownPeriod,
    ShownPlace,
    decision_schema_definitions,
    operation_list_schema,
)
from .notice_codes import FixedCode, NoticeDetails, NoticeString, coded
from .time import RelativeTime, literal_spec, relative_literals


class LunarTime(StrictModel):
    """Literal search text, never an executable date interval."""

    calendar: Literal["lunar"]
    text: str = Field(min_length=1, max_length=128)

    @field_validator("text")
    @classmethod
    def literal_text(cls, value):
        return checked_query(value)


MAX_FORMAT_VALUES = 4
_MAX_FORMAT_TEXT_CHARS = 512
_MAX_FORMAT_CANDIDATES = 32
FormatValues = Annotated[
    list[FormatName],
    Field(
        min_length=1,
        max_length=MAX_FORMAT_VALUES,
        json_schema_extra={"uniqueItems": True},
    ),
]


def _unique(values):
    if len(values) != len(set(values)):
        raise ValueError("duplicate condition values")
    return values


class IncludeEdit(StrictModel):
    """Replace the required-format group: any one, or every listed format."""

    mode: Literal["any", "all"]
    values: FormatValues

    @field_validator("values")
    @classmethod
    def unique_values(cls, value):
        return _unique(value)


class FormatEdit(StrictModel):
    """Edit each format group: keep it, clear it, or replace it whole."""

    include: Literal["keep", "clear"] | IncludeEdit
    exclude: Literal["keep", "clear"] | FormatValues

    @field_validator("exclude")
    @classmethod
    def unique_exclusions(cls, value):
        return value if isinstance(value, str) else _unique(value)


ConditionIncludeEdit = IncludeEdit


ConditionFormatEdit = FormatEdit


# A model may write ".CSV" or "csv"; the edit stores the canonical form.
ExtensionText = Annotated[
    str,
    Field(
        max_length=MAX_EXTENSION_CHARS + 1,
        pattern=r"^\.?[A-Za-z0-9]{1,16}(?:\.[A-Za-z0-9]{1,16}){0,2}$",
    ),
]
MAX_EXTENSION_VALUES = 4
ExtensionValues = Annotated[
    list[ExtensionText],
    Field(
        min_length=1,
        max_length=MAX_EXTENSION_VALUES,
        json_schema_extra={"uniqueItems": True},
    ),
]


def _canonical_extensions(values):
    # ".CSV" and "csv" are one literal value; keep it once, in order.
    return list(dict.fromkeys(literal_extension(value) for value in values))


class ExtensionInclude(StrictModel):
    """Replace the required-extension group: any one, or every value."""

    mode: Literal["any", "all"]
    values: ExtensionValues

    @field_validator("values")
    @classmethod
    def canonical_values(cls, value):
        return _canonical_extensions(value)


class ExtensionEdit(StrictModel):
    """Edit each literal-extension group: keep, clear or replace it whole."""

    include: Literal["keep", "clear"] | ExtensionInclude
    exclude: Literal["keep", "clear"] | ExtensionValues

    @field_validator("exclude")
    @classmethod
    def canonical_exclusions(cls, value):
        return (
            value if isinstance(value, str) else _canonical_extensions(value)
        )

    def values(self):
        """Every extension this edit writes into the state."""
        include = [] if isinstance(self.include, str) else self.include.values
        exclude = [] if isinstance(self.exclude, str) else self.exclude
        return [*include, *exclude]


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
    **FORMAT_SPELLINGS,
    "JPG": "JPEG",
    "TIF": "TIFF",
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
    r"|(?<![a-z0-9.])(?:JPG|TIF|SHAPEFILE|逗[號号]分隔"
    r"|COMMA(?:-|\s++)SEPARATED\s++VALUES"
    rf"|{_OFFICE_WORD})(?![a-z0-9])",
    re.IGNORECASE,
)
_FORMAT_PLURAL = re.compile(
    rf"(?<![a-z0-9.])({_format_tokens(FORMATS)})s(?![a-z0-9])",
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


def stated_formats(text):
    """Read recognized format words, with their canonical spelling."""
    stated, _ = _format_evidence(text)
    return stated


def operation_formats(operand):
    """Resolve aliases and families within each literal alternative."""
    values = set()
    for member in re.split(_LIST_SEPARATOR, operand, flags=re.I):
        names = [
            set(_format_values(re.sub(r"[-\s]+", " ", match[0].upper())))
            for match in _FORMAT_WORD.finditer(member)
        ]
        values.update(
            value
            for family in names
            if not any(
                concrete < family and len(concrete) == 1 for concrete in names
            )
            for value in family
        )
        values.update(
            match[1].upper() for match in _FORMAT_PLURAL.finditer(member)
        )
    return values


def _format_evidence(text):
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
    } | {match[1].upper() for match in _FORMAT_PLURAL.finditer(text)}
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


def _format_values(word):
    if word.startswith("SPREADSHEET") or word.endswith(("試算表", "试算表")):
        return ("CSV", "XLSX")
    if word.startswith(("可編輯", "可编辑", "EDITABLE ")):
        return ("DOCX",)
    return (_FORMAT_ALIASES.get(word, word),)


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
    match = _WRITTEN_FORMAT_INCLUDE.fullmatch(clause)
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
_FORMAT_ITEM = (
    rf"(?:{_FORMAT_WORD.pattern})"
    r"(?:\s*+(?:格式|[檔档]案?+|[圖图][檔档]|原[圖图]|影像|版本?"
    r"|的(?!\s*[檔档])|\bfiles?\b))?+"
)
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
    r"排除|剔除|不含|不要|不包括|不包含|\bexclud(?:e|ing)\b"
    r"|\b(?:except(?:\s++for)?|without|omit|skip)\b"
)
_EXCLUSION_START = rf"{_DROP_EXCLUSION}|{_REPLACE_EXCLUSION}|{_ADD_EXCLUSION}"
_EXCLUSION_END = (
    rf"(?=(?:[嗎吗呢吧]\s*)?(?:$|[,;。!?]|\.(?:\s|$)|{_EXCLUSION_START}))"
)
_NEGATIVE_OPERATION = rf"{_ADD_EXCLUSION}|不[選选]|不使用|不是|避免"


def _exclusion_edit(operand, *, whole_clause):
    lists = (
        rf"(?:{_REPLACE_EXCLUSION})\s*+(?P<replace>{operand})"
        rf"|{_DROP_EXCLUSION}\s*+排除\s*+(?P<remove_prefix>{operand})"
        rf"|{_DROP_EXCLUSION}\s*+(?P<remove_suffix>{operand})\s*+(?:的\s*+)?排除"
        rf"|(?P<clear>{_DROP_EXCLUSION}\s*+(?:所有\s*+)?排除(?:清[單单])?)"
    )
    lead = _ADD_EXCLUSION if whole_clause else _NEGATIVE_OPERATION
    forward = rf"(?:{lead})\s*+(?P<add>{operand})"
    if whole_clause:
        edits = rf"(?:{lists}|{forward})\s*+{_EXCLUSION_END}"
    else:
        ending = r"\s*+(?:的\s*+)?(?:都\s*+)?(?:[請请]\s*+)?"
        reverse = (
            rf"(?P<postposed>{operand}){ending}(?:{lead})\s*+{_EXCLUSION_END}"
        )
        edits = rf"(?:{lists}|{forward}|{reverse})"
    return re.compile(
        rf"(?:(?P<join>但(?:是)?|也|[並并且]|以及)\s*+)?{edits}", re.I
    )


_EXCLUSION_EDIT = _exclusion_edit(_FORMAT_LIST, whole_clause=True)
_EXCLUSION_BOUNDARY = re.compile(
    rf"(?:^|[,;。!?]|[資资]料(?:集)?|[紀記]錄|{_FORMAT_ITEM}|"
    r"[並并且和跟與与]|以及|同時|同时|"
    r"\b(?:and|but|plus|also|only|data|datasets?|records?)\b)\s*$",
    re.I,
)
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
        "values": sorted(stated_formats(match[match.lastgroup])),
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


_FORMAT_EXCLUSION_WORDING = _exclusion_edit(_FORMAT_LIST, whole_clause=False)
_EXTENSION_TOKEN = "\0"
_EXTENSION_TOKEN_LIST = (
    rf"{_EXTENSION_TOKEN}(?:{_LIST_SEPARATOR}{_EXTENSION_TOKEN})*"
    r"(?:\s*+[檔档]案?+)?+"
)
_EXTENSION_EXCLUSION_WORDING = _exclusion_edit(
    _EXTENSION_TOKEN_LIST, whole_clause=False
)
_EXCLUDED_LABEL_VALUE = re.compile(_NEGATIVE_OPERATION, re.I)


def _file_exclusion_evidence(text, field):
    if field == "formats":
        for edit in _FORMAT_EXCLUSION_WORDING.finditer(text):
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
    edit = (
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
        update={field: canonical_format_edit(model(**edit))}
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
    """Read complete exclusion edits, keeping suffixes and titles separate."""
    text = _QUOTED.sub(lambda title: " " * len(title[0]), text)
    for match in _EXCLUSION_EDIT.finditer(text):
        if match["join"] or _EXCLUSION_BOUNDARY.search(
            text, endpos=match.start()
        ):
            yield match


def _apply_exclusion_clauses(values, clauses):
    for match in clauses:
        action = match.lastgroup
        names = sorted(stated_formats(match[action]))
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
    clauses = list(_exclusion_clauses(query))
    values = set(_apply_exclusion_clauses([], clauses))
    offset = 0
    for match in clauses:
        values.update(stated_formats(query[offset : match.start()]))
        offset = match.end()
    values.update(stated_formats(query[offset:]))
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
_OTHER_KNOWN_FORMATS = {*EXTENSION_FORMATS.values(), "PARQUET"} - set(FORMATS)
_NAMED_OTHER_FORMAT = re.compile(
    r"(?<![a-z0-9.])(?:MATLAB(?=\s+(?:files?|formats?|data)\b|\s*[檔档格式])|"
    r"R\s+(?:(?:analysis\s+)?scripts?)\b|R\s*(?:腳本|指令碼))"
    r"(?![a-z0-9])",
    re.I,
)
_KNOWN_OTHER = "|".join(sorted(_OTHER_KNOWN_FORMATS, key=len, reverse=True))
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
        value = match[match.lastgroup]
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
    rf"{_STANDALONE_SUFFIX.pattern}|{_FORMAT_PLURAL.pattern}|"
    rf"{_FORMAT_WORD.pattern}|{_NAMED_OTHER_FORMAT.pattern}",
    re.I,
)


def file_request_words(text):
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
        lambda match: match[0] if _QUOTED.fullmatch(match[0]) else "\0", text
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


def stated_format_edit(query, *, include_standard=False):
    text = _file_format_text(query)
    parts = list(_split_clauses(text))
    for index in range(0, len(parts), 2):
        if _FORMAT_PREFERENCE.search(parts[index]):
            parts[index] = ""
    required = "".join(parts)
    if not include_standard and not _NEW_FILE_WORD.search(required):
        return None
    values = stated_format_conditions(required)
    excluded = _apply_exclusion_clauses([], _exclusion_clauses(query))
    values.difference_update(excluded)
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
    for clause in _split_clauses(_file_format_text(query)):
        clause = _mask_file_edits(
            clause,
            ((edit.span(), True) for edit in _exclusion_clauses(clause)),
        ).strip()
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

    def retain(values):
        return [
            value
            for value in values
            if value not in spellings
            or any(stated_extension(value, text) for text in evidence)
        ]

    include, exclude = edit.include, edit.exclude
    if not isinstance(include, str):
        values = retain(include.values)
        include = (
            include.model_copy(update={"values": values}) if values else "keep"
        )
    if not isinstance(exclude, str):
        exclude = retain(exclude) or "keep"
    return plan.model_copy(
        update={"extensions": ExtensionEdit(include=include, exclude=exclude)}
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

    edit = (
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
        edit["exclude"] = (
            _apply_exclusion_clauses(values, exclusions) or "clear"
        )
    return _checked_format_groups(plan, edit)


def literal_format_patch(clause, state):
    """Read a complete supported format clause using the normal edit rules."""
    text = _file_format_text(clause)
    inclusion = _written_format_inclusion(text)
    if not inclusion and _FORMAT_ITEM_RE.fullmatch(text):
        inclusion = {"mode": "any", "values": sorted(stated_formats(text))}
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
        formats={"include": inclusion, "exclude": "keep"}
        if inclusion
        else "keep",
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


class FormatConflict(ValueError):
    """One value would be both required and excluded."""


def apply_format_edit(current, edit, condition=FormatCondition):
    """Return the committed value group after one validated edit."""
    if edit == "keep":
        return current
    if edit == "clear":
        return None
    mode, include, exclude = (
        (current.mode, list(current.include), list(current.exclude))
        if current is not None
        else ("any", [], [])
    )
    if edit.include == "clear":
        mode, include = "any", []
    elif edit.include != "keep":
        mode, include = edit.include.mode, list(edit.include.values)
    if edit.exclude == "clear":
        exclude = []
    elif edit.exclude != "keep":
        exclude = list(edit.exclude)
    if not include and not exclude:
        return None
    if set(include) & set(exclude):
        raise FormatConflict("value included and excluded")
    return condition(mode=mode, include=include, exclude=exclude)


def canonical_format_edit(value):
    """Collapse an edit that keeps or clears both groups to one keyword."""
    if (
        isinstance(value, (FormatEdit, ExtensionEdit))
        and value.include == value.exclude
    ):
        if value.include in ("keep", "clear"):
            return value.include
    return value


CatalogValues = Annotated[
    list[CatalogLabel], Field(min_length=1, max_length=MAX_CATALOG_VALUES)
]


def _catalog_values(values):
    if not all(catalog_label(value) for value in values):
        raise ValueError("invalid catalog label")
    return _unique(values)


class CatalogInclude(StrictModel):
    mode: Literal["any"]
    values: CatalogValues

    @field_validator("values")
    @classmethod
    def checked_values(cls, value):
        return _catalog_values(value)


class CatalogEdit(StrictModel):
    """Keep, clear, or replace each side of an exact catalog condition."""

    include: Literal["keep", "clear"] | CatalogInclude
    exclude: Literal["keep", "clear"] | CatalogValues

    @field_validator("exclude")
    @classmethod
    def checked_values(cls, value):
        return value if isinstance(value, str) else _catalog_values(value)


class InvalidCatalogCondition(ValueError):
    """A submitted value does not exist in the catalog."""


MapArea = Annotated[
    str, Field(pattern=rf"^{MAP_AREA}$"), AfterValidator(checked_map_area)
]


class SearchState(CatalogConditions):
    topic: str = Field(default="", max_length=512)
    browse: bool = Field(default=False, exclude_if=lambda value: not value)
    place: Annotated[str, Field(pattern=PLACE_KEY)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    place_anchor: PlaceAnchor | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    time: Interval | None = None
    formats: FormatCondition | None = None
    extensions: ExtensionCondition | None = None
    unapplied_time: LunarTime | None = None

    @property
    def has_search(self):
        return bool(self.topic or self.browse)

    @model_validator(mode="after")
    def exclusive_time(self):
        if self.browse and self.topic:
            raise ValueError("catalog browse cannot have a topic")
        if self.time is not None and self.time.role != "coverage":
            raise ValueError("only coverage can be applied as a time filter")
        if self.time is not None and self.unapplied_time is not None:
            raise ValueError(
                "cannot apply civil and unresolved lunar time together"
            )
        return self

    @field_validator("place")
    @classmethod
    def map_bounds(cls, value):
        return checked_map_area(value) if is_map_area(value) else value

    @field_validator("topic")
    @classmethod
    def topic_text(cls, value):
        return checked_query(value) if value else value


DatasetId = Annotated[
    str, Field(pattern=r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$")
]


class EligibilityCheck(StrictModel):
    """Check the datasets a saved reply would publish."""

    dataset_ids: list[DatasetId] = Field(min_length=1, max_length=20)


class EligibilityReply(StrictModel):
    status: Literal["eligible", "ineligible", "unavailable"]


class TurnRequest(StrictModel):
    query: str = Field(min_length=1, max_length=512)
    # The BFF supplies the literal reply when it resolves a displayed choice.
    submitted_query: str | None = Field(default=None, exclude=True)
    map_area: MapArea | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    state: SearchState = Field(default_factory=SearchState)
    pending: str | None = Field(default=None, max_length=512)
    context: QueryContext | None = None
    top_k: int = Field(default=5, ge=1, le=20)
    previous_search: RetrievalText | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    previous_dataset_ids: list[DatasetId] = Field(
        default_factory=list, max_length=20, exclude_if=lambda value: not value
    )
    relevant_dataset_ids: list[DatasetId] = Field(
        default_factory=list, max_length=20, exclude_if=lambda value: not value
    )
    focused_dataset_id: DatasetId | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    record_question: str | None = Field(
        default=None, max_length=512, exclude_if=lambda value: value is None
    )
    # Set by the BFF after it verifies the session-bound refusal.
    scope_override: bool = Field(
        default=False, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def override_requires_initial_search(self):
        if self.scope_override and (self.state.topic or self.pending):
            raise ValueError("scope override requires an initial search")
        return self

    @field_validator("query", "submitted_query", "pending", "record_question")
    @classmethod
    def query_text(cls, value):
        return checked_query(value) if value is not None else None


class ShownRecord(StrictModel):
    rank: int = Field(ge=1, le=20)
    dataset_id: DatasetId
    title: str = Field(max_length=250)


class PlanRequest(TurnRequest):
    """A turn as the engine hands it to the planner.

    value_question is the engine's closed cue reading, and retry_after the
    reason to retry this turn's first plan; neither is client
    input: the public API reads a TurnRequest, which forbids both fields.
    The planner receives them as program notes, not as part of the
    untrusted turn.
    """

    previous_search: None = Field(default=None, exclude=True)
    previous_dataset_ids: list[DatasetId] = Field(
        default_factory=list, max_length=0, exclude=True
    )
    scope_override: Literal[False] = Field(default=False, exclude=True)
    relevant_dataset_ids: list[DatasetId] = Field(
        default_factory=list, exclude=True
    )
    focused_dataset_id: None = Field(default=None, exclude=True)
    shown_records: list[ShownRecord] = Field(
        default_factory=list, max_length=20, exclude_if=lambda value: not value
    )
    focused_record_rank: int | None = Field(
        default=None, ge=1, le=20, exclude_if=lambda value: value is None
    )
    shown_places: list[ShownPlace] = Field(
        default_factory=list, max_length=20, exclude_if=lambda value: not value
    )
    shown_periods: list[ShownPeriod] = Field(
        default_factory=list, max_length=20, exclude_if=lambda value: not value
    )
    value_question: bool = False
    operation_query: str | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    retry_after: (
        Literal[
            "planner_incomplete",
            "planner_invalid_output",
            "planner_incomplete_topic",
            "planner_initial_condition",
            "planner_condition_evidence",
            "planner_search_repair",
        ]
        | None
    ) = None


# Optional v14 extension to the strict turn response.
CLARIFICATION_HEADER = "X-Depositar-Clarification"
CLARIFICATION_CAPABILITY = "1"

NUMBER_WORD = r"[0-9一二兩两三四五六七八九十]+"
_PREVIOUS_CONDITIONS = re.compile(
    r"(?:請\s*|请\s*)?(?:(?:改回|換回|换回|切回|恢復|恢复|還原|还原|回到)\s*)?"
    r"(?:上(?:一)?|前一)\s*(?:(?:個|个)\s*)?版(?:本)?"
    r"(?:\s*的?\s*(?:搜尋條件|搜索条件|條件|条件|格式|日期|時間|时间))?"
    r"|(?:please\s+)?(?:go back to|switch back to|revert to|restore)\s+"
    r"(?:the\s+)?(?:previous|last)\s+(?:version|(?:search\s+)?conditions)",
    re.IGNORECASE,
)
_OPTION = r"(?:選項|选项)"
_OPTION_REFERENCE = re.compile(
    r"(?:請\s*|请\s*)?(?:(?:我\s*)?(?:選擇?|选择?|用|要)\s*)?"
    r"(?:(?:剛才|刚才|剛剛|刚刚|上面)的?\s*)?"
    rf"(?:第\s*({NUMBER_WORD})\s*(?:個|个)(?:\s*{_OPTION})?"
    rf"|第\s*({NUMBER_WORD})\s*(?:項|项|{_OPTION})|{_OPTION}\s*({NUMBER_WORD})"
    rf"|(?:那|這|这)\s*(?:個|个)\s*{_OPTION})"
    r"|(?:(?:choose|pick|select|use)\s+)?(?:the\s+)?"
    r"(?:(first|second|third|fourth|fifth|([1-9][0-9]*)(?:st|nd|rd|th))"
    r"\s+(?:one|option)|option\s+([1-9][0-9]*))",
    re.IGNORECASE,
)
_REFERENCE_ENDING = re.compile(r"\s*(?:吧|就好|好了|即可|啦)$")
_PAIR_POSITIONS = {
    "前者": 1,
    "後者": 2,
    "后者": 2,
    "the former": 1,
    "the latter": 2,
}
_ORDINAL_WORDS = ("first", "second", "third", "fourth", "fifth")


def unresolved_reference(query):
    """Read a whole reply referring to an earlier state or option.

    These references are interpreted against session state.
    Dataset topics and time periods with ordinal wording still go to planning.
    """
    text = _reference_text(query)
    if _PREVIOUS_CONDITIONS.fullmatch(text):
        return "previous_conditions"
    if text in _PAIR_POSITIONS or _OPTION_REFERENCE.fullmatch(text):
        return "option_reference"
    return None


def _reference_text(query):
    return _REFERENCE_ENDING.sub(
        "", unicodedata.normalize("NFKC", query).casefold().rstrip(" .!?。")
    )


def _option_position(text, count):
    if text in _PAIR_POSITIONS:
        return _PAIR_POSITIONS[text] if count == 2 else 0
    if match := _OPTION_REFERENCE.fullmatch(text):
        *han, word, ordinal, index = match.groups()
        if word in _ORDINAL_WORDS:
            return _ORDINAL_WORDS.index(word) + 1
        numeral = ordinal or index or next((n for n in han if n), None)
        if numeral:
            try:
                return number(numeral)
            except ValueError:
                pass
    return 0


def selected_option(query, options):
    """Resolve a whole reply against the offered labels and their order."""
    if query in options:
        return query
    position = _option_position(_reference_text(query), len(options))
    return options[position - 1] if 1 <= position <= len(options) else None


_CHOICE_REQUEST = re.compile(
    r"(?P<body>.+?)[,;，；]?\s*+(?:等我|讓我|让我|先讓我|先让我)"
    r"(?:先)?(?:選擇?|选择?|挑)(?:一個|一个|一項|一项)?\s*[.!?。]?$"
)
_CHOICE_FORMAT_EDIT = re.compile(
    rf"{_FORMAT_EDIT_PREFIX}(?:{_REPLACEMENT})\s*", re.I
)
_CHOICE_SUBJECT = re.compile(r"[\w \-]{1,120}")
_CHOICE_SEARCH = re.compile(r"(?:請|请)?(?:改)?(?:找|查|搜尋|搜索)\s*")
_SUBJECT_FORMAT_CHOICE = re.compile(
    rf"(?P<head>[^,;，；。!?]+[,;，；])\s*+{_FORMAT_SCOPE}\s*+"
    r"(?:[請请]\s*+)?(?:先\s*+)?[在從从]\s*+"
    rf"(?P<first>{_FORMAT_ITEM}){_FORMAT_CHOICE}(?P<second>{_FORMAT_ITEM})"
    r"\s*+(?:之?[中內内]|[裡里])\s*+(?:先\s*+)?"
    r"(?:[選选][擇择]?|挑)\s*+一[個个項项種种]\s*+[.!?。]?$",
    re.I,
)


@dataclass(frozen=True)
class ChoiceReply:
    query: str
    topic: str
    format: str | None
    refine: bool = False


def _choice_parts(source):
    """Read a literal list in a request that explicitly asks to choose."""
    if not source or not format_parse_within_budget(source):
        return "", []
    if match := _SUBJECT_FORMAT_CHOICE.fullmatch(source):
        head = match["head"]
        if _stated_choice_topic(head):
            return head, [match["first"], match["second"]]
        return "", []
    match = _CHOICE_REQUEST.fullmatch(source)
    if match is None:
        return "", []
    body = match["body"]
    head = _CHOICE_FORMAT_EDIT.match(body) or _CHOICE_SEARCH.match(body)
    start = head.end() if head else 0
    if file := _FORMAT_WORD.search(body, start):
        start = file.start()
    return body[:start], [part.strip() for part in _OR.split(body[start:])]


def choice_answer(query, pending, options, state):
    """Encode a resumable choice for API peers that recognize ordinals."""
    head, written = _choice_parts(pending)
    if written == options and (selected := selected_option(query, options)):
        if _resolved_choice(head, options, selected, state):
            return f"選項 {options.index(selected) + 1}", pending
    if unresolved_reference(query) == "option_reference":
        return query, None
    return query, pending


def displayed_choice_answer(query, pending, options, state):
    """Resolve a displayed label when a literal choice cannot be resumed."""
    answer, source = choice_answer(query, pending, options, state)
    if (
        source is not None
        or (selected := selected_option(query, options)) is None
    ):
        return answer, source
    if pending and all(option in pending for option in options):
        # Preserve the literal checks for listed condition combinations and
        # disagreeing option order. Free-form topic lists can use the planner.
        if (
            _choice_parts(pending)[1]
            or not _ordered_options(pending, options)
            or not all(map(_plain_choice_subject, options))
        ):
            return answer, source
    return selected, pending


def resume_choice(request):
    """Rebuild supported requests after discarding the other alternatives."""
    head, options = _choice_parts(request.pending)
    if selected := selected_option(request.query, options):
        return _resolved_choice(head, options, selected, request.state)
    return None


def _resolved_choice(head, options, selected, state):
    if not 2 <= len(options) <= MAX_FORMAT_VALUES:
        return None
    if len(set(options)) != len(options):
        return None
    if all(_FORMAT_ITEM_RE.fullmatch(option) for option in options):
        if len(set().union(*map(stated_formats, options))) != len(options):
            return None
        return _resume_format_choice(head, selected, state)
    if not (not head or _CHOICE_SEARCH.fullmatch(head)):
        return None
    if all(_plain_choice_subject(option) for option in options):
        return ChoiceReply(head + selected, selected, None)
    return None


def _plain_choice_subject(text):
    return (
        _CHOICE_SUBJECT.fullmatch(text)
        and not _FILE_CONDITION.search(text)
        and not stated_civil_periods(text)
        and not relative_literals(text)
    )


def _resume_format_choice(head, selected, state):
    (name,) = stated_formats(selected)
    if _CHOICE_FORMAT_EDIT.fullmatch(head) and state.topic:
        return ChoiceReply(head + selected, state.topic, name, True)
    if topic := _stated_choice_topic(head):
        return ChoiceReply(head + selected, topic, name)
    return None


def _stated_choice_topic(head):
    search = _CHOICE_SEARCH.match(head)
    if search is None:
        return None
    topic = head[search.end() :].strip(" ,，;；").removesuffix("的").strip()
    return topic if _plain_choice_subject(topic) else None


class ClarificationOptions(StrictModel):
    options: list[Annotated[str, Field(min_length=1, max_length=60)]] = Field(
        min_length=2,
        max_length=4,
        description="Distinct alternatives copied verbatim from the turn.",
    )

    @field_validator("options")
    @classmethod
    def distinct_options(cls, values):
        values = [checked_query(value) for value in values]
        if len(set(values)) != len(values):
            raise ValueError("duplicate clarification option")
        return values


Clarification = (
    Literal["month", "identifying_detail"] | ClarificationOptions | None
)


class ResourceTarget(StrictModel):
    """A literal file role or format to highlight on search cards."""

    role: str | None = Field(default=None, min_length=2, max_length=100)
    format: str | None = Field(default=None, min_length=1, max_length=32)

    @model_validator(mode="after")
    def has_selector(self):
        if not (self.role or self.format):
            raise ValueError("resource target needs a selector")
        return self


class CatalogTurnPlan(StrictModel):
    """A non-mutating decision with a reference into the displayed cards."""

    action: Literal["ask_about_identified_record", "needs_file_contents"]
    record_rank: int | None = Field(ge=1, le=20)
    continue_record_question: bool = Field(
        default=False, exclude_if=lambda value: not value
    )


class TurnPlan(StrictModel):
    action: Literal["new_search", "refine", "clarify", "reject"]
    topic: str | None = Field(max_length=512)
    # The searched topic in Chinese when it is written in another language,
    # for ranking Chinese metadata. The turn translates it after planning
    # if the planner did not supply it. Defaults to None so that recorded
    # plans without it still replay.
    topic_zh: str | None = Field(default=None, max_length=256)
    browse: bool = Field(default=False, exclude_if=lambda value: not value)
    time_op: Literal["keep", "set", "clear", "lunar", "relative"]
    time: Interval | None
    lunar_time: LunarTime | None = None
    relative_time: RelativeTime | None = None
    formats: Literal["keep", "clear"] | ConditionFormatEdit
    # Defaults to keep so that recorded plans without it still replay.
    extensions: Literal["keep", "clear"] | ExtensionEdit = "keep"
    reason: Literal[
        "none",
        "ambiguous_time",
        "missing_topic",
        "unsupported_condition",
        "location_not_supported",
        "off_topic",
        "unsafe",
    ]
    clarification: Clarification = Field(
        default=None, exclude_if=lambda detail: detail is None
    )
    place_evidence: PlaceAnchor | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    period_selection: PeriodSelection | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    decisions: ConditionDecisions | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    time_clear_text: str | None = Field(
        default=None,
        max_length=128,
        exclude_if=lambda value: value is None,
    )

    resource_target: ResourceTarget | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def coherent(self):
        if self.topic is not None:
            self.topic = checked_query(self.topic)
        if self.topic_zh is not None:
            self.topic_zh = checked_query(self.topic_zh)
        if (self.time_op == "set") != (self.time is not None):
            raise ValueError("time operation mismatch")
        if (self.time_op == "lunar") != (self.lunar_time is not None):
            raise ValueError("lunar operation mismatch")
        if (self.time_op == "relative") != (self.relative_time is not None):
            raise ValueError("relative operation mismatch")
        self.formats = canonical_format_edit(self.formats)
        self.extensions = canonical_format_edit(self.extensions)
        allowed = {
            Action.NEW_SEARCH: {"none"},
            Action.CONTINUE: {"none"},
            Action.CLARIFY: {
                "ambiguous_time",
                "missing_topic",
                "unsupported_condition",
                "location_not_supported",
            },
            Action.REJECT: {"off_topic", "unsafe"},
        }
        if self.reason not in allowed[self.action]:
            raise ValueError("action reason mismatch")
        self.check_clarification()
        if self.action in {Action.CLARIFY, Action.REJECT} and (
            self.topic is not None
            or self.topic_zh is not None
            or self.time_op != "keep"
            or self.formats != "keep"
            or self.extensions != "keep"
            or self.resource_target is not None
            or self.decisions is not None
            or self.period_selection is not None
            or self.place_evidence is not None
        ):
            raise ValueError("non-search cannot change state")
        if self.browse and (self.action != Action.NEW_SEARCH or self.topic):
            raise ValueError("browse requires a topicless new search")
        if self.action == Action.NEW_SEARCH and not (
            self.topic or self.browse
        ):
            raise ValueError("new search needs topic")
        return self

    def check_clarification(self):
        if self.clarification is None:
            return
        reason = (
            "ambiguous_time"
            if self.clarification == "month"
            else "missing_topic"
        )
        if self.action != Action.CLARIFY or self.reason != reason:
            raise ValueError("clarification kind conflicts with action/reason")

    @property
    def has_browse_filter(self):
        for edit, kind in (
            (self.formats, FormatCondition),
            (self.extensions, ExtensionCondition),
        ):
            try:
                if apply_format_edit(None, edit, kind):
                    return True
            except FormatConflict:
                continue
        return self.time_op in {"set", "relative"}

    def apply(self, previous):
        if self.relative_time is not None:
            raise ValueError(
                "relative time must be resolved before state application"
            )
        if self.action not in {Action.NEW_SEARCH, Action.CONTINUE}:
            raise ValueError("not an executable plan")
        state = (
            SearchState(browse=self.browse)
            if self.action == Action.NEW_SEARCH
            else previous.model_copy(deep=True)
        )
        if self.topic is not None:
            state.topic = self.topic
            state.browse = False
        if self.time_op != "keep":
            state.time = self.time if self.time_op == "set" else None
            state.unapplied_time = (
                self.lunar_time if self.time_op == "lunar" else None
            )
        state.formats = apply_format_edit(state.formats, self.formats)
        state.extensions = apply_format_edit(
            state.extensions, self.extensions, ExtensionCondition
        )
        if not state.has_search:
            raise ValueError("refinement needs an existing search")
        return SearchState.model_validate(state.model_dump())


class PlannerTurnPlan(TurnPlan):
    """A compiled reply uses only the formats supported by text planning."""

    topic: str | None = Field(max_length=256)
    formats: Literal["keep", "clear"] | FormatEdit

    @model_validator(mode="after")
    def topicless_search_needs_conditions(self):
        if self.browse and (
            self.decisions
            and self.decisions.subject
            or not self.has_browse_filter
        ):
            raise ValueError("browse needs conditions and no subject decision")
        return self


class CatalogConditionPlan(TurnPlan):
    """An executable plan that can change exact catalog conditions."""

    action: Literal["new_search", "refine"]
    publisher: CatalogEdit | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    data_type: CatalogEdit | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    language: CatalogEdit | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    def apply(self, previous):
        state = super().apply(previous)
        for name in CATALOG_FIELDS:
            if edit := getattr(self, name):
                value = apply_format_edit(
                    getattr(state, name), edit, CatalogCondition
                )
                setattr(state, name, value)
        return SearchState.model_validate(state.model_dump())


CommittedPlan = TurnPlan | CatalogConditionPlan | CatalogTurnPlan


CatalogGroup = Literal[
    "publisher_include",
    "publisher_exclude",
    "data_type_include",
    "data_type_exclude",
    "language_include",
    "language_exclude",
]
ConditionGroup = Literal[
    "time",
    "place",
    "formats_include",
    "formats_exclude",
    "extensions_include",
    "extensions_exclude",
    CatalogGroup,
]


def removable_conditions(state: SearchState) -> list[ConditionGroup]:
    """List whole applied groups. Clearing an OR group broadens the search."""
    groups = []
    if not state.has_search:
        return groups
    if state.time and (state.time.start or state.time.end):
        groups.append("time")
    if state.place:
        groups.append("place")
    for name in ("formats", "extensions", *CATALOG_FIELDS):
        if condition := getattr(state, name):
            groups.extend(
                f"{name}_{side}"
                for side in ("include", "exclude")
                if getattr(condition, side)
            )
    return groups


MIN_CONDITION_YEAR = 1900
MAX_CONDITION_YEAR = 2100
ConditionYear = Annotated[
    int, Field(ge=MIN_CONDITION_YEAR, le=MAX_CONDITION_YEAR)
]


class SetConditionTime(StrictModel):
    group: Literal["time"]
    start_year: ConditionYear | None
    end_year: ConditionYear | None

    @model_validator(mode="after")
    def ordered_bounds(self):
        if self.start_year is None and self.end_year is None:
            raise ValueError("missing year")
        if (
            self.start_year is not None
            and self.end_year is not None
            and self.start_year > self.end_year
        ):
            raise ValueError("reversed years")
        return self

    def interval(self):
        return Interval(
            start=None
            if self.start_year is None
            else f"{self.start_year}-01-01",
            end=None if self.end_year is None else f"{self.end_year}-12-31",
        )


class SetConditionInclude(ConditionIncludeEdit):
    group: Literal["formats_include"]


class SetConditionExclude(StrictModel):
    group: Literal["formats_exclude"]
    values: FormatValues

    @field_validator("values")
    @classmethod
    def unique_exclusions(cls, value):
        return _unique(value)


class SetCatalogCondition(StrictModel):
    group: CatalogGroup
    values: CatalogValues

    @field_validator("values")
    @classmethod
    def checked_values(cls, value):
        return _catalog_values(value)


class SetMapArea(StrictModel):
    group: Literal["place"]
    area: MapArea


ConditionValue = Annotated[
    SetConditionTime
    | SetConditionInclude
    | SetConditionExclude
    | SetCatalogCondition
    | SetMapArea,
    Field(discriminator="group"),
]


class RemoveCondition(StrictModel):
    op: Literal["remove"]
    group: ConditionGroup


class SetCondition(StrictModel):
    op: Literal["update", "add"]
    value: ConditionValue


class ConditionChoice(StrictModel):
    """One explicitly stated time-and-format alternative."""

    time: Interval
    format: FormatName

    @field_validator("time")
    @classmethod
    def bounded_time(cls, value):
        if value.start is None or value.end is None:
            raise ValueError("condition choice needs both time bounds")
        return value

    def label(self):
        return (
            f"只看 {range_text(self.time.start, self.time.end)} {self.format}"
        )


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
    periods, formats = stated_civil_periods(text), stated_formats(text)
    if len(periods) != 1 or len(formats) != 1 or _NEGATED_BRANCH.search(text):
        return None
    ((start, end),) = periods
    if start > end:
        return None
    return ConditionChoice(
        time=_civil_bounds(start, end), format=formats.pop()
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


class ChooseCondition(StrictModel):
    op: Literal["choose"]
    choice: ConditionChoice


class RepeatCondition(StrictModel):
    op: Literal["repeat"]


ConditionEdit = Annotated[
    RemoveCondition | SetCondition | ChooseCondition | RepeatCondition,
    Field(discriminator="op"),
]


def choose_formats(state, formats):
    excluded = state.formats.exclude if state.formats else []
    remaining = [item for item in excluded if item not in formats]
    return ConditionFormatEdit(
        include=ConditionIncludeEdit(mode="any", values=formats),
        exclude=remaining or "clear",
    )


def _set_condition(plan, state, edit):
    value = edit.value
    if isinstance(value, SetMapArea):
        return
    if isinstance(value, SetConditionTime):
        plan["time_op"], plan["time"] = "set", value.interval()
        return
    if isinstance(value, SetCatalogCondition):
        name, side = value.group.rsplit("_", 1)
        previous = getattr(getattr(state, name), side, [])
        values = (
            [*previous, *value.values] if edit.op == "add" else value.values
        )
        change = (
            CatalogInclude(mode="any", values=values)
            if side == "include"
            else values
        )
        plan[name] = CatalogEdit(
            **{"include": "keep", "exclude": "keep", side: change}
        )
        return
    field = value.group.removeprefix("formats_")
    previous = getattr(state.formats, field, [])
    values = [*previous, *value.values] if edit.op == "add" else value.values
    change = (
        ConditionIncludeEdit(
            mode=state.formats.mode
            if previous and edit.op == "add"
            else value.mode,
            values=values,
        )
        if isinstance(value, SetConditionInclude)
        else values
    )
    plan["formats"] = ConditionFormatEdit(
        **{"include": "keep", "exclude": "keep", field: change}
    )


class ConditionEditRequest(StrictModel):
    """Run one structured edit against the website's committed state."""

    edit: ConditionEdit
    state: SearchState
    retrieval_text: RetrievalText | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    context: QueryContext | None = None
    top_k: int = Field(default=5, ge=1, le=20)

    @property
    def query(self):
        return self.state.topic

    @model_validator(mode="after")
    def applicable_edit(self):
        edit = self.edit
        if isinstance(edit, (ChooseCondition, RepeatCondition)):
            self.plan().apply(self.state)
            return self
        group = (
            edit.group
            if isinstance(edit, RemoveCondition)
            else edit.value.group
        )
        exists = group in removable_conditions(self.state)
        if edit.op != "add" and not exists:
            raise ValueError("condition is absent")
        if edit.op == "add" and group == "time" and exists:
            raise ValueError("time already exists")
        self.plan().apply(self.state)
        return self

    def apply_area(self, state):
        edit = self.edit
        if isinstance(edit, SetCondition) and isinstance(
            edit.value, SetMapArea
        ):
            return state.model_copy(
                update={"place": edit.value.area, "place_anchor": None}
            )
        if isinstance(edit, RemoveCondition) and edit.group == "place":
            return state.model_copy(
                update={"place": None, "place_anchor": None}
            )
        return state

    def plan(self) -> TurnPlan:
        edit = self.edit
        patch = {"time_op": "keep", "time": None, "formats": "keep"}
        if isinstance(edit, SetCondition):
            _set_condition(patch, self.state, edit)
        elif isinstance(edit, ChooseCondition):
            patch.update(
                time_op="set",
                time=edit.choice.time,
                formats=choose_formats(self.state, [edit.choice.format]),
            )
        elif isinstance(edit, RemoveCondition):
            if edit.group == "time":
                patch["time_op"] = "clear"
            elif edit.group != "place":
                field, side = edit.group.rsplit("_", 1)
                model = {
                    "formats": ConditionFormatEdit,
                    "extensions": ExtensionEdit,
                }.get(field, CatalogEdit)
                sides = {"include": "keep", "exclude": "keep", side: "clear"}
                patch[field] = model(**sides)
        plan_type = (
            CatalogConditionPlan
            if any(name in patch for name in CATALOG_FIELDS)
            else TurnPlan
        )
        return plan_type(action="refine", topic=None, reason="none", **patch)


def grounded_choice_source(plan, query, pending):
    """Find the user turn that contains the complete set of offered choices."""
    if plan is None or not isinstance(
        plan.clarification, ClarificationOptions
    ):
        return None
    for text in (query, pending):
        if text and _ordered_options(text, plan.clarification.options):
            return text
    return None


def _ordered_options(text, options):
    end = 0
    for option in options:
        start = text.find(option, end)
        if start == -1:
            return False
        end = start + len(option)
    return True


class VersionResource(StrictModel):
    name: str = Field(min_length=1, max_length=MAX_RESOURCE_NAME_CHARS)
    date: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    url: str = Field(max_length=MAX_URL_CHARS)

    @field_validator("url")
    @classmethod
    def canonical_url(cls, value):
        dataset, _, resource = value.rpartition("/resource/")
        if not dataset or resource_url(dataset, resource) != value:
            raise ValueError("invalid version resource URL")
        return value


class TurnResponse(StrictModel):
    _stage_trace: dict | None = PrivateAttr(default=None)
    # degraded: the planner was absent, so the latest text ran through CPU
    # search alone. New replies commit the literal topic with retrieval_text.
    status: Literal[
        "ok", "rejected", "clarification_required", "unavailable", "degraded"
    ]
    message: NoticeString
    state: SearchState
    search: RetrievalResponse | None = None
    reason: str = "none"
    notice_details: NoticeDetails | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    timing_ms: dict[str, float] = Field(default_factory=dict)
    revision: str
    notices: list[NoticeString] = Field(default_factory=list, max_length=4)
    applied_place_label: str | None = Field(
        default=None, max_length=512, exclude_if=lambda value: value is None
    )
    followup_notice: NoticeString | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    catalog_sources: list[ResourceLink] | None = Field(
        default=None, max_length=8, exclude_if=lambda value: value is None
    )
    catalog_record_id: DatasetId | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    version_resource: VersionResource | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    comparison_visible_count: int | None = Field(
        default=None, ge=1, le=20, exclude_if=lambda value: value is None
    )
    condition_choices: list[ConditionChoice] = Field(
        default_factory=list,
        max_length=MAX_FORMAT_VALUES,
        exclude_if=lambda v: not v,
    )
    condition_warning: NoticeString | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    retrieval_text: RetrievalText | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # The validated plan behind this reply: the one applied to the state,
    # or the model's own reject/clarify decision; null when a rule or
    # failure ended the turn before a plan was used. Only the website trace
    # keeps it.
    plan: CommittedPlan | None = None

    @model_validator(mode="after")
    def search_has_its_plan(self):
        if isinstance(self.plan, CatalogTurnPlan) or self.reason in {
            "catalog_metadata",
            "catalog_reference",
        }:
            if self.search or self.followup_notice or self.notices:
                raise ValueError("catalog replies do not run search")
            if self.reason == "catalog_metadata" and self.status != "ok":
                raise ValueError("catalog metadata reply needs ok status")
            return self
        if self.status == "ok" and (
            self.plan is None
            or self.plan.action not in {"new_search", "refine"}
        ):
            raise ValueError("search result needs its executed plan")
        return self

    @model_validator(mode="after")
    def degraded_is_a_plain_search(self):
        if self.status == "degraded" and (
            self.search is None
            or self.search.status != "ok"
            or self.search.applied_conditions is not None
            or self.search.relevant_count is not None
            or self.plan is not None
            or self.notices
        ):
            raise ValueError("a degraded reply is one plain search")
        return self


# Private response fields the website removes before replying to the browser.
TRACE_ONLY = {
    "plan": True,
    "catalog_record_id": True,
    "search": {"rerank_scores": True},
    "condition_choices": True,
    "retrieval_text": True,
}


class BrowserTurnResponse(TurnResponse):
    """The plan-free turn accepted by private website release probes."""

    search_anyway: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="before")
    @classmethod
    def without_trace_fields(cls, value):
        search = value.get("search") if isinstance(value, dict) else None
        if isinstance(value, dict) and (
            "plan" in value
            or "catalog_record_id" in value
            or "retrieval_text" in value
            or (isinstance(search, dict) and "rerank_scores" in search)
        ):
            raise ValueError("trace-only field in a browser reply")
        return value

    @model_validator(mode="after")
    def search_has_its_plan(self):
        # Replaces the API's rule: the website removed the plan.
        return self


MAX_OVERVIEW_DATASETS = 5
MAX_OVERVIEW_SENTENCE_CHARS = 200
OverviewLanguage = Literal["zh-TW", "en"]


class OverviewRequest(StrictModel):
    """Ask for a cited overview of datasets already returned by a turn.

    The API reads metadata from its own sealed catalog. The caller supplies
    dataset IDs in card order and the positions that matched every applied
    condition.
    """

    query: str = Field(min_length=1, max_length=512)
    # The website sends the interface locale and, for a resolved follow-up,
    # the original wording. The API selects the worker's output language.
    locale: OverviewLanguage | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    submitted_query: str | None = Field(
        default=None,
        min_length=1,
        max_length=512,
        exclude_if=lambda value: value is None,
    )
    output_language: OverviewLanguage | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    catalog_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_ids: list[DatasetId] = Field(
        min_length=1, max_length=MAX_OVERVIEW_DATASETS
    )
    # None covers requests without conditions and older callers. An empty
    # list means conditions were applied but none of these cards matched.
    confirmed_sources: list[int] | None = Field(
        default=None,
        max_length=MAX_OVERVIEW_DATASETS,
        exclude_if=lambda value: value is None,
    )

    @field_validator("query", "submitted_query")
    @classmethod
    def query_text(cls, value):
        return checked_query(value) if value is not None else None

    @field_validator("dataset_ids")
    @classmethod
    def distinct(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("duplicate dataset")
        return value

    @model_validator(mode="after")
    def confirmed_sources_in_card_order(self):
        sources = self.confirmed_sources
        if sources and (
            sources != sorted(set(sources))
            or sources[0] < 1
            or sources[-1] > len(self.dataset_ids)
        ):
            raise ValueError("invalid confirmed sources")
        return self


class OverviewSentence(StrictModel):
    text: str = Field(min_length=1, max_length=MAX_OVERVIEW_SENTENCE_CHARS)
    # 1-based positions in OverviewRequest.dataset_ids.
    sources: list[int] = Field(min_length=1, max_length=3)

    @field_validator("sources")
    @classmethod
    def ordered_sources(cls, value):
        if value != sorted(set(value)) or not all(
            type(i) is int and 1 <= i <= MAX_OVERVIEW_DATASETS for i in value
        ):
            raise ValueError("invalid sources")
        return value


class OverviewResponse(StrictModel):
    _stage_trace: dict | None = PrivateAttr(default=None)
    status: Literal["ok", "none", "unavailable"]
    sentences: list[OverviewSentence] = Field(max_length=3)
    revision: str
    timing_ms: dict[str, float] = Field(default_factory=dict)

    @model_validator(mode="after")
    def sentences_need_ok(self):
        if (self.status == "ok") != bool(self.sentences):
            raise ValueError("overview status disagrees with sentences")
        return self


class ModelTurnPlan(StrictModel):
    """One value per field prevents contradictory
    operation/value pairs in JSON.
    """

    action: Literal["new_search", "refine", "clarify", "reject"] = Field(
        description=(
            "Use refine for follow-ups and corrections that continue the "
            "committed search. Use new_search for an independent subject."
        )
    )
    topic: str | None = Field(max_length=256)
    time: Literal["keep", "clear"] | Interval | LunarTime | RelativeTime
    decisions: ConditionDecisions | None = None
    period_selection: PeriodSelection | None = None
    time_clear_text: str | None = Field(
        default=None,
        max_length=128,
        description="For clear, copy the latest turn's time cancellation.",
    )
    formats: Literal["keep", "clear"] | FormatEdit
    # Optional: most turns never mention a file extension.
    extensions: Literal["keep", "clear"] | ExtensionEdit = "keep"
    reason: Literal[
        "none",
        "ambiguous_time",
        "missing_topic",
        "unsupported_condition",
        "location_not_supported",
        "off_topic",
        "unsafe",
    ]
    clarification: Clarification = Field(
        default=None,
        description=(
            "Clarify only when a missing decision changes the search. "
            "Use month with ambiguous_time for an undecided target month, "
            "identifying_detail with missing_topic for an unknown identifier, "
            "or options with missing_topic to ask the user to choose."
        ),
    )

    resource_target: ResourceTarget | None = None

    def compile(self):
        return PlannerTurnPlan.model_validate(
            {
                "action": self.action,
                "topic": self.topic,
                "browse": self.action == "new_search" and self.topic is None,
                "decisions": self.decisions,
                "period_selection": self.period_selection,
                "reason": self.reason,
                "resource_target": self.resource_target,
                "clarification": self.clarification,
                "time_clear_text": self.time_clear_text
                if self.time == "clear"
                else None,
                "time_op": self.time
                if isinstance(self.time, str)
                else "lunar"
                if isinstance(self.time, LunarTime)
                else "relative"
                if isinstance(self.time, RelativeTime)
                else "set",
                "time": self.time.model_dump()
                if isinstance(self.time, Interval)
                else None,
                "lunar_time": self.time.model_dump()
                if isinstance(self.time, LunarTime)
                else None,
                "relative_time": self.time.model_dump()
                if isinstance(self.time, RelativeTime)
                else None,
                "formats": self.formats
                if isinstance(self.formats, str)
                else self.formats.model_dump(),
                "extensions": self.extensions
                if isinstance(self.extensions, str)
                else self.extensions.model_dump(),
            }
        )


class InvalidModelExtensions(ValueError):
    """A search plan valid apart from a malformed extension edit."""


class TooManyModelExtensions(InvalidModelExtensions):
    """A search plan valid apart from an extension group over the limit."""


def _over_extension_limit(edit):
    """Whether a raw extension edit lists more values than a group holds."""
    if type(edit) is not dict:
        return False
    include = edit.get("include")
    lists = (
        include.get("values") if type(include) is dict else None,
        edit.get("exclude"),
    )
    return any(
        type(values) is list and len(values) > MAX_EXTENSION_VALUES
        for values in lists
    )


def _valid_without_extensions(value):
    if (
        type(value) is not dict
        or value.get("action") not in {"new_search", "refine"}
        or value.get("extensions", "keep") == "keep"
    ):
        return False
    try:
        ModelTurnPlan.model_validate({**value, "extensions": "keep"}).compile()
    except (ValueError, TypeError, KeyError):
        return False
    return True


class ReversedModelTime(ValueError):
    """A search plan valid apart from an interval written end first."""

    def __init__(self, interval):
        super().__init__("reversed model interval")
        self.interval = interval


def _ordered_model_time(value):
    """The model's interval in order, when only its order is wrong."""
    time = value.get("time") if type(value) is dict else None
    if type(time) is not dict or set(time) != {"start", "end"}:
        return None
    ordered = {"start": time["end"], "end": time["start"]}
    try:
        ModelTurnPlan.model_validate({**value, "time": ordered}).compile()
    except (ValueError, TypeError, KeyError):
        return None
    return Interval.model_validate(ordered)


def _read_search_decisions(value):
    value = value.copy()
    if "decisions" in value:
        value["decisions"] = ConditionDecisions.read(value["decisions"])
    if value.get("period_selection") is not None:
        try:
            value["period_selection"] = PeriodSelection.model_validate(
                value["period_selection"]
            )
        except ValueError:
            value.pop("period_selection")
            decisions = value.get("decisions")
            if decisions:
                decisions.time = None
    return value


def compile_model_plan(value):
    """Validate one model output and compile it to a TurnPlan.

    A grammar may ignore the extension pattern or copy a range written end
    first. When only the extension edit is malformed, raise
    InvalidModelExtensions so the turn asks the user, as for an unstated
    value, or TooManyModelExtensions for a group the contract cannot hold;
    when only the interval order is, raise ReversedModelTime. The plan is
    never partly applied.
    """
    if isinstance(value, dict) and value.get("action") in (
        "ask_about_identified_record",
        "needs_file_contents",
    ):
        return CatalogTurnPlan.model_validate(value)
    if isinstance(value, dict) and value.get("action") in (
        "new_search",
        "refine",
    ):
        value = _read_search_decisions(value)
    try:
        return ModelTurnPlan.model_validate(value).compile()
    except (ValueError, TypeError, KeyError) as error:
        ordered = _ordered_model_time(value)
        if ordered is not None:
            raise ReversedModelTime(ordered) from error
        if not _valid_without_extensions(value):
            raise
        if _over_extension_limit(value["extensions"]):
            raise TooManyModelExtensions("too many extensions") from error
        raise InvalidModelExtensions("invalid model extensions") from error


def model_plan_schema(
    *,
    allow_refine=True,
    relative_only=False,
    relative_texts=(),
    period_positions=(),
    state_fields=None,
    ranks=(),
    search_repair=False,
    typed_conditions=False,
):
    """Constrain action/reason pairs in generation, not just after generation.

    Ollama's JSON grammar supports anyOf. Separate branches also prevent a
    clarification/rejection from carrying partially executable filters.
    Python validation remains the final authority for dates and state changes.
    """
    base = ModelTurnPlan.model_json_schema()
    definitions = base.pop("$defs", {})
    if state_fields is None:
        state_fields = {
            field for ids in STATE_FIELD_IDS.values() for field in ids
        }
    definitions.update(decision_schema_definitions(definitions, state_fields))
    # Match runtime mode/value constraints in generation too, so arithmetic
    # intent mistakes become grounded clarifications, not malformed-plan 503s.
    relative = definitions["RelativeTime"]
    if relative_texts:
        # Choose an exact detected span, not a free-form quotation that can
        # accidentally swallow a suffix (e.g. 最近一年 + 的). The engine still
        # verifies its meaning and rejects incomplete/compound constraints.
        relative["properties"]["text"] = {
            "type": "string",
            "enum": list(relative_texts),
        }
    alternatives = []
    for mode, low, high in (
        ("rolling", 1, 1000),
        ("calendar", -1000, 0),
        ("to_date", 0, 0),
    ):
        variant = copy.deepcopy(relative)
        variant["properties"]["mode"] = {"type": "string", "enum": [mode]}
        variant["properties"]["value"] = {
            "type": "integer",
            "minimum": low,
            "maximum": high,
        }
        alternatives.append(variant)
    next_fiscal_year = [
        text for text in relative_texts if fiscal_year_offset(text) == 1
    ]
    if next_fiscal_year:
        variant = copy.deepcopy(relative)
        variant["properties"].update(
            mode={"type": "string", "enum": ["calendar"]},
            unit={"type": "string", "enum": ["year"]},
            value={"type": "integer", "minimum": 1, "maximum": 1},
            text={"type": "string", "enum": next_fiscal_year},
        )
        alternatives.append(variant)
    definitions["RelativeTime"] = {"anyOf": alternatives}
    if period_positions:
        definitions["PeriodSide"]["properties"]["position"] = {
            "type": "integer",
            "enum": list(period_positions),
        }
    branches = _model_branches(
        base, allow_refine, relative_only, period_positions, typed_conditions
    )
    if ranks:
        branches.extend(_catalog_plan_branches(ranks))
    return _plan_schema(definitions, branches, search_repair)


def _model_branches(
    base, allow_refine, relative_only, period_positions, typed_conditions
):
    branches = []
    for action, reasons in {
        "new_search": ["none"],
        "refine": ["none"],
        "clarify": [
            "ambiguous_time",
            "missing_topic",
        ],
        "reject": ["off_topic", "unsafe"],
    }.items():
        if action == "refine" and not allow_refine:
            continue
        branch = _plan_branch(base, action, reasons, relative_only)
        if typed_conditions and action != "reject":
            _operation_branch(branch)
        elif action in {"new_search", "refine"}:
            _decision_branch(branch, action, period_positions)
        branches.append(branch)
    unsupported = _plan_branch(
        base,
        "clarify",
        ["unsupported_condition", "location_not_supported"],
        relative_only,
    )
    del unsupported["properties"]["clarification"]
    if not typed_conditions:
        branches.insert(-1, unsupported)
    return branches


def _operation_branch(branch):
    fields = branch["properties"]
    branch["properties"] = {
        "action": fields["action"],
        "operations": operation_list_schema(),
    }
    branch["required"] = ["action", "operations"]
    if fields["action"]["enum"] == ["clarify"]:
        branch["properties"]["reason"] = fields["reason"]
        branch["required"].append("reason")


def _plan_schema(definitions, branches, search_repair):
    if search_repair:
        branches = [
            branch
            for branch in branches
            if branch["properties"]["action"]["enum"] != ["clarify"]
        ]
        for branch in branches:
            fields = branch["properties"]
            if (
                fields["action"]["enum"][0] in {"new_search", "refine"}
                and "topic" in fields
            ):
                text_schema = next(
                    rule
                    for rule in fields["topic"]["anyOf"]
                    if rule["type"] == "string"
                )
                fields["topic"] = {**text_schema, "minLength": 1}
    return {"$defs": definitions, "anyOf": branches}


def _catalog_plan_branches(ranks):
    schema = CatalogTurnPlan.model_json_schema()
    for action in schema["properties"]["action"]["enum"]:
        branch = copy.deepcopy(schema)
        fields = branch["properties"]
        fields["action"] = {"type": "string", "enum": [action]}
        fields["record_rank"] = {
            "anyOf": [
                {"type": "integer", "enum": list(ranks)},
                {"type": "null"},
            ]
        }
        yield branch


def _decision_branch(branch, action, period_positions):
    fields = branch["properties"]
    decisions = (
        "NewSearchConditionDecisions"
        if action == "new_search"
        else "ConditionDecisions"
    )
    fields["decisions"] = {"$ref": f"#/$defs/{decisions}"}
    branch["required"].append("decisions")
    if not period_positions:
        del fields["period_selection"]


def _plan_branch(base, action, reasons, relative_only):
    branch = copy.deepcopy(base)
    fields = branch["properties"]
    fields["action"].update(type="string", enum=[action])
    fields["reason"] = {"type": "string", "enum": reasons}
    if action != "clarify":
        del fields["clarification"]
    if relative_only and action in {"new_search", "refine"}:
        fields["time"] = {
            "anyOf": [
                {"$ref": "#/$defs/RelativeTime"},
                {"type": "string", "enum": ["clear"]},
            ]
        }
    # Required in generation, so a model cannot drop a change by
    # omitting the field; recorded plans without it still read as keep.
    branch["required"] = sorted({*branch["required"], "extensions"})
    if action in {"clarify", "reject"}:
        del fields["decisions"]
        del fields["period_selection"]
        del fields["time_clear_text"]
        del fields["resource_target"]
        fields["topic"] = {"type": "null"}
        for key in ("time", "formats", "extensions"):
            fields[key] = {"type": "string", "enum": ["keep"]}
    return branch


UNAVAILABLE = "搜尋暫時無法完成。請稍後重試，本輪條件未變更。"


_MESSAGE_TEXT = {
    "degraded": (
        "目前搜尋人數較多，本輪以原文搜尋。"
        "這則訊息中的條件未套用，也未產生 AI 摘要。"
    ),
    "plan_unavailable": (
        "本輪以原文搜尋。這則訊息中的條件未套用，也未產生 AI 摘要。"
    ),
    "lunar_time_unapplied": (
        "未套用農曆日期篩選。若要限定期間，請輸入國曆日期或起訖範圍。"
    ),
    "ambiguous_time": (
        "想限定哪段時間？可輸入年份、日期範圍，或回覆「不限時間」。"
    ),
    "time_unapplied": "未套用時間條件，也未依新舊排序。",
    "missing_topic": "想找哪一類資料集？例如河川水質或氣候觀測。",
    "direction_topic": "想從哪個主題開始找資料？",
    "direction_narrow": "先搜尋你的研究主題。你可以再指定想深入的方向。",
    "unsupported_condition": (
        "目前無法依這個條件篩選。要改用資料涵蓋期間、格式或副檔名嗎？"
    ),
    "update_date_unsupported": ("日期可依資料涵蓋期間篩選。想查哪段期間？"),
    "previous_conditions": (
        "要把條件改成什麼？請直接寫出日期或格式，例如「改成 CSV」。"
    ),
    "option_reference": (
        "要採用哪個條件？請直接寫出日期或選項，例如「西元 2023 年」。"
    ),
    "format_conflict": "要保留還是排除這個格式或副檔名？",
    "format_not_stated": (
        "要找或排除哪種檔案格式？請直接寫出，例如 CSV 或 PDF。"
    ),
    "format_limit": "每組最多四種格式。要保留哪幾種？",
    "format_parse_limit": "格式條件太多。請縮短描述並列出需要的格式。",
    "time_not_stated": "想限定哪段時間？請直接寫出年份或起訖日期。",
    "time_clear_not_stated": "要保留原本的時間條件，還是取消時間限制？",
    "time_edit_unapplied": "未套用新的時間條件。仍沿用原本的期間。",
    "extension_not_stated": (
        "要找或排除哪個副檔名？請寫出名稱，例如「.abc123」。"
    ),
    "condition_alternatives": "各組條件需分開搜尋。要先查哪一組？",
    "paired_conditions": "目前一次只能用一組條件。",
    "year_exclusion": (
        "時間一次只能設一段連續區間，無法排除單一年份；"
        "涵蓋 {year} 年的資料仍可能出現。"
    ),
    "location_not_supported": "要用哪個地名搜尋？目前未提供附近或距離篩選。",
    "language_unapplied": "目前不支援依語言篩選，結果可能包含其他語言。",
    "place_exclusion_unapplied": "目前不支援排除地點，結果可能包含這些地點。",
    "preference_unapplied": "偏好未作為篩選條件，可在資料集頁面確認。",
    "value_not_answered": (
        "相關資料集可能含有你要的數據，可開啟資料集頁面查閱原始數值。"
    ),
    "file_contents_unavailable": (
        "我無法讀取檔案內容或計算檔案中的數值。可開啟資料集查看原始檔案。"
    ),
    "direct_value_unavailable": "我無法直接回答或比較數值。",
    "recency_order": (
        "同一關聯程度內，依資料涵蓋的最新日期排序。"
        "缺少涵蓋日期時用最後更新日期，沒有日期的資料集排在後面。"
    ),
    "followup_not_answered": (
        "我沒辦法直接回答這個問題。已重新搜尋目前的主題，"
        "可開啟資料集查看內容與欄位。"
    ),
    "followup_not_answered_en": (
        "I can't answer this question directly. I searched the current "
        "topic again. You can open the datasets to check their contents "
        "and fields."
    ),
    "result_contents": (
        "數值需從原始檔案取得。想找哪類數據？例如各測站的水質監測資料。"
    ),
    "off_topic": "請描述你想找的公開資料集。",
    "unsafe": "無法處理這個要求。請描述你想找的公開資料集。",
}


def _message_notice(key, text):
    if key == "followup_not_answered_en":
        return coded("followup_not_answered", text)
    if key in get_args(FixedCode):
        return coded(key, text)
    return coded("clarification", text, kind=key)


MESSAGES = {
    key: _message_notice(key, text) for key, text in _MESSAGE_TEXT.items()
}
