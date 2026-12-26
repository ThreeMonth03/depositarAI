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
from depositarai.ckan_ids import (
    CKAN_UUID,
    DOI_TEXT,
    citation_id,
    join_wrapped_dois,
)

from .catalog_limits import MAX_PUBLIC_KEYS

# Match whole tokens, including filename and path separators. CJK text can
# directly adjoin an ASCII key. A DOI suffix can also include parentheses.
_TOKEN = re.compile(
    rf"(?P<doi>{DOI_WRAPPER}?{DOI_TEXT})(?![a-z0-9_./%~@+-])"
    r"|(?:https?://|(?:ark|doi):)?[a-z0-9_./%~@+-]+",
    re.I | re.ASCII,
)
_DATE = re.compile(r"[12][0-9]{3}(?:[-./][0-9]{1,4}){0,2}")
_SEPARATORS = re.compile(r"""[\s,.;:() "'“”‘’\[\]「」『』《》〈〉、。]+""")
_UNSPACED_SCRIPTS = ("CJK", "HIRAGANA", "KATAKANA", "BOPOMOFO", "HANGUL")


def _reference(text: str):
    return _SEPARATORS.sub(" ", unicodedata.normalize("NFKC", text)).strip()


def _references(row: Mapping[str, Any], display: Mapping[str, Any]):
    author = display.get("citation", {}).get("author")
    title, publisher = row["title"], row["organization_title"]
    if author and title and publisher:
        for first, second in ((author, title), (title, author)):
            yield _reference(f"{first} {second} {publisher}"), "citation"


def public_key_index(
    documents: Iterable[Mapping[str, Any]],
    persistent: Mapping[str, tuple[tuple[str, str], ...]],
    display: Mapping[str, Mapping[str, Any]] | None = None,
):
    index = {}
    for row in documents:
        identifier = row["dataset_id"]
        keys = (
            (identifier, "uuid"),
            (row["name"], "slug"),
            (row["url"], "slug"),
            *persistent.get(identifier, ()),
            *(_references(row, display[identifier]) if display else ()),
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


def _citation(index: Mapping[str, tuple[str, str] | None], query: str):
    # Only a complete author, title and publisher can identify a reference.
    # Try removing one date, leaving any year printed in the title intact.
    candidates = [query]
    for date in _DATE.finditer(query):
        if date.start() and query[date.start() - 1].isdigit():
            continue
        if query[date.end() : date.end() + 1].isdigit():
            continue
        candidates.append(query[: date.start()] + " " + query[date.end() :])
    found = set()
    for candidate in candidates:
        entry = index.get(_reference(candidate))
        if entry and entry[1] == "citation":
            found.add(entry[0])
    return found.pop() if len(found) == 1 else None


def _trailing_address(query: str):
    for match in _TOKEN.finditer(query):
        if not (
            match["doi"]
            or match[0].lower().startswith(("http://", "https://"))
        ):
            continue
        if not _reference(query[match.end() :]):
            return match
    return None


def _with_address(index: Mapping[str, tuple[str, str] | None], query: str):
    """A trailing DOI or URL must agree with the complete printed citation."""
    match = _trailing_address(query)
    if not match:
        return None
    identifier = _citation(index, query[: match.start()])
    if identifier and {
        key.dataset_id for _, key in _resolve(index, match, ())
    } == {identifier}:
        return identifier
    return None


def reference_kind(query: str):
    """Recognize the shape of a standalone ID or a possible citation."""
    if CKAN_UUID.fullmatch(query.lower()):
        return "uuid"
    match = _TOKEN.search(query)
    if match and match["doi"]:
        outside = query[: match.start()] + query[match.end() :]
        if not _reference(outside):
            return "doi"
    if _DATE.search(query) and _SEPARATORS.search(query):
        return "citation"
    if _trailing_address(query):
        return "citation"
    return None


def verified_public_keys(
    index: Mapping[str, tuple[str, str] | None],
    query: str,
    withdrawn: Collection[str],
):
    """Return only unique, non-withdrawn matches in the latest text."""
    query = citation_id(query) or query
    query = join_wrapped_dois(unicodedata.normalize("NFKC", query))
    if identifier := _citation(index, query) or _with_address(index, query):
        if identifier in withdrawn:
            return ()
        return (PublicKey(query, "citation", identifier),)
    matches = {}
    for match in _TOKEN.finditer(query):
        if _joins_word(query[max(0, match.start() - 1) : match.start()]) or (
            _joins_word(query[match.end() : match.end() + 1])
        ):
            continue
        for key, public in _resolve(index, match, withdrawn):
            matches.setdefault(key, public)
    return tuple(matches.values()) if len(matches) <= MAX_PUBLIC_KEYS else ()
