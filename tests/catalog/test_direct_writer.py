"""Exercise the direct schema, chunking, and interrupted bulk readback."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from depositarai import private_io
from depositarai.api.retrieval.index import IndexClient, load_binding
from depositarai.api.shared.setup_errors import SetupError
from depositarai.catalog import embedding, policy, spatial
from depositarai.catalog.index_name import catalog_index, valid_catalog_index
from depositarai.conditions import index_fields as filters
from depositarai.operations.catalog import (
    access,
    build_index,
    build_inputs,
    chunks,
    reuse,
    schema,
    verify_projection,
    writer,
)
from depositarai.operations.catalog.errors import (
    CatalogBuildError,
)
from depositarai.operations.catalog.transport import OFF_INDEX, _operation
from depositarai.operations.shared.paths import repository_root
from tests.support.projection import make_bundle

VECTOR = [1.0] + [0.0] * 767
SHARDS = {"total": 1, "successful": 1, "failed": 0}
EMBEDDING_ORIGIN = "http://depositarai.test"


class Index:
    def __init__(self, bundle):
        self.index = catalog_index(bundle.bundle_id)
        self.definition = None
        self.documents = {}
        self.interrupted = False

    def request(self, method, path, payload, **options):
        if method == "GET" and path == "/" + self.index:
            if self.definition is None:
                return 404, {}
            definition = self.definition
            return 200, {
                self.index: {
                    "mappings": definition["mappings"],
                    "settings": {
                        "index": {
                            **definition["settings"]["index"],
                            "analysis": definition["settings"]["analysis"],
                        }
                    },
                }
            }
        if path.endswith("/_mapping"):
            if self.definition is None:
                return 404, {}
            return 200, {self.index: {"mappings": self.definition["mappings"]}}
        if method == "PUT":
            self.definition = payload
            return 200, {
                "acknowledged": True,
                "shards_acknowledged": True,
                "index": self.index,
            }
        handlers = {
            "_bulk": self.bulk,
            "_mget": self.mget,
            "_search": self.search,
            "_refresh": lambda _: (200, {"_shards": SHARDS}),
        }
        assert options.get("ndjson", False) == path.endswith("/_bulk")
        return handlers[path.rsplit("/", 1)[1]](payload)

    def bulk(self, payload):
        items = []
        lines = map(json.loads, payload.splitlines())
        for action, doc in zip(lines, lines, strict=True):
            identifier = action["create"]["_id"]
            assert identifier == doc["dataset_id"]
            assert identifier not in self.documents
            self.documents[identifier] = doc
            if self.interrupted:
                raise ConnectionResetError
            items.append(
                {
                    "create": {
                        **self.row(identifier),
                        "status": 201,
                        "result": "created",
                        "_shards": SHARDS,
                    }
                }
            )
        return 200, {"errors": False, "items": items}

    def row(self, identifier):
        return {"_index": self.index, "_id": identifier}

    def mget(self, payload):
        return 200, {
            "docs": [
                {
                    **self.row(identifier),
                    "found": identifier in self.documents,
                    **(
                        {"_source": self.documents[identifier]}
                        if identifier in self.documents
                        else {}
                    ),
                }
                for identifier in payload["ids"]
            ]
        }

    def search(self, payload):
        ordered = sorted(
            self.documents.items(), key=lambda item: item[1]["url"]
        )
        start = payload["from"]
        fields = payload.get("_source", True)
        return 200, {
            "_shards": SHARDS,
            "timed_out": False,
            "hits": {
                "total": {"value": len(ordered), "relation": "eq"},
                "hits": [
                    {
                        **self.row(identifier),
                        "sort": [doc["url"]],
                        "_seq_no": number,
                        "_primary_term": 1,
                        "_source": (
                            doc
                            if fields is True
                            else {
                                key: doc[key] for key in fields if key in doc
                            }
                        ),
                    }
                    for number, (identifier, doc) in enumerate(
                        ordered[start : start + payload["size"]]
                    )
                ],
            },
        }


class RecordingIndex(Index):
    """Record the calls, and block the writes after the last one."""

    def __init__(self, bundle):
        super().__init__(bundle)
        self.calls = []
        self.persist_block = True

    def request(self, method, path, payload, **options):
        self.calls.append((method, path))
        if path.endswith("/_block/write"):
            if self.persist_block:
                self.definition["settings"]["index"]["blocks.write"] = "true"
            return 200, {"acknowledged": True, "shards_acknowledged": True}
        if path.endswith("/_search") and "ids" in payload["query"]:
            identifiers = payload["query"]["ids"]["values"]
            hits = [
                self.row(key) for key in identifiers if key in self.documents
            ]
            return 200, {
                "_shards": SHARDS,
                "timed_out": False,
                "hits": {
                    "total": {"relation": "eq", "value": len(hits)},
                    "hits": hits,
                },
            }
        return super().request(method, path, payload, **options)


class WriterTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.bundle = make_bundle(
            Path(directory.name),
            count=2,
            overrides={
                1: {
                    "notes": "涵蓋地區：雲林縣。",
                    "groups": ["Coastal surveys", "濕地 / Wetlands"],
                }
            },
        )
        self.intents = Path(directory.name) / "intents"
        self.index = Index(self.bundle)
        self.inputs = []

    def test_the_search_fields_hold_what_the_sealed_document_says(self):
        self.build()
        document = self.bundle.documents[0]
        stored = self.index.documents[document["dataset_id"]]
        self.assertEqual(
            ["Coastal surveys", "濕地 / Wetlands"], stored["groups"]
        )
        for field, value in (
            ("groups", stored["groups"][::-1]),
            ("column_words", None),
        ):
            with (
                self.subTest(field=field),
                patch.dict(stored, {field: value}),
                self.assertRaisesRegex(
                    verify_projection.ProjectionError, "document_changed"
                ),
            ):
                verify_projection.verify_vectors(
                    self.index, self.bundle, self.index.index
                )

    def test_wall_budget_includes_reading_the_routed_vectors(self):
        context = {
            "root": self.intents.parent,
            "bundle": self.bundle,
            "service": {"index_peer": "192.0.2.7"},
        }
        clock = Mock()
        clock.monotonic.return_value = 1000

        def load_materials(_context):
            clock.monotonic.return_value += 50
            return "fixture-admin", b"fixture-ca"

        def read_routed(*_args):
            clock.monotonic.return_value += 200
            return Mock(), 0

        def write_documents(*_args, deadline, **_kwargs):
            self.assertEqual(2200, deadline - clock.monotonic())
            return {"status": "checkpoint"}

        with (
            patch.object(build_index, "time", clock),
            patch.object(build_index, "_inputs", return_value={"index": ""}),
            patch.object(
                build_index, "_direct_gate", side_effect=FileNotFoundError
            ),
            patch.object(
                build_index.admin_secret, "materials", load_materials
            ),
            patch.object(build_index, "OpenSearchClient"),
            patch.object(build_index, "_donor", read_routed),
            patch.object(build_index, "_admit", return_value=0),
            patch.object(build_index, "_blocked", return_value=False),
            patch.object(writer, "slot_embedding"),
            patch.object(writer, "write_documents", write_documents),
        ):
            report = build_index._build(context, 2400, None)
        self.assertEqual("checkpoint", report["status"])

    def test_writer_requires_a_recorded_identity_to_match_its_configuration(
        self,
    ):
        recorded = chunks.embedding_identity(
            {embedding.CATALOG_MANIFEST: embedding.R07_MODEL_DIGEST}
        )
        context = {
            "bundle": replace(self.bundle, embedding_identity=recorded),
            "embedding": {},
        }
        with self.assertRaisesRegex(
            CatalogBuildError, "catalog_vector_inputs_changed"
        ):
            build_index._donor(context, None, None, None, deadline=0)

    def build(self, *, limit=10):
        def embed(inputs):
            self.inputs.extend(inputs)
            return [VECTOR for _ in inputs]

        def donor(identifier, content):
            if identifier == self.bundle.documents[0]["dataset_id"]:
                return [{"vector": VECTOR} for _ in content]
            return None

        return writer.write_documents(
            lambda: self.index,
            self.bundle,
            recipe="a" * 64,
            intent_root=self.intents,
            donor=donor,
            embed=embed,
            limit=limit,
            deadline=time.monotonic() + 300,
        )

    def test_document_vectors_follow_their_chunks_across_a_reused_row(self):
        pending = [
            ({"dataset_id": "a", "title": "river"}, ["upper", "lower"]),
            ({"dataset_id": "b", "title": "lake"}, ["depth"]),
            ({"dataset_id": "c", "title": "coast"}, ["tide"]),
        ]
        reused = [{"vector": VECTOR}]

        def donor(identifier, content):
            return reused if identifier == "b" else None

        vectors = {
            embedding.document_text("river", "upper"): [1.0],
            embedding.document_text("river", "lower"): [2.0],
            embedding.document_text("coast", "tide"): [3.0],
        }

        def embed(inputs):
            return [vectors[text] for text in inputs]

        rows = list(writer.document_writes(pending, donor, embed))
        self.assertEqual(
            [{"vector": [1.0]}, {"vector": [2.0]}],
            rows[0][filters.VECTOR_PATH],
        )
        self.assertEqual(reused, rows[1][filters.VECTOR_PATH])
        self.assertEqual([{"vector": [3.0]}], rows[2][filters.VECTOR_PATH])

    def test_a_night_takes_fifty_new_datasets_or_five_percent(self):
        for documents, new, allowed in (
            (60, 50, True),
            (60, 51, False),
            (1019, 51, False),
            (1020, 51, True),
            (3700, 185, True),
            (3700, 186, False),
        ):
            row = {"dataset_id": "1", "content": "text"}
            bundle = Mock(documents=[row] * documents)
            known = [None] * new + [[VECTOR]] * (documents - new)
            service = {"document_count": documents, "active": {}}
            refusal = self.assertRaisesRegex(
                CatalogBuildError, "catalog_datasets_to_embed_limit"
            )
            with (
                self.subTest(documents=documents, new=new),
                nullcontext() if allowed else refusal,
            ):
                donor = Mock(side_effect=known)
                self.assertEqual(
                    new, build_index._admit(bundle, donor, service)
                )

    def test_binding_checks_the_catalog_before_a_matching_service(self):
        path = self.intents.parent / "binding.json"
        path.write_text(
            json.dumps(access._binding(self.bundle, self.index.index))
        )
        path.chmod(0o600)
        original = chunks.embedding_identity({})
        tuned = chunks.embedding_identity(
            {embedding.CATALOG_MANIFEST: embedding.R07_MODEL_DIGEST}
        )
        with patch.dict(
            os.environ, {embedding.API_MANIFEST: embedding.R07_MODEL_DIGEST}
        ):
            load_binding(path, replace(self.bundle, embedding_identity=tuned))
            for identity in (
                None,
                original,
                tuned._replace(model="other"),
            ):
                with (
                    self.subTest(identity=identity),
                    self.assertRaisesRegex(
                        SetupError, "^catalog_embedding_mismatch$"
                    ),
                ):
                    load_binding(
                        path, replace(self.bundle, embedding_identity=identity)
                    )

    def test_query_profile_is_part_of_the_binding(self):
        path = self.intents.parent / "binding.json"
        path.write_text(
            json.dumps(access._binding(self.bundle, self.index.index))
        )
        path.chmod(0o600)
        identity = chunks.embedding_identity({})
        self.assertEqual(
            identity.input_sha256,
            "43e19f2754e58d507063119e645ecefed033b523e73d0d30505b2614dd7c1042",
        )
        for changed in (
            identity._replace(dimensions=256),
            identity._replace(query_prefix="other"),
        ):
            with self.assertRaisesRegex(
                SetupError, "^catalog_embedding_mismatch$"
            ):
                load_binding(
                    path, replace(self.bundle, embedding_identity=changed)
                )

    def build_with_encoder(self, digests):
        """Build with an encoder that reports these digests in turn."""

        def request(path, payload):
            if path == "/api/tags":
                model = {"name": embedding.MODEL, "digest": digests.pop(0)}
                return {"models": [model]}
            return {
                "model": embedding.MODEL,
                "embeddings": [VECTOR] * len(payload["input"]),
            }

        return writer.write_documents(
            lambda: self.index,
            self.bundle,
            recipe="a" * 64,
            intent_root=self.intents,
            donor=lambda *_: None,
            embed=writer.SlotEmbedding(request),
            limit=1,
            deadline=time.monotonic() + 300,
        )

    def test_vectors_of_a_changed_encoder_are_never_saved(self):
        good, other = embedding.MODEL_DIGEST, embedding.R07_MODEL_DIGEST
        with self.assertRaisesRegex(
            CatalogBuildError, "^catalog_embedding_mismatch$"
        ):
            self.build_with_encoder([good, other])
        self.assertEqual({}, self.index.documents)
        self.assertEqual([], list(self.intents.iterdir()))
        self.build_with_encoder([good, good])
        self.assertEqual(1, len(self.index.documents))

    def test_an_interrupted_build_goes_on_with_the_same_encoder(self):
        good = embedding.MODEL_DIGEST
        self.index.interrupted = True
        with self.assertRaises(verify_projection.ProjectionError):
            self.build_with_encoder([good, good])
        self.index.interrupted = False
        self.build_with_encoder([good, good])
        result = self.build_with_encoder([good, good])
        self.assertEqual(2, result.get("done_count", 2))
        self.assertEqual(2, len(self.index.documents))

    def test_checkpoint_restarts_with_the_remaining_document(self):
        first = self.build(limit=1)
        self.assertEqual("checkpoint", first["status"])
        self.assertEqual((1, 1), (first["done_count"], first["pending_count"]))
        self.assertEqual(1, len(self.index.documents))
        resumed = self.build(limit=1)
        self.assertEqual(1, resumed["written_this_invocation"])
        self.assertEqual(2, resumed["done_count"])

    def test_resume_after_the_intent_link_is_published(self):
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                str(
                    Path(__file__).with_name("fixtures")
                    / "interrupt_published_intent.py"
                ),
                str(self.intents),
                str(repository_root()),
            ],
            timeout=15,
        )
        self.assertEqual(75, result.returncode)
        (published,) = self.intents.glob("*.json")
        self.assertEqual(
            published.stem,
            "87ebf2e944ee267daa6d72290549a99290da4f0514b34b3fe02fbe5d49a62eac",
        )
        self.assertEqual(2, published.stat().st_nlink)
        fd = private_io.open_directory(self.intents)
        try:
            record = writer.Intents(fd, "a" * 64).read("fixture")
            self.assertEqual(["text"], record["pending"]["content"])
        finally:
            os.close(fd)
        self.assertEqual(1, published.stat().st_nlink)
        self.assertEqual([published], list(self.intents.iterdir()))

    def test_resume_rejects_changed_pending_content(self):
        fd = private_io.open_directory(self.intents, create=True)
        try:
            intents = writer.Intents(fd, "a" * 64)
            intents.intend({"dataset_id": "fixture", "content": ["text"]})
            (saved,) = self.intents.glob("*.json")
            record = json.loads(saved.read_text())
            record["pending"]["content"] = ["changed"]
            saved.write_bytes(private_io.canonical(record))
            with self.assertRaisesRegex(ValueError, "intent_digest_mismatch"):
                intents.read("fixture")
        finally:
            os.close(fd)

    def test_ambiguous_write_resumes_and_counts_origins(self):
        self.index.interrupted = True
        with self.assertRaisesRegex(
            verify_projection.ProjectionError, "transport"
        ):
            self.build()
        self.assertEqual(1, len(self.index.documents))
        self.index.interrupted = False
        self.inputs.clear()
        result = self.build()
        self.assertEqual(1, result["reused_documents"])
        self.assertEqual(1, result["computed_documents"])
        self.assertEqual(1, result["written_this_invocation"])
        self.assertEqual([], self.inputs)
        fields = self.index.definition["mappings"]["properties"]
        self.assertEqual(
            filters.mapping()["properties"][filters.FIELD],
            fields[filters.FIELD],
        )
        self.assertEqual(
            768,
            fields[filters.VECTOR_PATH]["properties"]["vector"]["dimension"],
        )

    def test_changed_vector_or_origin_is_rejected_after_lost_ack(self):
        self.index.interrupted = True
        with self.assertRaises(verify_projection.ProjectionError):
            self.build()
        self.index.interrupted = False
        document = next(iter(self.index.documents.values()))
        document[filters.VECTOR_PATH][0]["vector"][0] = 2.0
        with self.assertRaisesRegex(ValueError, "readback_intent_mismatch"):
            self.build()
        document[filters.VECTOR_PATH][0]["vector"][0] = 1.0
        document["depositar_embedding_reused"] = False
        with self.assertRaisesRegex(ValueError, "readback_intent_mismatch"):
            self.build()

    def test_effective_recipe_is_verified_when_resuming(self):
        self.build(limit=1)
        definition = self.index.definition
        prop = definition["mappings"]["properties"]
        for mapping, key, value in (
            (prop["content"], "analyzer", "standard"),
            (
                prop[filters.VECTOR_PATH]["properties"]["vector"]["method"],
                "space_type",
                "l2",
            ),
            (definition["settings"]["index"], "number_of_replicas", "1"),
            (
                definition["settings"]["analysis"]["char_filter"][
                    "mapping_filter"
                ],
                "mappings_path",
                "changed",
            ),
        ):
            with self.subTest(key=key), patch.dict(mapping, {key: value}):
                with self.assertRaisesRegex(
                    ValueError, "index_schema_mismatch"
                ):
                    self.build()

    def test_readback_rejects_wrong_text(self):
        self.build()
        document = next(iter(self.index.documents.values()))
        document["title"] = "changed"
        with self.assertRaisesRegex(
            verify_projection.ProjectionError, "changed"
        ):
            verify_projection.verify_vectors(
                IndexProxy(self.index), self.bundle, self.index.index
            )

    def test_projection_checks_county_against_sealed_metadata(self):
        self.build()
        first, second = (
            self.index.documents[doc["dataset_id"]]
            for doc in self.bundle.documents
        )
        county = spatial.INFERRED_COUNTY
        self.assertEqual("10009", first[county])
        self.assertNotIn(county, second)
        client = IndexProxy(self.index)
        verify_projection.verify_vectors(client, self.bundle, self.index.index)
        del first[county]
        with self.assertRaisesRegex(
            verify_projection.ProjectionError, "county"
        ):
            verify_projection.verify_vectors(
                client, self.bundle, self.index.index
            )
        first[county] = "10013"
        with self.assertRaisesRegex(
            verify_projection.ProjectionError, "county"
        ):
            verify_projection.verify_vectors(
                client, self.bundle, self.index.index
            )
        first[county] = "10009"
        second[county] = "10009"
        with self.assertRaisesRegex(
            verify_projection.ProjectionError, "county"
        ):
            verify_projection.verify_vectors(
                client, self.bundle, self.index.index
            )


class IndexProxy:
    def __init__(self, index):
        self.request = index.request


class ContractTests(unittest.TestCase):
    def test_create_and_verify_captured_opensearch_index(self):
        # GET /<index> from the pinned 3.8 image, with synthetic identities.
        fixture = Path(__file__).with_name("fixtures") / (
            "opensearch-3.8-get-index.json"
        )
        response = json.loads(fixture.read_bytes())
        ((index, observed),) = response.items()
        properties = observed["mappings"]["properties"]
        # Model the county keyword added by this recipe in the 3.8 response.
        properties[spatial.INFERRED_COUNTY] = {"type": "keyword"}
        # Model the search fields of recipe 7, without stored offsets.
        text = dict(properties["title"])
        del text["term_vector"]
        properties |= dict.fromkeys(schema.LEXICAL_FIELDS, text)
        # Model recipe 5's two scored chains in the captured response.
        analysis = observed["settings"]["index"]["analysis"]
        analysis["char_filter"]["twd_number"] = {
            "type": "pattern_replace",
            "pattern": r"(?<![A-Za-z0-9_])TWD[ -]97(?![A-Za-z0-9_])",
            "replacement": "TWD97",
        }
        for name in ("standard_analyzer", "standard_search_analyzer"):
            analysis["analyzer"][name]["char_filter"].append("twd_number")
        client = Mock()
        client.request.side_effect = [
            (404, None),
            (
                200,
                {
                    "acknowledged": True,
                    "shards_acknowledged": True,
                    "index": index,
                },
            ),
            (200, response),
        ]
        writer._index(client, index, "a" * 64, create=True)
        self.assertEqual(
            ["GET", "PUT", "GET"],
            [call.args[0] for call in client.request.call_args_list],
        )

        client.request.side_effect = None
        client.request.return_value = (200, response)
        minhash = observed["mappings"]["properties"]["content_minhash_bits"]
        settings = observed["settings"]["index"]
        for target, change in (
            (properties, {spatial.INFERRED_COUNTY: {"type": "text"}}),
            (minhash, {"copy_bits_to": ["title"]}),
            (minhash, {"copy_bits_to": None}),
            (settings, {"knn.memory_optimized_search": "true"}),
            (settings, {"similarity": {"default": {"type": "boolean"}}}),
            (settings["replication"], {"type": "SEGMENT"}),
            (settings, {"replication.type": "DOCUMENT"}),
        ):
            with self.subTest(change=change), patch.dict(target, change):
                with self.assertRaisesRegex(
                    ValueError, "index_schema_mismatch"
                ):
                    writer._index(client, index, "a" * 64)

    def test_bulk_errors_require_a_complete_ordered_reply(self):
        client = Mock()
        ids = ["one", "two"]
        items = [
            {
                "create": {
                    "_index": "index",
                    "_id": key,
                    "status": 400,
                    "error": {"type": "private text"},
                }
            }
            for key in ids
        ]
        for invalid in (items[:1], items[::-1]):
            client.request.return_value = (
                200,
                {"errors": True, "items": invalid},
            )
            with self.assertRaises(CatalogBuildError) as caught:
                writer._bulk(client, "index", ids, bytearray())
            self.assertFalse(hasattr(caught.exception, "failures"))
        client.request.return_value = (200, {"errors": True, "items": items})
        with self.assertRaises(CatalogBuildError) as caught:
            writer._bulk(client, "index", ids, bytearray())
        self.assertNotIn("private text", str(vars(caught.exception)))
        self.assertEqual(
            [
                {"dataset_id": key, "status": 400, "type": "unknown"}
                for key in ids
            ],
            caught.exception.failures,
        )

    def test_index_write_rejects_missing_response_items(self):
        client = Mock()
        client.request.return_value = (200, {"errors": False})
        with self.assertRaisesRegex(ValueError, "mget_count_mismatch"):
            list(writer._existing(client, "index", ["id"]))
        with self.assertRaisesRegex(ValueError, "bulk_response_invalid"):
            writer._bulk(client, "index", ["id"], b"")

    def test_index_write_rejects_mismatched_response_counts(self):
        client = Mock()
        client.request.return_value = (200, {"docs": []})
        with self.assertRaisesRegex(
            CatalogBuildError, "^catalog_direct_mget_count_mismatch$"
        ):
            list(writer._existing(client, "index", ["id"]))

        client.request.return_value = (200, {"errors": False, "items": []})
        with self.assertRaisesRegex(
            CatalogBuildError, "^catalog_direct_bulk_response_invalid$"
        ):
            writer._bulk(client, "index", ["id"], b"")

    def test_mget_requires_source_for_found_document(self):
        client = Mock()
        client.request.return_value = (
            200,
            {"docs": [{"_index": "index", "_id": "id", "found": True}]},
        )
        with self.assertRaisesRegex(ValueError, "mget_source_invalid"):
            list(writer._existing(client, "index", ["id"]))

    def test_only_exact_names_bind_a_bundle(self):
        bundle = "a" * 64
        self.assertTrue(valid_catalog_index(catalog_index(bundle), bundle))
        self.assertFalse(valid_catalog_index(catalog_index(bundle), ""))
        with self.assertRaisesRegex(ValueError, "generation"):
            catalog_index(bundle, generation="")
        self.assertFalse(valid_catalog_index(catalog_index(bundle), "b" * 64))
        self.assertFalse(valid_catalog_index("fess.20261210161000", bundle))
        _operation("POST", OFF_INDEX)
        _operation("POST", "/" + catalog_index(bundle) + "/_mget")

    def test_golden_windows_from_pinned_java_tests(self):
        cases = (
            ("A" * 799 + "😀B", [799, 2]),
            (
                "これは最初の文です。これは二番目の文です。これは三番目の文です。"
                * 85,
                [800, 800, 800, 320],
            ),
            ("x" + "\n" * 1600, [800, 800, 1]),
            ("A" * 798 + "👩‍❤️‍👩" * 5 + "B" * 800, [798, 790, 40]),
        )
        for text, lengths in cases:
            actual = chunks.split(text)
            self.assertEqual(text, "".join(actual))
            self.assertEqual(lengths, list(map(len, actual)))

    def test_document_writer_and_query_api_share_embedding_contract(self):
        calls = []

        def respond(path, payload):
            calls.append((path, payload))
            return (
                {
                    "models": [
                        {
                            "name": embedding.MODEL,
                            "digest": embedding.MODEL_DIGEST,
                        }
                    ]
                }
                if path == "/api/tags"
                else {"model": embedding.MODEL, "embeddings": [VECTOR]}
            )

        def post(_transport, url, payload, *, timeout):
            self.assertLessEqual(timeout, 180)
            return respond(url.removeprefix("http://127.0.0.1:11434"), payload)

        self.enterContext(patch.object(embedding, "json_request", post))
        # On a machine with four cores, neither the writer nor the search asks
        # for more threads.
        self.enterContext(patch.object(os, "cpu_count", return_value=4))
        embed = writer.slot_embedding(
            {"service": {"active": True}, "embedding": {}},
            time.monotonic() + 200,
        )
        fields = {"dataset_id": "fixture", "title": "水質"}
        documents = list(
            writer.document_writes(
                [(fields, ["原文\n\t x "])], lambda *_args: None, embed
            )
        )
        vector = documents[0][filters.VECTOR_PATH][0]["vector"]
        self.assertEqual(VECTOR, vector)
        self.assertEqual("/api/tags", calls[0][0])
        self.assertEqual("/api/embed", calls[1][0])
        self.assertEqual(
            {
                "input": ["title: 水質 | text: 原文\n\t x "],
                "model": embedding.MODEL,
                "truncate": True,
                "options": {"num_gpu": 0, "num_thread": 4},
            },
            calls[1][1],
        )

        client = IndexClient.__new__(IndexClient)
        self.enterContext(
            patch(
                "depositarai.api.retrieval.index.service_address",
                return_value=EMBEDDING_ORIGIN,
            )
        )
        client.embedding_transport = object()

        def send(_transport, url, payload=None):
            return respond(url.removeprefix(EMBEDDING_ORIGIN), payload)

        self.enterContext(
            patch.object(client, "json_request", side_effect=send)
        )
        self.assertEqual([vector], client.embed(["水質"]))
        self.assertEqual(
            {
                "input": ["task: search result | query: 水質"],
                "model": embedding.MODEL,
                "truncate": False,
                "options": {"num_gpu": 0, "num_thread": 4},
                "keep_alive": -1,
            },
            calls[-1][1],
        )
        with patch.object(os, "cpu_count", return_value=64):
            for ask in (embed, client.embed):
                self.assertEqual([vector], list(ask(["水質"])))
                payload = [sent for path, sent in calls if "embed" in path][-1]
                self.assertEqual(8, payload["options"]["num_thread"])
        properties = schema.index_definition()["mappings"]["properties"]
        vector_mapping = properties[filters.VECTOR_PATH]["properties"][
            "vector"
        ]
        self.assertEqual(768, vector_mapping["dimension"])
        self.assertEqual(768, len(vector))

    def test_r07_and_the_base_refuse_each_others_vectors(self):
        compose = {
            "services": {
                "ollama-embedding": {
                    "image": "ollama/ollama@sha256:" + "a" * 64,
                    "environment": {
                        "DEPOSITAR_EMBEDDING_MODEL": embedding.MODEL
                    },
                }
            }
        }
        r07_compose = {
            **compose,
            embedding.CATALOG_MANIFEST: embedding.R07_MODEL_DIGEST,
        }
        directory = self.enterContext(tempfile.TemporaryDirectory())
        bundle = make_bundle(Path(directory), count=1)
        service = {
            "project": "test",
            "revision": "a" * 40,
            "bundle": str(
                next((Path(directory) / "bundles").glob("sha256-*"))
            ),
            "manifest_sha256": bundle.manifest_sha256,
            "document_count": len(bundle.documents),
            "state": directory,
            "embedding": r07_compose,
        }
        context = build_inputs.service_context(service)
        profile = build_index._inputs(context)["profile"]
        self.assertEqual(
            embedding.R07_MODEL_DIGEST, profile["model_manifest_sha256"]
        )
        base = reuse._direct_profile(compose)
        r07 = reuse._direct_profile(r07_compose)
        self.assertEqual(
            {**base, "model_manifest_sha256": embedding.R07_MODEL_DIGEST}, r07
        )
        client = IndexClient.__new__(IndexClient)
        self.enterContext(
            patch(
                "depositarai.api.retrieval.index.service_address",
                return_value=EMBEDDING_ORIGIN,
            )
        )
        client.embedding_transport = object()
        r07_environment = {
            embedding.API_MANIFEST: r07["model_manifest_sha256"]
        }
        for expected, mismatched, environment in (
            (base, r07, {}),
            (r07, base, r07_environment),
        ):
            manifest = expected["model_manifest_sha256"]
            tags = {
                "models": [
                    {
                        "name": embedding.MODEL,
                        "digest": mismatched["model_manifest_sha256"],
                    }
                ]
            }
            with self.assertRaisesRegex(
                ValueError, "embedding identity mismatch"
            ):
                writer.SlotEmbedding(lambda _path, _payload: tags, manifest)
            with (
                patch.dict(os.environ, environment, clear=True),
                patch.object(
                    client, "json_request", return_value=tags
                ) as request,
                self.assertRaisesRegex(
                    ValueError, "embedding identity mismatch"
                ),
            ):
                client.embed(["fixture"])
            request.assert_called_once()


def test_one_search_can_return_the_whole_catalog():
    with patch.object(policy, "MAX_DOCUMENTS", 10001):
        index = schema.index_definition()["settings"]["index"]
    assert index["max_result_window"] == 10001


def test_both_title_analyzers_close_only_the_twd_gap():
    analysis = schema.index_definition()["settings"]["analysis"]
    title = schema.TEXT
    for name in (title["analyzer"], title["search_analyzer"]):
        chain = analysis["analyzer"][name]["char_filter"]
        assert chain == ["mapping_filter", "twd_number"]
    rule = analysis["char_filter"]["twd_number"]
    assert rule["type"] == "pattern_replace"
    for text, expected in (
        ("TWD-97", "TWD97"),
        ("TWD 97", "TWD97"),
        ("坐標TWD-97測站", "坐標TWD97測站"),
        ("TWD97", "TWD97"),
        ("TWD-67", "TWD-67"),
        ("ATWD-97", "ATWD-97"),
        ("TWD-970", "TWD-970"),
        ("TWD-97a", "TWD-97a"),
        ("TWD 2024", "TWD 2024"),
        ("PM2 5", "PM2 5"),
        ("NO 2", "NO 2"),
        ("GIS 2024", "GIS 2024"),
    ):
        actual = re.sub(rule["pattern"], rule["replacement"], text)
        assert actual == expected
