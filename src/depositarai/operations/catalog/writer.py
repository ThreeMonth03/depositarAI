"""Build one exact index using complete, create-only catalog documents."""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from itertools import batched, islice
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog import embedding, spatial
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.index_name import catalog_index
from depositarai.catalog.index_response import complete_shards
from depositarai.catalog.policy import SHA256_RE
from depositarai.conditions import index_fields as filters
from depositarai.operations.catalog import chunks, schema, verify_projection
from depositarai.operations.catalog.transport import MAX_REQUEST_BYTES
from depositarai.serialization import mutable_json
from depositarai.transport.http import UrllibTransport

from .errors import BulkWriteError, CatalogBuildError
from .transport import OpenSearchClient

PAGE = 8
# A visitor's search can wait for one request of a build, so each stays short.
# That also keeps a request within its 180 seconds on a machine with few cores.
INPUTS_PER_REQUEST = 8
DOCUMENT_FIELDS = (
    "dataset_id",
    "url",
    "title",
    "important_content",
    "role",
    "label",
    "virtual_host",
    "resource_context",
)


Donor = Callable[[str, list[str]], list[dict[str, Any]] | None]


def _require(valid: bool, code: str):
    if not valid:
        raise CatalogBuildError(code)


def source_fields(
    bundle: CatalogBundle, document: Mapping[str, Any], digest: str
):
    """Bind document data and projection before any vector is applied."""
    metadata = bundle.condition_metadata[document["dataset_id"]]
    extent = metadata.get("extent", spatial.UNKNOWN)
    shape = extent.get("shape")
    codes = extent.get("codes")
    county = metadata.get("inferred_county")
    return {
        spatial.PROVENANCE: extent["provenance"],
        **({spatial.FIELD: mutable_json(shape)} if shape else {}),
        **({spatial.TOWNSHIPS: list(codes)} if codes else {}),
        **({spatial.INFERRED_COUNTY: county} if county else {}),
        **{key: mutable_json(document[key]) for key in DOCUMENT_FIELDS},
        "depositar_bundle_id": bundle.bundle_id,
        "depositar_document_sha256": digest,
        "content_chunk_status": "done",
        filters.FIELD: filters.metadata(
            bundle.condition_metadata[document["dataset_id"]], bundle.bundle_id
        ),
    }


def _index(
    client: OpenSearchClient,
    index: str,
    recipe: str,
    *,
    create: bool = False,
    write_block: bool = False,
):
    definition = schema.index_definition()
    if write_block:
        definition["settings"]["index"]["blocks.write"] = True
    definition["mappings"]["_meta"] = {"catalog_build_sha256": recipe}
    path = "/" + index
    status, value = verify_projection.request(client, "GET", path)
    if create and status == 404:
        status, value = verify_projection.request(
            client, "PUT", path, definition
        )
        _require(
            status == 200
            and type(value) is dict
            and value.get("acknowledged") is True
            and value.get("shards_acknowledged") is True
            and value.get("index") == index,
            "catalog_direct_index_create_ack_invalid",
        )
        status, value = verify_projection.request(client, "GET", path)
    if status != 200 or type(value) is not dict or set(value) != {index}:
        raise CatalogBuildError("catalog_direct_index_response_invalid")
    _require(
        schema.matches(definition, value[index]),
        "catalog_direct_index_schema_mismatch",
    )


def _digest(document: Any):
    return hashlib.sha256(private_io.canonical(document)).hexdigest()


