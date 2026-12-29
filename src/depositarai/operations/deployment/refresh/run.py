"""Run the existing catalog writer against the serving k3s release."""

import argparse
import json
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog.errors import BundleError
from depositarai.operations import refresh_policy
from depositarai.operations.catalog.errors import (
    BulkWriteError,
    CatalogBuildError,
)
from depositarai.operations.deployment import certificate_check
from depositarai.operations.deployment.release import capacity
from depositarai.operations.deployment.release.commands import ReleaseError
from depositarai.operations.documents.pending_extraction import (
    InvalidFileLimitError,
)
from depositarai.operations.metadata_sync import (
    failures,
)
from depositarai.serialization import strict_json

from . import export as refresh_export
from . import reader, recovery, retirement
from . import status as refresh_status
from .cluster import (
    APIStatusError,
    Cluster,
    check_withdrawals,
    inspect_kubeconfig,
)
from .preflight import (
    catalog_index_name,
    load_catalog,
    read_state,
    run_preflight,
)
from .prepare import prepare
from .previous import use_previous
from .promotion import promote
from .record import (
    RefreshStateError,
    name,
    rejected,
    require_clear_journal,
    resume,
    save_record,
    serves_restored,
)
from .recovery import (
    warm_rollback_target,
)
from .timing import (
    ROLLBACK_RESERVE,
    VERIFY_RESERVE,
    RefreshDeferredError,
    RefreshWindow,
    StartWindowMissedError,
    promotion_deadline,
    start_time,
    wait_for_promotion,
    window,
)


def refresh_once(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    save: Callable[[], None],
    schedule: RefreshWindow,
    deadline: float,
    progress: refresh_status.Progress,
):
    try:
        result = prepare(cluster, cfg, state, save, schedule, progress)
        if "pending" not in state:
            # The day records an attempt. Only a completed comparison
            # can advance the source time of the unchanged catalog.
            if result["status"] == "unchanged":
                state["active"]["fetched_at"] = result.pop("fetched_at")
                save()
            return result
        progress.stage = "wait_for_promotion"
        wait_for_promotion(schedule, deadline)
        deadline = promotion_deadline(schedule, deadline)
        progress.stage = "reverify_candidate"
        cluster.deadline = deadline - VERIFY_RESERVE
        candidate = state["pending"]
        cluster.probe(cluster.target(candidate)[1], candidate, retry=False)
        row = cluster.get("deployment", name(candidate["slot"]))
        active = cluster.get("deployment", name(state["active"]["slot"]))
        check_withdrawals(active["spec"], row["spec"])
        service = cluster.service(state["service_uid"])
        deadline = promotion_deadline(schedule, deadline)
    except BaseException as error:
        if "pending" in state:
            failed_stage, progress.stage = progress.stage, "recover"
            cluster.deadline = min(
                deadline + ROLLBACK_RESERVE,
                time.monotonic() + ROLLBACK_RESERVE,
            )
            # No patch was attempted. Verify the serving API without writing
            # its selector, then retain the standby for normal retirement.
            recovery.retain_candidate(
                cluster,
                state,
                save,
                catalog_index_name(cfg["seed"]),
                progress,
                route_unchanged=True,
            )
            progress.stage = failed_stage
        if isinstance(error, RefreshDeferredError):
            return {
                "status": "deferred",
                "reason": str(error),
                "stage": progress.stage,
            }
        raise
    promote(cluster, cfg, state, save, service, deadline, progress)
    return {"status": "refreshed", **result}


