"""Private candidate lifecycle; metadata/index steps never promote live
service.
"""

from __future__ import annotations

import os
import re
import stat
import time
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

from search.catalog.bundle import CatalogBundle
from search.operations.config import ProductConfig
from search.operations.lifecycle_errors import ProductLifecycleError
from search.operations.metadata import sync as catalog_sync
from search.operations.shared import phase_timer, private_io
from search.operations.shared.source_identity import require_clean_revision
from search.operations.state import (
    CATALOG_RETIREMENT,
    MAX_OPERATIONS,
    OPERATION_BUSY,
    ProductStateError,
    locked_state,
    named_operation_receipts,
    operation,
    operation_receipts,
    staging_state,
    started_receipts,
    sync_failure_name,
    update_model_configs,
)

ROOT = Path(__file__).resolve().parents[2]


UP_PRIVATE_ERROR_CODES = frozenset(
    {
        "product_private_existing_activation",
        "product_private_recovery_required",
        "product_private_receipt_capacity",
        "product_private_gateway_inventory_unverified",
        "product_private_catalog_unverified",
        "product_private_step_unverified",
        "release_session_project_collision",
    }
)


class UpPrivateError(ValueError):
    """Closed diagnostics for the first private activation flow."""


def _inactive_step(report, status):
    if (
        type(report) is not dict
        or report.get("status") != status
        or report.get("active_changed") is not False
    ):
        raise UpPrivateError("product_private_step_unverified")


@contextmanager
def _runtime_state(config, *, inspect_models=True, cutover_step=None):
    """Hold the product lock with the newest runtime epoch in force.

    A completed ``recover-runtime`` attests the processes that restarted
    in recorded containers; every runtime proof then reads them as the
    starts their records sealed.
    """
    from search.operations.deployment import cutover, process_identity
    from search.operations.deployment.restart import epoch

    with locked_state(
        config, inspect_models=inspect_models, cutover_step=cutover_step
    ) as store:
        with cutover.track_step(store, cutover_step, completes=False):
            try:
                successors = epoch.in_force(store)
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                raise ProductLifecycleError(
                    "product_runtime_epoch_invalid"
                ) from None
        with process_identity.successors(successors):
            yield store


def revision(repo_root=ROOT):
    return require_clean_revision(repo_root)


def _require_revision(source_revision, repo_root):
    if revision(repo_root) != source_revision:
        raise ProductLifecycleError("product_invocation_source_changed")


@phase_timer.timed("catalog_compatibility")
def _compatible_candidate(
    candidate, source_revision, code, outcome, *, repo_root, runner
):
    """Accept metadata staged by another revision when no catalog-producing
    input changed.

    The staged bundle and its query candidate depend only on catalog inputs,
    so an application-only revision reuses them. The receipt records the
    reused revision; the returned proof lists every compared input.
    """
    staged = candidate["source_revision"]
    if staged == source_revision:
        return None
    from search.operations.catalog.backend import validate_compatibility

    try:
        proof = validate_compatibility(
            {"revision": staged},
            repo_root=repo_root,
            revision=source_revision,
            runner=runner,
        )
    except ValueError:
        raise ProductLifecycleError(code) from None
    outcome["candidate_source_revision"] = staged
    return proof


def _with_evidence(report, compatibility, timings):
    """Add printed operator evidence; persisted records keep their schema."""
    extra = {}
    if compatibility is not None:
        extra["catalog_compatibility"] = compatibility
    if timings:
        extra["phase_timings"] = timings
    return {**report, **extra} if extra else report


def _outcome(candidate):
    return {key: candidate[key] for key in ("bundle_id", "manifest_sha256")}


def _candidate(store):
    value = store.read("candidate.json")
    keys = {
        "schema_version",
        "bundle_path",
        "bundle_id",
        "manifest_sha256",
        "document_count",
        "source_revision",
        "receipt_path",
    }
    if (
        type(value) is not dict
        or set(value) != keys
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or type(value["source_revision"]) is not str
        or re.fullmatch(r"[0-9a-f]{40}", value["source_revision"]) is None
        or type(value["bundle_id"]) is not str
        or not re.fullmatch(r"[0-9a-f]{64}", value["bundle_id"])
        or type(value["document_count"]) is not int
    ):
        raise ProductLifecycleError("product_candidate_invalid")
    expected_path = (
        store.root / "cache/bundles" / ("sha256-" + value["bundle_id"])
    )
    if value["bundle_path"] != str(expected_path):
        raise ProductLifecycleError("product_candidate_path_invalid")
    bundle = CatalogBundle.load(
        expected_path, expected_manifest_sha256=value["manifest_sha256"]
    )
    if (
        bundle.bundle_id != value["bundle_id"]
        or len(bundle.documents) != value["document_count"]
    ):
        raise ProductLifecycleError("product_candidate_identity_mismatch")
    return value


def sync_metadata(
    config: ProductConfig,
    *,
    snapshot=None,
    profile_files=(),
    profile_set=None,
    profile_baseline_bundle=None,
    force=False,
    baseline=None,
    repo_root=ROOT,
    fetch=None,
):
    """Download two matching public scans or use one bounded offline snapshot.

    A previous *staged* bundle is only a diff baseline, not an active
    deployment. Every invocation returns the real bundle/manifest and source
    commit.
    """
    source_revision = revision(repo_root)
    with locked_state(config, create=True) as store:
        return _sync_locked(
            config,
            store,
            source_revision,
            repo_root=repo_root,
            snapshot=snapshot,
            profile_files=profile_files,
            profile_set=profile_set,
            profile_baseline_bundle=profile_baseline_bundle,
            force=force,
            baseline=baseline,
            fetch=fetch,
        )


def _sync_locked(
    config,
    store,
    source_revision,
    *,
    repo_root,
    snapshot,
    force,
    baseline,
    fetch,
    profile_files=(),
    profile_set=None,
    profile_baseline_bundle=None,
    accept=None,
    carry_profiles=False,
    require_unchanged_profiles=False,
    retry_source=False,
    outer_deadline=None,
    refresh_run=None,
):
    """The public command and one-click staging share one sync
    implementation.

    ``accept(report)`` may decline to publish the result as the candidate;
    the metadata cache and the sync receipt still record the run.
    """
    _require_revision(source_revision, repo_root)
    publishing = False
    report = None

    def record_failure(operation_id, error):
        diagnostic = catalog_sync.failure_diagnostic(error)
        if report is not None:
            diagnostic.update(
                retry_count=report["retry_count"],
                retry_reasons=report["retry_reasons"],
            )
        store.write(
            sync_failure_name(operation_id),
            {
                "schema_version": 1,
                "operation_id": operation_id,
                "candidate_publish_started": publishing,
                **diagnostic,
            },
        )
        if refresh_run is not None:
            refresh_run.note(
                sync_operation_id=operation_id,
                **{
                    key: diagnostic[key]
                    for key in ("retry_count", "retry_reasons")
                    if key in diagnostic
                },
            )

    with operation(
        store, "sync", source_revision, record_failure=record_failure
    ) as outcome:
        cache = config.state_root / "cache"
        os.close(private_io.open_directory(cache, create=True))
        comparison = "provided" if baseline is not None else "none"
        if baseline is None:
            try:
                old = _candidate(store)
            except FileNotFoundError:
                pass
            else:
                baseline = Path(old["bundle_path"]), old["manifest_sha256"]
                comparison = "previous_staged_metadata"
        report = catalog_sync.sync(
            cache,
            baseline=baseline,
            snapshot=snapshot,
            profile_files=profile_files,
            profile_set=profile_set,
            profile_baseline_bundle=profile_baseline_bundle,
            ttl_seconds=config.cache_ttl_seconds,
            force=force,
            fetch=fetch,
            carry_profiles=carry_profiles,
            require_unchanged_profiles=require_unchanged_profiles,
            retry_source=retry_source,
            outer_deadline=outer_deadline,
        )
        _require_revision(source_revision, repo_root)
        if accept is None or accept(report):
            publishing = True
            _publish_candidate(store, source_revision, report)
            outcome.update(_outcome(report))
        return {
            **report,
            "source_revision": source_revision,
            "comparison_baseline": comparison,
            "active_changed": False,
        }


def _publish_candidate(store, source_revision, report):
    value = {
        key: report[key]
        for key in (
            "bundle_path",
            "bundle_id",
            "manifest_sha256",
            "document_count",
            "receipt_path",
        )
    }
    store.write(
        "candidate.json",
        {"schema_version": 1, "source_revision": source_revision, **value},
        replace=True,
    )


def status(
    config: ProductConfig,
    *,
    vm_tls_dir: Path | None = None,
    vm_local_tls_dir: Path | None = None,
):
    """Report local receipt identities and TLS inventory."""
    from search.operations.deployment.tls_expiry import product_expiry
    from search.operations.metadata import retention

    certificates = product_expiry(
        config, vm_tls_dir, vm_local_dir=vm_local_tls_dir
    )
    expiry = {"tls_expiry": certificates} if certificates else {}
    try:
        config.state_root.lstat()
    except FileNotFoundError:
        return {
            "schema_version": 1,
            **expiry,
            "session_project": config.session_project,
            "status": "not_initialized",
            "active_release": None,
            "standby_release": None,
            "candidate": None,
            "metadata_runs": {"count": 0, "limit": catalog_sync.MAX_RUNS},
            "runtime_epoch": None,
            "runtime_verified": False,
        }
    with locked_state(config) as store:
        candidate = (
            _candidate(store)
            if "candidate.json" in os.listdir(store.fd)
            else None
        )
        from search.operations import refresh, withdrawals
        from search.operations.deployment import catalog_stop
        from search.operations.deployment.images import staging

        local, operations, runtime_epoch = _local_state(store)
        return {
            "schema_version": 1,
            **expiry,
            **local,
            "session_project": config.session_project,
            "candidate": candidate,
            "operations": operations,
            "runtime_epoch": runtime_epoch,
            "withdrawals": withdrawals.summary(store),
            "image_sources": staging.retained_sources(store),
            "catalog_slots": catalog_stop.summary(store),
            "metadata_runs": retention.summary(store),
            **(
                {
                    "catalog_retirement_pending": True,
                    "catalog_retirement": "needs_attention",
                }
                if CATALOG_RETIREMENT in os.listdir(store.fd)
                else {}
            ),
            "catalog_refresh": refresh.summary(store),
            "runtime_verified": False,
        }


def _local_state(store):
    """Classify local records as ``status`` does.

    :return: ``(classification, operations, runtime_epoch)``.
    """
    from search.operations import refresh
    from search.operations.deployment.restart import epoch
    from search.operations.local_status import classify_local_state

    operations = named_operation_receipts(store)
    report = refresh.summary(store)
    early_failures = refresh.safe_sync_receipts(store, report, operations)
    runtime_epoch, reasons, superseded = epoch.status(store)
    # A completed recovery supersedes its own earlier failed attempts.
    current = [
        value
        for name, value in operations.items()
        if name not in early_failures
        and (
            name not in superseded
            or value["operation"] != "recover-runtime"
            or value["status"] != "failed"
        )
    ]
    local = classify_local_state(
        store, current, reasons, early_sync_failure=bool(early_failures)
    )
    return local, list(operations.values()), runtime_epoch


