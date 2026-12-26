"""Run the existing catalog writer against the serving k3s release."""

import argparse
import base64
import json
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from depositarai import private_io
from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.catalog.index_name import GENERATION, catalog_index
from depositarai.operations import refresh_policy
from depositarai.operations.catalog import (
    access,
    build_index,
    build_inputs,
    chunks,
    verify_projection,
)
from depositarai.operations.catalog.errors import CatalogBuildError
from depositarai.operations.catalog.transport import (
    MAX_CA_BYTES,
    OpenSearchClient,
)
from depositarai.operations.deployment import certificate_check, opensearch_tls
from depositarai.operations.deployment.refresh import difference, reader
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh import status as refresh_status
from depositarai.operations.deployment.refresh.cluster import (
    APIStatusError,
    Cluster,
    check,
    guarded_patch,
    inspect_kubeconfig,
    remaining,
    withdrawal_list,
)
from depositarai.operations.deployment.refresh.record import (
    API,
    MAX_BYTES,
    NAMESPACE,
    SLOT,
    STATE,
    SlotPendingError,
    candidate_spec,
    name,
    read_record,
    require_clear_journal,
    start_on,
)
from depositarai.operations.deployment.release import capacity
from depositarai.operations.metadata_sync import (
    failures,
    options,
    profiles,
    sync,
)
from depositarai.operations.metadata_sync.storage import (
    Baseline,
    CatalogTarget,
)
from depositarai.operations.shared import source_identity
from depositarai.secrets import read_secret
from depositarai.serialization import strict_json

PREPARE_BUDGET = timedelta(minutes=65)
PROMOTE_AFTER, PROMOTE_BEFORE = timedelta(minutes=70), timedelta(minutes=75)
VERIFY_RESERVE = 120
ROLLBACK_RESERVE = 60
# The conversation API startup probe allows 60 failures at 10 s intervals.
MAX_ROLLOUT_WAIT = 600
ROLLOUT_TIMEOUT_MARGIN = 5


class RefreshDeferredError(Exception):
    """A phase ran out of time before the Service could be switched."""


@dataclass(frozen=True)
class RefreshWindow:
    prepare_end: datetime
    promote_start: datetime
    promote_end: datetime


def window(now: datetime):
    start = start_on(now)
    if not start <= now < start + timedelta(minutes=2):
        return None
    return RefreshWindow(
        start + PREPARE_BUDGET, start + PROMOTE_AFTER, start + PROMOTE_BEFORE
    )


def wait_for_promotion(schedule: RefreshWindow, deadline: float):
    now = datetime.now(timezone.utc)
    delay = (schedule.promote_start - now).total_seconds()
    if time.monotonic() + max(0, delay) >= deadline - VERIFY_RESERVE:
        raise RefreshDeferredError("promotion_window_missed")
    if delay > 0:
        time.sleep(delay)


def promotion_deadline(schedule: RefreshWindow, deadline: float):
    now = datetime.now(timezone.utc)
    tick = time.monotonic()
    wall_seconds = (schedule.promote_end - now).total_seconds()
    deadline = min(deadline, tick + wall_seconds)
    if not (
        schedule.promote_start <= now and tick < deadline - VERIFY_RESERVE
    ):
        raise RefreshDeferredError("promotion_window_missed")
    return deadline


def catalog_index_name(release: Mapping[str, Any]):
    return catalog_index(release["bundle_id"], release.get("generation"))


def stage(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    active: Mapping[str, Any],
    candidate: dict[str, Any],
    work: Path,
):
    peer = cluster.peer("opensearch-search")
    embedding_peer = cluster.peer("filtered-embedding")
    # A tag can move, so vectors come only from an image with a fixed digest.
    [model] = cluster.get("deployment", "filtered-embedding")["spec"][
        "template"
    ]["spec"]["containers"]
    check("@sha256:" in model["image"])
    service = build_inputs.service(
        candidate,
        active=active,
        state=work,
        password=cfg["admin_password"],
        ca=cfg["ca"],
        embedding=cfg["embedding"],
        peers=(peer, embedding_peer),
    )
    context = build_inputs.service_context(
        service, expected_recipe_version=RECIPE_VERSION
    )
    context["generation"] = candidate["generation"]
    result = build_index.build(context, outer_deadline=cluster.deadline)
    if result["status"] == "checkpoint":
        # The writer stops when another batch doesn't fit into the time.
        raise RefreshDeferredError("prepare_deadline")
    check(
        result["status"] == "vectors-complete"
        and result["write_block"] is True
        and result["known_id_hit"] is True
    )
    candidate["vectors_sha256"] = result["vectors_sha256"]
    for key in ("reused_documents", "over_reuse_limit"):
        candidate[key] = result[key]
    check(cluster.peer("opensearch-search") == peer)
    client = admin(cluster, cfg, peer)
    proof = access.provision_access(
        client, context["bundle"], result["index"], work
    )
    password = read_secret(work / access.SECRET_NAME)
    status, _ = verify_projection.request(
        client,
        "POST",
        f"/{catalog_index_name(active)}/_search",
        {"size": 0},
        username=proof["binding"]["username"],
        password=password,
    )
    check(status == 403)
    return proof["binding"], password


