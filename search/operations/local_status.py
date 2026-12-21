"""Classify local staging receipts without observing services."""

from __future__ import annotations

import os
import stat

_CATALOG_OPERATIONS = frozenset(
    {
        "sync",
        "prepare-index",
        "build-catalog-images",
        "start-index",
        "import-index",
        "reconcile-index",
        "build-vectors",
    }
)
_APP_DIRECTORIES = {
    "image-builds",
    "secrets",
    "inference",
    "releases",
    "gateway",
    "gateway-standby",
    "gateway-switch",
    "runtime-epochs",
}
_APP_RECORDS = {
    "image-candidate.json",
    "api-key-identity.json",
    "inference-candidate.json",
    "release-candidate.json",
    "query-candidate.json",
}


def _operation_reasons(operations, reasons):
    for item in operations:
        if item["status"] == "started":
            reasons.add("operation_incomplete")
        if item["status"] == "failed":
            reasons.add("operation_failed")


def _check_artifacts(store, names, reasons):
    for name in names & (_APP_DIRECTORIES | _APP_RECORDS):
        info = os.stat(name, dir_fd=store.fd, follow_symlinks=False)
        directory = name in _APP_DIRECTORIES
        if (
            info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)
            or not (
                stat.S_ISDIR(info.st_mode)
                if directory
                else stat.S_ISREG(info.st_mode)
            )
            or (not directory and info.st_nlink != 1)
        ):
            reasons.add("artifact_invalid")


def classify_local_state(store, operations):
    """Classify local staging receipts."""
    names = set(os.listdir(store.fd))
    reasons = set()
    _check_artifacts(store, names, reasons)
    _operation_reasons(operations, reasons)
    if reasons:
        status = "recovery_required"
    elif names & (_APP_DIRECTORIES | _APP_RECORDS) or any(
        item["operation"] not in _CATALOG_OPERATIONS for item in operations
    ):
        status = "partially_prepared"
    else:
        status = "staged"
    return {
        "status": status,
        "recovery_reasons": sorted(reasons),
    }
