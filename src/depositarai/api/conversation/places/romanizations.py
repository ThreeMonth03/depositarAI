"""Alternate spellings for the English place scanner."""

from depositarai.catalog.names import WORDS, one_of, register, word_lines
from depositarai.catalog.regions import COUNTY_SOURCES, county_key
from depositarai.catalog.spatial import areas

PLAIN_PUNCTUATION = str.maketrans("’‘ʻ‐‑–", "'''---")


def _key(word: str):
    return " ".join(word.casefold().translate(PLAIN_PUNCTUATION).split())


def _row(source: str, row: str):
    fields = row.split("\t")
    if len(fields) != 3 or not fields[1].strip():
        raise ValueError(
            f"{source} expected three fields, code, suffix and names"
        )
    code, suffix, names = fields
    if code not in areas():
        raise ValueError(f"{source} expected an area code")
    for name in names.split("|"):
        if not name.strip():
            raise ValueError(f"{source} expected a name between bars")
        yield name, code
        if suffix != "-":
            yield f"{name} {suffix}", code


def _spellings() -> dict[str, str]:
    seen = COUNTY_SOURCES.copy()
    forms: dict[str, str] = {}
    for table in sorted(WORDS.glob("*/romanizations.tsv")):
        for source, row in word_lines(table):
            for word, code in _row(source, row):
                token = _key(word)
                register(seen, county_key(token), word, (code,), source)
                forms[token] = code
    return forms


_CODES = _spellings()
PATTERN = (
    r"(?<![\w-])"
    + one_of(_CODES)
    .replace(r"\ ", r"\s+")
    .replace(r"\-", "[-‐‑–]")
    .replace("'", "['’‘ʻ]")
    + r"(?![\w-]|\s+(?:city|county|district|township)\b)"
)


def codes(word: str) -> tuple[str, ...]:
    key = _key(word)
    return (_CODES[key],) if key in _CODES else ()
