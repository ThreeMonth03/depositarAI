"""Names of the catalog indexes and of their query users."""

from __future__ import annotations

import re

from depositarai.catalog.policy import SHA256_RE

CATALOG_INDEX_PREFIX = "depositar-catalog."
GENERATION = r"[0-9a-f]{16}"
DIRECT_INDEX_ID = rf"[0-9a-f]{{64}}(?:-{GENERATION})?"
DIRECT_INDEX = re.escape(CATALOG_INDEX_PREFIX) + DIRECT_INDEX_ID
QUERY_USER = "depositar_filtered"


def catalog_index(bundle_id: str, generation: str | None = None):
    if type(bundle_id) is not str or SHA256_RE.fullmatch(bundle_id) is None:
        raise ValueError("catalog bundle ID is invalid")
    index = CATALOG_INDEX_PREFIX + bundle_id
    if generation is None:
        return index
    if (
        type(generation) is not str
        or re.fullmatch(GENERATION, generation) is None
    ):
        raise ValueError("catalog generation is invalid")
    return f"{index}-{generation}"


def scoped_query_user(index: str):
    if re.fullmatch(DIRECT_INDEX, index) is None:
        raise ValueError("scoped query user needs a direct index")
    return f"{QUERY_USER}_{index.removeprefix(CATALOG_INDEX_PREFIX)}"


def valid_catalog_index(index: str | None, bundle_id: str | None = None):
    return (
        type(index) is str
        and re.fullmatch(DIRECT_INDEX, index) is not None
        and (
            bundle_id is None
            or index.removeprefix(CATALOG_INDEX_PREFIX).split("-", 1)[0]
            == bundle_id
        )
    )
