"""How a slot that no visitor uses any more goes away."""

import subprocess
from contextlib import (
    redirect_stderr,
)
from io import StringIO
from unittest.mock import call, patch

from depositarai.catalog.build import identity
from depositarai.operations.catalog import (
    build_inputs,
    transport,
)
from depositarai.operations.deployment.refresh import (
    candidate as refresh_candidate,
)
from depositarai.operations.deployment.refresh import (
    cluster as refresh_cluster,
)
from depositarai.operations.deployment.refresh import (
    preflight as refresh_preflight,
)
from depositarai.operations.deployment.refresh import (
    prepare,
    record,
    recovery,
)

from .stand_in_site import (
    CAPACITY,
    EXTENT_A,
    EXTENT_B,
    RefreshFixture,
)


class RetirementTests(RefreshFixture):
    def test_retirement_waits_for_the_index_to_disappear(self):
        self.run_window()
        self.extent(EXTENT_A)
        self.run_window(day=16)
        old = self.state()["previous"]
        self.extent(EXTENT_B)
        index = refresh_preflight.catalog_index_name(old)
        real = self.opensearch

        def acknowledge_only(client, method, path, *args, **options):
            if method == "DELETE" and path == "/" + index:
                return 200, {"acknowledged": False}
            return real(client, method, path, *args, **options)

        with (
            patch.object(
                transport.OpenSearchClient, "request", acknowledge_only
            ),
            self.assertRaises(ValueError),
        ):
            self.run_window(day=17)
        self.assertEqual(old, self.state()["retiring"])
        self.assertIn(index, self.indexes)
        self.assertEqual("already_started", self.run_window(day=17)["reason"])
        self.assertNotIn(index, self.indexes)
        self.assertNotIn("retiring", self.state())

    def test_failed_candidate_releases_requests_and_is_retired(self):
        self.use_candidate_rollout(ready_after=60, budget=50.75)
        self.set_window()
        code, _ = self.run_cli()
        self.assertEqual(1, code)
        standby = self.state()["previous"]
        deployment = record.name(standby["slot"])
        self.assertEqual(0, self.standbys[deployment]["spec"]["replicas"])
        self.assertEqual([], self.standby_pods(deployment))
        self.assert_rolled_back()

        kube = self.use_candidate_rollout(ready_after=0)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        self.assertNotIn(deployment, self.standbys)
        self.assertFalse((self.root / standby["slot"]).exists())
        deletes = [
            c.args[0][6:8]
            for c in kube.call_args_list
            if c.args[0][5] == "delete"
        ]
        self.assertEqual(
            [
                [kind, deployment]
                for kind in ("deployment", "configmap", "secret")
            ],
            deletes,
        )
        index = refresh_preflight.catalog_index_name(standby)
        self.assertNotIn(index, self.indexes)

    def test_scale_down_failure_is_reported_and_candidate_is_retirable(self):
        self.use_candidate_rollout(ready_after=60, budget=50.75)
        self.scale_error = subprocess.CalledProcessError(1, "fixture patch")
        self.set_window()
        code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual("candidate_readiness", report["stage"])
        self.assertEqual("rollout status", report["kubectl_subcommand"])
        self.assertEqual(
            "CalledProcessError", report["candidate_scale_down_error"]
        )
        self.assert_rolled_back()
        standby = record.name(self.state()["previous"]["slot"])
        [pod] = self.standby_pods(standby)
        [api] = pod["spec"]["containers"]
        self.assertEqual(
            {"cpu": "2", "memory": "512Mi", "nvidia.com/gpu": "1"},
            api["resources"]["requests"],
        )

        self.use_candidate_rollout(ready_after=0)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        self.assertNotIn(standby, self.standbys)

    def test_failed_candidate_is_retired_before_the_next_candidate(self):
        self.candidate_status.side_effect = [200, 503]
        self.set_window()
        code, report = self.run_cli()
        self.assertEqual((1, "ok"), (code, report["idle_api"]))
        previous = self.state()["previous"]
        self.assertEqual(0, self.replicas[previous["slot"]])
        self.assertIn(
            refresh_preflight.catalog_index_name(previous), self.indexes
        )

        self.candidate_status.side_effect = None
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        self.assertNotIn(previous["slot"], self.replicas)
        self.assertNotIn(
            refresh_preflight.catalog_index_name(previous), self.indexes
        )

    def test_idle_wait_counts_pods_until_they_exit(self):
        def pod(phase, **metadata):
            return {"metadata": metadata, "status": {"phase": phase}}

        evicted = pod("Failed")
        evicted["status"]["reason"] = "Evicted"
        terminating = pod("Running", deletionTimestamp="2026-12-15T20:00:00Z")
        holding = [
            [pod("Pending")],
            [pod("Running")],
            [terminating],
            [pod("Unknown")],
        ]
        exited = [evicted, pod("Failed"), pod("Succeeded")]
        self.candidate_status.side_effect = [200, 503]
        with (
            patch.object(
                self.cluster, "pods", side_effect=[*holding, exited]
            ) as pods,
            self.assertRaises(refresh_cluster.APIStatusError),
        ):
            self.run_window()
        self.assertEqual(len(holding) + 1, pods.call_count)
        self.assertEqual(
            [call(0.5)] * len(holding),
            self.time.sleep.call_args_list[-len(holding) :],
        )

    def test_promotion_keeps_former_slot_warm_until_next_retirement(self):
        self.assertEqual("refreshed", self.run_window()["status"])
        first = self.routed
        self.standbys[record.API]["spec"]["replicas"] = (
            0  # A release rendered the new slot selector.
        )
        self.extent(EXTENT_A)
        scale = self.use_patch(
            recovery,
            "scale_down_candidate",
            wraps=recovery.scale_down_candidate,
        )
        self.set_window(day=16)
        code, result = self.run_cli()
        self.assertEqual(
            (0, "refreshed", "skipped"),
            (code, result["status"], result["idle_api"]),
        )
        self.assertEqual(first, self.state()["previous"]["slot"])
        self.assertEqual({"seed": 0, first: 1, self.routed: 1}, self.replicas)
        self.extent(EXTENT_B)
        self.assertEqual("refreshed", self.run_window(day=17)["status"])
        self.assertNotIn(first, self.replicas)
        scale.assert_not_called()

    def test_scale_failure_preserves_the_refresh_failure(self):
        self.candidate_status.side_effect = [200, 503]
        error = subprocess.CalledProcessError(
            1, "scale", stderr=b"private command output"
        )

        def refuse_scale(_cluster, slot):
            state = self.state()
            self.assertNotIn("pending", state)
            self.assertEqual(slot, state["previous"]["slot"])
            self.assertTrue(state["previous"]["idle_retry"])
            raise error

        scale = self.use_patch(
            recovery,
            "scale_down_candidate",
            side_effect=refuse_scale,
            wraps=recovery.scale_down_candidate,
        )
        self.set_window()
        stderr = StringIO()
        with redirect_stderr(stderr):
            outcome = self.run_cli()
        self.assertEqual(
            (
                1,
                {
                    "status": "failed",
                    "reason": "k3s_refresh_blocked",
                    "stage": "reverify_candidate",
                    "exception": "APIStatusError",
                    "error_code": "k3s_refresh_api_status",
                    "http_status": 503,
                    "idle_api": "failed",
                    "candidate_scale_down_error": "CalledProcessError",
                    "capacity": CAPACITY,
                    "seconds": {"wait_for_promotion": 70 * 60},
                },
            ),
            outcome,
        )
        self.assertEqual(
            "k3s_refresh_idle_api_failed CalledProcessError\n",
            stderr.getvalue(),
        )
        standby = self.state()["previous"]["slot"]
        self.assertEqual(1, self.replicas[standby])

        scale.side_effect = None
        self.candidate_status.side_effect = None
        self.set_window(day=16)
        stderr = StringIO()
        with redirect_stderr(stderr):
            code, result = self.run_cli()
        self.assertEqual(
            (0, "refreshed", "ok"),
            (code, result["status"], result["idle_api"]),
        )
        self.assertEqual("", stderr.getvalue())
        self.assertEqual(
            [call(self.cluster, standby)] * 2, scale.call_args_list
        )
        self.assertNotIn(standby, self.replicas)

    def fail_scale_retry(self):
        self.candidate_status.side_effect = [200, 503]
        scale = self.use_patch(
            recovery,
            "scale_down_candidate",
            side_effect=TimeoutError,
            wraps=recovery.scale_down_candidate,
        )
        with (
            redirect_stderr(StringIO()),
            self.assertRaises(refresh_cluster.APIStatusError),
        ):
            self.run_window()
        self.candidate_status.side_effect = None
        self.set_window(day=16)
        return scale, self.state()["previous"]["slot"]

    def test_deleted_slot_clears_a_failed_scale_retry(self):
        scale, standby = self.fail_scale_retry()
        stderr = StringIO()
        with redirect_stderr(stderr):
            code, result = self.run_cli()
        self.assertEqual(
            (0, "refreshed", "ok"),
            (code, result["status"], result["idle_api"]),
        )
        self.assertEqual(
            "k3s_refresh_idle_api_failed TimeoutError\n", stderr.getvalue()
        )
        self.assertEqual(
            [call(self.cluster, standby)] * 2, scale.call_args_list
        )
        self.assertNotIn(standby, self.replicas)

    def test_failed_scale_retry_is_reported_while_pods_remain(self):
        scale, standby = self.fail_scale_retry()
        scale.side_effect = None
        running = {"metadata": {}, "status": {"phase": "Running"}}
        with (
            patch.object(self.cluster, "pods", return_value=[running]),
            redirect_stderr(StringIO()),
        ):
            code, result = self.run_cli()
        self.assertEqual(
            (1, "retire_previous", "failed"),
            (code, result["stage"], result["idle_api"]),
        )
        self.assertEqual(standby, self.state()["retiring"]["slot"])
        self.assertNotIn("previous", self.state())

    def test_second_changed_night_keeps_seed_but_cannot_return_to_it(self):
        seed = self.cfg["seed"]
        self.extent(EXTENT_A)
        version = identity.RECIPE_VERSION + 1
        with (
            patch.object(identity, "RECIPE_VERSION", version),
            patch.object(prepare, "RECIPE_VERSION", version),
            patch.object(refresh_candidate, "RECIPE_VERSION", version),
            patch.object(build_inputs, "RECIPE_VERSION", version),
        ):
            self.assertEqual("refreshed", self.run_window()["status"])
            first = self.state()["active"]
            self.assertEqual("seed", self.state()["previous"]["slot"])
            self.extent(EXTENT_B)
            self.assertEqual("refreshed", self.run_window(day=16)["status"])
        self.assertEqual(first, self.state()["previous"])
        self.assertIn(refresh_preflight.catalog_index_name(seed), self.indexes)
