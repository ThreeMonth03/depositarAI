"""Run the existing catalog writer against the serving k3s release."""

import argparse
import base64
import json
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from ipaddress import IPv4Address
from pathlib import Path
from uuid import uuid4

from depositarai import private_io
from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.index_name import catalog_index
from depositarai.operations import refresh_policy
from depositarai.operations.catalog import (
    access,
    backend,
    chunks,
    projection,
    vectors,
)
from depositarai.operations.catalog.errors import CatalogBuildError
from depositarai.operations.catalog.transport import (
    MAX_CA_BYTES,
    OpenSearchClient,
)
from depositarai.operations.deployment import certificates, opensearch_tls
from depositarai.operations.deployment.refresh import difference
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh import status as refresh_status
from depositarai.operations.deployment.refresh.record import (
    API,
    MAX_BYTES,
    NAMESPACE,
    SLOT,
    STATE,
    read_record,
    start_on,
)
from depositarai.operations.deployment.release import capacity
from depositarai.operations.deployment.release.commands import kubectl_wait
from depositarai.operations.deployment.release.verify import (
    read_routed_version,
    version_matches,
)
from depositarai.operations.metadata_sync import sync
from depositarai.operations.metadata_sync.storage import CatalogTarget
from depositarai.operations.shared import source_identity
from depositarai.secrets import read_secret
from depositarai.serialization import strict_json
from depositarai.transport.http import HTTPRequest, UrllibTransport
from depositarai.transport.version import verify_ready

PREPARE_BUDGET = timedelta(minutes=65)
PROMOTE_AFTER, PROMOTE_BEFORE = timedelta(minutes=70), timedelta(minutes=75)
VERIFY_RESERVE = 120
ROLLBACK_RESERVE = 60
# The conversation API startup probe allows 60 failures at 10 s intervals.
MAX_ROLLOUT_WAIT = 600
ROLLOUT_TIMEOUT_MARGIN = 5
READINESS_RETRY_DELAY = 3


class RefreshDeferredError(Exception):
    """A phase ran out of time before the Service could be switched."""


class APIStatusError(ValueError):
    def __init__(self, status):
        super().__init__("k3s_refresh_api_status")
        self.http_status = status


@dataclass
class Progress:
    stage: str = "config"
    candidate_scale_down_error: str | None = None
    idle_api: str = "skipped"
    capacity: dict | None = None
    oversized_record_ids: list | None = None

    def details(self):
        return {
            name: value
            for name, value in vars(self).items()
            if value and name != "stage"
        }


@dataclass(frozen=True)
class RefreshWindow:
    prepare_end: datetime
    promote_start: datetime
    promote_end: datetime


def check(condition):
    if not condition:
        raise ValueError("k3s_refresh_verification_failed")


def window(now):
    start = start_on(now)
    if not start <= now < start + timedelta(minutes=2):
        return None
    return RefreshWindow(
        start + PREPARE_BUDGET, start + PROMOTE_AFTER, start + PROMOTE_BEFORE
    )


def wait_for_promotion(schedule, deadline):
    now = datetime.now(timezone.utc)
    delay = (schedule.promote_start - now).total_seconds()
    if time.monotonic() + max(0, delay) >= deadline - VERIFY_RESERVE:
        raise RefreshDeferredError("promotion_window_missed")
    if delay > 0:
        time.sleep(delay)


def promotion_deadline(schedule, deadline):
    now = datetime.now(timezone.utc)
    tick = time.monotonic()
    wall_seconds = (schedule.promote_end - now).total_seconds()
    deadline = min(deadline, tick + wall_seconds)
    if not (
        schedule.promote_start <= now and tick < deadline - VERIFY_RESERVE
    ):
        raise RefreshDeferredError("promotion_window_missed")
    return deadline


def remaining(deadline, limit):
    seconds = min(deadline - time.monotonic(), limit)
    if seconds <= 0:
        raise TimeoutError("k3s_refresh_deadline")
    return seconds


def name(slot):
    return API if slot == "seed" else f"{API}-{slot}"


def release_index(release):
    return catalog_index(release["bundle_id"], release.get("generation"))


