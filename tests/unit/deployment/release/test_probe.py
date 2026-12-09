"""Closed host receipts and private probe control flow; no Docker/GPU/secrets.

The web control-flow fixtures stand in for Pydantic's already-tested wire
models. They test chaining, state/refinement/reset and sanitization
independently of model inference; production probe code always uses the real
strict runtime models.
"""

from __future__ import annotations

from contextlib import redirect_stdout
import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest import mock

from search import eligibility
from search.api.shared.config import CONVERSATION_CONTRACT_VERSION, Settings
from search.transport.http import HTTPResponse
from search.catalog.bundle import CatalogBundle
from search.operations.deployment.release import probe
from search.operations.shared import runtime_probe


REVISION = "a" * 40
BUNDLE = "b" * 64
MANIFEST = "c" * 64
IDS = {
    "web": "1" * 64,
    "conversation-api": "2" * 64,
    "filtered-embedding": "3" * 64,
}
PRIVATE = "never-emit-private-http-body"

# The probe never opts into traces; the BFF still reports the status.
TRACE_OFF = {
    "enabled": False,
    "test_session_id": None,
    "notice_version": "search-trace-v2",
    "retention_days": 7.0,
    "capture_status": "disabled",
    "deletion_status": "none",
}
CLEARED = {"status": "cleared", "trace": TRACE_OFF}
# Deleting an already deleted session has no trace status left.
CLEARED_GONE = {"status": "cleared", "trace": None}
# The website refuses an overview when the turn found nothing relevant.
REFUSAL = {"error": {"code": "overview_unavailable"}}


def overview_body(*sources, version=1):
    """Return one sentence per source list; generated text never escapes."""
    return {
        "version": version,
        "overview": {
            "status": "ok" if sources else "none",
            "sentences": [
                {"text": PRIVATE, "sources": list(item)} for item in sources
            ],
        },
    }


def identity():
    return {
        "schema_version": 1,
        "revision": REVISION,
        "bundle_id": BUNDLE,
        "manifest_sha256": MANIFEST,
    }


def assert_failure(
    test, report, stage, code, *, key="acceptance_failure", **details
):
    failure = dict(report[key])
    elapsed = failure.pop("elapsed_ms")
    test.assertIs(type(elapsed), int)
    test.assertGreaterEqual(elapsed, 0)
    test.assertEqual({"stage": stage, "code": code, **details}, failure)


def api_ready():
    return {
        **identity(),
        "api_version_verified": True,
        "backend_ready": True,
        "pinned_backend_models_verified": True,
        "reranker_ready": True,
        "documents": 7,
        "code": "ready",
    }


def warmup_ready():
    return {
        **identity(),
        "model_warmup_verified": True,
        "full_gpu_residency_verified": True,
        "gpu_uuid_verification": "external_required",
        "keep_alive": -1,
        "models": [
            {
                "role": role,
                "model": model,
                "digest": digest,
                "num_ctx": context,
                "size_bytes": 1024,
                "vram_bytes": 1024,
                "processor": "GPU",
                "load_ms": 5000,
                "elapsed_ms": 6000,
            }
            for role, model, digest, context in (
                (
                    "scope",
                    probe.SCOPE_MODEL,
                    probe.SCOPE_MODEL_DIGEST,
                    probe.SCOPE_NUM_CTX,
                ),
                (
                    "planner",
                    probe.PLANNER_MODEL,
                    probe.PLANNER_MODEL_DIGEST,
                    probe.PLANNER_OPTIONS["num_ctx"],
                ),
            )
        ],
        "elapsed_ms": 12000,
        "code": "ready",
    }


def warmup_failed():
    return {
        **warmup_ready(),
        "model_warmup_verified": False,
        "full_gpu_residency_verified": False,
        "models": [],
        "code": "warmup_failed",
    }


def web_ready():
    return {
        **identity(),
        "website_ready": True,
        "two_turn_search_verified": True,
        "session_reset_verified": True,
        "search_quality_verified": False,
        "turns": [
            {"version": 1, "cards": 2, "elapsed_ms": 15000.125},
            {"version": 2, "cards": 1, "elapsed_ms": 15000.125},
        ],
        "overview": {"status": "ok", "sentences": 2, "elapsed_ms": 8000.125},
        "code": "ready",
    }


class FakeDocker:
    def __init__(self, api=None, website=None, warmup=None):
        self.outputs = [
            json.dumps(warmup_ready() if warmup is None else warmup).encode(),
            json.dumps(api_ready() if api is None else api).encode(),
            json.dumps(web_ready() if website is None else website).encode(),
        ]
        self.calls = []
        self.error = None

    def call(self, arguments, *, timeout):
        self.calls.append((arguments, timeout))
        if self.error:
            raise self.error
        return self.outputs.pop(0)


