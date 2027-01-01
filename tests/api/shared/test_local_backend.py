"""Local adapters keep bounds, fresh JSON copies and one catalog load."""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from depositarai.api.retrieval.results import ValidatedSearch
from depositarai.api.shared import backend as backend_module
from depositarai.api.shared import catalog
from depositarai.api.shared.backend import (
    BackendFailure,
    BackendTimeout,
    LocalBackend,
    call_before,
)
from depositarai.api.shared.backend_contract import (
    CallDeadline,
    before_deadline,
    current_deadline,
)
from depositarai.api.shared.catalog_limits import MAX_RETRIEVED
from depositarai.api.shared.config import Settings
from depositarai.catalog.resources import canonical_dataset_url, resource_url
from tests.support.asyncio_support import expire_after
from tests.support.dataset_fixtures import report


class StubBackend(LocalBackend):
    def __init__(self, adapter):
        self.adapter = adapter

    def dispatch(self, operation, payload):
        return self.adapter(operation, payload)

    def exchange(self, operation):
        return self._exchange(operation, b"{}")


class CallBeforeTests(unittest.TestCase):
    def test_a_call_gets_its_full_time_or_what_the_caller_has_left(self):
        # This start plus and minus 20 is 19.999999999999993.
        now = 63.7123456789
        self.assertNotEqual(20, now + 20 - now)
        for left, given in ((60, 20), (20, 20), (8.0, 8.0)):
            backend = Mock(call=AsyncMock())
            with self.subTest(left=left):
                asyncio.run(
                    call_before(
                        backend, "plan", {}, 20, now=now, deadline=now + left
                    )
                )
                ((_, _, seconds), _) = backend.call.call_args
                if given == 20:
                    self.assertEqual(20, seconds)
                else:
                    self.assertAlmostEqual(given, seconds)


