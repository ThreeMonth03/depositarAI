"""Build a sealed index response and a ranked stand-in for OpenSearch."""

import unittest
from functools import partial
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.retrieval import index
from depositarai.catalog import spatial
from depositarai.catalog.index_name import catalog_index, scoped_query_user
from depositarai.catalog.policy import (
    CATALOG_LABEL,
    CATALOG_SEARCH_ROLE,
    CATALOG_VIRTUAL_HOST,
)
from depositarai.conditions import index_fields
from tests.support.dataset_fixtures import CONDITIONS, IDS, condition_document
from tests.support.sealed_catalog_fixture import (
    index_response,
    indexed_documents,
    search_index,
)

INDEX = catalog_index("a" * 64)
BINDING = {"index": INDEX, "username": scoped_query_user(INDEX)}


class IndexCase(unittest.TestCase):
    def setUp(self):
        self.doc = {
            "dataset_id": IDS[0],
            "url": "https://data.depositar.io/dataset/a",
            "role": ["Rdepositar_search"],
            "label": ["catalog"],
            "virtual_host": ["catalog"],
            "resource_context": [],
            "depositar_document_sha256": "c" * 64,
        }
        self.bundle = SimpleNamespace(
            documents=[self.doc],
            by_id={IDS[0]: self.doc},
            bundle_id="a" * 64,
            manifest_sha256="b" * 64,
            recipe_version=6,
            condition_metadata={IDS[0]: condition_document("2025", "2025")},
            embedding_identity=None,
        )
        self.source = {
            **self.doc,
            index_fields.FIELD: index_fields.metadata(
                self.bundle.condition_metadata[IDS[0]], "a" * 64
            ),
        }
        self.response = {
            "timed_out": False,
            "_shards": {"total": 5, "successful": 5, "failed": 0},
            "hits": {
                "total": {"value": 1, "relation": "eq"},
                "hits": [
                    {
                        "_id": IDS[0],
                        "_index": INDEX,
                        "_score": 1.0,
                        "_source": self.source,
                    }
                ],
            },
        }

    def check_hits(self, response):
        return index.validate_hits(
            response, self.bundle, INDEX, CONDITIONS, set()
        )


class RecallCase(unittest.TestCase):
    """Both recall branches exclude withdrawn datasets in the index query.

    A stand-in OpenSearch applies each request's own filters to forty
    ranked documents and returns the best ``size`` that pass, as an
    efficient kNN filter and the outer filter do.
    """

    def setUp(self):
        self.build_index(40)

    def build_index(self, size):
        documents, metadata = [], {}
        for number in range(1, size + 1):
            identifier = f"00000000-0000-4000-8000-{number:012d}"
            url = f"https://data.depositar.io/dataset/ranked-{number}"
            documents.append(
                {
                    "dataset_id": identifier,
                    "url": url,
                    "role": [CATALOG_SEARCH_ROLE],
                    "label": [CATALOG_LABEL],
                    "virtual_host": [CATALOG_VIRTUAL_HOST],
                    "resource_context": [],
                    "depositar_document_sha256": "c" * 64,
                }
            )
            metadata[identifier] = condition_document("2025", "2025")
        self.bundle = SimpleNamespace(
            documents=documents,
            by_id={row["dataset_id"]: row for row in documents},
            bundle_id="a" * 64,
            manifest_sha256="b" * 64,
            recipe_version=6,
            condition_metadata=metadata,
        )
        self.indexed = list(indexed_documents(self.bundle))
        self.ids = [row["dataset_id"] for row in documents]

    def opensearch(self, _transport, _url, body, *, authorization):
        index_name = _url.split("/")[-2] if _url else INDEX
        return search_index(body, self.indexed, index_name)

    response = staticmethod(partial(index_response, index_name=INDEX))

    def client(self, withdrawn):
        client = index.IndexClient.__new__(index.IndexClient)
        client.bundle = self.bundle
        client.binding = BINDING
        client.origin = "https://opensearch-search:9200"
        client.transport = object()
        client.excluded = frozenset(withdrawn)
        client.by_id = {
            row["dataset_id"]: row for row in self.bundle.documents
        }
        return client

    def recall(self, client, branch, conditions=None):
        vector = [0.1] * 768 if branch == "vector" else None
        area = {"place": "region:北部"} if client.area_ids is not None else {}
        with (
            patch.object(index, "read_secret", return_value="fixture"),
            patch.object(client, "json_request", side_effect=self.opensearch),
        ):
            hits = client.retrieve("氣候", conditions or area, branch, vector)
        return [identifier for identifier, _ in hits]

    def give_metadata(self, position, date, file):
        meta = condition_document(date, date, formats=[file])
        self.bundle.condition_metadata[self.ids[position]] = meta
        fields = index_fields.metadata(meta, self.bundle.bundle_id)
        flat, source = self.indexed[position]
        source[index_fields.FIELD] = fields
        flat.update(
            {f"{index_fields.FIELD}.{k}": v for k, v in fields.items()}
        )

    def area_client(self, unknown, inside):
        self.indexed = self.indexed[: unknown + inside]
        for flat, _ in self.indexed[:unknown]:
            flat[spatial.PROVENANCE] = "unknown"
        members = self.ids[unknown : unknown + inside]
        for (flat, _), member in zip(
            self.indexed[unknown:], members, strict=True
        ):
            flat[spatial.TOWNSHIPS] = ["65000100"]
            flat[spatial.PROVENANCE] = "inferred_region"
            self.bundle.condition_metadata[member]["extent"] = {
                "provenance": "inferred_region",
                "codes": ("65000100",),
            }
        client = self.client(())
        client.area_ids = set(members)
        client.area_filter = index.area_filter("region:北部")
        return client

    def search_response(self, body):
        return self.opensearch(None, None, body, authorization="fixture")
