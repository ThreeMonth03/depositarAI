"""Build and read source-bound catalog completion under the slot lock."""

import socket
import time

from search.catalog.index_name import catalog_index
from search.catalog.policy import SHA256_RE
from search.operations.catalog import (
    chunks,
    connection,
    execution,
    legacy_completion,
    projection,
    reuse,
    schema,
    writer,
)
from search.operations.catalog.policy import CONTAINER_ID, RuntimeError
from search.operations.catalog.transport import HOST, OpenSearchClient
from search.operations.shared import private_io

MAX_PASSES = 40
MIN_BUILD_SECONDS = 2400
DOCUMENTS_PER_BATCH = 256
COMPLETION = "catalog-build.json"


def _runtime_evidence(context):
    """Authenticate sealed runtime bytes without claiming its current topology.

    A release observer must independently validate the actual, unfiltered
    network under its exact baseline or sealed client-lease policy. Reading a
    receipt cannot confer that permission and never ignores an attached peer.
    """
    root = context["root"]
    runtime = execution.read_record(root, "runtime.json")
    images = execution.load_images(context)
    overlay = {
        "services": {
            name: {"image": item["image_id"]} for name, item in images.items()
        }
    }
    ids = runtime.get("container_ids") if type(runtime) is dict else None
    network = runtime.get("network_id") if type(runtime) is dict else None
    if (
        type(ids) is not dict
        or set(ids) != set(context["compose"]["services"])
        or any(
            type(value) is not str or not CONTAINER_ID.fullmatch(value)
            for value in ids.values()
        )
        or len(set(ids.values())) != len(ids)
        or type(network) is not str
        or not CONTAINER_ID.fullmatch(network)
    ):
        raise RuntimeError("catalog_vector_runtime_receipt_changed")
    expected = {
        **execution.catalog_identity(context),
        "status": "running",
        "container_ids": ids,
        "network_id": network,
        "image_ids": {name: item["image_id"] for name, item in images.items()},
        "image_lock_sha256": execution.digest_record(overlay),
        "images_sha256": execution.digest_record(
            execution.read_record(root, "images.json")
        ),
    }
    if (
        type(runtime.get("schema_version")) is not int
        or runtime.get("active_changed") is not False
        or private_io.canonical(runtime) != private_io.canonical(expected)
        or private_io.canonical(execution.read_record(root, "image-lock.json"))
        != private_io.canonical(overlay)
    ):
        raise RuntimeError("catalog_vector_runtime_receipt_changed")
    return runtime, images


def _inputs(context, runtime):
    return {
        **execution.catalog_identity(context),
        "profile": reuse._profile(context),
        "runtime_sha256": execution.digest_record(runtime),
        "document_count": context["plan"]["document_count"],
        "index": catalog_index(
            context["bundle"].bundle_id, context.get("generation")
        ),
    }


def inputs(config, plan, *, repo_root, runner=None):
    context = execution.load_context(
        config, plan, repo_root=repo_root, runner=runner
    )
    with execution.operation_lock(context):
        runtime, _images = _runtime_evidence(context)
        return {
            "inputs_sha256": execution.digest_record(
                _inputs(context, runtime)
            ),
            "source_revision": context["source_revision"],
            "catalog_revision": plan["revision"],
            "bundle_id": context["bundle"].bundle_id,
            "manifest_sha256": plan["manifest_sha256"],
            "read_only": True,
        }


def _direct_gate(context, runtime):
    expected = _inputs(context, runtime)
    value = execution.read_record(context["root"], COMPLETION)
    count = expected["document_count"]
    if (
        not projection.same_json(
            {key: value.get(key) for key in expected}, expected
        )
        or value.get("recipe_sha256") != execution.digest_record(expected)
        or value.get("status") != "vectors-complete"
        or value.get("done_count") != count
        or value.get("pending_count") != 0
        or not _valid_counts(value, count)
        or value.get("after_state_sha256")
        != projection.complete_state_digest(context["bundle"])
    ):
        raise RuntimeError("catalog_vector_completion_evidence_missing")
    return value


def _valid_counts(value, count):
    reused, computed = (
        value.get("reused_documents"),
        value.get("computed_documents"),
    )
    return (
        type(reused) is int
        and type(computed) is int
        and 0 <= reused <= count
        and reused + computed == count
    )


def _gate(context, runtime):
    if "fess-search" in context["compose"]["services"]:
        return _legacy_gate(context, runtime)
    return _direct_gate(context, runtime)


def read_complete_evidence(context):
    """Verify completion and frozen runtime without mutating the catalog."""
    runtime, images = _runtime_evidence(context)
    return _gate(context, runtime), runtime, images


def verify_complete(context):
    runtime, _images = execution.require_runtime(context)
    return _direct_gate(context, runtime)