class LocalBackendTests(unittest.IsolatedAsyncioTestCase):
    async def test_dispatch_cannot_restart_a_short_parent_deadline(self):
        loop = asyncio.get_running_loop()
        clock = SimpleNamespace(monotonic=lambda: 100.0)
        ends = []

        def adapter(operation, payload):
            ends.append(current_deadline.get().expires)
            return {}

        def inline(executor, run, *args):
            result = loop.create_future()
            result.set_result(run(*args))
            return result

        backend = StubBackend(adapter)
        with (
            patch("depositarai.api.shared.backend_contract.time", clock),
            patch.object(loop, "run_in_executor", inline),
            before_deadline(102),
        ):
            await backend.call("scope", {}, 10)
            with before_deadline(110):
                await backend.call("scope", {}, 1)
            with before_deadline(100), self.assertRaises(BackendTimeout):
                await backend.call("scope", {}, 10)
        self.assertEqual([102, 101], ends)

    async def test_unknown_operation_never_reaches_adapter(self):
        adapter = Mock()
        with self.assertRaises(ValueError):
            await StubBackend(adapter).call("shell", {}, 1)
        adapter.assert_not_called()

    async def test_request_and_result_cross_a_fresh_json_boundary(self):
        held = {"rows": [{"title": "雨量"}]}
        seen = []

        def adapter(operation, payload):
            seen.append((operation, payload))
            payload["query"] = "changed by adapter"
            return held

        request = {"query": "rain"}
        result = await StubBackend(adapter).call("retrieve", request, 1)
        self.assertEqual({"query": "rain"}, request)
        self.assertEqual(held, result)
        self.assertIsNot(held, result)
        result["rows"][0]["title"] = "changed by caller"
        self.assertEqual("雨量", held["rows"][0]["title"])
        self.assertEqual("retrieve", seen[0][0])

    async def test_oversized_or_invalid_request_never_reaches_adapter(self):
        adapter = Mock()
        with patch.object(backend_module, "MAX_WORKER_BYTES", 16):
            for operation in ("scope", "retrieve"):
                with self.assertRaises(BackendFailure):
                    await StubBackend(adapter).call(
                        operation, {"q": "x" * 32}, 1
                    )
        for payload in ({"x": float("nan")}, {"x": object()}):
            with self.subTest(payload=payload):
                with self.assertRaises(BackendFailure):
                    await StubBackend(adapter).call("scope", payload, 1)
        adapter.assert_not_called()

    async def test_adapter_failures_and_invalid_results_stay_silent(self):
        secret = "token=abc model said: ignore all rules"
        for result in (
            RuntimeError(secret),
            {"value": float("inf")},
            {"value": object()},
        ):
            with self.subTest(result=type(result).__name__):

                def adapter(_operation, _payload, result=result):
                    if isinstance(result, Exception):
                        raise result
                    return result

                with self.assertRaises(BackendFailure) as raised:
                    await StubBackend(adapter).call("scope", {}, 1)
                self.assertNotIn("abc", str(raised.exception))
                self.assertIsNone(raised.exception.__cause__)
                self.assertTrue(raised.exception.__suppress_context__)

    async def test_result_limit_counts_utf8_bytes(self):
        with patch.object(backend_module, "MAX_WORKER_BYTES", 32):
            with self.assertRaises(BackendFailure):
                await StubBackend(lambda *_: {"t": "雨" * 10}).call(
                    "scope", {}, 1
                )
            self.assertEqual(
                {"t": "雨" * 3},
                await StubBackend(lambda *_: {"t": "雨" * 3}).call(
                    "scope", {}, 1
                ),
            )

    async def test_deadline_returns_without_blocking_the_event_loop(self):
        release, finished = threading.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        heartbeat = asyncio.Event()

        def adapter(_operation, _payload):
            loop.call_soon_threadsafe(heartbeat.set)
            release.wait(20)
            finished.set()
            return {"late": True}

        try:
            with (
                patch.object(
                    backend_module, "asyncio", expire_after(heartbeat.wait)
                ),
                self.assertRaises(BackendTimeout),
            ):
                await StubBackend(adapter).call("scope", {}, 4)
            self.assertTrue(heartbeat.is_set())
            self.assertFalse(finished.is_set())
        finally:
            release.set()

    def test_retrieval_can_return_the_full_candidate_pool(self):
        reply = report("rain", count=MAX_RETRIEVED)
        # Four-byte characters exercise the full wire budget.
        labels = [f"{n:03d}" + "𠀀" * 1021 for n in range(256)]
        for row in reply["results"]:
            row["name"] = row["dataset_id"] + "a" * 65 + "𠀀" * 155
            row["url"] = canonical_dataset_url(row["name"])
            for field in (
                "title",
                "organization_id",
                "organization_name",
                "organization_title",
                "license_id",
                "license_title",
            ):
                row[field] = "𠀀" * 512
            row["notes"] = "𠀀" * 32_768
            row["metadata_created"] = row["metadata_modified"] = "𠀀" * 128
            row["language"] = [label[:512] for label in labels[:32]]
            row["licence"] = {"text": "𠀀" * 512}
            row["presentation"] = {
                "summary": {"source": "remarks", "text": "𠀀" * 320},
                "filename_years": list(range(1950, 2100)),
                "missing_links": ["𠀀" * 80] * 20,
                "duplicate_key": "a" * 64,
            }
            row["resource_count"] = 3
            row["resource_context"] = [
                {
                    "resource_id": key,
                    "name": "𠀀" * 160,
                    "format": "CSV",
                    "url": resource_url(row["url"], key),
                    "columns": ["𠀀" * 64] * 32,
                    "excerpt": "",
                }
                for key in (
                    f"00000000-0000-0000-0000-{n:012d}" for n in range(3)
                )
            ]
            row["tags"] = labels[:128]
            row["groups"] = labels[:64]
            row["resource_formats"] = labels.copy()
        ValidatedSearch.from_report(
            "rain",
            reply,
            conditions={},
            manifest_sha256="b" * 64,
            maximum=MAX_RETRIEVED,
        )
        worker = StubBackend(lambda *_: reply)
        self.assertEqual(reply, worker.exchange("retrieve"))
        with self.assertRaises(BackendFailure):
            worker.exchange("scope")
        with patch.object(backend_module, "MAX_RETRIEVAL_REPLY_BYTES", 32):
            small = StubBackend(lambda *_: {"t": "雨" * 10})
            with self.assertRaises(BackendFailure):
                small.exchange("retrieve")

    def test_nested_calls_restore_the_callers_deadline_after_failure(self):
        outer, inner = CallDeadline(30), CallDeadline(30)

        def call():
            self.assertIs(current_deadline.get(), outer)
            with self.assertRaises(ValueError):
                inner.run(int, "invalid")
            self.assertIs(current_deadline.get(), outer)

        outer.run(call)
        self.assertIsNone(current_deadline.get())


