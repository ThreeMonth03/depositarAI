"""Downtime admission and recovery with a synthetic Docker/GPU host."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from dataclasses import replace
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from search.operations import cli, lifecycle, model_integrity, model_volume
from search.operations import state
from search.operations.catalog import access, query
from search.operations.deployment import (
    cutover,
    inference,
    query_verification,
    teardown,
)
from search.operations.deployment.gateway import activation, preparation
from search.operations.deployment.runtime_docker import InferenceError
from search.operations.config import ModelDigests, model_volume_name
from search.operations.shared import persistent_usage, private_io
from search.operations.state import (
    ActivationOutcomeError,
    StateStore,
    locked_state,
)
from tests.unit.catalog.test_access import AccessClient
from tests.unit.catalog.test_projection import INDEX
from tests.unit.deployment.gpu import fixtures
from tests.unit.deployment.release.test_host import routed_release
from tests.unit.deployment.release.test_peer import write as write_record
from tests.unit.deployment.test_teardown import FakeDocker, cache_fixture


REVISION = "a" * 40
PREVIOUS = "b" * 40
OLD_SLOT = "inference-" + "1" * 12
NEW_SLOT = "inference-" + "2" * 12
CATALOG = "depositar-ai-catalog-" + "1" * 12 + "-" + "2" * 12
RELEASE = "depositar-ai-release-" + "1" * 12 + "-" + PREVIOUS[:12]
TARGET_RELEASE = "depositar-ai-release-" + "1" * 12 + "-" + REVISION[:12]
GPU_CONTAINERS = (fixtures.SCOPE, fixtures.PLANNER, fixtures.RERANKER)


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
            "compose.json": {"x-depositar-plan": {}},
            "complete.json": {},
        }
        self.plans = {
            "inference": {"name": "depositar-ai-" + NEW_SLOT},
            "release": {"name": TARGET_RELEASE},
        }
        self.catalog_verify = cutover.cutover_catalog.verify
        self.target = cutover._target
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

    def _planned_stop_with_cache(self, *, fail_cleanup):
        peer, docker = self._routed_daemon()
        self.stop_gateway.side_effect = self.teardown_gateway
        cache = cache_fixture(self, self.config.state_root)
        with locked_state(self.config) as store:
            with state.operation(
                store, "activate-gateway", PREVIOUS
            ) as result:
                result["active_changed"] = True
            names = ["active.json", "gateway", result.receipt]
            budget = persistent_usage.directory_bytes(
                store.fd, names, allocated=True
            ) + persistent_usage.publication_bytes(
                store.fd, state.MAX_BYTES, 0
            )
        unlink = os.unlink

        def fail_cache_unlink(name, **kwargs):
            if name == cache.name:
                raise OSError(errno.EIO, str(cache))
            return unlink(name, **kwargs)

        with (
            patch.object(persistent_usage, "RETIRED_BYTES", budget),
            patch.object(os, "unlink", side_effect=fail_cache_unlink)
            if fail_cleanup
            else ExitStack(),
        ):
            self.assertEqual(
                "passed", self.preflight(docker_runner=docker)["status"]
            )
            stopped = self.planned_stop(docker_runner=docker)
        self.assertEqual("gateway_stopped", stopped["status"])
        self.assertNotIn(peer.gateway_id, docker.containers)
        self.assertEqual(
            "site_offline", self.read(cutover.UPDATE_RECEIPT)["cutover_status"]
        )
        retired = self.config.state_root / stopped["retired"]
        self.assertEqual(
            {"active.json", "gateway", result.receipt, "retired.json"},
            {path.name for path in retired.iterdir()},
        )
        self.assertEqual(fail_cleanup, cache.exists())
        with locked_state(self.config) as store:
            self.assertFalse(state.started_receipts(store))

    def test_planned_stop_fits_retirement_budget_with_verification_cache(self):
        self._planned_stop_with_cache(fail_cleanup=False)

    def test_planned_stop_ignores_verification_cache_unlink_failure(self):
        with self.assertLogs(query_verification.__name__, "WARNING") as logs:
            self._planned_stop_with_cache(fail_cleanup=True)
        self.assertEqual(
            ["query_verification_cache_cleanup_failed"],
            [record.getMessage() for record in logs.records],
        )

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

    def test_denied_read_probe_during_stop_recheck_leaves_gateway_running(
        self,
    ):
        self.context.update(root=self.root, bundle=SimpleNamespace())
        self.context["plan"]["project"] = CATALOG
        catalog = cutover.cutover_catalog
        client = AccessClient(1)
        client.password = "fixture-password"
        client.values.update(
            roles=access.role_definition(INDEX),
            internalusers={"backend_roles": []},
            rolesmapping={
                "users": [access.USER],
                "backend_roles": [],
                "hosts": [],
            },
        )
        path = f"/{INDEX}/_search"
        client.probe_status[("POST", path)] = 401
        projected = {}
        authority = {
            "runtime": {},
            "catalog_identity": {
                "physical_index": INDEX,
                "projection_sha256": cutover.execution.digest_record(
                    projected
                ),
            },
            "credential_sha256": {},
        }
        cutover._target.return_value[0].catalog = authority
        self.preflight()
        self.query_check.side_effect = self.catalog_verify
        gateway = cutover.composition.GATEWAY_PROJECT
        docker = FakeDocker()
        (gateway_id,) = docker.run(gateway, set(), 1)
        with (
            patch.object(catalog, "_leased", return_value=({}, [], {})),
            patch.object(query.connection, "snapshot_peers", return_value={}),
            patch.object(query, "read_authority", return_value=authority),
            patch.object(query, "_authority_client", return_value=client),
            patch.object(
                query,
                "_verify_projection_evidence",
                return_value=(INDEX, projected),
            ),
            patch.object(
                query, "_credentials", return_value=(client.password, {})
            ),
            self.assertRaisesRegex(
                cutover.CutoverError, "^update_preflight_catalog_query$"
            ),
        ):
            self.planned_stop(docker_runner=docker)
        self.stop_gateway.assert_not_called()
        self.assertEqual(self.pointer, self.read("active.json"))
        self.assertEqual("running", docker.containers[gateway_id]["status"])
        self.assertEqual([], docker.removals())
        self.assertEqual({"GET", "POST"}, {call[0] for call in client.calls})
        self.assertEqual(("POST", path), client.calls[-1][:2])
        self.assertEqual(access.USER, client.calls[-1][3]["username"])
        report = self.read(cutover.UPDATE_RECEIPT)
        self.assertEqual("blocked", report["status"])
        self.assertIs(report["active_changed"], False)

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

    def test_rollback_tracks_failed_preparation_and_previous_activation(self):
        self.preflight()
        self.planned_stop()
        with patch.object(
            cutover.CatalogBundle,
            "load",
            return_value=SimpleNamespace(bundle_id="1" * 64, documents=[{}]),
        ):
            lifecycle.restore_update_catalog(self.config)

        host = SimpleNamespace(peer=object(), observe=object())
        candidate = self.read("candidate.json")

        def prepare(_config, _store, _revision, _plan, **_options):
            query_verification.verify(self.context, host)
            return {"status": "gateway_prepared", "active_changed": False}

        def activate(_config, store, _revision, _plan, **_options):
            query_verification.verify(self.context, host)
            store.write("active.json", self.pointer)
            return {
                "status": "gateway_active",
                "active_changed": True,
                "activation_performed": True,
                "confers_runtime_authority": True,
            }

        with (
            patch.object(lifecycle, "revision", return_value=PREVIOUS),
            patch.object(lifecycle, "_candidate", return_value=candidate),
            patch.object(preparation, "prepare_gateway", side_effect=prepare),
            patch.object(activation, "activate_gateway", side_effect=activate),
            patch.object(
                query,
                "verify_authority",
                side_effect=[OSError("query IO"), {}, {}],
            ),
            query_verification.new_deployment(),
        ):
            with self.assertRaisesRegex(OSError, "^query IO$") as failed:
                lifecycle.prepare_gateway(self.config)
            recovering = self.read(cutover.UPDATE_RECEIPT)
            self.assertEqual("recovering", recovering["cutover_status"])
            self.assertEqual(
                "prepare-gateway", recovering["recovery"]["failed_step"]
            )
            lifecycle.prepare_gateway(self.config)
            activated = lifecycle.activate_gateway(self.config)

        outcome = self.read(cutover.UPDATE_RECEIPT)
        self.assertEqual("rolled_back", outcome["cutover_status"])
        self.assertNotIn("recovery", outcome)
        self.assertEqual(self.pointer, self.read("active.json"))
        for evidence, status, check_status in (
            (failed.exception.query_verification, "failed", "failed"),
            (activated["query_verification"], "staged", "verified"),
        ):
            receipt = evidence["receipt"]
            self.assertEqual(PREVIOUS, self.read(receipt)["source_revision"])
            self.assertEqual(status, self.read(receipt)["status"])
            self.assertNotIn("query_verification", self.read(receipt))
            self.assertEqual("full", evidence["checks"][0]["mode"])
            self.assertEqual(check_status, evidence["checks"][0]["status"])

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