class Intents:
    """Keep a digest per ID and retain the payload until read-back succeeds."""

    def __init__(self, directory: int, recipe: str):
        self.directory = directory
        self.recipe = recipe

    def _name(self, identifier: str):
        return _digest(identifier) + ".json"

    def read(self, identifier: str):
        try:
            value = private_io.read_recoverable_json(
                self.directory,
                self._name(identifier),
                max_bytes=MAX_REQUEST_BYTES + 1024,
                verify=self._validate,
            )
        except FileNotFoundError:
            return None
        self._validate(value)
        return value

    def _validate(self, value: Mapping[str, Any]):
        _require(
            type(value) is dict
            and value.get("recipe") == self.recipe
            and type(value.get("sha256")) is str
            and SHA256_RE.fullmatch(value["sha256"]) is not None,
            "catalog_direct_intent_record_invalid",
        )
        pending = value.get("pending")
        if pending is not None:
            _require(
                _digest(pending) == value["sha256"],
                "catalog_direct_intent_digest_mismatch",
            )

    def _write(
        self,
        identifier: str,
        value: Mapping[str, Any],
        *,
        replace: bool = False,
    ):
        private_io.write_json(
            self.directory,
            self._name(identifier),
            value,
            replace=replace,
            max_bytes=MAX_REQUEST_BYTES + 1024,
        )

    def intend(self, document: dict[str, Any]):
        self._write(
            document["dataset_id"],
            {
                "recipe": self.recipe,
                "sha256": _digest(document),
                "pending": document,
            },
        )
        return document

    def verify(
        self,
        identifier: str,
        document: Mapping[str, Any] | None,
        *,
        compact: bool = False,
    ):
        value = self.read(identifier)
        if value is None or _digest(document) != value["sha256"]:
            raise CatalogBuildError("catalog_direct_readback_intent_mismatch")
        if compact and "pending" in value:
            del value["pending"]
            self._write(identifier, value, replace=True)


def _expect_document(
    actual: dict[str, Any], data: Mapping[str, Any], content: list[str]
):
    _require(
        type(actual) is dict
        and set(actual)
        == {
            *data,
            "content",
            filters.VECTOR_PATH,
            "depositar_embedding_reused",
        }
        and verify_projection.same_json(
            {key: actual[key] for key in data}, data
        )
        and actual["content"] == content
        and type(actual["depositar_embedding_reused"]) is bool,
        "catalog_direct_document_mismatch",
    )
    chunks.validate(content, actual[filters.VECTOR_PATH], "".join(content))


def _post(
    client: OpenSearchClient,
    path: str,
    code: str,
    payload: dict[str, Any] | str | None = None,
    **options: bool,
):
    return verify_projection.request_object(
        client,
        "POST",
        path,
        payload,
        failure=CatalogBuildError(code),
        **options,
    )


def _existing(client: OpenSearchClient, index: str, identities: Sequence[str]):
    response = _post(
        client,
        "/" + index + "/_mget",
        "catalog_direct_mget_request_failed",
        {"ids": list(identities)},
    )
    rows = response.get("docs")
    if type(rows) is not list or len(rows) != len(identities):
        raise CatalogBuildError("catalog_direct_mget_count_mismatch")
    for identifier, row in zip(identities, rows, strict=True):
        _require(
            type(row) is dict
            and row.get("_id") == identifier
            and row.get("_index") == index
            and "error" not in row
            and type(row.get("found")) is bool,
            "catalog_direct_mget_item_invalid",
        )
        source = row.get("_source")
        _require(
            type(source) is dict if row["found"] else "_source" not in row,
            "catalog_direct_mget_source_invalid",
        )
        yield source


def _bulk_failure(identifier: str, item: Mapping[str, Any]):
    error = item.get("error")
    kind = error.get("type") if type(error) is dict else None
    # Even an error type can contain arbitrary text from the server.
    if type(kind) is not str or kind not in {
        "mapper_parsing_exception",
        "document_parsing_exception",
        "illegal_argument_exception",
        "version_conflict_engine_exception",
        "cluster_block_exception",
        "circuit_breaking_exception",
        "rejected_execution_exception",
        "es_rejected_execution_exception",
        "unavailable_shards_exception",
    }:
        kind = "unknown"
    return {"dataset_id": identifier, "status": item["status"], "type": kind}


def _bulk_item(row: Any, index: str, identifier: str):
    item = row.get("create") if type(row) is dict else None
    if (
        type(item) is not dict
        or set(row) != {"create"}
        or item.get("_index") != index
        or item.get("_id") != identifier
        or type(item.get("status")) is not int
        or not 100 <= item["status"] <= 599
    ):
        raise CatalogBuildError("catalog_direct_bulk_item_invalid")
    return item


def _check_created(item: Mapping[str, Any]):
    if (
        item["status"] != 201
        or item.get("result") != "created"
        or "error" in item
    ):
        raise CatalogBuildError("catalog_direct_bulk_item_invalid")
    _require(
        complete_shards(item),
        "catalog_direct_bulk_shards_invalid",
    )


