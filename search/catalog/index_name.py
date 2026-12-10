"""Physical index identities for both catalog generations."""

import re

from search.catalog.policy import SHA256_RE


CATALOG_INDEX_PREFIX = "depositar-catalog."
DIRECT_INDEX = re.escape(CATALOG_INDEX_PREFIX) + r"[0-9a-f]{64}"
LEGACY_INDEX = r"fess\.[0-9]{14,20}"
PHYSICAL_INDEX = rf"(?:{DIRECT_INDEX}|{LEGACY_INDEX})"


def catalog_index(bundle_id):
    if type(bundle_id) is not str or SHA256_RE.fullmatch(bundle_id) is None:
        raise ValueError("catalog bundle ID is invalid")
    return CATALOG_INDEX_PREFIX + bundle_id


def valid_catalog_index(index, bundle_id=None):
    return type(index) is str and (
        re.fullmatch(LEGACY_INDEX, index) is not None
        or re.fullmatch(DIRECT_INDEX, index) is not None
        and (
            bundle_id is None
            or index.removeprefix(CATALOG_INDEX_PREFIX) == bundle_id
        )
    )
