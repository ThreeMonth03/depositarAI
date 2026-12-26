"""Run the existing catalog writer against the serving k3s release."""

import argparse
import json
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.operations import refresh_policy
from depositarai.operations.catalog.errors import CatalogBuildError
from depositarai.operations.deployment import certificate_check
from depositarai.operations.deployment.release import capacity
from depositarai.operations.documents.pending_extraction import (
    InvalidFileLimitError,
)
from depositarai.operations.metadata_sync import (
    failures,
)
from depositarai.serialization import strict_json

from . import export as refresh_export
from . import reader, recovery
from . import status as refresh_status
from .cluster import (
    APIStatusError,
    Cluster,
    inspect_kubeconfig,
)
from .preflight import (
    catalog_index_name,
    read_state,
    run_preflight,
)
from .prepare import prepare
from .previous import use_previous
from .promotion import promote
from .record import (
    MAX_BYTES,
    STATE,
    RefreshStateError,
    require_clear_journal,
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
        service = cluster.service(state["service_uid"])
        deadline = promotion_deadline(schedule, deadline)
    except BaseException as error:
        if "pending" in state:
            failed_stage, progress.stage = progress.stage, "recover"
            cluster.deadline = min(
                deadline + ROLLBACK_RESERVE,
                time.monotonic() + ROLLBACK_RESERVE,
            )
            # No patch was attempted. Verify the incumbent without writing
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
    scheduled: bool = True,
    progress: refresh_status.Progress | None = None,
):
    progress = refresh_status.Progress() if progress is None else progress
    progress.stage = "initialize"
    reader.limits(cfg)
    root = Path(cfg["root"])
    started = time.monotonic()
    now = datetime.now(timezone.utc)
    manual = rollback or restore
    schedule = None if manual else window(now)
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
            private_io.write_json(
                fd, STATE, state, replace=True, max_bytes=MAX_BYTES
            )

        cluster = Cluster(cfg, started + prepare_seconds)
        state = read_state(cluster, cfg, fd, rollback=manual)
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
        if "rejected" in state and scheduled:
            return {"status": "paused", "reason": "catalog_rejected"}
        if schedule is None:
            raise ValueError("k3s_refresh_verification_failed")
        if state.get("day") == now.date().isoformat():
            return {"status": "skipped", "reason": "already_started"}
        if window(datetime.now(timezone.utc)) != schedule:
            raise StartWindowMissedError("start_window_missed_after_lock")
        deadline = started + (schedule.promote_end - now).total_seconds()
        result = refresh_once(
            cluster, cfg, state, save, schedule, deadline, progress
        )

        if result["status"] == "unchanged" and "rejected" in state:
            del state["rejected"]
            save()
        return result


def report_return(result: Mapping[str, Any], config: Path):
    messages = {
        "restored": "Catalog restored. Check the source before restarting.",
        "already_restored": "Already restored. Check the source first.",
        "no_previous_catalog": (
            "No previous catalog. See recovery.md#leave-a-wrong-catalog."
        ),
        "product_operation_busy": "The refresh is busy. Try again later.",
    }
    code = result.get("reason", result["status"])
    fallback = "Check refresh.json. With pending, run k3s-refresh --rollback."
    print(messages.get(code, fallback), file=sys.stderr)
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
    if isinstance(error, InvalidFileLimitError):
        result["error_code"] = "k3s_refresh_file_limit_invalid"
        result["next_step"] = (
            f"{error}. Correct the limit in the site settings "
            "and run install again."
        )
    if isinstance(error, (CatalogBuildError, RefreshStateError)):
        result["error_code"] = str(error)
    if isinstance(error, APIStatusError):
        result["http_status"] = error.http_status
    if subcommand := getattr(error, "kubectl_subcommand", None):
        result["kubectl_subcommand"] = subcommand
    return result


def main(argv: Sequence[str] | None = None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rollback", action="store_true")
    mode.add_argument("--use-previous", action="store_true")
    mode.add_argument("--preflight", action="store_true")
    # Remove after 2027-03-31: older nightly units use --scheduled.
    mode.add_argument(
        "--record-scheduled-result", "--scheduled", action="store_true"
    )
    args = parser.parse_args(argv)
    progress = refresh_status.Progress()
    exit_code = 0
    config = None
    try:
        config = strict_json(args.config.read_bytes())
        if args.preflight:
            result = run_preflight(config, progress)
        else:
            result = run(
                config,
                rollback=args.rollback,
                restore=args.use_previous,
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
        exit_code = int(args.preflight or args.use_previous)
    except Exception as error:  # noqa: BLE001
        # The CLI reports unexpected failures with a fixed result schema.
        result = _failed(error, progress.stage)
        exit_code = 1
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
        result = refresh_status.record(result)
    print(json.dumps(result), flush=True)
    if args.use_previous:
        report_return(result, args.config)
    else:
        refresh_export.write(args.config, result)
    return exit_code or int(result["status"] in {"failed", "paused"})