def prepare_secrets(config: ProductConfig, *, repo_root=ROOT, runner=None):
    """Create/reverify the private product API key; no ports or service
    starts.
    """
    source_revision = revision(repo_root)
    with locked_state(config, create=True) as store:
        return _prepare_secrets_locked(
            config,
            store,
            source_revision,
            repo_root=repo_root,
            runner=runner,
        )


def _prepare_secrets_locked(
    config,
    store,
    source_revision,
    *,
    repo_root,
    runner=None,
):
    from search.operations.deployment.credentials import prepare_api_key

    _require_revision(source_revision, repo_root)
    with operation(store, "prepare-secrets", source_revision):
        report = prepare_api_key(
            config, store, source_revision, repo_root=repo_root, runner=runner
        )
        _require_revision(source_revision, repo_root)
        _inactive_step(report, "secrets-ready")
        return report


@contextmanager
def _track_source_step(store, name, source_revision, repo_root):
    from search.operations.deployment import cutover

    with cutover.track_step(store, name, revision=source_revision):
        _require_revision(source_revision, repo_root)
        yield


def start_inference(
    config: ProductConfig,
    *,
    repo_root=ROOT,
    source_runner=None,
    docker_runner=None,
    gpu_runner=None,
):
    """Start/reverify unpublished GPU services; runtime is not model warmup."""
    source_revision = revision(repo_root)
    with _runtime_state(config, cutover_step="start-inference") as store:
        return _start_inference_locked(
            config,
            store,
            source_revision,
            repo_root=repo_root,
            source_runner=source_runner,
            docker_runner=docker_runner,
            gpu_runner=gpu_runner,
        )


def _start_inference_locked(
    config,
    store,
    source_revision,
    *,
    repo_root,
    source_runner=None,
    docker_runner=None,
    gpu_runner=None,
):
    from search.operations.deployment.inference import start_private_inference

    with (
        _track_source_step(
            store, "start-inference", source_revision, repo_root
        ),
        operation(store, "start-inference", source_revision),
        phase_timer.recording() as timings,
    ):
        report = start_private_inference(
            config,
            store,
            source_revision,
            repo_root=repo_root,
            source_runner=source_runner,
            docker_runner=docker_runner,
            gpu_runner=gpu_runner,
        )
        _require_revision(source_revision, repo_root)
        _inactive_step(report, "runtime_running")
        return _with_evidence(report, None, timings)


def start_release(
    config: ProductConfig,
    *,
    repo_root=ROOT,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
    gpu_runner=None,
    keep_failed_release=False,
):
    """Start or reverify a private CPU release and retire failed new slots."""
    source_revision = revision(repo_root)
    with (
        _retire_failed_release(
            config,
            repo_root,
            docker_runner,
            enabled=lambda: not keep_failed_release,
        ),
        _runtime_state(config, cutover_step="start-release") as store,
    ):
        return _start_release_locked(
            config,
            store,
            source_revision,
            repo_root=repo_root,
            source_runner=source_runner,
            docker_runner=docker_runner,
            catalog_runner=catalog_runner,
            gpu_runner=gpu_runner,
        )


@contextmanager
def _retire_failed_release(config, repo_root, docker_runner, *, enabled):
    """Release the product lock before retiring the failed candidate."""
    from search.operations.deployment.release.controller import ReleaseError

    try:
        yield
    except ReleaseError as error:
        slot = getattr(error, "failed_release_slot", None)
        if slot is not None and enabled():
            try:
                stop_release(
                    config,
                    slot=slot,
                    expected_api_container=error.failed_api,
                    repo_root=repo_root,
                    docker_runner=docker_runner,
                )
            except (Exception, KeyboardInterrupt) as cleanup_error:  # noqa: BLE001
                # Record cleanup errors without replacing the release failure.
                error.cleanup_error = cleanup_error
        raise


def _start_release_locked(
    config,
    store,
    source_revision,
    *,
    repo_root,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
    gpu_runner=None,
):
    from search.operations.deployment.release.controller import (
        start_private_release,
    )

    with (
        _track_source_step(store, "start-release", source_revision, repo_root),
        operation(store, "start-release", source_revision) as outcome,
        phase_timer.recording() as timings,
    ):
        candidate = _candidate(store)
        compatibility = _compatible_candidate(
            candidate,
            source_revision,
            "product_release_candidate_source_changed",
            outcome,
            repo_root=repo_root,
            runner=catalog_runner,
        )
        plan = _index_plan(
            store,
            candidate,
            source_revision,
            repo_root=repo_root,
            runner=catalog_runner,
        )
        report = start_private_release(
            config,
            store,
            source_revision,
            plan,
            repo_root=repo_root,
            source_runner=source_runner,
            docker_runner=docker_runner,
            catalog_runner=catalog_runner,
            gpu_runner=gpu_runner,
        )
        _require_revision(source_revision, repo_root)
        outcome.update(_outcome(candidate))
        _inactive_step(report, "private_release_running")
        return _with_evidence(report, compatibility, timings)


def prepare_gateway(
    config: ProductConfig,
    *,
    repo_root=ROOT,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
    gpu_runner=None,
):
    """Reverify completed CPU3 and stage a gateway candidate; no live
    routing.
    """
    source_revision = revision(repo_root)
    with _runtime_state(config, cutover_step="prepare-gateway") as store:
        return _prepare_gateway_locked(
            config,
            store,
            source_revision,
            repo_root=repo_root,
            source_runner=source_runner,
            docker_runner=docker_runner,
            catalog_runner=catalog_runner,
            gpu_runner=gpu_runner,
        )


def _prepare_gateway_locked(
    config,
    store,
    source_revision,
    *,
    repo_root,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
    gpu_runner=None,
):
    from search.operations.deployment.gateway.preparation import (
        prepare_gateway as prepare,
    )

    if config.native_public_entry is not None:
        from search.operations.deployment.public_entry import updates as entry

        entry.verify_route_profile(config.native_public_entry, repo_root)

    with (
        _track_source_step(
            store, "prepare-gateway", source_revision, repo_root
        ),
        operation(store, "prepare-gateway", source_revision) as outcome,
        phase_timer.recording() as timings,
    ):
        candidate = _candidate(store)
        compatibility = _compatible_candidate(
            candidate,
            source_revision,
            "product_gateway_candidate_source_changed",
            outcome,
            repo_root=repo_root,
            runner=catalog_runner,
        )
        plan = _index_plan(
            store,
            candidate,
            source_revision,
            repo_root=repo_root,
            runner=catalog_runner,
        )
        report = prepare(
            config,
            store,
            source_revision,
            plan,
            repo_root=repo_root,
            source_runner=source_runner,
            docker_runner=docker_runner,
            catalog_runner=catalog_runner,
            gpu_runner=gpu_runner,
        )
        _require_revision(source_revision, repo_root)
        outcome.update(_outcome(candidate))
        _inactive_step(report, "gateway_prepared")
        return _with_evidence(report, compatibility, timings)


def activate_gateway(
    config: ProductConfig,
    *,
    repo_root=ROOT,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
    gpu_runner=None,
    http_probe=None,
):
    """First activation only; partial attempts require explicit recovery."""
    source_revision = revision(repo_root)
    with _runtime_state(config, cutover_step="activate-gateway") as store:
        return _activate_gateway_locked(
            config,
            store,
            source_revision,
            repo_root=repo_root,
            source_runner=source_runner,
            docker_runner=docker_runner,
            catalog_runner=catalog_runner,
            gpu_runner=gpu_runner,
            http_probe=http_probe,
        )


def _activate_gateway_locked(
    config,
    store,
    source_revision,
    *,
    repo_root,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
    gpu_runner=None,
    http_probe=None,
):
    from search.operations.deployment.gateway.activation import (
        activate_gateway as activate,
    )

    with (
        _track_source_step(
            store, "activate-gateway", source_revision, repo_root
        ),
        operation(store, "activate-gateway", source_revision) as outcome,
        phase_timer.recording() as timings,
    ):
        candidate = _candidate(store)
        compatibility = _compatible_candidate(
            candidate,
            source_revision,
            "product_gateway_candidate_source_changed",
            outcome,
            repo_root=repo_root,
            runner=catalog_runner,
        )
        plan = _index_plan(
            store,
            candidate,
            source_revision,
            repo_root=repo_root,
            runner=catalog_runner,
        )
        metadata = _outcome(candidate)
        report = activate(
            config,
            store,
            source_revision,
            plan,
            repo_root=repo_root,
            source_runner=source_runner,
            docker_runner=docker_runner,
            catalog_runner=catalog_runner,
            gpu_runner=gpu_runner,
            http_probe=http_probe,
        )
        if (
            report.get("active_changed") is not True
            or report.get("activation_performed") is not True
            or report.get("confers_runtime_authority") is not True
            or report.get("status") != "gateway_active"
        ):
            raise ProductLifecycleError(
                "product_gateway_activation_result_invalid"
            )
        outcome.update(metadata)
        outcome["active_changed"] = True
        return _with_evidence(report, compatibility, timings)


def switch_gateway(
    config: ProductConfig,
    *,
    recover=None,
    repo_root=ROOT,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
    gpu_runner=None,
    http_probe=None,
):
    """Route the sealed standby binding while the old release keeps running.

    ``recover`` is ``"resume"`` or ``"abort"`` for an interrupted switch.
    The journal identifies the release to route.
    """
    from search.operations.deployment.gateway.switch import SwitchCheck, check
    from search.operations.deployment.release.controller import ReleaseError

    with check(SwitchCheck.SOURCE):
        source_revision = revision(repo_root)
    with (
        check(SwitchCheck.STATE, preserve=(ReleaseError,)),
        _runtime_state(config) as store,
    ):
        with check(SwitchCheck.SOURCE):
            _require_revision(source_revision, repo_root)
        return _switch_gateway_locked(
            config,
            store,
            source_revision,
            recover=recover,
            repo_root=repo_root,
            source_runner=source_runner,
            docker_runner=docker_runner,
            catalog_runner=catalog_runner,
            gpu_runner=gpu_runner,
            http_probe=http_probe,
        )