def admin(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    peer: str,
    *,
    ca_pem: bytes | None = None,
    **options: Any,
):
    return OpenSearchClient(
        peer,
        Path(cfg["ca"]).read_bytes() if ca_pem is None else ca_pem,
        read_secret(Path(cfg["admin_password"])),
        deadline=cluster.deadline,
        **options,
    )


def deploy(
    cluster: Cluster,
    claim: str,
    active: Mapping[str, Any],
    candidate: Mapping[str, Any],
    binding: Mapping[str, Any],
    password: str,
    *,
    spec: dict[str, Any] | None = None,
):
    new = name(candidate["slot"])
    if spec is None:
        template = cluster.get("deployment", name(active["slot"]))["spec"]
        spec = candidate_spec(template, claim, candidate)
    cluster.create(
        "ConfigMap",
        new,
        immutable=True,
        data={"binding.json": json.dumps(binding)},
    )
    cluster.create(
        "Secret",
        new,
        immutable=True,
        type="Opaque",
        data={
            key: base64.b64encode(value.encode()).decode()
            for key, value in {
                "api_key": cluster.key,
                "index_query_password": password,
            }.items()
        },
    )
    cluster.create("Deployment", new, spec=spec)


def recover(
    cluster: Cluster,
    state: dict[str, Any],
    save: Callable[[], None],
    seed_index: str,
    progress: refresh_status.Progress,
):
    pending, active = state["pending"], state["active"]
    uid = state["service_uid"]
    for attempt in range(3):
        try:
            service = cluster.service(uid, timeout=5)
            slot = service["spec"]["selector"][SLOT]
            check(slot in {pending["slot"], active["slot"]})
            # Even a no-op selector change fences a queued forward patch.
            cluster.switch(service, slot, active["slot"], timeout=5)
        except (OSError, subprocess.SubprocessError):
            if attempt == 2:
                raise
        else:
            break
    if "returning" in state:
        undo_return(cluster, state, save, progress)
    else:
        retain_candidate(cluster, state, save, seed_index, progress)


def undo_return(
    cluster: Cluster,
    state: dict[str, Any],
    save: Callable[[], None],
    progress: refresh_status.Progress,
):
    """Keep the previous catalog, including its original standby state."""
    cluster.verify_route(state["active"], state["service_uid"])
    if state["returning"] == 0:
        check(idle_api(cluster, state, state["pending"]["slot"], progress))
    del state["returning"], state["pending"]
    save()


def scale_down_candidate(cluster: Cluster, slot: str, *, fence: bool = False):
    deployment = name(slot)
    row = cluster.call(
        "get",
        "deployment",
        deployment,
        "--ignore-not-found",
        "-o",
        "json",
        timeout=5,
    )
    if row is None or (row["spec"]["replicas"] == 0 and not fence):
        return
    set_api_replicas(cluster, slot, row, 0)


def set_api_replicas(
    cluster: Cluster, slot: str, row: Mapping[str, Any], replicas: int
):
    changes = [
        {
            "op": "test",
            "path": f"/spec/selector/matchLabels/{SLOT}",
            "value": slot,
        },
        {"op": "replace", "path": "/spec/replicas", "value": replicas},
    ]
    patch = guarded_patch(
        row["metadata"], changes, fence=replicas == row["spec"]["replicas"]
    )
    cluster.call(
        "patch",
        "deployment",
        name(slot),
        "--type=json",
        "-p",
        json.dumps(patch),
        timeout=5,
    )


