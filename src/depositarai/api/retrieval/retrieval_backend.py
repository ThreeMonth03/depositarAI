"""Bounded catalog operations used after
conversation state has been verified.
"""

from typing import Any

from depositarai.api.backend_operations import run as api_run
from depositarai.api.shared.backend import LocalBackend
from depositarai.api.shared.catalog import sealed_bundle
from depositarai.api.shared.catalog_limits import MAX_RETRIEVED
from depositarai.api.shared.config import Settings
from depositarai.conditions.predicates import combine
from depositarai.conditions.query import validate_conditions

from .index import area_members, condition_parts


class RetrievalBackend(LocalBackend):
    operations = LocalBackend.operations | {"condition_states"}

    def dispatch(self, operation: str, payload: dict[str, Any]):
        return run(operation, payload, Settings.from_environment())


def run(operation: str, payload: dict[str, Any], settings: Settings):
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
            k: condition_parts(
                k, bundle.condition_metadata[k], conditions, area
            )
            for k in ids
        }
        return {
            "manifest_sha256": bundle.manifest_sha256,
            "states": {k: combine(v.values()) for k, v in parts.items()},
            "parts": parts,
        }
    return api_run(operation, payload, settings)
