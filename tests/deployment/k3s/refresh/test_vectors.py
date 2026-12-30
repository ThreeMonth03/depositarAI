"""Which vectors a new index takes over, and which it computes again."""

import json
import math
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import DEFAULT, patch

from depositarai.api.retrieval import index
from depositarai.api.retrieval.index import load_binding
from depositarai.catalog import embedding
from depositarai.catalog.build import identity
from depositarai.catalog.bundle import CatalogBundle
from depositarai.operations.catalog import (
    access,
    build_index,
    build_inputs,
    chunks,
    reuse,
    verify_projection,
)
from depositarai.operations.catalog import errors as catalog_errors
from depositarai.operations.deployment.refresh import (
    candidate as refresh_candidate,
)
from depositarai.operations.deployment.refresh import (
    preflight as refresh_preflight,
)
from depositarai.operations.deployment.refresh import (
    prepare,
    record,
    recovery,
    retirement,
)
from depositarai.operations.deployment.refresh import status as refresh_status
from depositarai.serialization import canonical_json
from depositarai.transport.http import HTTPResponse, UrllibTransport
from tests.support.private_files import private_text

from .stand_in_site import (
    EXTENT_A,
    EXTENT_B,
    RefreshFixture,
)


class VectorSwitchTests(RefreshFixture):
    document_count = 2

    def axes(self, inputs, *, swapped):
        vectors = []
        for text in inputs:
            vector = [0.0] * embedding.DIMENSIONS
            first = text.startswith("title: Dataset 1 |")
            vector[int(first == swapped)] = 1.0
            vectors.append(vector)
        return vectors

    def seed_vectors(self, inputs):
        return self.axes(inputs, swapped=False)

    def send(self, request, *, timeout, **options):
        if not request.url.endswith("/api/embed"):
            return super().send(request, timeout=timeout, **options)
        texts = json.loads(request.body)["input"]
        self.embedding_inputs.extend(texts)
        data = {
            "model": embedding.MODEL,
            "embeddings": self.axes(texts, swapped=True),
        }
        return HTTPResponse(200, (), json.dumps(data).encode(), request.url)

    def search(self, *, swapped):
        active = self.state()["active"]
        self.assertEqual(self.routed, active["slot"])
        bundle = CatalogBundle.load(
            Path(active["bundle_path"]),
            expected_manifest_sha256=active["manifest"],
        )
        store = self.indexes[refresh_preflight.catalog_index_name(active)]
        binding = self.root / self.routed / access.BINDING_NAME
        if self.routed == "seed":
            binding.parent.mkdir(exist_ok=True)
            private_text(
                binding, json.dumps(access._binding(bundle, store.index))
            )
        client = index.IndexClient.__new__(index.IndexClient)
        client.binding = load_binding(binding, bundle)
        client.bundle, client.excluded = bundle, set()
        client.embedding_transport = object()

        def model(_transport, url, payload=None):
            if url.endswith("/api/tags"):
                return {
                    "models": [
                        {
                            "name": embedding.MODEL,
                            "digest": embedding.MODEL_DIGEST,
                        }
                    ]
                }
            self.assertEqual(
                [embedding.QUERY_PREFIX + "water"], payload["input"]
            )
            vector = [0.0] * embedding.DIMENSIONS
            vector[int(swapped)] = 1.0
            return {"model": embedding.MODEL, "embeddings": [vector]}

        with (
            patch.object(
                index, "service_address", return_value="http://embedding.test"
            ),
            patch.object(client, "json_request", model),
            patch.object(
                client, "_search", lambda body: self.hits(store, body)
            ),
        ):
            (vector,) = client.embed(["water"])
            return client.retrieve("water", {}, "vector", vector)

    def hits(self, store, body):
        nested = body["query"]["bool"]["must"][0]["nested"]
        query = nested["query"]["knn"][index.filters.VECTOR_FIELD]["vector"]
        hits = []
        for key, doc in store.documents.items():
            vector = doc["content_chunk_vector"][0]["vector"]
            score = sum(a * b for a, b in zip(vector, query, strict=True))
            score /= math.hypot(*vector) * math.hypot(*query)
            source = {field: doc[field] for field in body["_source"]}
            hits.append({**store.row(key), "_score": score, "_source": source})
        hits.sort(key=lambda hit: hit["_score"], reverse=True)
        return {
            "timed_out": False,
            "_shards": {"total": 1, "successful": 1, "failed": 0},
            "hits": {
                "hits": hits,
                "total": {"value": len(hits), "relation": "eq"},
            },
        }

    def test_swapped_axes_keep_scores_through_promotion_and_return(self):
        for row in self.rows:
            row["notes"] = "Revised description"
        result = self.run_window()
        self.assertEqual("refreshed", result["status"])
        self.assertEqual(0, result["reused_documents"])
        first, second = (row["id"] for row in self.rows)
        expected = [(first, 1.0), (second, 0.0)]
        self.assertEqual(expected, self.search(swapped=True))
        self.assertEqual(
            [(second, 1.0), (first, 0.0)], self.search(swapped=False)
        )
        code, report = self.run_cli("--use-previous")
        self.assertEqual((0, "restored"), (code, report["status"]))
        self.assertEqual(expected, self.search(swapped=False))