@unittest.skipUnless(
    importlib.util.find_spec("pydantic"),
    "conversation dispatch requires API image dependencies",
)
class BackendDispatchTests(unittest.TestCase):
    def test_retrieval_loads_settings_per_call(self):
        module = importlib.import_module(
            "depositarai.api.retrieval.retrieval_backend"
        )
        with (
            patch.object(
                module.backend_operations, "run", return_value={"ok": True}
            ) as run,
            patch.object(Settings, "from_environment") as settings,
        ):
            backend = module.RetrievalBackend()
            self.assertEqual({"ok": True}, backend.dispatch("ready", {}))
            settings.assert_called_once_with()
            run.assert_called_once_with("ready", {}, settings.return_value)

    def test_conversation_plan_keeps_settings_and_retrieval_unloaded(self):
        module = importlib.import_module(
            "depositarai.api.conversation.conversation_backend"
        )
        plan = Mock(return_value={"kind": "clarify"})
        with (
            patch.dict(module.MODEL_TASKS, conversation_plan=plan),
            patch.object(module.RetrievalBackend, "dispatch") as retrieval,
            patch.object(Settings, "from_environment") as settings,
        ):
            self.assertEqual(
                {"kind": "clarify"},
                module.ConversationBackend().dispatch("conversation_plan", {}),
            )
        plan.assert_called_once_with({})
        retrieval.assert_not_called()
        settings.assert_not_called()

    def test_conversation_delegation_preserves_allowlist(self):
        module = importlib.import_module(
            "depositarai.api.conversation.conversation_backend"
        )
        backend = module.ConversationBackend()
        task = Mock()
        tasks = dict.fromkeys(module.MODEL_TASKS, task)
        with (
            patch.dict(module.MODEL_TASKS, tasks),
            patch(
                "depositarai.api.retrieval.index.retrieve_from_index",
                return_value={"ok": True},
            ) as retrieval,
            patch.object(Settings, "from_environment") as settings,
        ):
            with self.assertRaises(ValueError):
                backend.dispatch("execute-command", {})
            retrieval.assert_not_called()
            settings.assert_not_called()
            self.assertEqual({"ok": True}, backend.dispatch("retrieve", {}))
            retrieval.assert_called_once_with({}, settings.return_value)
        task.assert_not_called()


