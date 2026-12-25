"""Validate the observation and receipt lineage behind latest.json."""

from __future__ import annotations

import math
import os
import re
import time
from collections.abc import Mapping
from typing import Any

from depositarai.catalog.build import policy
from depositarai.serialization import compact_json

from . import scan_pair, storage
from .cache import CacheRun
from .ckan import ENDPOINT

ONLINE_CONSISTENCY = frozenset(
    {"two_matching_full_scans", "two_reconciled_full_scans"}
)
SHA256 = re.compile(r"[0-9a-f]{64}\Z")


class ObservationError(storage.SyncError):
    """Refuse invalid observation evidence before publishing latest."""

    def __init__(self, message: str, *, code: str = "evidence_invalid"):
        super().__init__(message)
        self.code = code


def observation(
    kind: str,
    snapshot_sha256: str,
    run_id: str,
    interval: tuple[float | None, float | None] = (None, None),
):
    return {
        "schema_version": 1,
        "kind": kind,
        "clock": "operator_utc",
        "started_at": interval[0],
        "completed_at": interval[1],
        "source_endpoint": ENDPOINT,
        "snapshot_sha256": snapshot_sha256,
        "evidence_run_id": run_id,
    }


def _timestamp(value: Any) -> float:
    if not scan_pair.is_timestamp(value):
        raise ObservationError(
            "invalid metadata operator timestamp", code="clock_invalid"
        )
    return value


def validate_observation(
    value: Any, latest: Mapping[str, Any], checked_at: float
):
    fields = set(observation("unknown_legacy", "", ""))
    if (
        type(value) is not dict
        or set(value) != fields
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or type(value["kind"]) is not str
        or value["kind"]
        not in {"complete_online", "unknown_offline", "unknown_legacy"}
        or value["clock"] != "operator_utc"
        or value["source_endpoint"] != ENDPOINT
        or value["snapshot_sha256"] != latest["snapshot_sha256"]
        or type(value["evidence_run_id"]) is not str
        or storage.RUN_ID.fullmatch(value["evidence_run_id"]) is None
    ):
        raise ObservationError("invalid metadata source observation")
    fetched = _timestamp(latest["fetched_at"])
    if fetched > _timestamp(checked_at):
        raise ObservationError(
            "cached metadata timestamp is in the future", code="clock_future"
        )
    if value["kind"] == "complete_online":
        started, completed = (
            _timestamp(value["started_at"]),
            _timestamp(value["completed_at"]),
        )
        if started > completed:
            raise ObservationError(
                "metadata observation clock reversed", code="clock_reversed"
            )
        if completed > fetched:
            raise ObservationError(
                "metadata observation is in the future", code="clock_future"
            )
        consistent = latest["source_consistency"] in ONLINE_CONSISTENCY
    else:
        consistent = (
            value["started_at"] is None and value["completed_at"] is None
        )
        if value["kind"] == "unknown_offline":
            consistent = (
                consistent
                and latest["source_consistency"] == "offline_not_checked"
            )
    if not consistent:
        raise ObservationError("metadata observation consistency mismatch")


def receipt_times(
    receipt: Mapping[str, Any], latest: Mapping[str, Any], checked_at: float
):
    decision = _timestamp(receipt.get("decision_at"))
    if decision < latest["fetched_at"] or decision > checked_at:
        raise ObservationError(
            "metadata decision timestamp is in the future",
            code="clock_future",
        )
    used = receipt.get("cache_used_at")
    if (
        "cache_used_at" not in receipt
        or type(receipt.get("cache_hit")) is not bool
    ):
        raise ObservationError("invalid metadata cache-use evidence")
    if receipt["cache_hit"]:
        if not latest["fetched_at"] <= _timestamp(used) <= decision:
            raise ObservationError(
                "metadata cache-use clock reversed", code="clock_reversed"
            )
    elif used is not None:
        raise ObservationError("unexpected metadata cache-use timestamp")