class VectorReuseTests(RefreshFixture):
    def test_a_night_without_the_model_keeps_the_way_back(self):
        self.rows[0]["notes"] = "changed since the first catalog"
        self.assertEqual("refreshed", self.run_window()["status"])
        send = self.send

        def no_models(request, **options):
            answer = send(request, **options)
            if request.url.endswith("/api/tags"):
                return replace(answer, body=b'{"models": []}')
            return answer

        self.rows[0]["notes"] = "changed the next day"
        with (
            patch.object(UrllibTransport, "send", staticmethod(no_models)),
            self.assertRaisesRegex(ValueError, "embedding identity mismatch"),
        ):
            self.run_window(day=16)
        self.assertEqual("seed", self.state()["previous"]["slot"])
        code, report = self.run_cli("--use-previous")
        self.assertEqual((0, "restored"), (code, report["status"]), report)
        self.assertEqual("seed", self.routed)

    def test_recipe_bump_builds_slot_and_reuses_vectors(self):
        serving = self.cfg["seed"]
        self.extent(EXTENT_A)
        old_version = identity.RECIPE_VERSION
        with (
            patch.object(identity, "RECIPE_VERSION", old_version + 1),
            patch.object(prepare, "RECIPE_VERSION", old_version + 1),
            patch.object(refresh_candidate, "RECIPE_VERSION", old_version + 1),
            patch.object(build_inputs, "RECIPE_VERSION", old_version + 1),
        ):
            result = self.run_window()
            unchanged = self.run_window(day=16)

        active = self.state()["active"]
        self.assertEqual("refreshed", result["status"])
        self.assertEqual(
            {"added": 0, "missing": 0, "changed": 0}, result["diff"]
        )
        self.assertEqual(len(self.rows), result["reused_documents"])
        self.assertEqual([], self.embedding_inputs)
        self.assertNotEqual(serving["bundle_id"], active["bundle_id"])
        self.assertNotEqual("seed", active["slot"])
        index = self.indexes[refresh_preflight.catalog_index_name(active)]
        self.assertEqual(len(self.rows), len(index.documents))
        self.assertEqual("unchanged", unchanged["status"])

    def test_reverted_extent_builds_new_index_without_writing_seed(self):
        self.run_window()
        first = self.state()["active"]
        self.extent(EXTENT_A)
        second = self.run_window(day=16)
        self.assertEqual(len(self.rows), second["reused_documents"])
        restored = self.state()["active"]
        self.assertEqual(self.cfg["seed"]["bundle_id"], restored["bundle_id"])
        self.assertNotEqual(
            self.seed.index, refresh_preflight.catalog_index_name(restored)
        )

        self.extent(EXTENT_B)
        with patch.object(retirement, "retire"):
            self.run_window(day=17)
        state = self.state()
        active = state["active"]
        self.assertEqual(first["bundle_id"], active["bundle_id"])
        self.assertNotEqual(
            refresh_preflight.catalog_index_name(first),
            refresh_preflight.catalog_index_name(active),
        )
        self.assertNotEqual(
            self.seed.index, refresh_preflight.catalog_index_name(active)
        )
        for method, _ in self.seed.calls:
            self.assertNotIn(method, {"PUT", "DELETE"})

        alias = dict(self.cfg["seed"], slot="old-candidate")
        state.update(previous=alias, pending=alias)
        progress = refresh_status.Progress()
        retirement.retire(
            self.cluster, self.cfg, state, lambda: None, progress
        )
        state["previous"] = None
        recovery.recover(
            self.cluster, state, lambda: None, self.seed.index, progress
        )
        self.assertIsNone(state["previous"])
        self.assertNotIn("pending", state)


