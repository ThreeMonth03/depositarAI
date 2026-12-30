"""Read and lock the k3s refresh journal shared by refresh and release."""

from __future__ import annotations

import os
import pwd
import re
from collections.abc import Mapping
from contextlib import contextmanager
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog.index_name import GENERATION
from depositarai.serialization import strict_json

# Remove after 2027-03-31: settings without environment assume this namespace.
# The chart's Pod label is independent of the namespace.
FALLBACK_NAMESPACE = "depositarai-shadow"
# The Kubernetes namespace can hold a Helm release with a different name.
NAMESPACE = os.environ.get("SITE_NAMESPACE", FALLBACK_NAMESPACE)
# The label of a namespace that names the folder with its settings.
FOLDER_LABEL = "depositarai-folder"
API = "conversation-api"
# The API Service selects the Deployment serving this copy of the catalog.
SLOT = "depositarai-catalog-slot"
SWITCH = "depositar.ai/catalog-switch"
# The settings key "seed" holds the first catalog even after promotion.
# Its slot is "first" on new sites. Older selectors and journals use "seed".
FIRST_SLOTS = ("first", "seed")
STATE = "refresh.json"
JOURNAL_MISSING = "k3s_refresh_journal_missing"
SETTINGS = "refresh-settings.json"
# The digest of the embedding image whose vectors are in the index.
COMPARED = "compared-embedding-digest"
MAX_BYTES = 32768
# The timer in deploy/systemd starts the refresh at this time, in UTC. The
# code counts all other times of the refresh from it, and the tests compare it
# with the timer and with the maintenance window in the handbook. A site can
# choose another one with refresh.start.
START = time(19, 30)


def start_on(day: date, start: time = START):
    """Return the time at which the refresh starts on that day."""
    return datetime.combine(day, start, timezone.utc)


@contextmanager
def as_owner(root: Path | str):
    """Let root act as the refresh account while it uses that account's files.

    So no path or link from the account reaches more than the account itself.
    Callers still check every value, because the account may write anything.
    Another user, or the account itself, only keeps its own rights.
    """
    if os.geteuid() != 0:
        yield
        return
    account = pwd.getpwuid(os.lstat(root).st_uid)
    groups, home = os.getgroups(), os.environ["HOME"]
    try:
        os.initgroups(account.pw_name, account.pw_gid)
        os.setegid(account.pw_gid)
        os.seteuid(account.pw_uid)
        os.environ["HOME"] = account.pw_dir
        yield
    finally:
        os.environ["HOME"] = home
        os.seteuid(0)
        os.setegid(0)
        os.setgroups(groups)


class RefreshStateError(ValueError):
    """A fixed error code for a problem with the active catalog or journal."""


class SlotPendingError(RefreshStateError):
    """The previous refresh must be resolved before another starts."""


def require_clear_journal(state: Mapping[str, Any]):
    if "pending" in state:
        raise SlotPendingError("k3s_refresh_slot_pending")


def _last_switch(service: Mapping[str, Any]):
    annotations = service["metadata"].get("annotations") or {}
    return {
        "slot": service["spec"].get("selector", {}).get(SLOT),
        "id": annotations.get(SWITCH),
    }


def require_current(state: Mapping[str, Any], service: Mapping[str, Any]):
    """Refuse a restored journal that is older than the last switch.

    An older version records no switch for its active slot. Then only the
    slot and the Service can be compared.
    """
    slot, uid = state["active"]["slot"], service["metadata"]["uid"]
    last, saved = _last_switch(service), state.get("catalog_switch", {})
    if slot != last["slot"] or state.get("service_uid", uid) != uid:
        raise RefreshStateError("k3s_refresh_journal_mismatch")
    # A writer can advance the day or clear pending on rollback without
    # updating the switch. A restored copy still matches its own day and
    # pending flag, so it must pass the switch ID check.
    day_advanced = (
        "day" in saved and "day" in state and saved["day"] != state["day"]
    )
    cleared = saved.get("pending") is True and "pending" not in state
    if (
        not (day_advanced or cleared)
        and saved.get("slot") == slot
        and saved.get("id") != last["id"]
    ):
        raise RefreshStateError("k3s_refresh_journal_mismatch")
    return last


def first_state(seed: Mapping[str, Any], service: Mapping[str, Any]):
    """Start a journal, unless the route shows that one was lost."""
    last = _last_switch(service)
    if (
        last["slot"] not in FIRST_SLOTS
        or last["id"] is not None
        or seed.get("slot", "seed") != last["slot"]
    ):
        raise RefreshStateError(JOURNAL_MISSING)
    return {
        "active": initial_catalog(seed),
        "service_uid": service["metadata"]["uid"],
        "catalog_switch": {**last, "day": None},
    }


