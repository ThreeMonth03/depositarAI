"""Private candidate lifecycle; metadata/index steps never promote live
service.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from search.catalog.bundle import CatalogBundle
from search.operations.config import ProductConfig
from search.operations.lifecycle_errors import ProductLifecycleError
from search.operations.metadata import sync as catalog_sync
from search.operations.shared import phase_timer, private_io
from search.operations.shared.source_identity import require_clean_revision
from search.operations.state import (
    OPERATION_BUSY,
    ProductStateError,
    locked_state,
    named_operation_receipts,
    operation,
    staging_state,
    sync_failure_name,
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
            "runtime_verified": False,
        }
    with locked_state(config) as store:
        candidate = (
            _candidate(store)
            if "candidate.json" in os.listdir(store.fd)
            else None
        )

        from search.operations import withdrawals
        from search.operations.local_status import classify_local_state

        operations = list(named_operation_receipts(store).values())
        return {
            "schema_version": 1,
            **expiry,
            **classify_local_state(store, operations),
            "session_project": config.session_project,
            "candidate": candidate,
            "operations": operations,
            "withdrawals": withdrawals.summary(store),
            "metadata_runs": retention.summary(store),
            "runtime_verified": False,
        }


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
