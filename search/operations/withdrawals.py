"""Maintain the list of datasets withdrawn from search results.

Releases mount ``eligibility/`` under the state root read-only and apply
``withdrawn.json`` on every request (see ``search.eligibility``). Every
function here runs under the product lock with a retained state store.

Automatic entries come from a definite upstream answer (404 or 403) and
leave only after the dataset is seen public again; an older catalog never
restores them. Manual entries, such as takedown requests, leave only through
an explicit restore.
"""

from __future__ import annotations

import math
import os
import re
import time
from typing import Literal, overload

from search import eligibility
from search.catalog.bundle import CatalogBundle
from search.operations.metadata import visibility
from search.operations.shared import private_io

LAST_CHECK = "visibility-check.json"
CHECK_SECONDS = 120
# Confirmation requests per check, shared by new and restoring datasets.
MAX_CONFIRMATIONS = 100
# More missing names than this looks like an upstream fault, not
# withdrawals, so the check changes nothing.
ANOMALY_MINIMUM = 20
ANOMALY_FRACTION = 0.02
_DIGEST = re.compile(r"[0-9a-f]{64}")

ERROR_CODES = frozenset(
    "withdrawal_" + code
    for code in (
        "dataset_invalid",
        "dataset_unknown",
        "already_manual",
        "not_listed",
        "catalog_unavailable",
        "source_unavailable",
    )
)


class WithdrawalError(ValueError):
    """``args[0]`` is one of :data:`ERROR_CODES`."""


@overload
def _directory(store, *, create: Literal[True]) -> int: ...


@overload
def _directory(store, *, create: Literal[False]) -> int | None: ...


def _directory(store, *, create: bool) -> int | None:
    try:
        return private_io.open_child_directory(store.fd, eligibility.DIRECTORY)
    except FileNotFoundError:
        if not create:
            return None
        return private_io.open_child_directory(
            store.fd, eligibility.DIRECTORY, create=True
        )


def _read_list(fd):
    try:
        raw = private_io.read_file(
            fd,
            eligibility.FILE_NAME,
            mode=0o600,
            max_bytes=eligibility.MAX_BYTES,
        )
    except FileNotFoundError:
        raise eligibility.EligibilityError("eligibility_unavailable") from None
    return eligibility.parse(raw)


def current(store):
    """Read the list. An uninitialized state has no eligibility directory."""
    fd = _directory(store, create=False)
    if fd is None:
        return eligibility.EMPTY
    try:
        return _read_list(fd)
    finally:
        os.close(fd)


def prepare_mount(store, *, create):
    """Initialize a fresh mount or verify the existing withdrawal list."""
    fd = _directory(store, create=False)
    if fd is not None:
        try:
            _read_list(fd)
        finally:
            os.close(fd)
        return
    if not create:
        raise eligibility.EligibilityError("eligibility_unavailable")
    fd = private_io.open_child_directory(
        store.fd, eligibility.DIRECTORY, create=True
    )
    try:
        private_io.write_file(
            fd,
            eligibility.FILE_NAME,
            eligibility.encode(0, {}),
            max_bytes=eligibility.MAX_BYTES,
        )
        private_io.verify_directory(fd, store.root / eligibility.DIRECTORY)
    finally:
        os.close(fd)


def _publish(store, previous, datasets):
    """Atomically replace the list; the API applies it on its next read."""
    encoded = eligibility.encode(previous.version + 1, datasets)
    value = eligibility.parse(encoded)
    fd = _directory(store, create=True)
    try:
        private_io.write_file(
            fd,
            eligibility.FILE_NAME,
            encoded,
            replace=True,
            max_bytes=eligibility.MAX_BYTES,
        )
        private_io.verify_directory(fd, store.root / eligibility.DIRECTORY)
    finally:
        os.close(fd)
    return value


def observed_at(now):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))


def catalog_datasets(store):
    """Map each dataset ID served or staged here to its catalogued name."""
    datasets = {}
    for record in ("active.json", "candidate.json"):
        try:
            value = store.read(record)
        except FileNotFoundError:
            continue
        if (
            type(value) is not dict
            or type(value.get("bundle_id")) is not str
            or type(value.get("manifest_sha256")) is not str
            or _DIGEST.fullmatch(value["bundle_id"]) is None
        ):
            raise WithdrawalError("withdrawal_catalog_unavailable")
        bundle = CatalogBundle.load(
            store.root / "cache/bundles" / ("sha256-" + value["bundle_id"]),
            expected_manifest_sha256=value["manifest_sha256"],
        )
        for document in bundle.documents:
            datasets[document["dataset_id"]] = document["name"]
    if not datasets:
        raise WithdrawalError("withdrawal_catalog_unavailable")
    return datasets


def _report(action, value, **fields):
    return {
        "schema_version": 1,
        "status": action,
        "eligibility": value.report(),
        **fields,
    }


def withdrawal(store, dataset_id, *, now):
    """Plan withdrawing one catalogued dataset by operator decision.

    Validation happens before any receipt, so a mistyped ID leaves none.
    """
    validate_dataset_id(dataset_id)
    if dataset_id not in catalog_datasets(store):
        raise WithdrawalError("withdrawal_dataset_unknown")
    previous = current(store)
    return previous, manual_withdrawal(previous, dataset_id, now=now)