class HostProbeTests(unittest.TestCase):
    def verify(self, docker=None, **kwargs):
        return probe.verify_private_release(
            FakeDocker() if docker is None else docker,
            kwargs.pop("container_ids", IDS),
            revision=kwargs.pop("revision", REVISION),
            bundle_id=kwargs.pop("bundle_id", BUNDLE),
            manifest_sha256=kwargs.pop("manifest_sha256", MANIFEST),
            **kwargs,
        )

    def test_ready_uses_existing_namespaces_and_public_identity_only(self):
        docker = FakeDocker()
        with probe.phase_timer.recording() as timings:
            result = self.verify(docker)
        self.assertEqual(
            {"release_warmup", "release_readiness", "release_website_probe"},
            set(timings),
        )
        self.assertEqual(result["status"], "ready")
        for flag in (
            "model_warmup_verified",
            "readiness_verified",
            "two_turn_search_verified",
            "session_reset_verified",
        ):
            self.assertIs(result[flag], True)
        self.assertIs(result["search_quality_verified"], False)
        self.assertIs(result["gateway_verified"], False)
        self.assertEqual([item[1] for item in docker.calls], [305, 100, 285])
        for (args, _), service in zip(
            docker.calls, ("conversation-api", "conversation-api", "web")
        ):
            self.assertEqual(
                args[:5], ["exec", IDS[service], "python", "-B", "-c"]
            )
            self.assertEqual(args[-3:], [REVISION, BUNDLE, MANIFEST])
            self.assertNotIn("--network", args)
            self.assertNotIn("--privileged", args)
            self.assertNotIn(PRIVATE, json.dumps(args))
        self.assertNotIn("token", json.dumps(result))
        self.assertNotIn("query", json.dumps(result))

    def test_readiness_only_does_not_warm_models_or_claim_search_or_gateway(
        self,
    ):
        docker = FakeDocker()
        docker.outputs.pop(0)
        result = self.verify(docker, search=False)
        self.assertEqual(len(docker.calls), 1)
        self.assertEqual(result["status"], "ready")
        self.assertIsNone(result["website"])
        self.assertIs(result["search_requested"], False)
        self.assertIs(result["model_warmup_verified"], False)
        self.assertIsNone(result["warmup"])
        self.assertIs(result["two_turn_search_verified"], False)
        self.assertIs(result["session_reset_verified"], False)

    def test_failed_readiness_after_warmup_does_not_consume_search_turns(self):
        value = api_ready()
        value.update(
            backend_ready=False,
            pinned_backend_models_verified=False,
            reranker_ready=False,
            documents=0,
            code="api_probe_failed",
        )
        docker = FakeDocker(api=value)
        result = self.verify(docker)
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["readiness_verified"])
        self.assertIsNone(result["website"])
        self.assertTrue(result["model_warmup_verified"])
        self.assertEqual(len(docker.calls), 2)

    def test_failed_warmup_blocks_readiness_and_search_without_retry(self):
        docker = FakeDocker(warmup=warmup_failed())
        result = self.verify(docker)
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["model_warmup_verified"])
        self.assertFalse(result["readiness_verified"])
        self.assertIsNone(result["api"])
        self.assertIsNone(result["website"])
        self.assertEqual(len(docker.calls), 1)

    def test_warmup_rejects_identity_residency_and_nonclosed_evidence(self):
        values = []
        for changes in (
            {"revision": "f" * 40},
            {"model_warmup_verified": 1},
            {"full_gpu_residency_verified": False},
            {"keep_alive": True},
            {"keep_alive": "10m"},
            {"gpu_uuid_verification": "verified"},
            {"models": []},
            {"elapsed_ms": float("inf")},
            {"elapsed_ms": True},
            {"elapsed_ms": 305001},
            {"private": PRIVATE},
        ):
            values.append({**warmup_ready(), **changes})
        for changes in (
            {"model": PRIVATE},
            {"digest": "f" * 64},
            {"num_ctx": True},
            {"num_ctx": 16384},
            {"processor": "CPU+GPU"},
            {"vram_bytes": 512},
            {"size_bytes": True},
            {"load_ms": float("nan")},
            {"elapsed_ms": -1},
            {"private": PRIVATE},
        ):
            value = warmup_ready()
            value["models"][0].update(changes)
            values.append(value)
        value = warmup_ready()
        value["models"].reverse()
        values.append(value)
        for value in values:
            docker = FakeDocker(warmup=value)
            with (
                self.subTest(value=value),
                self.assertRaises(probe.ReleaseProbeError) as caught,
            ):
                self.verify(docker)
            self.assertEqual(len(docker.calls), 1)
            self.assertNotIn(PRIVATE, str(caught.exception))

    def test_search_failure_keeps_readiness_separate(self):
        value = web_ready()
        value.update(
            two_turn_search_verified=False,
            session_reset_verified=False,
            code="web_probe_failed",
        )
        value["turns"] = value["turns"][:1]
        result = self.verify(FakeDocker(website=value))
        self.assertEqual(result["status"], "blocked")
        self.assertTrue(result["readiness_verified"])
        self.assertFalse(result["two_turn_search_verified"])

    def test_rejects_invalid_identity_before_running(self):
        cases = [
            {"revision": REVISION[:12]},
            {"revision": "a" * 40 + ";"},
            {"bundle_id": True},
            {"manifest_sha256": "sha256:" + MANIFEST},
            {"container_ids": {**IDS, "extra": "4" * 64}},
            {"container_ids": {**IDS, "web": "2" * 64}},
            {"container_ids": {**IDS, "web": "short-name"}},
            {"search": 1},
        ]
        for kwargs in cases:
            docker = FakeDocker()
            with (
                self.subTest(kwargs=kwargs),
                self.assertRaisesRegex(
                    probe.ReleaseProbeError, "identity_invalid"
                ),
            ):
                self.verify(docker, **kwargs)
            self.assertFalse(docker.calls)

    def test_rejects_extra_private_output_duplicate_keys_and_size(self):
        cases = [
            json.dumps({**api_ready(), "private": PRIVATE}).encode(),
            b'{"schema_version":1,"schema_version":1}',
            b"[1]",
            b"NaN",
            b"x" * (probe.MAX_OUTPUT_BYTES + 1),
            "not-bytes",
        ]
        for raw in cases:
            docker = FakeDocker()
            docker.outputs[0] = raw
            with (
                self.subTest(raw=type(raw)),
                self.assertRaises(probe.ReleaseProbeError) as caught,
            ):
                self.verify(docker)
            self.assertNotIn(PRIVATE, str(caught.exception))

    def test_rejects_api_type_and_readiness_inconsistency(self):
        cases = [
            {"schema_version": True},
            {"documents": True},
            {"documents": 0},
            {"documents": 10001},
            {"backend_ready": 1},
            {"api_version_verified": False, "code": "api_probe_failed"},
            {
                "pinned_backend_models_verified": False,
                "code": "api_probe_failed",
            },
            {"reranker_ready": False},
            {"code": PRIVATE},
            {"revision": "f" * 40},
        ]
        for changes in cases:
            with (
                self.subTest(changes=changes),
                self.assertRaisesRegex(
                    probe.ReleaseProbeError, "api_contract_invalid"
                ),
            ):
                self.verify(FakeDocker(api={**api_ready(), **changes}))

    def test_rejects_web_quality_claim_and_invalid_metrics(self):
        values = []
        for changes in (
            {"search_quality_verified": True},
            {"session_reset_verified": 1},
            {"revision": "f" * 40},
            {"private": PRIVATE},
            {"turns": []},
            {"two_turn_search_verified": False},
        ):
            values.append({**web_ready(), **changes})
        for changes in (
            {"version": True},
            {"version": 2},
            {"cards": 0},
            {"cards": 4},
            {"elapsed_ms": -1},
            {"elapsed_ms": float("inf")},
            {"elapsed_ms": True},
            {"elapsed_ms": 286000},
            {"private": PRIVATE},
        ):
            value = web_ready()
            value["turns"][0].update(changes)
            values.append(value)
        for value in values:
            with (
                self.subTest(value=value),
                self.assertRaises(probe.ReleaseProbeError),
            ):
                self.verify(FakeDocker(website=value))

    def test_web_overview_evidence_is_closed_and_required_for_search(self):
        limit = probe.WEB_SECONDS * 1000
        for overview in (
            {"status": "none", "sentences": 0, "elapsed_ms": 0},
            {"status": "not_relevant", "sentences": 0, "elapsed_ms": 1.5},
            {"status": "ok", "sentences": 3, "elapsed_ms": limit},
        ):
            with self.subTest(accepted=overview):
                result = self.verify(
                    FakeDocker(website=web_ready() | {"overview": overview})
                )
                self.assertEqual(result["status"], "ready")
                self.assertEqual(result["website"]["overview"], overview)
        # A rejected overview leaves one turn and no overview evidence.
        partial = web_ready() | {
            "two_turn_search_verified": False,
            "session_reset_verified": False,
            "turns": web_ready()["turns"][:1],
            "overview": None,
            "code": "web_probe_failed",
        }
        result = self.verify(FakeDocker(website=partial))
        self.assertEqual(result["status"], "blocked")
        self.assertIsNone(result["website"]["overview"])
        missing = web_ready()
        del missing["overview"]
        values = [
            missing,
            web_ready() | {"overview": None},
            web_ready()
            | {
                "session_reset_verified": False,
                "overview": None,
                "code": "web_probe_failed",
            },
            web_ready() | {"overview": []},
            partial | {"overview": {"status": "ok"}},
            # An overview follows the first turn and cannot exist without it.
            partial
            | {
                "turns": [],
                "overview": {
                    "status": "none",
                    "sentences": 0,
                    "elapsed_ms": 1,
                },
            },
        ]
        for changes in (
            {"status": "unavailable"},
            {"status": "ok", "sentences": 0},
            {"status": "none", "sentences": 1},
            {"status": "not_relevant", "sentences": 1},
            {"sentences": 4},
            {"sentences": -1},
            {"sentences": True},
            {"sentences": 2.0},
            {"elapsed_ms": -1},
            {"elapsed_ms": float("nan")},
            {"elapsed_ms": True},
            {"elapsed_ms": "1"},
            {"elapsed_ms": limit + 1},
            {"private": PRIVATE},
        ):
            value = web_ready()
            value["overview"].update(changes)
            values.append(value)
        for value in values:
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(
                    probe.ReleaseProbeError, "web_contract_invalid"
                ),
            ):
                probe._web(value, REVISION, BUNDLE, MANIFEST)

    def test_command_failure_is_sanitized(self):
        docker = FakeDocker()
        docker.error = ValueError(PRIVATE)
        with self.assertRaisesRegex(
            probe.ReleaseProbeError, "release_probe_command_failed"
        ) as caught:
            self.verify(docker)
        self.assertNotIn(PRIVATE, str(caught.exception))

    def test_command_timeout_does_not_expose_the_command_or_its_output(self):
        docker = FakeDocker()
        original_call = docker.call

        def call(arguments, *, timeout):
            if arguments[1] == IDS["web"]:
                raise subprocess.TimeoutExpired(PRIVATE, timeout, PRIVATE)
            return original_call(arguments, timeout=timeout)

        docker.call = call
        with self.assertRaises(probe.ReleaseProbeError) as caught:
            self.verify(docker)
        details = vars(caught.exception)
        assert_failure(
            self,
            details,
            "website_probe",
            "release_probe_command_failed",
            timeout_kind="command",
        )
        self.assertNotIn(PRIVATE, json.dumps(details))

    def test_worker_cannot_export_unrecognized_failure_content(self):
        detail = {
            "stage": "first_turn",
            "code": "http_contract",
            "elapsed_ms": 13,
            "http_status": 503,
        }
        failed = {
            **web_ready(),
            "two_turn_search_verified": False,
            "session_reset_verified": False,
            "turns": [],
            "overview": None,
            "code": "web_probe_failed",
        }
        result = self.verify(
            FakeDocker(
                website={
                    **failed,
                    "acceptance_failure": detail,
                }
            )
        )
        self.assertEqual(detail, result["acceptance_failure"])
        for new in (
            {"code": PRIVATE},
            {"stage": "warmup"},
            {"elapsed_ms": True},
            {"http_status": PRIVATE},
            {"rerank_fallback": PRIVATE},
            {"timeout_kind": PRIVATE},
            {"trace": PRIVATE},
        ):
            with (
                self.subTest(fields=new),
                self.assertRaisesRegex(
                    probe.ReleaseProbeError,
                    "release_probe_web_contract_invalid",
                ),
            ):
                self.verify(
                    FakeDocker(
                        website={
                            **failed,
                            "acceptance_failure": {**detail, **new},
                        }
                    )
                )

    def test_clock_and_total_deadline_fail_closed(self):
        for ticks, code in (
            ([float("nan")], "clock_invalid"),
            ([1, 0], "deadline_exceeded"),
            ([1, 800], "deadline_exceeded"),
            ([1, 2, float("inf")], "deadline_exceeded"),
            ([1, 3, 2], "deadline_exceeded"),
        ):
            iterator = iter(ticks)
            with (
                self.subTest(ticks=ticks),
                self.assertRaisesRegex(probe.ReleaseProbeError, code),
            ):
                self.verify(clock=lambda: next(iterator))


