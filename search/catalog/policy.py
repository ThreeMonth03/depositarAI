"""Fixed catalog wire fields, validation limits and endpoint policy."""

from __future__ import annotations

import re
import unicodedata
from calendar import monthrange
from collections.abc import Mapping
from datetime import date
from typing import Literal, get_args

CATALOG_LABEL = "depositar-public-dataset"


CATALOG_SEARCH_ROLE = "Rdepositar_catalog"


CATALOG_VIRTUAL_HOST = "depositar_catalog"


BUNDLE_BUILDER_NAME = "search.catalog.build"
INFERRED_CONDITION_ROWS = "inferred_condition_rows"


CatalogField = Literal["publisher", "data_type", "language"]
CATALOG_FIELDS: tuple[CatalogField, ...] = get_args(CatalogField)

InferredLanguage = Literal["zho", "eng"]
INFERRED_LANGUAGES = get_args(InferredLanguage)


def effective_languages(row):
    """Use the inferred label only in the absence of published labels."""
    inferred = row.get("inferred_language")
    return row.get("language", ()) or ((inferred,) if inferred else ())


MAX_INFERRED_REGIONS = 8


def inferred_region_text(regions):
    """Project derived region names into the existing indexed text fields."""
    names = dict.fromkeys(
        region[field] for region in regions for field in ("county", "town")
    )
    return "推定地區 " + " ".join(names) if names else ""


_YEAR_TEXT = r"(?:19[5-9][0-9]|20[0-9]{2})"
_ENDPOINT = (
    _YEAR_TEXT + r"(?:-[0-9]{1,2}(?:-[0-9]{1,2})?"
    r"|年(?:[0-9]{1,2}月(?:[0-9]{1,2}日)?)?)?"
)
_RANGE = (
    r"(?<![0-9A-Za-z./+-])(?P<start>" + _ENDPOINT + r")"
    r"\s*(?:[-~～〜–—至到]|\bto\b)\s*(?P<end>" + _ENDPOINT + r")"
    r"(?![0-9A-Za-z/+]|[.-][0-9])"
)
_GREGORIAN_RANGE = re.compile(_RANGE, re.IGNORECASE)
_COVERAGE_RANGE = re.compile(
    r"(?:資料涵蓋(?:期間|時間)?|涵蓋期間|涵蓋時間|觀測期間|資料期間|"
    r"時間範圍|\b(?:temporal\s+coverage|coverage\s+(?:period|dates)|"
    r"observation\s+period|data\s+(?:coverage|span))\b)"
    r"\s*(?:(?:為|自|從|from)\s*)?[:：]?\s*"
    r"(?:(?:為|自|從|from)\s*)?" + _RANGE,
    re.IGNORECASE,
)
_INDEPENDENT_YEAR = re.compile(r"(?<![0-9A-Za-z])[0-9]{4}(?![0-9A-Za-z])")
_TITLE_AMBIGUITY = re.compile(
    r"民國|年度|學年|學期|計[畫劃]|預測|預估|推估|未來|出版|發行|"
    r"版[本次]|\b(?:copyright|edition|fiscal|forecast|projection|"
    r"scenario|version)\b",
    re.IGNORECASE,
)
_LINK_TEXT = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)


def _period_endpoint(text):
    parts = tuple(map(int, re.findall(r"[0-9]+", text)))
    year, month, day = (parts + (1, 1))[:3]
    first = date(year, month, day)
    if len(parts) == 1:
        return str(year), "year", first, date(year, 12, 31)
    if len(parts) == 2:
        last = date(year, month, monthrange(year, month)[1])
        return first.isoformat()[:7], "month", first, last
    return first.isoformat(), "day", first, first


def _candidate_period(matches, latest, *, source):
    pairs = {(match["start"], match["end"]) for match in matches}
    try:
        candidates = {
            (_period_endpoint(start), _period_endpoint(end))
            for start, end in pairs
        }
    except ValueError:
        return None
    if len(candidates) != 1:
        return None
    [(start, end)] = candidates
    if start[2] > end[3] or end[3].year > latest:
        return None
    return {
        "start": start[0],
        "end": end[0],
        "source": source,
        "start_precision": start[1],
        "end_precision": end[1],
    }


def _title_period(title, latest):
    if _TITLE_AMBIGUITY.search(title):
        return None
    period = _candidate_period(
        _GREGORIAN_RANGE.finditer(title), latest, source="title"
    )
    if not period:
        return None
    first, last = int(period["start"][:4]), int(period["end"][:4])
    if any(
        1950 <= int(year) <= 2099 and not first <= int(year) <= last
        for year in _INDEPENDENT_YEAR.findall(title)
    ):
        return None
    return period