def _switch_gateway_locked(
    config,
    store,
    source_revision,
    *,
    recover=None,
    repo_root,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
    gpu_runner=None,
    http_probe=None,
):
    from functools import partial

    from search.operations.deployment.gateway import recovery
    from search.operations.deployment.gateway import switch as step
    from search.operations.deployment.release.controller import ReleaseError

    with ExitStack() as guard:
        switch = step.switch_gateway
        if recover is None:
            step.require_compatible_boundary(
                config, store, docker_runner, guard
            )
        else:
            # Close the receipt a killed switch or recovery left started.
            interrupted = recovery.close_interrupted(
                store, recover, source_revision
            )
            switch = partial(
                recovery.recover_switch,
                action=recover,
                interrupted=interrupted,
            )
        guard.enter_context(
            step.check(step.SwitchCheck.RECEIPT, preserve=(ReleaseError,))
        )
        outcome = guard.enter_context(
            operation(store, "switch-gateway", source_revision)
        )
        timings = guard.enter_context(phase_timer.recording())
        target = (
            _standby_target(store)
            if recover is None
            else _journal_target(store, recover)
        )
        with step.check(step.SwitchCheck.CATALOG):
            plan, metadata, compatibility = _routed_catalog(
                store,
                target,
                source_revision,
                outcome,
                repo_root=repo_root,
                runner=catalog_runner,
                switch_target=True,
            )
        report = switch(
            config,
            store,
            source_revision,
            plan,
            repo_root=repo_root,
            source_runner=source_runner,
            docker_runner=docker_runner,
            catalog_runner=catalog_runner,
            gpu_runner=gpu_runner,
            http_probe=http_probe,
        )
        with step.check(step.SwitchCheck.FINISH):
            if (
                report.get("active_changed") is not True
                or report.get("activation_performed") is not True
                or report.get("confers_runtime_authority") is not True
                or report.get("status") != "gateway_active"
            ):
                raise ProductLifecycleError(
                    "product_gateway_activation_result_invalid"
                )
        outcome.update(metadata)
        outcome["active_changed"] = True
        return _with_evidence(report, compatibility, timings)


def recover_runtime(
    config: ProductConfig,
    *,
    repo_root=ROOT,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
    gpu_runner=None,
    http_probe=None,
    sleep=None,
):
    """Re-verify the recorded runtime after a container or host restart.

    Use the routed release's checkout for a full recovery. During a
    maintenance outage with no routed release, recover the session store.
    Only stopped recorded containers start.
    """
    from search.operations.deployment.release import peer
    from search.operations.deployment.restart import controller as restart

    source_revision = revision(repo_root)
    with locked_state(config) as store:
        _require_revision(source_revision, repo_root)
        interrupted = restart.close_interrupted(store, source_revision)
        if "active.json" not in os.listdir(store.fd):
            with (
                restart.unrouted_sessions(
                    store, docker_runner, sleep, project=config.session_project
                ) as recover,
                operation(store, "recover-runtime", source_revision),
            ):
                started = recover()
                _require_revision(source_revision, repo_root)
                return {
                    "schema_version": 1,
                    "status": "session_store_recovered",
                    "started": started,
                    "active_changed": False,
                }
        evidence = {}
        plan, outcome, compatibility = _routed_catalog(
            store,
            _target(lambda: peer.read_pointer(store)),
            source_revision,
            evidence,
            repo_root=repo_root,
            runner=catalog_runner,
        )
        outcome.update(evidence)
        with (
            restart.session(
                config,
                store,
                source_revision,
                plan,
                interrupted=interrupted,
                repo_root=repo_root,
                source_runner=source_runner,
                docker_runner=docker_runner,
                catalog_runner=catalog_runner,
            ) as recovery,
            operation(
                store,
                "recover-runtime",
                source_revision,
                recovery_catalog=plan.get("project"),
            ) as receipt,
            phase_timer.recording() as timings,
        ):
            report = recovery.recover(
                docker_runner, gpu_runner, http_probe, sleep
            )
            _require_revision(source_revision, repo_root)
            receipt.update(outcome)
            return _with_evidence(report, compatibility, timings)


def prepare_index(
    config: ProductConfig,
    *,
    repo_root=ROOT,
    runner=None,
    catalog_revision=None,
):
    """Prepare an isolated catalog from the last verified metadata
    candidate.
    """
    source_revision = revision(repo_root)
    with locked_state(config) as store:
        return _prepare_locked(
            config,
            store,
            source_revision,
            repo_root=repo_root,
            runner=runner,
            catalog_revision=catalog_revision,
        )


def _prepare_locked(
    config, store, source_revision, *, repo_root, runner, catalog_revision=None
):
    from search.operations.catalog.backend import prepare

    _require_revision(source_revision, repo_root)
    with operation(store, "prepare-index", source_revision) as outcome:
        candidate = _candidate(store)
        result = prepare(
            config,
            repo_root=repo_root,
            bundle_path=Path(candidate["bundle_path"]),
            manifest_sha256=candidate["manifest_sha256"],
            revision=source_revision,
            runner=runner,
            **(
                {}
                if catalog_revision is None
                else {"catalog_revision": catalog_revision}
            ),
        )
        _require_revision(source_revision, repo_root)
        store.write("index-candidate.json", result, replace=True)
        outcome.update(_outcome(candidate))
        return result


def _routed_catalog(
    store,
    target,
    source_revision,
    evidence,
    *,
    repo_root,
    runner,
    switch_target=False,
):
    """The catalog plan for routing ``target`` and its receipt metadata.

    A release on the staged candidate's slot keeps the candidate, as for an
    application-only update. A release on another slot, such as the
    previous release of a metadata refresh in its rollback window, uses
    that slot's sealed plan; the command verifies the slot again from this
    checkout. Without a readable target or a staged index plan the
    candidate applies, and the command's own checks report the records.

    :param target: the ``release_project`` and ``revision`` to route.
    :return: ``(plan, metadata, compatibility)``.
    """
    from search.operations.catalog import backend
    from search.operations.deployment.release import peer

    lease = _target(lambda: peer.release_lease(store, target))
    names = set(os.listdir(store.fd))
    staged = (
        store.read("index-candidate.json").get("project")
        if "index-candidate.json" in names
        else None
    )
    frozen_target = (
        switch_target
        and target is not None
        and (target["revision"] != source_revision)
    )
    if lease is None or (
        not frozen_target and staged in (None, lease.get("catalog_project"))
    ):
        candidate = _candidate(store)
        compatibility = _compatible_candidate(
            candidate,
            source_revision,
            "product_gateway_candidate_source_changed",
            evidence,
            repo_root=repo_root,
            runner=runner,
        )
        plan = _index_plan(
            store,
            candidate,
            source_revision,
            repo_root=repo_root,
            runner=runner,
        )
        return plan, _outcome(candidate), compatibility
    try:
        plan = peer.sealed_plan(store.fd, lease)
        compatibility = (
            None
            if backend.legacy_plan(plan)
            else _compatible_candidate(
                {"source_revision": plan["revision"]},
                source_revision,
                "product_release_catalog_invalid",
                {},
                repo_root=repo_root,
                runner=runner,
            )
        )
    except (OSError, ValueError, TypeError, KeyError):
        raise ProductLifecycleError(
            "product_release_catalog_invalid"
        ) from None
    return plan, _outcome(lease), compatibility


def _target(read):
    """``read()``'s record, or None when it cannot be read here."""
    try:
        return read()
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _standby_target(store):
    from search.operations.deployment.gateway import bindings

    return _target(lambda: bindings.standby_release(store))


def _journal_target(store, action):
    from search.operations.deployment.gateway import recovery

    return _target(lambda: recovery.target_release(store, action))


@phase_timer.timed("catalog_plan")
def _index_plan(
    store, candidate, source_revision, *, repo_root=ROOT, runner=None
):
    """Bind staged metadata to its original catalog and compatible app source.

    The execution layer revalidates the complete sealed plan, source bytes and
    actual Docker identity; this guard prevents silently selecting an old slot.
    It never calls prepare to create a replacement during start or import.
    """
    plan = store.read("index-candidate.json")
    if (
        type(plan) is not dict
        or type(plan.get("schema_version")) is not int
        or plan["schema_version"] != 1
        or type(plan.get("revision")) is not str
        or re.fullmatch(r"[0-9a-f]{40}", plan["revision"]) is None
        or type(plan.get("document_count")) is not int
        or any(
            plan.get(key) != candidate[key]
            for key in ("bundle_path", "manifest_sha256", "document_count")
        )
    ):
        raise ProductLifecycleError(
            "product_index_candidate_changed_prepare_required"
        )
    if plan["revision"] != source_revision:
        from search.operations.catalog.backend import validate_compatibility

        try:
            validate_compatibility(
                plan,
                repo_root=repo_root,
                revision=source_revision,
                runner=runner,
            )
        except ValueError:
            raise ProductLifecycleError(
                "product_index_candidate_changed_prepare_required"
            ) from None
    return plan


def _index_operation(config, name, *, repo_root, runner, prebuilt_images=None):
    source_revision = revision(repo_root)
    with locked_state(config) as store:
        return _index_locked(
            config,
            store,
            source_revision,
            name,
            repo_root=repo_root,
            runner=runner,
            prebuilt_images=prebuilt_images,
        )


def _index_locked(
    config,
    store,
    source_revision,
    name,
    *,
    repo_root,
    runner,
    prebuilt_images=None,
):
    from search.operations.catalog import runtime as catalog_runtime

    _require_revision(source_revision, repo_root)
    with operation(store, name, source_revision) as outcome:
        candidate = _candidate(store)
        plan = _index_plan(
            store,
            candidate,
            source_revision,
            repo_root=repo_root,
            runner=runner,
        )
        if name == "start-index":
            options = (
                {}
                if prebuilt_images is None
                else {"prebuilt_images": prebuilt_images}
            )
            result = catalog_runtime.start(
                config, plan, repo_root=repo_root, runner=runner, **options
            )
        elif name == "build-catalog-images":
            result = catalog_runtime.stage_images(
                config, plan, repo_root=repo_root, runner=runner
            )
        _require_revision(source_revision, repo_root)
        outcome.update(_outcome(candidate))
        return result


def start_index(
    config: ProductConfig, *, repo_root=ROOT, runner=None, prebuilt_images=None
):
    """Start only the prepared private CPU catalog; no active release
    change.
    """
    return _index_operation(
        config,
        "start-index",
        repo_root=repo_root,
        runner=runner,
        prebuilt_images=prebuilt_images,
    )


def build_catalog_images(
    config: ProductConfig, *, repo_root=ROOT, runner=None
):
    """Build/reverify catalog and admin images without starting catalog
    services.
    """
    return _index_operation(
        config, "build-catalog-images", repo_root=repo_root, runner=runner
    )


def package_product(
    config: ProductConfig,
    *,
    destination,
    scanner,
    include_models=True,
    repo_root=ROOT,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
):
    """Scan/roundtrip source and package completed same-source product
    assets.
    """
    from search.operations.deployment.payload import collect

    source_revision = revision(repo_root)
    with locked_state(config) as store:
        _require_revision(source_revision, repo_root)
        with operation(store, "package-product", source_revision) as outcome:
            candidate = _candidate(store)
            plan = _index_plan(
                store,
                candidate,
                source_revision,
                repo_root=repo_root,
                runner=catalog_runner,
            )
            result = collect.package_product(
                config,
                store,
                source_revision,
                plan,
                repo_root=repo_root,
                destination=destination,
                scanner=scanner,
                include_models=include_models,
                source_runner=source_runner,
                docker_runner=docker_runner,
                catalog_runner=catalog_runner,
            )
            _require_revision(source_revision, repo_root)
            outcome.update(_outcome(candidate))
            return result


def build_images(
    config: ProductConfig,
    *,
    repo_root=ROOT,
    current_config=None,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
):
    """Build/reverify committed private product images; never start
    services.
    """
    source_revision = revision(repo_root)
    with staging_state(config, current_config, create=True) as store:
        return _build_images_locked(
            config,
            store,
            source_revision,
            repo_root=repo_root,
            source_runner=source_runner,
            docker_runner=docker_runner,
            catalog_runner=catalog_runner,
        )