def read_record(fd: int):
    """Read an existing private journal under the opened refresh root."""
    return strict_json(
        private_io.read_file(fd, STATE, mode=0o600, max_bytes=MAX_BYTES)
    )


def save_record(fd: int, state: dict[str, Any]):
    """Keep the switch bound to this write, even before a route change."""
    if switch := state.get("catalog_switch"):
        switch.update(day=state.get("day"), pending="pending" in state)
    private_io.write_json(fd, STATE, state, replace=True, max_bytes=MAX_BYTES)


def rejected(state: Mapping[str, Any], digest: str):
    """Keep a rejection across later switches and older journal writers."""
    return digest == state.get("rejected") or digest in state.get(
        "rejected_catalogs", ()
    )


def serves_restored(state: Mapping[str, Any]):
    """Say if the site still serves the catalog that an operator restored.

    Older journals don't name its slot. Then it is the active one.
    """
    slot = state["active"]["slot"]
    return "rejected" in state and state.get("restored_slot", slot) == slot


def rollback_catalog(state: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """A release can change again, but a rejected copy stays rejected."""
    previous = state.get("previous")
    if not previous or state.get("previous_unserved"):
        return None
    if rejected(state, previous["bundle_id"]):
        return None
    return previous


def resume(state: dict[str, Any]):
    """End the scheduling pause without making a rejected bundle eligible."""
    if digest := state.pop("rejected", None):
        history = state.setdefault("rejected_catalogs", [])
        if digest not in history:
            history.append(digest)
    state.pop("restored_slot", None)


def initial_catalog(seed: Mapping[str, Any]):
    """Read the first catalog, including old settings without a slot."""
    slot = seed.get("slot", "seed")
    if slot not in FIRST_SLOTS:
        raise RefreshStateError("k3s_refresh_initial_slot_invalid")
    return {**seed, "slot": slot}


def valid_slot(slot: str):
    """Accept the first slot or one that is named after its generation."""
    return slot in FIRST_SLOTS or re.fullmatch(GENERATION, slot) is not None


def committed_slot(state: Mapping[str, Any]):
    """Return the active slot, or None while a switch is under way."""
    slot = state["active"]["slot"]
    return slot if "pending" not in state and valid_slot(slot) else None


def api_name(slot: str):
    """Name the Deployment, ConfigMap and Secret of a slot's API."""
    return API if slot in FIRST_SLOTS else f"{API}-{slot}"


def candidate_spec(
    spec: dict[str, Any], claim: str, candidate: Mapping[str, Any]
):
    """Let the API of a template serve the catalog of one slot."""
    binding_name = api_name(candidate["slot"])
    spec["replicas"] = 1
    spec["selector"]["matchLabels"][SLOT] = candidate["slot"]
    pod = spec["template"]
    pod["metadata"]["labels"][SLOT] = candidate["slot"]
    mount = "sha256-" + candidate["bundle_id"]
    [api] = pod["spec"]["containers"]
    for entry in api["env"]:
        if entry["name"] == "SEARCH_API_BUNDLE_PATH":
            entry["value"] = "/catalog/" + mount
        elif entry["name"] == "SEARCH_API_MANIFEST_SHA256":
            entry["value"] = candidate["manifest"]
    for item in api["volumeMounts"]:
        if item["name"] == "catalog-bundle":
            item.update(
                mountPath="/catalog/" + mount, subPath="bundles/" + mount
            )
    volumes = {volume["name"]: volume for volume in pod["spec"]["volumes"]}
    volumes["catalog-bundle"]["persistentVolumeClaim"]["claimName"] = claim
    volumes["query-binding"]["configMap"]["name"] = binding_name
    volumes["query-credentials"]["secret"]["secretName"] = binding_name
    return spec


def served_catalog(spec: Mapping[str, Any]):
    """Return the claim and the catalog that candidate_spec gave a slot."""
    pod = spec["template"]["spec"]
    [api] = pod["containers"]
    env = {entry["name"]: entry.get("value") for entry in api["env"]}
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    path = env["SEARCH_API_BUNDLE_PATH"]
    return volumes["catalog-bundle"]["persistentVolumeClaim"]["claimName"], {
        "slot": spec["selector"]["matchLabels"][SLOT],
        "bundle_id": path.removeprefix("/catalog/sha256-"),
        "manifest": env["SEARCH_API_MANIFEST_SHA256"],
    }
