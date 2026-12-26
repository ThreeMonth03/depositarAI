"""Dispatch catalog searches, condition checks and service calls."""

from collections.abc import Mapping
from typing import Any

from depositarai.api import backend_operations
from depositarai.api.shared.backend import LocalBackend
from depositarai.api.shared.catalog import sealed_bundle
from depositarai.api.shared.catalog_limits import MAX_RETRIEVED
from depositarai.api.shared.config import Settings
from depositarai.api.shared.stages import current_trace
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.choices import CHOICES
from depositarai.catalog.query import normalize_query
from depositarai.catalog.search_terms import search_terms, subject_terms
from depositarai.conditions.predicates import combine, project
from depositarai.conditions.query import validate_conditions

from . import index
from .metadata import card_coverage, card_licence
from .pipeline import _reciprocal_rank_fusion
from .results import coverage_counties


class RetrievalBackend(LocalBackend):
    operations = LocalBackend.operations | {
        "condition_states",
        "filter_suggestions",
    }

    def __init__(self, *, settings: Settings | None = None, **kwargs: Any):
        super().__init__(**kwargs)
        self._settings = settings

    def dispatch(self, operation: str, payload: dict[str, Any]):
        if operation not in RetrievalBackend.operations:
            raise ValueError("unsupported operation")
        settings = self._settings or Settings.from_environment()
        if operation == "condition_states":
            return _condition_states(payload, settings)
        if operation == "filter_suggestions":
            return blocked_by_filter(payload, settings)
        return backend_operations.run(operation, payload, settings)


def _condition_states(payload: dict[str, Any], settings: Settings):
    if type(payload) is not dict or set(payload) != {"ids", "conditions"}:
        raise ValueError("condition request shape")
    ids, conditions = payload["ids"], payload["conditions"]
    if (
        type(ids) is not list
        or not 1 <= len(ids) <= MAX_RETRIEVED
        or any(type(k) is not str for k in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("condition ID bound")
    bundle, area = _selection(settings, conditions)
    parts = {
        k: index.condition_parts(
            k, bundle.condition_metadata[k], conditions, area
        )
        for k in ids
    }
    return {
        "manifest_sha256": bundle.manifest_sha256,
        "states": {k: combine(v.values()) for k, v in parts.items()},
        "parts": parts,
    }


def _selection(settings: Settings, conditions: Mapping[str, Any]):
    validate_conditions(conditions)
    if "bbox" in conditions:
        raise ValueError("spatial filtering is not enabled")
    place = conditions.get("place")
    area = index.area_members(settings, place) if place else None
    return sealed_bundle(settings), area


def _blocking_group(
    key: str,
    metadata: Mapping[str, Any],
    conditions: Mapping[str, Any],
    area: frozenset[str] | None,
):
    parts = index.condition_parts(key, metadata, conditions, area)
    outside = [name for name, state in parts.items() if state == "outside"]
    if len(outside) != 1:
        return None
    (name,) = outside
    confirmed = "unknown" not in parts.values()
    if name in {"time", "place"}:
        return name, confirmed
    # One edit removes just one side. The other must still admit the row.
    group = conditions[name]
    if not (group["exclude"] and group["include"]):
        side = "include" if group["include"] else "exclude"
        return f"{name}_{side}", confirmed and side == "include"
    for side in ("include", "exclude"):
        remaining = {**group, side: []}
        if side == "include":
            remaining["mode"] = "any"
        state = index.condition_parts(key, metadata, {name: remaining}, None)
        if state[name] != "outside":
            return (
                f"{name}_{side}",
                confirmed and side == "include" and state[name] == "match",
            )
    return None


def _example(group: str, row: Mapping[str, Any], metadata: Mapping[str, Any]):
    """Use the same catalog evidence as the card for the missing condition."""
    if not row["title"].strip():
        return None
    facts = {
        "title": row["title"],
        "url": row["url"],
        "resource_formats": list(row["resource_formats"]),
        "temporal_coverage": card_coverage(metadata),
        "licence": card_licence(row, metadata),
        "language": list(metadata.get("language", ())),
        "inferred_language": metadata.get("inferred_language"),
    }
    if group == "place":
        counties = coverage_counties(metadata)
        return {**facts, "coverage_counties": counties} if counties else None
    if group == "time":
        return facts
    if group == "formats_include":
        return facts if facts["resource_formats"] else None
    if group == "licence_include":
        return facts if facts["licence"] else None
    name = group.removesuffix("_include")
    if name == "extensions":
        values = project(metadata)["extensions"]
    else:
        choice = next(item for item in CHOICES if item.name == name)
        values = list(choice.values(metadata))
    return {**facts, "values": values} if values else None


def _topic_hits(
    bundle: CatalogBundle, withdrawn: frozenset[str], forms: list[str]
):
    # Leave the search trace as it was before the optional lookup.
    token = current_trace.set(None)
    try:
        return index.IndexClient(bundle, withdrawn)._recall(
            forms[0], {}, "topic", None, topic_forms=forms[1:]
        )
    finally:
        current_trace.reset(token)


def blocked_by_filter(payload: Mapping[str, Any], settings: Settings):
    if set(payload) != {"query", "alternates", "conditions", "withdrawn"}:
        raise ValueError("filter suggestion request shape")
    query = normalize_query(payload["query"])
    forms = [query, *index.alternate_queries(payload["alternates"], query)]
    subjects = [terms for form in forms if (terms := subject_terms(form))]
    conditions = payload["conditions"]
    bundle, area = _selection(settings, conditions)
    withdrawn = index.withdrawn_ids(payload["withdrawn"])
    groups, examples = {}, {}
    hits = (
        _topic_hits(bundle, withdrawn, forms)
        if subjects and conditions
        else []
    )
    # The unfiltered topic lookup has one branch and no reranker.
    # Take its leading ranks before checking the conditions.
    for rank, hit in enumerate(_reciprocal_rank_fusion([hits], None), 1):
        key = hit.id
        row, metadata = bundle.by_id[key], bundle.condition_metadata[key]
        labels = [row["title"], *row["tags"], *metadata["keywords"]]
        found = search_terms(" ".join(labels))
        if not any(terms <= found for terms in subjects):
            continue
        blocked = _blocking_group(key, metadata, conditions, area)
        if blocked is None:
            continue
        group, confirmed = blocked
        groups[key] = group
        if (
            rank <= 3
            and confirmed
            and (example := _example(group, row, metadata))
        ):
            examples[key] = example
    return {
        "manifest_sha256": bundle.manifest_sha256,
        "groups": groups,
        "examples": examples,
    }
