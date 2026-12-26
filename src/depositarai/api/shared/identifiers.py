"""Resolve bounded, literal public identifiers from a verified catalog."""

import re
import unicodedata
from collections.abc import Collection, Iterable, Iterator, Mapping
from types import MappingProxyType
from typing import Any

from depositarai.catalog.presentation import (
    DOI_WRAPPER,
    PublicKey,
    public_key,
)
from depositarai.ckan_ids import DOI_TEXT, join_wrapped_dois

from .catalog_limits import MAX_PUBLIC_KEYS

# Match whole tokens, including filename and path separators. CJK text can
# directly adjoin an ASCII key. A DOI suffix can also include parentheses.
_TOKEN = re.compile(
    rf"(?P<doi>{DOI_WRAPPER}?{DOI_TEXT})(?![a-z0-9_./%~@+-])"
    r"|(?:https?://|(?:ark|doi):)?[a-z0-9_./%~@+-]+",
    re.I | re.ASCII,
)
_DATE = re.compile(r"[12][0-9]{3}(?:[-./][0-9]{1,4}){0,2}")
_UNSPACED_SCRIPTS = ("CJK", "HIRAGANA", "KATAKANA", "BOPOMOFO", "HANGUL")


def public_key_index(
    documents: Iterable[Mapping[str, Any]],
    persistent: Mapping[str, tuple[tuple[str, str], ...]],
):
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


def _readings(match: re.Match[str]) -> Iterator[str]:
    value = match[0]
    yield value
    if not match["doi"]:
        if value.endswith("."):
            yield value[:-1]
        return

    # A publisher can use sentence punctuation in a DOI. Try the printed
    # form too, and stop peeling as soon as a closing parenthesis belongs
    # to the suffix. In particular, (…/gauge(2)) must keep (2).
    surplus = value.count(")") - value.count("(")
    while value.endswith((".", ";")) or (surplus > 0 and value.endswith(")")):
        surplus -= value.endswith(")")
        value = value[:-1]
        yield value


def _resolve(
    index: Mapping[str, tuple[str, str] | None],
    match: re.Match[str],
    withdrawn: Collection[str],
):
    for value in _readings(match):
        key = public_key(value)
        if key not in index:
            continue
        entry = index[key]
        if entry and not _DATE.fullmatch(key) and entry[0] not in withdrawn:
            identifier, kind = entry
            source = match["doi"] if kind == "doi" else None
            yield (identifier, key), PublicKey(value, kind, identifier, source)
        if not match["doi"]:
            break


def verified_public_keys(
    index: Mapping[str, tuple[str, str] | None],
    query: str,
    withdrawn: Collection[str],
):
    """Return only unique, non-withdrawn matches in the latest text."""
    query = join_wrapped_dois(unicodedata.normalize("NFKC", query))
    matches = {}
    for match in _TOKEN.finditer(query):
        if _joins_word(query[max(0, match.start() - 1) : match.start()]) or (
            _joins_word(query[match.end() : match.end() + 1])
        ):
            continue
        for key, public in _resolve(index, match, withdrawn):
            matches.setdefault(key, public)
    return tuple(matches.values()) if len(matches) <= MAX_PUBLIC_KEYS else ()
