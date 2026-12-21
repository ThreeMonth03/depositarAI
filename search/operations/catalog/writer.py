"""Build one exact index using complete, create-only catalog documents."""

import hashlib
from itertools import islice
import os
import time

from search.catalog import embedding, spatial
from search.catalog.policy import SHA256_RE
from search.serialization import strict_json
from search.catalog.codec import _json_wire_copy
from search.catalog.index_name import catalog_index
from search.operations.catalog import chunks, commands, projection, schema
from search.operations.catalog.policy import RuntimeError
from search.operations.catalog.transport import MAX_REQUEST_BYTES
from search.operations.shared import private_io
from search.planning import index_filters as filters
from search.transport.http import UrllibTransport


PAGE = 8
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


def _require(valid, code):
    if not valid:
        raise RuntimeError(code)


def source_fields(bundle, document, digest):
    """Bind document data and projection before any vector is applied."""
    metadata = bundle.condition_metadata[document["dataset_id"]]
    extent = metadata.get("extent", spatial.UNKNOWN)
    shape = extent.get("shape")
    codes = extent.get("codes")
    county = metadata.get("inferred_county")
    return {
        spatial.PROVENANCE: extent["provenance"],
        **({spatial.FIELD: _json_wire_copy(shape)} if shape else {}),
        **({spatial.TOWNSHIPS: list(codes)} if codes else {}),
        **({spatial.INFERRED_COUNTY: county} if county else {}),
        **{key: _json_wire_copy(document[key]) for key in DOCUMENT_FIELDS},
        "depositar_bundle_id": bundle.bundle_id,
        "depositar_document_sha256": digest,
        "content_chunk_status": "done",
        filters.FIELD: filters.metadata(
            bundle.condition_metadata[document["dataset_id"]], bundle.bundle_id
        ),
    }


def _batched(iterable, limit):
    items = iter(iterable)
    while batch := list(islice(items, limit)):
        yield batch


def _index(client, index, recipe, *, create=False, write_block=False):
    definition = schema.index_definition()
    if write_block:
        definition["settings"]["index"]["blocks.write"] = True
    definition["mappings"]["_meta"] = {"catalog_build_sha256": recipe}
    path = "/" + index
    status, value = projection.request(client, "GET", path)
    if create and status == 404:
        status, value = projection.request(client, "PUT", path, definition)
        _require(
            status == 200
            and type(value) is dict
            and value.get("acknowledged") is True
            and value.get("shards_acknowledged") is True
            and value.get("index") == index,
            "catalog_direct_index_create_ack_invalid",
        )
        status, value = projection.request(client, "GET", path)
    _require(
        status == 200 and type(value) is dict and set(value) == {index},
        "catalog_direct_index_response_invalid",
    )
    _require(
        schema.matches(definition, value[index]),
        "catalog_direct_index_schema_mismatch",
    )


def _digest(document):
    return hashlib.sha256(private_io.canonical(document)).hexdigest()


class Intents:
    """Keep a digest per ID and retain the payload until read-back succeeds."""

    def __init__(self, directory, recipe):
        self.directory = directory
        self.recipe = recipe

    def _name(self, identifier):
        return _digest(identifier) + ".json"

    def read(self, identifier):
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

    def _validate(self, value):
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

    def _write(self, identifier, value, *, replace=False):
        private_io.write_json(
            self.directory,
            self._name(identifier),
            value,
            replace=replace,
            max_bytes=MAX_REQUEST_BYTES + 1024,
        )

    def intend(self, document):
        self._write(
            document["dataset_id"],
            {
                "recipe": self.recipe,
                "sha256": _digest(document),
                "pending": document,
            },
        )
        return document

    def verify(self, identifier, document, *, compact=False):
        value = self.read(identifier)
        if value is None or _digest(document) != value["sha256"]:
            raise RuntimeError("catalog_direct_readback_intent_mismatch")
        if compact and "pending" in value:
            del value["pending"]
            self._write(identifier, value, replace=True)


def _expect_document(actual, data, content):
    _require(
        type(actual) is dict
        and set(actual)
        == {
            *data,
            "content",
            filters.VECTOR_PATH,
            "depositar_embedding_reused",
        }
        and projection.same_json({key: actual[key] for key in data}, data)
        and actual["content"] == content
        and type(actual["depositar_embedding_reused"]) is bool,
        "catalog_direct_document_mismatch",
    )
    chunks.validate(content, actual[filters.VECTOR_PATH], "".join(content))


def _post(client, path, code, payload=None, **options):
    status, value = projection.request(
        client, "POST", path, payload, **options
    )
    _require(status == 200 and type(value) is dict, code)
    return value


def _existing(client, index, identities):
    response = _post(
        client,
        "/" + index + "/_mget",
        "catalog_direct_mget_request_failed",
        {"ids": list(identities)},
    )
    rows = response.get("docs")
    if type(rows) is not list or len(rows) != len(identities):
        raise RuntimeError("catalog_direct_mget_count_mismatch")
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


