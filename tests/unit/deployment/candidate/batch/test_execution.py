"""Batch lifecycle, audit publication and offline quality interoperability."""

import copy
import hashlib
import json
import tempfile
import time
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from search.operations.deployment.candidate import controller
from search.operations.deployment.candidate.batch import execution
from search.quality import batches, contract, evaluator
from tests.unit.deployment.test_composition import product
from tests.unit.quality.fixtures import turn

REVISION = "a" * 40
MANIFEST = "b" * 64


class ControlFixture:
    def __init__(self, root):
        self.path = root / "control.json"
        self.root = root / "control"
        self.root.mkdir(mode=0o700)
        self.roles = {
            "schema_version": 1,
            "epoch": 1,
            "provider_sha256": "6" * 64,
            "active_backend_sha256": "7" * 64,
            "rollback_backend_sha256": None,
            "tls_plan_ref": {"path": "/private/tls.json", "sha256": "8" * 64},
            "pending_operation_sha256": None,
        }
        self.provider = {
            "source": {"root": str(root / "provider-source")},
            "configuration": {"path": str(root / "provider.json")},
        }

    @property
    def provider_sha256(self):
        return self.roles["provider_sha256"]

    @property
    def roles_sha256(self):
        return controller.digest(self.roles)


class BatchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="shared-batch-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.root.chmod(0o700)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.destination = self.root / "capture"
        self.config = self.root / "config.json"
        self.specfile = self.root / "cases.json"
        self.fixture = [
            turn({"start": "2020", "end": "2025"}),
            turn(
                {"start": "2024", "end": "2024"}, version=2, retain_topic=True
            ),
            turn(
                {"start": "2024", "end": "2024"},
                version=3,
                retain_topic=True,
                formats={"mode": "any", "include": ["CSV"], "exclude": []},
            ),
        ]
        self.specification = {
            "schema_version": 1,
            "cases": [
                {
                    "id": "PRIVATE_CASE",
                    "turns": [
                        {key: item[key] for key in ("query", "expected")}
                        for item in self.fixture
                    ],
                }
            ],
        }
        self.specification["cases"][0]["turns"][0]["query"] = "PRIVATE_QUERY"
        self.write_spec()
        self.profile = {
            "state_root": self.state,
            "control_config": self.root / "control.json",
            "catalog_config": self.root / "catalog.json",
            "catalog_source": self.root / "catalog-source",
        }
        self.control = ControlFixture(self.root)
        self.product = replace(
            product(),
            **{
                name: self.root / name
                for name in (
                    "state_root",
                    "api_model_root",
                    "embedding_model_root",
                    "reranker_model_root",
                )
            },
        )
        self.selected_product = replace(
            self.product, state_root=self.root / "selected-state"
        )
        self.record = {
            "phase": "running",
            "revision": REVISION,
            "policy": {"policy": {}, "request_policy_sha256": "c" * 64},
            "compute_sha256": "d" * 64,
            "runtime": {"start_identity_sha256": "e" * 64},
        }
        metadata = self.fixture[0]["source_metadata"]
        self.session = SimpleNamespace(
            control=self.control,
            provider=SimpleNamespace(
                source_revision="f" * 40,
                model_manifest_sha256="2" * 64,
                inference_images={"reranker": {"Id": "sha256:" + "3" * 64}},
                provider_sha256=self.control.provider_sha256,
                backends=[SimpleNamespace(source_revision="5" * 40)],
            ),
            docker=SimpleNamespace(deadline=time.monotonic() + 1800),
            candidate_endpoint="172.20.0.4",
            candidate=SimpleNamespace(
                image_binding=SimpleNamespace(
                    web_app_sha256="c" * 64, web_has_interaction=True
                )
            ),
            attach_record=lambda _record: None,
        )
        self.session.query_context = {
            "source_revision": "f" * 40,
            "plan": {"manifest_sha256": MANIFEST},
            "bundle": SimpleNamespace(
                bundle_id="1" * 64,
                manifest_sha256=MANIFEST,
                condition_metadata=metadata,
            ),
        }
        self.session.query_authority = {
            "catalog_identity": {"manifest_sha256": MANIFEST}
        }
        self.events = []
        self.control_events = []
        self.control_depth = 0
        self.control_exit_failure = False
        self.session.verify = self.verify
        self.session.observe = lambda: self.events.append("observe")
        self.session.check_models = self.check_models
        self.session.remaining = self.remaining
        self.probe_calls = 0

    def write_spec(self):
        self.specfile.write_text(
            json.dumps(self.specification), encoding="utf-8"
        )
        self.specfile.chmod(0o600)

    def verify(self, *_args):
        self.events.append("audit")
        return {"models": [{"role": "scope", "digest": "4" * 64}]}

    def check_models(self, *_args, **_kwargs):
        self.events.append("model_checkpoint")

    def remaining(self, maximum, *, deadline=None):
        controller.require(
            deadline is None or time.monotonic() < deadline,
            "batch_deadline_exceeded",
        )
        return maximum

    @contextmanager
    def controlled(self, profile):
        self.control_depth += 1
        self.control_events.append("enter")
        try:
            yield profile | {"_control": self.control}
            if self.control_exit_failure:
                raise controller.ProviderError(
                    "shared_backend_provider_authority_changed"
                )
        finally:
            self.control_depth -= 1
            self.control_events.append("exit")

    def load_product(self, path, *, repo_root):
        self.assertEqual(path, self.profile["catalog_config"])
        self.assertEqual(repo_root, self.profile["catalog_source"])
        return self.selected_product

    def load_provider_product(self, reference, source_root):
        self.assertEqual(reference, self.control.provider["configuration"])
        self.assertEqual(source_root, self.root / "provider-source")
        self.assertEqual(self.control_depth, 1)
        return self.product

    @contextmanager
    def live(self, *_args):
        yield self.session
        self.events.append("live_exit")

    def probe(
        self,
        _endpoint,
        queries,
        revision,
        manifest,
        *,
        bff_app_sha256,
        has_interaction,
        checkpoint,
        deadline,
    ):
        self.probe_calls += 1
        self.assertEqual(bff_app_sha256, "c" * 64)
        self.assertIs(has_interaction, True)
        self.assertEqual(revision, REVISION)
        self.assertEqual(
            manifest, self.session.query_context["plan"]["manifest_sha256"]
        )
        self.assertLess(deadline, self.session.docker.deadline)
        rows = []
        for index, _query in enumerate(queries):
            checkpoint()
            response = copy.deepcopy(self.fixture[index]["response"])
            response["context_used"] = {"actual_reference_clock": "preserved"}
            response["result"]["search"]["cards"][0]["title"] = "PRIVATE_TITLE"
            rows.append(
                {
                    "status": "ok",
                    "response": response,
                    "wall_seconds": 0.4,
                    "request_seconds": 0.2,
                }
            )
        return {
            "status": "complete",
            "turns": rows,
            "error": None,
            "session_reset": True,
        }

    def run_batch(self, *, expected=REVISION, expected_identity_sha256=None):
        with (
            patch.object(
                controller,
                "require_clean_revision",
                return_value="9" * 40,
            ),
            patch.object(controller, "load_config", return_value=self.profile),
            patch.object(
                controller, "controlled", side_effect=self.controlled
            ),
            patch.object(controller, "current", return_value=self.record),
            patch.object(controller, "live", side_effect=self.live),
            patch.object(
                execution.product_config,
                "load_config",
                side_effect=self.load_product,
            ),
            patch.object(
                execution.provider_runtime,
                "configuration",
                side_effect=self.load_provider_product,
            ),
            patch.object(
                execution.probe, "conversation", side_effect=self.probe
            ),
        ):
            return execution.run_batch(
                self.config,
                cases=self.specfile,
                destination=self.destination,
                expected_revision=expected,
                expected_identity_sha256=expected_identity_sha256,
            )

    def read(self, name):
        return json.loads((self.destination / name).read_text())

    def test_multiturn_capture_can_be_scored_without_reimplementing_quality(
        self,
    ):
        result = self.run_batch()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["completed_turns"], 3)
        self.assertEqual(
            result["plan_sha256"], contract.plan_digest(self.specification)
        )
        self.assertEqual(self.events.count("audit"), 2)
        self.assertEqual(self.events.count("model_checkpoint"), 3)
        self.assertEqual(self.events[-1], "live_exit")
        captured = self.read("capture.json")
        self.assertEqual(
            self.read("run.json")["artifacts"]["capture"]["sha256"],
            hashlib.sha256(
                (self.destination / "capture.json").read_bytes()
            ).hexdigest(),
        )
        self.assertEqual(evaluator.evaluate(captured)["status"], "passed")
        replies = captured["cases"][0]["turns"]
        self.assertEqual(
            [row["response"]["version"] for row in replies], [1, 2, 3]
        )
        self.assertEqual(
            replies[1]["response"]["context_used"],
            {"actual_reference_clock": "preserved"},
        )
        serialized = json.dumps(result) + json.dumps(self.read("run.json"))
        for private in ("PRIVATE_QUERY", "PRIVATE_CASE", "PRIVATE_TITLE"):
            self.assertNotIn(private, serialized)
        self.assertIn("PRIVATE_QUERY", json.dumps(captured))

    def expected_identity(self):
        return execution.runtime_identity(
            self.session,
            self.record,
            {"models": [{"role": "scope", "digest": "4" * 64}]},
            "9" * 40,
        )

    def test_matching_full_identity_keeps_audits_and_existing_capture_contract(
        self,
    ):
        expected = self.expected_identity()
        canonical = (
            json.dumps(
                expected,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8")
        result = self.run_batch(
            expected_identity_sha256=hashlib.sha256(canonical).hexdigest()
        )
        self.assertEqual(result["status"], "complete")
        self.assertEqual(self.probe_calls, 1)
        self.assertEqual(self.events.count("audit"), 2)
        self.assertEqual(self.events.count("model_checkpoint"), 3)
        receipt = self.read("run.json")
        self.assertEqual(receipt["identity"], expected)
        self.assertNotIn("expected_identity_sha256", receipt)
        report = batches.aggregate(
            self.specification,
            [
                {
                    "plan": self.specification,
                    "files": {
                        name: (self.destination / name).read_bytes()
                        for name in (
                            "run.json",
                            "capture.json",
                            "outcomes.json",
                        )
                    },
                }
            ],
        )
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["summary"]["evidence_complete_turn_count"], 3)

    def test_control_wraps_journal_and_capture_is_published_last(self):
        original_journal = controller.journal
        original_publish = execution.capture._Capture.publish

        @contextmanager
        def journal(root):
            self.assertEqual(self.control_depth, 1)
            self.control_events.append("journal_enter")
            with original_journal(root) as store:
                yield store
            self.control_events.append("journal_exit")

        def publish(sink):
            self.assertEqual(self.control_depth, 0)
            self.assertEqual(self.control_events[-1], "exit")
            self.control_events.append("publish")
            return original_publish(sink)

        with (
            patch.object(controller, "journal", side_effect=journal),
            patch.object(execution.capture._Capture, "publish", publish),
        ):
            self.assertEqual(self.run_batch()["status"], "complete")
        self.assertEqual(
            self.control_events,
            ["enter", "journal_enter", "journal_exit", "exit", "publish"],
        )

    def test_late_control_failure_cannot_publish_a_complete_capture(self):
        self.control_exit_failure = True
        with self.assertRaisesRegex(
            execution.capture.SharedBatchCaptureError,
            "^shared_batch_capture_failed$",
        ):
            self.run_batch()
        self.assertEqual(self.events.count("audit"), 2)
        self.assertEqual(self.probe_calls, 1)
        self.assertEqual(self.control_depth, 0)
        self.assertFalse((self.destination / "run.json").exists())
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_capture_cannot_overlap_control_or_provider_dependencies(self):
        for number, protected in enumerate(
            (
                self.control.root / "capture",
                self.control.path,
                self.root / "provider.json",
                self.root / "provider-source" / "capture",
                self.product.state_root / "capture",
                self.product.api_model_root / "capture",
                self.product.embedding_model_root / "capture",
                self.product.reranker_model_root / "capture",
                self.selected_product.state_root / "capture",
                self.profile["catalog_source"] / "capture",
                self.state / "capture",
            )
        ):
            with self.subTest(protected=number):
                self.destination = protected
                with self.assertRaisesRegex(
                    execution.capture.SharedBatchCaptureError,
                    "^shared_batch_capture_excluded_overlap$",
                ):
                    self.run_batch()
                self.assertFalse(protected.exists())
                self.assertEqual(self.probe_calls, 0)


if __name__ == "__main__":
    unittest.main()