def version_fields(release):
    return {
        "revision": release["revision"],
        "catalog_manifest_sha256": release["manifest"],
    }


class Cluster:
    def __init__(self, config, deadline):
        self.prefix = [
            "kubectl",
            "--kubeconfig",
            config["kubeconfig"],
            "--namespace",
            NAMESPACE,
        ]
        self.key = read_secret(Path(config["api_key"]))
        self.deadline = deadline

    def call(self, *args, body=None, timeout=35, kubectl_timeout_margin=None):
        command = self.prefix + list(args)
        seconds = remaining(self.deadline, timeout)
        if kubectl_timeout_margin is not None:
            try:
                wait, seconds = kubectl_wait(seconds, kubectl_timeout_margin)
            except TimeoutError:
                raise TimeoutError("k3s_refresh_deadline") from None
            command.append(wait)
        try:
            run = subprocess.run(
                command,
                input=None
                if body is None
                else json.dumps(body).encode("utf-8"),
                capture_output=True,
                timeout=seconds,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as error:
            if args[:2] == ("rollout", "status"):
                vars(error)["kubectl_subcommand"] = "rollout status"
            elif args and args[0] in {"create", "delete", "get", "patch"}:
                vars(error)["kubectl_subcommand"] = args[0]
            raise
        if args[-2:] != ("-o", "json"):
            return None
        if "--ignore-not-found" in args and not run.stdout.strip():
            return None
        return strict_json(run.stdout)

    def get(self, kind, *args, timeout=35) -> dict:
        value = self.call("get", kind, *args, "-o", "json", timeout=timeout)
        if not isinstance(value, dict):
            raise ValueError("k3s_refresh_resource_response_invalid")
        return value

    def service(self, uid, *, timeout=35):
        service = self.get("service", API, timeout=timeout)
        check(service["metadata"]["uid"] == uid)
        return service

    def endpoints(self, service):
        slices = self.get(
            "endpointslices", "-l", "kubernetes.io/service-name=" + service
        )["items"]
        return [
            (endpoint["targetRef"]["uid"], str(IPv4Address(address)))
            for item in slices
            for endpoint in item["endpoints"]
            if endpoint["conditions"]["ready"] is True
            and not endpoint["conditions"].get("terminating")
            for address in endpoint["addresses"]
        ]

    def peer(self, service):
        [(_uid, peer)] = self.endpoints(service)
        return peer

    def probe(self, peer, release, *, retry=True):
        while True:
            check(version_matches(self.version(peer), version_fields(release)))
            try:
                ready = self.api_get(peer, "/readyz")
            except (APIStatusError, TimeoutError) as error:
                if not retry or (
                    isinstance(error, APIStatusError)
                    and error.http_status != 503
                ):
                    raise
                time.sleep(remaining(self.deadline, READINESS_RETRY_DELAY))
            else:
                verify_ready(ready, release["documents"])
                remaining(self.deadline, 1)
                return

    def version(self, peer):
        return self.api_get(peer, "/v1/version")

    def api_get(self, peer, path):
        origin = f"http://{IPv4Address(peer)}:8000"
        headers = (
            ("Content-Type", "application/json"),
            ("Authorization", "Bearer " + self.key),
        )
        url = origin + path
        response = UrllibTransport().send(
            HTTPRequest("GET", url, headers),
            timeout=remaining(self.deadline, 30),
            max_bytes=2 * 1024**2,
        )
        check(response.url == url)
        if response.status != 200:
            raise APIStatusError(response.status)
        return strict_json(response.body)

    def target(self, release):
        items = self.pods(release["slot"])
        pods = [
            pod
            for pod in items
            if not pod["metadata"].get("deletionTimestamp")
        ]
        check(len(pods) == 1)
        pod = pods[0]
        check(
            any(
                c["type"] == "Ready" and c["status"] == "True"
                for c in pod["status"]["conditions"]
            )
        )
        return pod["metadata"]["uid"], pod["status"]["podIP"]

    def pods(self, slot):
        return self.get("pods", "-l", f"{SLOT}={slot}")["items"]

    def verify_route(self, release, uid):
        target = self.target(release)
        while True:
            service = self.service(uid)
            check(service["spec"]["selector"][SLOT] == release["slot"])
            if self.endpoints(API) == [target]:
                try:
                    # Recheck the selector and endpoints on each routed try.
                    self.probe_routed(service["spec"]["clusterIP"], release)
                except (HTTPException, OSError, ValueError):
                    pass
                else:
                    service = self.service(uid)
                    check(service["spec"]["selector"][SLOT] == release["slot"])
                    remaining(self.deadline, 1)
                    return
            time.sleep(remaining(self.deadline, 0.5))

    def probe_routed(self, address, release):
        peer = str(IPv4Address(address))
        version = read_routed_version(
            peer, self.key, remaining(self.deadline, 30)
        )
        check(version_matches(version, version_fields(release)))
        verify_ready(self.api_get(peer, "/readyz"), release["documents"])

    def switch(self, service, old, new, *, timeout=35):
        check(service["spec"]["selector"][SLOT] == old)
        meta = service["metadata"]
        patch = [
            {"op": "test", "path": "/metadata/uid", "value": meta["uid"]},
            {
                "op": "test",
                "path": "/metadata/resourceVersion",
                "value": meta["resourceVersion"],
            },
            {"op": "test", "path": "/spec/selector/" + SLOT, "value": old},
            {"op": "replace", "path": "/spec/selector/" + SLOT, "value": new},
        ]
        annotations = dict(meta.get("annotations", {}))
        annotations["depositar.ai/catalog-switch"] = uuid4().hex
        patch.append(
            {
                "op": "add",
                "path": "/metadata/annotations",
                "value": annotations,
            }
        )
        self.call(
            "patch",
            "service",
            API,
            "--type=json",
            "-p",
            json.dumps(patch),
            timeout=timeout,
        )

    def create(self, kind, object_name, **fields):
        self.call(
            "create",
            "-f",
            "-",
            "-o",
            "json",
            body={
                "apiVersion": "apps/v1" if kind == "Deployment" else "v1",
                "kind": kind,
                "metadata": {"name": object_name},
                **fields,
            },
        )


def stage(cluster, cfg, active, candidate, bundle, work):
    peer = cluster.peer("opensearch-search")
    embedding_peer = cluster.peer("filtered-embedding")
    # A tag can move, so vectors come only from an image with a fixed digest.
    [model] = cluster.get("deployment", "filtered-embedding")["spec"][
        "template"
    ]["spec"]["containers"]
    check("@sha256:" in model["image"])
    service = {
        "active": active,
        "index_peer": peer,
        "embedding_peer": embedding_peer,
        "revision": candidate["revision"],
        "project": "opensearch-search",
        "bundle": str(bundle),
        "manifest_sha256": candidate["manifest"],
        "state": str(work),
        "password": cfg["admin_password"],
        "ca": cfg["ca"],
        "embedding": cfg["embedding"],
        "document_count": candidate["documents"],
        "vector_chunk_count": candidate["chunks"],
        "known_id": candidate["known_id"],
    }
    context = backend.service_context(
        service, expected_recipe_version=RECIPE_VERSION
    )
    context["generation"] = candidate["generation"]
    result = vectors.build(context, outer_deadline=cluster.deadline)
    if result["status"] == "checkpoint":
        # The existing-service writer checkpoints when another batch
        # cannot fit within its time budget.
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
    status, _ = projection.request(
        client,
        "POST",
        f"/{release_index(active)}/_search",
        {"size": 0},
        username=proof["binding"]["username"],
        password=password,
    )
    check(status == 403)
    return proof["binding"], password


def admin(cluster, cfg, peer, *, ca_pem=None, **options):
    return OpenSearchClient(
        peer,
        Path(cfg["ca"]).read_bytes() if ca_pem is None else ca_pem,
        read_secret(Path(cfg["admin_password"])),
        deadline=cluster.deadline,
        **options,
    )


def candidate_spec(spec, claim, candidate):
    new = name(candidate["slot"])
    spec["replicas"] = 1
    spec["selector"]["matchLabels"][SLOT] = candidate["slot"]
    pod = spec["template"]
    pod["metadata"]["labels"][SLOT] = candidate["slot"]
    mount = "sha256-" + candidate["bundle_id"]
    [api] = pod["spec"]["containers"]
    for entry in api["env"]:
        if entry["name"] == "SEARCH_API_BUNDLE_PATH":
            entry["value"] = "/catalog/" + mount
        elif entry["name"] == "SEARCH_API_MANIFEST_SHA256":
            entry["value"] = candidate["manifest"]
    for item in api["volumeMounts"]:
        if item["name"] == "catalog-bundle":
            item.update(
                mountPath="/catalog/" + mount, subPath="bundles/" + mount
            )
    volumes = {volume["name"]: volume for volume in pod["spec"]["volumes"]}
    volumes["catalog-bundle"]["persistentVolumeClaim"]["claimName"] = claim
    volumes["query-binding"]["configMap"]["name"] = new
    volumes["query-credentials"]["secret"]["secretName"] = new
    return spec


def deploy(cluster, claim, active, candidate, binding, password, *, spec=None):
    new = name(candidate["slot"])
    if spec is None:
        spec = cluster.get("deployment", name(active["slot"]))["spec"]
        spec = candidate_spec(spec, claim, candidate)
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


def recover(cluster, state, save, seed_index, progress):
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
    retain_candidate(cluster, state, save, seed_index, progress)


def scale_down_candidate(cluster, slot):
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
    if row is None or row["spec"]["replicas"] == 0:
        return
    set_api_replicas(cluster, slot, row, 0)


def set_api_replicas(cluster, slot, row, replicas):
    patch = [
        {
            "op": "test",
            "path": "/metadata/uid",
            "value": row["metadata"]["uid"],
        },
        {
            "op": "test",
            "path": f"/spec/selector/matchLabels/{SLOT}",
            "value": slot,
        },
        {"op": "replace", "path": "/spec/replicas", "value": replicas},
    ]
    cluster.call(
        "patch",
        "deployment",
        name(slot),
        "--type=json",
        "-p",
        json.dumps(patch),
        timeout=5,
    )


def warm_rollback_target(cluster, state):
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


def idle_api(cluster, state, slot, progress, *, wait=True):
    # A queued forward patch must be fenced before idling its target.
    try:
        active = state["active"]["slot"]
        service = cluster.service(state["service_uid"], timeout=5)
        check(slot != active and service["spec"]["selector"][SLOT] == active)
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


def wait_for_pod_drain(cluster, slot):
    # Terminating Pods retain requests until they exit.
    while any(
        pod.get("status", {}).get("phase") in {"Pending", "Running", "Unknown"}
        for pod in cluster.pods(slot)
    ):
        time.sleep(remaining(cluster.deadline, 0.5))


def retain_candidate(
    cluster, state, save, seed_index, progress, *, route_unchanged=False
):
    pending, active = state["pending"], state["active"]
    slot = pending["slot"]
    retirable = release_index(pending) not in {
        seed_index,
        release_index(active),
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
    del state["pending"]
    # Save before scaling so interruption still leaves a retirement record.
    save()
    if retirable and idle_api(cluster, state, slot, progress):
        state["previous"] = pending
        save()


def retire(cluster, cfg, state, root, progress):
    previous, active = state.get("previous"), state["active"]
    if not previous or previous["slot"] == "seed":
        return
    index = release_index(previous)
    if index == release_index(cfg["seed"]):
        return
    check(
        previous["slot"] != active["slot"] and index != release_index(active)
    )
    cluster.verify_route(active, state["service_uid"])
    slot = previous["slot"]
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


def prepare(cluster, cfg, state, save, schedule, progress):
    try:
        progress.stage = "certificates"
        _, tls_report = check_refresh_tls(cluster, cfg)
        revision = source_identity.require_clean_revision(Path.cwd())
        result = prepare_catalog(
            cluster, cfg, state, save, revision, schedule, progress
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


def prepare_catalog(cluster, cfg, state, save, revision, schedule, progress):
    progress.stage = "verify_active"
    active = state["active"]
    check(active["revision"] == revision)
    cluster.verify_route(active, state["service_uid"])
    bundle = CatalogBundle.load(
        Path(active["bundle_path"]),
        expected_manifest_sha256=active["manifest"],
    )
    current = chunks.embedding_identity(cfg["embedding"])
    if bundle.embedding_identity not in (None, current):
        return {
            "status": "paused",
            "reason": "catalog_embedding_identity_changed",
        }
    progress.stage = "scheduler_capacity"
    generation = uuid4().hex[:16]
    spec, headroom = capacity.refresh_capacity(
        cluster, NAMESPACE, name(active["slot"]), name(generation)
    )
    state["day"] = schedule.prepare_end.date().isoformat()
    save()
    cache = Path(cfg["root"]) / "cache"
    progress.stage = "sync_source"
    report = sync.sync(
        CatalogTarget(cache, RECIPE_VERSION, current),
        baseline=(active["bundle_path"], active["manifest"]),
        force=True,
        carry_profiles=True,
        retry_source=True,
        outer_deadline=cluster.deadline,
    )
    [*_, last] = report["source_count_checks"]
    progress.oversized_record_ids = last.get("oversized_record_ids")
    remaining(cluster.deadline, 1)
    result = difference.review(cluster, cfg, spec, report["diff"], bundle)
    if result["status"] != "changed":
        return result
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


def candidate_release(cache, report, revision, generation):
    bundle_path = Path(report["bundle_path"])
    bundle = CatalogBundle.load(
        bundle_path,
        expected_manifest_sha256=report["manifest_sha256"],
        expected_recipe_version=RECIPE_VERSION,
    )
    candidate = {
        "bundle_id": bundle.bundle_id,
        "generation": generation,
        "manifest": bundle.manifest_sha256,
        "bundle_path": str(bundle_path),
        "revision": revision,
        "slot": generation,
        "documents": len(bundle.documents),
        "chunks": sum(
            len(chunks.split(row["content"])) for row in bundle.documents
        ),
        "known_id": bundle.documents[0]["dataset_id"],
    }
    check(bundle_path == cache / "bundles" / ("sha256-" + bundle.bundle_id))
    return candidate


def build_candidate(cluster, cfg, state, save, candidate, progress, spec):
    active = state["active"]
    check(candidate["slot"] != active["slot"])
    seed_index = release_index(cfg["seed"])
    check(release_index(candidate) not in {seed_index, release_index(active)})
    claim = cfg["cache_claim"]
    spec = candidate_spec(spec, claim, candidate)
    root = Path(cfg["root"])
    progress.stage = "retire_previous"
    retire(cluster, cfg, state, root, progress)
    remaining(cluster.deadline, 1)
    progress.stage = "stage_candidate"
    state.update(previous=None, pending=candidate)
    save()
    work = root / candidate["slot"]
    work.mkdir(mode=0o700, exist_ok=False)
    binding, password = stage(
        cluster, cfg, active, candidate, Path(candidate["bundle_path"]), work
    )
    progress.stage = "deploy_candidate"
    deploy(cluster, claim, active, candidate, binding, password, spec=spec)
    progress.stage = "candidate_readiness"
    wait_for_api(cluster, candidate)


def wait_for_api(cluster, release):
    cluster.call(
        "rollout",
        "status",
        "deployment/" + name(release["slot"]),
        timeout=MAX_ROLLOUT_WAIT + ROLLOUT_TIMEOUT_MARGIN,
        kubectl_timeout_margin=ROLLOUT_TIMEOUT_MARGIN,
    )
    cluster.probe(cluster.target(release)[1], release)


def promote(cluster, cfg, state, save, service, deadline, progress):
    active, candidate = state["active"], state["pending"]
    cluster.deadline = deadline - ROLLBACK_RESERVE
    try:
        progress.stage = "switch_route"
        cluster.switch(service, active["slot"], candidate["slot"])
        progress.stage = "verify_route"
        cluster.verify_route(candidate, state["service_uid"])
        progress.stage = "commit"
        state.update(active=state.pop("pending"), previous=active)
        try:
            save()
        except BaseException:
            state.update(active=active, pending=candidate, previous=None)
            raise
    except BaseException:
        failed_stage, progress.stage = progress.stage, "recover"
        cluster.deadline = deadline
        recover(cluster, state, save, release_index(cfg["seed"]), progress)
        progress.stage = failed_stage
        raise


def refresh_once(cluster, cfg, state, save, schedule, deadline, progress):
    try:
        result = prepare(cluster, cfg, state, save, schedule, progress)
        if "pending" not in state:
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
                release_index(cfg["seed"]),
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


def _read_state(cluster, cfg, fd, *, rollback=False):
    try:
        return read_record(fd)
    except FileNotFoundError:
        check(not rollback)
        return {
            "active": {**cfg["seed"], "slot": "seed"},
            "service_uid": cluster.get("service", API)["metadata"]["uid"],
        }


def check_refresh_tls(cluster, cfg):
    """Check the local CA bundle and the index's presented certificates."""
    ca_pem = opensearch_tls.read_bounded(Path(cfg["ca"]), MAX_CA_BYTES)
    client = admin(
        cluster, cfg, cluster.peer("opensearch-search"), ca_pem=ca_pem
    )
    report = certificates.inspect_refresh(ca_pem, client.peer_certificates)
    if report["status"] == "blocked":
        raise certificates.CertificateRefusalError(report)
    return client, report


def run_preflight(cfg, progress):
    """Verify refresh TLS, the routed API and index mapping read-only."""
    progress.stage = "initialize"
    with private_io.locked_directory(Path(cfg["root"])) as fd:
        cluster = Cluster(cfg, time.monotonic() + 120)
        progress.stage = "certificates"
        client, report = check_refresh_tls(cluster, cfg)
        progress.stage = "verify_active"
        state = _read_state(cluster, cfg, fd)
        check("pending" not in state)
        active = state["active"]
        cluster.verify_route(active, state["service_uid"])
        progress.stage = "verify_refresh_ca"
        status, _ = client.request("GET", f"/{release_index(active)}/_mapping")
        check(status == 200)
        return report


def run(cfg, *, rollback=False, progress=None):
    progress = Progress() if progress is None else progress
    progress.stage = "initialize"
    root = Path(cfg["root"])
    started = time.monotonic()
    now = datetime.now(timezone.utc)
    schedule = None if rollback else window(now)
    if not rollback and schedule is None:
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
        state = _read_state(cluster, cfg, fd, rollback=rollback)
        if schedule is None:
            progress.stage = "recover"
            warm_rollback_target(cluster, state)
            recover(cluster, state, save, release_index(cfg["seed"]), progress)
            return {"status": "rolled_back"}
        check("pending" not in state)
        if state.get("day") == now.date().isoformat():
            return {"status": "skipped", "reason": "already_started"}
        check(window(datetime.now(timezone.utc)) == schedule)
        deadline = started + (schedule.promote_end - now).total_seconds()
        return refresh_once(
            cluster, cfg, state, save, schedule, deadline, progress
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rollback", action="store_true")
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--scheduled", action="store_true")
    args = parser.parse_args(argv)
    progress = Progress()
    exit_code = 0
    try:
        config = strict_json(args.config.read_bytes())
        if args.preflight:
            result = run_preflight(config, progress)
        else:
            result = run(config, rollback=args.rollback, progress=progress)
    except (
        certificates.CertificateRefusalError,
        capacity.SchedulerCapacityError,
    ) as error:
        result = error.report
        exit_code = 1
    except BlockingIOError:
        result = refresh_policy.skipped()
        exit_code = int(args.preflight)
    except Exception as error:  # noqa: BLE001
        # The CLI reports unexpected failures with a fixed result schema.
        result = {
            "status": "failed",
            "reason": "k3s_refresh_blocked",
            "stage": progress.stage,
            "exception": type(error).__name__,
            **sync.known_failure_diagnostic(error),
        }
        if isinstance(error, CatalogBuildError):
            result["error_code"] = str(error)
        if isinstance(error, APIStatusError):
            result["http_status"] = error.http_status
        if subcommand := getattr(error, "kubectl_subcommand", None):
            result["kubectl_subcommand"] = subcommand
        exit_code = 1
    result = {**result, **refresh_policy.next_step(result)}
    if not args.preflight:
        result = {**result, **progress.details()}
    if args.scheduled:
        result = refresh_status.record(result)
    print(json.dumps(result), flush=True)
    refresh_export.write(args.config, result)
    return exit_code or int(result["status"] in {"failed", "paused"})
