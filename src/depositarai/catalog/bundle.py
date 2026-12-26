"""Verify a catalog on disk and build local lookups for its records."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field as data_field
from functools import cached_property
from pathlib import Path
from types import MappingProxyType
from typing import Any, Optional

from . import layout
from .choices import group_by_values
from .codec import RecordedEmbeddingIdentity
from .condition_projection import condition_entry
from .document import freeze_document
from .errors import BundleError
from .manifest import read_bundle_files
from .metadata import STRING_LIMITS, _clean_unicode
from .presentation import public_key, repeated_descriptions
from .public_values import citation_text
from .rows import VerifiedRow, verify_row


def _citation(row: VerifiedRow):
    fields = {}
    author = row.corpus["author"]
    if (
        isinstance(author, str)
        and len(author) <= STRING_LIMITS["person"]
        and (name := citation_text(author))
    ):
        fields["author"] = name
    version = row.source.get("version")
    if type(version) in (str, int):
        text = citation_text(_clean_unicode(str(version), {}), version=True)
        if text and len(text) <= STRING_LIMITS["list_item"]:
            fields["version"] = text
    dois = [value for value, kind in row.identifiers if kind == "doi"]
    if len({public_key(doi) for doi in dois}) == 1:
        fields["doi"] = dois[0]
    return MappingProxyType(fields)


def _validate_extent_totals(
    documents: Mapping[str, Mapping[str, Any]], manifest: Mapping[str, Any]
) -> None:
    counts = {}
    for row in documents.values():
        if extent := row.get("extent"):
            kind = "extent_" + extent["provenance"]
            counts[kind] = counts.get(kind, 0) + 1
    expected = {
        key: count
        for key, count in manifest["normalization_counters"].items()
        if key.startswith("extent_")
        and key != "extent_invalid_geometry"
        and count
    }
    if counts != expected:
        raise BundleError("catalog extent counts differ from the manifest")


def _validate_repeated_descriptions(
    records: list[Mapping[str, Any]], recipe_version: int | None
):
    repeated = (
        repeated_descriptions(records) if (recipe_version or 0) >= 5 else {}
    )
    if any(
        row.get("repeated_descriptions") != repeated.get(row["dataset_id"])
        for row in records
    ):
        raise BundleError("repeated descriptions differ from catalog")


@dataclass(frozen=True)
class CatalogBundle:
    bundle_id: str
    manifest_sha256: str
    documents: tuple[Mapping[str, Any], ...]
    by_url: Mapping[str, Mapping[str, Any]]
    condition_metadata: Mapping[str, Mapping[str, Any]]
    recipe_version: Optional[int] = None
    embedding_identity: Optional[RecordedEmbeddingIdentity] = None
    source_records_sha256: str = ""
    presentation: Mapping[str, str] = data_field(default_factory=dict)
    display: Mapping[str, Mapping[str, Any]] = data_field(default_factory=dict)
    identifiers: Mapping[str, tuple[tuple[str, str], ...]] = data_field(
        default_factory=dict
    )

    @cached_property
    def by_id(self) -> Mapping[str, Mapping[str, Any]]:
        """Look up a document by the unique ID verified at load time."""
        return MappingProxyType(
            {row["dataset_id"]: row for row in self.documents}
        )

    @cached_property
    def ids_by_choice(self) -> dict[str, dict[tuple[str, ...], list[str]]]:
        """Group IDs by choice values in catalog order. Treat as read-only."""
        return group_by_values(self.condition_metadata)

    @cached_property
    def condition_values(self) -> Mapping[str, frozenset[str]]:
        """Exact labels drawn from the same verified records as projection."""
        groups = self.ids_by_choice.items()
        return MappingProxyType(
            {name: frozenset().union(*values) for name, values in groups}
        )

    @property
    def expected_inventory_entries(self) -> tuple[tuple[str, str, str], ...]:
        """Return the exact immutable identity expected in the active index."""

        return tuple(
            (
                url,
                self.bundle_id,
                document["depositar_document_sha256"],
            )
            for url, document in sorted(self.by_url.items())
        )

    @classmethod
    def load(
        cls,
        directory: str | Path,
        *,
        expected_manifest_sha256: str,
        verify_membership: bool = True,
        retain_display: bool = False,
        expected_recipe_version: Optional[int] = None,
    ) -> CatalogBundle:
        files = read_bundle_files(
            directory, expected_manifest_sha256, expected_recipe_version
        )
        manifest = files.manifest
        lines = files.lines
        documents: list[Mapping[str, Any]] = []
        by_url: dict[str, Mapping[str, Any]] = {}
        conditions: dict[str, Mapping[str, Any]] = {}
        presentation: dict[str, str] = {}
        display = {}
        identifiers = {}
        dataset_id_digest = hashlib.sha256()
        source_digest = hashlib.sha256()
        resource_count = 0
        records = []

        for row_lines in zip(
            lines[layout.SOURCE_NAME],
            lines[layout.CORPUS_NAME],
            lines[layout.DOCUMENTS_NAME],
            lines[layout.RESOURCE_CONTEXT_NAME],
            strict=True,
        ):
            row = verify_row(
                *row_lines,
                verify_membership=verify_membership,
                recipe_version=files.recipe_version,
            )
            document = row.document
            records.append(row.corpus)
            url = document["url"]
            dataset_id = document["dataset_id"]
            if url in by_url or dataset_id in conditions:
                raise BundleError("catalog bundle contains duplicate datasets")
            frozen = freeze_document(document, manifest["bundle_id"])
            documents.append(frozen)
            by_url[url] = frozen
            conditions[dataset_id] = condition_entry(row)
            presentation[dataset_id] = row.presentation
            if retain_display:
                display[dataset_id] = MappingProxyType(
                    {**row.display, "citation": _citation(row)}
                )
                if row.identifiers:
                    identifiers[dataset_id] = row.identifiers
            resource_count += document["resource_count"]
            dataset_id_digest.update(dataset_id.encode("ascii") + b"\n")
            source_digest.update(row_lines[0])
            source_digest.update(b"\n")

        if dataset_id_digest.hexdigest() != manifest["dataset_ids_sha256"]:
            raise BundleError("catalog dataset identity digest is invalid")
        if resource_count != manifest["resource_count"]:
            raise BundleError(
                "catalog resource count differs from its manifest"
            )
        _validate_extent_totals(conditions, manifest)
        _validate_repeated_descriptions(records, files.recipe_version)
        return cls(
            bundle_id=manifest["bundle_id"],
            manifest_sha256=expected_manifest_sha256,
            documents=tuple(documents),
            by_url=MappingProxyType(by_url),
            condition_metadata=MappingProxyType(conditions),
            presentation=MappingProxyType(presentation),
            display=MappingProxyType(display),
            identifiers=MappingProxyType(identifiers),
            recipe_version=files.recipe_version,
            embedding_identity=files.embedding_identity,
            source_records_sha256=source_digest.hexdigest(),
        )
