"""Resolve bounded, literal public identifiers from a verified catalog."""

import re
import unicodedata
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from depositarai.catalog.presentation import (
    DOI_TEXT,
    DOI_WRAPPER,
    declared_identifiers,
    public_key,
)

from .catalog_limits import MAX_PUBLIC_KEYS

# Match whole tokens, including filename and path separators. CJK text can
# directly adjoin an ASCII key. A DOI suffix can also include parentheses.
_TOKEN = re.compile(
    rf"{DOI_WRAPPER}?{DOI_TEXT}(?![a-z0-9_./%~@+-])"
    r"|(?:https?://|(?:ark|doi):)?[a-z0-9_./%~@+-]+",
    re.I | re.ASCII,
)
_DATE = re.compile(r"[12][0-9]{3}(?:[-./][0-9]{1,4}){0,2}")
_UNSPACED_SCRIPTS = ("CJK", "HIRAGANA", "KATAKANA", "BOPOMOFO", "HANGUL")


@dataclass(frozen=True)
class PublicKey:
    value: str
    kind: str
    dataset_id: str


def public_key_index(
    documents: Iterable[Mapping[str, Any]],
    source_records: Iterable[Mapping[str, Any]],
):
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
            value = public_key(value)
            if value not in index:
                index[value] = (identifier, kind)
            elif index[value] and index[value][0] != identifier:
                index[value] = None
    return MappingProxyType(index)


def _joins_word(character: str):
    return (
        bool(character)
        and unicodedata.category(character)[0] in "LMN"
        and not unicodedata.name(character, "").startswith(_UNSPACED_SCRIPTS)
    )


def verified_public_keys(
    index: Mapping[str, tuple[str, str] | None],
    query: str,
    withdrawn: Collection[str],
):
    """Return only unique, non-withdrawn matches in the latest text."""
    matches = {}
    for match in _TOKEN.finditer(query):
        if _joins_word(query[max(0, match.start() - 1) : match.start()]) or (
            _joins_word(query[match.end() : match.end() + 1])
        ):
            continue
        value = match.group()
        key = public_key(value)
        if key not in index and value.endswith("."):
            # A sentence terminator is allowed after an otherwise whole key.
            value = value[:-1]
            key = public_key(value)
        if _DATE.fullmatch(key) or not (entry := index.get(key)):
            continue
        identifier, kind = entry
        if identifier not in withdrawn:
            matches.setdefault(
                (identifier, key), PublicKey(value, kind, identifier)
            )
    return tuple(matches.values()) if len(matches) <= MAX_PUBLIC_KEYS else ()
