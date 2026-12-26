"""Validate and normalize the text of a query before anything reads it."""

from __future__ import annotations

import unicodedata

from depositarai.catalog.errors import UnsafeQueryError
from depositarai.catalog.query import (
    MAX_QUERY_CHARS,
    meaningful_join,
    normalize_query,
)
from depositarai.ckan_ids import citation_id, join_wrapped_dois


def read_query(query: object) -> tuple[str, None] | tuple[None, str]:
    """Return the normalized query or the reason it cannot be read."""
    if not isinstance(query, str) or not 1 <= len(query) <= MAX_QUERY_CHARS:
        return None, "query length"
    if any(
        unicodedata.category(c) in {"Cf", "Cs"}
        and not meaningful_join(query, index)
        for index, c in enumerate(query)
    ):
        return None, "query invisible characters"
    query = " ".join(unicodedata.normalize("NFKC", query).split())
    if not 1 <= len(query) <= MAX_QUERY_CHARS or any(
        unicodedata.category(c) == "Cc" for c in query
    ):
        return None, "query characters"
    # A literal search must be possible even when the planner is unavailable.
    # Keep the full message for the planner, including punctuation.
    try:
        normalize_query(query)
    except UnsafeQueryError:
        return None, "query characters"
    return query, None


def read_message(query: object):
    """Clean pasted text once, keeping the original size limit."""
    if not isinstance(query, str):
        return None, "query length"
    if identifier := citation_id(query):
        return identifier, None
    if len(query) > MAX_QUERY_CHARS:
        return None, "query length"
    text = query.translate(str.maketrans("", "", "\u200b\ufeff\u00ad"))
    text = "".join(
        c
        for index, c in enumerate(text)
        if c not in "\u200d" or meaningful_join(text, index)
    )
    normalized, error = read_query(text)
    if normalized is None or not ("\n" in text or "\r" in text):
        return normalized, error
    # Count the paste before joining a DOI, but keep physical line breaks
    # until the join so a space between words cannot become part of the ID.
    return read_query(join_wrapped_dois(text))


def message_refusal(data: object) -> str:
    """Use only fixed reasons, even when validation includes the input."""
    if isinstance(data, dict) and "query" in data:
        reason = read_message(data["query"])[1]
        if reason:
            return reason
    return "invalid_request"


def checked_message(query: str) -> str:
    normalized, error = read_message(query)
    if normalized is None:
        raise ValueError(error)
    return normalized


def checked_query(query: object) -> str:
    normalized, error = read_query(query)
    if normalized is None:
        raise ValueError(error)
    return normalized
