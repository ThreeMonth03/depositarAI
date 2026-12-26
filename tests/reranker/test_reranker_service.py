"""Wire/HTTP boundaries without GPU, downloads, or a running search stack."""

import asyncio
import hashlib
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from depositarai.api import backend_operations
from depositarai.api.shared import backend_contract
from depositarai.api.shared.backend import (
    BackendBusy,
    BackendFailure,
    BackendTimeout,
    LocalBackend,
)
from depositarai.api.shared.stages import capture_stages
from depositarai.reranker import contract, model, server
from depositarai.reranker.server import InferenceSlot, Server


class ContractTests(unittest.TestCase):
    def test_prompt_and_metadata_projection(self):
        self.assertEqual(
            contract.prompt("query", "doc"), "question:query \n \n passage:doc"
        )
        card = {
            "title": "title",
            "notes": "n" * 20000,
            "tags": ["tag"],
            "organization_title": "org",
            "resource_formats": ["PDF"],
            "resource_context": [],
        }
        self.assertEqual(
            contract.passage(card),
            (
                "Title: title\n"
                "Formats: PDF\n"
                "Tags: tag\n"
                "Organization: org\n"
                "Description: " + "n" * 20000
            )[:8192],
        )

    def test_grounded_resource_content_precedes_long_metadata_notes(self):
        card = {
            "title": "title",
            "notes": "metadata " * 4000,
            "tags": ["tag"],
            "organization_title": "org",
            "resource_formats": ["CSV", "PDF"],
            "resource_context": [
                {
                    "resource_id": "00000000-0000-0000-0000-000000000001",
                    "name": "Observation table",
                    "format": "CSV",
                    "url": (
                        "https://data.depositar.io/dataset/a/resource/00000000-0000-0000-0000-000000000001"
                    ),
                    "columns": ["station", "water temperature"],
                    "excerpt": "",
                },
                {
                    "resource_id": "00000000-0000-0000-0000-000000000002",
                    "name": "Observation report",
                    "format": "PDF",
                    "url": (
                        "https://data.depositar.io/dataset/a/resource/00000000-0000-0000-0000-000000000002"
                    ),
                    "columns": [],
                    "excerpt": "Measured coastal water temperature.",
                },
            ],
        }
        passage = contract.passage(card)
        self.assertEqual(len(passage), contract.MAX_PASSAGE_CHARS)
        self.assertLess(
            passage.index("CSV columns:"), passage.index("Description:")
        )
        self.assertLess(
            passage.index("PDF excerpt:"), passage.index("Description:")
        )
        self.assertIn("station, water temperature", passage)
        self.assertIn("Measured coastal water temperature.", passage)
        self.assertNotIn("https://", passage)
        self.assertNotIn("00000000-", passage)

    def test_permutation_rejects_duplicates_missing_boolean_and_extra_output(
        self,
    ):
        good = contract.rank_scores([1, 2, 2])
        self.assertEqual(contract.validate_order(good, 3), [1, 2, 0])
        for order in ([0, 0], [0], [0, True], [0, 2], ["0", 1]):
            with self.assertRaises(ValueError):
                contract.validate_order(
                    {
                        "order": order,
                        "model_revision": contract.MODEL_REVISION,
                    },
                    2,
                )
        with self.assertRaises(ValueError):
            contract.validate_order({**good, "url": "https://evil.invalid"}, 3)
        with self.assertRaises(ValueError):
            contract.validate_order({**good, "model_revision": "0" * 40}, 3)
        for scores in ([float("nan")], [True], [float("inf")]):
            with self.assertRaises(ValueError):
                contract.rank_scores(scores)

    def test_scores_match_the_order_and_older_servers_stay_valid(self):
        good = contract.rank_scores([0.123456, 3, -2.5])
        self.assertEqual([0.1235, 3.0, -2.5], good["scores"])
        self.assertEqual(
            ([1, 0, 2], [0.1235, 3.0, -2.5]),
            contract.validate_ranking(good, 3),
        )
        legacy = {"order": [1, 0], "model_revision": contract.MODEL_REVISION}
        self.assertEqual(([1, 0], None), contract.validate_ranking(legacy, 2))
        for scores in (
            None,
            [1.0],
            [1.0, 2.0, float("nan")],
            [1.0, 2.0, True],
            [1.0, 2.0, "3"],
            # Scores that imply a different order than the one reported.
            [3.0, 0.0, -1.0],
        ):
            with self.subTest(scores=scores), self.assertRaises(ValueError):
                contract.validate_ranking({**good, "scores": scores}, 3)
        # Ties keep the earlier passage first, as the server orders them.
        self.assertEqual(
            [0, 1], contract.validate_order(contract.rank_scores([1, 1]), 2)
        )
        self.assertLessEqual(
            len(json.dumps(contract.rank_scores([-123.456789] * 20))),
            contract.MAX_RESPONSE_BYTES,
        )

    def test_lock_wait_and_inference_fit_the_request_deadline(self):
        # A request admitted after the longest wait must still be answered
        # before the API's deadline, or its ranking would only waste the GPU.
        self.assertGreater(contract.LOCK_WAIT_S, 0)
        self.assertLessEqual(
            contract.LOCK_WAIT_S + contract.INFERENCE_BUDGET_S,
            contract.REQUEST_DEADLINE_S,
        )

    def test_request_bounds(self):
        for query, passages in (
            ("", ["a"]),
            ("a", []),
            ("a", ["a"] * 21),
            ("a", ["a" * 8193]),
            ("a", ["\ud800"]),
            ("a" * 513, ["a"]),
            (True, ["a"]),
        ):
            with self.assertRaises((ValueError, UnicodeError)):
                contract.validate_request(
                    {"query": query, "passages": passages}
                )


