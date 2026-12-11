"""Verify a direct catalog under the revision that built it."""

from pathlib import Path
import sys
import tempfile
import time

from search.catalog.bundle import CatalogBundle
from search.operations.catalog import (
    backend,
    client_lease,
    commands,
    execution,
    query,
)
from search.operations.deployment import composition, runtime_docker
from search.operations.shared import private_io
from search.operations.shared.source_identity import require_clean_revision
from search.serialization import strict_json


# The operator owns the lock and validates the real Docker topology on both
# sides of the live scan. The child uses only that authenticated snapshot.
# Its imports, including the preparation policy, come from the catalog commit.
VERIFY = """
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys

repo = Path(sys.argv[1])
os.environ["GIT_NO_REPLACE_OBJECTS"] = "1"
sys.path.insert(0, str(repo))
from search.catalog import embedding
from search.catalog.bundle import CatalogBundle
from search.operations.catalog import commands, execution, query
from search.operations.config import validate_config
from search.operations.deployment import inference

request = json.load(sys.stdin)
plan = request["plan"]
config = validate_config(request["config"], repo_root=repo, inspect_tls=False)
root = Path(plan["work_root"])
if request["prepare"]:
    context = execution.load_context(config, plan, repo_root=repo)
else:
    context = {
        "plan": plan,
        "root": root,
        "data": Path(plan["data_root"]),
        "bundle": CatalogBundle.load(
            Path(plan["bundle_path"]),
            expected_manifest_sha256=plan["manifest_sha256"],
        ),
        "compose": execution.read_record(root, "compose.json"),
        "repo": repo,
        "runner": commands.default_runner(repo),
        "source_revision": request["recipe_revision"],
        "config": config,
    }
if (
    os.path.lexists(root / "failure.json")
    or execution.digest_record(execution.read_record(root, "plan.json"))
    != execution.digest_record(plan)
    or execution.digest_record(context["compose"])
    != execution.digest_record(request["compose"])
    or context["source_revision"] != request["recipe_revision"]
):
    raise ValueError("release_peer_catalog_changed")

context["client_revision"] = request["client_revision"]
snapshot = request["snapshot"]
if snapshot is None:
    authority = query.read_authority(context)
else:
    execution._verify_embedding(context)
    models = (
        inference._verified_models(
            config, deadline=request["deadline"], include_embedding=True
        )
        if request["verify_release_models"]
        else nullcontext()
    )
    with models:
        authority = query.verify_authority(
            context,
            observe_runtime=lambda _: tuple(snapshot),
            deadline=request["deadline"],
        )
        execution._verify_embedding(context)
print(json.dumps({
    "authority": authority,
    "embedding": {
        "model": embedding.MODEL,
        "manifest_sha256": embedding.MODEL_DIGEST,
        "dimensions": embedding.DIMENSIONS,
    },
}))
"""


def _require(condition):
    if not condition:
        raise ValueError("release_peer_catalog_unverified")


def _checkout(stack, repo, runner, origin, revision):
    prefix = [
        "git",
        "--no-replace-objects",
        "-c",
        "core.hooksPath=/dev/null",
        "-C",
        str(repo),
    ]
    _require(type(origin) is str and backend.REVISION.fullmatch(origin))
    commands.command_output(
        runner, [*prefix, "merge-base", "--is-ancestor", origin, revision]
    )
    directory = stack.enter_context(
        tempfile.TemporaryDirectory(prefix="depositar-catalog-recipe-")
    )
    source = Path(directory) / "source"
    commands.command_output(
        runner,
        [*prefix, "worktree", "add", "--detach", str(source), origin],
        timeout=120,
    )
    stack.callback(
        commands.command_output,
        runner,
        [*prefix, "worktree", "remove", "--force", str(source)],
    )
    _require(require_clean_revision(source, runner=runner) == origin)
    return source


