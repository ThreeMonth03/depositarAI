"""Decide and record a scheduled refresh of the routed catalog.

A new bundle is staged in a new catalog slot. A release on that slot
starts beside the routed release, which keeps its own slot, and the
gateway switches to it while both share the inference service.
``lifecycle.refresh_catalog`` runs:

1. ``sync`` against the routed bundle. No search change, or a change past
   the limits, ends the run before the candidate is published, so the
   routed release stays recoverable from its own candidate;
2. the remaining ``stage-catalog`` steps, ``prepare-query`` and
   ``build-images``;
3. when the inference slot stays: ``start-release``, ``prepare-gateway``
   and ``switch-gateway``, whose outage lasts seconds, then
   ``stop-release --end-rollback`` for the replaced release. A changed
   inference slot pauses by default; manual maintenance can opt into
   the outage order ``stop-gateway``,
   ``stop-release``, ``stop-inference``, ``start-inference``,
   ``start-release``, ``prepare-gateway`` and ``activate-gateway``;
4. ``stop-catalog`` on the slot the replaced release used.

Every step uses the existing lifecycle. Only transient failures during
the source download are retried. This module holds the decisions and the
summary without observing Docker.
"""

from __future__ import annotations

import os
import time
from time import monotonic_ns

from search.operations.shared import release_diagnostics as diagnostics
from search.operations.metadata import sync as metadata_sync
from search.operations.state import (
    ActivationOutcomeError,
    named_operation_receipts,
    sync_failure_name,
)
from search.operations.withdrawals import observed_at


SUMMARY = "catalog-refresh.json"
RETIRE_METADATA = "retire-metadata-runs"
DEFAULT_MAX_MISSING = 20
DEFAULT_MAX_CHANGED = 200
MAX_LIMIT = 100_000
# After sync: at most five more staging steps,
# prepare-query, build-images, seven outage steps and stop-catalog.
RECEIPTS_AFTER_SYNC = 15
_NS_PER_SECOND = 1_000_000_000
OUTAGE = (
    "stop-gateway",
    "stop-release",
    "stop-inference",
    "start-inference",
    "start-release",
    "prepare-gateway",
    "activate-gateway",
)
# The step whose gateway outage lasts seconds on the beside path.
SWITCH = "switch-gateway"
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


def valid_limit(value):
    return type(value) is int and 0 <= value <= MAX_LIMIT


def cutover_deadline(seconds):
    """Convert an optional run budget to an absolute monotonic deadline."""
    if seconds is None:
        return None
    return monotonic_ns() + seconds * _NS_PER_SECOND


def transport_deadline(deadline):
    """Share the run's absolute deadline with monotonic-second transports."""
    return None if deadline is None else deadline / _NS_PER_SECOND


def cutover_fits(deadline, *, inference_outage):
    """Reserve a whole cutover, including cleanup, before it starts."""
    if deadline is None:
        return True
    from search.operations.deployment import runtime_docker, teardown
    from search.operations.deployment.gateway import activation, preparation

    # Start release, prepare gateway, switch or activate, and stop the
    # replaced release and catalog. Allow 15 minutes for local validation,
    # source checks and receipt writes outside the runtime budgets.
    seconds = (
        runtime_docker.TOTAL_SECONDS
        + preparation.TOTAL_SECONDS
        + activation.TOTAL_SECONDS
        + 2 * teardown.DOCKER_SECONDS
        + 15 * 60
    )
    if inference_outage:
        # Also stop gateway and inference, then start the new inference.
        seconds += 2 * teardown.DOCKER_SECONDS + runtime_docker.TOTAL_SECONDS
    return monotonic_ns() + seconds * _NS_PER_SECOND <= deadline