def validate_dataset_id(dataset_id):
    if (
        type(dataset_id) is not str
        or eligibility.DATASET_ID.fullmatch(dataset_id) is None
    ):
        raise WithdrawalError("withdrawal_dataset_invalid")


def manual_withdrawal(previous, dataset_id, *, now):
    entry = previous.datasets.get(dataset_id)
    if entry is not None and entry["evidence"] == "manual":
        raise WithdrawalError("withdrawal_already_manual")
    datasets = dict(previous.datasets)
    # A manual decision replaces an automatic entry, so a later public
    # observation cannot undo it.
    datasets[dataset_id] = {
        "evidence": "manual",
        "observed_at": observed_at(now),
    }
    return datasets


def restoration(store, dataset_id):
    """Plan returning one listed dataset to results, whatever withdrew it."""
    previous = current(store)
    return previous, manual_restoration(previous, dataset_id)


def manual_restoration(previous, dataset_id):
    if dataset_id not in previous.datasets:
        raise WithdrawalError("withdrawal_not_listed")
    return {
        key: entry
        for key, entry in previous.datasets.items()
        if key != dataset_id
    }


def publish(store, previous, datasets, action):
    """Publish a planned manual change and report it."""
    return _report(action, _publish(store, previous, datasets))


def plan_check(store, *, names, state, now, deadline):
    """Decide changes from upstream answers without writing anything.

    ``names(deadline)`` lists public dataset names and must raise rather than
    return a partial list; ``state(dataset_id, deadline)`` returns one of the
    ``visibility`` states.
    """
    return plan_visibility(
        catalog_datasets(store),
        current(store),
        names=names,
        state=state,
        now=now,
        deadline=deadline,
    )


def plan_visibility(catalog, previous, *, names, state, now, deadline):
    try:
        public = names(deadline)
    except (OSError, ValueError):
        raise WithdrawalError("withdrawal_source_unavailable") from None
    missing = sorted(
        key
        for key, name in catalog.items()
        if name not in public and key not in previous.datasets
    )
    automatic = sorted(
        key
        for key, entry in previous.datasets.items()
        if entry["evidence"] != "manual"
    )
    plan = {
        "previous": previous,
        "catalog_datasets": len(catalog),
        "missing": len(missing),
        "withdraw": {},
        "restore": [],
        "unknown": 0,
        "anomaly": False,
    }
    limit = max(ANOMALY_MINIMUM, math.ceil(len(catalog) * ANOMALY_FRACTION))
    if len(missing) > limit:
        plan.update(anomaly=True, unknown=len(missing) + len(automatic))
        return plan
    budget = MAX_CONFIRMATIONS
    for key in missing + automatic:
        if budget <= 0 or time.monotonic() >= deadline:
            plan["unknown"] += 1
            continue
        budget -= 1
        answer = state(key, deadline)
        if key in previous.datasets:
            if answer == visibility.PUBLIC:
                plan["restore"].append(key)
            elif answer == visibility.UNKNOWN:
                plan["unknown"] += 1
        elif answer in {visibility.NOT_FOUND, visibility.PRIVATE}:
            plan["withdraw"][key] = {
                "evidence": answer,
                "observed_at": observed_at(now),
            }
        elif answer != visibility.PUBLIC:
            plan["unknown"] += 1
    return plan


def planned_datasets(plan):
    datasets = {
        key: entry
        for key, entry in plan["previous"].datasets.items()
        if key not in plan["restore"]
    }
    datasets.update(plan["withdraw"])
    return datasets


def apply_check(store, plan):
    """Publish a planned change, if any, and return the check report."""
    previous = plan["previous"]
    changed = bool(plan["withdraw"] or plan["restore"])
    value = previous
    if changed:
        value = _publish(store, previous, planned_datasets(plan))
    status = "anomaly" if plan["anomaly"] else "checked"
    return _report(
        status,
        value,
        changed=changed,
        catalog_datasets=plan["catalog_datasets"],
        missing=plan["missing"],
        withdrawn=sorted(plan["withdraw"]),
        restored=plan["restore"],
        unknown=plan["unknown"],
    )


def record_check(store, report, *, now):
    """Keep only the latest check outcome; receipts record changes."""
    value = {
        "schema_version": 1,
        "status": report["status"],
        "checked_at": observed_at(now),
    }
    for key in (
        "eligibility",
        "error_code",
        "changed",
        "catalog_datasets",
        "missing",
        "unknown",
    ):
        if key in report:
            value[key] = report[key]
    for key in ("withdrawn", "restored"):
        if key in report:
            value[key] = len(report[key])
    store.write(LAST_CHECK, value, replace=True)


def summary(store):
    """Report the published list and the latest check for ``status``."""
    try:
        value = current(store).report()
    except (OSError, ValueError):
        value = {"status": "invalid"}
    try:
        last = store.read(LAST_CHECK)
    except FileNotFoundError:
        last = None
    except (OSError, ValueError):
        last = {"status": "invalid"}
    return {"list": value, "last_check": last}