def _build_images_locked(
    config,
    store,
    source_revision,
    *,
    repo_root,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
):
    from search.operations.deployment.images.staging import (
        stage_product_images,
    )

    with (
        _track_source_step(store, "build-images", source_revision, repo_root),
        operation(store, "build-images", source_revision) as outcome,
    ):
        # An upgrade builds images before it stops the live site. Refuse here
        # what start-release would refuse only after the outage began.
        try:
            candidate = _candidate(store)
        except FileNotFoundError:
            candidate = None
        compatibility = None
        if candidate is not None:
            compatibility = _compatible_candidate(
                candidate,
                source_revision,
                "product_release_candidate_source_changed",
                outcome,
                repo_root=repo_root,
                runner=catalog_runner,
            )
        result = stage_product_images(
            config,
            store,
            source_revision,
            repo_root=repo_root,
            source_runner=source_runner,
            docker_runner=docker_runner,
        )
        _require_revision(source_revision, repo_root)
        _inactive_step(result, "images_staged")
        slot = _inference_slot(config, store, source_revision, result)
        return _with_evidence(
            {**result, "inference_slot": slot}, compatibility, None
        )


def _recorded_inference_slot(store):
    """Read the slot of the last completed ``start-inference``, if any."""
    from search.operations.deployment import inference

    try:
        complete = store.read("inference-candidate.json")
    except FileNotFoundError:
        return None
    project = complete.get("project") if type(complete) is dict else None
    if type(project) is not str or not project.startswith(
        inference.PROJECT_PREFIX
    ):
        raise ProductLifecycleError("product_inference_candidate_invalid")
    slot = project.removeprefix(inference.PROJECT_PREFIX)
    if inference.SLOT.fullmatch(slot) is None:
        raise ProductLifecycleError("product_inference_candidate_invalid")
    return slot


def _inference_slot(config, store, source_revision, staged):
    """Compare the inference slot of this revision with the recorded one.

    ``build-images`` prints this before an outage: ``start-inference``
    refuses a new slot while ``to_stop`` holds the GPUs, so the outage order
    runs ``stop-inference`` on it first. Only records are read.
    """
    from search.operations.deployment import inference

    planned = inference.planned_slot(
        config,
        source_revision,
        staged["images"]["reranker"]["source_sha256"],
    )
    recorded = _recorded_inference_slot(store)
    changed = planned != recorded
    return {
        "planned": planned,
        "recorded": recorded,
        "new_slot_required": changed,
        "to_stop": recorded if changed else None,
    }


def prepare_query(
    config: ProductConfig, *, repo_root=ROOT, runner=None, current_config=None
):
    """Provision verified query-only access to a complete isolated catalog."""
    source_revision = revision(repo_root)
    with staging_state(config, current_config) as store:
        return _prepare_query_locked(
            config,
            store,
            source_revision,
            repo_root=repo_root,
            runner=runner,
        )


def _prepare_query_locked(
    config,
    store,
    source_revision,
    *,
    repo_root,
    runner=None,
):
    from search.operations.catalog import query

    _require_revision(source_revision, repo_root)
    with operation(store, "prepare-query", source_revision) as outcome:
        candidate = _candidate(store)
        plan = _index_plan(
            store,
            candidate,
            source_revision,
            repo_root=repo_root,
            runner=runner,
        )
        result = query.provision(
            config, plan, repo_root=repo_root, runner=runner
        )
        _require_revision(source_revision, repo_root)
        if (
            type(result) is not dict
            or result.get("status") != "query-ready"
            or result.get("active_changed") is not False
        ):
            raise ProductLifecycleError(
                "product_query_preparation_not_verified"
            )
        sealed = {
            key: value
            for key, value in result.items()
            if key != "phase_timings"
        }
        store.write("query-candidate.json", sealed, replace=True)
        outcome.update(_outcome(candidate))
        return result


def vector_inputs(config: ProductConfig, *, repo_root=ROOT, runner=None):
    """Read the selected catalog's static vector inputs under both locks."""
    from search.operations.catalog import vectors

    source_revision = revision(repo_root)
    with locked_state(config) as store:
        _require_revision(source_revision, repo_root)
        candidate = _candidate(store)
        plan = _index_plan(
            store,
            candidate,
            source_revision,
            repo_root=repo_root,
            runner=runner,
        )
        report = vectors.inputs(
            config, plan, repo_root=repo_root, runner=runner
        )
        _require_revision(source_revision, repo_root)
        return report


def build_vectors(
    config: ProductConfig,
    *,
    repo_root=ROOT,
    current_config=None,
    runner=None,
    max_passes=16,
    wall_seconds=7200,
    expected_inputs_sha256=None,
):
    """Build/resume only proven clean isolated vectors; never activate a
    site.
    """
    from search.operations.catalog.vectors import validate_inputs_sha256

    validate_inputs_sha256(expected_inputs_sha256)
    source_revision = revision(repo_root)
    with staging_state(config, current_config) as store:
        return _vectors_locked(
            config,
            store,
            source_revision,
            repo_root=repo_root,
            runner=runner,
            max_passes=max_passes,
            wall_seconds=wall_seconds,
            expected_inputs_sha256=expected_inputs_sha256,
        )


def _vectors_locked(
    config,
    store,
    source_revision,
    *,
    repo_root,
    runner,
    max_passes,
    wall_seconds,
    expected_inputs_sha256=None,
):
    from search.operations.catalog import vectors

    _require_revision(source_revision, repo_root)
    with operation(store, "build-vectors", source_revision) as outcome:
        candidate = _candidate(store)
        plan = _index_plan(
            store,
            candidate,
            source_revision,
            repo_root=repo_root,
            runner=runner,
        )
        result = vectors.build(
            config,
            plan,
            repo_root=repo_root,
            runner=runner,
            max_passes=max_passes,
            wall_seconds=wall_seconds,
            expected_inputs_sha256=expected_inputs_sha256,
        )
        _require_revision(source_revision, repo_root)
        _validate_vector_outcome(result, candidate, plan["revision"])
        outcome.update(_outcome(candidate))
        return result


def _validate_vector_outcome(result, candidate, source_revision):
    """Refuse a malformed host result before publishing a successful step."""
    if (
        type(result) is not dict
        or result.get("status") not in {"vectors-complete", "checkpoint"}
        or type(result.get("schema_version")) is not int
        or result["schema_version"] != 1
        or result.get("revision") != source_revision
        or result.get("active_changed") is not False
        or result.get("runtime_verified") is not True
        or type(result.get("host_cleanup_verified")) is not bool
        or type(result.get("document_count")) is not int
        or result["document_count"] != candidate["document_count"]
        or any(
            result.get(key) != value
            for key, value in _outcome(candidate).items()
        )
    ):
        raise ProductLifecycleError("product_stage_vector_outcome_invalid")
    if result["status"] == "vectors-complete" and (
        result["host_cleanup_verified"] is not True
        or type(result.get("done_count")) is not int
        or result["done_count"] != candidate["document_count"]
        or type(result.get("pending_count")) is not int
        or result["pending_count"] != 0
    ):
        raise ProductLifecycleError("product_stage_vector_outcome_unverified")


def _validate_stage_budget(max_passes, wall_seconds):
    from search.operations.catalog.vectors import MAX_PASSES, MIN_BUILD_SECONDS

    if (
        type(max_passes) is not int
        or not 1 <= max_passes <= MAX_PASSES
        or type(wall_seconds) is not int
        or not MIN_BUILD_SECONDS <= wall_seconds <= 36000
    ):
        raise ProductLifecycleError("catalog_vector_budget_invalid")


def stage_catalog(
    config: ProductConfig,
    *,
    snapshot=None,
    profile_files=(),
    profile_set=None,
    profile_baseline_bundle=None,
    carry_active_profiles=False,
    force=False,
    repo_root=ROOT,
    current_config=None,
    fetch=None,
    runner=None,
    max_passes=16,
    wall_seconds=7200,
    catalog_revision=None,
    existing_service=None,
):
    """One locked staging invocation, not install/update, reconcile or
    activation.

    Every step retains its existing granular operation receipt. No outer
    started receipt is nested around them. Failed/uncertain catalog operations
    are not retried or reconciled automatically. Fresh staging seals catalog
    images before startup; completed image stages are freshly reverified. An
    older granular runtime without image-stage records only skips prestaging:
    start still proves its actual runtime, without fabricating image receipts.
    Matching inventory receipts skip another import; vectors still revalidate
    private runtime, helper/admin evidence, full inventory and the journal.
    """
    if existing_service is not None:
        from search.operations.catalog.existing_service import stage

        return stage(
            config,
            repo_root=repo_root,
            existing_service=existing_service,
            wall_seconds=wall_seconds,
        )
    _validate_stage_budget(max_passes, wall_seconds)
    source_revision = revision(repo_root)
    with staging_state(config, current_config, create=True) as store:
        return _stage_catalog_locked(
            config,
            store,
            source_revision,
            repo_root=repo_root,
            snapshot=snapshot,
            profile_files=profile_files,
            profile_set=profile_set,
            profile_baseline_bundle=profile_baseline_bundle,
            carry_active_profiles=carry_active_profiles,
            force=force,
            fetch=fetch,
            runner=runner,
            max_passes=max_passes,
            wall_seconds=wall_seconds,
            catalog_revision=catalog_revision,
        )


def _active_profile_origin(store):
    from search.operations.deployment.gateway import bindings
    from search.operations.local_status import recorded_activation

    try:
        if bindings.JOURNAL not in os.listdir(store.fd):
            return recorded_activation(store)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RecursionError,
        OverflowError,
    ):
        pass
    raise ProductLifecycleError("product_active_profile_origin_unverified")


def _stage_catalog_locked(
    config,
    store,
    source_revision,
    *,
    repo_root,
    snapshot=None,
    profile_files=(),
    profile_set=None,
    profile_baseline_bundle=None,
    carry_active_profiles=False,
    force=False,
    fetch=None,
    runner=None,
    max_passes=16,
    wall_seconds=7200,
    catalog_revision=None,
):
    origin = _active_profile_origin(store) if carry_active_profiles else None
    baseline = None
    if origin is not None:
        baseline = (
            store.root / "cache/bundles" / ("sha256-" + origin["bundle_id"]),
            origin["manifest_sha256"],
        )

    def accept(_report):
        if _active_profile_origin(store) != origin:
            raise ProductLifecycleError(
                "product_active_profile_origin_unverified"
            )
        return True

    synced = _sync_locked(
        config,
        store,
        source_revision,
        repo_root=repo_root,
        snapshot=snapshot,
        profile_files=profile_files,
        profile_set=profile_set,
        profile_baseline_bundle=profile_baseline_bundle,
        force=force,
        baseline=baseline,
        fetch=fetch,
        accept=accept if origin is not None else None,
        carry_profiles=carry_active_profiles,
        require_unchanged_profiles=carry_active_profiles,
    )
    staged = _stage_synced_locked(
        config,
        store,
        source_revision,
        repo_root=repo_root,
        runner=runner,
        max_passes=max_passes,
        wall_seconds=wall_seconds,
        catalog_revision=catalog_revision,
    )
    if origin is not None:
        staged["resource_profiles"] = synced["resource_profiles"]
    return staged