def preflight(facts):
    """Return why local state is unsafe for refresh and receipt retirement.

    :param facts: local records only: ``status``, ``active`` and
        ``standby`` as ``status`` reports them, ``revision`` of this
        checkout, ``release_slot`` of the routed release, and
        ``releases`` (slot names, None when unreadable).
    """
    if facts["status"] == "recovery_required":
        return "refresh_recovery_required"
    active = facts["active"]
    if facts["status"] != "active_recorded" or active is None:
        return "refresh_not_routed"
    checks = (
        (facts["standby"] is None, "refresh_rollback_open"),
        (
            facts["revision"] == active["revision"],
            "refresh_revision_not_routed",
        ),
        (
            facts["releases"] == [facts["release_slot"]],
            "refresh_release_unrouted",
        ),
    )
    return next((reason for passed, reason in checks if not passed), None)


def sync_pause(facts):
    """Identify sync blockers that allow receipt retirement."""
    active = facts["active"]
    candidate = facts["candidate"] or {}
    checks = (
        (
            candidate.get("bundle_id") == active["bundle_id"]
            and candidate.get("manifest_sha256") == active["manifest_sha256"],
            "refresh_candidate_pending",
        ),
        (facts["metadata_room"], "refresh_metadata_runs_full"),
        (facts["catalog_room"], "refresh_catalog_slots_full"),
    )
    return next((reason for passed, reason in checks if not passed), None)


def review(diff, max_missing, max_changed, *, explicit_profiles=False):
    """Decide what a sync diff against the routed bundle allows.

    Missing datasets come first: a source outage that hides datasets must
    not withdraw them from search. Sync's own anomaly for a doubled count
    always pauses.

    With automatic carry-forward, profile losses are part of the document
    diff and count toward the same limit as other changes. Explicit profile
    selections still pause for review when they alter existing context.

    :return: ``(status, reason, counts)``; ``status`` is ``changed``,
        ``unchanged`` or ``paused`` and ``reason`` names a pause.
    """
    counts = {key: len(diff[key]) for key in ("added", "missing", "changed")}
    if diff["status"] == "no_search_change":
        return "unchanged", None, counts
    checks = (
        (diff["status"] == "review_required", "refresh_baseline_missing"),
        (counts["missing"] <= max_missing, "refresh_missing_limit"),
        (counts["changed"] <= max_changed, "refresh_changed_limit"),
        (
            "dataset_count_more_than_doubled" not in diff["review_reasons"],
            "refresh_count_anomaly",
        ),
        (
            not explicit_profiles
            or not any(
                "resource_context" in item["fields"]
                for item in diff["changed"]
            ),
            "refresh_profiles_changed",
        ),
    )
    for passed, reason in checks:
        if not passed:
            return "paused", reason, counts
    return "changed", None, counts


def skipped():
    """The result when another product operation holds the lock."""
    return {
        "schema_version": 1,
        "status": "skipped",
        "reason": "product_operation_busy",
    }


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


def _outage_seconds(report, elapsed):
    """The gateway outage a switch measured, else the whole elapsed time.

    ``switch-gateway`` verifies the host for minutes while the old gateway
    still serves; its ``phase_timings`` time only the gateway exchange.
    """
    timings = report.get("phase_timings") if type(report) is dict else None
    outage = timings.get("gateway_outage") if type(timings) is dict else None
    milliseconds = outage.get("ms") if type(outage) is dict else None
    if type(milliseconds) is int and milliseconds >= 0:
        return round(milliseconds / 1000, 3)
    return round(elapsed, 3)


def _entry(name, report, seconds):
    entry = {"step": name, "seconds": round(seconds, 3)}
    status = report.get("status") if type(report) is dict else None
    if type(status) is str:
        entry["status"] = status
    if name == "sync" and type(report) is dict and "retry_count" in report:
        entry["retry_count"] = report["retry_count"]
        entry["retry_reasons"] = report["retry_reasons"]
    return entry


