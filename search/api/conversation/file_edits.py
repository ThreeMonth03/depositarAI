"""Define and apply typed file condition edits."""

import re
from typing import Annotated, Literal, TypeVar, overload

from pydantic import Field, field_validator

from search.catalog.formats import MAX_EXTENSION_CHARS, literal_extension
from search.planning.conditions import FORMAT_SPELLINGS, FORMATS, FormatName

from ..retrieval.schemas import (
    CatalogCondition,
    ExtensionCondition,
    FormatCondition,
)
from ..shared.schemas import StrictModel

MAX_FORMAT_VALUES = 4

FORMAT_FULL_NAMES = {
    "JUPYTER NOTEBOOK": "IPYNB",
    "JUPYTER 筆記本": "IPYNB",
    "JUPYTER 笔记本": "IPYNB",
    "SPSS SYSTEM FILE": "SAV",
    "SPSS 系統檔": "SAV",
    "SPSS 系统文件": "SAV",
    "COMPRESSED QGIS PROJECT": "QGZ",
    "QGIS 壓縮專案": "QGZ",
    "QGIS 压缩项目": "QGZ",
    "壓縮的 QGIS 專案": "QGZ",
    "压缩的 QGIS 项目": "QGZ",
    "QGIS 的壓縮專案": "QGZ",
    "QGIS 的压缩项目": "QGZ",
    "MATLAB MAT FILE": "MAT",
    "MATLAB MAT 檔": "MAT",
    "MATLAB MAT 文件": "MAT",
    "NETCDF": "NC",
    "NETWORK COMMON DATA FORM": "NC",
    "PORTABLE DOCUMENT FORMAT": "PDF",
    "PORTABLE NETWORK GRAPHICS": "PNG",
    "SCALABLE VECTOR GRAPHICS": "SVG",
    "TAGGED IMAGE FILE FORMAT": "TIFF",
    "EXTENSIBLE MARKUP LANGUAGE": "XML",
    # https://www.ogc.org/standards/kml/
    "KEYHOLE MARKUP LANGUAGE": "KML",
    # https://www.ogc.org/standards/gml/
    "GEOGRAPHY MARKUP LANGUAGE": "GML",
    # https://www.topografix.com/gpx.asp
    "GPS EXCHANGE FORMAT": "GPX",
    # https://learn.microsoft.com/en-us/office/compatibility/office-file-format-reference
    "OPENDOCUMENT SPREADSHEET": "ODS",
    # https://www.loc.gov/preservation/digital/formats/fdd/fdd000398.shtml
    "OFFICE OPEN XML SPREADSHEET": "XLSX",
    # https://www.rfc-editor.org/info/rfc4180
    "COMMA SEPARATED VALUES": "CSV",
    # https://www.iana.org/assignments/media-types/text/tab-separated-values
    "TAB SEPARATED VALUES": "TSV",
    # https://www.rfc-editor.org/info/rfc8259
    "JAVASCRIPT OBJECT NOTATION": "JSON",
    # https://www.loc.gov/preservation/digital/formats/fdd/fdd000531.shtml
    "TAPE ARCHIVE": "TAR",
    # https://www.loc.gov/preservation/digital/formats/fdd/fdd000450.shtml
    "ROSHAL ARCHIVE": "RAR",
}
FORMAT_ALIASES = {
    **FORMAT_SPELLINGS,
    **FORMAT_FULL_NAMES,
    "JPG": "JPEG",
    "TIF": "TIFF",
    "HTM": "HTML",
    "YML": "YAML",
    "SHAPEFILE": "SHP",
    "MARKDOWN": "MD",
    "EXCEL": "XLSX",
    "WORD": "DOCX",
    "逗號分隔": "CSV",
    "逗号分隔": "CSV",
}
FORMAT_SPECIFIER = re.compile(
    r"(?:\s|[,，:：–—-]|\bfiles?\b|[檔档]案?|格式)*"
    r"(?:\bspecifically\b|\bnamely\b|i\.e\.|具體[為为]|指定|也就是)?"
    r"[\s,:：]*",
    re.I,
)
_FORMAT_NAME_SPACING = re.compile(r"[-\s]+")
FORMAT_WAIVER = (
    r"lift format restrictions|(?:[檔档]案(?:格式)?|文件格式|格式)\s*"
    r"(?:[隨随]意|不拘)|什[麼么]格式都行|不限格式|any formats? works?"
    r"|(?:file )?format doesn[’']t matter"
)


def format_word_values(word: str) -> tuple[str, ...]:
    """Map a matched format word to its canonical values."""
    word = _FORMAT_NAME_SPACING.sub(" ", word.upper())
    if word.startswith("SPREADSHEET") or word.endswith(("試算表", "试算表")):
        return ("CSV", "XLSX")
    if word.startswith(("可編輯", "可编辑", "EDITABLE ")):
        return ("DOCX",)
    if (
        word.endswith("S")
        and word not in FORMATS
        and (word[:-1] in FORMATS or word[:-1] in FORMAT_ALIASES)
    ):
        word = word[:-1]
    return (FORMAT_ALIASES.get(word, word),)


