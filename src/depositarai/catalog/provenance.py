"""Check private extraction records against their public resource cards."""

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .resources import (
    MAX_EXCERPT_CHARS,
    MAX_INDEX_TEXT_CHARS,
    MAX_RESOURCES,
    resource_text,
    resource_url,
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
        type(item) is not dict
        or item.keys() - {"csv_read"} != _ENRICHMENT_FIELDS
        for item in value
    ):
        raise ValueError("invalid resource enrichment fields")
    contexts = validate_resource_context([item["context"] for item in value])
    return [
        _validated_entry(item, context)
        for item, context in zip(value, contexts, strict=True)
    ]


def source_has_resources(
    source: Sequence[Mapping[str, Any]], contexts: Sequence[Mapping[str, Any]]
):
    """Require the exact source IDs before any text normalization."""
    ids = {item["id"] for item in source if isinstance(item.get("id"), str)}
    return all(item["resource_id"] in ids for item in contexts)


def matches_resource(
    context: Mapping[str, Any],
    resource: Mapping[str, Any] | None,
    dataset_url: str,
):
    """Match a validated context to its dataset's file by format and URL."""
    return (
        resource is not None
        and isinstance(resource.get("format"), str)
        and resource["format"].upper() == context["format"]
        and context["url"] == resource_url(dataset_url, context["resource_id"])
    )


def _bind_csv_read(item: Mapping[str, Any], copied: dict[str, Any]) -> None:
    layout = copied["context"].get("csv_layout")
    if layout is None and "csv_read" not in item:
        return
    if layout is None or type(item.get("csv_read")) is not dict:
        raise ValueError("missing CSV provenance")
    facts = dict(layout)
    del facts["positions"]
    facts["input_sha256"] = copied["content_sha256"]
    if item["csv_read"] != facts or any(
        type(item["csv_read"][key]) is not type(value)
        for key, value in facts.items()
    ):
        raise ValueError("CSV settings disagree with file provenance")
    copied["csv_read"] = facts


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
    _bind_csv_read(item, copied)
    return copied
