"""Run the existing catalog writer against the serving k3s release."""

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from uuid import uuid4

from search.catalog import embedding
from search.catalog.bundle import CatalogBundle
from search.catalog.index_name import catalog_index
from search.operations import refresh
from search.operations.catalog import (
    access,
    backend,
    chunks,
    projection,
    vectors,
)
from search.operations.catalog.transport import OpenSearchClient
from search.operations.metadata import sync
from search.operations.shared import private_io, source_identity
from search.secrets import read_secret
from search.serialization import strict_json
from search.transport.http import UrllibTransport
from search.transport.version import verify_ready

NAMESPACE = "depositarai-shadow"
API = "conversation-api"
SLOT = "depositarai-catalog-slot"
STATE = "refresh.json"
VERIFY_RESERVE = 120
ROLLBACK_RESERVE = 60


def check(condition):
    if not condition:
        raise ValueError("k3s_refresh_verification_failed")


def window(now):
    start = now.replace(hour=20, minute=10, second=0, microsecond=0)
    if not start <= now < start + timedelta(minutes=2):
        return None
    return (start + timedelta(minutes=35) - now).total_seconds()


@contextmanager
def exclusive(root):
    fd = private_io.open_directory(root)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        private_io.verify_directory(fd, root)
        yield fd
    finally:
        os.close(fd)


def remaining(deadline, limit):
    seconds = min(deadline - time.monotonic(), limit)
    if seconds <= 0:
        raise TimeoutError("k3s_refresh_deadline")
    return seconds


def name(slot):
    return API if slot == "seed" else f"{API}-{slot}"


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

    def call(self, *args, body=None):
        seconds = remaining(self.deadline, 35)
        run = subprocess.run(
            self.prefix + list(args),
            input=None if body is None else json.dumps(body),
            capture_output=True,
            text=True,
            timeout=seconds,
            check=True,
        )
        return strict_json(run.stdout) if args[-2:] == ("-o", "json") else None

    def get(self, kind, *args):
        return self.call("get", kind, *args, "-o", "json")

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

    def probe(self, peer, release, *, ready=False):
        origin = f"http://{IPv4Address(peer)}:8000"
        headers = (("Authorization", "Bearer " + self.key),)
        transport = UrllibTransport()

        def get(path):
            return embedding.json_request(
                transport,
                origin + path,
                timeout=remaining(self.deadline, 30),
                headers=headers,
            )

        version = get("/v1/version")
        check(version["revision"] == release["revision"])
        check(version["catalog_manifest_sha256"] == release["manifest"])
        if ready:
            verify_ready(get("/readyz"), release["documents"])

    def target(self, release):
        [pod] = self.get("pods", "-l", f"{SLOT}={release['slot']}")["items"]
        check(not pod["metadata"].get("deletionTimestamp"))
        check(
            any(
                c["type"] == "Ready" and c["status"] == "True"
                for c in pod["status"]["conditions"]
            )
        )
        return pod["metadata"]["uid"], pod["status"]["podIP"]

    def verify_route(self, release):
        target = self.target(release)
        service = self.get("service", API)
        check(service["spec"]["selector"][SLOT] == release["slot"])
        while True:
            if self.endpoints(API) == [target]:
                try:
                    self.probe(service["spec"]["clusterIP"], release)
                    return
                except (OSError, ValueError):
                    pass
            time.sleep(remaining(self.deadline, 0.5))

    def switch(self, service, old, new):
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
            "-o",
            "json",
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
    # Check the actual serving embedding image as well as the writer's model
    # digest check on cache misses. Both are pinned by the initial stage proof.
    [model] = cluster.get("deployment", "filtered-embedding")["spec"][
        "template"
    ]["spec"]["containers"]
    pinned = cfg["embedding"]["services"]["ollama-embedding"]["image"]
    check(model["image"] == pinned and "@sha256:" in pinned)
    service = dict(
        active=active,
        index_peer=peer,
        embedding_peer=embedding_peer,
        revision=candidate["revision"],
        project="opensearch-search",
        bundle=str(bundle),
        manifest_sha256=candidate["manifest"],
        state=str(work),
        password=cfg["admin_password"],
        ca=cfg["ca"],
        embedding=cfg["embedding"],
        document_count=candidate["documents"],
        vector_chunk_count=candidate["chunks"],
        known_id=candidate["known_id"],
    )
    context = backend.service_context(service)
    result = vectors.build(
        None,
        context,
        repo_root=Path.cwd(),
        outer_deadline=cluster.deadline,
    )
    check(
        result["status"] == "vectors-complete"
        and result["write_block"] is True
        and result["known_id_hit"] is True
    )
    candidate["vectors_sha256"] = result["vectors_sha256"]
    candidate["reused_documents"] = result["reused_documents"]
    check(cluster.peer("opensearch-search") == peer)
    client = admin(cluster, cfg, peer)
    proof = access.provision_access(
        client, context["bundle"], result["index"], work, scoped=True
    )
    password = read_secret(work / access.SECRET_NAME)
    status, _ = projection.request(
        client,
        "POST",
        f"/{catalog_index(active['bundle_id'])}/_search",
        {"size": 0},
        username=proof["binding"]["username"],
        password=password,
    )
    check(status == 403)
    return proof["binding"], password


