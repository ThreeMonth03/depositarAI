"""Validate, size and project the card fields shared with the website."""

import unicodedata
from collections.abc import Iterable, Mapping
from typing import Any

from depositarai.api.shared.catalog_limits import MAX_CARD_LANGUAGES
from depositarai.catalog.choices import Text
from depositarai.catalog.licences import LICENCE, card_licence, licence_name
from depositarai.catalog.policy import (
    MAX_CATALOG_LABEL,
    SHA256_RE,
    catalog_label,
)
from depositarai.catalog.query import MAX_TOP_K
from depositarai.catalog.resources import MAX_RESOURCE_NAME_CHARS
from depositarai.catalog.search_terms import catalog_comparison_key
from depositarai.conditions.predicates import (
    date_bounds,
    project_time,
)
from depositarai.serialization import canonical_json

# Keep these values aligned with the catalog normalization limits.
DISPLAY_STRING_LIMITS = {
    "notes": 32_768,
    "remarks": 32_768,
    "process_step": 32_768,
    "resource_name": 512,
    "resource_description": 16_384,
    "resource_url": 2_048,
    "list_item": 512,
}

MAX_CARD_PRESENTATION_BYTES = 10 * 1024
COVERAGE_KEYS = frozenset({"start", "end", "status"})
COVERAGE_SOURCES = ("metadata", "title")
MAX_SUMMARY_CHARS = 320
MAX_FILES_IN_SUMMARY = 2
# A sealed dataset can carry 256 resource rows.
MAX_MISSING_LINKS = 256
MAX_MISSING_NAME_CHARS = 80
MIN_FILENAME_YEAR = 1950
MAX_FILENAME_YEAR = 2099
MAX_FILENAME_YEARS = MAX_FILENAME_YEAR - MIN_FILENAME_YEAR + 1
MAX_MISSING_NAMES_CHARS = 1600
MAX_TURN_PRESENTATION_BYTES = MAX_TOP_K * MAX_CARD_PRESENTATION_BYTES
MAX_CITATION_TEXT = 512
MAX_CITATION_DOI = 256
MAX_TURN_CITATION_BYTES = MAX_TOP_K * (
    2 * MAX_CITATION_TEXT * 4 + MAX_CITATION_DOI + 64
)
MISSING_LINK = "此目錄未提供檔案連結"
SUMMARY_LABELS = {
    "remarks": ("摘自資料集備註", "From dataset remarks"),
    "process_step": ("摘自處理步驟", "From processing steps"),
    "resource_description": ("摘自資源說明", "From resource descriptions"),
    "archived_extract": ("摘自檔案內容", "From archived file contents"),
}
NO_LICENCE = Text("沒有標示授權", "No licence listed")


_LANGUAGE_FIELD = b',"language":'
MAX_TURN_LANGUAGE_BYTES = MAX_TOP_K * (
    len(_LANGUAGE_FIELD)
    + 1  # Opening bracket. Each item includes quotes and a comma or bracket.
    + MAX_CARD_LANGUAGES * (4 * MAX_CATALOG_LABEL + 3)
)


