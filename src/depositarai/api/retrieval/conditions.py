"""Project public filters and verify the index's condition labels."""

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from depositarai.api.shared.backend import observe_stage
from depositarai.api.shared.stages import current_trace
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.conditions.predicates import combine
from depositarai.conditions.query import (
    is_area_preference,
    validate_conditions,
)

from .candidates import SearchHints
from .results import ValidatedSearch
from .search_run import SearchRun


def public_conditions(plan: Mapping[str, Any]):
    value = plan["time"]
    interval = validate_conditions({"time": value})["time"] if value else None
    place = plan.get("place")
    return {
        "time": {
            "start": date.fromordinal(interval[0]).isoformat()
            if value["start"]
            else None,
            "end": date.fromordinal(interval[1]).isoformat()
            if value["end"]
            else None,
            "field": "data_coverage",
            "relation": "overlaps",
            "endpoints": "inclusive",
        }
        if interval
        else None,
        "place": None if is_area_preference(place) else place,
        "formats": plan["formats"],
        "extensions": plan["extensions"],
        **{name: plan[name] for name in CATALOG_FIELDS if name in plan},
    }


def executable_conditions(parsed: Mapping[str, Any]):
    conditions: dict[str, Any] = {}
    if parsed["time"] is not None:
        conditions["time"] = {
            key: parsed["time"][key] for key in ("start", "end")
        }
    for name in ("place", "formats", "extensions", *CATALOG_FIELDS):
        if parsed.get(name) is not None:
            conditions[name] = parsed[name]
    if is_area_preference(conditions.get("place")):
        del conditions["place"]
    validate_conditions(conditions)
    return conditions


_STATES = {"match", "outside", "unknown"}


def _checked_condition_states(
    response: Any,
    ids: Sequence[str],
    conditions: Mapping[str, Any],
    manifest_sha256: str,
):
    """Accept only complete, self-consistent labels for the asked IDs."""
    if (
        type(response) is not dict
        or set(response) != {"states", "parts", "manifest_sha256"}
        or response["manifest_sha256"] != manifest_sha256
    ):
        raise ValueError("condition metadata identity mismatch")
    states, parts = response["states"], response["parts"]
    if (
        type(states) is not dict
        or type(parts) is not dict
        or set(states) != set(ids)
        or set(parts) != set(ids)
    ):
        raise ValueError("incomplete or invalid condition labels")
    for key in ids:
        state, part = states[key], parts[key]
        if (
            type(state) is not str
            or state not in _STATES
            or type(part) is not dict
            or set(part) != set(conditions)
            or any(
                type(s) is not str or s not in _STATES for s in part.values()
            )
            or combine(part.values()) != state
        ):
            raise ValueError("incomplete or invalid condition labels")
    return states, parts


def _included_fields(conditions: Mapping[str, Any]):
    """Name the catalog fields of which the search asks for a value."""
    return {
        name
        for name in CATALOG_FIELDS
        if (conditions.get(name) or {}).get("include")
    }


def _facet_rows(
    rows: Any,
    bundle: CatalogBundle,
    conditions: Mapping[str, Any],
    hints: SearchHints,
):
    active = _included_fields(conditions)
    if type(rows) is not dict or any(
        key not in bundle.by_id or (field is not None and field not in active)
        for key, field in rows.items()
    ):
        raise ValueError("invalid facet rows")
    return {
        key: field
        for key, field in rows.items()
        if not hints.exclude_version
        or not hints.exclude_version(bundle.by_id[key]["title"])
    }


def _condition_request(
    ids: list[str],
    conditions: dict[str, Any],
    run: SearchRun,
    bundle: CatalogBundle | None,
    hints: SearchHints,
):
    payload: dict[str, Any] = {"ids": ids, "conditions": conditions}
    if bundle and not hints.exact_ids and _included_fields(conditions):
        topic = hints.facet_topic or run.request
        payload["facet_topic"] = topic.model_dump(
            include={"query", "query_zh", "query_en"}
        )
    return payload


async def verify_conditions(
    run: SearchRun,
    found: ValidatedSearch,
    bundle: CatalogBundle | None,
    hints: SearchHints,
):
    """Check every recalled ID against the filters that the reply names."""
    result = run.result
    conditions = executable_conditions(result["parsed_conditions"])
    if not conditions:
        return
    with observe_stage("conditions"):
        ids = [row["dataset_id"] for row in found.rows]
        states, parts = {}, {}
        payload = _condition_request(ids, conditions, run, bundle, hints)
        if ids or "facet_topic" in payload:
            response = await run.call(
                "condition_states",
                payload,
                10,
            )
            if type(response) is dict and "facet_rows" in response:
                if "facet_topic" not in payload or bundle is None:
                    raise ValueError("unexpected facet rows")
                run.facet_rows = _facet_rows(
                    response.pop("facet_rows"), bundle, conditions, hints
                )
            states, parts = _checked_condition_states(
                response, ids, conditions, run.settings.manifest_sha256
            )
        result["_condition_states"] = states
        result["_condition_parts"] = parts
        if "outside" in states.values():
            if (trace := current_trace.get()) is not None:
                trace.checked_conditions(ids, states, parts, set())
            raise ValueError("index prefilter disagrees with sealed metadata")
        result["applied_conditions"] = result["parsed_conditions"]
        result["filter_scope"] = "index_prefilter"
