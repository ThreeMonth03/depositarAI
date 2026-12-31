"""Readiness is bounded/cached and never treats liveness as backend proof."""

import asyncio
import copy
import json
import os
import unittest
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from depositarai.api import backend_operations
from depositarai.api.conversation.app import create_app, eligibility_metrics
from depositarai.api.shared import catalog, setup_errors
from depositarai.api.shared.admission import Busy
from depositarai.api.shared.backend import BackendFailure
from depositarai.api.shared.config import Settings
from depositarai.api.shared.model_slots import ModelSlots
from depositarai.api.shared.readiness import CACHE_SECONDS, BackendReadiness
from depositarai.api.shared.setup_errors import SetupError
from depositarai.catalog import embedding, policy
from depositarai.catalog.errors import BundleError
from depositarai.conditions.fact_question import MODEL, MODEL_SHA
from depositarai.model_policy import ANSWER_MODEL, ANSWER_MODEL_DIGEST
from depositarai.reranker.contract import MODEL_REVISION
from depositarai.transport.http import HTTPResponse
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import KEY, formats, in_memory, report
from tests.support.language_fixture import language_bundle
from tests.support.private_files import private_text
from tests.support.sealed_catalog_fixture import SealedCatalogFixture, _record


class Backend:
    def __init__(self):
        self.calls = []
        self.result = {"ready": True, "documents": 5}
        self.hook = lambda: None

    async def call(self, operation, payload, timeout):
        self.calls.append((operation, payload, timeout))
        self.hook()
        if isinstance(self.result, Exception):
            raise self.result
        return copy.deepcopy(self.result)