class InferenceSlotTests(unittest.TestCase):
    def test_idle_slot_rejects_an_expired_wait_deadline(self):
        slot = InferenceSlot()
        self.assertFalse(slot.acquire(deadline=time.monotonic() - 1))
        self.assertFalse(slot.locked())


class ModelIdentityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.artifacts = {
            name: ("reviewed fixture: " + name).encode()
            for name in model.MODEL_HASHES
        }
        for name, content in self.artifacts.items():
            (self.directory / name).write_bytes(content)
        hashes = {
            name: hashlib.sha256(content).hexdigest()
            for name, content in self.artifacts.items()
        }
        pins = patch.object(model, "MODEL_HASHES", hashes)
        pins.start()
        self.addCleanup(pins.stop)
        dependencies = patch.dict(
            "sys.modules", {"torch": None, "transformers": None}
        )
        dependencies.start()
        self.addCleanup(dependencies.stop)

    def test_complete_artifact_inventory_verifies(self):
        model.verify_model(self.directory)
        for name, content in self.artifacts.items():
            path = self.directory / name
            with self.subTest(name=name):
                path.write_bytes(content + b"changed")
                try:
                    with self.assertRaisesRegex(ValueError, "identity"):
                        model.verify_model(self.directory)
                finally:
                    path.write_bytes(content)

    def test_verified_snapshot_uses_local_bpe_and_eager_fp32(self):
        torch = SimpleNamespace(
            cuda=SimpleNamespace(
                is_available=lambda: True, device_count=lambda: 1
            ),
            float32=object(),
            set_num_threads=Mock(),
            set_num_interop_threads=Mock(),
            inference_mode=Mock(),
        )
        load_tokenizer, load_model = Mock(), Mock()
        transformers = SimpleNamespace(
            TokenizersBackend=SimpleNamespace(from_pretrained=load_tokenizer),
            AutoModelForSequenceClassification=SimpleNamespace(
                from_pretrained=load_model
            ),
        )
        cuda_model = load_model.return_value.eval.return_value.to.return_value
        cuda_model.parameters.return_value = []
        with (
            patch.dict("sys.modules", torch=torch, transformers=transformers),
            patch.object(model.Ranker, "rank"),
        ):
            model.Ranker(self.directory)

        load_tokenizer.assert_called_once_with(
            self.directory, local_files_only=True
        )
        load_model.assert_called_once_with(
            self.directory,
            local_files_only=True,
            trust_remote_code=True,
            dtype=torch.float32,
            attn_implementation="eager",
            use_safetensors=True,
        )

    def test_incomplete_gpu_dependencies_fail_before_loading_the_model(self):
        with (
            patch.dict(
                "sys.modules",
                torch=SimpleNamespace(),
                transformers=SimpleNamespace(),
            ),
            self.assertRaisesRegex(TypeError, "incompatible reranker"),
        ):
            model.Ranker(self.directory)

    def test_modified_artifact_is_rejected_before_model_loading(self):
        for name, content in self.artifacts.items():
            with self.subTest(artifact=name):
                path = self.directory / name
                path.write_bytes(content + b"tampered")
                try:
                    with self.assertRaisesRegex(
                        ValueError, "model identity mismatch"
                    ):
                        model.Ranker(self.directory)
                finally:
                    path.write_bytes(content)

    def test_missing_artifact_is_rejected_before_model_loading(self):
        for name, content in self.artifacts.items():
            with self.subTest(artifact=name):
                path = self.directory / name
                path.unlink()
                try:
                    with self.assertRaises(FileNotFoundError):
                        model.Ranker(self.directory)
                finally:
                    path.write_bytes(content)