def run(
    cfg: Mapping[str, Any],
    *,
    rollback: bool = False,
    restore: bool = False,
    restart: bool = False,
    scheduled: bool = True,
    progress: refresh_status.Progress | None = None,
):
    progress = refresh_status.Progress() if progress is None else progress
    progress.stage = "initialize"

    reader.limits(cfg)
    root = Path(cfg["root"])
    started = time.monotonic()
    now = datetime.now(timezone.utc)
    manual = rollback or restore or restart
    schedule = None if manual else window(now, cfg)
    if not manual and schedule is None:
        return {"status": "skipped", "reason": "outside_start_window"}
    prepare_seconds = (
        (schedule.prepare_end - now).total_seconds()
        if schedule
        else ROLLBACK_RESERVE
    )
    with private_io.locked_directory(root) as fd:

        def save():
            private_io.verify_directory(fd, root)
            save_record(fd, state)

        cluster = Cluster(cfg, started + prepare_seconds)
        if (restore or restart) and "embedding" not in cfg:
            return {"status": "failed", "reason": "refresh_disabled"}
        progress.stage = "verify_active"
        state, first = read_state(cluster, cfg, fd)
        if manual:
            if first:
                return {"status": "failed", "reason": "no_previous_catalog"}
            return _manual(
                cluster,
                cfg,
                state,
                save,
                progress,
                rollback=rollback,
                restore=restore,
            )
        if schedule is None:
            raise ValueError("k3s_refresh_verification_failed")
        deadline = started + (schedule.promote_end - now).total_seconds()
        require_clear_journal(state)
        _admit(cluster, cfg, state, save, progress, schedule)
        if _paused(state, scheduled):
            return {"status": "paused", "reason": "catalog_rejected"}
        if state.get("day") == schedule.prepare_end.date().isoformat():
            return {"status": "skipped", "reason": "already_started"}
        with _attempt(fd, state, schedule, progress, scheduled):
            return _night(
                cluster, cfg, state, save, progress, schedule, deadline
            )


def _attempt(
    fd: int,
    state: dict[str, Any],
    schedule: RefreshWindow,
    progress: refresh_status.Progress,
    scheduled: bool,
):
    if not scheduled:
        state.setdefault("scheduled_day", None)
        return nullcontext()
    state["scheduled_day"] = schedule.prepare_end.date().isoformat()
    state["scheduled_attempt"] = progress.start(fd)
    return refresh_status.running(fd)


def _admit(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    save: Callable[[], None],
    progress: refresh_status.Progress,
    schedule: RefreshWindow,
):
    if window(datetime.now(timezone.utc), cfg) != schedule:
        raise StartWindowMissedError("start_window_missed_after_lock")
    # Cleanup spends the preparation budget, not the admission window.
    if "retiring" in state:
        progress.stage = "retire_previous"
        retirement.retire(cluster, cfg, state, save, progress)


def _night(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    save: Callable[[], None],
    progress: refresh_status.Progress,
    schedule: RefreshWindow,
    deadline: float,
):
    result = refresh_once(
        cluster, cfg, state, save, schedule, deadline, progress
    )
    if result["status"] == "unchanged" and "rejected" in state:
        resume(state)
        save()
    return result


def _paused(state: Mapping[str, Any], scheduled: bool):
    return rejected(state, state["active"]["bundle_id"]) or (
        scheduled and serves_restored(state)
    )


def _manual(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    save: Callable[[], None],
    progress: refresh_status.Progress,
    *,
    rollback: bool,
    restore: bool,
):
    if rollback and "pending" not in state:
        cluster.verify_route(state["active"], state["service_uid"])
        return {"status": "nothing_pending"}
    if rollback:
        progress.stage = "recover"
        warm_rollback_target(cluster, state)
        recovery.recover(
            cluster, state, save, catalog_index_name(cfg["seed"]), progress
        )
        return {"status": "rolled_back"}
    require_clear_journal(state)
    if restore:
        return use_previous(cluster, cfg, state, save, progress)
    active = state["active"]
    if rejected(state, active["bundle_id"]):
        return {"status": "paused", "reason": "catalog_rejected"}
    cluster.verify_route(active, state["service_uid"])
    load_catalog(active)
    if "rejected" in state:
        resume(state)
        save()
    return {"status": "resumed"}


def report_return(result: Mapping[str, Any], config: Path):
    messages = {
        "resumed": "The next refresh can run. Rejected catalogs stay out.",
        "refresh_disabled": "Enable refresh in the settings and run install.",
        "catalog_rejected": "Check the serving catalog. See recovery.md.",
        "restored": "Catalog restored. Check the source before restarting.",
        "already_restored": "Already restored. Check the source first.",
        "previous_release": (
            "The other slot belongs to the previous release. "
            "Roll back the release first."
        ),
        "no_previous_catalog": (
            "No previous catalog. See recovery.md#leave-a-wrong-catalog."
        ),
        "product_operation_busy": "The refresh is busy. Try again later.",
    }
    code = result.get("reason", result["status"])
    fallback = (
        "Check refresh.json. With pending, run k3s-refresh CONFIG --rollback."
    )
    print(
        messages.get(code, result.get("next_step", fallback)), file=sys.stderr
    )
    if result["status"] in {"restored", "already_restored"}:
        refresh_export.replace_outdated(config)


