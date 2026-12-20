"""Read Compose refresh receipts from local state."""

from __future__ import annotations

import os

from search.operations.shared import release_diagnostics as diagnostics
from search.operations.state import (
    named_operation_receipts,
    sync_failure_name,
)
from search.operations.withdrawals import observed_at

SUMMARY = "catalog-refresh.json"
RETIRE_METADATA = "retire-metadata-runs"
_NS_PER_SECOND = 1_000_000_000
CUTOVER_PREFLIGHT = "cutover-preflight"
# Outcomes after which an earlier failure no longer needs attention.
HEALTHY = frozenset({"refreshed", "unchanged"})
FAILURE_FIELDS = (
    "status",
    "source_revision",
    "started_at",
    "finished_at",
    "failed_step",
    "error_type",
    "error_code",
    "error_description",
    *diagnostics.KEYS,
    "retry_count",
    "retry_reasons",
    "source_count_checks",
    "site_offline",
    "active_changed",
    "candidate_publish_started",
    "sync_operation_id",
    "prepublication_sync_ids",
    "outage_started_at",
    "steps",
)


def summary(store):
    """Return the last run's summary for ``status``; None before any run."""
    try:
        return store.read(SUMMARY)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"status": "invalid"}


def _unresolved(previous):
    """The failure an earlier run left, kept until a healthy run."""
    if type(previous) is not dict:
        return None
    status = previous.get("status")
    if status in ("refreshed", "unchanged"):
        return None
    failure = previous.get("last_failure")
    failure = failure if type(failure) is dict else None
    if status == "running" and _only_retirement(previous.get("steps")):
        # Archival steps have no candidate or routing side effects.
        return failure
    if status in ("failed", "running"):
        current = {
            key: previous[key] for key in FAILURE_FIELDS if key in previous
        }
        if (
            failure is not None
            and _uses_summary_recovery(failure)
            and _warning_only(current)
            and not _warning_only(failure)
        ):
            return failure
        return current
    return failure


def _only_retirement(steps):
    if type(steps) is not list or not all(
        type(step) is dict for step in steps
    ):
        return False
    return tuple(step.get("step") for step in steps) in (
        (RETIRE_METADATA,),
        ("retire-catalogs",),
        (RETIRE_METADATA, "retire-catalogs"),
    )


def _failure_step_history(steps, failed_step):
    # Retirement is archival bookkeeping before the source read.
    if type(steps) is not list or not all(
        type(step) is dict for step in steps
    ):
        return False
    history = tuple((step.get("step"), step.get("status")) for step in steps)
    if history[:1] in (
        ((RETIRE_METADATA, "metadata_runs_retired"),),
        ((RETIRE_METADATA, "metadata_runs_kept"),),
    ):
        history = history[1:]
    if history[:1] == (("retire-catalogs", "catalogs_retired"),):
        history = history[1:]
    failed = (failed_step, "failed")
    if failed_step == "preflight":
        return history == (failed,)
    ready = ("preflight", "ready")
    retired = ("retire-receipts", "receipts_retired")
    if failed_step == CUTOVER_PREFLIGHT:
        staged = (
            ("sync", "ready"),
            ("stage-catalog", "vectors-complete"),
            ("prepare-query", "query-ready"),
            ("build-images", "images_staged"),
            failed,
        )
        return history in ((ready, *staged), (ready, retired, *staged))
    return history in ((ready, failed), (ready, retired, failed))


def _before_product_changes(failure):
    # A completed download can still fail during candidate publication.
    # Once that write is attempted, the outcome may require reconciliation.
    step = failure.get("failed_step")
    if (
        failure.get("status") != "failed"
        or step not in ("preflight", "sync")
        or failure.get("site_offline") is not False
        or failure.get("active_changed", False) is not False
    ):
        return False
    if any(
        key in failure
        for key in ("steps", "active_changed", "candidate_publish_started")
    ) and not _failure_step_history(failure.get("steps"), step):
        return False
    if step == "preflight":
        return failure.get("candidate_publish_started", False) is False
    if "candidate_publish_started" in failure:
        return failure["candidate_publish_started"] is False
    # Legacy summaries did not record publication intent. MetadataSourceError
    # was raised while collecting metadata, before publication could start.
    return failure.get("error_type") == "MetadataSourceError"


def _warning_only(failure):
    if _before_product_changes(failure):
        return True
    # A completed staging sequence can refuse the outage before any stop.
    return (
        failure.get("status") == "failed"
        and failure.get("failed_step") == CUTOVER_PREFLIGHT
        and failure.get("active_changed") is False
        and failure.get("site_offline") is False
        and failure.get("candidate_publish_started") is True
        and _failure_step_history(failure.get("steps"), CUTOVER_PREFLIGHT)
    )


def _uses_summary_recovery(failure):
    # Finished failures record the activation outcome. New running
    # summaries carry the sync IDs, including when copied to last_failure.
    # Legacy failures defer to the remaining operation receipts.
    return "active_changed" in failure or "prepublication_sync_ids" in failure


def failure_status(report):
    """Return a warning or a recovery indication from the last failure."""
    failure = _unresolved(report)
    if failure is None:
        return False, None
    if not _warning_only(failure):
        return _uses_summary_recovery(failure), None
    return False, {
        "code": "refresh_last_failed",
        "failed_step": failure["failed_step"],
        "error_code": failure.get("error_code", "refresh_failure_unknown"),
    }


def _failed_sync(receipt):
    return (
        receipt["operation"] == "sync"
        and receipt["status"] == "failed"
        and receipt["active_changed"] is False
    )


def _legacy_sync_in_window(store, name, failure, names, summary_mtime):
    if sync_failure_name(name[3:-5]) in names:
        return False
    mtime = os.stat(name, dir_fd=store.fd, follow_symlinks=False).st_mtime_ns
    recorded = observed_at(mtime // _NS_PER_SECOND)
    start, end = failure.get("started_at"), failure.get("finished_at")
    return (
        mtime <= summary_mtime
        and (start is None or type(start) is str and start <= recorded)
        and (end is None or type(end) is str and recorded <= end)
    )


def _legacy_sync_receipts(store, report, operations):
    # Old summaries have no operation ID. Require a unique receipt from the
    # same revision and run window, without a newer sync failure record.
    failure = _unresolved(report)
    if (
        failure is None
        or failure.get("failed_step") != "sync"
        or "candidate_publish_started" in failure
        or not _before_product_changes(failure)
    ):
        return set()
    names = set(os.listdir(store.fd))
    modified = os.stat(
        SUMMARY, dir_fd=store.fd, follow_symlinks=False
    ).st_mtime_ns
    matches = {
        name
        for name, receipt in operations.items()
        if _failed_sync(receipt)
        and receipt.get("error_type") == "MetadataSourceError"
        and receipt["source_revision"] == failure.get("source_revision")
        and _legacy_sync_in_window(store, name, failure, names, modified)
    }
    return matches if len(matches) == 1 else set()


def safe_sync_receipts(store, report, operations=None):
    """Find failed receipts the refresh summary ties to safe sync failures."""
    if not report:
        return set()
    if operations is None:
        try:
            operations = named_operation_receipts(store)
        except (OSError, ValueError):
            return set()
    if "prepublication_sync_ids" not in report:
        return _legacy_sync_receipts(store, report, operations)
    ids = report["prepublication_sync_ids"]
    if type(ids) is not list:
        return set()
    known = {f"op-{item}.json" for item in ids if type(item) is str}
    return {
        name
        for name in known & operations.keys()
        if _failed_sync(operations[name])
    }
