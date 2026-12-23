"""Build one catalog index on k3s and record its completion."""

import socket
import time

from depositarai import private_io
from depositarai.catalog.index_name import catalog_index
from depositarai.operations.catalog import (
    chunks,
    connection,
    execution,
    projection,
    reuse,
    schema,
    writer,
)
from depositarai.operations.catalog.errors import CatalogBuildError
from depositarai.operations.catalog.transport import HOST, OpenSearchClient

MIN_BUILD_SECONDS = 2400
COMPLETION = "catalog-build.json"


def _inputs(context):
    return {
        **execution.catalog_identity(context),
        "profile": reuse._direct_profile(context["compose"]),
        "runtime_sha256": execution.digest_record(context["service"]),
        "document_count": context["plan"]["document_count"],
        "index": catalog_index(
            context["bundle"].bundle_id, context.get("generation")
        ),
    }


def _direct_gate(context):
    expected = _inputs(context)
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
        raise CatalogBuildError("catalog_vector_completion_evidence_missing")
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


def build(context, *, wall_seconds=7200, outer_deadline=None):
    if (
        type(wall_seconds) is not int
        or not MIN_BUILD_SECONDS <= wall_seconds <= 36000
    ):
        raise CatalogBuildError("catalog_vector_budget_invalid")
    with private_io.locked_directory(context["root"]):
        return _build(context, wall_seconds, outer_deadline)


def _build(context, seconds, outer_deadline):
    service = context["service"]
    bootstrap = _bootstrap(service)
    identity = _inputs(context)
    digest = execution.digest_record(identity)
    try:
        existing = _direct_gate(context)
    except FileNotFoundError:
        existing = None

    bundle = context["bundle"]
    admin, ca = connection.materials(context)
    deadline = min(time.monotonic() + seconds, outer_deadline or float("inf"))
    index = identity["index"]
    active = service.get("active")
    peer = service["index_peer"] if active else HOST
    donor, over_limit = _donor(context, peer, ca, admin, deadline, bootstrap)
    misses = _admit(bundle, donor, service, bootstrap)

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
        client, context, digest, donor, deadline, existing
    )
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
    _accept(service, client(), index, result, misses, blocked)
    completion = {
        **result,
        "cache_misses": misses,
        "over_reuse_limit": over_limit,
        "known_id_hit": True,
        "write_block": True,
        **identity,
        "recipe_sha256": digest,
        "status": "vectors-complete",
        "runtime_verified": True,
        "host_cleanup_verified": True,
        "completed_passes": 1,
    }
    if existing is None:
        execution.write_record(context["root"], COMPLETION, completion)
    return {**completion, "passes_this_invocation": int(existing is None)}


def _bootstrap(service):
    enabled = service.get("bootstrap", False)
    override = service.get("allow_routed_bootstrap", False)
    if (
        type(enabled) is not bool
        or type(override) is not bool
        or (override and not enabled)
        or enabled is not (service.get("active") is None)
    ):
        raise CatalogBuildError("catalog_shadow_bootstrap_options_invalid")
    if not enabled or override:
        return enabled
    # ClusterIP DNS persists while a routed API is restarting. Require a
    # working cluster resolver before accepting absence of the route Service.
    try:
        socket.getaddrinfo("kubernetes.default.svc.cluster.local.", 443)
    except OSError:
        raise CatalogBuildError("catalog_shadow_routing_unverified") from None
    try:
        socket.getaddrinfo(
            "conversation-api.depositarai-shadow.svc.cluster.local.", 8000
        )
    except socket.gaierror as error:
        if error.errno == socket.EAI_NONAME:
            return True
        raise CatalogBuildError("catalog_shadow_routing_unverified") from None
    raise CatalogBuildError("catalog_shadow_routed_catalog_exists")


def _donor(context, peer, ca, admin, deadline, bootstrap):
    bundle = context["bundle"]
    current = chunks.embedding_identity(context["compose"])
    if bundle.embedding_identity not in (None, current):
        raise CatalogBuildError("catalog_vector_inputs_changed")
    if bootstrap:
        return (lambda *_: None), 0
    return reuse.routed_lookup(
        OpenSearchClient(peer, ca, admin, deadline=deadline),
        bundle,
        context["service"]["active"],
        current,
    )


def _admit(bundle, donor, service, bootstrap):
    if len(bundle.documents) != service["document_count"]:
        raise CatalogBuildError("catalog_shadow_baseline_mismatch")
    if bootstrap:
        return len(bundle.documents)
    # The routed vectors are in memory, so a hit here stays a hit.
    misses = sum(
        donor(row["dataset_id"], chunks.split(row["content"])) is None
        for row in bundle.documents
    )
    if misses * 20 > len(bundle.documents):
        raise CatalogBuildError("catalog_shadow_cache_miss_limit")
    return misses


def _write(client, context, digest, donor, deadline, existing):
    bundle = context["bundle"]
    intents = context["root"] / "write-intents"
    generation = context.get("generation")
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
        raise CatalogBuildError("catalog_shadow_write_block_unverified")
    result = writer.write_documents(
        client,
        bundle,
        recipe=digest,
        intent_root=intents,
        donor=donor,
        embed=writer.slot_embedding(context, deadline),
        limit=len(bundle.documents),
        deadline=deadline,
        generation=generation,
    )
    return result, False


def _blocked(client, index):
    status, value = projection.request(client, "GET", f"/{index}")
    if status == 404:
        return False
    if status != 200 or value is None or set(value) != {index}:
        raise CatalogBuildError("catalog_shadow_write_block_unverified")
    settings = value[index]["settings"]["index"]
    return schema._settings(settings).get("blocks.write") == "true"


def _accept(inputs, client, index, result, misses, blocked):
    if (
        result["vector_chunk_count"] != inputs["vector_chunk_count"]
        or result["computed_documents"] != misses
    ):
        raise CatalogBuildError("catalog_shadow_baseline_mismatch")
    identifier = inputs["known_id"]
    [hit] = projection._inventory_page(
        client, index, 0, 1, query={"ids": {"values": [identifier]}}
    )
    if (hit["_index"], hit["_id"]) != (index, identifier):
        raise CatalogBuildError("catalog_shadow_known_id_unverified")
    if not blocked:
        ack = projection._ok(client, "PUT", f"/{index}/_block/write")
        required = ("acknowledged", "shards_acknowledged")
        if not all(ack.get(key) is True for key in required):
            raise CatalogBuildError("catalog_shadow_write_block_unverified")
    if not _blocked(client, index):
        raise CatalogBuildError("catalog_shadow_write_block_unverified")