def warm_rollback_target(cluster: Cluster, state: dict[str, Any]):
    active = state["active"]
    slot = active["slot"]
    pending = state["pending"]
    service = cluster.service(state["service_uid"], timeout=5)
    routed = service["spec"]["selector"][SLOT]
    check(routed in {slot, pending["slot"]})
    deployment = cluster.get("deployment", name(slot), timeout=5)
    replicas = deployment["spec"]["replicas"]
    if replicas and routed == slot:
        return
    # Manual recovery can wait for a cold start before it fences the route.
    cluster.deadline += MAX_ROLLOUT_WAIT + ROLLOUT_TIMEOUT_MARGIN
    if not replicas:
        set_api_replicas(cluster, slot, deployment, 1)
    wait_for_api(cluster, active)


def idle_api(
    cluster: Cluster,
    state: dict[str, Any],
    slot: str,
    progress: refresh_status.Progress,
    *,
    wait: bool = True,
):
    # A queued forward patch must be fenced before idling its target.
    try:
        active = state["active"]["slot"]
        service = cluster.service(state["service_uid"], timeout=5)
        check(slot != active and service["spec"]["selector"][SLOT] == active)
        if "returning" in state:
            scale_down_candidate(cluster, slot, fence=True)
        else:
            scale_down_candidate(cluster, slot)
        if wait:
            wait_for_pod_drain(cluster, slot)
    except (
        KeyError,
        OSError,
        TypeError,
        ValueError,
        subprocess.SubprocessError,
    ) as error:
        detail = type(error).__name__
        print(f"k3s_refresh_idle_api_failed {detail}", file=sys.stderr)
        progress.idle_api = "failed"
        progress.candidate_scale_down_error = detail
        return False
    if progress.idle_api == "skipped":
        progress.idle_api = "ok"
    return True


def wait_for_pod_drain(cluster: Cluster, slot: str):
    # Terminating Pods retain requests until they exit.
    while any(
        pod.get("status", {}).get("phase") in {"Pending", "Running", "Unknown"}
        for pod in cluster.pods(slot)
    ):
        time.sleep(remaining(cluster.deadline, 0.5))


def retain_candidate(
    cluster: Cluster,
    state: dict[str, Any],
    save: Callable[[], None],
    seed_index: str,
    progress: refresh_status.Progress,
    *,
    route_unchanged: bool = False,
):
    pending, active = state["pending"], state["active"]
    slot = pending["slot"]
    retirable = catalog_index_name(pending) not in {
        seed_index,
        catalog_index_name(active),
    }
    if retirable:
        check(slot not in {"seed", active["slot"]})
    try:
        cluster.verify_route(active, state["service_uid"])
    except BaseException:
        if route_unchanged and retirable:
            idle_api(cluster, state, slot, progress)
        raise
    if retirable:
        state["previous"] = {**pending, "idle_retry": True}
        # This slot is kept for retirement. It never passed promotion.
        state["previous_unserved"] = True
    del state["pending"]
    # Save before scaling so interruption still leaves a retirement record.
    save()
    if retirable and idle_api(cluster, state, slot, progress):
        state["previous"] = pending
        save()


def retired_slot(cfg: Mapping[str, Any], state: dict[str, Any]):
    """Name the slot that the next candidate replaces, but never the seed."""
    previous = state.get("previous")
    if (
        not previous
        or previous["slot"] == "seed"
        or catalog_index_name(previous) == catalog_index_name(cfg["seed"])
    ):
        return None
    return previous["slot"]


def retire(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    root: Path,
    progress: refresh_status.Progress,
):
    if (slot := retired_slot(cfg, state)) is None:
        return
    previous, active = state["previous"], state["active"]
    index = catalog_index_name(previous)
    check(slot != active["slot"] and index != catalog_index_name(active))
    cluster.verify_route(active, state["service_uid"])
    prior = progress.idle_api
    if previous.get("idle_retry"):
        # Keep cleanup marked failed until foreground deletion verifies drain.
        progress.idle_api = "failed"
        idle_api(cluster, state, slot, progress, wait=False)
    old = name(slot)
    cluster.call(
        "delete",
        "deployment",
        old,
        "--ignore-not-found",
        "--cascade=foreground",
        "-o",
        "name",
        kubectl_timeout_margin=ROLLOUT_TIMEOUT_MARGIN,
    )
    check(not cluster.pods(slot))
    if previous.get("idle_retry"):
        # The deleted slot holds no requests, even if its scale retry failed.
        progress.idle_api = "failed" if prior == "failed" else "ok"
    for kind in ("configmap", "secret"):
        # Waiting would read the object, and this user may not read Secrets.
        cluster.call("delete", kind, old, "--ignore-not-found", "--wait=false")
    client = admin(
        cluster, cfg, cluster.peer("opensearch-search"), retired_index=index
    )
    access.remove_user(client, index)
    status, _ = client.request("DELETE", "/" + index)
    check(status in {200, 404})
    work = root / slot
    if work.exists():
        shutil.rmtree(work)


