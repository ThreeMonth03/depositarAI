"""Pure metadata validation shared by retrieval results and wire schemas."""

from typing import Any, Mapping
import unicodedata

from search.planning.predicates import date_bounds, project

COVERAGE_KEYS = frozenset({"start", "end", "status"})
COVERAGE_SOURCES = ("metadata", "title")


def bounded_text(value: Any, maximum: int) -> bool:
    if type(value) is not str or len(value) > maximum:
        return False
    try:
        encoded = value.encode("utf-8", "strict")
    except UnicodeError:
        return False
    return (
        encoded.decode("utf-8", "strict") == value
        and unicodedata.normalize("NFKC", value) == value
        and not any(
            unicodedata.category(character) in {"Cc", "Cf", "Cs"}
            for character in value
        )
    )


def coverage_status(start: Any, end: Any) -> str:
    """Return the status two coverage endpoints have on a card."""
    known = sum(side is not None for side in (start, end))
    try:
        low = date_bounds(start) if start is not None else None
        high = date_bounds(end) if end is not None else None
    except ValueError:
        return "invalid"
    if low is not None and high is not None and low[0] > high[1]:
        return "invalid"
    return ("absent", "partial", "complete")[known]


def card_coverage(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return the coverage a card shows for one dataset's condition metadata.

    It is the declared coverage or, when the condition check used it, the
    period the title names; ``source`` says which. It is never a
    publication or query date.
    """
    source = project(document)["time_source"]
    dates = document["title_coverage" if source == "title" else "temporal"]
    start, end = dates["start"], dates["end"]
    return {
        "start": start,
        "end": end,
        "status": coverage_status(start, end),
        "source": source,
    }


def validate_temporal_coverage(value: Any) -> dict[str, Any]:
    """Validate shown coverage without
    borrowing publication or query dates.

    ``source`` is optional for older captures, where it is the metadata;
    a title's period is always complete.
    """
    if type(value) is not dict or set(value) - {"source"} != COVERAGE_KEYS:
        raise ValueError("invalid temporal coverage")
    source = value.get("source", "metadata")
    if (
        type(source) is not str
        or source not in COVERAGE_SOURCES
        or (source == "title" and value["status"] != "complete")
    ):
        raise ValueError("invalid temporal coverage source")
    if any(
        endpoint is not None
        and (not bounded_text(endpoint, 128) or not endpoint)
        for endpoint in (value["start"], value["end"])
    ):
        raise ValueError("invalid temporal coverage endpoint")
    if type(value["status"]) is not str or value["status"] != coverage_status(
        value["start"], value["end"]
    ):
        raise ValueError("inconsistent temporal coverage status")
    return dict(value)
