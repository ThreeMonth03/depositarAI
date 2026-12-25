"""Compile literal text into bounded queries without Fess or IO imports."""

from __future__ import annotations

import unicodedata

from depositarai.limits import LIMITS

from .errors import UnsafeQueryError
from .policy import _BIDI_CONTROLS

MAX_QUERY_CHARS = LIMITS["questionCharacters"]


MAX_QUERY_BYTES = 4 * MAX_QUERY_CHARS


MAX_QUERY_TERMS = 64


MAX_TOP_K = 20

# Each branch checks a full window and, for an area, a second window.
# Only half of the second window can add candidates to the first.
AREA_RESERVE = MAX_TOP_K // 2
MAX_BRANCH_HITS = MAX_TOP_K + AREA_RESERVE

# Other-language forms of a query that a search also retrieves with: one
# translation and at most two common synonyms or abbreviations.
MAX_ALTERNATES = 3


_QUERY_OPERATOR_WORDS = frozenset(("AND", "OR", "NOT", "TO"))


def normalize_query(value: str) -> str:
    """Return the first 64 words of a text, without any search operator.

    :raises UnsafeQueryError: when no word is left, or when the text is too
        long or has invisible characters.
    """
    if not isinstance(value, str):
        raise UnsafeQueryError("query must be text")
    normalized = unicodedata.normalize("NFKC", value)
    if any(character in _BIDI_CONTROLS for character in normalized):
        raise UnsafeQueryError("query contains a bidi control")
    if any(
        unicodedata.category(character) in ("Cc", "Cf")
        for character in normalized
    ):
        raise UnsafeQueryError("query contains a control character")
    if (
        len(normalized) > MAX_QUERY_CHARS
        or len(normalized.encode("utf-8")) > MAX_QUERY_BYTES
    ):
        raise UnsafeQueryError("query exceeds its size cap")
    # Keep user text literal across lexical and embedding inputs. Compile to
    # Unicode letters, marks, numbers and underscore only. Punctuation becomes
    # a separator, so ordinary questions remain usable without exposing field,
    # wildcard, range, boolean, boost, or grouping operators.
    literal = "".join(
        character
        if character == "_"
        or character.isspace()
        or unicodedata.category(character)[:1] in ("L", "M", "N")
        else " "
        for character in normalized
    )
    # A variation selector after an emoji is a mark, but on its own
    # it supplies no searchable word. Keep marks attached to a word.
    words = [
        term
        for term in literal.split()
        if any(char.isalnum() or char == "_" for char in term)
    ]
    terms = [
        term.casefold() if term in _QUERY_OPERATOR_WORDS else term
        for term in words[:MAX_QUERY_TERMS]
    ]
    if not terms:
        raise UnsafeQueryError("query has no words")
    return " ".join(terms)
