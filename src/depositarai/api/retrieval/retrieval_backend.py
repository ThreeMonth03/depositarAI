"""Dispatch catalog searches, condition checks and service calls."""

from collections.abc import Iterable, Mapping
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
from depositarai.catalog.search_terms import (
    mentions_topic,
    search_terms,
    subject_terms,
    topic_patterns,
)
from depositarai.conditions.predicates import combine, project
from depositarai.conditions.query import validate_conditions

from . import index
from .languages import alternate_queries
from .metadata import card_coverage, card_licence
from .pipeline import _reciprocal_rank_fusion
from .results import coverage_counties
from .schemas import MAX_SUGGESTIONS, RetrievalText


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
            if "topic" in payload:
                return _removal_counts(payload, settings)
            return blocked_by_filter(payload, settings)
        return backend_operations.run(operation, payload, settings)


def _condition_states(payload: dict[str, Any], settings: Settings):
    if type(payload) is not dict or set(payload) - {"facet_topic"} != {
        "ids",
        "conditions",
    }:
        raise ValueError("condition request shape")
    ids, conditions = payload["ids"], payload["conditions"]
    if (
        type(ids) is not list
        or len(ids) > MAX_RETRIEVED
        or (not ids and "facet_topic" not in payload)
        or any(type(k) is not str for k in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("condition ID bound")
    bundle, area = _selection(settings, conditions)
    return condition_report(
        bundle, ids, conditions, area, payload.get("facet_topic")
    )


def condition_report(
    bundle: CatalogBundle,
    ids: list[str],
    conditions: Mapping[str, Any],
    area: frozenset[str] | None,
    facet_topic: object,
):
    parts = {
        k: index.condition_parts(
            k, bundle.condition_metadata[k], conditions, area
        )
        for k in ids
    }
    result: dict[str, Any] = {
        "manifest_sha256": bundle.manifest_sha256,
        "states": {k: combine(v.values()) for k, v in parts.items()},
        "parts": parts,
    }
    if facet_topic is not None:
        topic = RetrievalText.model_validate(facet_topic)
        patterns = topic_patterns([topic.query, *alternate_queries(topic)])
        keys = (
            key
            for key, doc in bundle.by_id.items()
            if mentions_topic(doc, patterns)
        )
        result["facet_rows"] = {
            key: field
            for key, field, _ in facet_rows(
                bundle, keys, conditions, area, checked=parts
            )
        }
    return result


def facet_rows(
    bundle: CatalogBundle,
    keys: Iterable[str],
    conditions: Mapping[str, Any],
    area: frozenset[str] | None,
    *,
    checked: Mapping[str, Mapping[str, str]] | None = None,
):
    """Yield IDs, the only inclusion to lift (if any), and the remaining state.

    An admitted row can supply any field. A rejected row can supply only
    the one field it failed, and only if it passes that field's exclusions.
    """
    choices = {choice.name: choice for choice in CHOICES}
    for key in keys:
        row = bundle.condition_metadata[key]
        parts = (checked or {}).get(key) or index.condition_parts(
            key, row, conditions, area
        )
        outside = [name for name, state in parts.items() if state == "outside"]
        if not outside:
            yield key, None, combine(parts.values())
        elif len(outside) == 1 and outside[0] in choices:
            name = outside[0]
            values = choices[name].values(row)
            if values and set(values).isdisjoint(conditions[name]["exclude"]):
                yield (
                    key,
                    name,
                    combine(
                        state
                        for field, state in parts.items()
                        if field != name
                    ),
                )


def _selection(settings: Settings, conditions: Mapping[str, Any]):
    validate_conditions(conditions)
    if "bbox" in conditions:
        raise ValueError("spatial filtering is not enabled")
    place = conditions.get("place")
    area = index.area_members(settings, place) if place else None
    return sealed_bundle(settings), area


def _sides(name: str, group: Mapping[str, Any]):
    """One edit drops just one side. The other must still admit the row."""
    if name in {"time", "place"}:
        yield name, {}
        return
    for side in ("include", "exclude"):
        if not group[side]:
            continue
        other = "exclude" if side == "include" else "include"
        rest = {}
        if group[other]:
            mode = group["mode"] if other == "include" else "any"
            rest[name] = {**group, side: [], "mode": mode}
        yield f"{name}_{side}", rest


def _matching_counts(
    bundle: CatalogBundle,
    topic_ids: list[str],
    conditions: Mapping[str, Any],
    area: frozenset[str] | None,
):
    # Evaluate the full row once. If a group has two sides, only a
    # failed group needs another check for the side that would remain.
    sides = {
        name: list(_sides(name, group)) for name, group in conditions.items()
    }
    counts = {group: 0 for options in sides.values() for group, _ in options}
    for key in topic_ids:
        metadata = bundle.condition_metadata[key]
        parts = index.condition_parts(key, metadata, conditions, area)
        missed = [name for name, state in parts.items() if state != "match"]
        if not missed:
            for group in counts:
                counts[group] += 1
        elif len(missed) == 1:
            for group, rest in sides[missed[0]]:
                if (
                    not rest
                    or combine(
                        index.condition_parts(
                            key, metadata, rest, None
                        ).values()
                    )
                    == "match"
                ):
                    counts[group] += 1
    return counts


def _removal_counts(payload: Mapping[str, Any], settings: Settings):
    if set(payload) != {"topic", "translation", "conditions", "withdrawn"}:
        raise ValueError("removal count request shape")
    forms = [payload["topic"]]
    if payload["translation"] is not None:
        forms.append(payload["translation"])
    queries = [normalize_query(form) for form in forms]
    patterns = topic_patterns(forms)
    conditions = payload["conditions"]
    bundle, area = _selection(settings, conditions)
    withdrawn = index.withdrawn_ids(payload["withdrawn"])
    topic_ids = [
        key
        for key, row in bundle.by_id.items()
        if key not in withdrawn and mentions_topic(row, patterns)
    ]
    result = {"manifest_sha256": bundle.manifest_sha256, "suggestions": []}
    if not patterns or not topic_ids or not conditions:
        return result
    counts = _matching_counts(bundle, topic_ids, conditions, area)
    counts["all"] = len(topic_ids)
    token = current_trace.set(None)
    try:
        hits = index.IndexClient(bundle, withdrawn).removal_examples(
            queries, topic_ids
        )
    except (RuntimeError, ValueError, TypeError, KeyError, OSError):
        hits = []
    finally:
        current_trace.reset(token)
    examples = {}
    for key, _ in hits:
        row, metadata = bundle.by_id[key], bundle.condition_metadata[key]
        blocked = _blocking_group(key, metadata, conditions, area)
        if blocked is None:
            continue
        group, confirmed = blocked
        if confirmed and (example := _example(group, row, metadata)):
            examples.setdefault(group, example)
    result["suggestions"] = _offers(counts, examples)
    return result


def _offers(counts: dict[str, int], examples: Mapping[str, Any]):
    total = counts.pop("all")
    groups = sorted(
        (name for name, count in counts.items() if count),
        key=counts.__getitem__,
        reverse=True,
    )
    if not groups:
        return [{"group": "all", "count": total}]
    return [
        {
            "group": group,
            "count": counts[group],
            "example": examples.get(group),
        }
        for group in groups[:MAX_SUGGESTIONS]
    ]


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
    for group, rest in _sides(name, conditions[name]):
        state = combine(
            index.condition_parts(key, metadata, rest, None).values()
        )
        if state != "outside":
            return (
                group,
                confirmed
                and state == "match"
                and not group.endswith("_exclude"),
            )
    return None


def _example(group: str, row: Mapping[str, Any], metadata: Mapping[str, Any]):
    """Use the same catalog evidence as the card for the missing condition."""
    if not row["title"].strip():
        return None
    facts = {
        "dataset_id": row["dataset_id"],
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
    groups = {}
    hits = (
        _topic_hits(bundle, withdrawn, forms)
        if subjects and conditions
        else []
    )
    # The unfiltered topic lookup has one branch and no reranker.
    # Take its leading ranks before checking the conditions.
    for hit in _reciprocal_rank_fusion([hits]):
        key = hit.id
        row, metadata = bundle.by_id[key], bundle.condition_metadata[key]
        labels = [row["title"], *row["tags"], *metadata["keywords"]]
        found = search_terms(" ".join(labels))
        if not any(terms <= found for terms in subjects):
            continue
        blocked = _blocking_group(key, metadata, conditions, area)
        if blocked is None:
            continue
        groups[key] = blocked[0]
    return {
        "manifest_sha256": bundle.manifest_sha256,
        "groups": groups,
    }