def _stage_synced_locked(
    config,
    store,
    source_revision,
    *,
    repo_root,
    runner=None,
    max_passes=16,
    wall_seconds=7200,
    catalog_revision=None,
):
    """Stage the published candidate: every stage-catalog step after sync."""
    _prepare_locked(
        config,
        store,
        source_revision,
        repo_root=repo_root,
        runner=runner,
        catalog_revision=catalog_revision,
    )
    plan = _index_plan(
        store,
        _candidate(store),
        source_revision,
        repo_root=repo_root,
        runner=runner,
    )
    root = Path(plan["work_root"])
    # Presence is only a skip hint for the reviewed granular-start path.
    # start-index must still prove the complete runtime; no image-stage
    # authority is reconstructed from it. Partial markers cannot skip.
    markers = {"image-stage-started.json", "image-stage-complete.json"}
    present = set()
    for name in markers | {"runtime.json"}:
        try:
            metadata = (root / name).lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(metadata.st_mode):
            raise ProductLifecycleError("product_stage_catalog_hint_invalid")
        present.add(name)
    image_staging_skipped = "runtime.json" in present and not present & markers
    if not image_staging_skipped:
        _index_locked(
            config,
            store,
            source_revision,
            "build-catalog-images",
            repo_root=repo_root,
            runner=runner,
        )
    _index_locked(
        config,
        store,
        source_revision,
        "start-index",
        repo_root=repo_root,
        runner=runner,
    )
    candidate = _candidate(store)
    result = _vectors_locked(
        config,
        store,
        source_revision,
        repo_root=repo_root,
        runner=runner,
        max_passes=max_passes,
        wall_seconds=wall_seconds,
    )
    complete = result["status"] == "vectors-complete"
    return {
        **result,
        "schema_version": 1,
        "operation": "stage-catalog",
        "source_revision": source_revision,
        "catalog_revision": plan["revision"],
        "catalog_reused": complete
        and result.get("passes_this_invocation") == 0,
        "bundle_id": candidate["bundle_id"],
        "manifest_sha256": candidate["manifest_sha256"],
        "document_count": candidate["document_count"],
        "staging_only": True,
        "active_changed": False,
        "runtime_verified": complete,
        "image_staging_skipped": image_staging_skipped,
        "steps": [
            {"operation": name, "status": status}
            for name, status in (
                ("sync", "staged"),
                ("prepare-index", "staged"),
                (
                    "build-catalog-images",
                    "skipped_existing_runtime"
                    if image_staging_skipped
                    else "staged",
                ),
                ("start-index", "staged"),
                ("build-vectors", result["status"]),
            )
        ],
    }


def preflight_update(
    config: ProductConfig,
    *,
    target_config=None,
    repo_root=ROOT,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
    gpu_runner=None,
):
    """Check a staged replacement while all incumbent services still run."""
    runtime = _cutover_runtime(
        repo_root, source_runner, docker_runner, catalog_runner, gpu_runner
    )
    with (
        _runtime_state(config, inspect_models=False) as store,
        ExitStack() as stack,
    ):
        report, _confirm = _preflight_update_locked(
            config,
            store,
            target_config or config,
            stack,
            runtime,
        )
        return report


def preflight_model_cutover(
    config, target, *, repo_root=ROOT, docker_runner=None
):
    """Check the two roots while the outgoing gateway still serves."""
    from search.operations.deployment import edge_tls, teardown

    if config.state_root == target.state_root:
        raise ProductLifecycleError("product_cutover_requires_separate_roots")
    if config.session_project == target.session_project:
        raise ProductLifecycleError("product_cutover_session_project_shared")
    with (
        locked_state(config, inspect_models=False) as current_store,
        locked_state(target, inspect_models=False) as target_store,
        teardown._Docker(docker_runner) as docker,
    ):
        _check_cutover_receipts(current_store, "outgoing")
        _check_cutover_receipts(target_store, "target")
        routed, release = _check_outgoing_catalog(current_store, docker)
        source, bundle_id, embedding = _check_target_catalog(
            target, target_store, repo_root, docker
        )
        projects = _cutover_target_projects(
            target, source, bundle_id, repo_root
        )
        _check_cutover_projects(
            config, current_store, docker, release["compose.json"], projects
        )
        allowed = {target.model_volume: {embedding}}
        if config.model_volume is not None:
            allowed.setdefault(config.model_volume, set()).update(
                _outgoing_model_holders(current_store, docker, routed, release)
            )
        _check_cutover_model_volumes(docker, allowed)
        try:
            origin = edge_tls.cutover_generation(
                config, target, lambda args: docker.call(args).decode("utf-8")
            )
        except (OSError, ValueError, RuntimeError, TypeError, KeyError):
            raise ProductLifecycleError(
                "product_cutover_edge_tls_unready"
            ) from None
    return {
        "status": "model_cutover_ready",
        "edge_tls_generation": origin,
        "active_changed": False,
    }


def _check_cutover_receipts(store, side):
    for receipt in started_receipts(store).values():
        raise ProductLifecycleError(
            "product_cutover_operation_started",
            interrupted_operation=receipt["operation"],
            cutover_state=side,
        )


def _cutover_target_projects(config, source, bundle_id, repo_root):
    from search.operations.deployment import (
        composition,
        inference,
        source_bundle,
    )

    plan = source_bundle.committed_source_plan(repo_root, source)
    slot = inference.planned_slot(
        config, source, plan["services"]["reranker"]["source_sha256"]
    )
    return (
        inference.PROJECT_PREFIX + slot,
        composition.release_project_name(bundle_id, source),
    )


def _cutover_slot_occupies(store, docker, directory, project):
    from search.operations.deployment import inference, runtime_docker

    slot = project.removeprefix(inference.PROJECT_PREFIX)
    try:
        parent = private_io.open_child_directory(store.fd, directory)
    except FileNotFoundError:
        return False
    try:
        recorded = slot in os.listdir(parent)
    finally:
        os.close(parent)
    return recorded and any(runtime_docker.project_inventory(docker, project))


def _check_cutover_projects(config, store, docker, outgoing, projects):
    from search.operations.deployment import (
        composition,
        runtime_docker,
        session_store,
    )
    from search.operations.deployment.gateway import bindings

    inference_project, release_project = projects
    session_network = session_store.network_name(config.session_project)
    # The Docker project inventory uses a substring network-name filter.
    if any(
        project + "_" in session_network
        for project in (*projects, composition.GATEWAY_PROJECT)
    ):
        _, networks = runtime_docker.project_inventory(
            docker, config.session_project, exact_network=session_network
        )
        if networks:
            raise ProductLifecycleError(
                "product_cutover_session_network_collision"
            )
    # The downtime sequence removes the routed inference and both routed
    # and standby releases. Other slots can keep their Docker names.
    inference_network = outgoing["networks"]["existing-inference"]["name"]
    if inference_network != inference_project + "_inference" and (
        _cutover_slot_occupies(store, docker, "inference", inference_project)
    ):
        raise ProductLifecycleError("product_cutover_runtime_project_in_use")
    if release_project != outgoing["name"] and _cutover_slot_occupies(
        store, docker, "releases", release_project
    ):
        standby = bindings.standby_release(store)
        if standby is None or standby["release_project"] != release_project:
            raise ProductLifecycleError(
                "product_cutover_runtime_project_in_use"
            )


def _check_outgoing_catalog(store, docker):
    from search.operations.deployment import catalog_stop
    from search.operations.deployment.release import peer
    from search.operations.local_status import recorded_activation

    active = recorded_activation(store)
    release = peer._release(store, active)
    routed = peer.sealed_plan(store.fd, release["lease.json"])
    index = _target(lambda: store.read("index-candidate.json"))
    candidate = _candidate(store)
    if index != routed or any(
        candidate[key] != routed[key] for key in catalog_stop.BUNDLE_FIELDS
    ):
        raise ProductLifecycleError("product_cutover_pending_candidate")
    projects = {
        catalog_stop.PREFIX + slot
        for slot in catalog_stop.summary(store)["slots"]
        if catalog_stop.SLOT.fullmatch(slot)
    }
    running = (
        docker.call(
            [
                "ps",
                "--filter",
                "label=com.docker.compose.service=ollama-embedding",
                "--format",
                '{{.Label "com.docker.compose.project"}}',
            ]
        )
        .decode("utf-8")
        .splitlines()
    )
    if (projects & set(running)) - {routed["project"]}:
        raise ProductLifecycleError("product_cutover_staged_embedding_running")
    return routed, release


def _outgoing_model_holders(store, docker, routed, release):
    from search.operations.deployment import catalog_stop, inference

    compose = release["compose.json"]
    network = compose["networks"]["existing-inference"]["name"]
    project = network.removesuffix("_inference")
    name = project.removeprefix(inference.PROJECT_PREFIX)
    if (
        project != inference.PROJECT_PREFIX + name
        or network != project + "_inference"
        or inference.SLOT.fullmatch(name) is None
    ):
        raise ProductLifecycleError("product_cutover_model_volume_in_use")
    with ExitStack() as files:
        catalog, _ = catalog_stop._read_slot(
            files, store, routed["project"].removeprefix(catalog_stop.PREFIX)
        )
        parent = catalog_stop._open(files, store.fd, "inference")
        proofs = inference._recorded_slot_proofs(docker, parent, name)
    return {
        catalog.runtime["container_ids"]["ollama-embedding"],
        release["complete.json"]["container_ids"]["filtered-embedding"],
        *(proof.container_id for proof in proofs),
    }


def _check_cutover_model_volumes(docker, allowed):
    from search.operations.deployment import runtime_docker

    # As in the GPU snapshot, bind model-volume allowances to recorded IDs.
    for volume, holders in allowed.items():
        if volume is None:
            continue
        running = runtime_docker._container_ids(
            docker.call(
                ["ps", "--no-trunc", "--quiet", "--filter", f"volume={volume}"]
            )
        )
        if set(running) - holders:
            raise ProductLifecycleError("product_cutover_model_volume_in_use")


def _check_target_catalog(config, store, repo_root, docker):
    from search.operations.catalog import policy, query
    from search.operations.deployment import catalog_stop, cutover_catalog

    try:
        source = revision(repo_root)
        candidate = _candidate(store)
        plan = _index_plan(store, candidate, source, repo_root=repo_root)
        with (
            cutover_catalog.lock_for_plan(config, plan),
            ExitStack() as files,
        ):
            catalog, work = catalog_stop._read_slot(
                files, store, plan["project"].removeprefix(catalog_stop.PREFIX)
            )
            context = _sealed_cutover_context(config, plan, repo_root, source)
            authority = query.read_authority(context)
            running, _ = catalog_stop._observe(
                docker, catalog, stopped=False, require_search_health=True
            )
            if (
                plan != catalog.plan
                or catalog_stop.STOPPED in os.listdir(work)
                or catalog.runtime != authority["runtime"]
                or not all(
                    running[identifier]
                    for role, identifier in catalog.runtime[
                        "container_ids"
                    ].items()
                    if role != "ollama-embedding"
                )
            ):
                raise ProductLifecycleError(
                    "product_cutover_target_catalog_unready"
                )
            return (
                source,
                candidate["bundle_id"],
                catalog.runtime["container_ids"]["ollama-embedding"],
            )
    except policy.RuntimeError:
        raise
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        raise ProductLifecycleError(
            "product_cutover_target_catalog_unready"
        ) from None