def specifies_spreadsheet(family, member):
    return (
        family == {"CSV", "XLSX"}
        and len(member) == 1
        and member
        <= {
            "CSV",
            "XLSX",
            "XLS",
            "ODS",
            "TSV",
        }
    )


REPLACEMENT = r"改成|改[為为]|改拿|[換换]成"
_DROP_EXCLUSION = r"(?:取消|解除|移除)"
_REPLACE_EXCLUSION = (
    r"(?:只|僅|仅)\s*+排除|(?:把\s*+)?排除(?:清單|清单|群組|群组)?"
    rf"\s*+(?:{REPLACEMENT})"
)
_ADD_EXCLUSION = (
    r"排除|剔除|略過|略过|跳過|跳过|不含|不要(?!只)|不包括|不包含|"
    r"不需要|不用|除了|\b(?:exclud(?:e|es|ing)|except(?:\s++for)?|without|"
    r"omit(?:ting)?|skip(?:ping)?|no|not(?!\s+(?:only|just|limited\s+to)\b)|"
    r"(?:do not|don['’]t)\s+(?:include|use|want|need))\b"
)
_EXCLUSION_START = rf"{_DROP_EXCLUSION}|{_REPLACE_EXCLUSION}|{_ADD_EXCLUSION}"
_EXCLUSION_END = (
    rf"(?=(?:[嗎吗呢吧]\s*)?(?:$|[,;、。!?]|\.(?:\s|$)|{_EXCLUSION_START}))"
)
NEGATIVE_OPERATION = rf"{_ADD_EXCLUSION}|不[選选]|不使用|不是|避免"


def exclusion_pattern(operand):
    """Compile the same edit wording for format names and suffix operands."""
    lists = (
        rf"(?:{_REPLACE_EXCLUSION})\s*+(?P<replace>{operand})"
        rf"|{_DROP_EXCLUSION}\s*+排除\s*+(?P<remove_prefix>{operand})"
        rf"|{_DROP_EXCLUSION}\s*+(?P<remove_suffix>{operand})\s*+(?:的\s*+)?排除"
        rf"|(?P<clear>{_DROP_EXCLUSION}\s*+(?:所有\s*+)?排除(?:清[單单])?)"
        rf"\s*{_EXCLUSION_END}"
    )
    concession = (
        rf"(?:除了|不是)\s*+{operand}\s*+[,]?\s*+"
        r"(?:也(?:要|可|[沒没][關关][係系]|行|好)|[還还]要)"
    )
    forward = (
        rf"(?<!whether or )(?!(?:{concession}))"
        rf"(?:{NEGATIVE_OPERATION})\s*+(?P<add>{operand})"
    )
    ending = r"\s*+(?:的\s*+)?(?:都\s*+)?(?:[請请]\s*+)?"
    reverse = (
        rf"(?P<postposed>{operand}){ending}(?:{NEGATIVE_OPERATION})"
        rf"\s*+{_EXCLUSION_END}"
    )
    join = r"(?:但(?:是)?|也|[並并且]|以及|\b(?:but|and)\b)\s*+"
    return re.compile(rf"(?:{join})?(?:{lists}|{forward}|{reverse})", re.I)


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


class FormatConflict(ValueError):
    """One value would be both required and excluded."""


def remove_excluded_inclusion(edit, current, values):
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


_Group = TypeVar(
    "_Group", bound=FormatCondition | ExtensionCondition | CatalogCondition
)


@overload
def apply_format_edit(
    current: FormatCondition | None, edit
) -> FormatCondition | None: ...


@overload
def apply_format_edit(
    current: _Group | None, edit, condition: type[_Group]
) -> _Group | None: ...


def apply_format_edit(
    current: FormatCondition | ExtensionCondition | CatalogCondition | None,
    edit,
    condition: type[
        FormatCondition | ExtensionCondition | CatalogCondition
    ] = FormatCondition,
) -> FormatCondition | ExtensionCondition | CatalogCondition | None:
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
    return condition.model_validate(
        {"mode": mode, "include": include, "exclude": exclude}
    )


_FileEdit = TypeVar(
    "_FileEdit", bound=FormatEdit | ExtensionEdit | Literal["keep", "clear"]
)


def canonical_format_edit(
    value: _FileEdit,
) -> _FileEdit | Literal["keep", "clear"]:
    """Collapse an edit that keeps or clears both groups to one keyword."""
    if (
        isinstance(value, (FormatEdit, ExtensionEdit))
        and value.include == value.exclude
    ):
        if value.include == "keep":
            return "keep"
        if value.include == "clear":
            return "clear"
    return value