def admin(cluster, cfg, peer, **options):
    return OpenSearchClient(
        peer,
        Path(cfg["ca"]).read_bytes(),
        read_secret(Path(cfg["admin_password"])),
        deadline=cluster.deadline,
        **options,
    )


def deploy(cluster, claim, active, candidate, binding, password):
    new = name(candidate["slot"])
    spec = cluster.get("deployment", name(active["slot"]))["spec"]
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
    cluster.call("rollout", "status", "deployment/" + new, "--timeout=30s")
    cluster.probe(cluster.target(candidate)[1], candidate, ready=True)


def recover(cluster, state, save):
    pending, active = state["pending"], state["active"]
    service = cluster.get("service", API)
    check(service["metadata"]["uid"] == state["service_uid"])
    slot = service["spec"]["selector"][SLOT]
    check(slot in {pending["slot"], active["slot"]})
    # Fence a timed-out forward patch even if its write is still queued.
    cluster.switch(service, slot, active["slot"])
    cluster.verify_route(active)
    state["previous"] = state.pop("pending")
    save()


def retire(cluster, cfg, previous, active, root):
    if not previous or previous["slot"] == "seed":
        return
    check(
        previous["slot"] != active["slot"]
        and previous["bundle_id"] != active["bundle_id"]
    )
    cluster.verify_route(active)
    old = name(previous["slot"])
    cluster.call(
        "delete",
        "deployment",
        old,
        "--ignore-not-found",
        "--cascade=foreground",
        "--timeout=30s",
        "-o",
        "name",
    )
    check(not cluster.get("pods", "-l", f"{SLOT}={previous['slot']}")["items"])
    for kind in ("configmap", "secret"):
        cluster.call("delete", kind, old, "--ignore-not-found", "-o", "name")
    index = catalog_index(previous["bundle_id"])
    client = admin(
        cluster, cfg, cluster.peer("opensearch-search"), retired_index=index
    )
    for kind in ("rolesmapping", "internalusers", "roles"):
        user = f"{access.USER}_{previous['bundle_id']}"
        status, _ = client.request(
            "DELETE", access.SECURITY_PATH + kind + "/" + user
        )
        check(status in {200, 404})
    status, _ = client.request("DELETE", "/" + index)
    check(status in {200, 404})
    work = root / previous["slot"]
    if work.exists():
        shutil.rmtree(work)