class ReadinessTests(unittest.IsolatedAsyncioTestCase):
    def test_an_empty_catalog_replaces_the_previous_copy(self):
        settings = Settings("a" * 40, "b" * 64, Path("catalog"), Path("key"))
        self.addCleanup(catalog.clear)
        catalog.use_empty_catalog(settings)
        other = replace(settings, manifest_sha256="c" * 64)
        catalog.use_empty_catalog(other)
        self.assertEqual(
            [(other.bundle_path, other.manifest_sha256)], list(catalog._cached)
        )

    def setUp(self):
        self.tick = 0
        self.backend = Backend()
        self.readiness = BackendReadiness(
            self.backend, clock=lambda: self.tick
        )

    async def test_positive_cache_expires_and_does_not_mutate(self):
        self.backend.result["documents"] = policy.MAX_DOCUMENTS
        first = await self.readiness.check()
        first["documents"] = 1
        same_tick = await self.readiness.check()
        self.assertEqual(policy.MAX_DOCUMENTS, same_tick["documents"])
        same_tick["documents"] = 2
        self.tick = 29
        self.assertEqual(
            policy.MAX_DOCUMENTS, (await self.readiness.check())["documents"]
        )
        self.assertEqual([("ready", {}, 25)], self.backend.calls)
        self.tick = 30
        await self.readiness.check()
        self.assertEqual(2, len(self.backend.calls))
        self.tick = 29
        await self.readiness.check()
        self.assertEqual(3, len(self.backend.calls))

    async def test_invalid_result_is_not_cached_or_returned(self):
        for value in (
            None,
            [],
            {"ready": True},
            {"ready": 1, "documents": 5},
            {"ready": False, "documents": 5},
            {"ready": True, "documents": True},
            {"ready": True, "documents": 0},
            {"ready": True, "documents": 5, "reranker_ready": 1},
            {"ready": True, "documents": 5, "secret": "do not echo"},
        ):
            self.backend.result = value
            with (
                self.subTest(value=type(value).__name__),
                self.assertRaisesRegex(
                    BackendFailure,
                    "invalid readiness result$",
                ),
            ):
                await self.readiness.check()
        self.backend.result = {"ready": True, "documents": 5}
        self.assertEqual(self.backend.result, await self.readiness.check())

    async def test_the_limit_is_that_of_the_catalog(self):
        with patch.object(policy, "MAX_DOCUMENTS", 10001):
            self.backend.result["documents"] = 10002
            with self.assertRaisesRegex(
                BackendFailure, "Catalog limit: 10001 datasets, found 10002"
            ):
                await self.readiness.check()
            self.backend.result["documents"] = 10001
            self.assertTrue((await self.readiness.check())["ready"])

    async def test_failure_releases_slot_and_next_call_can_succeed(self):
        self.backend.result = BackendFailure("internal failure")
        with self.assertRaises(BackendFailure):
            await self.readiness.check()
        self.backend.result = {"ready": True, "documents": 5}
        self.assertTrue((await self.readiness.check())["ready"])

    async def test_overload_waits_briefly_then_does_not_run_backend(self):
        with patch("depositarai.api.shared.readiness.WAIT_SECONDS", 0.01):
            async with self.readiness.slots.claim():
                with self.assertRaises(Busy):
                    await self.readiness.check()
        self.assertEqual([], self.backend.calls)
        self.assertTrue((await self.readiness.check())["ready"])

    async def test_check_runs_after_the_running_turn_and_shares_its_result(
        self,
    ):
        release, entered = asyncio.Event(), asyncio.Event()

        async def turn():
            async with self.readiness.slots.claim("a"):
                entered.set()
                await release.wait()

        running = asyncio.create_task(turn())
        await asyncio.wait_for(entered.wait(), 2)
        waiting = asyncio.create_task(self.readiness.check())
        await asyncio.sleep(0)
        self.assertEqual([], self.backend.calls)
        release.set()
        self.assertTrue((await asyncio.wait_for(waiting, 2))["ready"])
        await running
        # A check queued behind another one reuses its fresh result.
        second_release = asyncio.Event()
        original = self.backend.call

        async def held(*args):
            await second_release.wait()
            return await original(*args)

        self.tick = CACHE_SECONDS
        self.backend.call = held
        first = asyncio.create_task(self.readiness.check())
        await asyncio.sleep(0)
        second = asyncio.create_task(self.readiness.check())
        await asyncio.sleep(0)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        second_release.set()
        self.assertTrue((await second)["ready"])
        self.assertEqual(2, len(self.backend.calls))

    async def test_optional_reranker_failure_not_misreported(self):
        self.backend.result["reranker_ready"] = False
        self.assertIs((await self.readiness.check())["reranker_ready"], False)

    async def test_worker_that_ignores_deadline_cannot_return_success(self):
        self.backend.hook = lambda: setattr(self, "tick", 25)
        with self.assertRaisesRegex(BackendFailure, "deadline exceeded$"):
            await self.readiness.check()
        self.backend.hook = lambda: setattr(self, "tick", float("nan"))
        with self.assertRaises(BackendFailure):
            await self.readiness.check()

    async def test_backwards_and_nonfinite_clock_rejected(self):
        self.tick = 1
        self.backend.hook = lambda: setattr(self, "tick", 0)
        with self.assertRaises(BackendFailure):
            await self.readiness.check()
        self.backend.hook = lambda: None
        self.tick = float("nan")
        with self.assertRaises(BackendFailure):
            await self.readiness.check()

    async def test_cancelled_backend_releases_slot(self):
        async def cancelled(*_args):
            raise asyncio.CancelledError()

        self.backend.call = cancelled
        with self.assertRaises(asyncio.CancelledError):
            await self.readiness.check()
        self.assertEqual(0, self.readiness.slots.used)

    async def test_backend_ignoring_timeout_is_actively_cancelled(self):
        cancelled = asyncio.Event()

        async def slow(*_args):
            try:
                await asyncio.sleep(1)
            finally:
                cancelled.set()

        self.backend.call = slow
        with patch("depositarai.api.shared.readiness.BACKEND_SECONDS", 0.02):
            with self.assertRaisesRegex(BackendFailure, "deadline exceeded$"):
                await self.readiness.check()
        self.assertTrue(cancelled.is_set())
        self.assertEqual(0, self.readiness.slots.used)


class WorkerReadinessTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(
            "a" * 40,
            "b" * 64,
            Path("/catalog"),
            Path("/key"),
            rerank_enabled=True,
        )
        # Readiness shares the process-wide verified catalog copy.
        catalog.clear()
        self.addCleanup(catalog.clear)
        self.load = catalog.CatalogBundle.load
        self.bundle = self.patch(
            "depositarai.api.shared.catalog.CatalogBundle.load"
        )
        self.bundle.return_value = SimpleNamespace(
            documents=[{"dataset_id": str(i), "title": ""} for i in range(5)],
            recipe_version=None,
        )
        from depositarai.api.retrieval.index import retrieve_from_index

        self.retrieve = retrieve_from_index
        self.query = self.patch(
            "depositarai.api.retrieval.index.retrieve_from_index"
        )
        self.query.side_effect = lambda payload, _settings, **kwargs: report(
            payload["query"], count=1, conditions=payload["conditions"]
        )
        self.models = self.patch(
            "depositarai.api.backend_operations.ModelTransport"
        )
        self.models.return_value.pinned = True
        self.models.return_value.send.return_value = SimpleNamespace(
            status=200,
            body=json.dumps(
                {
                    "models": [
                        {
                            "name": (
                                backend_operations.OllamaScopeClassifier.model
                            ),
                            "digest": (
                                backend_operations.OllamaScopeClassifier.model_digest
                            ),
                        },
                        {
                            "name": ANSWER_MODEL,
                            "digest": ANSWER_MODEL_DIGEST,
                        },
                    ]
                }
            ).encode(),
        )
        self.peer = self.patch(
            "depositarai.api.backend_operations.service_address"
        )
        self.peer.return_value = "http://172.18.0.4:8001"
        self.health = self.patch(
            "depositarai.api.backend_operations.UrllibTransport"
        )
        self.health.return_value.send.return_value = SimpleNamespace(
            status=200,
            url="http://172.18.0.4:8001/healthz",
            body=json.dumps(
                {"ready": True, "model_revision": MODEL_REVISION}
            ).encode(),
        )

    def patch(self, target):
        patcher = patch(target)
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def test_metrics_only_read_local_gpu_models(self):
        slots = ModelSlots()

        def scrape():
            request = Mock(method="GET")
            response = asyncio.run(
                eligibility_metrics(request, self.settings, slots)
            )
            return response.content.decode()

        row = {
            "name": ANSWER_MODEL,
            "digest": ANSWER_MODEL_DIGEST,
            "size": 10,
            "size_vram": 9,
            "context_length": 16384,
        }
        with (
            patch.dict("os.environ", SEARCH_API_SCOPE_USE="answer"),
            patch.object(asyncio, "to_thread", in_memory),
        ):
            address = self.peer
            send = self.health.return_value.send
            address.return_value = "http://example.test"
            url = "http://example.test/api/ps"
            send.return_value = HTTPResponse(200, (), b'{"models":[]}', url)
            self.assertNotIn("off_gpu", scrape())
            send.reset_mock()
            address.reset_mock()
            with patch.object(asyncio, "to_thread", side_effect=TimeoutError):
                failed = scrape()
                self.assertIn('off_gpu{role="answer"} 1', failed)
                self.assertIn("depositar_model_call_elapsed_seconds", failed)
                self.assertNotIn('off_gpu{role="scope"}', failed)
            with (
                patch.dict("os.environ", SEARCH_API_SCOPE_USE=""),
                patch.object(asyncio, "to_thread", side_effect=TimeoutError),
            ):
                failed = scrape()
                for role in ("scope", "answer"):
                    self.assertIn(f'off_gpu{{role="{role}"}} 1', failed)
                self.assertNotIn('off_gpu{role="question"}', failed)
            with (
                patch.dict("os.environ", SEARCH_API_QUESTION_API="ollama"),
                patch.object(asyncio, "to_thread", side_effect=TimeoutError),
            ):
                self.assertIn('off_gpu{role="question"} 1', scrape())
            for changes, off in [
                ({}, 1),
                ({"size_vram": 10}, 0),
                ({"context_length": 4096}, 1),
            ]:
                row.update(changes)
                body = json.dumps({"models": [row]}).encode()
                send.return_value = HTTPResponse(200, (), body, url)
                samples = scrape()
                self.assertIn(
                    f'depositar_model_off_gpu{{role="answer"}} {off}', samples
                )
                self.assertIn('unconfirmed_total{role="embedding"} 0', samples)
                address.assert_called_once_with("answer-model", 11434)
                send.assert_called_once()
                request = send.call_args.args[0]
                self.assertEqual((request.method, request.url), ("GET", url))
                address.reset_mock()
                send.reset_mock()
            # At night, this model may take the place of the answer model.
            night = {**row, "name": MODEL, "digest": MODEL_SHA}
            night_body = json.dumps({"models": [night]}).encode()
            send.return_value = HTTPResponse(200, (), night_body, url)
            samples = scrape()
            self.assertIn('gpu_expected{role="answer"} 0', samples)
            self.assertNotIn("off_gpu", samples)
            for other in (
                {**night, "digest": "a" * 64},
                {**night, "name": "b"},
            ):
                body = json.dumps({"models": [other]}).encode()
                send.return_value = HTTPResponse(200, (), body, url)
                self.assertIn('off_gpu{role="answer"} 1', scrape())
            # It never takes the place of the model for the subject.
            send.return_value = HTTPResponse(200, (), night_body, url)
            with patch.dict("os.environ", SEARCH_API_SCOPE_USE=""):
                samples = scrape()
            self.assertIn('off_gpu{role="scope"} 1', samples)
            self.assertNotIn('off_gpu{role="answer"}', samples)
            send.reset_mock()
            address.reset_mock()
            for setting in ("ADDRESS", "CPU"):
                with patch.dict(
                    "os.environ", {f"SEARCH_API_ANSWER_{setting}": "1"}
                ):
                    self.assertNotIn("off_gpu", scrape())
                send.assert_not_called()
                address.assert_not_called()

    def test_retrieve_uses_one_adapter_for_all_condition_shapes(
        self,
    ):
        for conditions in ({}, {"formats": formats(["CSV"])}):
            payload = {"query": "水質", "top_k": 5, "conditions": conditions}
            value = backend_operations.run("retrieve", payload, self.settings)
            self.assertEqual(
                value, report("水質", count=1, conditions=conditions)
            )
            self.query.assert_called_with(payload, self.settings)
        self.bundle.assert_not_called()
        self.models.assert_not_called()
        self.peer.assert_not_called()

    def test_literal_readiness_still_checks_the_index_and_embedding(self):
        settings = replace(
            self.settings, literal_search=True, rerank_enabled=False
        )
        self.assertEqual(
            backend_operations.run("ready", {}, settings),
            {"ready": True, "documents": 5},
        )
        self.assertEqual(self.query.call_count, 2)
        self.models.assert_not_called()
        self.peer.assert_not_called()

    def test_ready_checks_condition_shapes_and_pinned_models(
        self,
    ):
        self.assertEqual(
            backend_operations.run("ready", {}, self.settings),
            {"ready": True, "documents": 5, "reranker_ready": True},
        )
        self.assertEqual(
            self.query.call_args_list,
            [
                call(
                    {
                        "query": "氣候",
                        "top_k": 1,
                        "conditions": {},
                        "withdrawn": [],
                    },
                    self.settings,
                    probe=False,
                ),
                call(
                    {
                        "query": "氣候",
                        "top_k": 1,
                        "conditions": {
                            "time": {"start": "2025", "end": "2025"}
                        },
                        "withdrawn": [],
                    },
                    self.settings,
                    probe=True,
                ),
            ],
        )
        self.bundle.assert_called_once_with(
            self.settings.bundle_path,
            expected_manifest_sha256=self.settings.manifest_sha256,
            verify_membership=False,
            retain_display=True,
        )
        self.assertEqual(
            self.models.call_args_list, [call("scope"), call("answer")]
        )
        self.peer.assert_called_once_with("reranker", 8001)

    def test_stop_words_and_rank_cannot_block_a_present_dataset(self):
        self.bundle.return_value.documents = [
            {"dataset_id": "en", "title": "To be or not to be"}
        ]
        client = self.patch("depositarai.api.retrieval.index.IndexClient")
        client.return_value.retrieve.return_value = []
        client.return_value.has_dataset.return_value = True
        result = backend_operations.run("ready", {}, self.settings)
        self.assertTrue(result["ready"])
        client.return_value.has_dataset.assert_called_once_with("en")
        client.return_value.retrieve.assert_not_called()

    def test_readiness_requires_each_distinct_title_by_id(self):
        titles = {
            "hidden": "臺灣海岸年度水質觀測資料",
            "zh": "海岸水質觀測",
            "en": "Wetland census",
        }
        self.bundle.return_value.documents = [
            {"dataset_id": key, "title": title}
            for key, title in titles.items()
        ]
        self.patch(
            "depositarai.api.backend_operations.withdrawals"
        ).return_value = SimpleNamespace(ids={"hidden"})
        client = self.patch("depositarai.api.retrieval.index.IndexClient")
        lookup = client.return_value.has_dataset
        lookup.side_effect = [True, False]
        with self.assertRaisesRegex(SetupError, "English"):
            backend_operations.run("ready", {}, self.settings)
        self.assertEqual(
            [c.args[0] for c in lookup.call_args_list],
            ["zh", "en"],
        )
        self.assertEqual(self.query.call_count, 2)
        self.models.assert_not_called()

    def test_readiness_skips_ambiguous_titles_and_absent_languages(self):
        self.bundle.return_value.documents = [
            {"dataset_id": "a", "title": "Map collection"},
            {"dataset_id": "b", "title": "MAP COLLECTION"},
            {"dataset_id": "c", "title": "海岸水質觀測"},
            {"dataset_id": "d", "title": "海" * 512},
        ]
        client = self.patch("depositarai.api.retrieval.index.IndexClient")
        lookup = client.return_value.has_dataset
        lookup.return_value = True
        backend_operations.run("ready", {}, self.settings)
        lookup.assert_called_once_with("c")
        self.assertEqual(self.query.call_count, 2)

    def test_three_datasets_need_only_the_available_languages(self):
        self.bundle.return_value.documents = [
            {"dataset_id": "1", "title": "River water observations"},
            {"dataset_id": "2", "title": "Wetland census"},
            {"dataset_id": "3", "title": "Map"},
        ]
        client = self.patch("depositarai.api.retrieval.index.IndexClient")
        lookup = client.return_value.has_dataset
        lookup.return_value = True
        result = backend_operations.run("ready", {}, self.settings)
        self.assertEqual(result["documents"], 3)
        lookup.assert_called_once_with("1")
        self.assertEqual(self.query.call_count, 2)

    def test_a_model_elsewhere_is_not_asked_so_no_quota_is_used(self):
        self.models.return_value.pinned = False
        self.assertTrue(
            backend_operations.run("ready", {}, self.settings)["ready"]
        )
        self.models.return_value.send.assert_not_called()

    def test_either_index_probe_failure_stops_before_models_and_health(self):
        for results in ([ValueError("PRIVATE")], [{}, ValueError("PRIVATE")]):
            with self.subTest(failing_probe=len(results)):
                self.query.reset_mock()
                self.query.side_effect = results
                with self.assertRaises(ValueError):
                    backend_operations.run("ready", {}, self.settings)
                self.assertEqual(self.query.call_count, len(results))
                self.models.assert_not_called()
                self.health.assert_not_called()

    def test_a_reason_is_logged_once_until_it_changes(self):
        setup_errors._reasons.clear()
        wrong = setup_errors.SetupError("index binding: bundle_id: expected x")
        missing = FileNotFoundError(2, "geheim", "/geheim/binding.json")
        with self.assertLogs(setup_errors.LOGGER) as logs:
            for error in (
                wrong,
                wrong,
                BundleError("sealed artifact is missing"),
                BundleError("7 of 10 parts are missing"),
                BundleError("8 of 10 parts are missing"),
                ValueError("geheim"),
                missing,
                missing,
                None,
                missing,
            ):
                self.query.side_effect = error
                self.query.return_value = {}
                with suppress(ValueError, OSError, BundleError):
                    backend_operations.run("ready", {}, self.settings)
        self.assertEqual(
            [
                "not ready: index binding: bundle_id: expected x",
                "not ready: sealed artifact is missing",
                "not ready: 7 of 10 parts are missing",
                "not ready: ValueError",
                "not ready: FileNotFoundError binding.json",
                "not ready: FileNotFoundError binding.json",
            ],
            [record.getMessage() for record in logs.records],
        )

    def test_an_empty_vector_answer_keeps_the_filtered_probe_ready(self):
        from depositarai.api.retrieval import index

        raw = _record(1, "stations")
        raw.update(start_time="2025", end_time="2025")
        with patch.object(catalog.CatalogBundle, "load", self.load):
            fixture = SealedCatalogFixture([raw])
        self.addCleanup(fixture.close)
        settings = replace(
            self.settings, manifest_sha256=fixture.manifest_sha256
        )
        self.query.side_effect = self.retrieve
        with (
            patch.object(index, "sealed_bundle", return_value=fixture.bundle),
            patch.object(index, "catalog_display_metadata", return_value={}),
            patch.object(index, "IndexClient") as client,
        ):
            client.return_value.by_id = fixture.bundle.by_id
            client.return_value.embed.return_value = [[1.0]]
            client.return_value.has_dataset.return_value = True
            hits = client.return_value.retrieve
            hits.side_effect = lambda q, filters, branch, vector: (
                [(raw["id"], 1.0)] if filters and branch == "lexical" else []
            )
            result = backend_operations.run("ready", {}, settings)
            self.assertTrue(result["ready"])
            self.assertEqual(4, hits.call_count)

    def test_catalog_mismatch_stops_readiness_before_any_probe(self):
        from depositarai.operations.catalog import chunks

        with patch.object(catalog.CatalogBundle, "load", self.load):
            built = language_bundle()
        self.addCleanup(built.close)
        self.bundle.return_value = replace(
            built.bundle, embedding_identity=chunks.embedding_identity({})
        )
        self.query.side_effect = self.retrieve
        with (
            patch.dict(
                os.environ,
                {embedding.API_MANIFEST: embedding.R07_MODEL_DIGEST},
            ),
            self.assertLogs(setup_errors.LOGGER, "WARNING") as log,
            self.assertRaisesRegex(SetupError, "^catalog_embedding_mismatch$"),
        ):
            backend_operations.run("ready", {}, self.settings)
        self.assertEqual(
            ["not ready: catalog_embedding_mismatch"],
            [row.getMessage() for row in log.records],
        )
        self.models.assert_not_called()

    def test_the_catalog_of_a_newer_version_stops_readiness(self):
        self.bundle.return_value.recipe_version = policy.NEWEST_RECIPE + 1
        with self.assertRaisesRegex(SetupError, "needs a newer version"):
            backend_operations.run("ready", {}, self.settings)
        self.query.assert_not_called()

    def test_keyword_fallback_cannot_become_ready(self):
        self.query.side_effect = [{"vector_fallback": True}]
        with self.assertRaisesRegex(ValueError, "required vector recall"):
            backend_operations.run("ready", {}, self.settings)
        self.models.assert_not_called()

    def test_model_identity_failure_cannot_become_ready(self):
        self.models.return_value.send.return_value.body = b'{"models":[]}'
        with self.assertRaisesRegex(ValueError, "model identity mismatch"):
            backend_operations.run("ready", {}, self.settings)
        self.assertEqual(self.query.call_count, 2)
        self.health.assert_not_called()

    def test_a_site_without_a_scope_model_becomes_ready(self):
        with patch.dict(os.environ, SEARCH_API_SCOPE_USE="answer"):
            self.assertTrue(
                backend_operations.run("ready", {}, self.settings)["ready"]
            )
        self.assertEqual([call("answer")], self.models.call_args_list)

    def test_a_wrong_setting_for_the_check_is_named_without_its_text(self):
        with (
            patch.dict(os.environ, SEARCH_API_SCOPE_USE="geheim"),
            self.assertRaises(SetupError) as raised,
        ):
            backend_operations.run("ready", {}, self.settings)
        self.assertIn("SEARCH_API_SCOPE_USE", str(raised.exception))
        self.assertNotIn("geheim", str(raised.exception))

    def test_reranker_failure_remains_an_explicit_optional_degradation(self):
        self.health.return_value.send.side_effect = TimeoutError("PRIVATE")
        self.assertEqual(
            backend_operations.run("ready", {}, self.settings),
            {"ready": True, "documents": 5, "reranker_ready": False},
        )

    def test_one_ready_copy_of_the_reranker_is_enough(self):
        settings = replace(self.settings, reranker_copies=2)
        send = self.health.return_value.send
        ready = send.return_value
        for copies in ((True, False), (False, True), (False, False)):
            with self.subTest(copies=copies):
                self.peer.reset_mock()
                send.side_effect = [
                    ready if copy else TimeoutError() for copy in copies
                ]
                result = backend_operations.run("ready", {}, settings)
                self.assertTrue(result["ready"])
                self.assertIs(result["reranker_ready"], any(copies))
                asked = [call("reranker", 8001), call("reranker-2", 8001)]
                self.assertEqual(
                    self.peer.call_args_list, asked[: 2 - copies[0]]
                )

    def test_the_wrong_reranker_cannot_make_a_site_ready_to_rank(self):
        send = self.health.return_value.send
        good = send.return_value
        for change in (
            {"status": 503},
            {"url": good.url + "/other"},
            {"body": b'{"ready":true,"model_revision":"old"}'},
            {"body": b"{"},
        ):
            with self.subTest(change=change):
                send.return_value = SimpleNamespace(**(vars(good) | change))
                result = backend_operations.run("ready", {}, self.settings)
                self.assertTrue(result["ready"])
                self.assertFalse(result["reranker_ready"])

    def test_readiness_checks_an_external_reranker_at_its_own_address(self):
        address = "https://rank.example.org"
        self.health.return_value.send.return_value.url = address + "/healthz"
        with patch.dict("os.environ", SEARCH_API_RERANKER_ADDRESS=address):
            result = backend_operations.run("ready", {}, self.settings)
        self.assertTrue(result["reranker_ready"])
        self.peer.assert_not_called()

    def test_ready_reads_settings_once_in_required_probe_order(self):
        events = Mock()
        original = self.settings

        class ObservedSettings:
            literal_search = False
            eligibility_root = None
            reranker_copies = 1

            @property
            def bundle_path(self):
                events.setting("bundle_path")
                return original.bundle_path

            @property
            def manifest_sha256(self):
                events.setting("manifest_sha256")
                return original.manifest_sha256

            @property
            def rerank_enabled(self):
                events.setting("rerank_enabled")
                return original.rerank_enabled

        class Documents:
            def __iter__(self):
                return iter(())

            def __len__(self):
                events.documents()
                return 5

        self.bundle.return_value.documents = Documents()
        for name, mock in (
            ("catalog", self.bundle),
            ("search", self.query),
            ("model", self.models),
            ("peer", self.peer),
            ("health", self.health),
        ):
            events.attach_mock(mock, name)
        settings = ObservedSettings()
        self.assertEqual(
            backend_operations.run("ready", {}, settings),
            {"ready": True, "documents": 5, "reranker_ready": True},
        )
        tags = backend_operations.HTTPRequest(
            "GET", backend_operations.OLLAMA_BASE_URL + "/api/tags", ()
        )
        self.assertEqual(
            events.mock_calls,
            [
                call.setting("bundle_path"),
                call.setting("manifest_sha256"),
                call.catalog(
                    original.bundle_path,
                    expected_manifest_sha256=original.manifest_sha256,
                    verify_membership=False,
                    retain_display=True,
                ),
                call.search(
                    {
                        "query": "氣候",
                        "top_k": 1,
                        "conditions": {},
                        "withdrawn": [],
                    },
                    settings,
                    probe=False,
                ),
                call.search(
                    {
                        "query": "氣候",
                        "top_k": 1,
                        "conditions": {
                            "time": {"start": "2025", "end": "2025"}
                        },
                        "withdrawn": [],
                    },
                    settings,
                    probe=True,
                ),
                call.model("scope"),
                call.model().send(tags, timeout=3, max_bytes=128 * 1024),
                call.model("answer"),
                call.model().send(tags, timeout=3, max_bytes=128 * 1024),
                call.documents(),
                call.setting("rerank_enabled"),
                call.peer("reranker", 8001),
                call.health(),
                call.health().send(
                    backend_operations.HTTPRequest(
                        "GET", "http://172.18.0.4:8001/healthz", ()
                    ),
                    timeout=2,
                    max_bytes=backend_operations.MAX_RESPONSE_BYTES,
                ),
            ],
        )

    def test_disabled_reranker_and_flag_failure_keep_the_optional_boundary(
        self,
    ):
        original = self.settings
        disabled = SimpleNamespace(
            literal_search=False,
            eligibility_root=None,
            bundle_path=original.bundle_path,
            manifest_sha256=original.manifest_sha256,
            rerank_enabled=False,
        )
        self.assertEqual(
            backend_operations.run("ready", {}, disabled),
            {"ready": True, "documents": 5},
        )
        error = RuntimeError("flag unavailable")

        class InvalidFlag:
            literal_search = False
            eligibility_root = None
            bundle_path = original.bundle_path
            manifest_sha256 = original.manifest_sha256

            @property
            def rerank_enabled(self):
                raise error

        with self.assertRaises(RuntimeError) as caught:
            backend_operations.run("ready", {}, InvalidFlag())
        self.assertIs(caught.exception, error)
        self.assertEqual(self.query.call_count, 4)
        self.assertEqual(self.models.call_count, 4)
        self.peer.assert_not_called()
        self.health.assert_not_called()

    def test_catalog_load_failure_stops_before_all_other_probes(self):
        error = ValueError("catalog unavailable")
        self.bundle.side_effect = error
        with self.assertRaises(ValueError) as caught:
            backend_operations.run("ready", {}, self.settings)
        self.assertIs(caught.exception, error)
        self.query.assert_not_called()
        self.models.assert_not_called()
        self.peer.assert_not_called()
        self.health.assert_not_called()