class UnversionedRecipeRefreshTests(RefreshFixture):
    document_count = 20
    seed_producer = "c" * 64
    record_seed_embedding = False

    def test_unversioned_recipe_reuses_every_vector_in_the_candidate(self):
        self.assertIsNone(self.bundle.recipe_version)
        self.extent(EXTENT_A)
        result = self.run_window()

        self.assertEqual("refreshed", result["status"])
        self.assertEqual(
            {"added": 0, "missing": 0, "changed": 0}, result["diff"]
        )
        self.assertEqual(identity.RECIPE_VERSION, self.bundle.recipe_version)
        self.assertEqual(
            chunks.embedding_identity(self.cfg["embedding"]),
            self.bundle.embedding_identity,
        )
        self.assertNotEqual("seed", self.state()["active"]["slot"])
        self.assertEqual(self.document_count, result["reused_documents"])
        self.assertEqual([], self.embedding_inputs)

    def test_legacy_recipe_recomputes_only_the_changed_embedding_input(self):
        self.extent(EXTENT_A)
        self.rows[0]["title"] = "Revised dataset title"
        result = self.run_window()

        self.assertEqual("refreshed", result["status"])
        self.assertEqual(self.document_count - 1, result["reused_documents"])
        changed = self.bundle.documents[0]
        self.assertEqual(self.rows[0]["id"], changed["dataset_id"])
        self.assertEqual(
            [embedding.document_text(changed["title"], changed["content"])],
            self.embedding_inputs,
        )

    def assert_night_refused(self, reason):
        with self.assertRaisesRegex(catalog_errors.CatalogBuildError, reason):
            self.run_window()
        self.assert_rolled_back()
        self.assertEqual([], self.patches)
        self.assertEqual([], self.embedding_inputs)
        self.assertEqual({self.seed.index}, self.indexes.keys())

    @patch.object(build_index, "ALWAYS_ALLOWED", 0)
    def test_unversioned_recipe_refuses_recomputation_above_five_percent(self):
        self.extent(EXTENT_A)
        self.rows[0]["title"] = "Revised first title"
        self.rows[1]["notes"] = "Revised second dataset notes"
        self.assert_night_refused("catalog_datasets_to_embed_limit")

    def test_a_writable_index_provides_no_vectors(self):
        self.seed.definition["settings"]["index"]["blocks.write"] = "false"
        self.extent(EXTENT_A)
        self.assert_night_refused("catalog_vector_reuse_evidence_invalid")

    def test_an_index_with_other_vectors_provides_none(self):
        self.cfg["seed"]["vectors_sha256"] = "0" * 64
        self.extent(EXTENT_A)
        self.assert_night_refused("catalog_vector_reuse_evidence_invalid")


class LargeRecord(bytes):
    """A stored vector record that reports a size of 20 MiB."""

    def __len__(self):
        return 20 * 1024**2


class VectorReuseLimitTests(RefreshFixture):
    document_count = 20

    def setUp(self):
        super().setUp()
        # Each document gets its own numbers, also whole ones. Reading them
        # back in another form would change the digest.
        for number, document in enumerate(self.seed.documents.values(), 1):
            vector = [number, 0.1 * number, -1e-7] + [0.0] * 765
            document["content_chunk_vector"] = [{"vector": vector}]
        proof = verify_projection.verify_vectors(
            self.seed, self.bundle, self.seed.index
        )
        self.cfg["seed"]["vectors_sha256"] = proof["vectors_sha256"]
        store = SimpleNamespace(
            canonical=lambda value: LargeRecord(canonical_json(value))
        )
        self.use_patch(reuse, "private_io", store)

    def vectors(self, index):
        return {
            key: json.dumps(document["content_chunk_vector"])
            for key, document in index.documents.items()
        }

    def test_a_catalog_above_256_mib_reuses_every_vector(self):
        result = self.run_window()
        self.assertEqual(
            (20, 0), (result["reused_documents"], result["over_reuse_limit"])
        )
        self.assertEqual([], self.embedding_inputs)
        active = self.state()["active"]
        index = self.indexes[refresh_preflight.catalog_index_name(active)]
        self.assertEqual(self.vectors(self.seed), self.vectors(index))

    def test_result_counts_the_datasets_above_the_limit(self):
        with patch.object(reuse, "MAX_EXPORT_BYTES", 19 * 20 * 1024**2):
            result = self.run_window()
        self.assertEqual("refreshed", result["status"])
        self.assertEqual(
            (19, 1), (result["reused_documents"], result["over_reuse_limit"])
        )
        self.assertEqual(1, len(self.embedding_inputs))