def refresh_once(cluster, cfg, state, save, root, revision, deadline):
    active = state["active"]
    check(active["revision"] == revision)
    cluster.verify_route(active)
    cache = root / "cache"
    report = sync.sync(
        cache,
        baseline=(active["bundle_path"], active["manifest"]),
        force=True,
        carry_profiles=True,
        retry_source=True,
        outer_deadline=cluster.deadline,
    )
    decision, reason, counts = refresh.review(
        report["diff"],
        refresh.DEFAULT_MAX_MISSING,
        refresh.DEFAULT_MAX_CHANGED,
    )
    if decision != "changed":
        return {"status": decision, "reason": reason, "diff": counts}
    bundle_path = Path(report["bundle_path"])
    bundle = CatalogBundle.load(
        bundle_path, expected_manifest_sha256=report["manifest_sha256"]
    )
    candidate = dict(
        bundle_id=bundle.bundle_id,
        manifest=bundle.manifest_sha256,
        bundle_path=str(bundle_path),
        revision=revision,
        slot=bundle.bundle_id[:16],
        documents=len(bundle.documents),
        chunks=sum(
            len(chunks.split(row["content"])) for row in bundle.documents
        ),
        known_id=bundle.documents[0]["dataset_id"],
    )
    check(bundle_path == cache / "bundles" / ("sha256-" + bundle.bundle_id))
    check(candidate["slot"] != active["slot"])
    retire(cluster, cfg, state.get("previous"), active, root)
    state.update(previous=None, pending=candidate)
    save()
    work = root / candidate["slot"]
    try:
        work.mkdir(mode=0o700, exist_ok=False)
        binding, password = stage(
            cluster, cfg, active, candidate, bundle_path, work
        )
        deploy(
            cluster, cfg["cache_claim"], active, candidate, binding, password
        )
        service = cluster.get("service", API)
        check(service["metadata"]["uid"] == state["service_uid"])
        save()
        remaining(deadline - VERIFY_RESERVE, VERIFY_RESERVE)
        cluster.deadline = deadline - ROLLBACK_RESERVE
        cluster.switch(service, active["slot"], candidate["slot"])
        cluster.verify_route(candidate)
        remaining(cluster.deadline, ROLLBACK_RESERVE)
        state.update(active=state.pop("pending"), previous=active)
        try:
            save()
        except Exception:
            state.update(active=active, pending=candidate, previous=None)
            raise
    except BaseException:
        cluster.deadline = deadline
        recover(cluster, state, save)
        raise
    return {
        "status": "refreshed",
        "diff": counts,
        "bundle_id": candidate["bundle_id"],
        "reused_documents": candidate["reused_documents"],
    }


def run(cfg, *, rollback=False):
    root = Path(cfg["root"])
    now = datetime.now(timezone.utc)
    seconds = 60 if rollback else window(now)
    if seconds is None:
        return {"status": "skipped", "reason": "outside_start_window"}
    deadline = time.monotonic() + seconds
    with exclusive(root) as fd:

        def save():
            private_io.verify_directory(fd, root)
            private_io.write_json(
                fd, STATE, state, replace=True, max_bytes=32768
            )

        cluster = Cluster(
            cfg, deadline if rollback else deadline - VERIFY_RESERVE
        )
        try:
            state = strict_json(
                private_io.read_file(fd, STATE, mode=0o600, max_bytes=32768)
            )
        except FileNotFoundError:
            check(not rollback)
            state = {
                "active": {**cfg["seed"], "slot": "seed"},
                "service_uid": cluster.get("service", API)["metadata"]["uid"],
            }
        if rollback:
            recover(cluster, state, save)
            return {"status": "rolled_back"}
        check("pending" not in state)
        today = now.date().isoformat()
        if state.get("day") == today:
            return {"status": "skipped", "reason": "already_started"}
        check(window(datetime.now(timezone.utc)) is not None)
        revision = source_identity.require_clean_revision(Path.cwd())
        state["day"] = today
        save()
        return refresh_once(
            cluster, cfg, state, save, root, revision, deadline
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--rollback", action="store_true")
    args = parser.parse_args()
    try:
        result = run(
            strict_json(args.config.read_bytes()), rollback=args.rollback
        )
    except BlockingIOError:
        result = refresh.skipped()
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ):
        print('{"status":"failed","reason":"k3s_refresh_blocked"}')
        return 1
    print(json.dumps(result))
    return int(result["status"] == "paused")