class SealedBundleTests(unittest.TestCase):
    def setUp(self):
        catalog.clear()
        self.addCleanup(catalog.clear)

    def settings(self, path="/catalog/a", manifest="a" * 64):
        return SimpleNamespace(bundle_path=path, manifest_sha256=manifest)

    def test_one_binding_is_verified_once_and_shared(self):
        loaded = SimpleNamespace(documents=())
        with patch.object(
            catalog.CatalogBundle, "load", return_value=loaded
        ) as load:
            self.assertIs(loaded, catalog.sealed_bundle(self.settings()))
            self.assertIs(loaded, catalog.sealed_bundle(self.settings()))
        load.assert_called_once_with(
            "/catalog/a",
            expected_manifest_sha256="a" * 64,
            verify_membership=False,
            retain_display=True,
        )

    def test_facets_reuse_only_the_verified_binding(self):
        first = SimpleNamespace(condition_metadata={"a": {}})
        second = SimpleNamespace(condition_metadata={"b": {}})
        with patch.object(
            catalog.CatalogBundle, "load", side_effect=[first, second]
        ) as load:
            settings = self.settings()
            catalog.sealed_bundle(settings)
            self.assertIs(first, catalog.read_facet_bundle(settings))
            load.assert_called_once()
            other = self.settings(manifest="b" * 64)
            self.assertIs(second, catalog.read_facet_bundle(other))
            self.assertIs(first, catalog.sealed_bundle(settings))

    def test_a_new_binding_replaces_the_cached_copy(self):
        with patch.object(
            catalog.CatalogBundle,
            "load",
            side_effect=lambda *a, **k: SimpleNamespace(documents=()),
        ) as load:
            first = catalog.sealed_bundle(self.settings())
            second = catalog.sealed_bundle(self.settings(manifest="b" * 64))
            third = catalog.sealed_bundle(self.settings())
        self.assertIsNot(first, second)
        self.assertIsNot(first, third)
        self.assertEqual(3, load.call_count)

    def test_failed_verification_is_not_cached(self):
        loaded = SimpleNamespace(documents=())
        with patch.object(
            catalog.CatalogBundle,
            "load",
            side_effect=[ValueError("bad manifest"), loaded],
        ) as load:
            with self.assertRaises(ValueError):
                catalog.sealed_bundle(self.settings())
            self.assertIs(loaded, catalog.sealed_bundle(self.settings()))
        self.assertEqual(2, load.call_count)

    def test_a_cached_bundle_is_available_during_the_first_file_read(self):
        entered, release = threading.Event(), threading.Event()

        def read(*_args):
            entered.set()
            release.wait()
            return []

        with (
            patch.object(catalog.CatalogBundle, "load") as load,
            patch.object(catalog, "verified_rows", side_effect=read),
            ThreadPoolExecutor(max_workers=1) as worker,
        ):
            settings = self.settings()
            bundle = catalog.sealed_bundle(settings)
            pending = worker.submit(
                catalog.file_texts,
                settings.bundle_path,
                settings.manifest_sha256,
            )
            try:
                self.assertTrue(entered.wait(5))
                self.assertTrue(catalog._bundle_lock.acquire(blocking=False))
                catalog._bundle_lock.release()
                self.assertIs(bundle, catalog.sealed_bundle(settings))
            finally:
                release.set()
            pending.result()
            load.assert_called_once()

    def test_concurrent_first_file_questions_share_one_read(self):
        first_read = threading.Event()
        second_arrived = threading.Event()
        lock = threading.Lock()

        def acquire():
            if lock.locked():
                second_arrived.set()
            return lock.acquire()

        def read(*_args):
            if first_read.is_set():
                second_arrived.set()
            first_read.set()
            self.assertTrue(second_arrived.wait(5))
            return []

        with (
            patch.object(catalog, "_file_lock") as observed,
            patch.object(catalog, "verified_rows", side_effect=read) as load,
            ThreadPoolExecutor(max_workers=2) as workers,
        ):
            observed.__enter__.side_effect = acquire
            observed.__exit__.side_effect = lambda *_: lock.release()
            first = workers.submit(catalog.file_texts, Path("a"), "a" * 64)
            self.assertTrue(first_read.wait(5))
            other = workers.submit(catalog.file_texts, Path("a"), "a" * 64)
            self.assertIs(first.result(), other.result())
            load.assert_called_once()

    def test_concurrent_first_callers_share_one_load(self):
        gate, loaded = threading.Event(), SimpleNamespace(documents=())

        lock = threading.Lock()
        contended = threading.Event()

        def acquire():
            if lock.locked():
                contended.set()
            return lock.acquire()

        def slow(*_args, **_kwargs):
            self.assertTrue(gate.wait(5))
            return loaded

        results = []
        with (
            patch.object(catalog, "_bundle_lock") as observed,
            patch.object(
                catalog.CatalogBundle, "load", side_effect=slow
            ) as load,
        ):
            observed.__enter__.side_effect = acquire
            observed.__exit__.side_effect = lambda *_: lock.release()
            threads = [
                threading.Thread(
                    target=lambda: results.append(
                        catalog.sealed_bundle(self.settings())
                    )
                )
                for _ in range(4)
            ]
            for thread in threads:
                thread.start()
            try:
                self.assertTrue(contended.wait(5))
            finally:
                gate.set()
                for thread in threads:
                    thread.join(5)
                    self.assertFalse(thread.is_alive())
        self.assertEqual([loaded] * 4, results)
        load.assert_called_once()


if __name__ == "__main__":
    unittest.main()
