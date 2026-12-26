"""Alternate spellings for the English place scanner."""

import re
from pathlib import Path


def _spellings() -> dict[str, str]:
    table = Path(__file__).with_suffix(".tsv")
    forms: dict[str, str] = {}
    for row in table.read_text(encoding="utf-8").splitlines():
        if row.startswith("#"):
            continue
        code, suffix, names = row.split("\t")
        for name in names.split("|"):
            forms[name] = code
            if suffix != "-":
                forms[f"{name} {suffix}"] = code
    return forms


_CODES = _spellings()
_NAMES = sorted(_CODES, key=len, reverse=True)
PATTERN = (
    r"(?<![\w-])(?:"
    + "|".join(map(re.escape, _NAMES))
    .replace(r"\ ", r"\s+")
    .replace("'", "['’]")
    + r")(?![\w-]|\s+(?:city|county|district|township)\b)"
)


def codes(word: str) -> tuple[str, ...]:
    key = " ".join(word.lower().replace("’", "'").split())
    return (_CODES[key],) if key in _CODES else ()