class ScriptFixture:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def send(self, request, *, timeout, max_bytes):
        self.calls.append((request, timeout, max_bytes))
        expected_path, status, body = self.responses.pop(0)
        if isinstance(body, Exception):
            raise body
        if not request.url.endswith(expected_path):
            raise AssertionError("unexpected fixture endpoint")
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return HTTPResponse(status, (), raw, request.url)


def execute(script, fixture, *, modules=None):
    output = io.StringIO()
    with (
        mock.patch.object(sys, "argv", ["probe", REVISION, BUNDLE, MANIFEST]),
        mock.patch(
            "search.transport.http.UrllibTransport", return_value=fixture
        ),
        mock.patch.dict(sys.modules, {} if modules is None else modules),
        mock.patch("time.sleep") as sleep,
        redirect_stdout(output),
    ):
        exec(
            compile(script, "<private-release-probe>", "exec"),
            {"__name__": "__main__"},
        )
    fixture.waits = [call.args[0] for call in sleep.call_args_list]
    raw = output.getvalue()
    if PRIVATE in raw:
        raise AssertionError("private body escaped")
    return json.loads(raw)


def helper_ready():
    return {
        "schema_version": 1,
        "status": "ready",
        "keep_alive": -1,
        "gpu_uuid_verification": "external_required",
        "search_quality_verified": False,
        "models": [
            {
                **row,
                "status": "ready",
                "code": "ready",
                "resident_before": False,
                "prompt_ms": 500,
                "decode_ms": 500,
                "prompt_eval_count": 100,
                "eval_count": 10,
            }
            for row in warmup_ready()["models"]
        ],
        "total_ms": 12000,
    }


