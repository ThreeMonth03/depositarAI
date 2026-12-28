"""What differs between two catalogs, for the approval of a new one."""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from depositarai.catalog import spatial
from depositarai.catalog.bundle import CatalogBundle
from depositarai.conditions.completeness import description_items
from depositarai.operations import refresh_policy
from depositarai.operations.shared.digests import canonical_json_sha256
from depositarai.serialization import mutable_json

_LOGGER = logging.getLogger(__name__)


def _ring_key(ring: Sequence[tuple[float, float] | list[float]]):
    # The first vertex of a closed ring is arbitrary. Preserve its winding.
    vertices = tuple(ring[:-1])
    start = vertices.index(min(vertices))
    return vertices[start:] + vertices[:start]


def _shape_key(shape: Mapping[str, Any]):
    kind = shape["type"]
    if kind == "GeometryCollection":
        value = tuple(_shape_key(child) for child in shape["geometries"])
    elif kind == "Polygon":
        value = tuple(_ring_key(ring) for ring in shape["coordinates"])
    elif kind == "MultiPolygon":
        value = tuple(
            tuple(_ring_key(ring) for ring in polygon)
            for polygon in shape["coordinates"]
        )
    else:
        value = shape["coordinates"]
    return kind, value


def _extent_key(extent: Mapping[str, Any]):
    return {
        **extent,
        "shape": _shape_key(shape) if (shape := extent.get("shape")) else None,
    }


def _search_conditions(bundle: CatalogBundle, identifier: str):
    found = bundle.condition_metadata[identifier]
    # Filters also depend on values outside the indexed document, such
    # as isopen. Normalize the extent before comparing or approving it.
    values = dict(found)
    values["presentation"] = bundle.presentation.get(identifier)
    values["extent"] = _extent_key(found.get("extent", spatial.UNKNOWN))
    # The digest of an approval is written as JSON, which has no dates.
    values["dated_versions"] = tuple(
        (day.isoformat(), *version)
        for day, *version in found.get("dated_versions", ())
    )
    return values


def _changed_fields(
    old: Mapping[str, Any],
    new: Mapping[str, Any],
    a: Mapping[str, Any],
    b: Mapping[str, Any],
):
    fields = {
        key
        for key in a.keys() | b.keys()
        if key not in {"depositar_bundle_id", "depositar_document_sha256"}
        and a.get(key) != b.get(key)
    }
    fields.update(
        field
        for field in old.keys() | new.keys()
        if old.get(field) != new.get(field)
    )
    return sorted(fields)


def _changes(
    before: CatalogBundle,
    after: CatalogBundle,
    old: Mapping[str, Mapping[str, Any]],
    new: Mapping[str, Mapping[str, Any]],
):
    changed = []
    for identifier in sorted(old.keys() & new.keys()):
        a, b = old[identifier], new[identifier]
        was = _search_conditions(before, identifier)
        now = _search_conditions(after, identifier)
        fields = _changed_fields(was, now, a, b)
        if (
            fields
            or a["depositar_document_sha256"] != b["depositar_document_sha256"]
        ):
            changed.append(
                {
                    "dataset_id": identifier,
                    "fields": fields,
                    "before_sha256": a["depositar_document_sha256"],
                    "after_sha256": b["depositar_document_sha256"],
                    # The points, for example, aren't in the document.
                    "after_state": canonical_json_sha256(
                        [
                            b["depositar_document_sha256"],
                            mutable_json(now),
                        ]
                    ),
                }
            )
    return changed


def _stated(bundle: CatalogBundle, identifier: str):
    items = description_items(
        bundle.by_id[identifier],
        bundle.condition_metadata[identifier],
        bundle.display[identifier],
    )
    return {key for key, item in items.items() if item.state == "stated"}


def _lost_entries(
    before: CatalogBundle,
    after: CatalogBundle,
    changed: Sequence[Mapping[str, Any]],
    shared: int,
):
    """Name what many datasets no longer state. This is only a warning."""
    if (
        # A new recipe reads the same record differently.
        before.recipe_version != after.recipe_version
        # Not every caller loads the texts that only a card shows.
        or not (before.display and after.display)
    ):
        return {}
    # Equal documents, conditions and presentation have the same entries.
    losses: dict[str, list[str]] = defaultdict(list)
    try:
        for row in changed:
            key = row["dataset_id"]
            for field in _stated(before, key) - _stated(after, key):
                losses[field].append(key)
    except Exception as error:  # noqa: BLE001
        # An odd record must not keep the new catalog from the visitors.
        _LOGGER.warning("lost_entries_failed error=%s", type(error).__name__)
        return {}
    return {
        field: {"count": len(ids), "shared": shared, "examples": ids[:3]}
        for field, ids in sorted(losses.items())
        if refresh_policy.warn_of_loss(len(ids), shared)
    }


def compare(before: CatalogBundle | None, after: CatalogBundle):
    old = (
        {row["dataset_id"]: row for row in before.documents} if before else {}
    )
    new = {row["dataset_id"]: row for row in after.documents}
    added = sorted(new.keys() - old.keys())
    missing = sorted(old.keys() - new.keys())
    changed = _changes(before, after, old, new) if before else []
    reasons = []
    if missing:
        reasons.append(
            "missing_datasets_require_visibility_and_completeness_review"
        )
    if old and len(missing) * 10 >= len(old):
        reasons.append("at_least_ten_percent_of_baseline_missing")
    if old and len(new) > len(old) * 2:
        reasons.append("dataset_count_more_than_doubled")
    status = "no_search_change"
    if before is None:
        status = "initial_snapshot"
    elif any((added, missing, changed)) or (
        before.recipe_version,
        before.embedding_identity,
    ) != (after.recipe_version, after.embedding_identity):
        status = "review_required"
    shared = len(new) - len(added)
    losses = _lost_entries(before, after, changed, shared) if before else {}
    return {
        "status": status,
        "baseline_count": len(old),
        "candidate_count": len(new),
        "added": added,
        "missing": missing,
        "changed": changed,
        "unchanged_count": shared - len(changed),
        **({"lost_entries": losses} if losses else {}),
        "review_reasons": reasons,
        "same_bundle": before is not None
        and before.bundle_id == after.bundle_id,
        "promotion_allowed": False,
    }