def _verify(context, *, prepare=False, snapshot=None, deadline=None):
    context["verify_lock"]()
    request = {
        "plan": context["plan"],
        "compose": context["compose"],
        "config": context["config"].to_dict(),
        "client_revision": context["client_revision"],
        "recipe_revision": context["recipe_revision"],
        "prepare": prepare,
        "snapshot": snapshot,
        "deadline": deadline,
        "verify_release_models": context.get("verify_release_models", False),
    }
    timeout = 30 if snapshot is None else runtime_docker.TOTAL_SECONDS
    if deadline is not None:
        timeout = (
            min(timeout, deadline - time.monotonic())
            if snapshot is None
            else deadline - time.monotonic()
        )
    _require(timeout > 0)
    output = commands.command_output(
        context["runner"],
        [sys.executable, "-I", "-B", "-c", VERIFY, str(context["recipe"])],
        input_text=private_io.canonical(request).decode("utf-8"),
        timeout=timeout,
    )
    result = strict_json(output.encode("utf-8"))
    context["verify_lock"]()
    _require(
        execution.digest_record(result["authority"])
        == context["sealed_authority_sha256"]
    )
    return result


def load(config, stack, plan, lease, complete, *, repo_root, runner):
    """Load a previously accepted direct catalog under its slot lock."""
    repo = Path(repo_root)
    runner = commands.default_runner(repo) if runner is None else runner
    revision = require_clean_revision(repo, runner=runner)
    bundle_id = composition._catalog(config, plan, revision)
    _require(
        not backend.legacy_plan(plan)
        and plan["project"] == lease["catalog_project"]
        and plan["revision"]
        == lease.get("catalog_revision", lease["revision"])
        and plan["manifest_sha256"] == lease["manifest_sha256"]
        and bundle_id == lease["bundle_id"]
    )
    context = _context(config, stack, plan, repo, runner, bundle_id)
    context.update(
        source_revision=revision,
        client_revision=lease["revision"],
        recipe_revision=lease["revision"],
        recipe=_checkout(stack, repo, runner, lease["revision"], revision),
        sealed_authority_sha256=complete["query_authority_sha256"],
    )
    result = _verify(context, prepare=True)
    _require(
        all(
            result["authority"]["catalog_identity"][key] == lease[key]
            for key in client_lease.CATALOG_FIELDS
        )
    )
    context["sealed_embedding"] = result["embedding"]
    return context


def _context(config, stack, plan, repo, runner, bundle_id):
    root, data = Path(plan["work_root"]), Path(plan["data_root"])
    verify_lock = stack.enter_context(
        execution.operation_lock({"data": data}, recheck=True)
    )
    bundle = CatalogBundle.load(
        Path(plan["bundle_path"]),
        expected_manifest_sha256=plan["manifest_sha256"],
    )
    compose = execution.read_record(root, "compose.json")
    _require(
        bundle.bundle_id == bundle_id
        and backend._compose_digest(compose) == plan["compose_sha256"]
    )
    return {
        "plan": plan,
        "bundle": bundle,
        "root": root,
        "data": data,
        "compose": compose,
        "repo": repo,
        "runner": runner,
        "config": config,
        "verify_lock": verify_lock,
    }


def read_authority(context):
    if "recipe" not in context:
        return query.read_authority(context)
    return _verify(context)["authority"]


def _query_snapshot(snapshot):
    proof, rows, network = snapshot
    return (
        proof,
        [
            {
                "Id": row["Id"],
                "NetworkSettings": {
                    "Networks": row["NetworkSettings"]["Networks"]
                },
            }
            for row in rows
        ],
        {"Containers": network["Containers"]},
    )


def verify_authority(context, *, observe_runtime, **options):
    if "recipe" not in context:
        return query.verify_authority(
            context, observe_runtime=observe_runtime, **options
        )
    authority = read_authority(context)
    before = observe_runtime(context)
    runtime = authority["runtime"]
    affinity = query.connection.snapshot_peers(context, runtime, before)
    result = _verify(
        context,
        snapshot=_query_snapshot(before),
        deadline=options.get("deadline"),
    )
    _require(
        result["authority"] == authority
        and query.connection.snapshot_peers(
            context, runtime, observe_runtime(context)
        )
        == affinity
        and read_authority(context) == authority
    )
    return authority


def validate_storage(context, proof, rows):
    if "recipe" not in context:
        execution.validate_storage_mounts(proof, rows, context=context)
        return
    # The leased runtime validates the exact sealed CPU embedding mount. Here
    # exclude only that model volume from the OpenSearch storage receipt check.
    index_rows = [
        {
            **row,
            "Mounts": [
                mount
                for mount in row.get("Mounts") or []
                if not execution._model_mount(context, row, mount)
            ],
        }
        if row["Config"]["Labels"]["com.docker.compose.service"]
        == "ollama-embedding"
        else row
        for row in rows
    ]
    execution.validate_storage_mounts(proof, index_rows)
