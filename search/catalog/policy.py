"""Fixed catalog wire fields, validation limits and endpoint policy."""

from __future__ import annotations

import re
from typing import Literal, get_args
import unicodedata


CATALOG_LABEL = "depositar-public-dataset"


CATALOG_SEARCH_ROLE = "Rdepositar_catalog"


CATALOG_VIRTUAL_HOST = "depositar_catalog"


BUNDLE_BUILDER_NAME = "search.catalog.build"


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


MAX_CATALOG_LABEL = 512
MAX_FACET_OPTIONS = 32
_CATALOG_LINK = re.compile(
    r"\b(?:[a-z][a-z0-9+.-]*://|mailto:|www\.)"
    r"|\b(?:[a-z0-9-]+\.)+[a-z]{2,63}\b",
    re.IGNORECASE | re.ASCII,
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
        and not _CATALOG_LINK.search(value)
    )


MAX_DOCUMENTS = 10_000


MAX_INVENTORY_PAGE = 100


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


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