def _bulk(
    client: OpenSearchClient,
    index: str,
    identifiers: Sequence[str],
    body: bytearray,
):
    response = _post(
        client,
        "/" + index + "/_bulk",
        "catalog_direct_bulk_request_failed",
        body.decode(),
        ndjson=True,
    )
    rows = response.get("items")
    errors = response.get("errors")
    if (
        type(errors) is not bool
        or type(rows) is not list
        or len(rows) != len(identifiers)
    ):
        raise CatalogBuildError("catalog_direct_bulk_response_invalid")
    failures = []
    for identifier, row in zip(identifiers, rows, strict=True):
        item = _bulk_item(row, index, identifier)
        if not errors:
            _check_created(item)
        elif len(failures) < PAGE and (
            item["status"] >= 400 or "error" in item
        ):
            failures.append(_bulk_failure(identifier, item))
    if failures:
        raise BulkWriteError(failures)
    if errors:
        raise CatalogBuildError("catalog_direct_bulk_response_invalid")


def _write(
    client: OpenSearchClient,
    index: str,
    documents: Sequence[Mapping[str, Any]],
):
    body, identifiers = bytearray(), []
    for document in documents:
        identifier = document["dataset_id"]
        entry = private_io.canonical(
            {"create": {"_id": identifier}}
        ) + private_io.canonical(document)
        _require(
            len(entry) <= MAX_REQUEST_BYTES,
            "catalog_direct_bulk_entry_too_large",
        )
        if len(body) + len(entry) > MAX_REQUEST_BYTES:
            _bulk(client, index, identifiers, body)
            identifiers, body = [], bytearray()
        identifiers.append(identifier)
        body.extend(entry)
    if identifiers:
        _bulk(client, index, identifiers, body)


def slot_embedding(context: Mapping[str, Any], deadline: float):
    service = context["service"]
    peer = service.get("embedding_peer", "127.0.0.1")

    def request(path: str, payload: dict[str, Any] | None):
        body = b"" if payload is None else private_io.canonical(payload)
        seconds = min(180, deadline - time.monotonic())
        _require(
            seconds > 0 and len(body) <= 2 * 1024**2,
            "catalog_direct_embedding_request_invalid",
        )
        return embedding.json_request(
            UrllibTransport(),
            f"http://{peer}:11434" + path,
            payload,
            timeout=seconds,
        )

    manifest = embedding.catalog_manifest(context["compose"])
    return SlotEmbedding(request, manifest)


class SlotEmbedding:
    def __init__(
        self,
        request: Callable[[str, dict[str, Any] | None], dict[str, Any]],
        expected: str | None = None,
    ):
        self.request = request
        self.expected = expected
        self.verify()

    def verify(self):
        tags = self.request("/api/tags", None)
        embedding.verify_model(tags, self.expected)

    def __call__(self, inputs: Sequence[str]):
        for group in batched(inputs, INPUTS_PER_REQUEST):
            yield from embedding.decode(
                self.request(
                    "/api/embed",
                    embedding.request_payload(list(group), truncate=True),
                ),
                len(group),
            )
        try:
            self.verify()
        except ValueError:
            raise CatalogBuildError(embedding.CATALOG_MISMATCH) from None


def document_writes(
    pending: Sequence[tuple[Mapping[str, Any], list[str]]],
    donor: Donor,
    embed: Callable[[list[str]], Iterable[Sequence[float]]],
):
    data, native, misses = [], [], []
    for fields, content in pending:
        hit = donor(fields["dataset_id"], content)
        data.append({**fields, "content": content})
        native.append(hit)
        if hit is None:
            misses.extend(
                embedding.document_text(fields["title"], chunk)
                for chunk in content
            )
    computed = iter(embed(misses)) if misses else iter(())
    for document, hit in zip(data, native, strict=True):
        vector = (
            hit
            if hit is not None
            else [{"vector": next(computed)} for _ in document["content"]]
        )
        yield {
            **document,
            filters.VECTOR_PATH: vector,
            "depositar_embedding_reused": hit is not None,
        }
    _require(
        next(computed, None) is None, "catalog_direct_embedding_count_mismatch"
    )


