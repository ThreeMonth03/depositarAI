"""Bind the four records of each dataset and replay its derived fields."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from depositarai.ckan_ids import CKAN_UUID

from . import resources, spatial, steps
from .codec import _exact_int, _exact_json_equal, _strict_json
from .document import validate_document
from .errors import BundleError, ProtocolError
from .metadata import MAX_RESOURCES, MetadataError, normalize_package
from .policy import inferred_region_text
from .presentation import (
    declared_identifiers,
    display_row,
    presentation_digest,
)
from .provenance import validate_enrichment_resources

# Catalogs before version 3 have this field. Nothing reads it.
_OLD_FIELDS = {"derived_coverage"}

_CORPUS_KEYS = frozenset(
    {
        "schema_version",
        "dataset_id",
        "name",
        "url",
        "title",
        "notes",
        "remarks",
        "process_step",
        "author",
        "maintainer",
        "organization",
        "tags",
        "groups",
        "keywords",
        "language",
        "data_type",
        "license_id",
        "license_title",
        "temporal",
        "bbox",
        "resources",
        "resource_count",
        "resource_formats",
        "metadata_created",
        "metadata_modified",
        "visibility",
        "state",
        "dataset_type",
    }
)


def _validate_source_and_corpus(
    source: Any, corpus: Any
) -> tuple[str, list[Mapping[str, Any]]]:
    source_id = source.get("id") if isinstance(source, Mapping) else None
    if (
        not isinstance(source_id, str)
        or CKAN_UUID.fullmatch(source_id.casefold()) is None
        or source.get("private") is not False
        or source.get("state") != "active"
        or source.get("type") != "dataset"
    ):
        raise BundleError("catalog source record is invalid")
    if (
        not isinstance(corpus, Mapping)
        or set(corpus)
        - {"extent", "spatial_issues", "repeated_descriptions"}
        - {step.field for step in steps.STEPS}
        - _OLD_FIELDS
        != _CORPUS_KEYS
        or not _exact_int(corpus.get("schema_version"), minimum=2, maximum=2)
        or corpus.get("visibility") != "public"
        or corpus.get("state") != "active"
        or corpus.get("dataset_type") != "dataset"
        or not isinstance(corpus.get("resources"), list)
        or len(corpus["resources"]) > MAX_RESOURCES
        or not _exact_int(corpus.get("resource_count"), maximum=MAX_RESOURCES)
        or corpus["resource_count"] != len(corpus["resources"])
    ):
        raise BundleError("catalog corpus record is invalid")
    source_resources = source.get("resources")
    if source_resources is None:
        source_resources = []
    if (
        not isinstance(source_resources, list)
        or not all(isinstance(entry, Mapping) for entry in source_resources)
        or len(source_resources) != corpus["resource_count"]
    ):
        raise BundleError("catalog source and corpus resource counts disagree")
    return source_id, source_resources


def _validate_dataset_identity(
    source_id: str, corpus: Mapping[str, Any], document: Mapping[str, Any]
) -> None:
    if (
        source_id.casefold() != document["dataset_id"]
        or corpus.get("dataset_id") != document["dataset_id"]
        or corpus.get("name") != document["name"]
        or corpus.get("url") != document["url"]
        or corpus.get("resource_count") != document["resource_count"]
    ):
        raise BundleError("catalog artifacts disagree on dataset identity")


def _validated_enrichment(
    context_row: Any, document: Mapping[str, Any]
) -> list[dict[str, Any]]:
    if (
        not isinstance(context_row, Mapping)
        or set(context_row) != {"schema_version", "dataset_id", "resources"}
        or not _exact_int(
            context_row.get("schema_version"), minimum=1, maximum=1
        )
        or context_row.get("dataset_id") != document["dataset_id"]
    ):
        raise BundleError("catalog resource context row is invalid")
    try:
        enrichment = validate_enrichment_resources(context_row["resources"])
    except ValueError as exc:
        raise BundleError(
            "catalog resource enrichment is invalid: %s" % exc
        ) from exc
    contexts = [entry["context"] for entry in enrichment]
    if not _exact_json_equal(contexts, document["resource_context"]):
        raise BundleError("catalog document and resource context disagree")
    return enrichment


def _validate_context_resources(
    url: str,
    contexts: Sequence[Mapping[str, Any]],
    corpus: Mapping[str, Any],
    source_resources: list[Mapping[str, Any]],
) -> None:
    resources_by_id = {
        resource.get("id"): resource
        for resource in corpus["resources"]
        if isinstance(resource, Mapping)
        and isinstance(resource.get("id"), str)
    }
    source_resource_ids = {
        resource["id"]
        for resource in source_resources
        if isinstance(resource.get("id"), str)
    }
    for context in contexts:
        resource = resources_by_id.get(context["resource_id"])
        if (
            resource is None
            or context["resource_id"] not in source_resource_ids
            or not isinstance(resource.get("format"), str)
            or resource["format"].upper() != context["format"]
            or context["url"]
            != resources.resource_url(url, context["resource_id"])
        ):
            raise BundleError(
                "catalog enrichment does not match its dataset resource"
            )


def _validate_region_projection(
    corpus: Mapping[str, Any], document: Mapping[str, Any]
) -> None:
    if "inferred_regions" not in corpus:
        return
    prefix = inferred_region_text(corpus["inferred_regions"])
    for field in ("important_content", "content"):
        if document[field] != prefix and not document[field].startswith(
            prefix + " "
        ):
            raise BundleError("catalog indexed content omits inferred regions")


def _validate_extent(
    source: Mapping[str, Any],
    corpus: Mapping[str, Any],
    verify_membership: bool,
) -> tuple[Mapping[str, Any], list[str]] | None:
    """Check what the publisher says about the location, and return it."""
    if "extent" not in corpus and "spatial_issues" not in corpus:
        return None
    extent = corpus.get("extent")
    # Only retained publisher geometry can reuse authenticated memberships.
    try:
        codes = (
            spatial.checked_codes(extent.get("codes"))
            if not verify_membership
            and isinstance(extent, dict)
            and extent.get("provenance") == "geometry"
            else None
        )
        if "spatial_issues" in corpus:
            expected, issues = spatial.catalog_extent(
                source, shape_codes=codes
            )
            # Without a shape or a box, the steps say what belongs here.
            if _exact_json_equal(corpus["spatial_issues"], issues) and (
                expected == spatial.UNKNOWN
                or _exact_json_equal(extent, expected)
            ):
                return expected, issues
        else:
            expected, _ = spatial.dataset_extent(
                source.get("spatial"),
                corpus.get("inferred_regions", ()),
                publisher_codes=codes,
            )
            if _exact_json_equal(extent, expected):
                return None
    except (KeyError, TypeError, ValueError):
        pass
    raise BundleError("catalog extent disagrees with the sealed source")


def _validate_steps(
    source: Mapping[str, Any],
    corpus: Mapping[str, Any],
    files: Sequence[str],
    verified: tuple[Mapping[str, Any], list[str]] | None,
    recipe_version: int | None,
) -> None:
    """Run the steps again on the source, and compare what they add."""
    # A catalog without a version may be older than the steps. The oldest have
    # another rule for the extent, which _validate_extent() has checked.
    fields = [
        step.field
        for step in steps.STEPS
        if step.since <= (recipe_version or 0)
        or (step.field in corpus and (verified or step.field != "extent"))
    ]
    if not fields:
        return
    version = recipe_version or steps.version_shown(corpus)
    try:
        _, _, expected = normalize_package(
            source,
            {},
            shape_codes=(),
            verified_spatial=verified,
            files=files,
            recipe_version=version,
        )
    except MetadataError as exc:
        raise BundleError("sealed source metadata is invalid") from exc
    # Before the steps, a nonempty source language suppressed inference
    # even if cleaning removed all its labels.
    if version < 3 and source.get("language"):
        expected.pop("inferred_language", None)
    for field in fields:
        if (field in corpus) != (field in expected) or not _exact_json_equal(
            corpus.get(field), expected.get(field)
        ):
            raise BundleError(
                field.replace("_", " ") + " disagrees with source"
            )


class VerifiedRow(NamedTuple):
    source: Mapping[str, Any]
    corpus: Mapping[str, Any]
    document: Mapping[str, Any]
    presentation: str
    display: Mapping[str, Any]
    identifiers: tuple[tuple[str, str], ...]


def verify_row(
    source_line: bytes,
    corpus_line: bytes,
    document_line: bytes,
    context_line: bytes,
    *,
    verify_membership: bool,
    recipe_version: int | None,
) -> VerifiedRow:
    try:
        source = _strict_json(source_line)
        corpus = _strict_json(corpus_line)
        document = validate_document(_strict_json(document_line))
        context_row = _strict_json(context_line)
    except ProtocolError:
        raise BundleError("catalog artifact JSON is malformed") from None

    source_id, source_resources = _validate_source_and_corpus(source, corpus)
    _validate_dataset_identity(source_id, corpus, document)
    if "repeated_descriptions" in corpus:
        positions = corpus["repeated_descriptions"]
        if (
            not isinstance(positions, list)
            or not positions
            or not all(
                _exact_int(item, maximum=corpus["resource_count"] - 1)
                for item in positions
            )
        ):
            raise BundleError("invalid repeated description positions")
    enrichment = _validated_enrichment(context_row, document)
    files = [entry["index_text"] for entry in enrichment]
    verified_spatial = _validate_extent(source, corpus, verify_membership)
    _validate_steps(source, corpus, files, verified_spatial, recipe_version)
    _validate_region_projection(corpus, document)
    _validate_context_resources(
        document["url"], document["resource_context"], corpus, source_resources
    )
    if any(text not in document["content"] for text in files):
        raise BundleError("catalog indexed content omits resource enrichment")
    identifiers = tuple(declared_identifiers(source))
    display = display_row(corpus, source, identifiers)
    digest = presentation_digest(display, identifiers, enrichment)
    return VerifiedRow(source, corpus, document, digest, display, identifiers)
