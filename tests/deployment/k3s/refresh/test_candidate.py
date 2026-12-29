"""A new catalog needs a complete index and a ready API before the switch."""

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from depositarai.operations.catalog import (
    build_index,
    build_inputs,
)
from depositarai.operations.deployment.refresh import candidate
from depositarai.operations.metadata_sync import sync
from tests.catalog.test_direct_writer import RecordingIndex

from . import stand_in_site
from .stand_in_site import CAPACITY, RefreshFixture


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.cluster = Mock()
        self.active = {"slot": "old", "bundle_id": "a" * 64}
        self.pending = {"slot": "new", "bundle_id": "b" * 64}

    def test_a_candidate_needs_written_vectors_and_a_known_hit(self):
        proof = {
            "status": "vectors-complete",
            "write_block": True,
            "known_id_hit": True,
            "vectors_sha256": "a" * 64,
            "reused_documents": 0,
            "over_reuse_limit": 0,
            "index": "candidate",
        }
        cfg = {"admin_password": "key", "ca": "ca", "embedding": {}}
        with (
            patch.object(build_inputs, "service"),
            patch.object(
                build_inputs,
                "service_context",
                return_value={"bundle": None},
            ),
            patch.object(build_index, "build") as build,
            patch.object(candidate, "admin") as admin,
        ):
            for field, value in (
                ("status", "running"),
                ("write_block", False),
                ("known_id_hit", False),
            ):
                build.return_value = {**proof, field: value}
                with self.assertRaises(ValueError):
                    candidate.stage(
                        self.cluster,
                        cfg,
                        self.active,
                        {**self.pending, "generation": "new"},
                        Path(),
                    )
            admin.assert_not_called()


