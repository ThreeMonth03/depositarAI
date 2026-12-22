"""Local adapters keep bounds, fresh JSON copies and one catalog load."""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from search.api.shared import backend as backend_module
from search.api.shared import catalog
from search.api.shared.backend import (
    MAX_WORKER_BYTES,
    BackendFailure,
    BackendTimeout,
    LocalBackend,
)
from search.api.shared.config import Settings

pytestmark = [
    pytest.mark.image,
    pytest.mark.host_search,
    pytest.mark.web_common,
]


class StubBackend(LocalBackend):
    def __init__(self, adapter):
        self.adapter = adapter

    def dispatch(self, operation, payload):
        return self.adapter(operation, payload)


class LocalBackendTests(unittest.IsolatedAsyncioTestCase):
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
            with self.assertRaises(BackendFailure):
                await StubBackend(adapter).call("scope", {"q": "x" * 32}, 1)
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

        def adapter(_operation, _payload):
            release.wait(20)
            finished.set()
            return {"late": True}

        ticks = 0

        async def ticker():
            nonlocal ticks
            for _ in range(5):
                ticks += 1
                await asyncio.sleep(0.01)

        try:
            with self.assertRaises(BackendTimeout):
                await asyncio.gather(
                    StubBackend(adapter).call("scope", {}, 0.1), ticker()
                )
            self.assertFalse(finished.is_set())
        finally:
            release.set()
        self.assertEqual(5, ticks)

    def test_limit_is_unchanged(self):
        self.assertEqual(4 * 1024 * 1024, MAX_WORKER_BYTES)


@pytest.mark.image_dependency(
    "conversation dispatch requires API image dependencies"
)
@unittest.skipUnless(
    importlib.util.find_spec("pydantic"),
    "conversation dispatch requires API image dependencies",
)
class BackendDispatchTests(unittest.TestCase):
    def test_api_and_retrieval_load_settings_per_call(self):
        for name, cls in (
            (
                "search.api.worker",
                importlib.import_module("search.api.worker").APIBackend,
            ),
            (
                "search.api.retrieval.worker",
                importlib.import_module(
                    "search.api.retrieval.worker"
                ).RetrievalBackend,
            ),
        ):
            module = importlib.import_module(name)
            with (
                self.subTest(module=name),
                patch.object(module, "run", return_value={"ok": True}) as run,
                patch.object(Settings, "from_environment") as settings,
            ):
                self.assertEqual({"ok": True}, cls().dispatch("ready", {}))
                settings.assert_called_once_with()
                run.assert_called_once_with("ready", {}, settings.return_value)

    def test_conversation_plan_keeps_settings_and_retrieval_unloaded(self):
        module = importlib.import_module("search.api.conversation.worker")
        with (
            patch.object(
                module, "plan", return_value={"action": "clarify"}
            ) as plan,
            patch.object(module, "retrieval_run") as retrieval,
            patch.object(module.Settings, "from_environment") as settings,
        ):
            self.assertEqual(
                {"action": "clarify"},
                module.ConversationBackend().dispatch("conversation_plan", {}),
            )
        plan.assert_called_once_with({})
        retrieval.assert_not_called()
        settings.assert_not_called()

    def test_conversation_delegation_preserves_allowlist(self):
        module = importlib.import_module("search.api.conversation.worker")
        backend = module.ConversationBackend()
        with (
            patch.object(module, "plan") as plan,
            patch.object(
                module, "retrieval_run", return_value={"ok": True}
            ) as retrieval,
            patch.object(module.Settings, "from_environment") as settings,
        ):
            with self.assertRaises(ValueError):
                backend.dispatch("execute-command", {})
            plan.assert_not_called()
            retrieval.assert_not_called()
            self.assertEqual({"ok": True}, backend.dispatch("retrieve", {}))
            retrieval.assert_called_once_with(
                "retrieve", {}, settings.return_value
            )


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
        )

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

    def test_concurrent_first_callers_share_one_load(self):
        gate, loaded = threading.Event(), SimpleNamespace(documents=())

        def slow(*_args, **_kwargs):
            gate.wait(5)
            return loaded

        results = []
        with patch.object(
            catalog.CatalogBundle, "load", side_effect=slow
        ) as load:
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
            gate.set()
            for thread in threads:
                thread.join(5)
        self.assertEqual([loaded] * 4, results)
        load.assert_called_once()


if __name__ == "__main__":
    unittest.main()
