"""Build a private index and bring up its search API."""

import base64
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.operations.catalog import (
    access,
    build_index,
    build_inputs,
    verify_projection,
    writer,
)
from depositarai.secrets import read_secret

from . import recovery, retirement
from . import status as refresh_status
from .cluster import (
    Cluster,
    check,
    remaining,
)
from .preflight import admin, catalog_index_name
from .record import (
    candidate_spec,
    name,
)
from .timing import RefreshDeferredError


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
    deployment_name = name(candidate["slot"])
    if spec is None:
        template = cluster.get("deployment", name(active["slot"]))["spec"]
        spec = candidate_spec(template, claim, candidate)
    cluster.create(
        "ConfigMap",
        deployment_name,
        immutable=True,
        data={"binding.json": json.dumps(binding)},
    )
    cluster.create(
        "Secret",
        deployment_name,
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
    cluster.create("Deployment", deployment_name, spec=spec)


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
    first_catalog_index = catalog_index_name(cfg["seed"])
    check(
        catalog_index_name(candidate)
        not in {first_catalog_index, catalog_index_name(active)}
    )
    claim = cfg["cache_claim"]
    spec = candidate_spec(spec, claim, candidate)
    root = Path(cfg["root"])
    # Ask Ollama for the model first. Without it, this night can't work and
    # would only delete the way back.
    model = {"embedding_peer": cluster.peer("filtered-embedding")}
    writer.slot_embedding(
        {"service": model, "embedding": cfg["embedding"]}, cluster.deadline
    )
    progress.stage = "retire_previous"
    retirement.retire(cluster, cfg, state, save, progress)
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
    recovery.wait_for_api(cluster, candidate)
