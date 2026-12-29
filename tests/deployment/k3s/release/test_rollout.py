"""A release checks the room for its Pods, and waits until they serve."""

import base64
import json
import shutil
import unittest
from concurrent.futures import Future
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from unittest.mock import patch

from depositarai.operations.deployment.refresh import record
from depositarai.operations.deployment.refresh.record import candidate_spec
from depositarai.operations.deployment.release import (
    commands,
    rollout,
)
from depositarai.operations.deployment.release import run as release
from depositarai.operations.shared import kubernetes_yaml
from tests.deployment.k3s.chart.render import render

from .stand_in_commands import (
    BUNDLE,
    FORMER_SLOT,
    MANIFEST,
    NEW,
    OLD,
    ROUTED,
    SLOT,
    STANDBY,
    FakeCommands,
    ReleaseFixture,
    deployment,
    images,
    service,
    settings,
)
from .test_capacity import scheduled_pod


class RolloutTests(ReleaseFixture):
    def test_the_report_says_when_the_listener_goes(self):
        """Then the machine in front no longer reaches the site."""
        listener = {"office-origin": deployment("office-origin", OLD)}
        for live, goes in ((listener, True), ({}, False)):
            with self.subTest(goes=goes):
                self.change = lambda fake, live=live: fake.live.update(live)
                _, code, out, err = self.run_release("helm-first")
                self.assertEqual(0, code, err)
                [report] = [
                    json.loads(line)
                    for line in out.splitlines()
                    if "capacity_preflight" in line
                ]
                self.assertIs(goes, report["office_origin_template_changed"])

    def test_a_setting_without_room_on_the_host_changes_nothing(self):
        def change(fake):
            fake.add_standby()
            container = commands._api_container(fake.applied)
            container["resources"]["requests"]["cpu"] = "3"

        self.change = change
        fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(1, code)
        self.assertIn("scheduler capacity", err)
        self.assertEqual([], fake.mutations)

    def test_the_website_never_gets_another_key_than_the_serving_api(self):
        # The chart names "seed-key". The refresh made the other Secret.
        self.change = lambda fake: fake.keys.update({"seed-key": "bmV3"})
        fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(1, code)
        self.assertIn("another API key in inputs.queryCredentials", err)
        self.assertNotIn("bmV3", err)
        self.assertEqual([], fake.mutations)

    def test_a_key_from_a_file_that_ends_with_a_newline_is_the_same(self):
        with_newline = base64.b64encode(b"same\n").decode()
        self.change = lambda fake: fake.keys.update({"seed-key": with_newline})
        fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        self.assertIn("helm", fake.order)

    def test_a_release_stops_the_api_of_the_day_before(self):
        self.change = FakeCommands.add_standby
        fake, code, out, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        self.assertEqual(
            [(STANDBY, 0), ("upgrade", NEW), (ROUTED, NEW)], fake.mutations
        )
        self.assertIn(f"release_standby_stopped={STANDBY}", out)
        # Its catalog stays, for the way back by hand.
        self.assertIn(STANDBY, fake.live)

    def test_a_standby_without_a_replica_count_is_running(self):
        standby = deployment(STANDBY, OLD, slot=FORMER_SLOT)
        self.assertEqual(
            [STANDBY], rollout._standbys({STANDBY: standby}, SLOT)
        )
        standby["spec"]["replicas"] = 0
        self.assertEqual([], rollout._standbys({STANDBY: standby}, SLOT))

    def test_helm_must_start_the_planned_revision_with_the_planned_images(
        self,
    ):
        transaction = release.Release("fixture", "fixture", SLOT)
        target = FakeCommands.status(7, "deployed", NEW, None)
        wrong = FakeCommands.status(7, "deployed", OLD, None)
        stale = FakeCommands.status(5, "deployed", OLD, None)
        job = Future()
        for row, guard in (
            (wrong, "target Helm images"),
            (stale, "target Helm revision"),
        ):
            with (
                patch.object(transaction, "status", side_effect=[row, target]),
                patch.object(rollout.time, "sleep"),
                self.assertRaisesRegex(commands.ReleaseError, guard),
            ):
                transaction.wait_started(job, 7, {record.API: NEW})

    def test_helm_cannot_start_after_the_wait_budget(self):
        transaction = release.Release("fixture", "fixture", SLOT)
        previous = FakeCommands.status(6, "deployed", OLD, None)
        target = FakeCommands.status(7, "deployed", NEW, None)
        with (
            patch.object(
                transaction, "status", side_effect=[previous, target]
            ),
            patch.object(rollout.time, "monotonic", side_effect=[0, 50]),
            patch.object(rollout.time, "sleep"),
            self.assertRaisesRegex(
                commands.ReleaseError, "target Helm revision"
            ),
        ):
            transaction.wait_started(Future(), 7, {record.API: NEW})

    def test_a_finished_helm_failure_precedes_any_status_read(self):
        transaction = release.Release("fixture", "fixture", SLOT)
        job = Future()
        job.set_exception(commands.ReleaseError("failed upgrade"))
        with (
            patch.object(transaction, "status") as status,
            self.assertRaisesRegex(commands.ReleaseError, "failed upgrade"),
        ):
            transaction.wait_started(job, 7, {record.API: NEW})
        status.assert_not_called()

    def test_a_changed_api_after_rollout_cannot_be_verified(self):
        transaction = release.Release("fixture", "fixture", SLOT)
        candidate = deployment(ROUTED, NEW, slot=SLOT)
        transaction.route = ("service", {record.SLOT: SLOT})
        replaced = deepcopy(candidate)
        replaced["metadata"]["uid"] = "replaced"
        with (
            patch.object(
                transaction, "inventory", return_value={ROUTED: replaced}
            ),
            patch.object(
                transaction, "wait_endpoint", side_effect=AssertionError
            ),
            self.assertRaisesRegex(
                commands.ReleaseError, "routed Deployment identity or settings"
            ),
        ):
            transaction.verify_routed(candidate, candidate, None)

    def test_a_matching_candidate_must_still_serve_the_selected_slot(self):
        transaction = release.Release("fixture", "fixture", SLOT)
        transaction.route = ("service", {record.SLOT: SLOT})
        candidate = deployment(ROUTED, NEW, slot=SLOT)
        candidate["spec"]["selector"]["matchLabels"][record.SLOT] = "seed"
        with (
            patch.object(
                transaction, "inventory", return_value={ROUTED: candidate}
            ),
            patch.object(
                transaction, "wait_endpoint", side_effect=AssertionError
            ),
            self.assertRaisesRegex(
                commands.ReleaseError, "Deployment selector"
            ),
        ):
            transaction.verify_routed(candidate, candidate, None)

    def test_a_refused_release_leaves_the_api_of_the_day_before_on(self):
        self.change = FakeCommands.add_standby
        for mode in ("low-cpu", "run-deadline", "sync-extra-change"):
            with self.subTest(mode=mode):
                promoted = mode.startswith("sync")
                fake, code, _, _ = self.run_release(mode, promoted=promoted)
                self.assertEqual(1, code)
                self.assertEqual([], fake.mutations)

    @unittest.skipUnless(shutil.which("helm"), "local Helm required")
    def test_full_questions_go_off_in_the_serving_api(self):
        def chart(*options):
            text = render(*options)
            [row] = (
                row
                for row in kubernetes_yaml.objects(text)
                if row["kind"] == "Deployment"
                and row["metadata"]["name"] == record.API
            )
            return row

        def change(fake):
            on = chart(
                "--set", "rawQuestionEvents=true,logCleanupConfirmed=true"
            )
            slot = {"slot": SLOT, "bundle_id": BUNDLE, "manifest": MANIFEST}
            spec = candidate_spec(on["spec"], "catalog", slot)
            fake.live[ROUTED]["spec"] = spec
            fake.applied["spec"] = chart()["spec"]
            pod = fake.applied["spec"]["template"]["spec"]
            for container in pod["containers"] + pod["initContainers"]:
                container["image"] = NEW

        self.change = change
        fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        raw = "DEPOSITAR_APP_EVENTS_RAW_TEXT"
        self.assertEqual("0", settings(fake.live[ROUTED])[raw])

    def test_a_change_from_elsewhere_stops_the_release_and_the_way_back(self):
        before = deployment(ROUTED, OLD, slot=SLOT)
        target = deployment(ROUTED, NEW, slot=SLOT)
        rollout._check_spec(before, before, target)
        rollout._check_spec(target, before, target)
        row = deepcopy(target)
        commands._api_container(row)["image"] = "example.test/api:unplanned"
        for changed in (row, {**before, "metadata": {"uid": "replaced"}}):
            with self.assertRaisesRegex(commands.ReleaseError, "routed"):
                rollout._check_spec(changed, before, target)

    def test_an_unchanged_routed_api_needs_no_patch(self):
        def unchanged(fake):
            fake.live[ROUTED]["spec"] = deepcopy(fake.applied["spec"])
            catalog = fake.before["spec"]
            fake.live[ROUTED]["spec"] = candidate_spec(
                fake.live[ROUTED]["spec"], *record.served_catalog(catalog)
            )
            fake.live[ROUTED]["spec"]["progressDeadlineSeconds"] = 600

        self.change = unchanged
        fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        self.assertEqual([], fake.routed_specs)

    def test_capacity_refusal_precedes_upgrade(self):
        fake, code, out, _ = self.run_release("low-cpu")
        self.assertEqual(1, code)
        self.assertEqual([], fake.mutations)
        self.assertIn('"reasons": ["cpu"]', out)

    def test_only_what_is_missing_or_different_needs_room(self):
        web = {"web": deployment("web", OLD)}
        spec = {"web": web["web"]["spec"]}
        # An operator can have deleted a Deployment that Helm still knows.
        for old, live, expected in (
            (web, web, {}),
            (web, {}, spec),
            ({}, web, spec),
        ):
            with self.subTest(old=old, live=live):
                changed, _ = rollout._changed_deployments(web, old, live)
                self.assertEqual(expected, changed)

    def test_one_more_replica_must_fit_without_a_template_change(self):
        runner = release.Release("fixture", "fixture", None)
        original = deployment("web", OLD)
        desired = deepcopy(original)
        desired["spec"]["replicas"] = 2
        history = {
            "info": {"status": "deployed"},
            "manifest": json.dumps(original),
        }
        inventory = {
            "service": service("seed"),
            "deployments": {"items": [original]},
            "nodes": {
                "items": [
                    {
                        "metadata": {"name": "fixture"},
                        "status": {
                            "allocatable": {"cpu": "3", "memory": "8Gi"}
                        },
                    }
                ]
            },
            "pods": {
                "items": [scheduled_pod({"cpu": "2", "memory": "2Gi"}, "web")]
            },
        }
        with (
            patch.object(runner, "helm", return_value=b'[{"name":"fixture"}]'),
            patch.object(runner, "status", return_value=history),
            patch.object(runner, "kube") as kube,
            self.assertRaisesRegex(
                commands.ReleaseError, "scheduler capacity"
            ),
        ):
            kube.side_effect = lambda _, kind, *args, **kw: json.dumps(
                inventory[kind]
            ).encode()
            runner.plan({"web": desired})

    def test_release_capacity_uses_seed_scale_down_to_fit_web_rollout(self):
        incumbent = {
            name: deployment(name, OLD)
            for name in (record.API, "public-edge", "web")
        }
        incumbent["public-edge"]["spec"]["strategy"] = {"type": "Recreate"}
        requests = {
            record.API: "2",
            "public-edge": "2250m",
            "web": "1",
            ROUTED: "2",
        }
        live = {**incumbent, ROUTED: deployment(ROUTED, OLD, slot=SLOT)}
        for name, row in live.items():
            commands._api_container(row)["resources"]["requests"]["cpu"] = (
                requests[name]
            )
        desired = deepcopy(incumbent)
        for name in ("public-edge", "web"):
            commands._api_container(desired[name])["image"] = NEW
        recorded = deepcopy(incumbent)
        # Helm history can disagree with the requests in the live template.
        commands._api_container(recorded["public-edge"])["resources"][
            "requests"
        ]["cpu"] = "3"
        history = {
            "info": {"status": "deployed"},
            "manifest": "\n---\n".join(map(json.dumps, recorded.values())),
        }
        inventory = {
            "service": service(SLOT),
            "deployments": {"items": list(live.values())},
            "deployment": live[ROUTED],
            "secret": "c2FtZQ==",
            "nodes": {
                "items": [
                    {
                        "metadata": {"name": "fixture"},
                        "status": {
                            "allocatable": {"cpu": "8175m", "memory": "12Gi"}
                        },
                    }
                ]
            },
            "pods": {
                "items": [
                    scheduled_pod({"cpu": cpu, "memory": "2Gi"}, name)
                    for name, cpu in requests.items()
                ]
            },
            "replicasets": {
                "items": [
                    {
                        "metadata": {
                            "uid": name,
                            "ownerReferences": [
                                {
                                    "kind": "Deployment",
                                    "uid": row["metadata"]["uid"],
                                    "controller": True,
                                }
                            ],
                        }
                    }
                    for name, row in live.items()
                ]
            },
        }
        runner = release.Release("fixture", "fixture", SLOT)
        for replicas, edge_cpu, status, reasons, largest in (
            (0, "2250m", "ok", [], ("web", 1000, 2048)),
            (1, "2250m", "refused", ["cpu"], ("web", 1000, 2048)),
            (0, "5300m", "refused", ["cpu"], ("public-edge", 3050, 0)),
        ):
            with self.subTest(replicas=replicas, edge_cpu=edge_cpu):
                desired[record.API]["spec"]["replicas"] = replicas
                commands._api_container(desired["public-edge"])["resources"][
                    "requests"
                ]["cpu"] = edge_cpu
                out = StringIO()
                with (
                    patch.object(
                        runner, "helm", return_value=b'[{"name":"fixture"}]'
                    ),
                    patch.object(runner, "status", return_value=history),
                    patch.object(
                        runner,
                        "kube",
                        side_effect=lambda _verb, kind, *_options, **_kwargs: (
                            json.dumps(inventory[kind]).encode()
                        ),
                    ) as kube,
                    redirect_stdout(out),
                ):
                    if reasons:
                        with self.assertRaisesRegex(
                            commands.ReleaseError, "scheduler capacity"
                        ):
                            runner.plan(desired)
                    else:
                        runner.plan(desired)
                self.assertEqual(
                    not replicas,
                    any(
                        call.args[1] == "replicasets"
                        for call in kube.call_args_list
                    ),
                )
                report = json.loads(out.getvalue())
                self.assertEqual(status, report["capacity_preflight"])
                self.assertEqual(reasons, report["reasons"])
                self.assertEqual(925, report["free_cpu_m"])
                self.assertEqual(
                    2000 * (1 - replicas), report["scale_down_credit_cpu_m"]
                )
                self.assertEqual(
                    2048 * (1 - replicas),
                    report["scale_down_credit_memory_mi"],
                )
                self.assertEqual(100, report["cpu_reserve_m"])
                self.assertEqual(
                    dict(
                        zip(
                            ("deployment", "cpu_m", "memory_mi"),
                            largest,
                            strict=True,
                        )
                    ),
                    report["largest_cpu_surge"],
                )

    def test_waits_for_new_endpoint_under_live_grace_budget(self):
        fake, code, out, err = self.run_release("slow-endpoint")
        self.assertEqual(0, code, err)
        self.assertEqual(2, fake.endpoint_reads)
        peer, port = fake.connect.call_args.args
        self.assertEqual(("192.0.2.10", 8000), (peer, port))
        self.assertEqual(2, fake.version.request.call_count)
        fake.version.request.assert_called_with(
            "GET",
            "/v1/version",
            headers={"Authorization": "Bearer fixture-key"},
        )
        self.assertIn("routed_version_baseline=ok", out)
        self.assertIn("routed_version_attempts=1", out)

    def test_endpoint_wait_needs_the_ready_new_pod_only(self):
        for mode, reads in (
            ("endpoint-unready", 2),
            ("old-still-running", 2),
            ("failed-leftover", 1),
        ):
            with self.subTest(mode=mode):
                fake, code, _, err = self.run_release(mode)
                self.assertEqual(0, code, err)
                self.assertEqual(reads, fake.endpoint_reads)

    def test_helm_finishes_first(self):
        fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        self.assertEqual(["helm", "api"], fake.order)
        self.assertEqual({NEW}, images(fake.live[ROUTED]))

    def test_api_finishes_first(self):
        fake, code, _, err = self.run_release("api-first")
        self.assertEqual(0, code, err)
        self.assertEqual(["api", "helm"], fake.order)

    def test_run_deadline_refuses_before_mutation(self):
        fake, code, out, err = self.run_release("run-deadline")
        self.assertEqual(1, code)
        self.assertIn("release run deadline before Helm upgrade", err)
        self.assertIn("release_worst_case_seconds=", out)
        self.assertEqual([], fake.mutations)

    def test_routed_rollout_uses_remaining_helm_wait(self):
        transaction = release.Release("fixture", "fixture", SLOT)
        images = {record.API: NEW}
        with (
            patch.object(transaction, "helm"),
            patch.object(transaction, "wait_started"),
            patch.object(transaction, "check_route"),
            patch.object(transaction, "kube") as kube,
            patch.object(
                transaction,
                "status",
                return_value={
                    "version": 7,
                    "info": {"status": "deployed"},
                    "config": {"images": images},
                },
            ),
            patch.object(rollout.time, "monotonic", side_effect=[20, 80, 90]),
        ):
            transaction.forward(
                ("upgrade",), 7, ("patch",), images, timeout=360
            )
        kube.assert_called_with(
            "rollout",
            "status",
            f"deployment/{ROUTED}",
            "--timeout=195s",
            timeout=205,
        )

    def test_helm_may_finish_during_a_status_read(self):
        job = Future()
        fake = FakeCommands("helm-first")
        deployed = fake.status(7, "deployed", NEW, fake.applied)

        def read_status():
            if job.done():
                return deployed
            job.set_result(b"")
            return fake.previous

        transaction = release.Release("fixture", "fixture", SLOT)
        with (
            patch.object(
                transaction, "status", side_effect=read_status
            ) as status,
            patch.object(rollout.time, "sleep"),
        ):
            transaction.wait_started(job, 7, {record.API: NEW})
        self.assertEqual(2, status.call_count)