class WarmupScriptTests(unittest.TestCase):
    def run_script(self, value=None, *, error=None):
        fixture = ScriptFixture([])
        with (
            mock.patch(
                "search.operations.shared.runtime_probe.probe_models",
                return_value=helper_ready() if value is None else value,
                side_effect=error,
            ) as helper,
            mock.patch("time.monotonic", side_effect=[1, 1, 13, 13]),
        ):
            result = execute(probe._WARMUP_SCRIPT, fixture)
        helper.assert_called_once_with(budget_seconds=300, parallel=True)
        self.assertFalse(fixture.calls)
        probe._warmup(result, REVISION, BUNDLE, MANIFEST)
        return result

    def test_fixed_helper_runs_once_and_only_closed_residency_summary_escapes(
        self,
    ):
        value = self.run_script()
        self.assertEqual(value, warmup_ready())
        for row in value["models"]:
            self.assertNotIn("prompt_eval_count", row)
            self.assertNotIn("resident_before", row)
            self.assertEqual(row["size_bytes"], row["vram_bytes"])
        self.assertNotIn("messages", probe._WARMUP_SCRIPT)
        self.assertNotIn("/api/chat", probe._WARMUP_SCRIPT)
        self.assertNotIn("http://", probe._WARMUP_SCRIPT)

    def test_incomplete_or_partial_gpu_helper_cannot_pass_and_is_not_retried(
        self,
    ):
        values = []
        for changes in (
            {"status": "blocked"},
            {"schema_version": True},
            {"keep_alive": True},
            {"gpu_uuid_verification": "verified"},
            {"search_quality_verified": True},
            {"models": []},
            {"private": PRIVATE},
        ):
            values.append({**helper_ready(), **changes})
        for changes in (
            {"status": "blocked"},
            {"code": "full_gpu_residency_required"},
            {"processor": "CPU+GPU"},
            {"vram_bytes": 512},
            {"model": PRIVATE},
            {"digest": "f" * 64},
            {"num_ctx": True},
            {"resident_before": 1},
            {"load_ms": PRIVATE},
            {"private": PRIVATE},
        ):
            value = copy.deepcopy(helper_ready())
            value["models"][0].update(changes)
            values.append(value)
        for value in values:
            with self.subTest(value=value):
                actual = self.run_script(value)
                detail = actual.pop("acceptance_failure")
                self.assertEqual(actual, warmup_failed())
                self.assertEqual(detail["stage"], "warmup")
                self.assertEqual(detail["elapsed_ms"], 12000)
                self.assertIn(
                    detail["code"], {"warmup_contract", "warmup_identity"}
                )
        assert_failure(
            self,
            self.run_script(error=RuntimeError(PRIVATE)),
            "warmup",
            "probe_failed",
        )

    def test_warmup_records_model_http_status_with_no_raw_body(self):
        transports = {
            role: ScriptFixture([("/api/tags", 503, {"error": PRIVATE})])
            for role in ("scope", "planner")
        }
        with mock.patch.object(
            runtime_probe, "ProbeTransport", side_effect=transports.__getitem__
        ):
            value = execute(probe._WARMUP_SCRIPT, ScriptFixture([]))
        assert_failure(
            self,
            value,
            "warmup",
            "probe_response_invalid",
            http_status=503,
        )
        for transport in transports.values():
            self.assertEqual(len(transport.calls), 1)
        probe._warmup(value, REVISION, BUNDLE, MANIFEST)


class APIScriptTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.eligibility = Path(root.name)
        self.settings = SimpleNamespace(
            revision=REVISION,
            manifest_sha256=MANIFEST,
            rerank_enabled=True,
            bundle_path="/sealed",
            key_file="/secret",
            eligibility_root=self.eligibility,
        )
        self.version = {
            "revision": REVISION,
            "catalog_manifest_sha256": MANIFEST,
            "conversation_contract_version": CONVERSATION_CONTRACT_VERSION,
            "geography": False,
            "persistent_memory": False,
            "generated_answers": False,
            "dataset_overview": True,
            "filter_scope": "index_prefilter",
            "eligibility": eligibility.EMPTY.report(),
        }
        self.ready = {"ready": True, "documents": 7, "reranker_ready": True}

    def run_script(self, responses, *, bundle_id=BUNDLE):
        fixture = ScriptFixture(responses)
        with (
            mock.patch.object(
                Settings, "from_environment", return_value=self.settings
            ),
            mock.patch.object(
                CatalogBundle,
                "load",
                return_value=SimpleNamespace(
                    bundle_id=bundle_id, documents=range(7)
                ),
            ),
            mock.patch("search.secrets.read_secret", return_value=PRIVATE),
        ):
            value = execute(probe._API_SCRIPT, fixture)
        return value, fixture

    def test_api_validates_sealed_identity_and_ready_contract(self):
        value, fixture = self.run_script(
            [
                ("/v1/version", 200, self.version),
                ("/readyz", 200, self.ready),
            ]
        )
        self.assertEqual(value, api_ready())
        for request, timeout, max_bytes in fixture.calls:
            self.assertEqual(
                dict(request.headers)["Authorization"], "Bearer " + PRIVATE
            )
            self.assertLessEqual(timeout, 30)
            self.assertEqual(max_bytes, 256 * 1024)
        self.assertNotIn(PRIVATE, json.dumps(value))

    def test_api_readiness_retries_are_bounded_without_turns(self):
        value, fixture = self.run_script(
            [
                ("/v1/version", 200, self.version),
                ("/readyz", 503, {"error": PRIVATE}),
                ("/readyz", 503, {"error": PRIVATE}),
                ("/readyz", 503, {"error": PRIVATE}),
                ("/readyz", 200, self.ready),
            ]
        )
        self.assertEqual(value, api_ready())
        self.assertEqual([0.25, 0.75, 1], fixture.waits)
        self.assertEqual(len(fixture.calls), 5)

    def test_readiness_reports_exhausted_http_status_and_keeps_retries(self):
        value, fixture = self.run_script(
            [("/v1/version", 200, self.version)]
            + [("/readyz", 503, {"error": PRIVATE})] * 4
        )
        assert_failure(
            self,
            value,
            "api_readiness",
            "http_contract",
            http_status=503,
        )
        self.assertEqual(fixture.waits, [0.25, 0.75, 1])
        self.assertEqual(len(fixture.calls), 5)
        probe._api(value, REVISION, BUNDLE, MANIFEST)

    def test_api_requires_exact_current_integer_conversation_contract(self):
        missing = dict(self.version)
        del missing["conversation_contract_version"]
        versions = [missing, {**self.version, "private": PRIVATE}]
        versions.extend(
            {**self.version, "conversation_contract_version": invalid}
            for invalid in (
                None,
                True,
                False,
                0,
                2,
                3,
                4,
                5,
                6,
                7,
                8,
                9,
                10,
                11,
                12,
                CONVERSATION_CONTRACT_VERSION + 1,
                -1,
                str(CONVERSATION_CONTRACT_VERSION),
                float(CONVERSATION_CONTRACT_VERSION),
                PRIVATE,
            )
        )
        for version in versions:
            with self.subTest(version=version):
                value, fixture = self.run_script(
                    [("/v1/version", 200, version)]
                )
                self.assertIs(value["api_version_verified"], False)
                self.assertIs(value["backend_ready"], False)
                self.assertIs(value["pinned_backend_models_verified"], False)
                self.assertIs(value["reranker_ready"], False)
                self.assertEqual(value["documents"], 0)
                self.assertEqual(value["code"], "api_probe_failed")
                self.assertEqual(len(fixture.calls), 1)
                self.assertTrue(
                    fixture.calls[0][0].url.endswith("/v1/version")
                )
                probe._api(value, REVISION, BUNDLE, MANIFEST)
                self.assertNotIn(PRIVATE, json.dumps(value))

    def test_api_must_apply_the_mounted_withdrawal_list(self):
        withdrawn = eligibility.encode(
            2,
            {
                "11111111-1111-4111-8111-111111111111": {
                    "evidence": "manual",
                    "observed_at": "2026-12-05T12:00:00Z",
                }
            },
        )
        (self.eligibility / eligibility.FILE_NAME).write_bytes(withdrawn)
        current = eligibility.parse(withdrawn).report()
        value, _fixture = self.run_script(
            [
                ("/v1/version", 200, {**self.version, "eligibility": current}),
                ("/readyz", 200, self.ready),
            ]
        )
        self.assertEqual(value, api_ready())
        # An API still reporting the previous list, or no mount at all,
        # never becomes ready.
        stale, _fixture = self.run_script([("/v1/version", 200, self.version)])
        self.assertIs(stale["api_version_verified"], False)
        self.settings.eligibility_root = self.eligibility / "absent"
        missing, fixture = self.run_script(
            [("/v1/version", 200, {**self.version, "eligibility": current})]
        )
        self.assertEqual("api_probe_failed", missing["code"])
        self.assertIs(missing["api_version_verified"], False)

    def test_api_bad_readiness_cannot_become_ready(self):
        for ready in (
            {**self.ready, "documents": True},
            {**self.ready, "documents": 6},
            {**self.ready, "reranker_ready": False},
            {**self.ready, "ready": 1},
            {**self.ready, "private": PRIVATE},
        ):
            with self.subTest(ready=ready):
                value, fixture = self.run_script(
                    [
                        ("/v1/version", 200, self.version),
                        *[("/readyz", 200, ready)] * 4,
                    ]
                )
                self.assertFalse(value["backend_ready"])
                self.assertEqual(value["documents"], 0)
                self.assertEqual(len(fixture.calls), 5)
                probe._api(value, REVISION, BUNDLE, MANIFEST)

    def test_api_response_bounds_and_duplicate_json_fail_closed(self):
        for raw in (
            b"x" * (256 * 1024 + 1),
            b'{"revision":"a","revision":"b"}',
            b'{"private":"never-emit-private-http-body"}',
        ):
            with self.subTest(raw_size=len(raw)):
                value, fixture = self.run_script([("/v1/version", 200, raw)])
                self.assertFalse(value["api_version_verified"])
                self.assertFalse(value["backend_ready"])
                self.assertEqual(len(fixture.calls), 1)

    def test_api_version_boolean_integer_and_bundle_mismatch_fail(self):
        for changes in (
            {"geography": 0},
            {"generated_answers": 0},
            {"generated_answers": True},
            {"dataset_overview": 1},
            {"dataset_overview": False},
            {"revision": "f" * 40},
        ):
            with self.subTest(changes=changes):
                value, fixture = self.run_script(
                    [("/v1/version", 200, {**self.version, **changes})]
                )
                self.assertFalse(value["api_version_verified"])
                self.assertEqual(len(fixture.calls), 1)
        value, fixture = self.run_script([], bundle_id="f" * 64)
        self.assertFalse(value["api_version_verified"])
        self.assertFalse(fixture.calls)

    def test_api_requires_explicit_disabled_generated_answers(self):
        version = {
            key: value
            for key, value in self.version.items()
            if key != "generated_answers"
        }
        value, fixture = self.run_script([("/v1/version", 200, version)])
        self.assertFalse(value["api_version_verified"])
        self.assertFalse(value["backend_ready"])
        self.assertEqual(len(fixture.calls), 1)