class CUDAOutOfMemoryError(RuntimeError):
    """Stand-in for the CUDA exception with no PyTorch import."""


def cpu_ranker():
    ranker = model.Ranker.__new__(model.Ranker)
    ranker._batch_times = {}
    ranker._request_rejected_since = None
    ranker.torch = SimpleNamespace(
        cuda=SimpleNamespace(OutOfMemoryError=CUDAOutOfMemoryError)
    )
    ranker._score_batch = Mock(
        side_effect=lambda _query, docs, _deadline: [
            i + 1 for i in range(len(docs))
        ]
    )
    return ranker


def batch_clock(test, *extra_modules):
    clock = SimpleNamespace(now=100.0)
    # Keep asyncio and thread waits on the real clock.
    fake_time = SimpleNamespace(monotonic=lambda: clock.now)
    for module in (model, server, *extra_modules):
        test.enterContext(patch.object(module, "time", fake_time))
    return clock


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.ranker = cpu_ranker()
        self.server = Server(("127.0.0.1", 0), self.ranker)
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, raw, path="/rerank", headers=None):
        connection = http.client.HTTPConnection(
            *self.server.server_address, timeout=3
        )
        try:
            connection.request(
                "POST",
                path,
                raw,
                headers or {"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_model_only_returns_permutation_and_errors_are_sanitized(self):
        raw = json.dumps({"query": "find data", "passages": ["one", "two"]})
        self.assertEqual(
            self.request(raw), (200, contract.rank_scores([1, 2]))
        )
        self.ranker._score_batch.side_effect = RuntimeError("secret detail")
        status, value = self.request(raw)
        self.assertEqual(status, 503)
        self.assertNotIn("secret", str(value))
        self.assertFalse(self.server.inference.locked())

    def test_invalid_requests_do_not_invoke_model(self):
        for raw in (
            '{"query":"a","query":"b","passages":["x"]}',
            '{"query":NaN}',
            json.dumps(
                {
                    "query": "x",
                    "passages": ["y"],
                    "url": "https://evil.invalid",
                }
            ),
        ):
            self.assertEqual(self.request(raw)[0], 400)
        self.assertEqual(self.request("{}", "/api/chat")[0], 404)
        self.assertEqual(
            self.request("{}", headers={"Content-Type": "text/plain"})[0], 400
        )
        self.ranker._score_batch.assert_not_called()

    def test_a_body_over_one_mebibyte_is_refused_from_its_length(self):
        raw = json.dumps({"query": "x", "passages": ["y"]})
        self.assertEqual(200, self.request(raw.ljust(1048576))[0])
        self.ranker._score_batch.reset_mock()
        # Send only the headers: the server must answer without the body.
        headers = {
            "Content-Type": "application/json",
            "Content-Length": "1048577",
        }
        self.assertEqual(400, self.request("", headers=headers)[0])
        self.ranker._score_batch.assert_not_called()

    def rank_before(self, passages, deadline):
        return self.request(
            json.dumps({"query": "fixture", "passages": passages}),
            headers={
                "Content-Type": "application/json",
                contract.DEADLINE_HEADER: str(int(deadline * 1000)),
            },
        )

    def test_cold_batch_admission_reserves_inference_time(self):
        batch_clock(self)
        self.assertEqual(
            self.rank_before(["one"], 100.5), (504, {"error": "timeout"})
        )
        self.ranker._score_batch.assert_not_called()
        self.assertFalse(self.server.inference.locked())

    def test_request_admission_checks_every_batch_after_slot_wait(self):
        clock = batch_clock(self)
        slot = self.server.inference
        acquire = slot.acquire

        def acquire_after_wait(**kwargs):
            claimed = acquire(**kwargs)
            clock.now += 0.5
            return claimed

        with patch.object(slot, "acquire", side_effect=acquire_after_wait):
            # Two full batches and a tail need 2.25 s, with 2 s left at entry.
            self.assertEqual(
                self.rank_before(["one"] * 9, 102.5),
                (504, {"error": "timeout"}),
            )
        self.ranker._score_batch.assert_not_called()
        self.assertFalse(slot.locked())

    def test_next_batch_uses_measured_inference_time(self):
        clock = batch_clock(self)

        def score(_query, documents, _deadline):
            clock.now += 1.0
            return [1] * len(documents)

        self.ranker._score_batch.side_effect = score
        self.assertEqual(
            self.rank_before(["one"] * 8, 101.875), (504, {"error": "timeout"})
        )
        self.ranker._score_batch.assert_called_once()
        self.assertFalse(self.server.inference.locked())

    def test_request_admission_uses_measured_inference_time(self):
        clock = batch_clock(self)

        def score(_query, documents, _deadline):
            clock.now += 1.0
            return [1] * len(documents)

        self.ranker._score_batch.side_effect = score
        self.assertEqual(
            self.rank_before(["one"] * 4, 101.125),
            (200, contract.rank_scores([1] * 4)),
        )
        self.ranker._score_batch.reset_mock()
        self.assertEqual(
            self.rank_before(["two"] * 8, 102.875), (504, {"error": "timeout"})
        )
        self.ranker._score_batch.assert_not_called()
        self.assertFalse(self.server.inference.locked())

    def measure_slow_batch(self):
        clock = batch_clock(self)
        timing = SimpleNamespace(elapsed=1.375)

        def score(_query, documents, _deadline):
            clock.now += timing.elapsed
            return [1] * len(documents)

        self.ranker._score_batch.side_effect = score
        self.assertEqual(
            self.rank_before(["one"] * 4, clock.now + 6),
            (200, contract.rank_scores([1] * 4)),
        )
        self.ranker._score_batch.reset_mock()
        return clock, timing

    def test_sustained_request_rejection_allows_one_recovery_probe(self):
        clock, timing = self.measure_slow_batch()
        timing.elapsed = 0.125
        passages = ["one"] * 20
        timeout = (504, {"error": "timeout"})
        first_rejection = clock.now

        self.assertEqual(self.rank_before(passages, clock.now + 6), timeout)
        clock.now = first_rejection + 29
        self.assertEqual(self.rank_before(passages, clock.now + 6), timeout)
        self.ranker._score_batch.assert_not_called()

        clock.now = first_rejection + 30
        self.assertEqual(
            self.rank_before(passages, clock.now + 6),
            (200, contract.rank_scores([1] * 20)),
        )
        self.assertEqual(self.ranker._score_batch.call_count, 5)
        # A single probe leaves the slow sample in the p95.
        self.assertEqual(self.rank_before(passages, clock.now + 6), timeout)
        self.assertEqual(self.ranker._score_batch.call_count, 5)
        self.assertFalse(self.server.inference.locked())

    def test_probe_still_checks_the_remaining_budget_before_each_batch(self):
        clock, _timing = self.measure_slow_batch()
        passages = ["one"] * 20
        timeout = (504, {"error": "timeout"})
        self.assertEqual(self.rank_before(passages, clock.now + 6), timeout)
        self.ranker._score_batch.assert_not_called()

        clock.now += 30
        self.assertEqual(self.rank_before(passages, clock.now + 6), timeout)
        self.assertEqual(self.ranker._score_batch.call_count, 4)
        self.assertFalse(self.server.inference.locked())

    def test_idle_ranker_recovers_when_the_slow_sample_expires(self):
        clock, timing = self.measure_slow_batch()
        timing.elapsed = 0.125
        passages = ["one"] * 20
        clock.now += 119
        self.assertEqual(
            self.rank_before(passages, clock.now + 6),
            (504, {"error": "timeout"}),
        )
        self.ranker._score_batch.assert_not_called()

        clock.now += 1
        self.assertEqual(
            self.rank_before(passages, clock.now + 6),
            (200, contract.rank_scores([1] * 20)),
        )
        self.assertEqual(self.ranker._score_batch.call_count, 5)

    def test_admitted_batch_keeps_the_slot_until_its_forward_returns(self):
        clock = batch_clock(self)

        def score(_query, documents, _deadline):
            clock.now += 2.0
            self.assertTrue(self.server.inference.locked())
            return [1] * len(documents)

        self.ranker._score_batch.side_effect = score
        self.assertEqual(
            self.rank_before(["one"] * 8, 101.625), (504, {"error": "timeout"})
        )
        self.ranker._score_batch.assert_called_once()
        self.assertFalse(self.server.inference.locked())

    def in_background(self, raw):
        """Send ``raw`` from another thread; join it for the reply."""
        executor = self.enterContext(ThreadPoolExecutor(max_workers=1))
        reply = executor.submit(self.request, raw)
        return lambda: reply.result(timeout=5)

    def test_busy_after_the_bounded_wait_keeps_the_existing_slot(self):
        self.server.lock_wait = 0.2
        raw = json.dumps({"query": "x", "passages": ["y"]})
        with self.server.inference:
            started = time.monotonic()
            self.assertEqual(self.request(raw), (503, {"error": "busy"}))
            self.assertGreaterEqual(time.monotonic() - started, 0.2)
            self.assertTrue(self.server.inference.locked())
        self.ranker._score_batch.assert_not_called()

    def test_concurrent_request_waits_for_the_running_ranking(self):
        self.server.inference = ObservedLock()
        entered, finish = threading.Event(), threading.Event()
        running, overlap = [], []

        def score(_query, passages, _deadline):
            overlap.append(bool(running))
            running.append(True)
            if len(overlap) == 1:
                entered.set()
                self.assertTrue(finish.wait(5))
            running.pop()
            return [1] * len(passages)

        self.ranker._score_batch.side_effect = score
        raw = json.dumps({"query": "find data", "passages": ["one", "two"]})
        first = self.in_background(raw)
        try:
            self.assertTrue(entered.wait(3))
            second = self.in_background(raw)
            # The second request reached the held GPU slot before it was freed.
            self.assertTrue(self.server.inference.contended.wait(3))
        finally:
            finish.set()
        self.assertEqual(first()[0], 200)
        self.assertEqual(second(), (200, contract.rank_scores([1, 1])))
        self.assertEqual(overlap, [False, False])

    def test_watchdog_is_armed_only_for_the_slot_holder(self):
        self.server.inference = ObservedLock()
        raw = json.dumps({"query": "find data", "passages": ["one", "two"]})
        with patch("depositarai.reranker.server.threading.Timer") as timer:
            with self.server.inference:
                reply = self.in_background(raw)
                self.assertTrue(self.server.inference.contended.wait(3))
                # Waiting for the slot is not GPU work.
                timer.assert_not_called()
            self.assertEqual(reply()[0], 200)
        self.assertEqual(timer.call_args.args[0], 9)
        self.assertEqual(timer.call_args.kwargs["args"], (70,))
        timer.return_value.start.assert_called_once()
        timer.return_value.cancel.assert_called_once()

    def test_watchdog_exits_when_admitted_inference_is_stuck(self):
        stuck = threading.Event()
        self.ranker._score_batch.side_effect = lambda *_, **_kwargs: (
            stuck.wait(5) and {}
        )
        real_timer = threading.Timer

        def shortened(_interval, function, args):
            return real_timer(0.1, function, args=args)

        with (
            patch("depositarai.reranker.server.threading.Timer", shortened),
            patch("depositarai.reranker.server.os._exit") as exit_process,
        ):
            # The stand-in exit lets the stuck call return so the test ends.
            exit_process.side_effect = lambda _code: stuck.set()
            status, _ = self.request(
                json.dumps({"query": "find data", "passages": ["one"]})
            )
        exit_process.assert_called_once_with(70)
        self.assertEqual(status, 503)
        self.assertFalse(self.server.inference.locked())


class RerankingBackend(LocalBackend):
    """The API's backend with ranking enabled and no other settings."""

    def dispatch(self, operation, payload):
        return backend_operations.run(
            operation, payload, SimpleNamespace(rerank_enabled=True)
        )


class APIClientTests(unittest.IsolatedAsyncioTestCase):
    """The API's rerank operation against the actual reranker server."""

    def setUp(self):
        self.ranker = cpu_ranker()
        self.server = Server(("127.0.0.1", 0), self.ranker)
        self.server.lock_wait = 0.2
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.origin = "http://%s:%d" % self.server.server_address
        address = patch(
            "depositarai.api.backend_operations.service_address",
            return_value=self.origin,
        )
        address.start()
        self.addCleanup(address.stop)
        self.payload = {"query": "find data", "passages": ["one", "two"]}

    async def rerank(self):
        return await RerankingBackend().call("rerank", self.payload, 5)

    async def test_ranker_receives_the_backend_deadline(self):
        await RerankingBackend().call("rerank", self.payload, 1)
        deadline = self.ranker._score_batch.call_args.args[2]
        self.assertIsNotNone(deadline)
        self.assertLessEqual(deadline, time.monotonic() + 1)

    async def test_a_reranker_elsewhere_has_another_clock(self):
        """Its machine started earlier, so our deadline would be over there."""
        there = Mock(wraps=time, monotonic=lambda: time.monotonic() + 1e6)
        address = {"SEARCH_API_RERANKER_ADDRESS": self.origin + "/"}
        with (
            patch("depositarai.reranker.server.time", there),
            patch("depositarai.reranker.model.time", there),
        ):
            with self.assertRaises(BackendTimeout):
                await self.rerank()
            with patch.dict(os.environ, address):
                self.assertEqual([1, 0], (await self.rerank())["order"])

    async def test_ranking_crosses_the_backend_boundary(self):
        observed_prompt = "e" * 64
        with patch(
            "depositarai.reranker.server.PROMPT_SHA256", observed_prompt
        ):
            self.assertEqual(
                await self.rerank(),
                contract.rank_scores([1, 2])
                | {
                    "_reranker_digests": [
                        contract.MODEL_SHA256,
                        observed_prompt,
                    ]
                },
            )

    async def test_each_forward_reports_real_tokens_and_elapsed_time(self):
        del self.ranker._score_batch
        self.ranker.torch.inference_mode = nullcontext
        mask = Mock()
        mask.sum.return_value.item.return_value = 17
        self.ranker.tokenizer = Mock(return_value={"attention_mask": mask})
        self.ranker.model = Mock()
        logits = self.ranker.model.return_value.logits
        logits.view.return_value.cpu.return_value.tolist.return_value = [1, 2]
        plain = await self.rerank()
        with (
            capture_stages(True, metrics=True) as trace,
            patch.object(model, "perf_counter_ns", side_effect=[0, 123]),
        ):
            self.assertEqual(plain, await self.rerank())
        (row,) = trace.turn_data()["rerank_calls"]
        self.assertEqual(
            [{"prompt_eval_count": 17, "eval_count": 0, "eval_duration": 123}],
            row["batches"],
        )

    async def test_legacy_or_invalid_digests_leave_ranking_available(self):
        for value in (None, "invalid"):
            with (
                self.subTest(value=value),
                patch("depositarai.reranker.server.PROMPT_SHA256", str(value)),
            ):
                self.assertEqual(
                    await self.rerank(), contract.rank_scores([1, 2])
                )

    async def test_cuda_oom_retries_failed_batch_with_one_budget(self):
        self.payload["passages"] = [str(i) for i in range(10)]
        for overrun in (False, True):
            with self.subTest(overrun=overrun):
                clock, batches = time.monotonic(), []

                def score(_query, documents, _deadline):
                    nonlocal clock
                    self.assertTrue(self.server.inference.locked())
                    batches.append(documents)
                    if overrun:
                        clock += contract.INFERENCE_BUDGET_S / 3
                    if documents == ["4", "5", "6", "7"]:
                        raise CUDAOutOfMemoryError("fixture allocation failed")
                    return [float(document) for document in documents]

                self.ranker._score_batch.side_effect = score
                with patch.object(
                    model, "time", SimpleNamespace(monotonic=lambda: clock)
                ):
                    if overrun:
                        with self.assertRaises(BackendFailure):
                            await self.rerank()
                    else:
                        self.assertEqual(
                            await self.rerank(),
                            contract.rank_scores(list(range(10)))
                            | {
                                "_reranker_digests": [
                                    contract.MODEL_SHA256,
                                    contract.PROMPT_SHA256,
                                ]
                            },
                        )
                retried = range(4, 5 if overrun else 10)
                self.assertEqual(
                    [["0", "1", "2", "3"], ["4", "5", "6", "7"]]
                    + [[str(i)] for i in retried],
                    batches,
                )
                self.assertFalse(self.server.inference.locked())

    async def test_reranker_busy_after_its_wait_is_reported_as_busy(self):
        with self.server.inference:
            with self.assertRaises(BackendBusy):
                await self.rerank()
        self.ranker._score_batch.assert_not_called()

    async def wait_for_queue(self, count):
        slot = self.server.inference
        for _ in range(200):
            with slot._changed:
                if len(slot._waiting) == count:
                    return
            await asyncio.sleep(0.005)
        self.fail(f"expected {count} queued rankings")

    def submit(self, query, passages, timeout):
        return asyncio.create_task(
            RerankingBackend().call(
                "rerank", {"query": query, "passages": passages}, timeout
            )
        )

    async def test_expired_waiter_frees_capacity_and_preserves_fifo(self):
        clock = batch_clock(self, backend_contract)
        short_timeout = 2
        self.server.lock_wait = contract.REQUEST_DEADLINE_S
        self.server.slots = threading.BoundedSemaphore(2)
        backend = RerankingBackend()
        tasks = []

        def submit(query, timeout=contract.REQUEST_DEADLINE_S):
            task = asyncio.create_task(
                backend.call(
                    "rerank", self.payload | {"query": query}, timeout
                )
            )
            tasks.append(task)
            return task

        try:
            with self.server.inference:
                expired = submit("short", timeout=short_timeout)
                await self.wait_for_queue(1)
                submit("first")
                await self.wait_for_queue(2)
                slot = self.server.inference
                with slot._changed:
                    clock.now += short_timeout
                    slot._changed.notify_all()
                with self.assertRaises(BackendTimeout):
                    await expired
                await self.wait_for_queue(1)
                self.assertTrue(
                    await asyncio.to_thread(
                        self.server.slots.acquire, timeout=5
                    )
                )
                self.server.slots.release()
                submit("second")
                await self.wait_for_queue(2)
                self.ranker._score_batch.assert_not_called()
            results = await asyncio.gather(*tasks[1:])
        finally:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual([item["order"] for item in results], [[1, 0]] * 2)
        self.assertEqual(
            [call.args[0] for call in self.ranker._score_batch.call_args_list],
            ["first", "second"],
        )
        self.assertFalse(self.server.inference.locked())

    async def test_expired_active_ranking_stops_before_its_next_batch(self):
        clock = batch_clock(self, backend_contract)
        first, release_first = threading.Event(), threading.Event()
        batches, tasks = [], []
        short_timeout = 2

        def score(query, documents, _deadline):
            batches.append((query, documents))
            if query == "long" and documents[0] == "0":
                first.set()
                self.assertTrue(release_first.wait(5))
            elif query == "short":
                # Expire the short request while its first batch owns the slot.
                clock.now += short_timeout + 0.125
            return [int(document) for document in documents]

        self.ranker._score_batch.side_effect = score
        self.server.lock_wait = contract.REQUEST_DEADLINE_S
        documents = [str(i) for i in range(8)]
        long = self.submit("long", documents, contract.REQUEST_DEADLINE_S)
        tasks.append(long)
        try:
            self.assertTrue(await asyncio.to_thread(first.wait, 5))
            expired = self.submit("short", documents, short_timeout)
            tasks.append(expired)
            await self.wait_for_queue(1)
            healthy = self.submit(
                "healthy", ["2", "1"], contract.REQUEST_DEADLINE_S
            )
            tasks.append(healthy)
            await self.wait_for_queue(2)
            release_first.set()
            with self.assertRaises(BackendTimeout):
                await expired
            self.assertEqual([0, 1], (await healthy)["order"])
            self.assertEqual(list(range(8)), (await long)["scores"])
        finally:
            release_first.set()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual(
            batches,
            [
                ("long", documents[:4]),
                ("short", documents[:4]),
                ("healthy", ["2", "1"]),
                ("long", documents[4:]),
            ],
        )
        self.assertFalse(self.server.inference.locked())

    async def test_cancelled_adapter_stops_queued_and_active_work(self):
        entered, release, escaped = (threading.Event() for _ in range(3))
        batches = []

        def score(query, documents, _deadline):
            batches.append(query)
            if query == "active":
                entered.set()
                if not release.wait(2):
                    escaped.set()
            return [1] * len(documents)

        self.ranker._score_batch.side_effect = score
        self.server.lock_wait = 2
        active = self.submit("active", ["p"] * 8, 5)
        tasks = [active]
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            queued = self.submit("queued", ["p"], 5)
            tasks.append(queued)
            await self.wait_for_queue(1)
            queued.cancel()
            await self.wait_for_queue(0)
            healthy = self.submit("healthy", ["p"], 2)
            tasks.append(healthy)
            await self.wait_for_queue(1)
            active.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await active
            release.set()
            self.assertEqual([0], (await healthy)["order"])
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertFalse(escaped.is_set())
        self.assertEqual(["active", "healthy"], batches)

    async def test_managed_slot_drains_cancelled_ranker_before_next_exchange(
        self,
    ):
        backend = RerankingBackend(turn_slots=2, scope_slots=1, answer_slots=1)
        entered, release, escaped = (threading.Event() for _ in range(3))
        batches = []

        def score(query, documents, _deadline):
            batches.append(query)
            if query == "active":
                entered.set()
                if not release.wait(2):
                    escaped.set()
            return [1] * len(documents)

        def submit(query, passages):
            return asyncio.create_task(
                backend.call(
                    "rerank", {"query": query, "passages": passages}, 5
                )
            )

        self.ranker._score_batch.side_effect = score
        active = submit("active", ["p"] * 8)
        tasks = [active]
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            active.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await active
            healthy = submit("healthy", ["p"])
            tasks.append(healthy)
            slot = backend.model_slots._slots["rerank"]
            async with asyncio.timeout(1):
                while not slot._waiting():
                    await asyncio.sleep(0.001)
            self.assertEqual(batches, ["active"])
            release.set()
            self.assertEqual(
                [0], (await asyncio.wait_for(healthy, 2))["order"]
            )
            self.assertEqual(batches, ["active", "healthy"])
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertFalse(escaped.is_set())

    async def test_reranker_failure_is_not_reported_as_busy(self):
        self.ranker._score_batch.side_effect = RuntimeError("PRIVATE")
        with self.assertRaises(BackendFailure) as caught:
            await self.rerank()
        self.assertNotIsInstance(caught.exception, BackendBusy)
        self.assertNotIn("PRIVATE", str(caught.exception))

    async def test_only_the_rerankers_own_busy_reply_is_busy(self):
        url = self.origin + "/rerank"
        busy = json.dumps({"error": "busy"}).encode()
        for status, address, body in (
            (429, url, busy),
            (500, url, busy),
            (503, url, b'{"error": "ranking_unavailable"}'),
            (503, url, b'{"error": "busy", "error": "none"}'),
            (503, url, b"busy"),
            (503, "http://elsewhere.invalid:8001/rerank", busy),
        ):
            with (
                self.subTest(status=status, address=address, body=body),
                patch(
                    "depositarai.api.backend_operations.UrllibTransport"
                ) as transport,
            ):
                transport.return_value.send.return_value = SimpleNamespace(
                    status=status, url=address, body=body
                )
                with self.assertRaises(BackendFailure) as caught:
                    await self.rerank()
                self.assertNotIsInstance(caught.exception, BackendBusy)


class ObservedLock(InferenceSlot):
    """The GPU lock, noting when a request has to wait for it."""

    def __init__(self):
        super().__init__()
        self.contended = threading.Event()

    def acquire(self, **kwargs):
        if self.locked():
            self.contended.set()
        return super().acquire(**kwargs)
