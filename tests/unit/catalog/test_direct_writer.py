"""Exercise the direct schema, chunking, and interrupted bulk readback."""

import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from search.api.retrieval.index import IndexClient
from search.catalog import embedding, spatial
from search.catalog.index_name import catalog_index, valid_catalog_index
from search.operations.catalog import (
    chunks,
    embedding_probe,
    execution,
    projection,
    reuse,
    schema,
    vectors,
    writer,
)
from search.operations.catalog.policy import (
    RuntimeError as CatalogRuntimeError,
)
from search.operations.catalog.transport import OFF_INDEX, _operation
from search.operations.shared import private_io
from search.operations.shared.paths import repository_root
from search.planning import index_filters as filters
from tests.unit.catalog.test_projection import make_bundle

# The production catalog-staging probe imports fixtures from this module.
if "pytest" in sys.modules:
    import pytest

    pytestmark = pytest.mark.unit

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


class WriterTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.bundle = make_bundle(
            Path(directory.name),
            count=2,
            overrides={1: {"notes": "涵蓋地區：雲林縣。"}},
        )
        self.intents = Path(directory.name) / "intents"
        self.index = Index(self.bundle)
        self.inputs = []

    def test_compose_wall_budget_includes_donor_discovery(self):
        context = {
            "root": self.intents.parent,
            "bundle": self.bundle,
            "compose": {},
        }
        clock = Mock()
        clock.monotonic.return_value = 1000

        def load_materials(_context):
            clock.monotonic.return_value += 50
            return "fixture-admin", b"fixture-ca"

        def discover_donor(_context):
            clock.monotonic.return_value += 200
            return Mock()

        def write_documents(*_args, deadline, **_kwargs):
            self.assertEqual(2200, deadline - clock.monotonic())
            return {"status": "checkpoint"}

        with (
            patch.object(vectors, "time", clock),
            patch.object(vectors, "_inputs", return_value={}),
            patch.object(
                vectors, "_direct_gate", side_effect=FileNotFoundError
            ),
            patch.object(execution, "require_runtime", return_value=({}, {})),
            patch.object(vectors.connection, "peers", return_value={}),
            patch.object(vectors.connection, "materials", load_materials),
            patch.object(reuse, "donor_lookup", discover_donor),
            patch.object(writer, "slot_embedding"),
            patch.object(writer, "write_documents", write_documents),
        ):
            report = vectors._build(context, 1, 2400, None)
        self.assertEqual("checkpoint", report["status"])

    def test_writer_requires_a_recorded_identity_to_match_its_configuration(
        self,
    ):
        recorded = chunks.embedding_identity(
            {embedding.CATALOG_MANIFEST: embedding.C1_MODEL_DIGEST}
        )
        context = {
            "bundle": replace(self.bundle, embedding_identity=recorded),
            "compose": {},
        }
        with self.assertRaisesRegex(
            CatalogRuntimeError, "catalog_vector_inputs_changed"
        ):
            vectors._donor(
                context, None, None, None, deadline=0, bootstrap=True
            )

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
        self.assertEqual(2, published.stat().st_nlink)
        fd = private_io.open_directory(self.intents)
        try:
            record = writer.Intents(fd, "a" * 64).read("fixture")
            self.assertEqual(["text"], record["pending"]["content"])
        finally:
            os.close(fd)
        self.assertEqual(1, published.stat().st_nlink)
        self.assertEqual([published], list(self.intents.iterdir()))

    def test_ambiguous_write_resumes_and_counts_origins(self):
        self.index.interrupted = True
        with self.assertRaisesRegex(projection.ProjectionError, "transport"):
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
        with self.assertRaises(projection.ProjectionError):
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
        with self.assertRaisesRegex(projection.ProjectionError, "changed"):
            projection.verify_vectors(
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
        projection.verify_projection(client, self.bundle, self.index.index)
        del first[county]
        with self.assertRaisesRegex(projection.ProjectionError, "county"):
            projection.verify_projection(client, self.bundle, self.index.index)
        first[county] = "10013"
        with self.assertRaisesRegex(projection.ProjectionError, "county"):
            projection.verify_projection(client, self.bundle, self.index.index)
        first[county] = "10009"
        second[county] = "10009"
        with self.assertRaisesRegex(projection.ProjectionError, "county"):
            projection.verify_projection(client, self.bundle, self.index.index)

    def test_donor_requires_ordered_chunk_equality(self):
        row = self.bundle.documents[0]
        original = row["content"]
        entry = {
            "dataset_id": row["dataset_id"],
            "record_sha256": "b" * 64,
            "content_sha256": reuse._content_sha256(original),
        }
        sources = [
            {
                "exported": Path("/unused/vector-cache"),
                "manifest": {"entries": [entry]},
                "titles": {row["dataset_id"]: row["title"]},
            }
        ]
        context = {
            "bundle": self.bundle,
            "compose": {
                "services": {
                    "ollama-embedding": {
                        "image": "fixture",
                        "environment": {},
                    },
                }
            },
        }
        native = {
            "content": [original],
            "content_chunk_vector": [{"vector": VECTOR}],
        }
        with (
            patch.object(reuse, "_sources", return_value=sources),
            patch.object(reuse, "_load_record", return_value=native),
        ):
            lookup = reuse.donor_lookup(context)
            identifier = row["dataset_id"]
            self.assertIsNone(lookup(identifier, [original[:1], original[1:]]))
            self.assertEqual(
                native["content_chunk_vector"], lookup(identifier, [original])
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
            CatalogRuntimeError, "^catalog_direct_mget_count_mismatch$"
        ):
            list(writer._existing(client, "index", ["id"]))

        client.request.return_value = (200, {"errors": False, "items": []})
        with self.assertRaisesRegex(
            CatalogRuntimeError, "^catalog_direct_bulk_response_invalid$"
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

    def test_running_legacy_receipt_must_match_the_terminal_checkpoint(self):
        identity = {"bundle_id": "a" * 64, "manifest_sha256": "b" * 64}
        recipe, image, state = "c" * 64, "sha256:" + "d" * 64, "e" * 64
        bound = {
            **identity,
            "recipe_sha256": recipe,
            "run_id": "f" * 32,
        }
        terminal = {
            **bound,
            "status": "completed",
            "pass_number": 1,
            "admin_image_id": image,
            "helper_removed_verified": True,
            "expected_before_state_sha256": None,
            "result": {
                **bound,
                "status": "complete-clean",
                "done_count": 1,
                "pending_count": 0,
                "document_count": 1,
                "after_state_sha256": state,
            },
        }
        vectors._verify_legacy_passes(
            [terminal], terminal, identity, recipe, image, state, 1
        )
        terminal["result"]["recipe_sha256"] = "0" * 64
        with self.assertRaisesRegex(
            vectors.RuntimeError, "completion_evidence_missing"
        ):
            vectors._verify_legacy_passes(
                [terminal], terminal, identity, recipe, image, state, 1
            )

    def test_legacy_donor_requires_the_pinned_release_and_document_request(
        self,
    ):
        profile = reuse._direct_profile(
            {
                "services": {
                    "ollama-embedding": {
                        "image": "ollama",
                        "environment": {
                            "DEPOSITAR_EMBEDDING_MODEL": reuse.LEGACY_MODEL
                        },
                    }
                },
            }
        )
        option = "-Dfess.system.content_chunker.embedding.ollama."
        legacy = {
            **profile,
            "schema_version": 1,
            "fess_sources": reuse.LEGACY_SOURCES,
            "fess_build_arguments": reuse.LEGACY_BUILD_ARGUMENTS,
            "fess_environment": {
                "FESS_PLUGINS": "",
                "FESS_JAVA_OPTS": " ".join(
                    option + setting
                    for setting in (
                        "document.prefix=",
                        "query.prefix=",
                        "model=" + reuse.LEGACY_MODEL,
                        "api.url=http://127.0.0.1:11434",
                    )
                ),
            },
        }
        self.assertTrue(reuse._compatible_profile(profile, legacy))
        self.assertFalse(
            reuse._compatible_profile(
                profile, {**legacy, "fess_build_arguments": {}}
            )
        )

    def test_exact_names_bind_bundle_and_legacy_names_remain_readable(self):
        bundle = "a" * 64
        self.assertTrue(valid_catalog_index(catalog_index(bundle), bundle))
        self.assertFalse(valid_catalog_index(catalog_index(bundle), "b" * 64))
        self.assertTrue(valid_catalog_index("fess.20261210161000", bundle))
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

    def test_loopback_probe_handles_get_post_and_read_limits(self):
        for body, status, data, expected in (
            (b"", 200, b"reply", "GET"),
            (b"{}", 200, b"reply", "POST"),
            (b"{}", 503, b"upstream failure", None),
            (b"{}", 200, b"x" * (2 * 1024**2 + 1), None),
            (b"x" * (2 * 1024**2 + 1), 200, b"", None),
        ):
            received = io.BytesIO()
            with (
                self.subTest(size=len(body), status=status, method=expected),
                patch.object(
                    sys, "stdin", SimpleNamespace(buffer=io.BytesIO(body))
                ),
                patch.object(sys, "stdout", SimpleNamespace(buffer=received)),
                patch.object(
                    embedding_probe.http.client, "HTTPConnection"
                ) as connect,
            ):
                client = connect.return_value
                reply = client.getresponse.return_value
                reply.status, reply.read.return_value = status, data
                if expected is None:
                    with self.assertRaises(SystemExit):
                        embedding_probe.main("/api/tags", 3)
                    self.assertEqual(b"", received.getvalue())
                else:
                    embedding_probe.main("/api/tags", 3)
                    connect.assert_called_once_with(
                        "127.0.0.1", 11434, timeout=3
                    )
                    client.request.assert_called_once_with(
                        expected,
                        "/api/tags",
                        body or None,
                        {"Content-Type": "application/json"},
                    )
                    self.assertEqual(data, received.getvalue())

    def test_loopback_probe_entry_point_passes_path_and_timeout(self):
        script = Path(embedding_probe.__file__)
        received = io.BytesIO()
        with (
            patch.object(sys, "argv", [str(script), "/api/tags", "0.25"]),
            patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO())),
            patch.object(sys, "stdout", SimpleNamespace(buffer=received)),
            patch.object(
                embedding_probe.http.client, "HTTPConnection"
            ) as connect,
        ):
            client = connect.return_value
            reply = client.getresponse.return_value
            reply.status, reply.read.return_value = 200, b"{}"
            runpy.run_path(str(script), run_name="__main__")

        connect.assert_called_once_with("127.0.0.1", 11434, timeout=0.25)
        client.request.assert_called_once_with(
            "GET", "/api/tags", None, {"Content-Type": "application/json"}
        )
        self.assertEqual(b"{}", received.getvalue())

    def test_document_writer_and_query_api_share_embedding_contract(self):
        calls = []

        container = "a" * 64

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

        def runner(argv, *, timeout, input_text):
            self.assertEqual(["docker", "exec", "-i", container], argv[:4])
            self.assertIn('"127.0.0.1", 11434', argv[-3])
            self.assertLessEqual(timeout, 180)
            payload = json.loads(input_text) if input_text else None
            body = respond(argv[-2], payload)
            return subprocess.CompletedProcess(argv, 0, json.dumps(body), "")

        embed = writer.slot_embedding(
            {"runner": runner, "compose": {}},
            {"container_ids": {"opensearch-search": container}},
            time.monotonic() + 200,
        )
        fields = {"dataset_id": "fixture", "title": "水質"}
        documents = list(
            writer._writes(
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
                "options": {"num_gpu": 0, "num_thread": 8},
            },
            calls[1][1],
        )

        client = IndexClient.__new__(IndexClient)
        self.enterContext(
            patch(
                "search.api.retrieval.index.service_address",
                return_value=EMBEDDING_ORIGIN,
            )
        )
        client.embedding_transport = object()

        def send(_transport, url, payload=None):
            return respond(url.removeprefix(EMBEDDING_ORIGIN), payload)

        with patch.object(client, "json_request", side_effect=send):
            self.assertEqual([vector], client.embed(["水質"]))
        self.assertEqual(
            {
                "input": ["task: search result | query: 水質"],
                "model": embedding.MODEL,
                "truncate": False,
                "options": {"num_gpu": 0, "num_thread": 8},
                "keep_alive": -1,
            },
            calls[-1][1],
        )
        properties = schema.index_definition()["mappings"]["properties"]
        vector_mapping = properties[filters.VECTOR_PATH]["properties"][
            "vector"
        ]
        self.assertEqual(768, vector_mapping["dimension"])
        self.assertEqual(768, len(vector))

    def test_c1_and_a_refuse_each_others_vectors(self):
        compose = {
            "services": {
                "ollama-embedding": {
                    "image": embedding.IMAGE,
                    "environment": {
                        "DEPOSITAR_EMBEDDING_MODEL": embedding.MODEL
                    },
                }
            }
        }
        c1_compose = {
            **compose,
            embedding.CATALOG_MANIFEST: embedding.C1_MODEL_DIGEST,
        }
        a = reuse._direct_profile(compose)
        c1 = reuse._direct_profile(c1_compose)
        self.assertEqual(a["request"], c1["request"])
        self.assertNotEqual(
            execution.digest_record(a), execution.digest_record(c1)
        )
        client = IndexClient.__new__(IndexClient)
        self.enterContext(
            patch(
                "search.api.retrieval.index.service_address",
                return_value=EMBEDDING_ORIGIN,
            )
        )
        client.embedding_transport = object()
        for expected, mismatched in ((a, c1), (c1, a)):
            self.assertFalse(reuse._compatible_profile(expected, mismatched))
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
                patch.dict(
                    os.environ, embedding.api_environment(manifest), clear=True
                ),
                patch.object(
                    client, "json_request", return_value=tags
                ) as request,
                self.assertRaisesRegex(
                    ValueError, "embedding identity mismatch"
                ),
            ):
                client.embed(["fixture"])
            request.assert_called_once()
