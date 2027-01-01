"""Fixed catalog wire fields, validation limits and endpoint policy."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from typing import Any, Literal, get_args

CATALOG_LABEL = "depositar-public-dataset"


CATALOG_SEARCH_ROLE = "Rdepositar_catalog"


CATALOG_VIRTUAL_HOST = "depositar_catalog"


BUNDLE_BUILDER_NAME = "search.catalog.build"
INFERRED_CONDITION_ROWS = "inferred_condition_rows"


InferredLanguage = Literal["zho", "eng"]
INFERRED_LANGUAGES = get_args(InferredLanguage)


MAX_INFERRED_REGIONS = 8


def inferred_region_text(regions: Iterable[Mapping[str, str]]):
    """Project derived region names into the existing indexed text fields."""
    names = dict.fromkeys(
        region[field] for region in regions for field in ("county", "town")
    )
    return "推定地區 " + " ".join(names) if names else ""


MAX_CATALOG_LABEL = 512
MAX_FACET_OPTIONS = 32
_LINK_FLAGS = re.IGNORECASE | re.ASCII
_LINK_PREFIX = re.compile(r"\b(?:mailto:|www\.)", _LINK_FLAGS)
_SCHEME_TOKEN = re.compile(r"[a-z0-9+.-]+", _LINK_FLAGS)
_SCHEME_START = re.compile(r"\b[a-z]", _LINK_FLAGS)
_DOMAIN_LABEL = re.compile(r"[a-z0-9-]+", _LINK_FLAGS)
_DOMAIN_START = re.compile(r"\b[a-z0-9-]", _LINK_FLAGS)
_DOMAIN_SUFFIX = re.compile(r"[a-z]{2,63}\b", _LINK_FLAGS)


def _contains_domain(value: str):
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


def _contains_link(value: str):
    return (
        _LINK_PREFIX.search(value) is not None
        or any(
            value.startswith("://", token.end())
            and _SCHEME_START.search(value, *token.span())
            for token in _SCHEME_TOKEN.finditer(value)
        )
        or _contains_domain(value)
    )


def label_order(label: str):
    """Sort labels by case-folded spelling, then by their original spelling."""
    return label.casefold(), label


def catalog_label(value: Any):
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
MAX_DOCUMENT_LINE_BYTES = 2 * 1024 * 1024


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


# Older readers check the producer identity's shape and include it in the
# bundle ID. Reserve a namespace in that field for versioned producers.
_RECIPE_PREFIX = b"depositar-recipe-version".hex()


def recipe_source_identity(version: int) -> str:
    """Encode a recipe version in the legacy manifest's producer field."""
    return f"{_RECIPE_PREFIX}{version:016x}"


def bundle_recipe_version(source_identity: str) -> int | None:
    """Read the version from a validated producer identity."""
    if source_identity.startswith(_RECIPE_PREFIX):
        return int(source_identity[len(_RECIPE_PREFIX) :], 16)
    return None


# Keep this at RECIPE_VERSION. The search API can't import the builder.
NEWEST_RECIPE = 8


def needs_newer_program(recipe_version: int | None) -> bool:
    """Say whether a newer version of the program built this catalog.

    This one could load it, but refuse some of what the index finds.
    """
    return (recipe_version or 0) > NEWEST_RECIPE


def valid_bundle_builder(builder: Any) -> bool:
    return (
        isinstance(builder, Mapping)
        and set(builder) == {"name", "source_sha256", "python_minimum"}
        and builder.get("name") == BUNDLE_BUILDER_NAME
        and isinstance(builder.get("source_sha256"), str)
        and SHA256_RE.fullmatch(builder["source_sha256"]) is not None
        and bundle_recipe_version(builder["source_sha256"]) != 0
    )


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