def _batch(
    client: OpenSearchClient,
    index: str,
    data: Sequence[tuple[Mapping[str, Any], list[str]]],
    donor: Donor,
    embed: Callable[[list[str]], Iterable[Sequence[float]]],
    intents: Intents,
):
    identifiers = [record["dataset_id"] for record, _content in data]
    pending, retry = [], []
    for (fields, content), before in zip(
        data, _existing(client, index, identifiers), strict=True
    ):
        identifier = fields["dataset_id"]
        if before is not None:
            _expect_document(before, fields, content)
            intents.verify(identifier, before, compact=True)
            continue
        previous = intents.read(identifier)
        if previous is None:
            pending.append((fields, content))
        else:
            _require(
                "pending" in previous, "catalog_direct_retry_payload_missing"
            )
            _expect_document(previous["pending"], fields, content)
            retry.append(previous["pending"])

    # The encoder is checked after the last vector, and before one is saved.
    computed = list(document_writes(pending, donor, embed))
    intended = retry + [intents.intend(document) for document in computed]
    _write(client, index, intended)
    written = [document["dataset_id"] for document in intended]
    if written:
        for identifier, actual in zip(
            written, _existing(client, index, written), strict=True
        ):
            intents.verify(identifier, actual, compact=True)
    return len(written)


def write_documents(
    client: Callable[[], OpenSearchClient],
    bundle: CatalogBundle,
    *,
    recipe: str,
    intent_root: Path,
    donor: Donor,
    embed: Callable[[list[str]], Iterable[Sequence[float]]],
    limit: int,
    deadline: float,
    generation: str | None = None,
):
    """Resume against durable intents, then verify the whole index."""
    index = catalog_index(bundle.bundle_id, generation)
    fd = private_io.open_directory(intent_root, create=True)
    try:
        return _build(
            client,
            bundle,
            Intents(fd, recipe),
            donor,
            embed,
            limit,
            deadline,
            index,
        )
    finally:
        os.close(fd)


def verify_blocked(
    client: OpenSearchClient,
    bundle: CatalogBundle,
    *,
    recipe: str,
    intent_root: Path,
    generation: str | None = None,
):
    """Recheck the blocked index against its original intents."""
    index = catalog_index(bundle.bundle_id, generation)
    _index(client, index, recipe, write_block=True)
    fd = private_io.open_directory(intent_root)
    try:
        return _verified(client, bundle, index, Intents(fd, recipe), 0)
    finally:
        os.close(fd)


def _build(
    client: Callable[[], OpenSearchClient],
    bundle: CatalogBundle,
    intents: Intents,
    donor: Donor,
    embed: Callable[[list[str]], Iterable[Sequence[float]]],
    limit: int,
    deadline: float,
    index: str,
):
    _index(client(), index, intents.recipe, create=True)
    hashes = {
        url: digest for url, _, digest in bundle.expected_inventory_entries
    }
    written = done = 0
    remaining = iter(bundle.documents)
    while documents := list(
        islice(remaining, min(PAGE, max(1, limit - written)))
    ):
        if written >= limit or deadline - time.monotonic() < 185:
            return {
                "status": "checkpoint",
                "done_count": done,
                "pending_count": len(bundle.documents) - done,
                "written_this_invocation": written,
            }
        data = [
            (
                source_fields(bundle, row, hashes[row["url"]]),
                chunks.split(row["content"]),
            )
            for row in documents
        ]
        written += _batch(client(), index, data, donor, embed, intents)
        done += len(data)
    verify = client()
    refresh = _post(
        verify,
        "/" + index + "/_refresh",
        "catalog_direct_refresh_request_failed",
    )
    _require(
        complete_shards(refresh),
        "catalog_direct_refresh_shards_invalid",
    )
    result = _verified(verify, bundle, index, intents, written)
    _index(verify, index, intents.recipe)
    return result


def _verified(
    client: OpenSearchClient,
    bundle: CatalogBundle,
    index: str,
    intents: Intents,
    written: int,
):
    counters = {}
    proof = verify_projection.verify_vectors(
        client, bundle, index, counters=counters, verify_payload=intents.verify
    )
    return {**proof, **counters, "written_this_invocation": written}
