"""Check the Fess document and freeze the exact form used by the index."""

import hashlib
import unicodedata
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from depositarai.ckan_ids import CKAN_UUID

from . import resources
from .codec import _canonical_json, _exact_int
from .errors import BundleError
from .layout import FESS_FIELD_ALLOWLIST
from .policy import (
    _BIDI_CONTROLS,
    CATALOG_LABEL,
    CATALOG_SEARCH_ROLE,
    CATALOG_VIRTUAL_HOST,
)


def _safe_text(value: Any, maximum: int) -> str:
    if not isinstance(value, str) or len(value) > maximum or "\x00" in value:
        raise BundleError("catalog document text field is invalid")
    if unicodedata.normalize("NFKC", value) != value:
        raise BundleError("catalog document text is not NFKC-normalized")
    if value.isprintable():
        return value
    if any(character in _BIDI_CONTROLS for character in value):
        raise BundleError("catalog document contains a bidi control")
    if any(
        unicodedata.category(character) in ("Cc", "Cf") for character in value
    ):
        raise BundleError("catalog document contains a control character")
    return value


def checked_labels(
    value: Any, *, maximum_items: int = 256, maximum_chars: int = 1024
) -> list[str]:
    if not isinstance(value, list) or len(value) > maximum_items:
        raise BundleError("catalog document array field is invalid")
    result = [_safe_text(item, maximum_chars) for item in value]
    if len(result) != len(set(result)):
        raise BundleError("catalog document array contains duplicates")
    return result


def validate_document(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != FESS_FIELD_ALLOWLIST:
        raise BundleError(
            "catalog document does not match its exact field allowlist"
        )
    dataset_id = value.get("dataset_id")
    if (
        not isinstance(dataset_id, str)
        or CKAN_UUID.fullmatch(dataset_id) is None
    ):
        raise BundleError("catalog dataset identifier is malformed")
    result = dict(value)
    result["name"] = _safe_text(result["name"], 256)
    if not resources.is_dataset_url(result["url"], result["name"]):
        raise BundleError(
            "catalog document URL is outside the site of the catalog"
        )
    for field, maximum in (
        ("title", 512),
        ("notes", 32_768),
        ("important_content", 16_384),
        ("content", 50_000),
        ("mimetype", 256),
        ("filetype", 128),
        ("organization_id", 512),
        ("organization_name", 512),
        ("organization_title", 512),
        ("license_id", 512),
        ("license_title", 512),
        ("metadata_created", 128),
        ("metadata_modified", 128),
    ):
        result[field] = _safe_text(result[field], maximum)
    for field, maximum_items in (
        ("tags", 128),
        ("groups", 64),
        ("resource_formats", 256),
    ):
        result[field] = checked_labels(
            result[field], maximum_items=maximum_items
        )
    if not _exact_int(result.get("resource_count"), maximum=100_000):
        raise BundleError("catalog resource count is invalid")
    try:
        result["resource_context"] = resources.validate_resource_context(
            result["resource_context"]
        )
    except ValueError as exc:
        raise BundleError(
            "catalog resource context is invalid: %s" % exc
        ) from exc
    if (
        result.get("label") != [CATALOG_LABEL]
        or result.get("lang") != ["auto"]
        or result.get("role") != [CATALOG_SEARCH_ROLE]
        or result.get("boost") != 1.0
        or type(result.get("boost")) is not float
        or result.get("virtual_host") != [CATALOG_VIRTUAL_HOST]
        or result.get("mimetype") != "text/plain"
        or result.get("filetype") != "txt"
    ):
        raise BundleError("catalog document fixed Fess fields are invalid")
    return result


def _freeze_context(context: Mapping[str, Any]):
    result = {**context, "columns": tuple(context["columns"])}
    if layout := context.get("csv_layout"):
        result["csv_layout"] = MappingProxyType(
            {**layout, "positions": tuple(layout["positions"])}
        )
    return MappingProxyType(result)


def freeze_document(
    document: Mapping[str, Any],
    bundle_id: str,
) -> Mapping[str, Any]:
    document_sha256 = hashlib.sha256(_canonical_json(document)).hexdigest()
    outbound = dict(document)
    outbound["depositar_bundle_id"] = bundle_id
    outbound["depositar_document_sha256"] = document_sha256
    outbound["resource_context"] = tuple(
        _freeze_context(context) for context in document["resource_context"]
    )
    return MappingProxyType(
        {
            key: tuple(value) if isinstance(value, list) else value
            for key, value in outbound.items()
        }
    )