def _sealed_cutover_context(config, plan, repo_root, source):
    """Load evidence without starting the runtime model-volume probe."""
    from search.operations import model_mount
    from search.operations.catalog import backend, commands, execution

    data = Path(plan["data_root"])
    root = data.parent
    compose = execution.read_record(root, "compose.json")
    mounts = compose["services"]["ollama-embedding"]["volumes"]
    if (
        plan["work_root"] != str(root)
        or plan["compose_sha256"] != backend._compose_digest(compose)
        or config.model_volume is not None
        and mounts
        != [
            model_mount.compose_mount(
                config.model_volume, "embedding", "/models"
            )
        ]
    ):
        raise ProductLifecycleError("product_cutover_target_catalog_unready")
    return {
        "plan": plan,
        "root": root,
        "data": data,
        "compose": compose,
        "bundle": CatalogBundle.load(
            Path(plan["bundle_path"]),
            expected_manifest_sha256=plan["manifest_sha256"],
        ),
        "repo": repo_root,
        "source_revision": source,
        "config": config,
        "runner": commands.default_runner(repo_root),
    }


def _cutover_runtime(
    repo_root,
    source_runner,
    docker_runner,
    catalog_runner,
    gpu_runner,
    *,
    deadline=None,
):
    from search.operations.deployment.gpu import collect
    from search.operations.deployment.runtime_docker import TOTAL_SECONDS

    limit = time.monotonic() + TOTAL_SECONDS
    limit = limit if deadline is None else min(limit, deadline)

    def gpu(argv, *, timeout, max_bytes):
        runner = gpu_runner or collect.bounded_runner
        return runner(
            argv,
            timeout=min(timeout, _cutover_remaining(limit)),
            max_bytes=max_bytes,
        )

    return SimpleNamespace(
        repo=repo_root,
        source=source_runner,
        docker=docker_runner,
        catalog=catalog_runner,
        gpu=gpu,
        deadline=limit,
    )


def _cutover_remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("update_preflight_deadline")
    return remaining


def _checked_update_context(config, store, revision, runtime, checks, stack):
    from search.operations.catalog import commands, execution
    from search.operations.deployment import cutover_catalog

    runner = runtime.catalog or commands.default_runner(runtime.repo)

    def bounded(argv, *, timeout):
        return runner(
            argv, timeout=min(timeout, _cutover_remaining(runtime.deadline))
        )

    with checks.checking("configuration"):
        candidate = _candidate(store)
        plan = _index_plan(
            store, candidate, revision, repo_root=runtime.repo, runner=bounded
        )
    with checks.checking("site_lock"):
        lock = stack.enter_context(cutover_catalog.lock_for_plan(config, plan))
    with checks.checking("configuration"):
        context = execution.load_context(
            config, plan, repo_root=runtime.repo, runner=bounded
        )
    return context, lock


def _preflight_update_locked(
    config, store, target, stack, runtime, *, detach_public=True, expected=None
):
    from search.operations import model_integrity, model_volume
    from search.operations.deployment import cutover

    source_revision = revision(runtime.repo)
    runtime.incumbent = config
    with (
        model_volume.probe_deadline(runtime.deadline),
        cutover.preflight(store, source_revision, kind="update") as checks,
    ):
        with checks.checking("site_lock"):
            cutover._site_records(store)
        with checks.checking("configuration"):
            current = _recorded_inference_slot(store)
            migration = update_model_configs(store, config, target)
        context, lock = _checked_update_context(
            target, store, source_revision, runtime, checks, stack
        )
        with checks.checking("configuration"):
            if migration is not None:
                model_integrity.verify_model_digests(
                    *migration, timeout=_cutover_remaining(runtime.deadline)
                )
        confirm = cutover.update(
            target,
            store,
            source_revision,
            checks,
            context,
            current,
            stack=stack,
            lock=lock,
            runtime=runtime,
            detach_public=detach_public,
            expected=expected,
        )

    def recheck(*, detach_public):
        with checks.checking("configuration"):
            _require_revision(source_revision, runtime.repo)
        confirm(detach_public=detach_public)

    return checks.report, recheck


def restore_update_catalog(config: ProductConfig):
    """Restore startup selection to the recorded prior catalog."""
    from search.operations.deployment import cutover

    with (
        locked_state(
            config, inspect_models=False, cutover_step="restore-update-catalog"
        ) as store,
        cutover.track_step(store, "restore-update-catalog"),
    ):
        return cutover.restore_catalog(store)


def _stop(config, name, action, repo_root, **options):
    source_revision = revision(repo_root)
    with locked_state(
        config,
        inspect_models=False,
        cutover_step=None if name == "stop-gateway" else name,
    ) as store:
        return _stop_locked(
            config, store, source_revision, name, action, repo_root, **options
        )


def _stop_locked(
    config,
    store,
    source_revision,
    name,
    action,
    repo_root,
    *,
    for_update=False,
    expected_api=None,
    **options,
):
    from search.operations.deployment import cutover, teardown

    if expected_api is not None:
        teardown.require_release_identity(
            store, options["slot"], expected_api, options["docker_runner"]
        )
    if for_update:
        track = cutover.track_stop(store)
    elif name == "stop-gateway":
        track = nullcontext()
    else:
        track = cutover.track_step(store, name)
    with (
        track as on_started,
        operation(
            store, name, source_revision, on_started=on_started
        ) as outcome,
    ):
        if for_update:
            store._activation_changed = None
        report = getattr(teardown, action)(config, store, **options)
        if for_update:
            store._activation_changed = report["active_changed"]
        outcome["active_changed"] = report["active_changed"]
        _require_revision(source_revision, repo_root)
        return report


def stop_gateway(
    config: ProductConfig,
    *,
    for_update=False,
    target_config=None,
    target_source=None,
    repo_root=ROOT,
    docker_runner=None,
    source_runner=None,
    catalog_runner=None,
    gpu_runner=None,
):
    """Take the site offline, with a locked recheck for planned downtime."""
    if for_update:
        runtime = _cutover_runtime(
            target_source or repo_root,
            source_runner,
            docker_runner,
            catalog_runner,
            gpu_runner,
        )
        return _stop_for_update(
            config, target_config or config, repo_root, runtime
        )
    return _stop(
        config,
        "stop-gateway",
        "stop_gateway",
        repo_root,
        docker_runner=docker_runner,
    )


def _stop_for_update(config, target, repo_root, runtime):
    from search.operations.deployment import cutover

    source_revision = revision(repo_root)
    with (
        _runtime_state(config, inspect_models=False) as store,
        ExitStack() as stack,
    ):
        expected = cutover.require_update(store)
        report, confirm = _preflight_update_locked(
            config,
            store,
            target,
            stack,
            runtime,
            detach_public=False,
            expected=expected,
        )
        cutover.confirm_update(store, report, confirm)
        return _stop_locked(
            config,
            store,
            source_revision,
            "stop-gateway",
            "stop_gateway",
            repo_root,
            for_update=True,
            docker_runner=runtime.docker,
        )


def stop_release(
    config: ProductConfig,
    *,
    slot,
    end_rollback=False,
    expected_api_container=None,
    repo_root=ROOT,
    docker_runner=None,
):
    """Remove one unrouted release and retire its slot.

    ``end_rollback`` is required for the previous release of the last
    switch, the one a switch from its own checkout would route again.
    ``expected_api_container`` ties automatic cleanup to its start lease.
    """
    return _stop(
        config,
        "stop-release",
        "stop_release",
        repo_root,
        slot=slot,
        end_rollback=end_rollback,
        expected_api=expected_api_container,
        docker_runner=docker_runner,
    )


def stop_inference(
    config: ProductConfig, *, slot, repo_root=ROOT, docker_runner=None
):
    """Remove one inference project with no attached client."""
    return _stop(
        config,
        "stop-inference",
        "stop_inference",
        repo_root,
        slot=slot,
        docker_runner=docker_runner,
    )


def stop_catalog(
    config: ProductConfig, *, slot, repo_root=ROOT, docker_runner=None
):
    """Stop one catalog slot that no record uses; keep its data and records.

    Every refusal comes before the operation receipt and changes nothing.
    """
    source_revision = revision(repo_root)
    with locked_state(
        config, inspect_models=False, cutover_step="stop-catalog"
    ) as store:
        return _stop_catalog_locked(
            config,
            store,
            source_revision,
            slot=slot,
            repo_root=repo_root,
            docker_runner=docker_runner,
        )


def _stop_catalog_locked(
    config, store, source_revision, *, slot, repo_root, docker_runner=None
):
    from search.operations.deployment import catalog_stop, cutover

    with (
        cutover.track_step(store, "stop-catalog"),
        catalog_stop.session(
            config, store, slot, docker_runner=docker_runner
        ) as stop,
        operation(store, "stop-catalog", source_revision),
    ):
        report = stop.run()
        _require_revision(source_revision, repo_root)
        return report


def set_catalog_embedding(
    config: ProductConfig, *, slot, start, repo_root=ROOT, docker_runner=None
):
    """Stop or resume a catalog's embedding runner during model cutover."""
    from search.operations.deployment import catalog_stop

    source_revision = revision(repo_root)
    with (
        _runtime_state(config, inspect_models=False) as store,
        catalog_stop.embedding_session(
            config, store, slot, docker_runner=docker_runner
        ) as (catalog, docker),
    ):
        # The same slot and container can serve again from the older release.
        # Keep its state records readable by that checkout.
        _require_revision(source_revision, repo_root)
        report = catalog_stop.set_embedding(catalog, docker, start=start)
        _require_revision(source_revision, repo_root)
        return report


def retire_catalogs(
    config, *, dry_run=False, repo_root=ROOT, docker_runner=None
):
    """Retire stopped catalogs from a clean operator checkout."""
    from search.operations.deployment import catalog_retire

    source_revision = revision(repo_root)
    with _runtime_state(config, inspect_models=False) as store:
        _require_revision(source_revision, repo_root)
        return catalog_retire.retire(
            config, store, dry_run=dry_run, docker_runner=docker_runner
        )


def retire_receipts(config: ProductConfig):
    """Archive finished and acknowledged failed operation receipts."""
    from search.operations.deployment import teardown

    with locked_state(config) as store:
        return teardown.retire_receipts(
            config, store, acknowledge_refresh=True
        )


def retire_images(config: ProductConfig):
    """Archive staged image sources that no product record names."""
    from search.operations.deployment.images import retention

    with locked_state(config) as store:
        return retention.retire_images(config, store)


def withdraw_dataset(
    config: ProductConfig, *, dataset_id, repo_root=ROOT, clock=None
):
    """Withdraw one catalogued dataset from results until restored."""
    from search.operations import withdrawals

    return _change_withdrawals(
        config,
        "withdraw-dataset",
        repo_root,
        lambda store: withdrawals.withdrawal(
            store, dataset_id, now=(clock or time.time)()
        ),
        "withdrawn",
    )


