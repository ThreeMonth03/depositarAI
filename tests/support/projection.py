"""Build a sealed catalog and simulate its paginated index projection."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from depositarai.catalog.build import builder
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.index_name import catalog_index
from depositarai.conditions import index_fields as filters
from depositarai.operations.catalog import chunks
from depositarai.serialization import mutable_json
from tests.metadata_sync.sync_fixture import dataset

INDEX = catalog_index("a" * 64)
OTHER_INDEX = catalog_index("b" * 64)


def make_bundle(root, count=101, *, resource_context=None, overrides=None):
    source = root / "snapshot.jsonl"
    rows = []
    for number in range(1, count + 1):
        row = dataset(
            number,
            extras=[
                {"key": "temporal_start", "value": "2020"},
                {"key": "temporal_end", "value": "2022"},
            ],
            **(overrides or {}).get(number, {}),
        )
        entries = (resource_context or {}).get(row["id"], [])
        if entries:
            row["resources"] = [
                {
                    "id": entry["context"]["resource_id"],
                    "name": entry["context"]["name"],
                    "format": entry["context"]["format"],
                    "url": "https://data.depositar.io/"
                    + entry["context"]["resource_id"],
                }
                for entry in entries
            ]
        rows.append(row)
    source.write_text("".join(json.dumps(row) + "\n" for row in rows))
    destination = root / "bundles"
    destination.mkdir(mode=0o700)
    report = builder.build_bundle(
        source, destination, resource_context=resource_context
    )
    return CatalogBundle.load(
        Path(report["bundle_path"]),
        expected_manifest_sha256=report["manifest_sha256"],
    )


def shards():
    return {"total": 1, "successful": 1, "failed": 0}


class ProjectionClient:
    """Faithful enough to catch missing paging, not a server."""

    def __init__(self, bundle):
        self.bundle = bundle
        self.mapping = {
            INDEX: {
                "mappings": {
                    "properties": {
                        "url": {"type": "keyword"},
                        filters.VECTOR_PATH: {
                            "type": "nested",
                            "properties": {
                                "vector": {
                                    "type": "knn_vector",
                                    "dimension": 768,
                                    "method": {"engine": "lucene"},
                                }
                            },
                        },
                        **filters.mapping()["properties"],
                    }
                }
            }
        }
        self.rows = []
        hashes = {
            url: digest for url, _, digest in bundle.expected_inventory_entries
        }
        for number, row in enumerate(bundle.documents):
            source = {
                key: row[key]
                for key in ("dataset_id", "url", "title", "important_content")
            }
            content = chunks.split(row["content"])
            source.update(
                {
                    key: list(row[key])
                    for key in ("role", "label", "virtual_host")
                }
            )
            source.update(
                {
                    "depositar_bundle_id": bundle.bundle_id,
                    "depositar_document_sha256": hashes[row["url"]],
                    "content_chunk_status": "done",
                    "content": content,
                    filters.VECTOR_PATH: [
                        {"vector": [1.0] + [0.0] * 767} for _ in content
                    ],
                    "depositar_embedding_reused": False,
                    "resource_context": mutable_json(row["resource_context"]),
                    filters.FIELD: filters.metadata(
                        bundle.condition_metadata[row["dataset_id"]],
                        bundle.bundle_id,
                    ),
                }
            )
            self.rows.append(
                {
                    "_index": INDEX,
                    "_id": row["dataset_id"],
                    "_seq_no": number,
                    "_primary_term": 1,
                    "_source": source,
                }
            )
        self.calls = []
        self.scans = 0
        self.search_fault = None
        self.mapping_fault = None
        self.reorder_between_pages = False

    def request(self, method, path, payload=None, **kwargs):
        self.calls.append((method, path, copy.deepcopy(payload), kwargs))
        operations = {
            ("GET", "/" + INDEX + "/_mapping"): self._read_mapping,
            ("POST", "/" + INDEX + "/_search"): self._search,
        }
        operation = operations.get((method, path))
        if operation is None:
            raise AssertionError("unexpected fixed operation")
        return operation(payload, kwargs)

    def _read_mapping(self, _payload, _kwargs):
        response = copy.deepcopy(self.mapping)
        if self.mapping_fault:
            self.mapping_fault(response)
        return 200, response

    def _search(self, payload, _kwargs):
        start, size = payload["from"], payload["size"]
        if start == 0:
            self.scans += 1
        if payload["sort"] == [{"url": "asc"}]:
            ordered = sorted(self.rows, key=lambda row: row["_source"]["url"])
            rows = copy.deepcopy(ordered[start : start + size])
            for row in rows:
                row["sort"] = [row["_source"]["url"]]
        else:
            raise AssertionError("unexpected inventory sort")
        response = {
            "timed_out": False,
            "_shards": shards(),
            "hits": {
                "total": {"value": len(self.rows), "relation": "eq"},
                "hits": rows,
            },
        }
        if self.reorder_between_pages:
            self.rows.reverse()
        if self.search_fault:
            self.search_fault(response, start, self.scans)
        return 200, response