def _source_receipt(
    receipt: Any,
    latest: Mapping[str, Any],
    observation: Mapping[str, Any],
    run_id: str,
    version: int,
    checked_at: float,
):
    if (
        type(receipt) is not dict
        or type(receipt.get("schema_version")) is not int
        or receipt["schema_version"] != version
        or receipt.get("run_id") != run_id
        or receipt.get("status") != "ready"
        or receipt.get("source_endpoint") != ENDPOINT
        or any(
            receipt.get(key) != latest[key]
            for key in ("snapshot_sha256", "source_consistency", "fetched_at")
        )
    ):
        raise ObservationError("metadata source receipt identity mismatch")
    _timestamp(receipt["fetched_at"])
    if version == 1:
        if observation["kind"] != "unknown_legacy" or any(
            key in receipt
            for key in ("source_observation", "decision_at", "cache_used_at")
        ):
            raise ObservationError("invalid legacy metadata source receipt")
    else:
        original = receipt.get("source_observation")
        validate_observation(original, latest, checked_at)
        if compact_json(original) != compact_json(observation):
            raise ObservationError("metadata source observation changed")
        receipt_times(receipt, latest, checked_at)
        if receipt["cache_hit"] != (run_id != observation["evidence_run_id"]):
            raise ObservationError("metadata cache-use lineage mismatch")


def _read_receipt(runs_fd: int, run_id: str):
    run_fd = storage.private_directory(runs_fd, run_id)
    try:
        if "failure.json" in os.listdir(run_fd):
            raise storage.SyncError("latest metadata run is quarantined")
        return storage.read_record(run_fd, "result.json")
    finally:
        os.close(run_fd)


def verified_latest(run: CacheRun, checked_at: float):
    value = storage.read_record(run.root_fd, "latest.json")
    fields = {
        "schema_version",
        "endpoint",
        "run_id",
        "snapshot_sha256",
        "bundle_id",
        "manifest_sha256",
        "fetched_at",
        "source_consistency",
        "document_count",
    }
    if type(value) is dict and value.get("schema_version") == 2:
        fields.add("source_observation")
    if (
        type(value) is not dict
        or set(value) != fields
        or type(value["schema_version"]) is not int
        or value["schema_version"] not in (1, 2)
        or value["endpoint"] != ENDPOINT
        or not isinstance(value["run_id"], str)
        or storage.RUN_ID.fullmatch(value["run_id"]) is None
        or any(
            not isinstance(value[key], str)
            or SHA256.fullmatch(value[key]) is None
            for key in ("snapshot_sha256", "bundle_id", "manifest_sha256")
        )
        or type(value["fetched_at"]) not in (int, float)
        or not math.isfinite(value["fetched_at"])
        or type(value["source_consistency"]) is not str
        or value["source_consistency"]
        not in ONLINE_CONSISTENCY | {"offline_not_checked"}
        or type(value["document_count"]) is not int
        or not 1 <= value["document_count"] <= policy.MAX_ROWS
    ):
        raise storage.SyncError("invalid latest metadata cache pointer")
    receipt = _read_receipt(run.folders["runs"], value["run_id"])
    for key in (
        "snapshot_sha256",
        "bundle_id",
        "manifest_sha256",
        "fetched_at",
        "source_consistency",
        "document_count",
    ):
        if type(receipt) is not dict or receipt.get(key) != value[key]:
            raise storage.SyncError(
                "latest pointer does not match its immutable receipt"
            )
    observed = (
        observation(
            "unknown_legacy", value["snapshot_sha256"], value["run_id"]
        )
        if value["schema_version"] == 1
        else value["source_observation"]
    )
    validate_observation(observed, value, checked_at)
    _source_receipt(
        receipt,
        value,
        observed,
        value["run_id"],
        value["schema_version"],
        checked_at,
    )
    origin_id = observed["evidence_run_id"]
    origin_version = 1 if observed["kind"] == "unknown_legacy" else 2
    # A legacy observation must still lead to a version 1 receipt.
    if (
        origin_id != value["run_id"]
        or origin_version != value["schema_version"]
    ):
        origin = (
            receipt
            if origin_id == value["run_id"]
            else _read_receipt(run.folders["runs"], origin_id)
        )
        _source_receipt(
            origin,
            value,
            observed,
            origin_id,
            origin_version,
            checked_at,
        )
    return {
        **value,
        "schema_version": 2,
        "source_observation": observed,
    }


def check_deadline(deadline: float):
    if time.monotonic() >= deadline:
        raise ObservationError(
            "metadata sync deadline exceeded", code="timeout"
        )
