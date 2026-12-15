"""Validate and normalize user queries before planning or retrieval."""

import unicodedata


def read_query(query):
    """Return the normalized query or the reason it cannot be read."""
    if not isinstance(query, str) or not 1 <= len(query) <= 512:
        return None, "query length"
    if any(unicodedata.category(c) in {"Cf", "Cs"} for c in query):
        return None, "query invisible characters"
    query = " ".join(unicodedata.normalize("NFKC", query).split())
    if not 1 <= len(query) <= 512 or any(
        unicodedata.category(c) == "Cc" for c in query
    ):
        return None, "query characters"
    return query, None


def checked_query(query):
    normalized, error = read_query(query)
    if error is not None:
        raise ValueError(error)
    return normalized
