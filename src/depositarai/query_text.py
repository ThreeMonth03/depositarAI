"""Validate and normalize the text of a query before anything reads it."""

from __future__ import annotations

import unicodedata

from depositarai.catalog.query import MAX_QUERY_CHARS


def read_query(query: object) -> tuple[str, None] | tuple[None, str]:
    """Return the normalized query or the reason it cannot be read."""
    if not isinstance(query, str) or not 1 <= len(query) <= MAX_QUERY_CHARS:
        return None, "query length"
    if any(unicodedata.category(c) in {"Cf", "Cs"} for c in query):
        return None, "query invisible characters"
    query = " ".join(unicodedata.normalize("NFKC", query).split())
    if not 1 <= len(query) <= MAX_QUERY_CHARS or any(
        unicodedata.category(c) == "Cc" for c in query
    ):
        return None, "query characters"
    return query, None


def checked_query(query: object) -> str:
    normalized, error = read_query(query)
    if normalized is None:
        raise ValueError(error)
    return normalized
