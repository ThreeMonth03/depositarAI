"""Exercise the repository release entry point with fake Helm and kubectl."""

import json
import subprocess
from contextlib import redirect_stderr
from copy import deepcopy
from io import StringIO
from unittest.mock import patch

from depositarai.operations.deployment.refresh import record as refresh_record
from depositarai.operations.deployment.refresh.record import (
    candidate_spec,
)
from depositarai.operations.deployment.release import (
    commands,
)
from depositarai.operations.deployment.release import run as release

from .stand_in_commands import (
    FORMER_SLOT,
    NEW,
    OLD,
    REVISION,
    ROUTED,
    SLOT,
    ReleaseFixture,
    deployment,
    images,
    service,
    settings,
)


class ReleaseTests(ReleaseFixture):
    def test_a_changed_setting_reaches_the_serving_api_and_the_refresh(self):
        def change(fake):
            for row, limit in (
                (fake.live[ROUTED], "20"),
                (fake.applied, "12"),
            ):
                container = commands._api_container(row)
                container["env"].append({"name": "LIMIT", "value": limit})
            container["resources"]["requests"]["memory"] = "3Gi"
            fake.applied["spec"]["strategy"] = {"type": "Recreate"}

        self.change = change
        fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        row = fake.live[ROUTED]
        self.assertEqual("12", settings(row)["LIMIT"])
        self.assertEqual({"type": "Recreate"}, row["spec"]["strategy"])
        requests = commands._api_container(row)["resources"]["requests"]
        self.assertEqual("3Gi", requests["memory"])

        def catalog(row):
            pod = row["spec"]["template"]["spec"]
            return (
                settings(row)["SEARCH_API_BUNDLE_PATH"],
                settings(row)["SEARCH_API_MANIFEST_SHA256"],
                pod["containers"][0]["volumeMounts"],
                pod["volumes"],
            )

        # The API keeps its own catalog, and the user that may read it.
        self.assertEqual(catalog(fake.before), catalog(row))
        self.assertNotEqual(catalog(fake.applied), catalog(row))

        # The next refresh copies the template of the serving API.
        following = {
            "slot": FORMER_SLOT,
            "bundle_id": "2" * 64,
            "manifest": "",
        }
        spec = candidate_spec(deepcopy(row["spec"]), "", following)
        self.assertEqual("12", settings({"spec": spec})["LIMIT"])

    def test_the_way_back_after_a_half_finished_release_isn_t_ok(self):
        def change(fake):
            half = deployment(refresh_record.API, NEW, revision=REVISION)
            fake.current = fake.history[6] = fake.status(
                6, "deployed", NEW, half
            )

        self.change = change
        fake, code, _, err = self.run_release("failed")
        self.assertEqual(release.HALFWAY, code)
        self.assertIn(
            "release_rollback=failed (Helm and the search API had different "
            "versions before this release)",
            err,
        )
        self.assertEqual({OLD}, images(fake.live[ROUTED]))

    def test_no_failure_of_a_half_finished_site_says_what_runs(self):
        for finished in ("Helm", "the search API"):

            def change(fake, finished=finished):
                half = deployment(refresh_record.API, NEW, revision=REVISION)
                if finished == "Helm":
                    fake.current = fake.history[6] = fake.status(
                        6, "deployed", NEW, half
                    )
                else:
                    api = commands._api_container(fake.live[ROUTED])
                    api["image"] = NEW
                fake.add_standby()
                requests = commands._api_container(fake.applied)["resources"]
                requests["requests"]["cpu"] = "3"

            with self.subTest(finished=finished):
                self.change = change
                fake, code, _, err = self.run_release("helm-first")
                self.assertIn("scheduler capacity", err)
                self.assertEqual([], fake.mutations)
                self.assertEqual(release.HALFWAY, code)

    def test_an_unexpected_error_during_the_change_says_that_too(self):
        for error in (BrokenPipeError(), RuntimeError()):
            with (
                self.subTest(error=error),
                patch.object(release, "record", side_effect=error),
            ):
                _, code, _, _ = self.run_release("helm-first")
                self.assertEqual(release.HALFWAY, code)

    def test_route_reads_require_a_service_read_back(self):
        transaction = release.Release("fixture", "fixture", SLOT)
        with self.assertRaisesRegex(
            commands.ReleaseError, "missing Service read-back"
        ):
            transaction.route_selector()
        original = service(SLOT)
        replaced = deepcopy(original)
        replaced["metadata"]["uid"] = "other"
        replies = [json.dumps(row).encode() for row in (original, replaced)]
        with patch.object(transaction, "kube", side_effect=replies):
            transaction.check_route()
            with self.assertRaisesRegex(commands.ReleaseError, "identity"):
                transaction.check_route()

    def test_input_changes_restart_the_edge_except_for_the_live_switch(self):
        transaction = release.Release("fixture", "fixture", SLOT)
        edge = deployment("public-edge", OLD, annotations={})
        volumes = edge["spec"]["template"]["spec"]["volumes"]
        volumes.append({"name": "entry-mode", "configMap": {"name": "mode"}})

        def checksum(version, mode):
            def identity(action, kind, name, *args, **options):
                return f"uid {mode if name == 'mode' else version}".encode()

            with patch.object(transaction, "kube", side_effect=identity):
                return transaction.pin_input_checksums({"public-edge": edge})

        self.assertNotEqual(checksum(1, 1), checksum(2, 1))
        self.assertEqual(checksum(1, 1), checksum(1, 2))

    def test_replacing_an_immutable_input_still_restarts_the_edge(self):
        transaction = release.Release("fixture", "fixture", SLOT)
        edge = deployment("public-edge", OLD, annotations={})
        with patch.object(
            transaction, "kube", return_value=b"uid 1 true"
        ) as lookup:
            rows = {"public-edge": edge}
            original = transaction.pin_input_checksums(rows)
            lookup.return_value = b"uid 2 true"
            self.assertEqual(original, transaction.pin_input_checksums(rows))
            lookup.return_value = b"another 2 true"
            self.assertNotEqual(
                original, transaction.pin_input_checksums(rows)
            )

    def test_only_kubectl_failures_retain_bounded_stderr(self):
        _, code, _, err = self.run_release("both-fail")
        self.assertEqual(1, code)
        self.assertIn("kubectl detail", err)
        self.assertNotIn("helm detail", err)
        self.assertIn("release_helm=failed", err)
        self.assertNotIn("x" * commands.STDERR_LIMIT, err)

    def test_input_lookup_failure_keeps_subprocess_diagnostics_private(self):
        transaction = release.Release("fixture", "fixture", "")
        row = deployment("public-edge", NEW)
        row["spec"]["template"]["spec"]["volumes"] = [
            {"secret": {"secretName": "fixture-tls"}}
        ]
        err = StringIO()
        failed = subprocess.CalledProcessError(
            1,
            ["kubectl", "get", "secret", "fixture-tls"],
            stderr=b"fixture detail",
        )
        with (
            patch.object(subprocess, "run", side_effect=failed),
            redirect_stderr(err),
            self.assertRaisesRegex(
                commands.ReleaseError, "kubectl get failed"
            ),
        ):
            transaction.pin_input_checksums({"public-edge": row})
        self.assertEqual("", err.getvalue())

    def test_passthrough_rejects_helm_transaction_flags(self):
        flags = (
            "--atomic --rollback-on-failure --wait --wait=false "
            "--wait-for-jobs --timeout --timeout=1s --force --force-replace "
            "--reset-values --reuse-values --reset-then-reuse-values "
            "--cleanup-on-fail --history-max --history-max=1"
        )
        for flag in flags.split():
            with self.subTest(flag=flag):
                fake, code, _, err = self.run_release(
                    "helm-first", options=(flag,)
                )
                self.assertEqual(1, code)
                self.assertEqual([], fake.mutations)
                self.assertIn("Helm transaction option", err)

    def test_helm_only_release_refuses_non_seed_service_selector(self):
        for mode in ("helm-first", "rendered-non-seed"):
            with self.subTest(mode=mode):
                fake, code, _, err = self.run_release(mode, slot="")
                self.assertEqual(1, code)
                self.assertEqual([], fake.mutations)
                self.assertIn(
                    "Service selector for a later copy requires a slot", err
                )
