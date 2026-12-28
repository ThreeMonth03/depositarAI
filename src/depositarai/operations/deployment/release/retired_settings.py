"""Move site overrides before Helm supplies defaults."""

# Remove after 2027-03-31.
from __future__ import annotations

from copy import deepcopy
from typing import Any

from .commands import ReleaseError

RENAMES = {
    "trace.enabled": "sharedSearches.enabled",
    "trace.expiryReady": "sharedSearches.deletionTimerVerified",
    "trace.hostPath": "sharedSearches.hostPath",
    "trace.nodeHostname": "sharedSearches.nodeHostname",
    "trace.directory": "sharedSearches.directory",
    "site.title": "page.title",
    "storage.quota": "storage.visitorCounters",
    "monitoring": "monitoringKeepsLogs",
    "inputs.eligibility": "inputs.withdrawals",
    "eligibility.metricsNamespace": "monitoring.namespace",
    "eligibility.metricsRelease": "monitoring.release",
    "withdrawals.metricsNamespace": "monitoring.namespace",
    "withdrawals.metricsRelease": "monitoring.release",
    "sourceLogExpiryReady": "logCleanupConfirmed",
    # The chart now takes entry, placement and refresh settings separately.
    "cutover.publicOrigin": "entry.origin",
    "cutover.nodeName": "placement.nodeName",
    "cutover.refreshSlot": "refresh.slot",
    "cutover.enabled": None,
    "cutover.gpuEnabled": None,
    "cutover.redisEnabled": None,
    "cutover.office.precheck": "entry.proxy.precheck",
    "cutover.office.enabled": "entry.proxy.enabled",
    "cutover.office.bindAddress": "entry.proxy.bindAddress",
    "cutover.office.bindPort": "entry.proxy.bindPort",
    "cutover.office.vmCIDR": "entry.proxy.frontMachineCIDR",
    "entry.proxy.vmCIDR": "entry.proxy.frontMachineCIDR",
    "images.office-origin": "images.frontMachineListener",
    "limits.office-origin": "limits.frontMachineListener",
    "requests.office-origin": "requests.frontMachineListener",
    "restartNonce.office-origin": "restartNonce.frontMachineListener",
    "cutover.office.clientFingerprints": "entry.proxy.clientFingerprints",
    "cutover.office.settings": "entry.proxy.settings",
    "cutover.office.tls": "entry.proxy.tls",
    "entryPolicy.session_limit": "entryPolicy.session_per_guest",
    "entryPolicy.quota_individual_window_seconds": (
        "entryPolicy.quota_guest_window_seconds"
    ),
    "entryPolicy.tightened_quotas.session_limit": (
        "entryPolicy.tightened_quotas.session_per_guest"
    ),
}


def _parent(values: dict[str, Any], path: str, *, create: bool = False):
    *parts, key = path.split(".")
    if path == "site.title" and not isinstance(values.get("site"), dict):
        return {}, key
    if path == "monitoring" and isinstance(values.get(path), dict | None):
        return {}, key  # A table now. The old name was a switch.
    for part in parts:
        values = (
            values.setdefault(part, {}) if create else values.get(part, {})
        )
        if not isinstance(values, dict):
            if not create and parts[0] in {"entryPolicy", "inputs"}:
                # The schema checks these tables, including blank overrides.
                return {}, key
            raise ReleaseError(f"{part} must be a table")
    return values, key


def _over(installed: Any, given: Any):
    if isinstance(installed, dict) and isinstance(given, dict):
        changes = {
            key: _over(installed.get(key), value)
            for key, value in given.items()
        }
        return {**installed, **changes}
    return given


def _rename(
    values: dict[str, Any], installed: dict[str, Any], new: str, value: Any
):
    """Store the value of an old name. Return whether the new one agrees."""
    target, key = _parent(values, new, create=True)
    before, _ = _parent(installed, new)
    if key in before and before[key] == target.get(key):
        value = target[key] = _over(before[key], value)
    current = target.setdefault(key, value)
    return type(current) is type(value) and current == value


def _restore_table(
    values: dict[str, Any], installed: dict[str, Any], old: str
):
    """Put back the table that the old switch replaced in the options."""
    if old == "monitoring" and old in installed:
        values[old] = deepcopy(installed[old])


def _announce(old: str, new: str | None):
    action = f"use {new}" if new else "remove"
    print(f"{old}: {action} by 2027-03-31.")


def migrate(
    overrides: dict, installed: dict | None = None, *, announce: bool = False
) -> dict:
    """Return a copy with only current names and no chart defaults.

    :param installed: the values of the last release with current names, if
        they are part of ``overrides``. An old name then wins over them,
        because only the operator can have given it.
    :param announce: print the changes once, when checking the site file.
    """
    values = deepcopy(overrides)
    installed = installed or {}
    for old, new in RENAMES.items():
        source, key = _parent(values, old)
        if key not in source:
            continue
        if announce:
            _announce(old, new)
        value = source.pop(key)
        _restore_table(values, installed, old)
        if new is None:
            if value is not True:
                raise ReleaseError(f"{old} is retired. Please delete it.")
            continue
        if not _rename(values, installed, new, value):
            raise ReleaseError(f"{old} and {new} disagree")

    if values.pop("trace", {}):
        raise ReleaseError("unknown setting below trace")
    _remove_retired_tables(values)
    return values


def _remove_retired_tables(values: dict[str, Any]):
    cutover = values.get("cutover", {})
    if cutover.pop("office", {}):
        raise ReleaseError("unknown setting below cutover")
    for name in ("cutover", "eligibility", "withdrawals"):
        if values.pop(name, {}):
            raise ReleaseError(f"unknown setting below {name}")
