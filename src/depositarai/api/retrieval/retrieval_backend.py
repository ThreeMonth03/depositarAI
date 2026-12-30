"""Dispatch catalog searches, condition checks and service calls."""

from collections.abc import Iterable, Mapping
from typing import Any

from depositarai.api import backend_operations
from depositarai.api.shared.backend import LocalBackend
from depositarai.api.shared.backend_contract import (
    CallDeadline,
    current_deadline,
)
from depositarai.api.shared.catalog import sealed_bundle
from depositarai.api.shared.catalog_limits import MAX_RETRIEVED
from depositarai.api.shared.config import Settings
from depositarai.api.shared.stages import current_trace
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.choices import CHOICES
from depositarai.catalog.formats import format_labels
from depositarai.catalog.licences import card_licence
from depositarai.catalog.query import normalize_query
from depositarai.catalog.search_terms import (
    mentions_topic,
    topic_patterns,
)
from depositarai.conditions.predicates import combine, condition_fields
from depositarai.conditions.query import validate_conditions

from . import index
from .card_fields import card_coverage
from .languages import alternate_queries
from .results import coverage_counties
from .schemas import (
    MAX_SHORT_LIST_SUGGESTIONS,
    MAX_SUGGESTIONS,
    SHORT_LIST,
    FilterExample,
    RetrievalText,
)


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
            return _filter_suggestions(payload, settings)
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


def _removal_candidates(
    bundle: CatalogBundle,
    topic_ids: list[str],
    conditions: Mapping[str, Any],
    area: frozenset[str] | None,
    shown: frozenset[str],
):
    """Collect the new matches for each edit in one pass over the topic."""
    sides = {
        name: list(_sides(name, group)) for name, group in conditions.items()
    }
    candidates: dict[str, list[str]] = {
        group: [] for options in sides.values() for group, _ in options
    }
    matched = 0
    for key in topic_ids:
        metadata = bundle.condition_metadata[key]
        parts = index.condition_parts(key, metadata, conditions, area)
        missed = [name for name, state in parts.items() if state != "match"]
        if not missed:
            matched += 1
        if len(missed) != 1:
            continue
        name = missed[0]
        if shown and parts[name] != "outside":
            continue
        for group, rest in sides[name]:
            if (
                not rest
                or combine(
                    index.condition_parts(key, metadata, rest, None).values()
                )
                == "match"
            ):
                candidates[group].append(key)
    return _offers(candidates, topic_ids, bool(shown), matched)


def _offers(
    candidates: dict[str, list[str]],
    topic_ids: list[str],
    short: bool,
    matched: int,
):
    groups = sorted(
        (name for name, ids in candidates.items() if ids),
        key=lambda name: len(candidates[name]),
        reverse=True,
    )
    if not groups and not short and topic_ids:
        return {"all": (len(topic_ids), topic_ids)}
    limit = MAX_SHORT_LIST_SUGGESTIONS if short else MAX_SUGGESTIONS
    # Empty searches report the total after removal. Short lists report
    # only the gain. An already matching row cannot illustrate the edit.
    baseline = 0 if short else matched
    return {
        name: (baseline + len(candidates[name]), candidates[name])
        for name in groups[:limit]
    }


def _filter_suggestions(payload: Mapping[str, Any], settings: Settings):
    if set(payload) - {"shown", "excluded"} != {
        "topic",
        "translation",
        "conditions",
        "withdrawn",
    }:
        raise ValueError("removal count request shape")
    forms = [payload["topic"]]
    if payload["translation"] is not None:
        forms.append(payload["translation"])
    queries = [normalize_query(form) for form in forms]
    patterns = topic_patterns(forms)
    conditions = payload["conditions"]
    bundle, area = _selection(settings, conditions)
    withdrawn = index.withdrawn_ids(payload["withdrawn"])
    shown = index.withdrawn_ids(payload.get("shown", []))
    if len(shown) > SHORT_LIST or not shown <= bundle.by_id.keys():
        raise ValueError("invalid shown dataset IDs")
    left_out = (
        withdrawn | shown | index.withdrawn_ids(payload.get("excluded", []))
    )
    topic_ids = [
        key
        for key, row in bundle.by_id.items()
        if key not in left_out and mentions_topic(row, patterns)
    ]
    offers = (
        _removal_candidates(bundle, topic_ids, conditions, area, shown)
        if conditions
        else {}
    )
    examples = _rank_examples(bundle, withdrawn, queries, offers)
    return {
        "manifest_sha256": bundle.manifest_sha256,
        "suggestions": [
            {"group": group, "count": count, "example": examples.get(group)}
            for group, (count, _) in offers.items()
        ],
    }


def _rank_examples(
    bundle: CatalogBundle,
    withdrawn: frozenset[str],
    queries: list[str],
    offers: Mapping[str, tuple[int, list[str]]],
):
    # Give every offer its own three places, then ask for the whole union.
    candidates: dict[str, tuple[str, FilterExample]] = {}
    for group, (_, ids) in offers.items():
        selected = 0
        for key in ids:
            row = bundle.by_id[key]
            if not row["title"].strip():
                continue
            facts = _example(group, row, bundle.condition_metadata[key])
            try:
                example = FilterExample.model_validate(facts)
            except ValueError:
                continue
            candidates[key] = group, example
            selected += 1
            if selected == 3:
                break
    if not candidates:
        return {}
    hits = _example_hits(bundle, withdrawn, queries, list(candidates))
    examples: dict[str, dict[str, Any]] = {}
    for key, _ in hits:
        group, example = candidates[key]
        examples.setdefault(group, example.model_dump())
    return examples


def _example_hits(
    bundle: CatalogBundle,
    withdrawn: frozenset[str],
    queries: list[str],
    ids: list[str],
):
    token = current_trace.set(None)
    try:
        client = index.IndexClient(bundle, withdrawn)
        deadline = current_deadline.get()
        if deadline is None:
            return client.removal_examples(queries, ids)
        # Keep time for the worker to return the counts on a timeout.
        lookup = CallDeadline(deadline.remaining() / 2)
        return lookup.run(client.removal_examples, queries, ids)
    except (RuntimeError, ValueError, TypeError, KeyError, OSError):
        return []
    finally:
        current_trace.reset(token)


def _example(group: str, row: Mapping[str, Any], metadata: Mapping[str, Any]):
    """Use the same catalog evidence as the card for the missing condition."""
    facts = {
        "dataset_id": row["dataset_id"],
        "title": row["title"],
        "url": row["url"],
        "resource_formats": format_labels(row, metadata),
        "temporal_coverage": card_coverage(metadata),
        "licence": card_licence(row, metadata),
        "language": list(metadata.get("language", ())),
        "inferred_language": metadata.get("inferred_language"),
    }
    if group == "place":
        # An area at sea has no county, but the card says that it is mapped.
        counties = coverage_counties(metadata)
        if counties is None:
            return facts
        return {**facts, "coverage_counties": counties}
    if group in {"all", "time"} or group.startswith(("formats_", "licence_")):
        return facts
    name = group.rsplit("_", 1)[0]
    if name == "extensions":
        values = condition_fields(metadata)["extensions"]
    else:
        choice = next(item for item in CHOICES if item.name == name)
        values = list(choice.values(metadata))
    return {**facts, "values": values} if values else facts
