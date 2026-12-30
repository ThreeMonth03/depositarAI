"""Read format names and file edits in the visitor's words."""

import re

from depositarai.catalog.names import format_key, format_names
from depositarai.conditions.query import FORMATS

FORMAT_WORDS = {
    kind: {format_key(word): values for word, values in names.items()}
    for kind, names in format_names(FORMATS).items()
}
FORMAT_ALIASES = {
    word: values[0]
    for kind in ("bare", "names", "office", "literal")
    for word, values in FORMAT_WORDS[kind].items()
}
FORMAT_SPECIFIER = re.compile(
    r"(?:\s|[,，:：–—-]|\bfiles?\b|[檔档]案?|格式)*"
    r"(?:\bspecifically\b|\bnamely\b|i\.e\.|具體[為为]|指定|也就是)?"
    r"[\s,:：]*",
    re.I,
)


def format_word_values(word: str) -> tuple[str, ...]:
    """Map a matched format word to its canonical values."""
    word = format_key(word)
    singular = word.removesuffix("S")
    if singular in FORMAT_WORDS["spreadsheet"]:
        return FORMAT_WORDS["spreadsheet"][singular]
    if singular in FORMAT_WORDS["editable"]:
        return FORMAT_WORDS["editable"][singular]
    if (
        word.endswith("S")
        and word not in FORMATS
        and (word[:-1] in FORMATS or word[:-1] in FORMAT_ALIASES)
    ):
        word = word[:-1]
    if word in FORMAT_ALIASES:
        return (FORMAT_ALIASES[word],)
    if word in FORMATS or word in FORMAT_WORDS["mixed"]:
        return (word,)
    return ()


def specifies_spreadsheet(family: set[str], member: set[str]):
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


def exclusion_pattern(operand: str):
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
