"""Runtime epochs: completed runtime recoveries beside the records they
recover.

``recover-runtime`` writes one ``runtime-epochs/epoch-NNNN/`` per run:

* ``intent.json`` before any container starts: the releases it recovers,
  the stopped containers it found and the failed recovery receipts it
  supersedes;
* ``probe/``: the receipts of the search probe through the gateway;
* ``complete.json`` once every check passed: the successors table and the
  acceptance evidence.

No record is rewritten. The newest completed epoch is the one in force:
product commands that prove a runtime install its successors table
(``in_force`` with ``process_identity.successors``), so a process that
restarted in a recorded container passes the same comparisons as the
process its record sealed. An epoch without ``complete.json`` attests
nothing; ``status`` reports it until ``retire-receipts`` retires it.
"""

from __future__ import annotations

import os
import re

from search.operations.catalog import execution
from search.operations.deployment.images import build as image_build
from search.operations.shared import private_io

ROOT = "runtime-epochs"
NAME = re.compile(r"epoch-([0-9]{4})")
MAX_EPOCHS = 128
FILES = frozenset({"intent.json", "probe", "complete.json"})
LAYERS = frozenset({"inference", "release", "standby", "gateway"})
COMPLETE_FIELDS = frozenset(
    {
        "schema_version",
        "status",
        "epoch",
        "intent_sha256",
        "revision",
        "release_project",
        "standby_project",
        "activation_complete_sha256",
        "successors",
        "release_acceptance",
        "gateway_acceptance",
        "runtime_verified",
        "active_changed",
    }
)
_SUCCESSOR_FIELDS = frozenset(
    {"layer", "container_ids", "observed_sha256", "sealed_sha256"}
)
_DIGEST = re.compile(r"[0-9a-f]{64}")
_RECEIPT = re.compile(r"op-[0-9a-f]{32}\.json")
_ERRORS = (OSError, ValueError, TypeError, KeyError, RecursionError)


ERROR_CODES = frozenset(
    {"runtime_recovery_epoch_invalid", "runtime_recovery_epoch_limit"}
)


class EpochError(ValueError):
    """A closed ``runtime_recovery_epoch_*`` code; never record bytes."""


def _require(condition, code="invalid"):
    if not condition:
        raise EpochError("runtime_recovery_epoch_" + code)


def _hex(value):
    return type(value) is str and _DIGEST.fullmatch(value) is not None


def names(store):
    """Every epoch directory name, oldest first."""
    if ROOT not in os.listdir(store.fd):
        return []
    descriptor = private_io.open_child_directory(store.fd, ROOT)
    try:
        found = os.listdir(descriptor)
        private_io.verify_directory(descriptor, store.root / ROOT)
    finally:
        os.close(descriptor)
    _require(
        len(found) <= MAX_EPOCHS
        and all(NAME.fullmatch(name) for name in found)
    )
    return sorted(found)


def _successor(entry):
    return (
        type(entry) is dict
        and set(entry) == _SUCCESSOR_FIELDS
        and entry["layer"] in LAYERS
        and type(entry["container_ids"]) is dict
        and 1 <= len(entry["container_ids"]) <= 4
        and all(
            type(role) is str and _hex(identifier)
            for role, identifier in entry["container_ids"].items()
        )
        and _hex(entry["observed_sha256"])
        and _hex(entry["sealed_sha256"])
        and entry["observed_sha256"] != entry["sealed_sha256"]
    )


def _check_intent(intent, name):
    if type(intent) is not dict:
        raise EpochError("runtime_recovery_epoch_invalid")
    receipts = intent.get("superseded_receipts")
    _require(
        intent.get("schema_version") == 1
        and intent.get("status") == "recovery_started"
        and intent.get("epoch") == name
        and type(receipts) is list
        and all(
            type(item) is str and _RECEIPT.fullmatch(item) for item in receipts
        )
    )


def _check_complete(complete, intent, name):
    _require(
        type(complete) is dict
        and set(complete) == COMPLETE_FIELDS
        and complete["schema_version"] == 1
        and complete["status"] == "runtime_recovered"
        and complete["epoch"] == name
        and complete["intent_sha256"] == execution.digest_record(intent)
        and complete["runtime_verified"] is True
        and complete["active_changed"] is False
        and type(complete["successors"]) is list
        and len(complete["successors"]) <= len(LAYERS)
        and all(_successor(entry) for entry in complete["successors"])
    )


def read(store, name):
    """Return one epoch's ``(intent, complete)``; either may be None.

    A run stopped before its intent leaves an empty directory.
    """
    parent = private_io.open_child_directory(store.fd, ROOT)
    try:
        descriptor = private_io.open_child_directory(parent, name)
        try:
            present = set(os.listdir(descriptor))
            records = {
                filename: image_build._record(descriptor, filename)
                for filename in present & {"intent.json", "complete.json"}
            }
        finally:
            os.close(descriptor)
    finally:
        os.close(parent)
    _require(present <= FILES)
    intent = records.get("intent.json")
    complete = records.get("complete.json")
    _require(intent is not None or not present)
    if intent is not None:
        _check_intent(intent, name)
    if complete is not None:
        _check_complete(complete, intent, name)
    return intent, complete


def latest(store):
    """The newest completed epoch as ``(name, intent, complete)``, or None."""
    for name in reversed(names(store)):
        intent, complete = read(store, name)
        if intent is not None and complete is not None:
            return name, intent, complete
    return None


def in_force(store):
    """The successors table of the newest completed epoch, for
    ``process_identity.successors``; empty without one.
    """
    found = latest(store)
    return [] if found is None else found[2]["successors"]


def status(store):
    """Summarize the epochs for ``status`` without observing services.

    :return: ``(summary, reasons, superseded)``: the newest completed epoch
        or None, recovery reasons, and the names of the failed
        recover-runtime receipts that epoch supersedes.
    """
    try:
        found = names(store)
        current = latest(store)
    except _ERRORS:
        return None, {"runtime_epoch_invalid"}, set()
    reasons = set()
    if found and (current is None or current[0] != found[-1]):
        reasons.add("runtime_recovery_incomplete")
    if current is None:
        return None, reasons, set()
    name, intent, complete = current
    summary = {
        "epoch": name,
        **{
            key: complete[key]
            for key in ("revision", "release_project", "standby_project")
        },
    }
    return summary, reasons, set(intent["superseded_receipts"])


def retirable(store):
    """Every epoch except the completed one in force, oldest first."""
    current = latest(store)
    return [
        name for name in names(store) if current is None or name != current[0]
    ]


def require_room(store):
    """Refuse when no further epoch fits; ``retire-receipts`` makes room.

    :return: the next epoch's number.
    """
    found = names(store)
    number = 1 + max(
        (int(name.removeprefix("epoch-")) for name in found), default=0
    )
    _require(len(found) < MAX_EPOCHS and number <= 9999, "limit")
    return number


def open_next(store):
    """Create the next epoch directory before any container starts.

    :return: ``(name, descriptor)``; the caller closes the descriptor.
    """
    number = require_room(store)
    parent = private_io.open_child_directory(
        store.fd, ROOT, create=ROOT not in os.listdir(store.fd)
    )
    try:
        name = "epoch-%04d" % number
        return name, private_io.open_child_directory(parent, name, create=True)
    finally:
        os.close(parent)
