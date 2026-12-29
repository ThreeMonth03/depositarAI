"""Operator-only conditions/source projection of a complete vector-ready
catalog.

The caller holds the catalog operation lock and supplies a private, bounded
transport. Its request(method, path, payload=None, **kwargs) returns (status,
parsed_json). This module never accepts URLs, credentials, query DSL or index
names from an HTTP caller, and never imports research/deployment scripts.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from typing import Any

from depositarai import private_io
from depositarai.catalog import spatial
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.index_name import valid_catalog_index
from depositarai.catalog.index_response import complete_shards
from depositarai.catalog.policy import MAX_DOCUMENTS
from depositarai.conditions import index_fields as filters
from depositarai.operations.catalog import chunks, schema
from depositarai.operations.shared.digests import canonical_json_sha256
from depositarai.serialization import mutable_json

from .transport import OpenSearchClient

PAGE_SIZE = 8
VECTOR_DIMENSION = chunks.DIMENSIONS
# Fess 15.8 ChunkVectorHelper.DEFAULT_MAX_CHUNKS_PER_DOCUMENT; callers cannot
# widen this recipe. The transport independently caps each response's bytes.
MAX_CHUNKS_PER_DOCUMENT = chunks.MAX_CHUNKS
IDENTITY_PAGE_SIZE = 500
IDENTITY_FIELDS = (
    "dataset_id",
    "url",
    "depositar_bundle_id",
    "depositar_document_sha256",
)
EXTENT_FIELDS = (spatial.FIELD, spatial.PROVENANCE, spatial.TOWNSHIPS)
SOURCE_FIELDS = (
    "dataset_id",
    "url",
    "role",
    "label",
    "virtual_host",
    "depositar_bundle_id",
    "depositar_document_sha256",
    "content_chunk_status",
    "content",
    "resource_context",
    spatial.INFERRED_COUNTY,
    *EXTENT_FIELDS,
    filters.VECTOR_PATH,
    filters.FIELD,
    "title",
    "important_content",
    *schema.LEXICAL_FIELDS,
    "depositar_embedding_reused",
)


class ProjectionError(ValueError):
    """Fixed-code failure without transport output or catalog text."""


def require_index(index: str):
    if not valid_catalog_index(index):
        raise ProjectionError("catalog_projection_index_invalid")
    return index


def request(
    client: OpenSearchClient,
    method: str,
    path: str,
    payload: dict[str, Any] | str | None = None,
    **kwargs: Any,
):
    """Sanitize transport failures; raw upstream output never enters
    exceptions."""
    try:
        response = client.request(method, path, payload, **kwargs)
    except Exception:  # noqa: BLE001
        # The original error can contain upstream output.
        raise ProjectionError("catalog_projection_transport_failed") from None
    if (
        type(response) is not tuple
        or len(response) != 2
        or type(response[0]) is not int
        or not 100 <= response[0] <= 599
        or response[1] is not None
        and type(response[1]) is not dict
    ):
        raise ProjectionError("catalog_projection_response_invalid")
    return response


def request_object(
    client: OpenSearchClient,
    method: str,
    path: str,
    payload: dict[str, Any] | str | None = None,
    *,
    failure: ValueError | None = None,
    **kwargs: Any,
):
    status, value = request(client, method, path, payload, **kwargs)
    if status != 200 or type(value) is not dict:
        raise failure or ProjectionError("catalog_projection_request_failed")
    return value


def same_json(left: Any, right: Any):
    try:
        return private_io.canonical(left) == private_io.canonical(right)
    except (ValueError, TypeError, OverflowError, RecursionError):
        return False


def _bundle(bundle: CatalogBundle):
    if (
        not isinstance(bundle, CatalogBundle)
        or not 1 <= len(bundle.documents) <= MAX_DOCUMENTS
        or len({row["dataset_id"] for row in bundle.documents})
        != len(bundle.documents)
    ):
        raise ProjectionError("catalog_projection_bundle_invalid")


def _condition_mapping(actual: Mapping[str, Any] | None):
    """Accept only the fixed schema, with OpenSearch's implicit object type.

    GET _mapping may omit the top-level ``type: object`` even though PUT sent
    it. Restore only that absent key for comparison; retain every other key and
    value, and never normalize nested fields or an explicitly different type.
    """
    if type(actual) is not dict:
        return False
    if "type" not in actual:
        actual = {**actual, "type": "object"}
    return same_json(actual, filters.mapping()["properties"][filters.FIELD])


def _check_mapping(
    client: OpenSearchClient, index: str, bundle: CatalogBundle
):
    value = request_object(client, "GET", "/" + index + "/_mapping")
    if set(value) != {index}:
        raise ProjectionError("catalog_projection_index_changed")
    properties = {}
    try:
        properties = value[index]["mappings"]["properties"]
        container = properties[filters.VECTOR_PATH]
        vector = container["properties"]["vector"]
        valid = (
            container.get("type") == "nested"
            and vector.get("type") == "knn_vector"
            and type(vector.get("dimension")) is int
            and vector["dimension"] == VECTOR_DIMENSION
            and vector.get("method", {}).get("engine") in {"faiss", "lucene"}
        )
    except (KeyError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise ProjectionError("catalog_projection_vector_mapping_invalid")
    url = properties.get("url")
    if type(url) is not dict:
        raise ProjectionError("catalog_projection_mapping_changed")
    max_url_length = max(len(row["url"]) for row in bundle.documents)
    ignore_above = url.get("ignore_above", 2_147_483_647)
    if (
        url.get("type") != "keyword"
        or url.get("doc_values", True) is not True
        or url.get("normalizer") is not None
        or type(ignore_above) is not int
        or not max_url_length <= ignore_above <= 2_147_483_647
    ):
        raise ProjectionError("catalog_projection_mapping_changed")
    if not _condition_mapping(properties.get(filters.FIELD)):
        raise ProjectionError("catalog_projection_mapping_changed")
    # Without its field in the mapping, a stored word can't be found.
    if (bundle.recipe_version or 0) >= 7 and any(
        properties.get(field) != schema.TEXT for field in schema.LEXICAL_FIELDS
    ):
        raise ProjectionError("catalog_projection_mapping_changed")


def require_complete_shards(value: Mapping[str, Any]):
    if not complete_shards(value):
        raise ProjectionError("catalog_projection_partial_shards")


def _native_chunks(source: Mapping[str, Any], original_content: str):
    vectors = source.get(filters.VECTOR_PATH)
    if (
        source.get("content_chunk_status") != "done"
        or type(vectors) is not list
        or not 1 <= len(vectors) <= MAX_CHUNKS_PER_DOCUMENT
    ):
        raise ProjectionError("catalog_projection_vectors_incomplete")
    try:
        native = chunks.validate(
            source.get("content"), vectors, original_content
        )
    except ValueError as error:
        code = (
            "catalog_projection_vector_invalid"
            if str(error) == "catalog_chunk_vectors_invalid"
            else "catalog_projection_chunk_content_invalid"
        )
        raise ProjectionError(code) from None
    return native


def _inventory_page(
    client: OpenSearchClient,
    index: str,
    start: int,
    count: int,
    *,
    source: bool | list[str] | None = None,
    size: int = PAGE_SIZE,
    query: dict[str, Any] | None = None,
):
    """One complete, untimed page of the index in URL order."""
    response = request_object(
        client,
        "POST",
        "/" + index + "/_search",
        {
            "from": start,
            "size": size,
            # Canonical, unique URLs retain their order across segment
            # merges.
            "sort": [{"url": "asc"}],
            "track_total_hits": True,
            "seq_no_primary_term": True,
            "_source": list(SOURCE_FIELDS) if source is None else source,
            "query": {"match_all": {}} if query is None else query,
        },
    )
    require_complete_shards(response)
    if (
        response.get("timed_out") is not False
        or response.get("terminated_early", False) is not False
    ):
        raise ProjectionError("catalog_projection_partial_search")
    hits = response.get("hits", {})
    total = hits.get("total") if type(hits) is dict else None
    rows = hits.get("hits") if type(hits) is dict else None
    if (
        not same_json(total, {"value": count, "relation": "eq"})
        or type(rows) is not list
        or len(rows) != min(size, count - start)
    ):
        raise ProjectionError("catalog_projection_inventory_incomplete")
    return rows


def _check_conditions(
    source: Mapping[str, Any], metadata: Mapping[str, Any], bundle_id: str
):
    extent = {key: source[key] for key in EXTENT_FIELDS if key in source}
    if not same_json(extent, schema.spatial_values(metadata)):
        raise ProjectionError("catalog_projection_document_changed")
    if source.get(spatial.INFERRED_COUNTY) != metadata.get("inferred_county"):
        raise ProjectionError("catalog_projection_county_changed")
    if not same_json(
        source.get(filters.FIELD), filters.metadata(metadata, bundle_id)
    ):
        raise ProjectionError("catalog_projection_document_changed")


def _check_row(row: Mapping[str, Any], index: str):
    """Check the index and the version of a row."""
    if (
        row.get("_index") != index
        or type(row.get("_seq_no")) is not int
        or row["_seq_no"] < 0
        or type(row.get("_primary_term")) is not int
        or row["_primary_term"] < 1
    ):
        raise ProjectionError("catalog_projection_inventory_changed")


def _identify(
    row: Mapping[str, Any],
    index: str,
    bundle: CatalogBundle,
    previous_url: str | None,
):
    if type(row) is not dict or type(row.get("_source")) is not dict:
        raise ProjectionError("catalog_projection_document_invalid")
    _check_row(row, index)
    source = row["_source"]
    identifier = source.get("dataset_id")
    document = (
        bundle.by_id.get(identifier) if type(identifier) is str else None
    )
    if document is None or row.get("_id") != identifier:
        raise ProjectionError("catalog_projection_inventory_changed")
    url = document["url"]
    if (
        source.get("url") != url
        or row.get("sort") != [url]
        or previous_url is not None
        and url <= previous_url
        or source.get("depositar_bundle_id") != bundle.bundle_id
        or source.get("depositar_document_sha256")
        != bundle.by_url[url]["depositar_document_sha256"]
    ):
        raise ProjectionError("catalog_projection_inventory_changed")
    return identifier, document, source


def _identified_rows(
    client: OpenSearchClient,
    bundle: CatalogBundle,
    index: str,
    *,
    full_source: bool = False,
    identity_only: bool = False,
) -> Iterator[tuple[str, Mapping[str, Any], dict[str, Any]]]:
    count = len(bundle.documents)
    seen = set()
    size = IDENTITY_PAGE_SIZE if identity_only else PAGE_SIZE
    fields = IDENTITY_FIELDS if identity_only else SOURCE_FIELDS
    previous_url = None
    for start in range(0, count, size):
        rows = _inventory_page(
            client,
            index,
            start,
            count,
            source=full_source or list(fields),
            size=size,
        )
        for row in rows:
            identifier, document, source = _identify(
                row, index, bundle, previous_url
            )
            if identifier in seen:
                raise ProjectionError("catalog_projection_inventory_changed")
            seen.add(identifier)
            previous_url = document["url"]
            yield identifier, document, source
    if seen != bundle.by_id.keys():
        raise ProjectionError("catalog_projection_inventory_incomplete")


def verify_inventory(
    client: OpenSearchClient, bundle: CatalogBundle, index: str
):
    """Check every stored identity and digest without reading text."""
    _bundle(bundle)
    require_index(index)
    for _ in _identified_rows(client, bundle, index, identity_only=True):
        pass


def _inventory(
    client: OpenSearchClient,
    bundle: CatalogBundle,
    index: str,
    *,
    capture: Callable[[str, str, list[str], list[dict[str, Any]]], None]
    | None = None,
    verify_payload: Callable[[str, Mapping[str, Any]], None] | None = None,
):
    reused = {}
    vector_hashes, chunk_count = {}, 0
    for identifier, document, source in _identified_rows(
        client, bundle, index, full_source=verify_payload is not None
    ):
        if any(
            not same_json(source.get(key), list(document[key]))
            for key in ("role", "label", "virtual_host")
        ):
            raise ProjectionError("catalog_projection_inventory_changed")
        _check_conditions(
            source,
            bundle.condition_metadata[identifier],
            bundle.bundle_id,
        )
        if not same_json(
            source.get("resource_context"),
            mutable_json(document["resource_context"]),
        ):
            raise ProjectionError(
                "catalog_projection_resource_context_changed"
            )
        native = _native_chunks(source, document["content"])
        _check_document(source, document, bundle.recipe_version)
        if verify_payload is not None:
            verify_payload(identifier, source)
        vectors = native[filters.VECTOR_PATH]
        chunk_count += len(vectors)
        # Bind the chunk boundaries to the order of the vectors.
        vector_hashes[identifier] = canonical_json_sha256(native)
        if capture is not None:
            capture(
                identifier, document["content"], native["content"], vectors
            )
        reused[identifier] = source["depositar_embedding_reused"]
    vector_digest = canonical_json_sha256(sorted(vector_hashes.items()))
    return sum(reused.values()), chunk_count, vector_digest


def _check_document(
    source: Mapping[str, Any],
    document: Mapping[str, Any],
    recipe_version: int | None,
):
    expected = {
        "content": chunks.split(document["content"]),
        "title": document["title"],
        "important_content": document["important_content"],
    }
    if (recipe_version or 0) >= 7:
        expected |= schema.lexical_values(document)
    if (
        any(source.get(key) != value for key, value in expected.items())
        or type(source.get("depositar_embedding_reused")) is not bool
    ):
        raise ProjectionError("catalog_projection_document_changed")


def _vector_report(
    bundle: CatalogBundle, index: str, count: int, vector_digest: str
):
    return {
        "schema_version": 1,
        "status": "ready",
        "index": index,
        "bundle_id": bundle.bundle_id,
        "manifest_sha256": bundle.manifest_sha256,
        "document_count": len(bundle.documents),
        "inventory_verified": True,
        "vector_state_verified": True,
        "vector_dimension": VECTOR_DIMENSION,
        "vector_chunk_count": count,
        "vectors_sha256": vector_digest,
        "inventory_sha256": canonical_json_sha256(
            bundle.expected_inventory_entries
        ),
    }


def complete_state_digest(bundle: CatalogBundle):
    """Retain the terminal partition digest used by legacy query receipts."""
    return canonical_json_sha256(
        {
            "document_count": len(bundle.documents),
            "done_entries": bundle.expected_inventory_entries,
            "pending_entries": [],
        }
    )


def verify_vectors(
    client: OpenSearchClient,
    bundle: CatalogBundle,
    index: str,
    *,
    capture: Callable[[str, str, list[str], list[dict[str, Any]]], None]
    | None = None,
    counters: dict[str, int] | None = None,
    verify_payload: Callable[[str, Mapping[str, Any]], None] | None = None,
):
    """Read all actual vectors and catalog identities, without changing the
    index.

    The caller independently binds this bounded client to the sealed catalog
    runtime and holds the operation lock. This proves the observed index, not
    scheduler/token/helper cleanup or deployment authorization. The complete
    partition digest uses the vector-pass algorithm, not a new count-only
    encoding, so a host facade can compare the durable checkpoint.
    A trusted capture sink receives each validated native payload while paging;
    it must defer publishing its manifest until the complete returned proof has
    been compared with the sealed query authority.
    """
    _bundle(bundle)
    if capture is not None and not callable(capture):
        raise ProjectionError("catalog_projection_capture_invalid")
    require_index(index)
    _check_mapping(client, index, bundle)
    reused, chunks, digest = _inventory(
        client,
        bundle,
        index,
        capture=capture,
        verify_payload=verify_payload,
    )
    if counters is not None:
        counters.update(
            reused_documents=reused,
            computed_documents=len(bundle.documents) - reused,
        )
    _check_mapping(client, index, bundle)
    return {
        **_vector_report(bundle, index, chunks, digest),
        "acl_verified": True,
        "done_count": len(bundle.documents),
        "pending_count": 0,
        "after_state_sha256": complete_state_digest(bundle),
    }