class WebControlFlowTests(unittest.TestCase):
    def setUp(self):
        self.context = SimpleNamespace(timezone="Asia/Taipei")
        self.results = [self.result([]), self.result(["CSV"])]
        contracts, schemas, upstream = (
            ModuleType(name)
            for name in (
                "search.api.conversation.contract",
                "search.api.retrieval.schemas",
                "search.web.upstream",
            )
        )
        contracts.BrowserTurnResponse = SimpleNamespace(
            model_validate=mock.Mock(side_effect=self.results)
        )
        contracts.MAX_OVERVIEW_DATASETS = 5
        contracts.OverviewSentence = SimpleNamespace(
            model_validate=lambda value: SimpleNamespace(**value)
        )
        schemas.ContextUsed = SimpleNamespace(
            model_validate=lambda _value: self.context
        )
        upstream.WebSettings = SimpleNamespace(
            from_environment=lambda: SimpleNamespace(
                revision=REVISION, origin="http://127.0.0.1:18083"
            )
        )
        self.modules = {
            module.__name__: module
            for module in (contracts, schemas, upstream)
        }
        self.token, self.replacement = "a" * 43, "b" * 43

    def result(self, formats):
        values = list(formats)

        def group():
            return (
                SimpleNamespace(mode="any", include=list(values), exclude=[])
                if values
                else None
            )

        card = SimpleNamespace(
            rank=1,
            dataset_id="12345678-1234-1234-1234-123456789abc",
            url="https://data.depositar.io/dataset/public-rainfall",
            condition_status="match",
        )
        state = SimpleNamespace(
            topic="降雨", formats=group(), time=None, unapplied_time=None
        )
        search = SimpleNamespace(
            status="ok",
            revision=REVISION,
            catalog_manifest_sha256=MANIFEST,
            mode="ai",
            decision="search",
            filter_scope="index_prefilter" if values else "none",
            ranking="nvidia-rerank",
            rerank_status="applied",
            context_used=self.context,
            cards=[card],
            candidate_count=2,
            applied_conditions=SimpleNamespace(formats=group())
            if values
            else None,
            parsed_conditions=SimpleNamespace(formats=group()),
            relevant_count=1,
            warnings=[],
            timing_ms={},
        )
        return SimpleNamespace(
            status="ok",
            reason="none",
            revision=REVISION,
            state=state,
            search=search,
            timing_ms={},
        )

    def responses(self, *, include_assets=False):
        session = {
            "version": 0,
            "expires_in": 1800,
            "max_turns": 20,
            "revision": REVISION,
            "trace": TRACE_OFF,
        }
        checks = [("/healthz", 200, {"status": "ok"})]
        if include_assets:
            checks.append(
                ("/", 200, b'<title>depositar AI</title><div id="root"></div>')
            )
        return checks + [
            ("/api/session", 200, {**session, "token": self.token}),
            (
                "/api/turn",
                200,
                {
                    "version": 1,
                    "result": {},
                    "context_used": {},
                    "trace": TRACE_OFF,
                },
            ),
            ("/api/overview", 200, overview_body([1])),
            (
                "/api/turn",
                200,
                {
                    "version": 2,
                    "result": {},
                    "context_used": {},
                    "trace": TRACE_OFF,
                },
            ),
            ("/api/session", 200, CLEARED),
            ("/api/turn", 410, {"error": {"code": "session_expired"}}),
            ("/api/session", 200, {**session, "token": self.replacement}),
            ("/api/session", 200, CLEARED),
            ("/api/session", 200, CLEARED_GONE),
        ]

    def run_script(self, responses=None):
        fixture = ScriptFixture(
            self.responses() if responses is None else responses
        )
        value = execute(probe._WEB_SCRIPT, fixture, modules=self.modules)
        return value, fixture

    def test_direct_bff_keeps_8000_target_and_settings_gate_before_http(self):
        report, fixture = self.run_script()
        self.assertEqual(report["code"], "ready")
        self.assertEqual(len(fixture.calls), 10)
        self.assertTrue(
            all(
                request.url.startswith("http://127.0.0.1:8000/")
                for request, _, _ in fixture.calls
            )
        )
        self.assertFalse(
            any(
                request.url.endswith("8000/")
                for request, _, _ in fixture.calls
            )
        )
        settings = self.modules["search.web.upstream"].WebSettings
        settings.from_environment = lambda: SimpleNamespace(
            revision="f" * 40, origin="http://127.0.0.1:18083"
        )
        blocked = ScriptFixture([])
        report = execute(probe._WEB_SCRIPT, blocked, modules=self.modules)
        self.assertEqual(report["code"], "web_probe_failed")
        self.assertEqual(blocked.calls, [])

    def test_two_http_turns_without_legacy_fields_chain_versions_and_reset(
        self,
    ):
        for result in self.results:
            self.assertTrue(
                {"answer", "planning_status", "clarification"}.isdisjoint(
                    vars(result.search)
                )
            )
        value, fixture = self.run_script()
        self.assertEqual(value["code"], "ready")
        self.assertTrue(value["two_turn_search_verified"])
        self.assertTrue(value["session_reset_verified"])
        self.assertFalse(value["search_quality_verified"])
        self.assertNotIn(self.token, json.dumps(value))
        probe._web(value, REVISION, BUNDLE, MANIFEST)
        turns = [
            json.loads(request.body)
            for request, _, _ in fixture.calls
            if request.method == "POST" and request.url.endswith("/api/turn")
        ]
        self.assertEqual([turn["version"] for turn in turns], [0, 1, 2])
        self.assertEqual(turns[1]["query"], "CSV")
        self.assertEqual(len(fixture.calls), 10)
        for request, timeout, max_bytes in fixture.calls:
            self.assertEqual(
                dict(request.headers)["Origin"], "http://127.0.0.1:18083"
            )
            self.assertNotEqual(request.url, "http://127.0.0.1:8000/")
            self.assertLessEqual(timeout, 130)
            self.assertEqual(max_bytes, 256 * 1024)

    def turn_reply(self, version):
        return (
            "/api/turn",
            200,
            {
                "version": version,
                "result": {},
                "context_used": {},
                "trace": TRACE_OFF,
            },
        )

    def test_degraded_turns_are_sent_again_with_the_next_version(self):
        # A full line answers with a plain search that kept the session's
        # conditions, so the probe repeats the same turn.
        degraded = SimpleNamespace(status="degraded")
        self.modules[
            "search.api.conversation.contract"
        ].BrowserTurnResponse.model_validate.side_effect = [
            degraded,
            self.results[0],
            degraded,
            self.results[1],
        ]
        responses = self.responses()
        responses[2:5] = [
            self.turn_reply(1),
            self.turn_reply(2),
            ("/api/overview", 200, overview_body([1], version=2)),
            self.turn_reply(3),
            self.turn_reply(4),
        ]
        value, fixture = self.run_script(responses)
        self.assertEqual(value["code"], "ready")
        self.assertTrue(value["two_turn_search_verified"])
        self.assertEqual([row["version"] for row in value["turns"]], [2, 4])
        probe._web(value, REVISION, BUNDLE, MANIFEST)
        sent = [
            (request.url.rsplit("/", 1)[1], json.loads(request.body))
            for request, _, _ in fixture.calls
            if request.url.endswith(("/api/turn", "/api/overview"))
        ]
        first = "尋找公開的降雨資料集"
        self.assertEqual(
            [
                (path, body.get("query"), body["version"])
                for path, body in sent
            ],
            [
                ("turn", first, 0),
                ("turn", first, 1),
                ("overview", None, 2),
                ("turn", "CSV", 2),
                ("turn", "CSV", 3),
                ("turn", first, 4),
            ],
        )

    def test_degraded_retries_stay_within_the_turn_budget(self):
        self.modules[
            "search.api.conversation.contract"
        ].BrowserTurnResponse.model_validate.side_effect = [
            SimpleNamespace(status="degraded")
        ] * 6
        responses = self.responses()[:2]
        responses += [self.turn_reply(version) for version in range(1, 7)]
        responses.append(("/api/session", 200, CLEARED))
        value, fixture = self.run_script(responses)
        self.assertEqual(value["code"], "web_probe_failed")
        self.assertEqual(value["turns"], [])
        self.assertEqual(fixture.calls[-1][0].method, "DELETE")
        probe._web(value, REVISION, BUNDLE, MANIFEST)

    def busy_ranking(self, formats, warnings=("rerank_busy",)):
        """A turn whose ranking fell back, by default as busy."""
        result = self.result(formats)
        result.search.ranking = "opensearch-haystack-rrf"
        result.search.rerank_status = "fallback"
        result.search.relevant_count = None
        result.search.warnings = list(warnings)
        return result

    def test_turns_ranked_without_a_free_reranker_are_sent_again(self):
        # The other release held the shared reranker past the API's own
        # retries; this release did nothing wrong, so the turn is repeated
        # and the accepted turn is still ranked.
        self.modules[
            "search.api.conversation.contract"
        ].BrowserTurnResponse.model_validate.side_effect = [
            self.busy_ranking([]),
            self.results[0],
            self.busy_ranking(
                ["CSV"], ("unknown_condition_results_retained", "rerank_busy")
            ),
            self.results[1],
        ]
        responses = self.responses()
        responses[2:5] = [
            self.turn_reply(1),
            self.turn_reply(2),
            ("/api/overview", 200, overview_body([1], version=2)),
            self.turn_reply(3),
            self.turn_reply(4),
        ]
        value, fixture = self.run_script(responses)
        self.assertEqual(value["code"], "ready")
        self.assertEqual([row["version"] for row in value["turns"]], [2, 4])
        probe._web(value, REVISION, BUNDLE, MANIFEST)
        sent = [
            json.loads(request.body)
            for request, _, _ in fixture.calls
            if request.url.endswith("/api/turn")
        ]
        self.assertEqual(
            [(body["query"], body["version"]) for body in sent[:4]],
            [
                ("尋找公開的降雨資料集", 0),
                ("尋找公開的降雨資料集", 1),
                ("CSV", 2),
                ("CSV", 3),
            ],
        )

    def test_other_ranking_fallbacks_fail_without_being_sent_again(self):
        for warnings in (
            ("rerank_unavailable",),
            ("rerank_timeout",),
            ("rerank_busy", "rerank_unavailable"),
            ("rerank_busy", "rerank_timeout"),
            (),
        ):
            with self.subTest(warnings=warnings):
                self.assert_first_search_blocked(
                    self.busy_ranking([], warnings)
                )

    def test_busy_ranking_retries_share_the_turn_budget(self):
        self.modules[
            "search.api.conversation.contract"
        ].BrowserTurnResponse.model_validate.side_effect = [
            self.busy_ranking([]),
            SimpleNamespace(status="degraded"),
        ] * 3
        responses = self.responses()[:2]
        responses += [self.turn_reply(version) for version in range(1, 7)]
        responses.append(("/api/session", 200, CLEARED))
        value, fixture = self.run_script(responses)
        self.assertEqual(value["code"], "web_probe_failed")
        self.assertEqual(value["turns"], [])
        self.assertEqual(
            sum(c[0].url.endswith("/api/turn") for c in fixture.calls), 6
        )
        self.assertEqual(fixture.calls[-1][0].method, "DELETE")
        probe._web(value, REVISION, BUNDLE, MANIFEST)

    def test_each_website_stage_reports_the_failure_and_known_status(self):
        for index, stage in (
            (2, "first_turn"),
            (3, "overview"),
            (4, "second_turn"),
            (5, "reset"),
            (9, "cleanup"),
        ):
            with self.subTest(stage=stage):
                self.modules[
                    "search.api.conversation.contract"
                ].BrowserTurnResponse.model_validate.side_effect = self.results
                responses = self.responses()[: index + 1]
                path = responses[-1][0]
                responses[-1] = (path, 503, {"error": PRIVATE})
                if stage != "cleanup":
                    responses.append(("/api/session", 200, CLEARED))
                value, fixture = self.run_script(responses)
                assert_failure(
                    self,
                    value,
                    stage,
                    "http_contract",
                    http_status=503,
                )
                self.assertNotIn("acceptance_cleanup_failure", value)
                self.assertEqual(fixture.calls[-1][0].method, "DELETE")
                probe._web(value, REVISION, BUNDLE, MANIFEST)

    def test_cleanup_failure_keeps_the_first_failure_and_its_timeout(self):
        responses = self.responses()[:4]
        responses[-1] = ("/api/overview", None, TimeoutError(PRIVATE))
        responses.append(("/api/session", 502, {"error": PRIVATE}))
        value, _fixture = self.run_script(responses)
        assert_failure(
            self,
            value,
            "overview",
            "http_timeout",
            timeout_kind="http",
        )
        assert_failure(
            self,
            value,
            "cleanup",
            "http_contract",
            key="acceptance_cleanup_failure",
            http_status=502,
        )
        probe._web(value, REVISION, BUNDLE, MANIFEST)

    def test_two_cleanup_errors_preserve_the_first_cleanup_failure(self):
        responses = self.responses()
        responses[-2:] = [
            ("/api/session", 502, {"error": PRIVATE}),
            ("/api/session", 503, {"error": PRIVATE}),
        ]
        value, fixture = self.run_script(responses)
        assert_failure(
            self,
            value,
            "cleanup",
            "http_contract",
            http_status=502,
        )
        self.assertNotIn("acceptance_cleanup_failure", value)
        self.assertEqual(len(fixture.calls), len(responses))
        probe._web(value, REVISION, BUNDLE, MANIFEST)

    def test_ranking_fallback_uses_a_closed_category(self):
        self.modules[
            "search.api.conversation.contract"
        ].BrowserTurnResponse.model_validate.side_effect = [
            self.busy_ranking([], ("rerank_timeout", PRIVATE))
        ]
        value, _fixture = self.run_script(
            self.responses()[:3] + [("/api/session", 200, CLEARED)]
        )
        assert_failure(
            self,
            value,
            "first_turn",
            "search_contract",
            http_status=200,
            rerank_fallback="rerank_timeout",
        )

    def test_failed_second_turn_cleans_session_and_keeps_partial_evidence(
        self,
    ):
        responses = self.responses()[:5]
        responses[4] = ("/api/turn", 503, {"error": PRIVATE})
        responses.append(("/api/session", 200, CLEARED))
        value, fixture = self.run_script(responses)
        self.assertTrue(value["website_ready"])
        self.assertFalse(value["two_turn_search_verified"])
        self.assertFalse(value["session_reset_verified"])
        self.assertEqual(len(value["turns"]), 1)
        self.assertEqual(value["overview"]["status"], "ok")
        self.assertEqual(fixture.calls[-1][0].method, "DELETE")
        probe._web(value, REVISION, BUNDLE, MANIFEST)

    def test_changed_subject_or_missing_csv_filter_cannot_pass_refinement(
        self,
    ):
        self.results[1].state.topic = "unrelated topic"
        responses = self.responses()[:5] + [("/api/session", 200, CLEARED)]
        value, _fixture = self.run_script(responses)
        self.assertEqual(value["code"], "web_probe_failed")
        self.assertFalse(value["two_turn_search_verified"])
        self.assertEqual(len(value["turns"]), 2)

    def test_old_token_must_fail_before_claiming_reset(self):
        responses = self.responses()[:7]
        responses[6] = ("/api/turn", 200, {"private": PRIVATE})
        responses.append(("/api/session", 200, CLEARED))
        value, _fixture = self.run_script(responses)
        self.assertTrue(value["two_turn_search_verified"])
        self.assertFalse(value["session_reset_verified"])
        self.assertEqual(value["code"], "web_probe_failed")

    def test_session_quota_below_two_turns_blocks_first_search(self):
        responses = self.responses()[:2]
        path, status, body = responses[1]
        responses[1] = (path, status, {**body, "max_turns": 1})
        value, fixture = self.run_script(responses)
        self.assertEqual(value["code"], "web_probe_failed")
        self.assertFalse(value["two_turn_search_verified"])
        self.assertEqual(value["turns"], [])
        self.assertEqual(len(fixture.calls), 2)

    def test_trace_status_must_be_reported_and_stay_disabled(self):
        for bad in ({**TRACE_OFF, "enabled": True}, None):
            with self.subTest(stage="session", bad=bad):
                responses = self.responses()[:2]
                path, status, body = responses[1]
                responses[1] = (path, status, {**body, "trace": bad})
                value, fixture = self.run_script(responses)
                self.assertEqual(value["code"], "web_probe_failed")
                self.assertEqual(value["turns"], [])
                self.assertEqual(len(fixture.calls), 2)
        for bad in ({**TRACE_OFF, "capture_status": "captured"}, None):
            with self.subTest(stage="turn", bad=bad):
                responses = self.responses()[:3] + [
                    ("/api/session", 200, CLEARED)
                ]
                path, status, body = responses[2]
                responses[2] = (path, status, {**body, "trace": bad})
                value, fixture = self.run_script(responses)
                self.assertEqual(value["code"], "web_probe_failed")
                self.assertEqual(value["turns"], [])
                self.assertEqual(fixture.calls[-1][0].method, "DELETE")

    def assert_first_search_blocked(self, result):
        validator = self.modules[
            "search.api.conversation.contract"
        ].BrowserTurnResponse.model_validate
        validator.side_effect = [result, self.result(["CSV"])]
        responses = self.responses()[:3] + [("/api/session", 200, CLEARED)]
        value, fixture = self.run_script(responses)
        self.assertEqual(value["code"], "web_probe_failed")
        self.assertFalse(value["two_turn_search_verified"])
        self.assertFalse(value["session_reset_verified"])
        self.assertEqual(value["turns"], [])
        self.assertEqual(fixture.calls[-1][0].method, "DELETE")
        self.assertEqual(len(fixture.calls), 4)

    def test_core_search_checks_remain_required_without_legacy_fields(self):
        for field, invalid in (
            ("cards", []),
            ("revision", "f" * 40),
            ("catalog_manifest_sha256", "f" * 64),
            ("status", "unavailable"),
            ("mode", "basic"),
            ("decision", "clarify"),
            ("filter_scope", "index_prefilter"),
            ("ranking", "opensearch-haystack-rrf"),
            ("rerank_status", "fallback"),
            ("context_used", SimpleNamespace(timezone="UTC")),
            ("candidate_count", 0),
            ("candidate_count", 21),
            ("parsed_conditions", None),
            ("timing_ms", {"retrieval": -1}),
        ):
            with self.subTest(field=field, invalid=invalid):
                result = self.result([])
                setattr(result.search, field, invalid)
                self.assert_first_search_blocked(result)

    def test_result_cards_still_require_public_source_identity_and_order(self):
        for field, invalid in (
            ("rank", 2),
            ("dataset_id", "not-a-public-dataset-id"),
            ("url", "http://data.depositar.io/dataset/public-rainfall"),
            ("url", "https://elsewhere.example.test/dataset/public-rainfall"),
            ("url", "https://data.depositar.io/private/public-rainfall"),
            (
                "url",
                "https://data.depositar.io/dataset/public-rainfall?private=1",
            ),
        ):
            with self.subTest(field=field, invalid=invalid):
                result = self.result([])
                setattr(result.search.cards[0], field, invalid)
                self.assert_first_search_blocked(result)
        result = self.result([])
        duplicate = copy.copy(result.search.cards[0])
        duplicate.rank = 2
        result.search.cards.append(duplicate)
        self.assert_first_search_blocked(result)

    def test_conversation_clarification_cannot_claim_completed_search(self):
        result = self.result([])
        result.status = "clarification_required"
        result.reason = "ambiguous_time"
        result.search = None
        self.assert_first_search_blocked(result)

    def test_refinement_requires_csv_state_filter_and_matching_cards(self):
        for invalid in ("state", "applied_filter", "card_match"):
            with self.subTest(invalid=invalid):
                results = [self.result([]), self.result(["CSV"])]
                if invalid == "state":
                    results[1].state.formats.exclude = ["ZIP"]
                elif invalid == "applied_filter":
                    results[1].search.applied_conditions.formats = None
                else:
                    results[1].search.cards[0].condition_status = "unknown"
                self.modules[
                    "search.api.conversation.contract"
                ].BrowserTurnResponse.model_validate.side_effect = results
                responses = self.responses()[:5] + [
                    ("/api/session", 200, CLEARED)
                ]
                value, fixture = self.run_script(responses)
                self.assertEqual(value["code"], "web_probe_failed")
                self.assertFalse(value["two_turn_search_verified"])
                self.assertFalse(value["session_reset_verified"])
                self.assertEqual(len(value["turns"]), 2)
                self.assertEqual(fixture.calls[-1][0].method, "DELETE")

    def first_turn(self, relevant_count):
        first = self.result([])
        first.search.relevant_count = relevant_count
        self.modules[
            "search.api.conversation.contract"
        ].BrowserTurnResponse.model_validate.side_effect = [
            first,
            self.result(["CSV"]),
        ]

    def assert_overview_request(self, fixture):
        # The overview sits between the two turns and names the first one.
        request, timeout, _ = fixture.calls[3]
        self.assertEqual(request.method, "POST")
        self.assertEqual(
            request.url,
            "http://127.0.0.1:8000/_depositar_operator/api/overview",
        )
        self.assertEqual(json.loads(request.body), {"version": 1})
        self.assertEqual(
            dict(request.headers)["Authorization"], "Bearer " + self.token
        )
        self.assertLessEqual(timeout, 45)
        self.assertTrue(fixture.calls[2][0].url.endswith("/api/turn"))

    def assert_overview_blocked(self, step, *, relevant_count=1):
        self.first_turn(relevant_count)
        responses = self.responses()[:3] + [
            step,
            ("/api/session", 200, CLEARED),
        ]
        value, fixture = self.run_script(responses)
        self.assertEqual(value["code"], "web_probe_failed")
        self.assertFalse(value["two_turn_search_verified"])
        self.assertFalse(value["session_reset_verified"])
        self.assertIsNone(value["overview"])
        self.assertEqual(len(value["turns"]), 1)
        self.assert_overview_request(fixture)
        # The refinement turn is never sent after a rejected overview.
        self.assertEqual(len(fixture.calls), 5)
        self.assertEqual(fixture.calls[-1][0].method, "DELETE")
        probe._web(value, REVISION, BUNDLE, MANIFEST)

    def test_relevant_first_turn_verifies_cited_overview_before_refinement(
        self,
    ):
        for relevant, body, status, sentences in (
            (1, overview_body([1]), "ok", 1),
            (2, overview_body([1], [1, 2], [2]), "ok", 3),
            # Citations are bounded by the five datasets an overview reads.
            (9, overview_body([5]), "ok", 1),
            (1, overview_body(), "none", 0),
        ):
            with self.subTest(relevant=relevant, status=status):
                self.first_turn(relevant)
                responses = self.responses()
                responses[3] = ("/api/overview", 200, body)
                value, fixture = self.run_script(responses)
                self.assertEqual(value["code"], "ready")
                self.assertTrue(value["two_turn_search_verified"])
                self.assertEqual(
                    {
                        key: value["overview"][key]
                        for key in ("status", "sentences")
                    },
                    {"status": status, "sentences": sentences},
                )
                self.assertGreaterEqual(value["overview"]["elapsed_ms"], 0)
                self.assert_overview_request(fixture)
                self.assertEqual(
                    json.loads(fixture.calls[4][0].body)["version"], 1
                )
                probe._web(value, REVISION, BUNDLE, MANIFEST)

    def test_irrelevant_first_turn_requires_exact_overview_refusal(self):
        for relevant in (0, None):
            with self.subTest(relevant=relevant):
                self.first_turn(relevant)
                responses = self.responses()
                responses[3] = ("/api/overview", 409, REFUSAL)
                value, fixture = self.run_script(responses)
                self.assertEqual(value["code"], "ready")
                self.assertEqual(
                    {
                        key: value["overview"][key]
                        for key in ("status", "sentences")
                    },
                    {"status": "not_relevant", "sentences": 0},
                )
                self.assert_overview_request(fixture)
                probe._web(value, REVISION, BUNDLE, MANIFEST)
        for step in (
            ("/api/overview", 200, overview_body([1])),
            ("/api/overview", 200, REFUSAL),
            ("/api/overview", 409, {"error": {"code": "other"}}),
            ("/api/overview", 409, REFUSAL | {"private": PRIVATE}),
            ("/api/overview", 410, {"error": {"code": "session_expired"}}),
        ):
            for relevant in (0, None):
                with self.subTest(step=step, relevant=relevant):
                    self.assert_overview_blocked(step, relevant_count=relevant)

    def test_invalid_overview_blocks_refinement_turn(self):
        def changed(**changes):
            body = overview_body([1])
            body["overview"].update(changes)
            return body

        for relevant, status, body in (
            (1, 200, overview_body([1], version=2)),
            (1, 200, overview_body([1], version=0)),
            (1, 200, overview_body([1], version=True)),
            (1, 200, changed(status="unavailable")),
            (1, 200, changed(sentences=[])),
            (1, 200, changed(status="none")),
            (1, 200, overview_body([1], [1], [1], [1])),
            (1, 200, changed(sentences={})),
            (1, 200, changed(revision=REVISION)),
            (1, 200, overview_body([1]) | {"private": PRIVATE}),
            (1, 200, {"version": 1, "overview": None}),
            (1, 200, overview_body([2])),
            (2, 200, overview_body([1, 3])),
            (9, 200, overview_body([6])),
            (1, 409, REFUSAL),
            (1, 503, {"error": PRIVATE}),
        ):
            with self.subTest(relevant=relevant, status=status, body=body):
                self.assert_overview_blocked(
                    ("/api/overview", status, body), relevant_count=relevant
                )


if __name__ == "__main__":
    unittest.main()
