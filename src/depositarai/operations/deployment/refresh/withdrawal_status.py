"""Report the last public confirmations alongside the withdrawal list."""

import json
from collections.abc import Mapping, Set

from depositarai import eligibility
from depositarai.serialization import strict_json

WAITING = "visibility_waiting"


def encode(listed: eligibility.Withdrawals, waiting: Set[str]):
    # A second copy of the IDs could exceed the ConfigMap limit. Positions
    # refer to the canonical list in this version only.
    positions = [i for i, key in enumerate(listed.datasets) if key in waiting]
    if not positions:
        return ""
    return json.dumps(
        {"version": listed.version, "positions": positions},
        separators=(",", ":"),
    )


def waiting_ids(listed: eligibility.Withdrawals, data: Mapping[str, str]):
    """Ignore missing or stale observations from a different list."""
    raw = data.get(WAITING)
    if not raw:
        return set()
    try:
        saved = strict_json(raw.encode("ascii"))
        if saved["version"] != listed.version:
            return set()
        keys = tuple(listed.datasets)
        positions = saved["positions"]
        if not all(type(i) is int and 0 <= i < len(keys) for i in positions):
            return set()
        return {
            keys[i]
            for i in positions
            if listed.datasets[keys[i]]["evidence"] != "manual"
        }
    except (ValueError, LookupError, TypeError):
        return set()


def report(waiting: Set[str]):
    result: dict[str, int | str] = {"waiting_for_refresh": len(waiting)}
    if waiting:
        result["message"] = (
            "Public again, but a catalog may still have old text. "
            "The hourly check restores each dataset once the current "
            "catalog has read it since withdrawal and any catalog you "
            "can return to has done the same or leaves it out."
        )
    return result
