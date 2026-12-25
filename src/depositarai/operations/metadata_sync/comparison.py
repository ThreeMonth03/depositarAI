"""What differs between two catalogs, for the approval of a new one."""

import hashlib

from depositarai.catalog import spatial
from depositarai.catalog.codec import _json_wire_copy
from depositarai.serialization import canonical_json


def _ring_key(ring):
    # The first vertex of a closed ring is arbitrary. Preserve its winding.
    vertices = tuple(ring[:-1])
    start = vertices.index(min(vertices))
    return vertices[start:] + vertices[:start]


def _shape_key(shape):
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


def _extent_key(extent):
    return {
        **extent,
        "shape": _shape_key(shape) if (shape := extent.get("shape")) else None,
    }


def _search_conditions(bundle, identifier):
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


def _changed_fields(old, new, a, b):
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


def compare(before, after):
    old = (
        {row["dataset_id"]: row for row in before.documents} if before else {}
    )
    new = {row["dataset_id"]: row for row in after.documents}
    added = sorted(new.keys() - old.keys())
    missing = sorted(old.keys() - new.keys())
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
                    "after_state": hashlib.sha256(
                        canonical_json(
                            [
                                b["depositar_document_sha256"],
                                _json_wire_copy(now),
                            ]
                        )
                    ).hexdigest(),
                }
            )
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
    return {
        "status": status,
        "baseline_count": len(old),
        "candidate_count": len(new),
        "added": added,
        "missing": missing,
        "changed": changed,
        "unchanged_count": len(old.keys() & new.keys()) - len(changed),
        "review_reasons": reasons,
        "same_bundle": before is not None
        and before.bundle_id == after.bundle_id,
        "promotion_allowed": False,
    }