def prepare(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    save: Callable[[], None],
    schedule: RefreshWindow,
    progress: refresh_status.Progress,
):
    try:
        progress.stage = "certificates"
        client, tls_report = check_refresh_tls(cluster, cfg)
        result = prepare_catalog(
            cluster, cfg, state, save, schedule, progress, client
        )
    except capacity.SchedulerCapacityError:
        raise
    except Exception as error:
        if time.monotonic() >= cluster.deadline:
            raise RefreshDeferredError("prepare_deadline") from error
        raise
    if (
        time.monotonic() >= cluster.deadline
        or datetime.now(timezone.utc) >= schedule.prepare_end
    ):
        raise RefreshDeferredError("prepare_deadline")
    if tls_report["findings"]:
        result["certificates"] = tls_report["findings"]
    return result


def disk_space(
    root: Path, active: Mapping[str, Any], client: OpenSearchClient
):
    page = "docs/guide/operations/nightly-refresh.md#make-room-on-the-disk"
    index = catalog_index_name(active)
    try:
        status, data = client.request("GET", f"/{index}/_stats/store")
        if status != 200 or data is None:
            raise ValueError
        check(data["_shards"]["failed"] == 0)
        store = data["indices"][index]["primaries"]["store"]["size_in_bytes"]
        check(type(store) is int and store > 0)
        bundle = Path(active["bundle_path"])
        size = sum(file.stat().st_size for file in bundle.iterdir())
        check(size > 0)
        missing = 2 * (size + store) - shutil.disk_usage(root).free
    except (OSError, ValueError, KeyError, TypeError):
        return f"Check the catalog and index sizes. See Make room ({page})."
    if missing > 0:
        return f"Need {missing} bytes more. Make room ({page})."
    return None


def prepare_catalog(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    save: Callable[[], None],
    schedule: RefreshWindow,
    progress: refresh_status.Progress,
    client: OpenSearchClient,
):
    progress.stage = "verify_active"
    active = state["active"]
    revision = source_identity.require_clean_revision(Path.cwd())
    check(active["revision"] == revision)
    cluster.verify_route(active, state["service_uid"])
    baseline = Baseline(Path(active["bundle_path"]), active["manifest"])
    bundle = baseline.catalog
    current = chunks.embedding_identity(cfg["embedding"])
    if bundle.embedding_identity not in (None, current):
        return {
            "status": "paused",
            "reason": "catalog_embedding_identity_changed",
        }
    progress.stage = "disk_space"
    if problem := disk_space(Path(cfg["root"]), active, client):
        return {
            "status": "failed",
            "reason": "refresh_space",
            "next_step": problem,
        }
    progress.stage = "scheduler_capacity"
    generation = uuid4().hex[:16]
    spec, headroom = capacity.refresh_capacity(
        cluster,
        NAMESPACE,
        name(active["slot"]),
        name(generation),
        retired_slot(cfg, state),
    )
    state["day"] = schedule.prepare_end.date().isoformat()
    save()
    cache = Path(cfg["root"]) / "cache"
    progress.stage = "sync_source"
    with reader.reading(cluster, cfg, active) as read_files:
        report = sync.sync(
            CatalogTarget(cache, RECIPE_VERSION, current),
            baseline=baseline,
            selection=profiles.ProfileSelection(
                carry_profiles=True, read_files=read_files
            ),
            settings=options.SyncPolicy(
                force=True, retry_source=True, outer_deadline=cluster.deadline
            ),
        )
    progress.files = report["resource_profiles"].get("files")
    checks = report["source_count_checks"]
    [*_, last] = checks
    progress.oversized_record_ids = last.get("oversized_record_ids")
    remaining(cluster.deadline, 1)
    result = difference.review(
        cluster, cfg, spec, report["diff"], bundle, checks
    )
    if result["status"] == "unchanged":
        return {**result, "fetched_at": report["fetched_at"]}
    if result["status"] != "changed":
        return result
    # A manual restart must not silently promote the rejected bundle either.
    if report["bundle_id"] == state.get("rejected"):
        return {"status": "paused", "reason": "catalog_rejected"}
    progress.stage = "scheduler_capacity"
    progress.capacity = capacity.capacity_counts(headroom)
    if headroom["reasons"]:
        raise RefreshDeferredError("scheduler_capacity")
    progress.stage = "prepare_candidate"
    candidate = candidate_release(cache, report, revision, generation)
    build_candidate(cluster, cfg, state, save, candidate, progress, spec)
    return {
        "diff": result["diff"],
        "bundle_id": candidate["bundle_id"],
        "reused_documents": candidate["reused_documents"],
        "over_reuse_limit": candidate["over_reuse_limit"],
    }


