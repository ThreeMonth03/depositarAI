"""Compile literal text into bounded queries without Fess or IO imports."""

from __future__ import annotations

import re
import unicodedata

from depositarai.limits import LIMITS

from .errors import UnsafeQueryError
from .policy import _BIDI_CONTROLS

MAX_QUERY_CHARS = LIMITS["questionCharacters"]


MAX_QUERY_BYTES = 4 * MAX_QUERY_CHARS


MAX_QUERY_TERMS = 64


DEFAULT_TOP_K = 5
MAX_TOP_K = 20

# Each branch checks a full window and, for an area, a second window.
# Only half of the second window can add candidates to the first.
AREA_RESERVE = MAX_TOP_K // 2
MAX_BRANCH_HITS = MAX_TOP_K + AREA_RESERVE

# Other-language forms of a query that a search also retrieves with: one
# translation and at most two common synonyms or abbreviations.
MAX_ALTERNATES = 3


_QUERY_OPERATOR_WORDS = frozenset(("AND", "OR", "NOT", "TO"))

HAN = re.compile(
    "[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
    "\U00020000-\U0002ee5f\U0002f800-\U0002fa1f"
    "\U00030000-\U0003347f]"
)
_SPACED_HAN = re.compile(rf"(?<!\w){HAN.pattern}(?:\s+{HAN.pattern})+(?!\w)")


def _join_han(run: re.Match[str]) -> str:
    # A pair in a sentence can be two words, as in「找 自 2022 年」.
    chars = run[0].split()
    if len(chars) == 2 and run[0] != run.string.strip():
        return run[0]
    return "".join(chars)


def meaningful_join(text: str, index: int) -> bool:
    """Keep a joiner within a script or a joined emoji sequence."""
    if text[index] not in "\u200c\u200d" or not 0 < index < len(text) - 1:
        return False
    left, right = text[index - 1], text[index + 1]
    if text[index] == "\u200d" and unicodedata.category(right) == "So":
        return unicodedata.category(left) in {"So", "Sk", "Mn"}
    if right.isascii() or HAN.fullmatch(right):
        return False
    return (
        unicodedata.category(left)[0] in "LM"
        and right.isalpha()
        and not left.isascii()
        and not HAN.fullmatch(left)
    )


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
        and not meaningful_join(normalized, index)
        for index, character in enumerate(normalized)
    ):
        raise UnsafeQueryError("query contains a control character")
    if (
        len(normalized) > MAX_QUERY_CHARS
        or len(normalized.encode("utf-8")) > MAX_QUERY_BYTES
    ):
        raise UnsafeQueryError("query exceeds its size cap")
    # Join only runs of single characters. A space between two words
    # can mark a boundary, and punctuation still separates terms.
    normalized = _SPACED_HAN.sub(_join_han, normalized)
    # Single characters between punctuation look like such a run from here
    # on. Join them too: the API and the index both normalize a query.
    # Removing a joiner can bring two Hangul letters together.
    text = unicodedata.normalize("NFKC", " ".join(_literal_words(normalized)))
    words = _SPACED_HAN.sub(_join_han, text).split()
    terms = [
        term.casefold() if term in _QUERY_OPERATOR_WORDS else term
        for term in words[:MAX_QUERY_TERMS]
    ]
    if not terms:
        raise UnsafeQueryError("query has no words")
    literal = " ".join(terms)
    # Truncation can leave a pair of Han characters as the whole query.
    if len(words) > MAX_QUERY_TERMS:
        return _SPACED_HAN.sub(_join_han, literal)
    return literal


def _literal_words(normalized: str):
    # Keep user text literal across lexical and embedding inputs. Compile to
    # Unicode letters, marks, numbers and underscore only. Punctuation becomes
    # a separator, so ordinary questions remain usable without exposing field,
    # wildcard, range, boolean, boost, or grouping operators.
    literal = []
    for character in normalized:
        category = unicodedata.category(character)[0]
        if character in "\u200c\u200d":
            continue
        if character == "_" or category in ("L", "N"):
            literal.append(character)
        elif category == "M":
            # A discarded symbol takes its marks with it. A selector
            # must not attach to the next word across the separator.
            if literal and literal[-1] != " ":
                literal.append(character)
        else:
            literal.append(" ")
    return "".join(literal).split()