class ConversationStartupTests(unittest.TestCase):
    def setUp(self):
        catalog.clear()
        self.addCleanup(catalog.clear)
        built = language_bundle()
        self.addCleanup(built.close)
        key_file = private_text(
            built.path.parent.parent / "api-key", KEY + "\n"
        )
        self.settings = Settings(
            "a" * 40, built.manifest_sha256, built.path, key_file
        )
        self.headers = {"Authorization": "Bearer " + KEY}

    def test_first_turn_reuses_the_identifier_index_built_before_readiness(
        self,
    ):
        with (
            patch.object(
                Settings, "from_environment", return_value=self.settings
            ) as read_settings,
            patch.object(
                catalog, "public_key_index", wraps=catalog.public_key_index
            ) as build_index,
            patch.object(
                backend_operations,
                "_ready",
                return_value={"ready": True, "documents": 8},
            ) as ready,
            patch.object(backend_operations, "ModelTransport"),
            patch.object(
                backend_operations.OllamaScopeClassifier,
                "assess",
                return_value={"decision": "unsafe"},
            ) as assess,
            ASGITestClient(create_app(self.settings)) as client,
        ):
            self.assertEqual(
                200, client.get("/readyz", headers=self.headers).status_code
            )
            builds_before_turn = build_index.call_count
            turn = client.post(
                "/v1/turn",
                headers=self.headers,
                json={"query": "Find language-101"},
            )
            self.assertEqual(200, turn.status_code)
            self.assertEqual("rejected", turn.json()["status"])
            self.assertEqual(
                "language-101", assess.call_args.kwargs["public_keys"][0].value
            )
            self.assertEqual(
                200, client.get("/readyz", headers=self.headers).status_code
            )
            ready.assert_called_once_with(self.settings)
            self.assertEqual(1, builds_before_turn)
            build_index.assert_called_once()
            read_settings.assert_not_called()

    def test_startup_and_cards_use_the_same_verified_records(self):
        with patch.object(catalog, "verified_rows") as reread:
            keys = catalog.public_keys(self.settings)
            display = catalog.catalog_display_metadata(
                self.settings.bundle_path, self.settings.manifest_sha256
            )
            reread.assert_not_called()
        self.assertIn("language-101", keys)
        self.assertIn(keys["language-101"][0], display)

    def test_identifier_index_failure_fails_application_startup(self):
        with (
            patch.object(
                catalog, "public_key_index", side_effect=OSError("private")
            ) as build_index,
            self.assertRaisesRegex(
                RuntimeError, "Application lifecycle failed"
            ),
            ASGITestClient(create_app(self.settings)),
        ):
            self.fail("The conversation API started with an unreadable index")
        build_index.assert_called_once()


if __name__ == "__main__":
    unittest.main()