def candidate_release(
    cache: Path, report: Mapping[str, Any], revision: str, generation: str
):
    candidate = {
        **build_inputs.candidate(report, revision),
        "fetched_at": report["fetched_at"],
        "generation": generation,
        "slot": generation,
    }
    folder = cache / "bundles" / ("sha256-" + candidate["bundle_id"])
    check(Path(candidate["bundle_path"]) == folder)
    return candidate


def build_candidate(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    save: Callable[[], None],
    candidate: dict[str, Any],
    progress: refresh_status.Progress,
    spec: dict[str, Any],
):
    active = state["active"]
    check(candidate["slot"] != active["slot"])
    seed_index = catalog_index_name(cfg["seed"])
    check(
        catalog_index_name(candidate)
        not in {seed_index, catalog_index_name(active)}
    )
    claim = cfg["cache_claim"]
    spec = candidate_spec(spec, claim, candidate)
    root = Path(cfg["root"])
    progress.stage = "retire_previous"
    retire(cluster, cfg, state, root, progress)
    remaining(cluster.deadline, 1)
    progress.stage = "stage_candidate"
    state.update(previous=None, pending=candidate)
    state.pop("previous_unserved", None)
    save()
    work = root / candidate["slot"]
    work.mkdir(mode=0o700, exist_ok=False)
    binding, password = stage(cluster, cfg, active, candidate, work)
    progress.stage = "deploy_candidate"
    deploy(cluster, claim, active, candidate, binding, password, spec=spec)
    progress.stage = "candidate_readiness"
    wait_for_api(cluster, candidate)


def wait_for_api(cluster: Cluster, release: Mapping[str, Any]):
    cluster.call(
        "rollout",
        "status",
        "deployment/" + name(release["slot"]),
        timeout=MAX_ROLLOUT_WAIT + ROLLOUT_TIMEOUT_MARGIN,
        kubectl_timeout_margin=ROLLOUT_TIMEOUT_MARGIN,
    )
    cluster.probe(cluster.target(release)[1], release)