def restore_dataset(config: ProductConfig, *, dataset_id, repo_root=ROOT):
    """Return one withdrawn dataset to results."""
    from search.operations import withdrawals

    return _change_withdrawals(
        config,
        "restore-dataset",
        repo_root,
        lambda store: withdrawals.restoration(store, dataset_id),
        "restored",
    )


def _change_withdrawals(config, name, repo_root, plan, action):
    from search.operations import withdrawals

    source_revision = revision(repo_root)
    with locked_state(config) as store:
        previous, datasets = plan(store)
        with operation(store, name, source_revision):
            report = withdrawals.publish(store, previous, datasets, action)
            _require_revision(source_revision, repo_root)
            return report


def check_visibility(
    config: ProductConfig,
    *,
    repo_root=ROOT,
    names=None,
    state=None,
    clock=None,
):
    """Apply upstream withdrawals and reappearances to the withdrawal list.

    A busy product lock skips this run, so a timer never waits behind a
    deployment. Receipts are written only when the list changes.
    """
    from search.operations import withdrawals
    from search.operations.metadata import visibility

    source_revision = revision(repo_root)
    try:
        with locked_state(config) as store:
            now = (clock or time.time)()
            try:
                plan = withdrawals.plan_check(
                    store,
                    names=names or visibility.public_names,
                    state=state or visibility.dataset_state,
                    now=now,
                    deadline=time.monotonic() + withdrawals.CHECK_SECONDS,
                )
            except withdrawals.WithdrawalError as error:
                withdrawals.record_check(
                    store,
                    {"status": "failed", "error_code": error.args[0]},
                    now=now,
                )
                raise
            if plan["withdraw"] or plan["restore"]:
                with operation(store, "check-visibility", source_revision):
                    report = withdrawals.apply_check(store, plan)
                    _require_revision(source_revision, repo_root)
            else:
                report = withdrawals.apply_check(store, plan)
            withdrawals.record_check(store, report, now=now)
            return report
    except ProductStateError as error:
        if error.args != (OPERATION_BUSY,):
            raise
        return {
            "schema_version": 1,
            "status": "skipped",
            "reason": OPERATION_BUSY,
        }


def refresh_catalog(
    config: ProductConfig,
    *,
    max_missing=None,
    max_changed=None,
    allow_inference_outage=False,
    deadline_seconds=None,
    max_passes=16,
    wall_seconds=7200,
    profile_files=(),
    profile_set=None,
    profile_baseline_bundle=None,
    repo_root=ROOT,
    fetch=None,
    runner=None,
    source_runner=None,
    docker_runner=None,
    gpu_runner=None,
    http_probe=None,
    describe=None,
    clock=None,
):
    """Replace the routed catalog when public metadata changed.

    Run from the routed release's checkout. A busy product lock skips the
    run; otherwise one lock covers every step, so no other operation runs
    between them. The order, limits and outage are described in
    ``search.operations.refresh``; each step keeps its own receipt.

    :param max_missing: most datasets one run may remove; default 20.
    :param max_changed: most datasets one run may change; default 200.
    :param allow_inference_outage: allow stopping the site to replace
        inference during manual maintenance.
    :param deadline_seconds: optional seconds from entry by which the
        release cutover and cleanup must fit.
    :param describe: maps a step's error to its fixed CLI code.
    """
    from search.operations import refresh, refresh_policy

    if deadline_seconds is not None and (
        type(deadline_seconds) is not int or deadline_seconds <= 0
    ):
        raise ProductLifecycleError("product_refresh_deadline_invalid")
    deadline = refresh.cutover_deadline(deadline_seconds)
    limits = (
        refresh_policy.DEFAULT_MAX_MISSING
        if max_missing is None
        else max_missing,
        refresh_policy.DEFAULT_MAX_CHANGED
        if max_changed is None
        else max_changed,
    )
    if not all(refresh_policy.valid_limit(value) for value in limits):
        raise ProductLifecycleError("product_refresh_limits_invalid")
    _validate_stage_budget(max_passes, wall_seconds)
    options = {
        "repo_root": repo_root,
        "limits": limits,
        "allow_inference_outage": allow_inference_outage,
        "deadline": deadline,
        "max_passes": max_passes,
        "wall_seconds": wall_seconds,
        "profiles": {
            "profile_files": profile_files,
            "profile_set": profile_set,
            "profile_baseline_bundle": profile_baseline_bundle,
        },
        "fetch": fetch,
        "runner": runner,
        "source_runner": source_runner,
        "docker_runner": docker_runner,
        "gpu_runner": gpu_runner,
        "http_probe": http_probe,
    }
    source_revision = revision(repo_root)
    run = None

    def failed_beside_start():
        return (
            run is not None
            and run.summary.get("path") == "switch"
            and run.summary.get("failed_step") == "start-release"
            and run.offline is False
            and run.active_changed is False
        )

    with (
        _retire_failed_release(
            config, repo_root, docker_runner, enabled=failed_beside_start
        ),
        ExitStack() as stack,
    ):
        try:
            store = stack.enter_context(_runtime_state(config))
        except ProductStateError as error:
            if error.args != (OPERATION_BUSY,):
                raise
            return refresh_policy.skipped()
        _require_revision(source_revision, repo_root)
        run = refresh.Run(
            store, source_revision, clock=clock, describe=describe
        )
        return _refresh_locked(config, store, source_revision, run, options)


def _refresh_locked(config, store, source_revision, run, options):
    _refresh_retirement(config, store, source_revision, run, options)
    if CATALOG_RETIREMENT in os.listdir(store.fd):
        return run.finish(
            "paused", reason="refresh_catalog_retirement_pending"
        )
    targets = run.step(
        "preflight",
        lambda: _refresh_preflight(config, store, source_revision, options),
    )
    receipts = targets.get("receipts")
    if receipts is not None and not _refresh_room(
        config, store, run, receipts
    ):
        return run.finish("paused", reason="refresh_receipts_full")
    if targets["status"] == "paused":
        return run.finish("paused", reason=targets["reason"])
    decision, reason = _refresh_sync(
        config, store, source_revision, run, options, targets["baseline"]
    )
    if decision != "changed":
        return run.finish(decision, **({"reason": reason} if reason else {}))
    staged = run.step(
        "stage-catalog",
        lambda: _stage_synced_locked(
            config,
            store,
            source_revision,
            repo_root=options["repo_root"],
            runner=options["runner"],
            max_passes=options["max_passes"],
            wall_seconds=options["wall_seconds"],
        ),
    )
    if staged.get("status") != "vectors-complete":
        return run.finish("checkpoint")
    runtime = _refresh_runtime(options)
    run.step(
        "prepare-query",
        lambda: _prepare_query_locked(
            config,
            store,
            source_revision,
            repo_root=options["repo_root"],
            runner=options["runner"],
        ),
    )
    images = run.step(
        "build-images",
        lambda: _build_images_locked(
            config,
            store,
            source_revision,
            **{key: runtime[key] for key in runtime if key != "gpu_runner"},
        ),
    )
    return _refresh_cutover(
        config, store, source_revision, run, targets, images, options
    )


def _refresh_cutover(
    config, store, source_revision, run, targets, images, options
):
    from search.operations import refresh

    inference_slot = images["inference_slot"]
    to_stop = inference_slot["to_stop"]
    if inference_slot["new_slot_required"] and (
        to_stop is None or not options["allow_inference_outage"]
    ):
        return run.finish("paused", reason="refresh_inference_slot_changed")
    if not refresh.cutover_fits(
        options["deadline"], inference_outage=to_stop is not None
    ):
        return run.finish("paused", reason="refresh_cutover_deadline")
    run.note(path="switch" if to_stop is None else "outage")
    steps = iter(
        _refresh_steps(
            config,
            store,
            source_revision,
            {**targets, "inference": to_stop},
            options,
        )
    )
    if to_stop is not None:
        paused = _refresh_open_outage(config, store, run, options, next(steps))
        if paused is not None:
            return paused
    for name, action in steps:
        run.step(name, action)
    return run.finish(
        "refreshed",
        replaced={
            "release": targets["release_slot"],
            "catalog": targets["catalog_slot"],
        },
    )


def _refresh_open_outage(config, store, run, options, stop):
    from search.operations import refresh
    from search.operations.deployment import cutover

    deadline = options["deadline"]
    runtime = _cutover_runtime(
        options["repo_root"],
        options["source_runner"],
        options["docker_runner"],
        options["runner"],
        options["gpu_runner"],
        deadline=refresh.transport_deadline(deadline),
    )
    with ExitStack() as stack:

        def prepare():
            report, confirm = _preflight_update_locked(
                config,
                store,
                config,
                stack,
                runtime,
                detach_public=False,
            )
            cutover.confirm_update(store, report, confirm)
            return report

        report = run.step(refresh.CUTOVER_PREFLIGHT, prepare)
        run.note(cutover_preflight=report)
        if not refresh.cutover_fits(deadline, inference_outage=True):
            return run.finish("paused", reason="refresh_cutover_deadline")
        run.step(*stop)
    return None


def _refresh_retirement(config, store, source_revision, run, options):
    from search.operations import refresh
    from search.operations.deployment import catalog_retire, catalog_stop
    from search.operations.metadata import retention

    if CATALOG_RETIREMENT in os.listdir(store.fd):
        return
    facts = run.checked(
        "preflight", lambda: _refresh_facts(store, source_revision)
    )
    if refresh.preflight(facts) is not None:
        return
    pause = refresh.sync_pause(facts)
    if pause == "refresh_metadata_runs_full":
        report = run.step(
            refresh.RETIRE_METADATA, lambda: retention.retire(store)
        )
        run.note(metadata_run_retirement=report)
        facts["metadata_room"] = _metadata_room(retention.summary(store))
        pause = refresh.sync_pause(facts)
    if pause != "refresh_catalog_slots_full" or not _refresh_receipts_fit(
        facts["receipts"]
    ):
        return
    run.checked(
        "preflight",
        lambda: _refresh_preflight(
            config,
            store,
            source_revision,
            options,
            facts={**facts, "catalog_room": True},
        ),
    )

    def attempt():
        try:
            return catalog_retire.retire(
                config,
                store,
                docker_runner=options["docker_runner"],
                limit=1,
                deadline=refresh.transport_deadline(options["deadline"]),
            )
        except (
            catalog_retire.CatalogRetireError,
            catalog_stop.CatalogStopError,
            ProductStateError,
        ) as error:
            status = (
                "needs_attention"
                if CATALOG_RETIREMENT in os.listdir(store.fd)
                else "refused"
            )
            return {"status": status, "reason": str(error)}

    run.note(catalog_retirement=run.step("retire-catalogs", attempt))


