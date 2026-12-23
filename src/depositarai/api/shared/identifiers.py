"""Resolve bounded, literal public identifiers from a verified catalog."""

import re
import unicodedata
from dataclasses import dataclass
from types import MappingProxyType

from depositarai.eligibility import DATASET_ID

MAX_PUBLIC_KEYS = 3

_DOI_TEXT = r"10\.[0-9]{4,9}/[a-z0-9._/%~+;()-]+"
_DOI = re.compile(_DOI_TEXT, re.I | re.ASCII)
_DOI_WRAPPER = r"(?:https?://(?:dx\.)?doi\.org/|doi:)"
_DOI_PREFIX = re.compile("^" + _DOI_WRAPPER, re.I)
_ARK = re.compile(r"ark:/?[0-9]+/[a-z0-9._/%~+-]+", re.I | re.ASCII)
# Match whole tokens, including filename and path separators. CJK text can
# directly adjoin an ASCII key. A DOI suffix can also include parentheses.
_TOKEN = re.compile(
    rf"{_DOI_WRAPPER}?{_DOI_TEXT}(?![a-z0-9_./%~@+-])"
    r"|(?:https?://|(?:ark|doi):)?[a-z0-9_./%~@+-]+",
    re.I | re.ASCII,
)
_DATE = re.compile(r"[12][0-9]{3}(?:[-./][0-9]{1,4}){0,2}")
_CATALOG_ORIGIN = "https://data.depositar.io"
_UNSPACED_SCRIPTS = ("CJK", "HIRAGANA", "KATAKANA", "BOPOMOFO", "HANGUL")


@dataclass(frozen=True)
class PublicKey:
    value: str
    kind: str
    dataset_id: str


def _key(value):
    if DATASET_ID.fullmatch(value.lower()):
        return value.lower()
    if value.startswith(_CATALOG_ORIGIN + "/dataset/"):
        return value.removeprefix(_CATALOG_ORIGIN)
    doi = _DOI_PREFIX.sub("", value, count=1)
    return doi.lower() if _DOI.fullmatch(doi) else value


def declared_identifiers(source):
    """Read only explicit dataset-level persistent identifiers."""
    ark = source.get("ark")
    if isinstance(ark, str) and len(ark) <= 256 and _ARK.fullmatch(ark):
        yield ark, "ark"
    for field in ("doi", "url"):
        value = source.get(field)
        if isinstance(value, str) and len(value) <= 256:
            doi = _DOI_PREFIX.sub("", value, count=1)
            if _DOI.fullmatch(doi):
                yield doi, "doi"


def public_key_index(documents, source_records):
    persistent = {
        row["id"].lower(): tuple(declared_identifiers(row))
        for row in source_records
    }
    index = {}
    for row in documents:
        identifier = row["dataset_id"]
        keys = (
            (identifier, "uuid"),
            (row["name"], "slug"),
            (row["url"], "slug"),
            *persistent.get(identifier, ()),
        )
        for value, kind in keys:
            value = _key(value)
            if value not in index:
                index[value] = (identifier, kind)
            elif index[value] and index[value][0] != identifier:
                index[value] = None
    return MappingProxyType(index)


def _joins_word(character):
    return (
        bool(character)
        and unicodedata.category(character)[0] in "LMN"
        and not unicodedata.name(character, "").startswith(_UNSPACED_SCRIPTS)
    )


def verified_public_keys(index, query, withdrawn):
    """Return only unique, non-withdrawn matches in the latest text."""
    matches = {}
    for match in _TOKEN.finditer(query):
        if _joins_word(query[max(0, match.start() - 1) : match.start()]) or (
            _joins_word(query[match.end() : match.end() + 1])
        ):
            continue
        value = match.group()
        key = _key(value)
        if key not in index and value.endswith("."):
            # A sentence terminator is allowed after an otherwise whole key.
            value = value[:-1]
            key = _key(value)
        if _DATE.fullmatch(key) or not (entry := index.get(key)):
            continue
        identifier, kind = entry
        if identifier not in withdrawn:
            matches.setdefault(
                (identifier, key), PublicKey(value, kind, identifier)
            )
    return tuple(matches.values()) if len(matches) <= MAX_PUBLIC_KEYS else ()