def promote(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    save: Callable[[], None],
    service: Mapping[str, Any],
    deadline: float,
    progress: refresh_status.Progress,
):
    active, candidate = state["active"], state["pending"]
    cluster.deadline = deadline - ROLLBACK_RESERVE
    before = state.copy()
    try:
        progress.stage = "switch_route"
        cluster.switch(service, active["slot"], candidate["slot"])
        progress.stage = "verify_route"
        cluster.verify_route(candidate, state["service_uid"])
        progress.stage = "commit"
        state.update(active=state.pop("pending"), previous=active)
        if "returning" in state:
            del state["returning"]
            state["rejected"] = active["bundle_id"]
        else:
            state.pop("rejected", None)
        try:
            save()
        except OSError:
            save()
    except BaseException:
        # A directory sync can fail after a rename. For a regular refresh,
        # keep the verified route. For a return, restore the original
        # route and journal together, including the standby's replica count.
        if progress.stage == "commit":
            if "returning" not in before:
                raise
            state.clear()
            state.update(before)
        failed_stage, progress.stage = progress.stage, "recover"
        cluster.deadline = deadline
        recover(
            cluster, state, save, catalog_index_name(cfg["seed"]), progress
        )
        progress.stage = failed_stage
        raise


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
            retain_candidate(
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


def _read_state(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    fd: int,
    *,
    rollback: bool = False,
):
    try:
        return read_record(fd)
    except FileNotFoundError:
        check(not rollback)
        return {
            "active": {**cfg["seed"], "slot": "seed"},
            "service_uid": cluster.get("service", API)["metadata"]["uid"],
        }


def check_refresh_tls(cluster: Cluster, cfg: Mapping[str, Any]):
    """Check the local CA bundle and the index's presented certificates."""
    ca_pem = opensearch_tls.read_bounded(Path(cfg["ca"]), MAX_CA_BYTES)
    client = admin(
        cluster, cfg, cluster.peer("opensearch-search"), ca_pem=ca_pem
    )
    report = certificate_check.inspect_refresh(
        ca_pem, client.peer_certificates
    )
    if report["status"] == "blocked":
        raise certificate_check.CertificateRefusalError(report)
    return client, report


def verify_index(client: OpenSearchClient, release: Mapping[str, Any]):
    status, _ = client.request(
        "GET", f"/{catalog_index_name(release)}/_mapping"
    )
    check(status == 200)


def run_preflight(cfg: Mapping[str, Any], progress: refresh_status.Progress):
    """Verify refresh TLS, the routed API and index mapping read-only."""
    progress.stage = "initialize"
    reader.limits(cfg)
    with private_io.locked_directory(Path(cfg["root"])) as fd:
        cluster = Cluster(cfg, time.monotonic() + 120)
        progress.stage = "certificates"
        client, report = check_refresh_tls(cluster, cfg)
        progress.stage = "verify_active"
        state = _read_state(cluster, cfg, fd)
        require_clear_journal(state)
        active = state["active"]
        cluster.verify_route(active, state["service_uid"])
        progress.stage = "verify_refresh_ca"
        index = catalog_index_name(active)
        verify_index(client, active)
        day = active.get("catalog_day")
        return {
            **report,
            "live": {
                "slot": active["slot"],
                "revision": active["revision"],
                "catalog_day": date.fromisoformat(day).isoformat()
                if day
                else None,
                "index": index,
            },
            "last_refresh": refresh_status.last_refresh(),
        }


def previous_target(
    cluster: Cluster, cfg: Mapping[str, Any], state: dict[str, Any]
):
    previous = state["previous"]
    slot = previous["slot"]
    check(slot != state["active"]["slot"])
    check(slot == "seed" or re.fullmatch(GENERATION, slot))
    check(previous.get("generation") == (None if slot == "seed" else slot))
    # A release may have changed the API since the last refresh.
    check(previous["revision"] == state["active"]["revision"])
    bundle = Baseline(Path(previous["bundle_path"]), previous["manifest"])
    check(bundle.catalog.bundle_id == previous["bundle_id"])
    client, _ = check_refresh_tls(cluster, cfg)
    verify_index(client, previous)
    row = cluster.get("deployment", name(slot))
    spec = row["spec"]
    check(spec["selector"]["matchLabels"][SLOT] == slot)
    check(spec["replicas"] in (0, 1))
    active = cluster.get("deployment", name(state["active"]["slot"]))
    check(withdrawal_list(spec) == withdrawal_list(active["spec"]))
    return row


def use_previous(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    save: Callable[[], None],
    progress: refresh_status.Progress,
):
    progress.stage = "verify_active"
    cluster.verify_route(state["active"], state["service_uid"])
    if "rejected" in state:
        return {"status": "already_restored"}
    progress.stage = "verify_previous"
    if not state.get("previous") or state.get("previous_unserved"):
        return {"status": "failed", "reason": "no_previous_catalog"}
    row = previous_target(cluster, cfg, state)
    previous = state["previous"]
    state.update(pending=previous, returning=row["spec"]["replicas"])
    try:
        save()
    except BaseException:
        # A directory fsync can fail after the pending file was replaced.
        del state["pending"], state["returning"]
        save()
        raise
    try:
        if not state["returning"]:
            cluster.deadline += MAX_ROLLOUT_WAIT + ROLLOUT_TIMEOUT_MARGIN
            set_api_replicas(cluster, previous["slot"], row, 1)
            wait_for_api(cluster, previous)
        else:
            cluster.probe(cluster.target(previous)[1], previous, retry=False)
        service = cluster.service(state["service_uid"])
    except BaseException:
        cluster.deadline = time.monotonic() + ROLLBACK_RESERVE
        undo_return(cluster, state, save, progress)
        raise
    deadline = time.monotonic() + VERIFY_RESERVE
    promote(cluster, cfg, state, save, service, deadline, progress)
    return {"status": "restored"}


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
        state = _read_state(cluster, cfg, fd, rollback=manual)
        if rollback:
            progress.stage = "recover"
            warm_rollback_target(cluster, state)
            recover(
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
        check(window(datetime.now(timezone.utc)) == schedule)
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
    if isinstance(error, (CatalogBuildError, SlotPendingError)):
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