def derived_coverage(corpus):
    """Derive a period from explicit description wording or a title range.

    Keep the publisher's coverage and resource filename years independent.
    Precision describes the exact portions printed in the source.
    """
    if any(corpus["temporal"].get(key) for key in ("start", "end")):
        return None
    modified = corpus["metadata_modified"]
    if not isinstance(modified, str) or not re.match(r"[0-9]{4}\b", modified):
        return None
    latest = int(modified[:4]) + 1
    title = _title_period(_LINK_TEXT.sub(" ", corpus["title"]), latest)
    notes = _LINK_TEXT.sub(" ", corpus["notes"])
    matches = tuple(_COVERAGE_RANGE.finditer(notes))
    if not matches:
        return title
    description = _candidate_period(matches, latest, source="description")
    if (
        description
        and title
        and any(
            not (
                description[key].startswith(title[key])
                or title[key].startswith(description[key])
            )
            for key in ("start", "end")
        )
    ):
        return None
    return description


MAX_CATALOG_LABEL = 512
MAX_FACET_OPTIONS = 32
_LINK_FLAGS = re.IGNORECASE | re.ASCII
_LINK_PREFIX = re.compile(r"\b(?:mailto:|www\.)", _LINK_FLAGS)
_SCHEME_TOKEN = re.compile(r"[a-z0-9+.-]+", _LINK_FLAGS)
_SCHEME_START = re.compile(r"\b[a-z]", _LINK_FLAGS)
_DOMAIN_LABEL = re.compile(r"[a-z0-9-]+", _LINK_FLAGS)
_DOMAIN_START = re.compile(r"\b[a-z0-9-]", _LINK_FLAGS)
_DOMAIN_SUFFIX = re.compile(r"[a-z]{2,63}\b", _LINK_FLAGS)


def _contains_domain(value):
    previous_end = -2
    has_prefix = False
    for label in _DOMAIN_LABEL.finditer(value):
        start, end = label.span()
        continues = start == previous_end + 1 and value[previous_end] == "."
        if continues and has_prefix and _DOMAIN_SUFFIX.match(value, start):
            return True
        has_prefix = (continues and has_prefix) or bool(
            _DOMAIN_START.search(value, start, end)
        )
        previous_end = end
    return False


def _contains_link(value):
    return (
        _LINK_PREFIX.search(value) is not None
        or any(
            value.startswith("://", token.end())
            and _SCHEME_START.search(value, *token.span())
            for token in _SCHEME_TOKEN.finditer(value)
        )
        or _contains_domain(value)
    )


def catalog_label(value):
    """Accept complete plain-text catalog filter labels."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_CATALOG_LABEL
        and value == " ".join(value.split())
        and unicodedata.normalize("NFKC", value) == value
        and not any(
            unicodedata.category(character) in {"Cc", "Cf", "Cs"}
            for character in value
        )
        # Fess masks every email-like token. Facets omit the whole label.
        and "@" not in value
        and "[email removed]" not in value
        and "...[truncated]" not in value
        and not _contains_link(value)
    )


MAX_DOCUMENTS = 10_000


MAX_INVENTORY_PAGE = 100


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


# Older readers check the producer identity's shape and include it in the
# bundle ID. Reserve a namespace in that field for versioned producers.
_RECIPE_PREFIX = b"depositar-recipe-version".hex()
MAX_RECIPE_VERSION = 2**64 - 1


def recipe_source_identity(version: int) -> str:
    """Encode a recipe version in the legacy manifest's producer field."""
    return f"{_RECIPE_PREFIX}{version:016x}"


def bundle_recipe_version(source_identity: str) -> int | None:
    """Read the version from a validated producer identity."""
    if source_identity.startswith(_RECIPE_PREFIX):
        return int(source_identity[len(_RECIPE_PREFIX) :], 16)
    return None


def valid_bundle_builder(builder) -> bool:
    return (
        isinstance(builder, Mapping)
        and set(builder) == {"name", "source_sha256", "python_minimum"}
        and builder.get("name") == BUNDLE_BUILDER_NAME
        and isinstance(builder.get("source_sha256"), str)
        and SHA256_RE.fullmatch(builder["source_sha256"]) is not None
        and bundle_recipe_version(builder["source_sha256"]) != 0
    )


NONCE_RE = re.compile(r"^[0-9a-f]{12}$")


ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,1000}$")


_BIDI_CONTROLS = frozenset(
    chr(value)
    for value in (
        0x061C,
        0x200E,
        0x200F,
        0x202A,
        0x202B,
        0x202C,
        0x202D,
        0x202E,
        0x2066,
        0x2067,
        0x2068,
        0x2069,
    )
)
