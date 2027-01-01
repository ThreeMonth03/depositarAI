"""Pinned-model warmup mocked at the HTTP boundary, with no real inference."""

import json
import subprocess
import sys
import time
import unittest
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch

from depositarai.model_policy import (
    ANSWER_MODEL,
    ANSWER_MODEL_DIGEST,
    OLLAMA_BASE_URL,
    QUESTION_MODEL,
    QUESTION_MODEL_DIGEST,
    SCOPE_MODEL,
    SCOPE_MODEL_DIGEST,
)
from depositarai.ollama import AnswerModelClient
from depositarai.operations.shared import runtime_probe
from depositarai.operations.shared.paths import repository_root
from depositarai.operations.shared.runtime_probe import (
    ProbeTransport,
    probe_models,
)
from depositarai.scope_classifier import (
    OllamaAdapterError,
    OllamaScopeClassifier,
)
from depositarai.transport.http import HTTPRequest, HTTPResponse


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


PINS = {
    "scope": (SCOPE_MODEL, SCOPE_MODEL_DIGEST),
    "planner": (ANSWER_MODEL, ANSWER_MODEL_DIGEST),
    "question": (QUESTION_MODEL, QUESTION_MODEL_DIGEST),
}


class ModelHTTP:
    def __init__(self, role, clock):
        self.role = role
        self.clock = clock
        self.model, self.digest = PINS[role]
        self.ctx = 4096 if role == "scope" else 16384
        self.requests = []
        self.loaded = False
        self.tags_digest = self.digest
        self.ps_digest = self.digest
        self.vram = 1000
        self.size = 1000
        self.delay = 11.78
        self.completion_reason = "stop"
        self.private_content = False
        self.duplicate_resident = False
        self.fail_path = None

    def send(self, request, *, timeout, max_bytes):
        self.requests.append((request, timeout, max_bytes))
        path = request.url.removeprefix(OLLAMA_BASE_URL)
        if path == self.fail_path:
            raise OSError("PRIVATE UPSTREAM ERROR")
        if path == "/api/tags":
            value = {
                "models": [{"name": self.model, "digest": self.tags_digest}]
            }
        elif path == "/api/ps":
            value = {"models": []}
            if self.loaded:
                row = {
                    "name": self.model,
                    "digest": self.ps_digest,
                    "size": self.size,
                    "size_vram": self.vram,
                    "context_length": self.ctx,
                }
                value["models"] = (
                    [row, row] if self.duplicate_resident else [row]
                )
        elif path == "/api/chat":
            self.clock.now += self.delay
            self.loaded = True
            output = (
                {"decision": "search"}
                if self.role == "scope"
                else {"ready": True}
            )
            value = {
                "model": self.model,
                "done": True,
                "done_reason": self.completion_reason,
                "message": {
                    "role": "assistant",
                    "content": "PRIVATE CONTENT"
                    if self.private_content
                    else json.dumps(output),
                    "thinking": "PRIVATE THINKING",
                },
                "load_duration": 9_610_000_000,
                "prompt_eval_duration": 300_000_000,
                "eval_duration": 411_750_000,
                "prompt_eval_count": 100,
                "eval_count": 12,
            }
        else:
            raise AssertionError("Unapproved request")
        return HTTPResponse(
            200,
            (("Content-Type", "application/json"),),
            json.dumps(value).encode(),
            request.url,
        )


class RuntimeProbeTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.scope = ModelHTTP("scope", self.clock)
        self.planner = ModelHTTP("planner", self.clock)
        self.transports = {"scope": self.scope, "planner": self.planner}

    def run_probe(self, **kwargs):
        return probe_models(
            transports=self.transports, clock=self.clock, **kwargs
        )

    def test_one_role_checks_residency_without_the_other_server(self):
        del self.transports["scope"]
        report = self.run_probe(roles=["planner"])
        self.assertEqual(report["status"], "ready")
        [row] = report["models"]
        self.assertEqual(row["digest"], ANSWER_MODEL_DIGEST)
        self.assertEqual(row["num_ctx"], 16384)
        self.assertEqual(row["processor"], "GPU")
        self.planner.vram = 500
        report = self.run_probe(roles=["planner"])
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["models"][0]["processor"], "CPU+GPU")

    def test_the_question_model_loads_as_its_searches_need_it(self):
        self.assertNotIn("question", runtime_probe.ROLES)
        small = ModelHTTP("question", self.clock)
        self.transports["question"] = small
        report = self.run_probe(roles=["question"])
        self.assertEqual(report["status"], "ready")
        [sent] = [r.body for r, *_ in small.requests if r.method == "POST"]
        body = json.loads(sent)
        self.assertEqual(body["model"], QUESTION_MODEL)
        self.assertIs(body["think"], False)
        self.assertEqual(body["options"]["num_ctx"], 16384)

    def test_parallel_release_warmup_overlaps_both_fixed_model_requests(self):
        for blocked in (False, True):
            with self.subTest(blocked=blocked):
                barrier = Barrier(2, timeout=2)
                for role in ("scope", "planner"):
                    upstream = ModelHTTP(role, Clock())
                    send = upstream.send

                    def exchange(request, *, role=role, send=send, **options):
                        if request.method == "POST":
                            barrier.wait()
                            if blocked and role == "planner":
                                raise OSError("fixture timeout")
                        return send(request, **options)

                    self.transports[role] = Mock(send=exchange)
                report = probe_models(
                    transports=self.transports,
                    clock=time.monotonic,
                    parallel=True,
                )
                self.assertEqual(
                    ["scope", "planner"],
                    [row["role"] for row in report["models"]],
                )
                self.assertEqual("ready", report["models"][0]["status"])
                self.assertEqual(
                    "blocked" if blocked else "ready", report["status"]
                )

    def test_loads_exact_two_pins_reports_full_gpu_and_no_generated_text(self):
        report = self.run_probe()
        self.assertEqual(report["status"], "ready")
        self.assertEqual(report["keep_alive"], -1)
        self.assertEqual(report["gpu_uuid_verification"], "external_required")
        self.assertFalse(report["search_quality_verified"])
        self.assertEqual(report["total_ms"], 23560)
        for row in report["models"]:
            self.assertEqual(row["processor"], "GPU")
            self.assertFalse(row["resident_before"])
            self.assertEqual(row["load_ms"], 9610)
            self.assertEqual(row["decode_ms"], 411.75)
        self.assertNotIn("PRIVATE", json.dumps(report))
        self.assertEqual(
            [row["model"] for row in report["models"]],
            [SCOPE_MODEL, ANSWER_MODEL],
        )

    def test_warmup_context_and_inference_options_are_server_owned(self):
        self.run_probe()
        for upstream in (self.scope, self.planner):
            chats = [
                request
                for request, _, _ in upstream.requests
                if request.method == "POST"
            ]
            self.assertEqual(len(chats), 1)
            payload = json.loads(chats[0].body)
            self.assertEqual(payload["model"], upstream.model)
            self.assertEqual(payload["options"]["num_ctx"], upstream.ctx)
            self.assertEqual(
                payload["options"]["num_predict"],
                64 if upstream.role == "scope" else 2048,
            )
            self.assertEqual(payload["keep_alive"], -1)
            self.assertFalse(payload["stream"])
            self.assertNotIn("tools", payload)
            self.assertNotIn("tool_choice", payload)
        self.assertEqual(
            json.loads(self.planner.requests[2][0].body)["think"], "low"
        )

    def test_warmup_loads_each_model_as_real_requests_do(self):
        """A differing load setting restarts the model on the next request."""
        self.run_probe()
        real = {}

        class Capture:
            def __init__(self, role, upstream):
                self.role, self.upstream = role, upstream

            def send(self, request, **_options):
                if request.method == "POST":
                    real[self.role] = json.loads(request.body)
                    raise RuntimeError("captured")
                return self.upstream.send(request, timeout=5, max_bytes=65536)

        planner = AnswerModelClient(
            Capture("planner", ModelHTTP("planner", Clock()))
        )
        with self.assertRaisesRegex(RuntimeError, "captured"):
            planner.generate("prompt", "query", {"type": "object"})
        scope = OllamaScopeClassifier(
            transport=Capture("scope", ModelHTTP("scope", Clock()))
        )
        with self.assertRaisesRegex(
            OllamaAdapterError, "upstream_unavailable"
        ):
            scope.assess("尋找公開的降雨資料集")
        for role, upstream in (
            ("scope", self.scope),
            ("planner", self.planner),
        ):
            warmup = next(
                json.loads(request.body)
                for request, _, _ in upstream.requests
                if request.method == "POST"
            )
            with self.subTest(role=role):
                for field in ("truncate", "shift"):
                    self.assertEqual(warmup.get(field), real[role].get(field))
                self.assertEqual(
                    warmup["options"]["num_ctx"],
                    real[role]["options"]["num_ctx"],
                )

    def test_pre_and_post_pin_checks_and_post_residency_are_required(self):
        self.run_probe()
        for upstream in (self.scope, self.planner):
            self.assertEqual(
                [
                    request.url.removeprefix(OLLAMA_BASE_URL)
                    for request, _, _ in upstream.requests
                ],
                ["/api/tags", "/api/ps", "/api/chat", "/api/ps", "/api/tags"],
            )

    def test_mismatched_pin_cannot_trigger_inference_or_download(self):
        self.scope.tags_digest = "a" * 64
        report = self.run_probe()
        self.assertEqual(report["status"], "blocked")
        self.assertFalse(
            any(
                request.method == "POST"
                for request, _, _ in self.scope.requests
            )
        )
        self.assertEqual(report["models"][0]["code"], "warmup_failed")

    def test_cpu_fallback_or_mixed_residency_is_not_ready(self):
        for vram, processor in ((0, "CPU"), (500, "CPU+GPU")):
            self.scope.vram = vram
            with self.subTest(vram=vram):
                report = self.run_probe()
                row = report["models"][0]
                self.assertEqual(report["status"], "blocked")
                self.assertEqual(row["processor"], processor)
                self.assertEqual(row["code"], "full_gpu_residency_required")

    def test_wrong_context_resident_digest_duplicate_and_metrics_block(self):
        for field, invalid in (
            ("ctx", 8192),
            ("ctx", 32768),
            ("ps_digest", "a" * 64),
            ("duplicate_resident", True),
            ("size", True),
        ):
            before = getattr(self.planner, field)
            setattr(self.planner, field, invalid)
            with self.subTest(field=field):
                self.assertEqual(self.run_probe()["status"], "blocked")
            setattr(self.planner, field, before)

    def test_incomplete_or_private_output_is_not_readiness(self):
        for field, invalid in (
            ("completion_reason", "length"),
            ("private_content", True),
        ):
            previous = getattr(self.scope, field)
            setattr(self.scope, field, invalid)
            with self.subTest(field=field):
                report = self.run_probe()
                self.assertEqual(report["status"], "blocked")
                self.assertNotIn("PRIVATE", json.dumps(report))
            setattr(self.scope, field, previous)

    def test_timeout_exhausts_budget_without_retry_or_next_model(
        self,
    ):
        self.scope.delay = 50
        report = self.run_probe(budget_seconds=20)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(
            len(
                [
                    request
                    for request, _, _ in self.scope.requests
                    if request.method == "POST"
                ]
            ),
            1,
        )
        self.assertEqual(self.planner.requests, [])
        self.assertLessEqual(self.scope.requests[-1][1], 20)

    def test_upstream_exceptions_redirects_and_size_are_fail_closed(self):
        self.scope.fail_path = "/api/ps"
        report = self.run_probe()
        self.assertEqual(report["status"], "blocked")
        self.assertNotIn("PRIVATE", json.dumps(report))
        response = HTTPResponse(200, (), b"{}", "http://evil.example")
        bad = Mock()
        bad.send.return_value = response
        report = probe_models(
            transports={"scope": bad, "planner": bad}, clock=self.clock
        )
        self.assertEqual(report["status"], "blocked")
        bad.send.return_value = HTTPResponse(
            200, (), b" " * (128 * 1024 + 1), OLLAMA_BASE_URL + "/api/tags"
        )
        self.assertEqual(
            probe_models(
                transports={"scope": bad, "planner": bad}, clock=self.clock
            )["status"],
            "blocked",
        )

    def test_budget_is_bounded_not_bool_nan_negative_or_infinite(self):
        for budget in (True, 0, -1, 601, float("nan"), float("inf"), "300"):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                self.run_probe(budget_seconds=budget)

    def test_existing_resident_model_still_runs_inference_not_tags_only(self):
        self.scope.loaded = True
        self.planner.loaded = True
        result = self.run_probe()
        self.assertEqual(result["status"], "ready")
        self.assertTrue(
            all(row["resident_before"] for row in result["models"])
        )
        self.assertTrue(
            any(
                request.method == "POST"
                for request, _, _ in self.scope.requests
            )
        )

    def test_probe_transport_accepts_only_role_dns_not_arbitrary_urls(self):
        with patch(
            "depositarai.operations.shared.runtime_probe.service_address",
            return_value="http://172.20.0.2:11434",
        ) as resolve:
            transport = ProbeTransport("scope")
            resolve.assert_called_once_with("scope-model", 11434)
            with self.assertRaises(ValueError):
                ProbeTransport("evil")
        transport.transport = Mock()
        for request in (
            HTTPRequest("POST", OLLAMA_BASE_URL + "/api/pull", (), b"{}"),
            HTTPRequest("GET", OLLAMA_BASE_URL + "/api/ps?x=1", ()),
            HTTPRequest("GET", "http://evil.example/api/ps", ()),
        ):
            with self.subTest(url=request.url), self.assertRaises(ValueError):
                transport.send(request, timeout=5, max_bytes=1024)
        transport.transport.send.assert_not_called()

    def test_probe_import_does_not_load_worker_or_application_configuration(
        self,
    ):
        root = repository_root()
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                str(
                    Path(__file__).with_name("fixtures")
                    / "import_runtime_probe.py"
                ),
                str(root),
            ],
            capture_output=True,
            timeout=10,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_failed_chat_retains_partial_scope_row_and_continues_planner(self):
        self.scope.fail_path = "/api/chat"
        report = self.run_probe()
        self.assertEqual(
            report["models"][0],
            {
                "role": "scope",
                "model": SCOPE_MODEL,
                "digest": SCOPE_MODEL_DIGEST,
                "status": "blocked",
                "code": "warmup_failed",
                "resident_before": False,
                "num_ctx": 4096,
                "elapsed_ms": 0,
            },
        )
        self.assertEqual(report["models"][1]["status"], "ready")
        self.assertEqual(len(self.scope.requests), 3)
        self.assertEqual(len(self.planner.requests), 5)
        self.assertNotIn("PRIVATE", json.dumps(report))

    def test_deadline_clock_checks_surround_each_exchange(self):
        events = []

        def clock():
            tick = self.clock()
            events.append(("clock", tick))
            return tick

        for role, upstream in self.transports.items():
            original = upstream.send

            def send(request, *, original=original, role=role, **options):
                events.append(("request", role, request.url))
                return original(request, **options)

            upstream.send = send
        report = probe_models(transports=self.transports, clock=clock)
        self.assertEqual(report["status"], "ready")
        requests = [
            index
            for index, event in enumerate(events)
            if event[0] == "request"
        ]
        self.assertEqual(len(requests), 10)
        self.assertEqual(
            len([event for event in events if event[0] == "clock"]), 26
        )
        for index in requests:
            self.assertEqual(events[index - 1][0], "clock")
            self.assertEqual(events[index + 1][0], "clock")

    def test_budget_exhaustion_retains_unattempted_planner_row(self):
        self.scope.delay = 50
        report = self.run_probe(budget_seconds=20)
        self.assertEqual(
            report["models"][1],
            {
                "role": "planner",
                "model": ANSWER_MODEL,
                "digest": ANSWER_MODEL_DIGEST,
                "status": "blocked",
                "code": "warmup_failed",
                "elapsed_ms": 0,
            },
        )
        self.assertEqual(self.planner.requests, [])
        self.assertEqual(report["total_ms"], 50000)

    def test_role_tick_failure_is_outside_per_role_error_catch(self):
        failure = RuntimeError("PRIVATE CLOCK ERROR")
        clock = Mock(side_effect=[100.0, failure])
        with self.assertRaises(RuntimeError) as raised:
            probe_models(transports=self.transports, clock=clock)
        self.assertIs(raised.exception, failure)
        self.assertEqual(clock.call_count, 2)
        self.assertEqual(self.scope.requests, [])
        self.assertEqual(self.planner.requests, [])

    def test_transport_runtime_error_is_blocked_without_stopping_planner(self):
        self.scope.send = Mock(side_effect=RuntimeError("PRIVATE ERROR"))
        report = self.run_probe()
        self.assertEqual(report["models"][0]["code"], "warmup_failed")
        self.assertEqual(report["models"][1]["status"], "ready")
        self.assertEqual(self.scope.send.call_count, 1)
        self.assertNotIn("PRIVATE", json.dumps(report))

    def test_unrelated_transport_error_and_interrupt_propagate_unchanged(self):
        for error_type in (AssertionError, KeyboardInterrupt):
            failure = error_type("PRIVATE TRANSPORT ERROR")
            self.scope.send = Mock(side_effect=failure)
            with self.subTest(error_type=error_type):
                with self.assertRaises(error_type) as raised:
                    self.run_probe()
                self.assertIs(raised.exception, failure)
                self.assertEqual(self.scope.send.call_count, 1)
                self.assertEqual(self.planner.requests, [])

    def test_final_pin_failure_keeps_residency_without_success_metrics(self):
        original = self.scope.send

        def send(request, **options):
            if request.url.endswith("/api/tags") and self.scope.loaded:
                self.scope.tags_digest = "f" * 64
            return original(request, **options)

        self.scope.send = send
        report = self.run_probe()
        row = report["models"][0]
        self.assertEqual(row["status"], "blocked")
        self.assertEqual(row["code"], "warmup_failed")
        self.assertEqual(row["processor"], "GPU")
        self.assertEqual(row["size_bytes"], 1000)
        self.assertEqual(row["vram_bytes"], 1000)
        for field in (
            "load_ms",
            "prompt_ms",
            "decode_ms",
            "prompt_eval_count",
            "eval_count",
        ):
            self.assertNotIn(field, row)
        self.assertEqual(report["models"][1]["status"], "ready")

    def test_main_keeps_its_narrow_fixed_error_policy(self):
        with (
            patch.object(
                runtime_probe,
                "probe_models",
                side_effect=RuntimeError("PRIVATE ERROR"),
            ),
            patch("builtins.print") as printed,
        ):
            self.assertEqual(runtime_probe.main(), 1)
        printed.assert_called_once()
        self.assertIs(printed.call_args.kwargs["file"], sys.stderr)
        self.assertEqual(
            json.loads(printed.call_args.args[0]),
            {
                "schema_version": 1,
                "status": "blocked",
                "code": "warmup_failed",
            },
        )
        for error_type in (KeyError, KeyboardInterrupt):
            failure = error_type("PRIVATE ERROR")
            with (
                self.subTest(error_type=error_type),
                patch.object(
                    runtime_probe, "probe_models", side_effect=failure
                ),
                patch("builtins.print") as printed,
                self.assertRaises(error_type) as raised,
            ):
                runtime_probe.main()
            self.assertIs(raised.exception, failure)
            printed.assert_not_called()


if __name__ == "__main__":
    unittest.main()