def _refresh_preflight(config, store, source_revision, options, *, facts=None):
    """Check local records; name the release and catalog slot to replace."""
    from search.operations import refresh
    from search.operations.deployment import catalog_stop

    if facts is None:
        facts = _refresh_facts(store, source_revision)
    reason = refresh.preflight(facts)
    if reason is not None:
        return {"status": "paused", "reason": reason}
    reason = refresh.sync_pause(facts)
    if reason is not None:
        return {
            "status": "paused",
            "reason": reason,
            "receipts": facts["receipts"],
        }
    plan = _index_plan(
        store,
        facts["candidate"],
        source_revision,
        repo_root=options["repo_root"],
        runner=options["runner"],
    )
    project = plan.get("project")
    catalog = (
        project.removeprefix(catalog_stop.PREFIX)
        if type(project) is str
        else ""
    )
    if catalog_stop.SLOT.fullmatch(catalog) is None:
        raise ProductLifecycleError("product_refresh_targets_invalid")
    return {
        "status": "ready",
        "release_slot": facts["release_slot"],
        "catalog_slot": catalog,
        "receipts": facts["receipts"],
        "baseline": (
            Path(facts["candidate"]["bundle_path"]),
            facts["active"]["manifest_sha256"],
        ),
    }


def _refresh_facts(store, source_revision):
    """Local records the preflight decides on; never Docker."""
    from search.operations.catalog.backend import MAX_SLOTS
    from search.operations.deployment import catalog_stop
    from search.operations.deployment.release import controller as release
    from search.operations.metadata import retention

    local, operations, _epoch = _local_state(store)
    active = local["active_release"]
    release_slot = None
    if active is not None:
        slot = active["release_project"].removeprefix("depositar-ai-")
        release_slot = slot if release.SLOT.fullmatch(slot) else None
    slots = catalog_stop.summary(store)["slots"]
    return {
        "status": local["status"],
        "active": active,
        "standby": local["standby_release"],
        "revision": source_revision,
        "candidate": _candidate(store)
        if "candidate.json" in os.listdir(store.fd)
        else None,
        "release_slot": release_slot,
        "releases": _child_names(store, "releases"),
        "catalog_room": slots is not None and len(slots) < MAX_SLOTS,
        "metadata_room": _metadata_room(retention.summary(store)),
        "receipts": len(operations),
    }


def _metadata_room(runs):
    return runs["count"] is not None and runs["count"] < runs["limit"]


def _child_names(store, *path):
    """Names in a private state directory; [] if absent, None if unsafe."""
    with ExitStack() as stack:
        parent = store.fd
        try:
            for name in path:
                parent = private_io.open_child_directory(parent, name)
                stack.callback(os.close, parent)
            return sorted(os.listdir(parent))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            return None


def _refresh_receipts_fit(receipts):
    from search.operations import refresh

    return receipts <= MAX_OPERATIONS - 1 - refresh.RECEIPTS_AFTER_SYNC


def _refresh_room(config, store, run, receipts):
    """Reserve receipts for sync and any stages that follow.

    The preflight already required a clean local state, so no failed or
    started receipt is moved away from an operator's attention.
    """
    from search.operations.deployment import teardown

    if _refresh_receipts_fit(receipts):
        return True
    run.step(
        "retire-receipts", lambda: teardown.retire_receipts(config, store)
    )
    return _refresh_receipts_fit(len(operation_receipts(store)))


def _refresh_sync(config, store, source_revision, run, options, baseline):
    """Sync against the routed bundle; publish it only for a change.

    :return: the review's ``(status, reason)``.
    """
    from search.operations import refresh, refresh_policy

    decision = {}
    profiles = options["profiles"]
    explicit_profiles = bool(profiles["profile_files"]) or (
        profiles["profile_set"] is not None
    )

    def accept(report):
        decision["review"] = refresh_policy.review(
            report["diff"],
            *options["limits"],
            explicit_profiles=explicit_profiles,
        )
        publish = decision["review"][0] == "changed"
        run.note(candidate_publish_started=publish)
        return publish

    report = run.step(
        "sync",
        lambda: _sync_locked(
            config,
            store,
            source_revision,
            repo_root=options["repo_root"],
            snapshot=None,
            force=True,
            baseline=baseline,
            fetch=options["fetch"],
            accept=accept,
            carry_profiles=not explicit_profiles,
            retry_source=True,
            outer_deadline=refresh.transport_deadline(options["deadline"]),
            refresh_run=run,
            **profiles,
        ),
    )
    status, reason, counts = decision["review"]
    # The run's result.json in the metadata cache keeps the full diff.
    run.note(diff=counts, sync_run=report["run_id"])
    if status == "changed":
        run.note(
            bundle_id=report["bundle_id"],
            manifest_sha256=report["manifest_sha256"],
        )
    return status, reason


def _refresh_runtime(options):
    """The runners every release and gateway step takes."""
    return {
        "repo_root": options["repo_root"],
        "source_runner": options["source_runner"],
        "docker_runner": options["docker_runner"],
        "catalog_runner": options["runner"],
        "gpu_runner": options["gpu_runner"],
    }


def _refresh_steps(config, store, source_revision, targets, options):
    """The steps after the images, then the replaced release's slot.

    With the same inference slot the new release starts beside the routed
    one and the gateway switches; the replaced release then stops and its
    rollback window ends. Manual maintenance can opt into the outage order.
    """
    runtime = _refresh_runtime(options)

    def stop(name, **fields):
        return (
            name,
            lambda: _stop_locked(
                config,
                store,
                source_revision,
                name,
                name.replace("-", "_"),
                runtime["repo_root"],
                docker_runner=runtime["docker_runner"],
                **fields,
            ),
        )

    def step(name, function, **fields):
        return (
            name,
            lambda: function(
                config, store, source_revision, **runtime, **fields
            ),
        )

    start = step("start-release", _start_release_locked)
    prepare = step("prepare-gateway", _prepare_gateway_locked)
    probe = {"http_probe": options["http_probe"]}
    if targets["inference"] is None:
        steps = (
            start,
            prepare,
            step("switch-gateway", _switch_gateway_locked, **probe),
            stop(
                "stop-release", slot=targets["release_slot"], end_rollback=True
            ),
        )
    else:
        steps = (
            stop("stop-gateway", for_update=True),
            stop("stop-release", slot=targets["release_slot"]),
            stop("stop-inference", slot=targets["inference"]),
            (
                "start-inference",
                lambda: _start_inference_locked(
                    config,
                    store,
                    source_revision,
                    **{
                        key: runtime[key]
                        for key in runtime
                        if key != "catalog_runner"
                    },
                ),
            ),
            start,
            prepare,
            step("activate-gateway", _activate_gateway_locked, **probe),
        )
    return (
        *steps,
        (
            "stop-catalog",
            lambda: _stop_catalog_locked(
                config,
                store,
                source_revision,
                slot=targets["catalog_slot"],
                repo_root=runtime["repo_root"],
                docker_runner=runtime["docker_runner"],
            ),
        ),
    )


def up_private(
    config: ProductConfig,
    *,
    snapshot=None,
    profile_files=(),
    profile_set=None,
    profile_baseline_bundle=None,
    force=False,
    repo_root=ROOT,
    fetch=None,
    runner=None,
    source_runner=None,
    docker_runner=None,
    gpu_runner=None,
    max_passes=16,
    wall_seconds=7200,
    catalog_revision=None,
    http_probe=None,
):
    """First private activation on a prepared host, under one product lock.

    Catalog checkpoints stop before application images, keys or GPU startup.
    Existing activation or interrupted work is never repaired or adopted.
    Every owner retains its granular receipt and actual runtime acceptance.
    """
    from search.operations.deployment import first_activation

    _validate_stage_budget(max_passes, wall_seconds)
    source_revision = revision(repo_root)
    with locked_state(config, create=True) as store:
        _require_revision(source_revision, repo_root)
        try:
            first_activation.require_first_activation(
                store,
                session_project=config.session_project,
                docker_runner=docker_runner,
            )
        except first_activation.FirstActivationError as error:
            raise UpPrivateError(*error.args) from None
        catalog = _stage_catalog_locked(
            config,
            store,
            source_revision,
            repo_root=repo_root,
            snapshot=snapshot,
            profile_files=profile_files,
            profile_set=profile_set,
            profile_baseline_bundle=profile_baseline_bundle,
            force=force,
            fetch=fetch,
            runner=runner,
            max_passes=max_passes,
            wall_seconds=wall_seconds,
            catalog_revision=catalog_revision,
        )
        if type(catalog) is not dict:
            raise UpPrivateError("product_private_catalog_unverified")
        candidate = _candidate(store)
        plan = _index_plan(
            store,
            candidate,
            source_revision,
            repo_root=repo_root,
            runner=runner,
        )
        complete = catalog.get("status") == "vectors-complete"
        if (
            catalog.get("status") not in {"vectors-complete", "checkpoint"}
            or candidate["source_revision"] != source_revision
            or catalog.get("source_revision") != source_revision
            or catalog.get("catalog_revision") != plan["revision"]
            or catalog.get("active_changed") is not False
            or catalog.get("runtime_verified") is not complete
            or any(
                catalog.get(key) != candidate[key]
                for key in ("bundle_id", "manifest_sha256", "document_count")
            )
        ):
            raise UpPrivateError("product_private_catalog_unverified")
        if not complete:
            return {**catalog, "operation": "up-private"}
        steps = list(catalog["steps"])
        source_options = {
            "source_runner": source_runner,
            "docker_runner": docker_runner,
        }
        runtime_options = {
            **source_options,
            "catalog_runner": runner,
            "gpu_runner": gpu_runner,
        }
        for name, action, options in (
            ("build-images", _build_images_locked, source_options),
            (
                "prepare-secrets",
                _prepare_secrets_locked,
                {"runner": source_runner},
            ),
            (
                "start-inference",
                _start_inference_locked,
                {
                    **source_options,
                    "gpu_runner": gpu_runner,
                },
            ),
            ("prepare-query", _prepare_query_locked, {"runner": runner}),
            ("start-release", _start_release_locked, runtime_options),
            ("prepare-gateway", _prepare_gateway_locked, runtime_options),
        ):
            _require_private_candidate(
                store,
                candidate,
                plan,
                source_revision,
                repo_root=repo_root,
                runner=runner,
            )
            report = action(
                config, store, source_revision, repo_root=repo_root, **options
            )
            steps.append({"operation": name, "status": report["status"]})
        _require_private_candidate(
            store,
            candidate,
            plan,
            source_revision,
            repo_root=repo_root,
            runner=runner,
        )
        report = _activate_gateway_locked(
            config,
            store,
            source_revision,
            repo_root=repo_root,
            **runtime_options,
            http_probe=http_probe,
        )
        # The native owner fences source before publishing active.json. Do not
        # add a fallible post-activation check which could claim no change.
        return {
            **report,
            "operation": "up-private",
            "source_revision": source_revision,
            "catalog_revision": plan["revision"],
            "steps": [
                *steps,
                {"operation": "activate-gateway", "status": report["status"]},
            ],
        }


def _require_private_candidate(
    store, candidate, plan, source_revision, *, repo_root, runner
):
    _require_revision(source_revision, repo_root)
    current = _candidate(store)
    if (
        current != candidate
        or _index_plan(
            store, current, source_revision, repo_root=repo_root, runner=runner
        )
        != plan
    ):
        raise UpPrivateError("product_private_catalog_unverified")