def _bulk(client, index, identifiers, body):
    response = _post(
        client,
        "/" + index + "/_bulk",
        "catalog_direct_bulk_request_failed",
        body.decode(),
        ndjson=True,
    )
    rows = response.get("items")
    if (
        response.get("errors") is not False
        or type(rows) is not list
        or len(rows) != len(identifiers)
    ):
        raise RuntimeError("catalog_direct_bulk_response_invalid")
    for identifier, row in zip(identifiers, rows, strict=True):
        item = row.get("create") if type(row) is dict else None
        _require(
            type(item) is dict
            and set(row) == {"create"}
            and item.get("_index") == index
            and item.get("_id") == identifier
            and type(item.get("status")) is int
            and item.get("status") == 201
            and item.get("result") == "created"
            and "error" not in item,
            "catalog_direct_bulk_item_invalid",
        )
        _require(
            projection.complete_shards(item),
            "catalog_direct_bulk_shards_invalid",
        )


def _write(client, index, documents):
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


# This runs inside the verified OpenSearch namespace, which already has
# Python for its health check. Use stdin for catalog text and fixed loopback
# HTTP with no proxies or redirects.
_LOOPBACK_REQUEST = """
import http.client
import sys

limit = 2 * 1024**2
body = sys.stdin.buffer.read(limit + 1)
if len(body) > limit:
    sys.exit(1)
client = http.client.HTTPConnection(
    "127.0.0.1", 11434, timeout=float(sys.argv[2])
)
client.request("POST" if body else "GET", sys.argv[1], body or None,
               {"Content-Type": "application/json"})
reply = client.getresponse()
data = reply.read(limit + 1)
if reply.status != 200 or len(data) > limit:
    sys.exit(1)
sys.stdout.buffer.write(data)
"""


def slot_embedding(context, runtime, deadline):
    def request(path, payload):
        body = (
            "" if payload is None else private_io.canonical(payload).decode()
        )
        seconds = min(180, deadline - time.monotonic())
        _require(
            seconds > 0 and len(body.encode()) <= 2 * 1024**2,
            "catalog_direct_embedding_request_invalid",
        )
        if "service" in context:
            peer = runtime.get("embedding_peer", "127.0.0.1")
            return embedding.json_request(
                UrllibTransport(),
                f"http://{peer}:11434" + path,
                payload,
                timeout=seconds,
            )
        raw = commands.command_output(
            context["runner"],
            [
                "docker",
                "exec",
                "-i",
                runtime["container_ids"]["opensearch-search"],
                "python3",
                "-I",
                "-c",
                _LOOPBACK_REQUEST,
                path,
                str(seconds),
            ],
            timeout=seconds,
            input_text=body,
        )
        return strict_json(raw.encode())

    manifest = embedding.catalog_manifest(context["compose"])
    service = context.get("service", {})
    if "donor_manifest_sha256" in service or service.get("bootstrap") is True:
        # Previously rendered staging Jobs give the sidecar one CPU.
        num_thread = service.get("embedding_cpu", 1)
        _require(
            type(num_thread) is int and 1 <= num_thread <= 3,
            "catalog_shadow_embedding_cpu_invalid",
        )
        return SlotEmbedding(
            request, manifest, num_thread=num_thread, max_inputs=8
        )
    return SlotEmbedding(request, manifest)


class SlotEmbedding:
    def __init__(
        self,
        request,
        expected=None,
        *,
        num_thread=embedding.DEFAULT_NUM_THREADS,
        max_inputs=embedding.MAX_EMBED_INPUTS,
    ):
        self.request = request
        self.num_thread = num_thread
        self.max_inputs = max_inputs
        embedding.verify_model(self.request("/api/tags", None), expected)

    def __call__(self, inputs):
        for group in _batched(inputs, self.max_inputs):
            yield from embedding.decode(
                self.request(
                    "/api/embed",
                    embedding.request_payload(
                        group, truncate=True, num_thread=self.num_thread
                    ),
                ),
                len(group),
            )


def _writes(pending, donor, embed):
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


def _batch(client, index, data, donor, embed, intents):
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

    intended = retry + [
        intents.intend(document) for document in _writes(pending, donor, embed)
    ]
    _write(client, index, intended)
    written = [document["dataset_id"] for document in intended]
    if written:
        for identifier, actual in zip(
            written, _existing(client, index, written), strict=True
        ):
            intents.verify(identifier, actual, compact=True)
    return len(written)


def write_documents(
    client,
    bundle,
    *,
    recipe,
    intent_root,
    donor,
    embed,
    limit,
    deadline,
    generation=None,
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


def verify_blocked(client, bundle, *, recipe, intent_root, generation=None):
    """Recheck the blocked index against its original intents."""
    index = catalog_index(bundle.bundle_id, generation)
    _index(client, index, recipe, write_block=True)
    fd = private_io.open_directory(intent_root)
    try:
        return _verified(client, bundle, index, Intents(fd, recipe), 0)
    finally:
        os.close(fd)


def _build(client, bundle, intents, donor, embed, limit, deadline, index):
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
        projection.complete_shards(refresh),
        "catalog_direct_refresh_shards_invalid",
    )
    result = _verified(verify, bundle, index, intents, written)
    _index(verify, index, intents.recipe)
    return result


def _verified(client, bundle, index, intents, written):
    counters = {}
    proof = projection.verify_vectors(
        client, bundle, index, counters=counters, verify_payload=intents.verify
    )
    return {**proof, **counters, "written_this_invocation": written}