class LegacyEmbeddingRefreshTests(RefreshFixture):
    document_count = 20
    record_seed_embedding = False

    def test_unchanged_legacy_bundle_records_identity_on_first_nightly_refresh(
        self,
    ):
        self.assertIsNone(self.bundle.embedding_identity)
        self.extent(EXTENT_A)
        result = self.run_window()

        self.assertEqual("refreshed", result["status"])
        self.assertEqual(
            {"added": 0, "missing": 0, "changed": 0}, result["diff"]
        )
        self.assertEqual(self.document_count, result["reused_documents"])
        self.assertEqual([], self.embedding_inputs)
        active = self.state()["active"]
        bundle = CatalogBundle.load(
            Path(active["bundle_path"]),
            expected_manifest_sha256=active["manifest"],
        )
        self.assertEqual(
            chunks.embedding_identity(self.cfg["embedding"]),
            bundle.embedding_identity,
        )
        self.assertEqual("unchanged", self.run_window(day=16)["status"])


class EmbeddingIdentityRefreshTests(RefreshFixture):
    def assert_identity_change_recomputes_all_documents(self):
        self.extent(EXTENT_A)
        self.set_window()
        code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual("paused", report["status"])
        self.assertEqual(
            "catalog_embedding_identity_changed", report["reason"]
        )
        self.assertEqual([], self.embedding_inputs)
        self.assertEqual({self.seed.index}, self.indexes.keys())

        # Bypass just the preflight. The donor still has its real identity.
        with (
            patch.dict(
                os.environ,
                {
                    embedding.API_MANIFEST: embedding.catalog_manifest(
                        self.cfg["embedding"]
                    )
                },
            ),
            patch.object(
                chunks,
                "matches_build",
                wraps=chunks.matches_build,
                side_effect=[True, DEFAULT, DEFAULT],
            ),
            patch.object(
                build_index, "_admit", return_value=self.document_count
            ),
        ):
            result = self.run_window(day=16)
        self.assertEqual("refreshed", result["status"])
        self.assertEqual(0, result["reused_documents"])
        self.assertCountEqual(
            [
                embedding.document_text(row["title"], part)
                for row in self.bundle.documents
                for part in chunks.split(row["content"])
            ],
            self.embedding_inputs,
        )

    def test_model_change_keeps_the_previous_slot(self):
        self.assertEqual("refreshed", self.run_window()["status"])
        self.extent(EXTENT_A)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        state = self.state()
        previous = state["previous"]
        self.assertNotEqual("seed", previous["slot"])
        self.cfg["embedding"][embedding.CATALOG_MANIFEST] = (
            embedding.R07_MODEL_DIGEST
        )
        with patch.object(
            retirement, "retire", wraps=retirement.retire
        ) as retire:
            report = self.run_window(day=17)
        self.assertEqual(
            "catalog_embedding_identity_changed", report["reason"]
        )
        retire.assert_not_called()
        self.assertEqual(state, self.state())
        self.assertIn(record.api_name(previous["slot"]), self.standbys)
        self.assertIn(
            refresh_preflight.catalog_index_name(previous), self.indexes
        )

    def test_model_digest_change_misses_every_document(self):
        self.cfg["embedding"][embedding.CATALOG_MANIFEST] = (
            embedding.R07_MODEL_DIGEST
        )
        self.assert_identity_change_recomputes_all_documents()

    def test_model_reference_change_misses_every_document(self):
        with patch.object(embedding, "MODEL", "fixture-embedding:alternate"):
            self.assert_identity_change_recomputes_all_documents()

    def test_document_template_change_misses_every_document(self):
        with patch.object(
            embedding, "DOCUMENT_TEMPLATE", "{title}\n{content}"
        ):
            self.assert_identity_change_recomputes_all_documents()

    def test_chunk_settings_change_misses_every_document(self):
        with patch.dict(chunks.PROFILE, {"length.boundary.enabled": "false"}):
            self.assert_identity_change_recomputes_all_documents()