class Run:
    """One refresh's summary, rewritten after every step.

    Preflight reads the previous result before the first summary write.
    After preflight, an interrupted run leaves ``status=running``. The
    caller holds the product lock.

    :param describe: maps a step's error to its fixed CLI code, or None.
    """

    def __init__(self, store, revision, *, clock=None, describe=None):
        self.store = store
        self.clock = clock or time.time
        self.timer = time.monotonic
        self.describe = describe
        # False while the site serves, True once the gateway is gone and
        # None while a gateway step's outcome is unknown. A switch takes
        # the site offline and back within one step.
        self.offline = False
        self.active_changed = False
        self.outage_started = None
        self.summary = {
            "schema_version": 1,
            "status": "running",
            "source_revision": revision,
            "started_at": observed_at(self.clock()),
            "steps": [],
        }
        previous = summary(store)
        self.safe_sync_ids = {
            name[3:-5] for name in safe_sync_receipts(store, previous)
        }
        failure = _unresolved(previous)
        if failure is not None:
            self.summary["last_failure"] = failure

    def note(self, **fields):
        """Add fields to the summary the next write records."""
        self.summary.update(fields)

    def step(self, name, action):
        """Run one existing step once; record its status and seconds."""
        starts, ends = (
            name in (OUTAGE[0], SWITCH),
            name in (OUTAGE[-1], SWITCH),
        )
        if starts or ends:
            self.offline = None
        if starts:
            self.outage_started = self.timer()
            self.summary["outage_started_at"] = observed_at(self.clock())
        started = self.timer()
        report = self.checked(name, action, started=started)
        self.summary["steps"].append(
            _entry(name, report, self.timer() - started)
        )
        if type(report) is dict and report.get("active_changed") is True:
            self.active_changed = True
        if ends:
            self.offline = False
            self.summary["outage_seconds"] = _outage_seconds(
                report, self.timer() - self.outage_started
            )
        elif starts:
            self.offline = True
        self._write()
        return report

    def checked(self, name, action, *, started=None):
        """Record failures from a step or from a check preceding that step."""
        if started is None:
            started = self.timer()
        try:
            return action()
        except Exception as error:
            if isinstance(error, ActivationOutcomeError):
                self.active_changed = error.active_changed
            self.summary["steps"].append(
                _entry(name, {"status": "failed"}, self.timer() - started)
            )
            self.finish("failed", **self._failure(name, error))
            raise

    def finish(self, status, **fields):
        """Record the outcome and return the summary."""
        self.summary.update(fields)
        self.summary.update(
            status=status, finished_at=observed_at(self.clock())
        )
        if status in HEALTHY:
            self.summary.pop("last_failure", None)
        operation_id = self.summary.get("sync_operation_id")
        if (
            operation_id is not None
            and self.summary.get("failed_step") == "sync"
            and _before_product_changes(self.summary)
        ):
            self.safe_sync_ids.add(operation_id)
        self._write()
        return dict(self.summary)

    def _failure(self, name, error):
        fields = {
            "failed_step": name,
            "error_type": type(error).__name__,
            "site_offline": self.offline,
            "active_changed": self.active_changed,
        }
        if type(error) is ActivationOutcomeError:
            fields["active_changed"] = error.active_changed
        elif name in (OUTAGE[0], OUTAGE[-1], SWITCH):
            fields["active_changed"] = None
        if name == "sync":
            fields["candidate_publish_started"] = self.summary.get(
                "candidate_publish_started", False
            )
        if name == "start-release":
            fields.update(diagnostics.fields(vars(error)))
        diagnostic = metadata_sync.known_failure_diagnostic(error)
        if diagnostic:
            return {**fields, **diagnostic}
        code = self.describe(error) if self.describe is not None else None
        if type(code) is str:
            fields["error_code"] = code
            fields["error_description"] = (
                "The refresh step reported a failure."
            )
        elif name == "sync":
            fields.update(metadata_sync.failure_diagnostic(error))
        else:
            fields["error_code"] = "refresh_step_failed"
            fields["error_description"] = (
                "The refresh step could not complete."
            )
        return fields

    def _write(self):
        try:
            names = set(os.listdir(self.store.fd))
            self.safe_sync_ids = {
                item
                for item in self.safe_sync_ids
                if f"op-{item}.json" in names
            }
            self.summary["prepublication_sync_ids"] = sorted(
                self.safe_sync_ids
            )
            self.store.write(SUMMARY, self.summary, replace=True)
        except Exception as error:
            if self.active_changed is not False:
                raise ActivationOutcomeError(
                    active_changed=self.active_changed
                ) from error
            raise
