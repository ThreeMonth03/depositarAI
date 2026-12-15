"""Downtime admission and recovery with a synthetic Docker/GPU host."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from dataclasses import replace
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from search.operations import cli, lifecycle, model_integrity, model_volume
from search.operations import config as product_config, state
from search.operations.catalog.client_lease import lease_digest
from search.operations.deployment import (
    composition,
    cutover,
    edge_tls,
    inference,
    teardown,
)
from search.operations.deployment.runtime_docker import InferenceError
from search.operations.config import (
    ModelDigests,
    NativePublicEntry,
    model_volume_name,
)
from search.operations.shared import private_io, source_identity
from search.operations.state import (
    ActivationOutcomeError,
    StateStore,
    locked_state,
)
from tests.unit.deployment.gpu import fixtures
from tests.unit.deployment.release.test_host import routed_release
from tests.unit.deployment.release.test_peer import write as write_record
from tests.unit.deployment.test_composition import catalog
from tests.unit.deployment.test_teardown import FakeDocker


REVISION = "a" * 40
PREVIOUS = "b" * 40
OLD_SLOT = "inference-" + "1" * 12
NEW_SLOT = "inference-" + "2" * 12
CATALOG = "depositar-ai-catalog-" + "1" * 12 + "-" + "2" * 12
RELEASE = "depositar-ai-release-" + "1" * 12 + "-" + PREVIOUS[:12]
TARGET_RELEASE = "depositar-ai-release-" + "1" * 12 + "-" + REVISION[:12]
GPU_CONTAINERS = (fixtures.SCOPE, fixtures.PLANNER, fixtures.RERANKER)


class VmDowntimeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.marker = self.root / cutover.edge_tls_config.VM_MAINTENANCE_FILE
        self.origin = "https://search.example.test"
        self.command = ["synthetic-cutover"]
        self.logging = {
            "Type": "local",
            "Config": {"max-size": "10m", "max-file": "3"},
        }
        self.host = {
            "Runtime": "runc",
            "Privileged": False,
            "ReadonlyRootfs": True,
            "PidsLimit": 32,
            "Memory": 536870912,
            "NanoCpus": 500000000,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "Tmpfs": {
                "/tmp": "rw,nosuid,nodev,noexec,size=16777216,mode=1777"
            },
        }
        self.mounts = [
            {
                "Type": "bind",
                "Source": source,
                "Destination": target,
                "RW": False,
            }
            for source, target in (
                (str(self.root.resolve()), "/run/edge-tls"),
                ("/fixture/abuse.js", "/etc/nginx/abuse.js"),
                ("/fixture/vm-maintenance.js", "/etc/nginx/vm-maintenance.js"),
            )
        ]
        self.docker = self.enterContext(
            patch.object(cutover.runtime_docker, "Docker")
        ).return_value
        self.docker.call.side_effect = self.inspect_listener

    def inspect_listener(self, arguments):
        identifier = "f" * 64
        if arguments[0] == "ps":
            return (identifier + "\n").encode()
        self.assertEqual(
            arguments,
            [
                "container",
                "inspect",
                "--format",
                "[{{json .State.Running}},{{json .Config.Labels}},"
                "{{json .HostConfig}},{{json .Mounts}}]",
                identifier,
            ],
        )
        return json.dumps(
            [
                True,
                {"com.docker.compose.project.working_dir": "/fixture"},
                {**self.host, "LogConfig": self.logging},
                self.mounts,
            ]
        ).encode()

    def vm_cli(self, action, *options):
        argv = [
            "edge_tls.py",
            action,
            "--vm-dir",
            str(self.root),
            *options,
            "--",
            *self.command,
        ]
        error = io.StringIO()
        with patch.object(sys, "argv", argv), redirect_stderr(error):
            result = edge_tls.main()
        return result, error.getvalue().strip()

    def run_downtime(self, restore_at=None):
        cutover.vm_downtime(
            self.root,
            self.origin,
            self.command,
            restore_at=restore_at,
            ca_file=None,
        )

    def test_enters_before_stop_and_reopens_after_verified_startup(self):
        def preflight(origin, ca_file):
            self.assertEqual((origin, ca_file), (self.origin, None))
            self.assertEqual(self.marker.read_text(), "2099-01-01T00:00:00Z\n")

        def cut_over(command, *, check):
            self.assertEqual(command, self.command)
            self.assertTrue(check)
            verifier.assert_called_once()
            self.assertTrue(self.marker.exists())

        with (
            patch.object(
                cutover, "_verify_vm_maintenance", side_effect=preflight
            ) as verifier,
            patch.object(cutover.subprocess, "run", side_effect=cut_over),
        ):
            self.run_downtime("2099-01-01T08:00:00+08:00")
        self.assertFalse(self.marker.exists())

    def test_failed_cutover_keeps_maintenance_until_recovered(self):
        with (
            patch.object(cutover, "_verify_vm_maintenance"),
            patch.object(cutover.subprocess, "run") as run,
        ):
            run.side_effect = subprocess.CalledProcessError(1, self.command)
            with self.assertRaises(subprocess.CalledProcessError):
                self.run_downtime()
            self.assertEqual(self.marker.read_text(), "unknown\n")
            run.side_effect = None
            self.run_downtime()
        self.assertFalse(self.marker.exists())

    def test_unconfirmed_vm_refuses_to_begin_the_outage(self):
        connection = Mock()
        response = connection.getresponse.return_value = MagicMock()
        response.__enter__.return_value = response
        response.status = 503
        response.getheader.return_value = None
        with (
            patch.object(cutover, "HTTPSConnection", return_value=connection),
            patch.object(cutover.subprocess, "run") as run,
            self.assertRaisesRegex(ValueError, "vm_maintenance_not_active"),
        ):
            self.run_downtime()
        run.assert_not_called()
        self.assertTrue(self.marker.exists())

    def test_hot_switch_refuses_each_missing_rotation_option(self):
        for missing in ("max-size", "max-file"):
            with self.subTest(missing=missing):
                value = self.logging["Config"].pop(missing)
                with patch.object(cutover.subprocess, "run") as run:
                    self.assertEqual(
                        self.vm_cli("vm-switch-gateway"),
                        (1, "vm_listener_logging_policy_invalid"),
                    )
                run.assert_not_called()
                self.logging["Config"][missing] = value
        self.assertFalse(self.marker.exists())

    def test_hot_switch_rechecks_listener_before_completing(self):
        def lose_option(command, *, check):
            self.assertEqual(self.docker.call.call_count, 2)
            self.logging["Config"].pop("max-file")

        with patch.object(cutover.subprocess, "run") as run:
            self.assertEqual(self.vm_cli("vm-switch-gateway"), (0, ""))
            run.assert_called_once_with(self.command, check=True)
            self.assertEqual(self.docker.call.call_count, 4)
            self.docker.call.reset_mock()
            run.side_effect = lose_option
            self.assertEqual(
                self.vm_cli("vm-switch-gateway"),
                (1, "vm_listener_logging_policy_invalid"),
            )

    def test_legacy_listener_can_be_retained_or_replaced(self):
        downtime = ("vm-downtime", "--public-origin", self.origin)
        refused = (1, "vm_listener_logging_policy_invalid")
        local = self.logging
        for driver, options in (
            ("json-file", {"max-size": "5m", "max-file": "2"}),
            ("journald", {"tag": "{{.Name}}"}),
        ):
            with (
                self.subTest(driver=driver),
                patch.object(cutover.subprocess, "run") as run,
                patch.object(cutover, "_verify_vm_maintenance"),
            ):
                self.logging = {"Type": driver, "Config": options}
                self.assertEqual(self.vm_cli("vm-switch-gateway"), (0, ""))
                self.assertEqual(self.vm_cli(*downtime), refused)
                self.assertTrue(self.marker.exists())
                self.assertEqual(
                    self.vm_cli(*downtime, "--rollback-to-legacy"), (0, "")
                )
                self.mounts.append({**self.mounts[0], "Destination": "/extra"})
                invalid = (1, "vm_listener_unverified")
                self.assertEqual(self.vm_cli("vm-switch-gateway"), invalid)
                self.assertEqual(
                    self.vm_cli(*downtime, "--rollback-to-legacy"), invalid
                )
                self.mounts.pop()
                run.side_effect = lambda *a, **kw: setattr(
                    self, "logging", local
                )
                self.assertEqual(self.vm_cli(*downtime), (0, ""))
                self.assertFalse(self.marker.exists())


class CutoverTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.config = replace(fixtures.CONFIG, state_root=self.root / "state")
        self.pointer = {
            "schema_version": 1,
            "status": "gateway_active",
            "revision": PREVIOUS,
            "project": cutover.composition.GATEWAY_PROJECT,
            "release_project": RELEASE,
            "bundle_id": "1" * 64,
            "manifest_sha256": "2" * 64,
            "activation_complete_sha256": "3" * 64,
            "active_changed": True,
        }
        self.plan = {
            "project": CATALOG,
            "bundle_path": str(
                self.config.state_root
                / "cache/bundles"
                / ("sha256-" + "1" * 64)
            ),
            "manifest_sha256": "2" * 64,
            "document_count": 1,
            "revision": PREVIOUS,
        }
        with locked_state(self.config, create=True) as store:
            for name, value in (
                ("active.json", self.pointer),
                ("candidate.json", {}),
                ("index-candidate.json", {}),
                ("image-candidate.json", {"revision": REVISION}),
                (
                    "inference-candidate.json",
                    {"project": "depositar-ai-" + OLD_SLOT},
                ),
            ):
                store.write(name, value)
            (store.root / "inference" / OLD_SLOT).mkdir(
                parents=True, mode=0o700
            )
            (store.root / "inference").chmod(0o700)
        self.gpu_rows = [
            fixtures.container(
                proof.container_id, pid=index, gpu_uuids=proof.gpu_uuids
            )
            for index, proof in enumerate(GPU_CONTAINERS, start=101)
        ]
        self.pids = {
            row["Id"]: f"PID\n{row['State']['Pid']}" for row in self.gpu_rows
        }
        catalog_data = (
            self.config.state_root
            / "catalogs"
            / CATALOG.removeprefix("depositar-ai-catalog-")
            / "data"
        )
        catalog_state = catalog_data / "state"
        catalog_state.mkdir(mode=0o700, parents=True)
        self.catalog_lock = catalog_state / "operations.lock"
        self.catalog_lock.touch(mode=0o600)
        self.context = {"plan": {}, "compose": {}, "data": catalog_data}
        release = {
            "lease.json": {"catalog_project": CATALOG},
            "compose.json": {"name": RELEASE, "x-depositar-plan": {}},
            "complete.json": {},
        }
        self.plans = {
            "inference": {"name": "depositar-ai-" + NEW_SLOT},
            "release": {"name": TARGET_RELEASE},
        }
        self.catalog_verify = cutover.cutover_catalog.verify
        self.target = cutover._target
        self.networks = cutover._networks
        self.retiring_bridges = cutover._retiring_bridges
        self.recorded_releases = cutover._recorded_releases
        self.teardown_gateway = teardown.stop_gateway
        for owner, name, value in (
            (lifecycle, "revision", REVISION),
            (lifecycle, "_candidate", {}),
            (
                lifecycle,
                "_index_plan",
                {"project": CATALOG, "data_root": str(catalog_data)},
            ),
            (cutover.execution, "load_context", self.context),
            (cutover.peer, "sealed_plan", self.plan),
            (cutover, "_recorded_releases", [release]),
            (cutover, "_target", (SimpleNamespace(catalog={}), self.plans)),
            (cutover, "_image_checks", {}),
            (cutover.cutover_catalog, "verify", None),
            (cutover, "_retiring_bridges", ()),
            (cutover, "_networks", None),
            (cutover, "_session_plan", None),
            (cutover, "disk_capacity", None),
            (inference, "_recorded_slot_proofs", GPU_CONTAINERS),
        ):
            mocked = stack.enter_context(
                patch.object(owner, name, return_value=value)
            )
            if owner is cutover.cutover_catalog:
                self.query_check = mocked
            if owner is cutover and name == "_image_checks":
                self.image_check = mocked
            if owner is cutover and name == "_networks":
                self.network_check = mocked
        self.stop_gateway = stack.enter_context(
            patch.object(teardown, "stop_gateway", side_effect=self.stop)
        )

    def stop(self, _config, store, *, docker_runner):
        self.assertIsNone(docker_runner)
        os.unlink("active.json", dir_fd=store.fd)
        return {"active_changed": True}

    def read(self, name):
        with locked_state(self.config) as store:
            return store.read(name)

    def gpu_runner(self, *containers):
        return fixtures.FakeRunner(
            [*self.gpu_rows, *containers], pids=self.pids
        )

    def preflight(self, *containers, **options):
        return lifecycle.preflight_update(
            self.config, gpu_runner=self.gpu_runner(*containers), **options
        )

    def planned_stop(self, *containers, **options):
        return lifecycle.stop_gateway(
            self.config,
            for_update=True,
            gpu_runner=self.gpu_runner(*containers),
            **options,
        )

    @staticmethod
    def conflict():
        return fixtures.bind(
            fixtures.container(), "/var/run/docker.sock", "/socket"
        )

    def _enable_compose_preflight(self):
        self.enterContext(patch.object(cutover, "_networks", self.networks))
        self.enterContext(patch.object(cutover.network_pool, "preflight"))
        self.enterContext(
            patch.object(cutover.controller, "_require_no_runtime")
        )

    def _render_compose_plans(self):
        public = Path(
            "/srv/example/deployments/production/search/website"
            "/private/configuration/public-entry"
        )
        generation = public / "generations" / ("a" * 64)
        profile = NativePublicEntry(
            public / "config.json",
            "192.168.50.0/29",
            "https://public.example.test",
            public / "keys/edge",
            generation / "native-gateway-tls",
            "192.168.60.0/29",
        )
        self.config = replace(
            self.config,
            native_public_entry=profile,
            trace_directory=self.root / "traces",
            trace_protected_inputs=(
                profile.config_file,
                profile.edge_secret_file,
                profile.tls_directory,
                generation / "origin-tls",
                generation / "office-client-ca.pem",
                generation / "origin-client-ca.pem",
                generation / "upstream-root-ca.pem",
                generation / "identity-key",
                generation / "quota-key",
                generation / "antibot-state",
            ),
        )
        plan = catalog(self.config, revision=PREVIOUS)
        with patch.object(
            composition.tls, "certificate_serial", return_value="A1"
        ):
            self.plans.update(
                composition.render_composition(
                    self.config,
                    plan,
                    composition.QueryBindingPaths.for_catalog(
                        self.config, plan
                    ),
                    REVISION,
                    uid=1000,
                    gid=1000,
                    inference_source_sha256="6" * 64,
                )
            )

    def test_preflight_accepts_rendered_product_compose_plans(self):
        self._render_compose_plans()
        self._enable_compose_preflight()
        payloads = [
            private_io.canonical(self.plans[role])
            for role in ("release", "gateway", "inference")
        ]
        self.assertGreater(len(payloads[0]), 8 * 1024)
        self.assertGreater(len(payloads[2]), 4 * 1024)
        observed = []

        def runner(argv, **options):
            self.assertEqual(["--file", "-", "config", "--quiet"], argv[-4:])
            result = cutover.image_build._run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-B",
                    "-c",
                    "import hashlib, sys; "
                    "print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())",
                ],
                **options,
            )
            observed.append(result.stdout.strip().decode())
            return result

        report = self.preflight(docker_runner=runner)
        self.assertEqual("passed", report["status"])
        self.assertEqual(
            [hashlib.sha256(payload).hexdigest() for payload in payloads],
            observed,
        )

    def test_oversized_compose_plan_blocks_preflight_before_running_compose(
        self,
    ):
        self._render_compose_plans()
        self._enable_compose_preflight()
        plan = self.plans["release"]
        plan["x-fixture"] = ""
        plan["x-fixture"] = "x" * (
            256 * 1024 + 1 - len(private_io.canonical(plan))
        )
        runner = Mock()
        code = "update_preflight_compose_too_large"
        with self.assertRaisesRegex(
            cutover.CutoverError, f"^{code}$"
        ) as raised:
            self.preflight(docker_runner=runner)
        failure = cli._failure_report(raised.exception, "preflight-update")
        self.assertEqual(code, failure["error_code"])
        runner.assert_not_called()
        receipt = self.read(cutover.UPDATE_RECEIPT)
        self.assertEqual("blocked", receipt["status"])
        self.assertEqual(code, receipt["reason"])
        self.assertEqual(
            {"status": "blocked", "code": code}, receipt["checks"]["networks"]
        )
        self.stop_gateway.assert_not_called()
        self.assertEqual(self.pointer, self.read("active.json"))

    def test_running_conflict_blocks_update_before_stopping_the_gateway(self):
        with self.assertRaisesRegex(
            cutover.CutoverError, "^inference_gpu_ownership_blocked$"
        ):
            self.preflight(self.conflict())
        with self.assertRaisesRegex(
            cutover.CutoverError, "^update_preflight_required$"
        ):
            self.planned_stop()
        self.stop_gateway.assert_not_called()
        self.assertEqual(self.pointer, self.read("active.json"))
        receipt = self.read(cutover.UPDATE_RECEIPT)
        self.assertRegex(receipt["finished_at"], r"Z$")
        self.assertEqual("blocked", receipt["status"])
        self.assertEqual("passed", receipt["checks"]["images"]["status"])
        self.assertEqual(
            {"code": "inference_gpu_ownership_blocked", "status": "blocked"},
            receipt["checks"]["gpu_ownership"],
        )

    def _seal_routed_release(self, peer):
        digest = cutover.execution.digest_record
        route = b"server { listen 8080; }\n"
        prepared = {"status": "gateway_prepared"}
        activation = {
            "status": "gateway_active",
            "revision": peer.lease["revision"],
            "release_project": peer.project,
            "prepared_sha256": digest(prepared),
            "route_sha256": hashlib.sha256(route).hexdigest(),
            "proof": peer.routed_proof,
        }
        release = {
            "project": peer.project,
            "revision": peer.lease["revision"],
            "compose_sha256": digest(peer.compose),
            "lease_sha256": digest(peer.lease),
        }
        slot = peer.project.removeprefix("depositar-ai-")
        with locked_state(self.config) as store:
            for name, value in {
                f"releases/{slot}/started.json": release,
                f"releases/{slot}/complete.json": {
                    **release,
                    **peer.release_proof,
                    "status": "private_release_running",
                },
                f"releases/{slot}/compose.json": peer.compose,
                f"releases/{slot}/lease.json": peer.lease,
                "gateway/intent.json": {"release_project": peer.project},
                "gateway/prepared.json": prepared,
                "gateway/compose.json": peer.gateway_compose,
                "gateway/activation/complete.json": activation,
            }.items():
                write_record(store.fd, name, value)
            with ExitStack() as files:
                parent = private_io.open_child_directory(store.fd, "gateway")
                files.callback(os.close, parent)
                routes = private_io.open_child_directory(
                    parent, "routes", create=True
                )
                files.callback(os.close, routes)
                private_io.write_file(
                    routes, "active.conf", route, max_bytes=16384
                )
            self.pointer.update(
                revision=peer.lease["revision"],
                release_project=peer.project,
                bundle_id=peer.lease["bundle_id"],
                manifest_sha256=peer.lease["manifest_sha256"],
                activation_complete_sha256=digest(activation),
            )
            store.write("active.json", self.pointer, replace=True)

    def _routed_daemon(self):
        peer, rows, networks = routed_release()
        self._seal_routed_release(peer)
        docker = FakeDocker()
        docker.networks = {row["Name"]: row for row in networks}
        docker.containers = {
            row["Id"]: {
                "project": row["Config"]["Labels"][
                    "com.docker.compose.project"
                ],
                "networks": set(row["NetworkSettings"]["Networks"]),
                "status": "running",
            }
            for row in rows
        }
        return peer, docker

    def _seal_legacy_inference(self, peer, docker):
        project = "depositar-ai-" + OLD_SLOT
        network = project + "_inference"
        docker.network(network, project)
        ids = docker.run(project, {network}, 3)
        docker.containers[peer.lease["api_container_id"]]["networks"].add(
            network
        )
        with locked_state(self.config) as store:
            for name, value in {
                "started": {"schema_version": 1, "revision": PREVIOUS},
                "compose": {
                    "name": project,
                    "networks": {"inference": {"name": network}},
                },
                "complete": {
                    "container_ids": dict(
                        zip(cutover.inference_runtime.SERVICES, ids)
                    ),
                    "network_ids": {
                        "inference": docker.networks[network]["Id"]
                    },
                },
            }.items():
                write_record(
                    store.fd, f"inference/{OLD_SLOT}/{name}.json", value
                )
        return set(ids)

    def _update_with_target_image_receipt(self):
        activation = cutover.activation
        source = {"services": {"reranker": {"source_sha256": "4" * 64}}}
        images = {"revision": REVISION}
        for owner, name, options in (
            (cutover, "_target", {"new": self.target}),
            (activation.query, "read_authority", {"return_value": {}}),
            (
                activation.credentials,
                "read_api_key_authority",
                {"return_value": {}},
            ),
            (
                activation.source_bundle,
                "committed_source_plan",
                {"return_value": source},
            ),
            (
                activation.image_evidence,
                "read_completed_images",
                {"return_value": images},
            ),
            (
                cutover.composition.QueryBindingPaths,
                "for_catalog",
                {"return_value": None},
            ),
            (
                cutover.composition,
                "_inference",
                {"return_value": self.plans["inference"]},
            ),
            (
                cutover.composition,
                "render_composition",
                {"return_value": self.plans},
            ),
        ):
            self.enterContext(patch.object(owner, name, **options))
        return images

    def test_replacing_legacy_inference_preflights_then_retires_incumbent(
        self,
    ):
        peer, docker = self._routed_daemon()
        old_ids = self._seal_legacy_inference(peer, docker)
        images = self._update_with_target_image_receipt()
        self.enterContext(
            patch.object(cutover, "_retiring_bridges", self.retiring_bridges)
        )
        self.enterContext(
            patch.object(cutover, "_recorded_releases", self.recorded_releases)
        )
        self.stop_gateway.side_effect = self.teardown_gateway
        networks = docker.containers[next(iter(old_ids))]["networks"]
        (client,) = docker.run("unrelated-client", networks, 1)
        with self.assertRaisesRegex(
            cutover.CutoverError, "^update_preflight_networks$"
        ):
            self.preflight(docker_runner=docker)
        self.assertFalse(docker.removals())
        del docker.containers[client]

        report = self.preflight(docker_runner=docker)
        self.assertEqual("passed", report["status"])
        self.assertEqual(NEW_SLOT, report["target_inference"])
        self.assertIs(self.image_check.call_args.args[3].gpu, images)
        self.assertIsNone(self.image_check.call_args.kwargs["reused_fd"])
        self.assertFalse(docker.removals())

        stopped = self.planned_stop(docker_runner=docker)
        self.assertEqual("gateway_stopped", stopped["status"])
        self.assertEqual(
            {peer.gateway_id}, set(stopped["removed"]["container_ids"])
        )
        release = lifecycle.stop_release(
            self.config,
            slot=peer.project.removeprefix("depositar-ai-"),
            docker_runner=docker,
        )
        self.assertEqual("release_stopped", release["status"])
        inference_stop = lifecycle.stop_inference(
            self.config, slot=OLD_SLOT, docker_runner=docker
        )
        self.assertEqual("inference_stopped", inference_stop["status"])
        self.assertEqual(
            old_ids, set(inference_stop["removed"]["container_ids"])
        )
        self.assertFalse(docker.containers)

    def test_reusing_legacy_inference_still_requires_current_slot_authority(
        self,
    ):
        peer, docker = self._routed_daemon()
        self._seal_legacy_inference(peer, docker)
        self.plans["inference"]["name"] = "depositar-ai-" + OLD_SLOT
        self._update_with_target_image_receipt()
        with self.assertRaisesRegex(
            cutover.CutoverError, "^update_preflight_configuration$"
        ):
            self.preflight(docker_runner=docker)
        self.image_check.assert_not_called()
        self.assertFalse(docker.removals())

    def test_preflight_accepts_single_gateway_with_routed_release_proof(self):
        peer, docker = self._routed_daemon()
        self.plans["inference"]["name"] = "depositar-ai-" + OLD_SLOT
        with (
            patch.object(cutover, "_retiring_bridges", self.retiring_bridges),
            patch.object(
                cutover, "_recorded_releases", self.recorded_releases
            ),
        ):
            report = self.preflight(docker_runner=docker)
            self.assertEqual("passed", report["status"])
            self.assertEqual("passed", report["checks"]["networks"]["status"])
            del docker.containers[peer.release_proof["container_ids"]["web"]]
            with self.assertRaisesRegex(
                cutover.CutoverError, "^update_preflight_networks$"
            ):
                self.preflight(docker_runner=docker)
        self.stop_gateway.assert_not_called()
        self.assertEqual(self.pointer, self.read("active.json"))

    def test_late_gpu_conflict_records_recovery_and_reselects_prior_catalog(
        self,
    ):
        report = self.preflight()
        self.assertEqual("passed", report["status"])
        self.assertEqual(
            {"passed"}, {row["status"] for row in report["checks"].values()}
        )
        self.assertEqual(NEW_SLOT, report["target_inference"])
        self.planned_stop()
        self.stop_gateway.assert_called_once()
        with self.assertRaises(FileNotFoundError):
            self.read("active.json")

        def start(
            config,
            _store,
            _revision,
            *,
            repo_root,
            source_runner,
            docker_runner,
            gpu_runner,
        ):
            self.assertEqual(lifecycle.ROOT, repo_root)
            self.assertIsNone(source_runner)
            self.assertIsNone(docker_runner)
            inference._gpu(config, (), gpu_runner)

        with patch.object(
            inference, "start_private_inference", side_effect=start
        ):
            with self.assertRaisesRegex(
                InferenceError, "^inference_gpu_ownership_blocked$"
            ):
                lifecycle.start_inference(
                    self.config,
                    gpu_runner=fixtures.FakeRunner([self.conflict()]),
                )
        recovery = self.read(cutover.UPDATE_RECEIPT)
        self.assertEqual("recovery_required", recovery["cutover_status"])
        self.assertIs(recovery["active_changed"], True)
        self.assertEqual(PREVIOUS, recovery["previous_revision"])
        self.assertEqual(
            "update_recovery_gpu_ownership_blocked",
            recovery["recovery"]["reason"],
        )
        self.assertEqual(
            "start-inference", recovery["recovery"]["failed_step"]
        )
        self.assertEqual(
            "inspect_and_clear_gpu_ownership_conflict",
            recovery["recovery"]["steps"][0],
        )
        self.assertIn(
            "restart_previous_inference_release_and_gateway",
            recovery["recovery"]["steps"],
        )
        with patch.object(
            cutover.CatalogBundle,
            "load",
            return_value=SimpleNamespace(bundle_id="1" * 64, documents=[{}]),
        ):
            result = lifecycle.restore_update_catalog(self.config)
        self.assertEqual("previous_catalog_selected", result["status"])
        self.assertEqual(self.plan, self.read("index-candidate.json"))
        self.assertEqual("1" * 64, self.read("candidate.json")["bundle_id"])

    def test_late_source_change_records_recovery_without_start_receipt(self):
        self.preflight()
        self.planned_stop()
        with locked_state(self.config) as store:
            previous = state.operation_receipts(store)
        with (
            patch.object(
                lifecycle, "revision", side_effect=[REVISION, PREVIOUS]
            ),
            patch.object(inference, "start_private_inference") as start,
            self.assertRaisesRegex(
                ValueError, "^product_invocation_source_changed$"
            ),
        ):
            lifecycle.start_inference(self.config)
        start.assert_not_called()
        receipt = self.read(cutover.UPDATE_RECEIPT)
        self.assertEqual("recovery_required", receipt["cutover_status"])
        self.assertIs(receipt["active_changed"], True)
        self.assertEqual("start-inference", receipt["recovery"]["failed_step"])
        self.assertEqual(
            "update_recovery_start_failed", receipt["recovery"]["reason"]
        )
        with locked_state(self.config) as store:
            self.assertEqual(previous, state.operation_receipts(store))

    def test_staged_candidate_change_invalidates_a_pass(self):
        self.preflight()
        with locked_state(self.config) as store:
            store.write(
                "image-candidate.json", {"revision": PREVIOUS}, replace=True
            )
        with self.assertRaisesRegex(
            cutover.CutoverError, "^update_preflight_stale$"
        ):
            self.planned_stop()
        self.stop_gateway.assert_not_called()
        self.assertEqual(self.pointer, self.read("active.json"))

    def test_busy_site_refuses_without_touching_gateway_or_receipts(self):
        with locked_state(self.config):
            with self.assertRaisesRegex(
                ValueError, "^product_operation_busy$"
            ):
                self.preflight()
        self.stop_gateway.assert_not_called()
        with self.assertRaises(FileNotFoundError):
            self.read(cutover.UPDATE_RECEIPT)

    def test_changed_target_config_or_compose_rejects_the_receipt(self):
        self.preflight()
        target = replace(self.config, cache_ttl_seconds=123)
        with self.assertRaisesRegex(ValueError, "update_preflight_stale"):
            self.planned_stop(target_config=target)
        self.preflight()
        self.context["compose"]["name"] = "different-catalog"
        with self.assertRaisesRegex(ValueError, "update_preflight_stale"):
            self.planned_stop()
        self.stop_gateway.assert_not_called()
        self.assertEqual(self.pointer, self.read("active.json"))

    def test_retirement_directory_is_checked_before_stop(self):
        for entry in ("invalid", "9998-release"):
            with self.subTest(entry=entry):
                self.preflight()
                with tempfile.TemporaryDirectory() as directory:
                    retired = self.config.state_root / "retired"
                    retired.mkdir(mode=0o700)
                    (retired / entry).symlink_to(directory)
                    try:
                        with self.assertRaisesRegex(
                            ValueError, "update_preflight_retirement"
                        ):
                            self.planned_stop()
                    finally:
                        (retired / entry).unlink()
                        retired.rmdir()
        self.stop_gateway.assert_not_called()
        self.assertEqual(self.pointer, self.read("active.json"))

    def release_stop_fixture(self):
        engine = FakeDocker()
        network = TARGET_RELEASE + "_website"
        engine.network(network, TARGET_RELEASE)
        api, *_ = engine.run(TARGET_RELEASE, {network}, 3)
        slot = TARGET_RELEASE.removeprefix("depositar-ai-")
        lease = {"release_project": TARGET_RELEASE, "api_container_id": api}
        with locked_state(self.config) as store:
            for name, value in {
                "compose.json": {
                    "name": TARGET_RELEASE,
                    "networks": {"website": {"name": network}},
                },
                "lease.json": lease,
                "complete.json": {"lease_sha256": lease_digest(lease)},
            }.items():
                write_record(store.fd, f"releases/{slot}/{name}", value)
        return SimpleNamespace(
            slot=self.config.state_root / "releases" / slot,
            stop=lambda: lifecycle.stop_release(
                self.config, slot=slot, docker_runner=engine
            ),
            archive=self.config.state_root / "retired/0001-release",
            engine=engine,
        )

    def repair_stop_from_guide(self, fixture, *, archive=False):
        guide = (
            Path(__file__).resolve().parents[3] / "docs/guide/operations.md"
        )
        section = guide.read_text(encoding="utf-8").split(
            "#### 復原未完成封存或結束 stop 收據\n", 1
        )[1]
        script = section.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        arguments = ["-", "fixture.json", fixture.slot.name]
        arguments.append(fixture.archive.name if archive else "-")
        with (
            patch.object(
                product_config, "load_config", return_value=self.config
            ),
            patch.object(
                source_identity,
                "require_clean_revision",
                return_value=REVISION,
            ),
            patch.object(sys, "argv", arguments),
        ):
            exec(compile(script, str(guide), "exec"), {})

    def assert_stop_recovered(self, fixture):
        self.assertFalse(fixture.slot.exists())
        self.assertFalse(fixture.engine.containers)
        self.assertFalse(fixture.engine.networks)
        self.assertEqual(self.pointer, self.read("active.json"))
        report = self.preflight()
        self.assertEqual("passed", report["status"])
        self.assertEqual("passed", report["checks"]["retirement"]["status"])
        self.assertEqual("passed", report["checks"]["site_lock"]["status"])

    def assert_started_stop_blocks_recovery(self, fixture):
        status = lifecycle.status(self.config)
        self.assertIn("operation_incomplete", status["recovery_reasons"])
        self.assertIn(
            ("stop-release", "started"),
            [
                (row["operation"], row["status"])
                for row in status["operations"]
            ],
        )
        with self.assertRaisesRegex(
            ValueError, "^product_operation_recovery_required$"
        ):
            fixture.stop()
        with self.assertRaisesRegex(
            ValueError, "^runtime_recovery_operation_started$"
        ):
            lifecycle.recover_runtime(self.config)
        with self.assertRaisesRegex(
            ValueError, "^product_operation_recovery_required$"
        ):
            self.preflight()

    def assert_archive_entry_or_slot_rename_disk_full(self, operation):
        fixture = self.release_stop_fixture()
        open_directory = private_io.open_child_directory
        rename = os.rename

        def open_entry(parent, name, **options):
            fd = open_directory(parent, name, **options)
            if operation == "open" and name == fixture.archive.name:
                os.close(fd)
                raise OSError(errno.ENOSPC, "fixture disk full")
            return fd

        def move_entry(source, destination, **options):
            if operation == "rename" and source == fixture.slot.name:
                raise OSError(errno.ENOSPC, "fixture disk full")
            return rename(source, destination, **options)

        with (
            patch.object(private_io, "open_child_directory", open_entry),
            patch.object(os, "rename", move_entry),
            self.assertRaisesRegex(
                teardown.TeardownError, "^teardown_failed$"
            ),
        ):
            fixture.stop()
        self.assertTrue(fixture.slot.is_dir())
        self.assertEqual([], list(fixture.archive.iterdir()))
        self.assert_unsealed_archive_recovered(fixture)

    def test_archive_entry_open_disk_full(self):
        self.assert_archive_entry_or_slot_rename_disk_full("open")

    def test_archive_slot_rename_disk_full(self):
        self.assert_archive_entry_or_slot_rename_disk_full("rename")

    def assert_unsealed_archive_recovered(self, fixture):
        with self.assertRaisesRegex(
            ValueError, "^update_preflight_retirement$"
        ):
            self.preflight()
        self.repair_stop_from_guide(fixture, archive=True)
        self.assertEqual("release_stopped", fixture.stop()["status"])
        self.assert_stop_recovered(fixture)

    def test_seal_publication_disk_full(self):
        fixture = self.release_stop_fixture()
        candidate = {"project": TARGET_RELEASE}
        standby = {"release_project": TARGET_RELEASE, "revision": REVISION}
        with locked_state(self.config) as store:
            store.write("release-candidate.json", candidate)
            write_record(store.fd, "gateway-standby/intent.json", standby)
        publish = private_io.write_file

        def write(parent, name, encoded, **options):
            if name == "retired.json":
                raise OSError(errno.ENOSPC, "fixture disk full")
            return publish(parent, name, encoded, **options)

        with (
            patch.object(private_io, "write_file", write),
            self.assertRaisesRegex(
                teardown.TeardownError, "^teardown_failed$"
            ),
        ):
            fixture.stop()
        self.assertTrue((fixture.archive / fixture.slot.name).is_dir())
        with self.assertRaisesRegex(
            teardown.TeardownError, "^teardown_release_unknown$"
        ):
            fixture.stop()
        with self.assertRaisesRegex(
            ValueError, "^update_preflight_retirement$"
        ):
            self.preflight()
        self.repair_stop_from_guide(fixture, archive=True)
        self.assertEqual(candidate, self.read("release-candidate.json"))
        restored = self.config.state_root / "gateway-standby/intent.json"
        self.assertEqual(standby, json.loads(restored.read_bytes()))
        self.assertEqual("release_stopped", fixture.stop()["status"])
        self.assert_stop_recovered(fixture)

    def test_stop_outcome_disk_full(self):
        fixture = self.release_stop_fixture()
        original = StateStore.write

        def write(store, name, value, **options):
            if (
                value.get("operation") == "stop-release"
                and value["status"] == "staged"
            ):
                raise OSError(errno.ENOSPC, "fixture disk full")
            return original(store, name, value, **options)

        with (
            patch.object(StateStore, "write", write),
            self.assertRaises(OSError),
        ):
            fixture.stop()
        seal = fixture.archive / "retired.json"
        before = seal.read_bytes()
        self.assert_started_stop_blocks_recovery(fixture)
        self.repair_stop_from_guide(fixture)
        self.assertEqual(before, seal.read_bytes())
        self.assert_stop_recovered(fixture)

    def test_killed_after_container_removal(self):
        fixture = self.release_stop_fixture()

        def remove(docker, argv, **options):
            result = original(docker, argv, **options)
            if argv[5:7] == ["rm", "--force"]:
                raise KeyboardInterrupt  # Bypass the stop's failure receipt.
            return result

        original = FakeDocker.__call__
        with (
            patch.object(FakeDocker, "__call__", remove),
            self.assertRaises(KeyboardInterrupt),
        ):
            fixture.stop()
        self.assertEqual(2, len(fixture.engine.containers))
        self.assert_started_stop_blocks_recovery(fixture)
        self.repair_stop_from_guide(fixture)
        self.assertEqual("release_stopped", fixture.stop()["status"])
        self.assert_stop_recovered(fixture)

    def assert_killed_at_seal(self, stage):
        fixture = self.release_stop_fixture()
        publish, fsync, unlink = private_io.write_file, os.fsync, os.unlink
        killed = False

        def interrupt():
            nonlocal killed
            killed = True
            raise KeyboardInterrupt

        def sync(fd):
            regular = stat.S_ISREG(os.fstat(fd).st_mode)
            if (regular and stage == "before") or not regular:
                interrupt()
            fsync(fd)
            if stage == "after":
                interrupt()

        def remove(name, **options):
            # SIGKILL would skip the writer's finally block.
            if killed:
                return
            if stage == "link":
                interrupt()
            unlink(name, **options)

        def write(parent, name, encoded, **options):
            with ExitStack() as changes:
                if name == "retired.json":
                    changes.enter_context(patch.object(os, "fsync", sync))
                    changes.enter_context(patch.object(os, "unlink", remove))
                return publish(parent, name, encoded, **options)

        with (
            patch.object(private_io, "write_file", write),
            self.assertRaises(KeyboardInterrupt),
        ):
            fixture.stop()
        self.recover_killed_seal(fixture, stage)

    def recover_killed_seal(self, fixture, stage):
        self.assert_started_stop_blocks_recovery(fixture)
        if stage == "directory":
            self.assertTrue((fixture.archive / "retired.json").is_file())
            subprocess.run(["sync", "-f", "--", fixture.archive], check=True)
            self.repair_stop_from_guide(fixture)
        else:
            self.assertTrue(list(fixture.archive.glob(".record-*")))
            self.repair_stop_from_guide(fixture, archive=True)
            self.assertEqual("release_stopped", fixture.stop()["status"])
        self.assert_stop_recovered(fixture)

    def test_killed_before_seal_file_sync(self):
        self.assert_killed_at_seal("before")

    def test_killed_after_seal_file_sync(self):
        self.assert_killed_at_seal("after")

    def test_killed_after_seal_link(self):
        self.assert_killed_at_seal("link")

    def test_killed_before_seal_directory_sync(self):
        self.assert_killed_at_seal("directory")

    def test_lease_replaced_at_slot_rename(self):
        fixture = self.release_stop_fixture()
        original = os.rename
        lease_path = fixture.slot / "lease.json"
        replacement = json.loads(lease_path.read_bytes())
        replacement["api_container_id"] = "f" * 64

        def rename(source, destination, **options):
            if source == fixture.slot.name:
                lease_path.write_text(
                    json.dumps(replacement), encoding="utf-8"
                )
            return original(source, destination, **options)

        with patch.object(os, "rename", rename):
            self.assertEqual("release_stopped", fixture.stop()["status"])
        archived = fixture.archive / fixture.slot.name
        lease = json.loads((archived / "lease.json").read_bytes())
        complete = json.loads((archived / "complete.json").read_bytes())
        self.assertEqual(replacement, lease)
        self.assertNotEqual(complete["lease_sha256"], lease_digest(lease))
        self.assert_stop_recovered(fixture)

    def test_live_catalog_query_failure_stops_the_cutover_before_gpu_check(
        self,
    ):
        self.query_check.side_effect = RuntimeError("query denied")
        with patch.object(cutover, "_ownership") as snapshot:
            with self.assertRaisesRegex(
                ValueError, "update_preflight_catalog_query"
            ):
                self.preflight()
        snapshot.assert_not_called()
        self.stop_gateway.assert_not_called()
        self.assertEqual(self.pointer, self.read("active.json"))

    def test_catalog_observation_feeds_live_query_verifier(self):
        catalog = cutover.cutover_catalog
        authority = {"runtime": {"container_ids": {"ollama-embedding": "cpu"}}}
        plan = {"project": CATALOG}
        context = {"plan": plan}
        snapshot = ({"network_id": "net"}, [], {})
        calls = []

        def verify(current, *, observe_runtime, deadline):
            self.assertIs(context, current)
            self.assertEqual(123, deadline)
            calls.append(observe_runtime(current))
            return authority

        with (
            patch.object(catalog.query, "verify_preflight", verify),
            patch.object(catalog, "runtime_inventory"),
            patch.object(
                catalog.execution, "inspect_runtime", return_value=snapshot
            ) as inspect_runtime,
        ):
            # Exercise the real implementation behind the lifecycle fixture.
            result = self.catalog_verify(
                context, None, [], authority, {}, deadline=123
            )
        self.assertEqual("cpu", result)
        self.assertEqual([snapshot], calls)
        inspect_runtime.assert_called_once_with(
            context, {}, include_snapshot=True
        )

    def test_final_rechecks_refuse_new_gpu_and_network_conflicts(self):
        self.preflight()
        with self.assertRaisesRegex(
            ValueError, "inference_gpu_ownership_blocked"
        ):
            self.planned_stop(self.conflict())
        self.preflight()
        self.network_check.side_effect = [None, ValueError("new route")]
        with self.assertRaisesRegex(ValueError, "update_preflight_networks"):
            self.planned_stop()
        self.stop_gateway.assert_not_called()
        self.assertEqual(self.pointer, self.read("active.json"))

    def test_final_recheck_rejects_replaced_catalog_lock(self):
        self.preflight()

        def replace_lock():
            self.catalog_lock.rename(self.catalog_lock.with_suffix(".old"))
            self.catalog_lock.touch(mode=0o600)

        with patch.object(
            cutover, "_ownership", side_effect=[None, None]
        ) as gpu:

            def race(*args):
                if gpu.call_count == 2:
                    replace_lock()

            gpu.side_effect = race
            with self.assertRaisesRegex(
                ValueError, "update_preflight_site_lock"
            ):
                self.planned_stop()
        self.stop_gateway.assert_not_called()
        self.assertEqual(self.pointer, self.read("active.json"))

    def test_model_preparation_and_snapshot_share_both_locks(self):
        digests = ModelDigests(*(["1" * 64] * 3))
        target = replace(
            self.config,
            model_volume=model_volume_name(digests),
            model_digests=digests,
        )
        events = []

        def event(name):
            events.append(name)
            with self.assertRaisesRegex(ValueError, "product_operation_busy"):
                with locked_state(self.config):
                    self.fail("product lock was released")
            with self.assertRaises(BlockingIOError):
                with cutover.execution.operation_lock(self.context):
                    self.fail("catalog lock was released")

        def probe(*args, **options):
            event("prepare")
            return {}

        def inspect(config, _target, _runtime, catalog_model):
            self.assertEqual(self.config, config)
            self.assertEqual((None, target.model_volume), catalog_model)
            event("gpu")

        def stop(*args, **options):
            event("stop")
            return self.stop(*args, **options)

        with (
            patch.object(model_integrity, "verify_model_digests"),
            patch.object(cutover, "_ownership", side_effect=inspect),
        ):
            self.image_check.side_effect = probe
            self.stop_gateway.side_effect = stop
            self.preflight(target_config=target)
            self.planned_stop(target_config=target)
        self.assertEqual(
            ["prepare", "gpu", "prepare", "gpu", "gpu", "stop"], events
        )

    def test_helper_cleanup_failure_is_recorded_without_a_gpu_snapshot(self):
        error = model_integrity.ModelIntegrityError(
            model_volume.CLEANUP_FAILED
        )
        error.helper_name = "depositar-model-helper-" + "a" * 32
        self.image_check.side_effect = error
        with patch.object(cutover, "_ownership") as snapshot:
            with self.assertRaisesRegex(
                ValueError, model_volume.CLEANUP_FAILED
            ):
                self.preflight()
        snapshot.assert_not_called()
        report = self.read(cutover.UPDATE_RECEIPT)
        self.assertEqual(error.helper_name, report["recovery"]["helper"])
        self.assertEqual(
            list(model_volume.CLEANUP_STEPS), report["recovery"]["steps"]
        )

    def test_model_migration_and_rollback_stage_under_the_incumbent_marker(
        self,
    ):
        digests = ModelDigests(*(["1" * 64] * 3))
        volume = replace(
            self.config,
            model_volume=model_volume_name(digests),
            model_digests=digests,
        )
        legacy = self.read("product.json")
        with (
            patch.object(model_volume, "admit", return_value={}),
            patch.object(state, "verify_model_digests"),
        ):
            with state.staging_state(volume, self.config) as store:
                self.assertEqual(legacy, store.read("product.json"))
            state.migrate_model_state(self.config, volume)
            with state.staging_state(self.config, volume) as store:
                migrated = store.read("product.json")
                self.assertNotEqual(legacy, migrated)
                self.assertEqual(
                    (self.config, digests),
                    state.update_model_configs(store, volume, self.config),
                )
            state.migrate_model_state(self.config)
        self.assertEqual(legacy, self.read("product.json"))

    def test_failed_post_stop_steps_record_recovery_order(self):
        self.preflight()
        self.planned_stop()
        for step, owner, action, run in (
            (
                "stop-release",
                teardown,
                "stop_release",
                lambda: lifecycle.stop_release(self.config, slot="fixture"),
            ),
            (
                "stop-inference",
                teardown,
                "stop_inference",
                lambda: lifecycle.stop_inference(self.config, slot=OLD_SLOT),
            ),
            (
                "migrate-model-state",
                state,
                "_migration_plan",
                lambda: state.migrate_model_state(self.config, self.config),
            ),
            (
                "restore-update-catalog",
                cutover,
                "restore_catalog",
                lambda: lifecycle.restore_update_catalog(self.config),
            ),
        ):
            with self.subTest(step=step):
                with (
                    patch.object(
                        owner, action, side_effect=ValueError("private")
                    ),
                    self.assertRaisesRegex(ValueError, "^private$"),
                ):
                    run()
                receipt = self.read(cutover.UPDATE_RECEIPT)
                self.assertEqual(step, receipt["recovery"]["failed_step"])
                self.assertTrue(receipt["active_changed"])
                self.assertEqual(
                    "restore_previous_catalog_selection",
                    receipt["recovery"]["steps"][3],
                )

    @staticmethod
    def fail_outcome_write(status):
        original = StateStore.write

        def write(store, name, value, **options):
            if (
                name == cutover.UPDATE_RECEIPT
                and value.get("cutover_status") == status
            ):
                raise OSError("receipt storage failure")
            return original(store, name, value, **options)

        return patch.object(StateStore, "write", write)

    def _stop_with_failed_outcome_write(self):
        self.preflight()
        with (
            self.fail_outcome_write("site_offline"),
            self.assertRaises(ActivationOutcomeError) as stopped,
        ):
            self.planned_stop()
        return cli._failure_report(stopped.exception, "stop-gateway")

    def test_failed_stop_outcome_write_can_resume_from_stopping_receipt(self):
        report = self._stop_with_failed_outcome_write()
        self.assertIs(report["active_changed"], True)
        self.assertIs(report["activation_performed"], False)
        self.assertEqual("recovery_required", report["status"])
        self.assertEqual(
            "stopping", self.read(cutover.UPDATE_RECEIPT)["cutover_status"]
        )
        with patch.object(
            cutover.CatalogBundle,
            "load",
            return_value=SimpleNamespace(bundle_id="1" * 64, documents=[{}]),
        ):
            result = lifecycle.restore_update_catalog(self.config)
        self.assertEqual("previous_catalog_selected", result["status"])
        self.assertEqual(self.plan, self.read("index-candidate.json"))
        recovering = self.read(cutover.UPDATE_RECEIPT)
        self.assertEqual("recovering", recovering["cutover_status"])
        self.assertIs(recovering["active_changed"], True)

    def test_stopping_recovery_requires_offline_state_and_the_matching_stop(
        self,
    ):
        with locked_state(self.config) as store:
            with state.operation(store, "stop-gateway", REVISION) as previous:
                previous["active_changed"] = True
        self._stop_with_failed_outcome_write()
        with locked_state(self.config) as store:
            store.write("active.json", self.pointer)
        with patch.object(cutover.CatalogBundle, "load") as bundle:
            with self.assertRaisesRegex(
                cutover.CutoverError, "^update_recovery_catalog_unverified$"
            ):
                lifecycle.restore_update_catalog(self.config)
            with locked_state(self.config) as store:
                receipt = store.read(cutover.UPDATE_RECEIPT)
                os.unlink("active.json", dir_fd=store.fd)
                os.unlink(receipt["stop_receipt"], dir_fd=store.fd)
            with self.assertRaisesRegex(
                cutover.CutoverError, "^update_recovery_catalog_unverified$"
            ):
                lifecycle.restore_update_catalog(self.config)
            bundle.assert_not_called()
        self.assertEqual({}, self.read("index-candidate.json"))

    def test_failed_activation_outcome_write_reports_the_pointer_change(self):
        self.preflight()
        self.planned_stop()
        with locked_state(self.config) as store:
            with (
                self.fail_outcome_write("complete"),
                self.assertRaises(ActivationOutcomeError) as activated,
                cutover.track_step(
                    store, "activate-gateway", revision=REVISION
                ),
            ):
                store.write("active.json", self.pointer)
        report = cli._failure_report(activated.exception, "activate-gateway")
        self.assertIs(report["active_changed"], True)
        self.assertIs(report["activation_performed"], True)

    def test_unconfirmed_activation_keeps_recorded_stop_change(self):
        self.preflight()
        self.planned_stop()
        with (
            locked_state(self.config) as store,
            self.assertRaises(ActivationOutcomeError) as failure,
            cutover.track_step(store, "activate-gateway", revision=REVISION),
            state.operation(store, "activate-gateway", REVISION),
        ):
            store._activation_changed = None
            raise OSError("pointer storage failure")
        receipt = self.read(cutover.UPDATE_RECEIPT)
        self.assertEqual("recovery_required", receipt["cutover_status"])
        self.assertIs(receipt["active_changed"], True)
        report = cli._failure_report(failure.exception, "activate-gateway")
        self.assertIsNone(report["active_changed"])
        self.assertIsNone(report["activation_performed"])

    def test_failed_recovery_receipt_does_not_claim_start_inference_activated(
        self,
    ):
        self.preflight()
        self.planned_stop()
        errors = io.StringIO()
        with (
            self.fail_outcome_write("recovery_required"),
            patch(
                "search.operations.config.load_config",
                return_value=self.config,
            ),
            patch.object(
                inference,
                "start_private_inference",
                side_effect=InferenceError("inference_gpu_ownership_blocked"),
            ),
            redirect_stdout(io.StringIO()),
            redirect_stderr(errors),
        ):
            result = cli.main(["--config", "product.json", "start-inference"])
        self.assertEqual(1, result)
        with self.assertRaises(FileNotFoundError):
            self.read("active.json")
        receipt = self.read(cutover.UPDATE_RECEIPT)
        self.assertEqual("site_offline", receipt["cutover_status"])
        self.assertIs(receipt["active_changed"], True)
        report = json.loads(errors.getvalue())
        self.assertIs(report["active_changed"], False)
        self.assertIs(report["activation_performed"], False)
        self.assertEqual(
            "inference_gpu_ownership_blocked", report["error_code"]
        )

    def test_emergency_stop_bypasses_preflight(self):
        lifecycle.stop_gateway(self.config)
        self.stop_gateway.assert_called_once()
        self.query_check.assert_not_called()

    def test_bridge_retirement_uses_sealed_network_ids(self):
        compose = {
            "name": "fixture",
            "networks": {
                "inference": {"name": "fixture_inference"},
                "external": {"name": "fixture_shared", "external": True},
            },
        }
        proof = {
            "container_ids": {"reranker": "a" * 64},
            "network_ids": {"inference": "b" * 64},
        }
        inventory = (["a" * 64], [("fixture_inference", "b" * 64)])
        with patch.object(
            teardown, "removal_inventory", return_value=inventory
        ):
            self.assertEqual(
                inventory, cutover._removal(None, compose, proof, 1, ())
            )
            proof["network_ids"]["inference"] = "c" * 64
            with self.assertRaisesRegex(
                cutover.CutoverError, "update_preflight_networks"
            ):
                cutover._removal(None, compose, proof, 1, ())