def _failed(error: Exception, stage: str):
    result: dict[str, Any] = {
        "status": "failed",
        "reason": "k3s_refresh_blocked",
        "stage": stage,
        "exception": type(error).__name__,
        **failures.known_failure_diagnostic(error),
    }
    if isinstance(error, StartWindowMissedError):
        result["reason"] = str(error)
    if isinstance(error, BundleError):
        result["error_code"] = "k3s_refresh_catalog_unreadable"
    if isinstance(error, FileNotFoundError):
        missing = {
            "config": "k3s_refresh_settings_missing",
            "initialize": "k3s_refresh_input_missing",
            "certificates": "k3s_refresh_input_missing",
        }
        if stage in missing:
            result["error_code"] = missing[stage]
    if isinstance(error, InvalidFileLimitError):
        result["error_code"] = "k3s_refresh_file_limit_invalid"
        result["file_limit"] = error.field
    code = str(error)
    if isinstance(error, (CatalogBuildError, RefreshStateError)) or (
        # Only our own codes: another text can hold a private value.
        type(error) in {ValueError, TimeoutError, APIStatusError}
        and re.fullmatch("k3s_refresh_[a-z_]+", code)
    ):
        result["error_code"] = code
    if isinstance(error, BulkWriteError):
        result["bulk_failures"] = error.failures
    if isinstance(error, APIStatusError):
        result["http_status"] = error.http_status
    if subcommand := getattr(error, "kubectl_subcommand", None):
        result["kubectl_subcommand"] = subcommand
    return result


def main(argv: Sequence[str] | None = None):
    parser = argparse.ArgumentParser(
        description="Refresh the catalog during the nightly window.",
        epilog=(
            "The settings name the namespace, the CKAN site and the "
            "kubeconfig. Environment variables don't change them."
        ),
    )
    parser.add_argument("config", type=Path, help="refresh-settings.json")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--rollback",
        action="store_true",
        help="go back after an interrupted switch",
    )
    mode.add_argument(
        "--use-previous",
        action="store_true",
        help="go back to the catalog before the last switch",
    )
    mode.add_argument(
        "--resume",
        action="store_true",
        help="let the next refresh run, after you have checked the source",
    )
    mode.add_argument(
        "--preflight",
        action="store_true",
        help="check the certificates, the API and the index, change nothing",
    )
    # Write the scheduled outcome to refresh_status.STATUS_FILE for alarms.
    # Remove after 2027-03-31: older nightly units use --scheduled.
    mode.add_argument(
        "--record-scheduled-result",
        "--scheduled",
        action="store_true",
        help="also write down the result for site and the alarms",
    )
    args = parser.parse_args(argv)
    returning = args.use_previous or args.resume
    progress = refresh_status.Progress()
    exit_code = 0
    config = None
    try:
        given = strict_json(args.config.read_bytes())
        start_time(given)
        config = given
        if args.preflight:
            result = run_preflight(config, progress)
        else:
            result = run(
                config,
                rollback=args.rollback,
                restore=args.use_previous,
                restart=args.resume,
                scheduled=args.record_scheduled_result,
                progress=progress,
            )
    except (
        certificate_check.CertificateRefusalError,
        capacity.SchedulerCapacityError,
    ) as error:
        result = error.report
        exit_code = 1
    except BlockingIOError:
        result = refresh_policy.skipped()
        exit_code = int(args.preflight or returning)
    except Exception as error:  # noqa: BLE001
        # The CLI reports unexpected failures with a fixed result schema.
        result = _failed(error, progress.stage)
        if config is None and isinstance(error, ReleaseError):
            result["error_code"] = "k3s_refresh_start_invalid"
        exit_code = 1
    result = _report(args, config, progress, result)
    print(json.dumps(result), flush=True)
    if returning:
        report_return(result, args.config)
    elif not args.preflight and isinstance(config, dict) and "root" in config:
        refresh_export.write(
            args.config, result, scheduled=args.record_scheduled_result
        )
    return exit_code or int(result["status"] in {"failed", "paused"})


def _report(
    args: argparse.Namespace,
    config: Any,
    progress: refresh_status.Progress,
    result: Mapping[str, Any],
):
    if not args.preflight:
        result = {**result, **progress.details()}
    if (
        (args.preflight or args.record_scheduled_result)
        and isinstance(config, dict)
        and "kubeconfig" in config
    ):
        result = {**result, "kubeconfig": inspect_kubeconfig(config)}
    result = {**result, **refresh_policy.next_step(result)}
    if args.record_scheduled_result:
        result = refresh_status.record(result, attempt=progress.attempt)
    return result
