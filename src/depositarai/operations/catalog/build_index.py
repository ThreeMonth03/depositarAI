"""Build one catalog index on k3s and record its completion."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

from depositarai import private_io
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.index_name import catalog_index
from depositarai.operations.catalog import (
    admin_secret,
    build_records,
    chunks,
    reuse,
    schema,
    verify_projection,
    writer,
)
from depositarai.operations.catalog.errors import CatalogBuildError
from depositarai.operations.catalog.transport import OpenSearchClient
from depositarai.operations.shared.digests import canonical_json_sha256

MIN_BUILD_SECONDS = 2400
# A night has time for so many datasets with new vectors, also without a GPU. A
# small catalog may need them for more than 5 % of its datasets.
ALWAYS_ALLOWED = 50
COMPLETION = "catalog-build.json"


def _inputs(context: Mapping[str, Any]):
    return {
        **build_records.catalog_identity(context),
        "profile": reuse._direct_profile(context["embedding"]),
        "runtime_sha256": canonical_json_sha256(context["service"]),
        "document_count": context["plan"]["document_count"],
        "index": catalog_index(
            context["bundle"].bundle_id, context.get("generation")
        ),
    }


def _direct_gate(context: Mapping[str, Any]):
    expected = _inputs(context)
    value = build_records.read_record(context["root"], COMPLETION)
    count = expected["document_count"]
    if (
        not verify_projection.same_json(
            {key: value.get(key) for key in expected}, expected
        )
        or value.get("recipe_sha256") != canonical_json_sha256(expected)
        or value.get("status") != "vectors-complete"
        or value.get("done_count") != count
        or value.get("pending_count") != 0
        or not _valid_counts(value, count)
        or value.get("after_state_sha256")
        != verify_projection.complete_state_digest(context["bundle"])
    ):
        raise CatalogBuildError("catalog_vector_completion_evidence_missing")
    return value


def _valid_counts(value: Mapping[str, Any], count: int):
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


def build(
    context: Mapping[str, Any],
    *,
    wall_seconds: int = 7200,
    outer_deadline: float | None = None,
):
    if (
        type(wall_seconds) is not int
        or not MIN_BUILD_SECONDS <= wall_seconds <= 36000
    ):
        raise CatalogBuildError("catalog_vector_budget_invalid")
    with private_io.locked_directory(context["root"]):
        return _build(context, wall_seconds, outer_deadline)


def _build(
    context: Mapping[str, Any], seconds: int, outer_deadline: float | None
):
    service = context["service"]
    identity = _inputs(context)
    digest = canonical_json_sha256(identity)
    try:
        existing = _direct_gate(context)
    except FileNotFoundError:
        existing = None

    bundle = context["bundle"]
    admin, ca = admin_secret.materials(context)
    deadline = min(time.monotonic() + seconds, outer_deadline or float("inf"))
    index = identity["index"]
    peer = service["index_peer"]
    donor, over_limit = _donor(context, peer, ca, admin, deadline)
    misses = _admit(bundle, donor, service)

    def client():
        return OpenSearchClient(
            peer,
            ca,
            admin,
            deadline=deadline,
            build_index=index,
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
        build_records.write_record(context["root"], COMPLETION, completion)
    return {**completion, "passes_this_invocation": int(existing is None)}


def _donor(
    context: Mapping[str, Any],
    peer: str,
    ca: bytes,
    admin: str,
    deadline: float,
):
    bundle = context["bundle"]
    current = chunks.embedding_identity(context["embedding"])
    if not chunks.matches_build(bundle.embedding_identity, current):
        raise CatalogBuildError("catalog_vector_inputs_changed")
    if context["service"]["active"] is None:
        return (lambda *_: None), 0
    return reuse.routed_lookup(
        OpenSearchClient(peer, ca, admin, deadline=deadline),
        bundle,
        context["service"]["active"],
        current,
    )


def _admit(
    bundle: CatalogBundle,
    donor: writer.Donor,
    service: Mapping[str, Any],
):
    if len(bundle.documents) != service["document_count"]:
        raise CatalogBuildError("catalog_index_baseline_mismatch")
    if service["active"] is None:
        return len(bundle.documents)
    # The routed vectors are in memory, so a hit here stays a hit.
    misses = sum(
        donor(row["dataset_id"], chunks.split(row["content"])) is None
        for row in bundle.documents
    )
    if misses > max(ALWAYS_ALLOWED, len(bundle.documents) // 20):
        raise CatalogBuildError("catalog_datasets_to_embed_limit")
    return misses


def _write(
    client: Callable[[], OpenSearchClient],
    context: Mapping[str, Any],
    digest: str,
    donor: writer.Donor,
    deadline: float,
    existing: Mapping[str, Any] | None,
):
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
        raise CatalogBuildError("catalog_index_write_block_unverified")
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


def _blocked(client: OpenSearchClient, index: str):
    status, value = verify_projection.request(client, "GET", f"/{index}")
    if status == 404:
        return False
    if status != 200 or value is None or set(value) != {index}:
        raise CatalogBuildError("catalog_index_write_block_unverified")
    settings = value[index]["settings"]["index"]
    return schema._settings(settings).get("blocks.write") == "true"


def _accept(
    inputs: Mapping[str, Any],
    client: OpenSearchClient,
    index: str,
    result: Mapping[str, Any],
    misses: int,
    blocked: bool,
):
    if (
        result["vector_chunk_count"] != inputs["vector_chunk_count"]
        or result["computed_documents"] != misses
    ):
        raise CatalogBuildError("catalog_index_baseline_mismatch")
    identifier = inputs["known_id"]
    [hit] = verify_projection._inventory_page(
        client, index, 0, 1, query={"ids": {"values": [identifier]}}
    )
    if (hit["_index"], hit["_id"]) != (index, identifier):
        raise CatalogBuildError("catalog_index_known_id_unverified")
    if not blocked:
        ack = verify_projection.request_object(
            client, "PUT", f"/{index}/_block/write"
        )
        required = ("acknowledged", "shards_acknowledged")
        if not all(ack.get(key) is True for key in required):
            raise CatalogBuildError("catalog_index_write_block_unverified")
    if not _blocked(client, index):
        raise CatalogBuildError("catalog_index_write_block_unverified")
