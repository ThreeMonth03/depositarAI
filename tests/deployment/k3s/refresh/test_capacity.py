"""A night needs room on the disk and on the node before it starts."""

import subprocess
from contextlib import (
    redirect_stderr,
)
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from depositarai.operations.deployment.refresh import (
    record,
)
from depositarai.operations.deployment.refresh import status as refresh_status
from depositarai.operations.deployment.release import capacity
from depositarai.operations.metadata_sync import (
    sync,
)

from .stand_in_site import (
    CAPACITY,
    EXTENT_A,
    EXTENT_B,
    RefreshFixture,
)


class CapacityTests(RefreshFixture):
    def test_disk_shortage_stops_before_the_journal_and_sync(self):
        self.set_window()
        bundle = Path(self.cfg["seed"]["bundle_path"])
        size = sum(file.stat().st_size for file in bundle.iterdir())
        free = 2 * (size + 100_000_000) - 1
        with patch(
            "shutil.disk_usage", return_value=SimpleNamespace(free=free)
        ):
            code, result = self.run_cli("--record-scheduled-result")
        self.assertEqual((1, "refresh_space"), (code, result["reason"]))
        self.assertIn("1 byte", result["next_step"])
        self.assertIn("Make room", result["next_step"])
        self.assertEqual(1, result["missing_bytes"])
        self.assertEqual(1, refresh_status.last_refresh()["missing_bytes"])
        self.assertFalse((self.root / record.STATE).exists())
        self.assertFalse(self.patches)
        with patch.object(
            refresh_status, "STATUS_FILE", self.root / "last-run.json"
        ):
            self.assertEqual(refresh_status.check(), "refresh_space")

    def test_missing_index_size_stops_before_sync(self):
        self.set_window()
        self.preflight_client.request.side_effect = None
        self.preflight_client.request.return_value = (200, {})
        code, report = self.run_cli("--record-scheduled-result")
        self.assertEqual((1, "refresh_space"), (code, report["reason"]))
        self.assertIn("index size", report["next_step"])
        self.assertEqual(
            "index_size", refresh_status.last_refresh()["space_error"]
        )
        self.assertFalse((self.root / record.STATE).exists())

    def test_capacity_receipt_precedes_first_kubectl_mutation(self):
        kube = self.use_candidate_rollout(ready_after=1)
        evaluation_call = self.use_patch(
            capacity,
            "evaluate_capacity",
            wraps=capacity.evaluate_capacity,
        )
        events = Mock()
        events.attach_mock(kube, "kubectl")
        events.attach_mock(evaluation_call, "capacity")
        self.set_window()
        code, report = self.run_cli()

        writes = {"create", "delete", "patch", "scale"}
        first_mutation = next(
            i
            for i, event in enumerate(events.mock_calls)
            if event[0] == "kubectl" and event.args[0][5] in writes
        )
        evaluation = next(
            i
            for i, event in enumerate(events.mock_calls)
            if event[0] == "capacity"
        )
        self.assertLess(evaluation, first_mutation)
        self.assertEqual((0, "refreshed"), (code, report["status"]))
        self.assertEqual(CAPACITY, report["capacity"])
        evaluation_call.assert_called_once()
        _, _, namespace, planned, live = evaluation_call.call_args.args
        deployment = record.name(self.routed)
        self.assertEqual(record.NAMESPACE, namespace)
        self.assertEqual({record.API: self.standbys[record.API]}, live)
        self.assertEqual(
            {deployment: self.standbys[deployment]["spec"]}, planned
        )

    def test_capacity_refusal_leaves_route_and_workloads_untouched(self):
        self.assertEqual("refreshed", self.run_window()["status"])
        self.standbys[record.API]["spec"]["replicas"] = 0
        self.extent(EXTENT_A)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        active = self.routed
        previous = self.state()["previous"]
        self.standbys[record.name(active)]["spec"]["strategy"] = {
            "type": "Recreate"
        }
        self.extent(EXTENT_B)
        # The standby doesn't count, because it goes before the candidate.
        self.allocatable["cpu"] = "4500m"
        kube = self.use_candidate_rollout(ready_after=1)
        self.set_window(day=17)
        code, report = self.run_cli()

        self.assertEqual(
            (0, "deferred", "scheduler_capacity"),
            (code, report["status"], report["reason"]),
        )
        self.assertEqual(
            {
                **CAPACITY,
                "free_cpu_m": 2000,
                "free_memory_mi": 7424,
                "free_gpu": 3,
            },
            report["capacity"],
        )
        self.assertEqual(
            {"get"}, {event.args[0][5] for event in kube.call_args_list}
        )
        self.assertEqual(active, self.routed)
        self.assertNotIn("pending", self.state())
        self.assertEqual(previous, self.state()["previous"])

        self.allocatable["cpu"] = "10"
        self.assertEqual("refreshed", self.run_window(day=18)["status"])

    def test_every_night_fits_on_a_host_with_room_for_two_apis(self):
        self.allocatable["cpu"] = "4600m"
        self.assertEqual("refreshed", self.run_window(day=15)["status"])
        self.extent(EXTENT_A)
        result = self.run_window(day=16)
        self.assertEqual("scheduler_capacity", result["reason"])

        # A release stops the first API, which belongs to Helm.
        self.standbys[record.API]["spec"]["replicas"] = 0
        for day, extent in enumerate((EXTENT_A, EXTENT_B) * 2, start=17):
            with self.subTest(day=day):
                self.extent(extent)
                self.assertEqual(
                    "refreshed", self.run_window(day=day)["status"]
                )
                self.assertEqual(2, sum(self.replicas.values()))

    def test_the_nights_after_a_release_that_stopped_the_standby(self):
        self.allocatable["cpu"] = "4600m"
        self.assertEqual("refreshed", self.run_window(day=15)["status"])
        self.standbys[record.API]["spec"]["replicas"] = 0
        self.extent(EXTENT_A)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        standby = record.name(self.state()["previous"]["slot"])
        self.standbys[standby]["spec"]["replicas"] = 0
        for day, extent in ((17, EXTENT_B), (18, EXTENT_A)):
            self.extent(extent)
            result = self.run_window(day=day)
            self.assertEqual("refreshed", result["status"])
            self.assertNotIn(standby, self.standbys)
            self.assertEqual(2, sum(self.replicas.values()))

    def test_capacity_read_errors_leave_the_routed_refresh_untouched(self):
        self.assertEqual("refreshed", self.run_window()["status"])
        active = self.routed
        state_path = self.root / record.STATE
        recorded = state_path.read_bytes()
        kube = self.use_candidate_rollout(ready_after=1)
        run_kubectl = kube.side_effect
        self.set_window(day=16)
        forbidden = subprocess.CalledProcessError(
            1, ["kubectl", "fixture-argument"], stderr=b"Forbidden"
        )
        errors = (
            ("nodes", forbidden),
            ("pods", forbidden),
            ("pods", subprocess.TimeoutExpired("api.example.test", 35)),
            ("deployments", OSError("api.example.test")),
        )

        for kind, error in errors:
            with self.subTest(kind=kind, exception=type(error).__name__):
                kube.reset_mock()

                def fail_read(command, *, kind=kind, error=error, **options):
                    if command[5:7] == ["get", kind]:
                        raise error
                    return run_kubectl(command, **options)

                kube.side_effect = fail_read
                stderr = StringIO()
                with (
                    patch.object(sync, "sync") as source,
                    redirect_stderr(stderr),
                ):
                    code, report = self.run_cli()
                source.assert_not_called()
                self.assertEqual("", stderr.getvalue())
                self.assertEqual(
                    (
                        1,
                        {
                            "status": "scheduler_capacity_unavailable",
                            "stage": "scheduler_capacity",
                            "exception": type(error).__name__,
                            "idle_api": "skipped",
                        },
                    ),
                    (code, report),
                )
                self.assertEqual(
                    {"get"},
                    {event.args[0][5] for event in kube.call_args_list},
                )
                self.assertEqual(recorded, state_path.read_bytes())
                self.assertEqual(active, self.routed)