def validate_published_languages(value: Any) -> list[str]:
    """Validate and copy publisher-supplied language labels for a card."""
    if (
        type(value) is not list
        or len(value) > MAX_CARD_LANGUAGES
        or not all(catalog_label(label) for label in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError("invalid published languages")
    return list(value)


# The turn uses compact JSON. Each optional field needs its comma and
# quoted name, but the newline in a disk record costs nothing here.
# For example, ,"language":["中文"] adds 22 UTF-8 bytes.
def published_language_bytes(labels: list[str]) -> int:
    """Count the optional card field in the compact UTF-8 turn JSON."""
    if not labels:
        return 0
    return len(_LANGUAGE_FIELD) + len(canonical_json(labels)) - 1


def card_presentation_bytes(value: Mapping[str, Any] | None):
    """Count the optional presentation object in compact turn JSON."""
    if not value:
        return 0
    return len(b',"presentation":') + len(canonical_json(value)) - 1


def card_citation_bytes(value: Mapping[str, Any] | None):
    if not value:
        return 0
    return len(b',"citation":') + len(canonical_json(value)) - 1


def bounded_text(value: Any, maximum: int) -> bool:
    # 中文 fits a limit of two characters even though UTF-8 needs six bytes.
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


def _valid_excerpt(value: object):
    return bool(value) and bounded_text(value, MAX_SUMMARY_CHARS)


def _valid_summary(value: object):
    return (
        type(value) is dict
        and set(value) == {"source", "text"}
        and type(value["source"]) is str
        and value["source"] in SUMMARY_LABELS
        and _valid_excerpt(value["text"])
    )


def _valid_file_descriptions(value: object):
    return (
        type(value) is list
        and 1 <= len(value) <= MAX_FILES_IN_SUMMARY
        and all(
            type(item) is dict
            and set(item) == {"name", "text"}
            and bool(item["name"])
            and bounded_text(item["name"], MAX_RESOURCE_NAME_CHARS)
            and _valid_excerpt(item["text"])
            for item in value
        )
        and len({catalog_comparison_key(item["text"]) for item in value})
        == len(value)
    )


def _valid_years(value: object):
    return (
        type(value) is list
        and 1 <= len(value) <= MAX_FILENAME_YEARS
        and all(
            type(year) is int
            and MIN_FILENAME_YEAR <= year <= MAX_FILENAME_YEAR
            for year in value
        )
        and value == sorted(set(value))
    )


def _valid_file_names(value: object):
    return (
        type(value) is list
        and 1 <= len(value) <= MAX_FILES_IN_SUMMARY
        and all(
            bounded_text(name, MAX_RESOURCE_NAME_CHARS)
            and name
            and name == " ".join(name.split())
            for name in value
        )
    )


def _valid_missing_links(value: object):
    return (
        type(value) is list
        and 1 <= len(value) <= MAX_MISSING_LINKS
        and all(bounded_text(name, MAX_MISSING_NAME_CHARS) for name in value)
        and sum(map(len, value)) <= MAX_MISSING_NAMES_CHARS
    )


def _valid_duplicate_key(value: object):
    return type(value) is str and SHA256_RE.fullmatch(value)


PRESENTATION_FIELDS = {
    "summary": (_valid_summary, dict),
    "file_descriptions": (_valid_file_descriptions, list),
    "file_names": (_valid_file_names, list),
    "process_step": (_valid_excerpt, str),
    "filename_years": (_valid_years, list),
    "missing_links": (_valid_missing_links, list),
    "duplicate_key": (_valid_duplicate_key, str),
}


def validate_card_presentation(value: object):
    """Check and copy the optional data carried by a result card."""
    if (
        type(value) is not dict
        or value.keys() - PRESENTATION_FIELDS.keys()
        or {"summary", "file_descriptions"} <= value.keys()
    ):
        raise ValueError("invalid card presentation")
    copy = {}
    for key, item in value.items():
        validate, constructor = PRESENTATION_FIELDS[key]
        if not validate(item):
            raise ValueError("invalid card presentation")
        copy[key] = (
            [dict(entry) for entry in item]
            if key == "file_descriptions"
            else constructor(item)
        )
    if card_presentation_bytes(copy) > MAX_CARD_PRESENTATION_BYTES:
        raise ValueError("card presentation exceeds its byte budget")
    return copy


def separate_copies(
    cards: Iterable[tuple[int, Mapping[str, Any] | None]],
    seen_keys: set[str],
) -> tuple[list[int], list[int]]:
    """Split cards into representatives and copies, updating seen_keys.

    A card without a key always stands alone. Retrieval starts fresh for
    each relevance and condition group. The website carries keys forward
    so a copy of a relevant card follows distinct weaker cards.
    """
    representatives, copies = [], []
    for index, presentation in cards:
        key = (presentation or {}).get("duplicate_key")
        if key and key in seen_keys:
            copies.append(index)
        else:
            representatives.append(index)
            if key:
                seen_keys.add(key)
    return representatives, copies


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


def card_coverage(
    document: Mapping[str, Any], *, projected: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Return the coverage a card shows for one dataset's condition metadata.

    It is the declared coverage or, when the condition check used it, the
    period the title names; ``source`` says which. It is never a
    publication or query date.
    """
    source = (projected or project_time(document))["time_source"]
    dates = document["title_coverage" if source == "title" else "temporal"]
    start, end = dates["start"], dates["end"]
    return {
        "start": start,
        "end": end,
        "status": coverage_status(start, end),
        "source": source,
    }


def licence_line(
    document: Mapping[str, Any], metadata: Mapping[str, Any]
) -> Text:
    """Say in both languages, for an answer, what the card says of it."""
    licence = card_licence(document, metadata)
    if licence is None:
        return NO_LICENCE
    name = licence_name(licence)
    zh, en = LICENCE.label
    return Text(f"{zh} — {name.zh}", f"{en} — {name.en}")


def validate_card_licence(value: Any) -> dict[str, str] | None:
    """Validate and copy the licence of a card."""
    if value is None:
        return None
    if type(value) is not dict or len(value) != 1:
        raise ValueError("invalid card licence")
    ((kind, text),) = value.items()
    if (
        kind not in ("id", "text")
        or not text
        or not bounded_text(text, MAX_CATALOG_LABEL)
        or (kind == "id" and text not in LICENCE.value_labels)
    ):
        raise ValueError("invalid card licence")
    return {kind: text}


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
