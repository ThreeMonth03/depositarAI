"""Check private extraction records against their public resource cards."""

import re
from collections.abc import Mapping
from typing import Any

from .resources import (
    MAX_EXCERPT_CHARS,
    MAX_INDEX_TEXT_CHARS,
    MAX_RESOURCES,
    resource_text,
    validate_resource_context,
)

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_ENRICHMENT_FIELDS = {
    "context",
    "index_text",
    "profile_sha256",
    "source_manifest_sha256",
    "content_sha256",
    "extractor_image_id",
    "extractor_source_sha256",
    "acquired_at",
    "truncated",
}


def _sha256(value: Any) -> str:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("invalid resource provenance digest")
    return value


def validate_enrichment_resources(value: Any) -> list[dict[str, Any]]:
    """Validate sealed private provenance and its exact public projection."""
    if type(value) is not list or len(value) > MAX_RESOURCES:
        raise ValueError("invalid resource enrichment list")
    if any(
        type(item) is not dict or set(item) != _ENRICHMENT_FIELDS
        for item in value
    ):
        raise ValueError("invalid resource enrichment fields")
    contexts = validate_resource_context([item["context"] for item in value])
    return [
        _validated_entry(item, context)
        for item, context in zip(value, contexts, strict=True)
    ]


def _validated_entry(
    item: Mapping[str, Any], context: dict[str, Any]
) -> dict[str, Any]:
    index_text = resource_text(
        item["index_text"], MAX_INDEX_TEXT_CHARS, required=True
    )
    if (
        context["format"] == "CSV"
        and index_text != " ".join(context["columns"])
    ) or (
        context["format"] == "PDF"
        and context["excerpt"] != index_text[:MAX_EXCERPT_CHARS]
    ):
        raise ValueError("resource index text disagrees with public context")
    image = item["extractor_image_id"]
    if type(image) is not str or not image.startswith("sha256:"):
        raise ValueError("invalid resource extractor image")
    _sha256(image[7:])
    if type(item["acquired_at"]) is not int or item["acquired_at"] < 0:
        raise ValueError("invalid resource acquisition time")
    if type(item["truncated"]) is not bool:
        raise ValueError("invalid resource truncation flag")
    copied: dict[str, Any] = {
        "context": context,
        "index_text": index_text,
        "extractor_image_id": image,
        "acquired_at": item["acquired_at"],
        "truncated": item["truncated"],
    }
    for name in (
        "profile_sha256",
        "source_manifest_sha256",
        "content_sha256",
        "extractor_source_sha256",
    ):
        copied[name] = _sha256(item[name])
    return copied