def _legacy_gate(context, runtime):
    """Read a previously query-ready slot's sealed terminal checkpoint."""
    root = context["root"]
    history = root / "vector-operations"
    recipe = execution.read_record(history, "recipe.json")
    identity = execution.catalog_identity(context)
    ready = execution.read_record(root / "query-access", "ready.json")[
        "identity"
    ]
    digest = execution.digest_record(recipe)
    count = context["plan"]["document_count"]
    state = projection.complete_state_digest(context["bundle"])
    legacy_completion.require(
        all(recipe.get(key) == val for key, val in identity.items())
        and ready["recipe_sha256"] == digest
        and ready["after_state_sha256"] == state
    )
    legacy_completion.require_no_helpers(context)
    image = legacy_completion.admin_image(context)
    legacy_completion.verify_import(context, identity, image)
    complete = legacy_completion.passes(
        context, history, identity, digest, image
    )
    last = max(complete, key=lambda record: record["pass_number"])
    _verify_legacy_passes(
        complete, last, identity, digest, image, state, count
    )
    legacy_completion.require_no_helpers(context)
    return {
        **identity,
        "status": "vectors-complete",
        "recipe_sha256": digest,
        "completed_passes": len(complete),
        "document_count": count,
        "done_count": count,
        "pending_count": 0,
        "after_state_sha256": state,
        "admin_image_id": image,
        "runtime_sha256": execution.digest_record(runtime),
        "runtime_verified": False,
        "host_cleanup_verified": True,
        "read_only": True,
    }


def _verify_legacy_passes(
    complete, last, identity, digest, image, state, count
):
    ordered = sorted(complete, key=lambda record: record["pass_number"])
    previous = None
    for ordinal, record in enumerate(ordered, 1):
        result = record["result"]
        if (
            type(record["pass_number"]) is not int
            or record["pass_number"] != ordinal
            or record["status"] != "completed"
            or record["helper_removed_verified"] is not True
            or record["admin_image_id"] != image
            or record["recipe_sha256"] != digest
            or any(record.get(key) != val for key, val in identity.items())
            or record["expected_before_state_sha256"] != previous
            or previous is not None
            and result["before_state_sha256"] != previous
            or any(
                result.get(key) != record.get(key)
                for key in (
                    "bundle_id",
                    "manifest_sha256",
                    "run_id",
                    "recipe_sha256",
                )
            )
            or result["document_count"] != count
        ):
            raise RuntimeError("catalog_vector_completion_evidence_missing")
        previous = result["after_state_sha256"]
    result = last["result"]
    if (
        result["status"] != "complete-clean"
        or result["done_count"] != count
        or result["pending_count"] != 0
        or result["after_state_sha256"] != state
    ):
        raise RuntimeError("catalog_vector_completion_evidence_missing")


def validate_inputs_sha256(value):
    if value is not None and (
        type(value) is not str or SHA256_RE.fullmatch(value) is None
    ):
        raise RuntimeError("catalog_vector_expected_inputs_invalid")


def build(
    config,
    plan,
    *,
    repo_root,
    runner=None,
    max_passes=16,
    wall_seconds=7200,
    expected_inputs_sha256=None,
    outer_deadline=None,
):
    existing_service = config is None
    validate_inputs_sha256(expected_inputs_sha256)
    if (
        type(max_passes) is not int
        or not 1 <= max_passes <= MAX_PASSES
        or type(wall_seconds) is not int
        or not MIN_BUILD_SECONDS <= wall_seconds <= 36000
    ):
        raise RuntimeError("catalog_vector_budget_invalid")
    context = (
        plan
        if existing_service
        else execution.load_context(
            config, plan, repo_root=repo_root, runner=runner
        )
    )
    with execution.operation_lock(context):
        if "fess-search" in context["compose"]["services"]:
            raise RuntimeError("catalog_legacy_slot_read_only")
        return _build(
            context,
            max_passes,
            wall_seconds,
            expected_inputs_sha256,
            outer_deadline,
        )


def _build(context, passes, seconds, expected_digest, outer_deadline=None):
    service = context.get("service")
    bootstrap = _bootstrap(service or {})
    runtime, images = (
        (service, None) if service else execution.require_runtime(context)
    )
    identity = _inputs(context, runtime)
    digest = execution.digest_record(identity)
    if expected_digest is not None and expected_digest != digest:
        raise RuntimeError("catalog_vector_inputs_changed")
    root = context["root"]
    try:
        existing = _direct_gate(context, runtime)
    except FileNotFoundError:
        existing = None
    if existing is not None and not service:
        return {**existing, "passes_this_invocation": 0, "read_only": True}

    bundle = context["bundle"]
    peers = connection.peers(context, runtime, images)
    admin, ca = connection.materials(context)
    deadline = min(time.monotonic() + seconds, outer_deadline or float("inf"))
    index = identity["index"] if service else None
    active = service.get("active") if service else None
    peer = service["index_peer"] if active else peers.get(HOST)
    donor = _donor(context, peer, ca, admin, deadline, bootstrap)
    misses = _admit(bundle, donor, service, bootstrap) if service else 0

    def client():
        return OpenSearchClient(
            peer,
            ca,
            admin,
            deadline=deadline,
            shadow_index=index,
            pinned_service=active is not None,
        )

    result, blocked = _write(
        client, context, runtime, digest, donor, passes, deadline, existing
    )
    if service and result["status"] != "checkpoint":
        _accept(service, client(), index, result, misses, blocked)
        result.update(cache_misses=misses, known_id_hit=True, write_block=True)
    if not service and execution.require_runtime(context) != (runtime, images):
        raise RuntimeError("catalog_vector_runtime_changed")
    if result["status"] == "checkpoint":
        return {
            **identity,
            **result,
            "recipe_sha256": digest,
            "runtime_verified": True,
            "host_cleanup_verified": False,
            "passes_this_invocation": 0,
            "completed_passes": 0,
        }
    completion = {
        **result,
        **identity,
        "recipe_sha256": digest,
        "status": "vectors-complete",
        "runtime_verified": True,
        "host_cleanup_verified": True,
        "completed_passes": 1,
    }
    if existing is None:
        execution.write_record(root, COMPLETION, completion)
    return {**completion, "passes_this_invocation": int(existing is None)}