class NightlyCandidateTests(RefreshFixture):
    def test_an_embedding_image_that_nobody_accepted_writes_nothing(self):
        self.set_window()
        other = "ollama@sha256:" + "5" * 64
        for image in ("ollama:latest", other):
            with (
                self.subTest(image=image),
                patch.object(stand_in_site, "EMBEDDING_IMAGE", image),
                patch.object(sync, "sync") as read,
            ):
                code, report = self.run_cli()
                self.assertEqual((1, "paused"), (code, report["status"]))
                self.assertEqual(
                    "catalog_embedding_identity_changed", report["reason"]
                )
                read.assert_not_called()
        self.assertEqual("seed", self.routed)

    def test_bulk_failure_details_stay_in_the_private_run_report(self):
        original = RecordingIndex.bulk
        failed = []

        def reject(index, payload):
            _, response = original(index, payload)
            item = response["items"][-1]["create"]
            item.update(
                status=400,
                error={
                    "type": "mapper_parsing_exception",
                    "reason": "private text",
                },
            )
            del item["result"]
            failed.append(item["_id"])
            return 200, {**response, "errors": True}

        self.set_window()
        with patch.object(RecordingIndex, "bulk", reject):
            code, result = self.run_cli("--record-scheduled-result")
        self.assertEqual((1, "failed"), (code, result["status"]))
        self.assertEqual("stage_candidate", result["stage"])
        self.assertEqual(
            [
                {
                    "dataset_id": failed[0],
                    "status": 400,
                    "type": "mapper_parsing_exception",
                }
            ],
            result["bulk_failures"],
        )
        self.assertNotIn("private text", json.dumps(result))
        public = (self.root / "last-run.json").read_text()
        self.assertNotIn("bulk_failures", public)
        self.assertNotIn(failed[0], public)
        self.assertFalse(self.patches)

    def test_write_block_readback_refusal_keeps_candidate_unrouted(self):
        self.block_candidate_writes = False
        self.set_window()
        code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual(
            {
                "status": "failed",
                "reason": "k3s_refresh_blocked",
                "stage": "stage_candidate",
                "exception": "CatalogBuildError",
                "error_code": "catalog_index_write_block_unverified",
                "idle_api": "ok",
                "capacity": CAPACITY,
            },
            report,
        )
        self.assert_rolled_back()
        self.assertEqual([], self.patches)
        self.assertEqual({"seed"}, self.manifests.keys())
        self.assertEqual("seed", self.routed)

    def test_candidate_readiness_retries_a_503_before_switching(self):
        self.candidate_status.side_effect = [503, 200, 200]
        report = self.run_window()
        self.assertEqual("refreshed", report["status"])
        self.assertEqual(
            [call(30), call(30), call(30)],
            self.candidate_status.call_args_list,
        )
        self.assertEqual([call(3), call(4197)], self.time.sleep.call_args_list)
        self.assertEqual([self.routed], self.patches)

    def test_candidate_readiness_exhausts_prepare_budget(self):
        self.candidate_status.return_value = 503

        def late_deploy(*args, **kwargs):
            self.deploy(*args, **kwargs)
            self.advance(65 * 60 - 7)

        self.set_window()
        with patch.object(candidate, "deploy", side_effect=late_deploy):
            code, report = self.run_cli()

        self.assertEqual(0, code)
        self.assertEqual(
            {
                "status": "deferred",
                "reason": "prepare_deadline",
                "stage": "candidate_readiness",
                "idle_api": "ok",
                "capacity": CAPACITY,
                "seconds": {
                    "deploy_candidate": 65 * 60 - 7,
                    "candidate_readiness": 7,
                },
            },
            report,
        )
        self.assertEqual(
            [call(7), call(4), call(1)], self.candidate_status.call_args_list
        )
        self.assertEqual(
            [call(3), call(3), call(1)], self.time.sleep.call_args_list
        )
        self.assertEqual([], self.patches)
        self.assert_rolled_back()
        standby = self.state()["previous"]
        self.assertIn(standby["slot"], self.manifests)
        self.assertEqual(
            {"status": "skipped", "reason": "already_started"},
            self.run_window(),
        )

    def rollout_calls(self, kube):
        return [c for c in kube.call_args_list if c.args[0][5] == "rollout"]

    def test_promotes_candidate_ready_after_30_seconds(self):
        kube = self.use_candidate_rollout(ready_after=40)
        report = self.run_window()
        self.assertEqual("refreshed", report["status"])
        self.assertEqual(self.state()["active"]["slot"], self.routed)
        self.assertEqual([self.routed], self.patches)
        self.assertIn(f"conversation-api-{self.routed}", self.standbys)
        [rollout] = self.rollout_calls(kube)
        self.assertEqual("--timeout=600s", rollout.args[0][-1])
        self.assertEqual(605, rollout.kwargs["timeout"])

    def test_rollout_uses_remaining_prepare_budget_and_retains_candidate(self):
        kube = self.use_candidate_rollout(ready_after=60, budget=50.75)
        self.set_window()
        self.assertEqual(
            (
                1,
                {
                    "status": "failed",
                    "reason": "k3s_refresh_blocked",
                    "stage": "candidate_readiness",
                    "exception": "CalledProcessError",
                    "kubectl_subcommand": "rollout status",
                    "idle_api": "ok",
                    "capacity": CAPACITY,
                    "seconds": {
                        "deploy_candidate": 3849,
                        "candidate_readiness": 45,
                    },
                },
            ),
            self.run_cli(),
        )
        [rollout] = self.rollout_calls(kube)
        self.assertEqual("--timeout=45s", rollout.args[0][-1])
        self.assertEqual(50, rollout.kwargs["timeout"])
        self.assertEqual([], self.patches)
        self.assert_rolled_back()
        self.assertEqual("seed", self.routed)
        previous = self.state()["previous"]
        self.assertEqual(
            self.deployed_candidate,
            {key: previous[key] for key in self.deployed_candidate},
        )

    def test_exhausted_rollout_budget_skips_the_subprocess(self):
        kube = self.use_candidate_rollout(ready_after=40, budget=5.75)
        with self.assertRaisesRegex(TimeoutError, "^k3s_refresh_deadline$"):
            self.run_window()
        self.assertEqual([], self.rollout_calls(kube))

    def test_expired_prepare_deadline_defers_without_a_rollout(self):
        kube = self.use_candidate_rollout(ready_after=40, budget=0)
        self.assertEqual(
            {
                "status": "deferred",
                "reason": "prepare_deadline",
                "stage": "candidate_readiness",
            },
            self.run_window(),
        )
        self.assertEqual([], self.rollout_calls(kube))
        self.assertEqual([], self.patches)
        self.assert_rolled_back()
        self.assertEqual(0, self.replicas[self.state()["previous"]["slot"]])

    def test_candidate_manifest_mismatch_fails_before_readiness_retry(self):
        self.wrong_candidate_manifest = True
        self.set_window()
        code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual(
            "k3s_refresh_verification_failed", report["error_code"]
        )
        self.candidate_status.assert_not_called()
        self.time.sleep.assert_not_called()
        self.assertEqual([], self.patches)
        self.assert_rolled_back()


class CandidateWithdrawalTests(unittest.TestCase):
    def test_generation_keeps_the_live_eligibility_configmap(self):
        volumes = [
            {"name": "catalog-bundle", "persistentVolumeClaim": {}},
            {"name": "query-binding", "configMap": {"name": "old-binding"}},
            {"name": "query-credentials", "secret": {}},
            {
                "name": "eligibility",
                "configMap": {"name": "eligibility-fixture"},
            },
        ]
        template = {
            "metadata": {"labels": {}},
            "spec": {
                "containers": [{"env": [], "volumeMounts": []}],
                "volumes": volumes,
            },
        }
        cluster = SimpleNamespace(
            get=lambda *_: {
                "spec": {"selector": {"matchLabels": {}}, "template": template}
            },
            create=lambda *_args, **_kwargs: None,
            call=lambda *_args, **_kwargs: None,
            probe=lambda *_args: None,
            target=lambda *_args: ("uid", "192.0.2.1"),
            key="fixture-key",
        )
        candidate.deploy(
            cluster,
            "new-catalog",
            {"slot": "seed"},
            {"slot": "new", "bundle_id": "fixture"},
            {},
            "fixture-password",
        )
        self.assertEqual(
            "eligibility-fixture", volumes[3]["configMap"]["name"]
        )
        self.assertEqual(
            "conversation-api-new", volumes[1]["configMap"]["name"]
        )
