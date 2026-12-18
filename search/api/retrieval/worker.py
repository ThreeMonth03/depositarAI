"""Bounded catalog operations used after
conversation state has been verified.
"""

from search.planning.conditions import (
    classify_parts,
    supplemental_formats,
    validate_conditions,
)
from search.planning.predicates import combine, project

from ..shared.backend import LocalBackend
from ..shared.catalog import sealed_bundle
from ..shared.config import Settings
from ..worker import run as api_run
from .index import area_members, place_state
from .results import MAX_RETRIEVED


class RetrievalBackend(LocalBackend):
    operations = LocalBackend.operations | {"condition_states"}

    def dispatch(self, operation, payload):
        return run(operation, payload, Settings.from_environment())


def run(operation, payload, settings):
    if operation not in RetrievalBackend.operations:
        raise ValueError("unsupported operation")
    if operation == "condition_states":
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
        validate_conditions(conditions)
        if "bbox" in conditions:
            raise ValueError("spatial filtering is not enabled")
        bundle = sealed_bundle(settings)
        area = (
            area_members(settings, conditions["place"])
            if "place" in conditions
            else None
        )
        parts = {
            k: classify_parts(
                project(metadata),
                conditions,
                declared=supplemental_formats(metadata),
                place_state=place_state(k, metadata, area, conditions["place"])
                if area is not None
                else None,
            )
            for k in ids
            for metadata in (bundle.condition_metadata[k],)
        }
        return {
            "manifest_sha256": bundle.manifest_sha256,
            "states": {k: combine(v.values()) for k, v in parts.items()},
            "parts": parts,
        }
    return api_run(operation, payload, settings)