def _bootstrap(service):
    enabled = service.get("bootstrap", False)
    override = service.get("allow_routed_bootstrap", False)
    if (
        type(enabled) is not bool
        or type(override) is not bool
        or (override and not enabled)
        or (enabled and service.get("active") is not None)
    ):
        raise RuntimeError("catalog_shadow_bootstrap_options_invalid")
    if not enabled or override:
        return enabled
    # ClusterIP DNS persists while a routed API is restarting. Require a
    # working cluster resolver before accepting absence of the route Service.
    try:
        socket.getaddrinfo("kubernetes.default.svc.cluster.local.", 443)
    except OSError:
        raise RuntimeError("catalog_shadow_routing_unverified") from None
    try:
        socket.getaddrinfo(
            "conversation-api.depositarai-shadow.svc.cluster.local.", 8000
        )
    except socket.gaierror as error:
        if error.errno == socket.EAI_NONAME:
            return True
        raise RuntimeError("catalog_shadow_routing_unverified") from None
    raise RuntimeError("catalog_shadow_routed_catalog_exists")


def _donor(context, peer, ca, admin, deadline, bootstrap):
    bundle = context["bundle"]
    current = chunks.embedding_identity(context["compose"])
    if bundle.embedding_identity not in (None, current):
        raise RuntimeError("catalog_vector_inputs_changed")
    if bootstrap:
        return lambda *_: None
    if active := (context.get("service") or {}).get("active"):
        return reuse.routed_lookup(
            OpenSearchClient(peer, ca, admin, deadline=deadline),
            bundle,
            active,
            current,
        )
    return reuse.donor_lookup(context)


def _admit(bundle, donor, service, bootstrap):
    if len(bundle.documents) != service["document_count"]:
        raise RuntimeError("catalog_shadow_baseline_mismatch")
    if bootstrap:
        return len(bundle.documents)
    # Pinned, content-addressed donor records cannot turn hits into misses.
    misses = sum(
        donor(row["dataset_id"], chunks.split(row["content"])) is None
        for row in bundle.documents
    )
    if misses * 20 > len(bundle.documents):
        raise RuntimeError("catalog_shadow_cache_miss_limit")
    return misses


def _write(
    client, context, runtime, digest, donor, passes, deadline, existing
):
    bundle = context["bundle"]
    intents = context["root"] / "write-intents"
    limit = passes * DOCUMENTS_PER_BATCH
    generation = context.get("generation")
    if "service" in context:
        if _blocked(client(), catalog_index(bundle.bundle_id, generation)):
            result = writer.verify_blocked(
                client(),
                bundle,
                recipe=digest,
                intent_root=intents,
                generation=generation,
            )
            return result, True
        if existing:
            raise RuntimeError("catalog_shadow_write_block_unverified")
        limit = len(bundle.documents)
    result = writer.write_documents(
        client,
        bundle,
        recipe=digest,
        intent_root=intents,
        donor=donor,
        embed=writer.slot_embedding(context, runtime, deadline),
        limit=limit,
        deadline=deadline,
        generation=generation,
    )
    return result, False


def _blocked(client, index):
    status, value = projection.request(client, "GET", f"/{index}")
    if status == 404:
        return False
    if status != 200 or value is None or set(value) != {index}:
        raise RuntimeError("catalog_shadow_write_block_unverified")
    settings = value[index]["settings"]["index"]
    return schema._settings(settings).get("blocks.write") == "true"


def _accept(inputs, client, index, result, misses, blocked):
    if (
        result["vector_chunk_count"] != inputs["vector_chunk_count"]
        or result["computed_documents"] != misses
    ):
        raise RuntimeError("catalog_shadow_baseline_mismatch")
    identifier = inputs["known_id"]
    [hit] = projection._inventory_page(
        client, index, 0, 1, query={"ids": {"values": [identifier]}}
    )
    if (hit["_index"], hit["_id"]) != (index, identifier):
        raise RuntimeError("catalog_shadow_known_id_unverified")
    if not blocked:
        ack = projection._ok(client, "PUT", f"/{index}/_block/write")
        required = ("acknowledged", "shards_acknowledged")
        if not all(ack.get(key) is True for key in required):
            raise RuntimeError("catalog_shadow_write_block_unverified")
    if not _blocked(client, index):
        raise RuntimeError("catalog_shadow_write_block_unverified")
