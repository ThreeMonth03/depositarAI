"""Stop commands remove only recorded, unrouted resources and keep records."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from search.operations import lifecycle, local_status, state
from search.operations.config import GPUConfig, ProductConfig
from search.operations.deployment import (
    composition,
    query_verification,
    session_store,
    teardown,
)
from search.operations.shared import persistent_usage, private_io
from search.operations.state import locked_state

REVISION = "a" * 40
RELEASE = "release-" + "1" * 12 + "-" + "2" * 12
OTHER_RELEASE = "release-" + "1" * 12 + "-" + "3" * 12
INFERENCE = "inference-" + "4" * 12
CATALOG_NETWORK = "depositar-ai-catalog-x_search_backend"
GATEWAY = composition.GATEWAY_PROJECT
PREFIX = 5  # docker --host HOST --config DIRECTORY


def container(number):
    return f"{number:064x}"


def cache_fixture(test, root):
    runtime = test.enterContext(tempfile.TemporaryDirectory(dir="/dev/shm"))
    test.enterContext(patch.dict(os.environ, XDG_RUNTIME_DIR=runtime))
    cache = query_verification.cache_directory(root)
    cache.mkdir(mode=0o700)
    path = cache / query_verification.CACHE_FILE
    path.write_text("{}")
    path.chmod(0o600)
    return path


class FakeDocker:
    """A minimal daemon for the inventory, inspect and remove commands."""

    def __init__(self):
        self.containers, self.networks, self.calls = {}, {}, []
        self.serial = 1000
        self.stop_error = None

    def network(self, name, project):
        self.serial += 1
        self.networks[name] = {
            "Name": name,
            "Id": f"{self.serial:064x}",
            "Labels": {"com.docker.compose.project": project},
        }

    def run(self, project, networks, count):
        ids = []
        for _ in range(count):
            self.serial += 1
            identifier = container(self.serial)
            self.containers[identifier] = {
                "project": project,
                "networks": set(networks),
                "status": "running",
            }
            ids.append(identifier)
        return ids

    def _network(self, reference):
        for row in self.networks.values():
            if reference in {row["Name"], row["Id"]}:
                return row
        return None

    def _ps(self, arguments):
        rows = sorted(self.containers.items())
        if arguments[-1].startswith("network="):
            references = {
                value[8:]
                for value in arguments
                if value.startswith("network=")
            }
            matching = (
                identifier
                for identifier, row in rows
                if references & row["networks"]
                and ("--all" in arguments or row["status"] == "running")
            )
        else:
            project = arguments[-1].split("=", 2)[2]
            matching = (
                identifier
                for identifier, row in rows
                if row["project"] == project
            )
        return "".join(identifier + "\n" for identifier in matching).encode()

    def __call__(self, argv, *, timeout, environment, input_bytes=None):
        arguments = argv[PREFIX:]
        self.calls.append(arguments)
        output = b""
        if arguments[0] == "ps":
            output = self._ps(arguments)
        elif arguments[:2] == ["network", "ls"]:
            prefix = arguments[-1].removeprefix("name=")
            output = "".join(
                json.dumps({"Name": name}) + "\n"
                for name in sorted(self.networks)
                if prefix in name
            ).encode()
        elif arguments[:2] == ["network", "inspect"]:
            row = self._network(arguments[2])
            attached = {
                identifier: {}
                for identifier, value in self.containers.items()
                if row is not None
                and row["Name"] in value["networks"]
                and value["status"] == "running"
            }
            output = json.dumps(
                [] if row is None else [{**row, "Containers": attached}]
            ).encode()
        elif arguments[:2] == ["rm", "--force"]:
            self.containers.pop(arguments[2])
        elif arguments[0] == "stop":
            if self.stop_error is not None:
                raise self.stop_error
        elif arguments[:2] == ["network", "rm"]:
            row = self._network(arguments[2])
            del self.networks[row["Name"]]
        else:
            raise AssertionError(arguments)
        return subprocess.CompletedProcess(argv, 0, output, b"")

    def removals(self):
        return [call for call in self.calls if "rm" in call[:2]]


class TeardownTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="depositar-teardown-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.config = ProductConfig(
            2,
            root / "product",
            root / "api-models",
            root / "embedding-models",
            root / "reranker-models",
            GPUConfig("GPU-a", ("GPU-b", "GPU-c"), "GPU-d"),
        )
        with locked_state(self.config, create=True):
            pass
        self.docker = FakeDocker()
        self.addCleanup(patch.stopall)
        patch.object(lifecycle, "revision", return_value=REVISION).start()

    # State helpers -------------------------------------------------------

    def write_slot(self, parent, slot, compose):
        with locked_state(self.config) as store:
            parent_fd = private_io.open_child_directory(
                store.fd, parent, create=parent not in os.listdir(store.fd)
            )
            try:
                slot_fd = private_io.open_child_directory(
                    parent_fd, slot, create=True
                )
                private_io.write_json(
                    slot_fd, "compose.json", compose, max_bytes=1 << 20
                )
                os.close(slot_fd)
            finally:
                os.close(parent_fd)

    def release(self, slot=RELEASE, *, sessions=False):
        project = "depositar-ai-" + slot
        website = project + "_website"
        networks = {
            "catalog": {"external": True, "name": CATALOG_NETWORK},
            "website": {"internal": True, "name": website},
        }
        if sessions:
            networks["sessions"] = {
                "external": True,
                "name": session_store.NETWORK,
            }
        self.write_slot(
            "releases",
            slot,
            {
                "name": project,
                "networks": networks,
            },
        )
        self.docker.network(website, project)
        ids = self.docker.run(project, {website, CATALOG_NETWORK}, 3)
        if sessions:
            self.docker.containers[ids[0]]["networks"].add(
                session_store.NETWORK
            )
        return project, website, ids

    def inference(self):
        project = "depositar-ai-" + INFERENCE
        names = {project + "_inference", project + "_ranking"}
        self.write_slot(
            "inference",
            INFERENCE,
            {
                "name": project,
                "networks": {
                    name.rsplit("_", 1)[1]: {"name": name} for name in names
                },
            },
        )
        for name in names:
            self.docker.network(name, project)
        self.docker.run(project, names, 3)
        return project, names

    def gateway(self, release_project):
        ingress = GATEWAY + "_ingress"
        self.docker.network(ingress, GATEWAY)
        website = release_project + "_website"
        self.docker.run(GATEWAY, {ingress, website}, 1)
        with locked_state(self.config) as store:
            gateway = private_io.open_child_directory(
                store.fd, "gateway", create=True
            )
            private_io.write_json(
                gateway,
                "intent.json",
                {"release_project": release_project},
                max_bytes=1 << 20,
            )
            os.close(gateway)
            pointer = {
                "schema_version": 1,
                "status": "gateway_active",
                "revision": REVISION,
                "project": GATEWAY,
                "release_project": release_project,
                "bundle_id": "b" * 64,
                "manifest_sha256": "c" * 64,
                "activation_complete_sha256": "d" * 64,
                "active_changed": True,
            }
            store.write("active.json", pointer)
            self.receipt(
                store,
                "1",
                "activate-gateway",
                "staged",
                active_changed=True,
                bundle_id="b" * 64,
                manifest_sha256="c" * 64,
            )

    def standby(self, release_project, *, previous=False):
        """Record the standby binding prepared for a release, or the binding
        a switch left behind for the release it routed before."""
        with locked_state(self.config) as store:
            standby = private_io.open_child_directory(
                store.fd, "gateway-standby", create=True
            )
            private_io.write_json(
                standby,
                "intent.json",
                {"release_project": release_project, "revision": REVISION},
                max_bytes=1 << 20,
            )
            if previous:
                private_io.write_json(
                    standby,
                    "previous.json",
                    {"release_project": release_project},
                    max_bytes=1 << 20,
                )
            os.close(standby)

    def receipt(self, store, number, name, status, **fields):
        value = {
            "schema_version": 1,
            "operation": name,
            "source_revision": REVISION,
            "status": status,
            "active_changed": False,
            **fields,
        }
        store.write("op-" + number * 32 + ".json", value)

    def names(self, *parts):
        path = self.config.state_root.joinpath(*parts)
        return sorted(os.listdir(path)) if path.exists() else []

    def stop(self, action, **options):
        return getattr(lifecycle, action)(
            self.config, docker_runner=self.docker, **options
        )

    def refused(self, code, action, **options):
        with self.assertRaises(teardown.TeardownError) as raised:
            self.stop(action, **options)
        self.assertEqual(("teardown_" + code,), raised.exception.args)

    # Releases --------------------------------------------------------------

    def test_stopping_the_last_release_leaves_product_session_store(self):
        self.docker.network(session_store.NETWORK, session_store.PROJECT)
        redis = self.docker.run(
            session_store.PROJECT, {session_store.NETWORK}, 1
        )
        self.release(sessions=True)
        self.stop("stop_release", slot=RELEASE)
        self.assertEqual(list(self.docker.containers), redis)
        self.assertEqual(list(self.docker.networks), [session_store.NETWORK])

    def test_release_stop_removes_only_its_own_runtime_and_retires_records(
        self,
    ):
        project, website, ids = self.release()
        _, _, other_ids = self.release(OTHER_RELEASE)
        with locked_state(self.config) as store:
            store.write("release-candidate.json", {"project": project})
        report = self.stop("stop_release", slot=RELEASE)
        self.assertEqual("release_stopped", report["status"])
        self.assertEqual(sorted(ids), report["removed"]["container_ids"])
        self.assertEqual(1, len(report["removed"]["network_ids"]))
        self.assertNotIn(website, self.docker.networks)
        self.assertEqual(
            set(other_ids), set(self.docker.containers)
        )  # The other release keeps running.
        self.assertEqual([OTHER_RELEASE], self.names("releases"))
        self.assertEqual(["0001-release"], self.names("retired"))
        self.assertEqual(
            [RELEASE, "release-candidate.json", "retired.json"],
            self.names("retired", "0001-release"),
        )
        self.assertNotIn("release-candidate.json", self.names())
        receipt = lifecycle.status(self.config)["operations"][-1]
        self.assertEqual(
            ("stop-release", "staged", False),
            (
                receipt["operation"],
                receipt["status"],
                receipt["active_changed"],
            ),
        )
        retired = json.loads(
            (
                self.config.state_root / "retired/0001-release/retired.json"
            ).read_text()
        )
        self.assertEqual("release", retired["kind"])
        self.assertEqual(report["removed"], retired["removed"])

    def test_routed_release_is_refused_before_any_docker_call(self):
        project, _, _ = self.release()
        self.gateway(project)
        self.refused("release_routed", "stop_release", slot=RELEASE)
        self.assertEqual([], self.docker.calls)
        self.assertEqual([RELEASE], self.names("releases"))

    def test_stopped_research_container_keeps_release_bridge(self):
        _, website, ids = self.release()
        (research,) = self.docker.run("research", {website}, 1)
        self.docker.containers[research]["status"] = "exited"
        self.refused("network_shared", "stop_release", slot=RELEASE)
        self.assertEqual([], self.docker.removals())
        self.assertEqual(set(ids) | {research}, set(self.docker.containers))
        self.assertIn(website, self.docker.networks)

    def test_release_bridge_is_rechecked_after_own_containers_are_removed(
        self,
    ):
        _, website, ids = self.release()
        docker = self.docker

        def runner(argv, **options):
            result = docker(argv, **options)
            if argv[PREFIX:] == ["rm", "--force", ids[-1]]:
                (research,) = docker.run("research", {website}, 1)
                docker.containers[research]["status"] = "created"
            return result

        self.docker = runner
        self.refused("network_shared", "stop_release", slot=RELEASE)
        self.assertIn(website, docker.networks)
        self.assertFalse(set(ids) & docker.containers.keys())

    def test_release_bound_by_a_prepared_gateway_is_refused(self):
        project, _, _ = self.release()
        self.gateway(project)
        (self.config.state_root / "active.json").unlink()
        self.refused("release_routed", "stop_release", slot=RELEASE)
        self.assertEqual([], self.docker.calls)

    def test_foreign_container_on_a_release_network_blocks_removal(self):
        project, website, ids = self.release()
        self.docker.run("someone-else", {website}, 1)
        self.refused("network_shared", "stop_release", slot=RELEASE)
        self.assertEqual([], self.docker.removals())
        self.assertTrue(set(ids) <= set(self.docker.containers))
        self.assertEqual([RELEASE], self.names("releases"))
        self.assertEqual(
            "failed", lifecycle.status(self.config)["operations"][-1]["status"]
        )

    def test_unknown_or_malformed_slots_are_refused(self):
        self.release()
        for slot in (OTHER_RELEASE, "../" + RELEASE, RELEASE + "/", 7):
            with self.subTest(slot=slot):
                self.refused("release_unknown", "stop_release", slot=slot)
        self.assertEqual([], self.docker.calls)

    # Inference -------------------------------------------------------------

    def test_inference_with_an_attached_release_is_refused(self):
        project, names = self.inference()
        release_project, website, _ = self.release()
        self.docker.run(release_project + "-api", {sorted(names)[0]}, 1)
        self.refused(
            "inference_clients_attached", "stop_inference", slot=INFERENCE
        )
        self.assertEqual([], self.docker.removals())
        self.assertEqual([INFERENCE], self.names("inference"))

    def test_full_retired_state_blocks_before_stopping_inference(self):
        self.inference()
        with patch.object(persistent_usage, "RETIRED_BYTES", 1):
            self.refused("retired_capacity", "stop_inference", slot=INFERENCE)
        self.assertEqual([], self.docker.removals())
        self.assertEqual([INFERENCE], self.names("inference"))

    def test_receipt_budget_rejects_new_intent_before_running_operation(self):
        with (
            locked_state(self.config) as store,
            patch.object(persistent_usage, "RECEIPT_BYTES", 1),
            self.assertRaisesRegex(
                ValueError, "product_operation_retention_limit"
            ),
        ):
            with state.operation(store, "sync", REVISION):
                self.fail("operation ran without room for its receipt")
        self.assertFalse(any(name.startswith("op-") for name in self.names()))

    def test_abandoned_receipt_temporary_counts_against_locked_budget(self):
        with locked_state(self.config) as store:
            pending = store.root / ".record-interrupted"
            pending.write_bytes(b"x" * 256)
            with (
                patch.object(
                    persistent_usage, "RECEIPT_BYTES", 2 * state.MAX_BYTES
                ),
                self.assertRaisesRegex(
                    ValueError, "product_operation_retention_limit"
                ),
                state.operation(store, "sync", REVISION),
            ):
                self.fail("operation ran with unbudgeted receipt bytes")
            self.assertFalse(
                any(name.startswith("op-") for name in self.names())
            )

    def test_sync_failure_companion_counts_against_locked_receipt_budget(self):
        with locked_state(self.config) as store:
            store.write(
                state.sync_failure_name("a" * 32), {"schema_version": 1}
            )
            with (
                patch.object(
                    persistent_usage, "RECEIPT_BYTES", 2 * state.MAX_BYTES
                ),
                self.assertRaisesRegex(
                    ValueError, "product_operation_retention_limit"
                ),
                state.operation(store, "sync", REVISION),
            ):
                self.fail("operation ran with an unbudgeted failure record")

    def test_idle_inference_stops_and_retires_its_candidate(self):
        project, names = self.inference()
        with locked_state(self.config) as store:
            store.write("inference-candidate.json", {"project": project})
        report = self.stop("stop_inference", slot=INFERENCE)
        self.assertEqual("inference_stopped", report["status"])
        self.assertEqual(3, len(report["removed"]["container_ids"]))
        self.assertEqual(2, len(report["removed"]["network_ids"]))
        self.assertFalse(names & set(self.docker.networks))
        self.assertEqual(
            [INFERENCE, "inference-candidate.json", "retired.json"],
            self.names("retired", "0001-inference"),
        )

    # Gateway ---------------------------------------------------------------

    def test_gateway_stop_retires_pointer_and_its_activation_receipts(self):
        project, website, release_ids = self.release()
        self.gateway(project)
        receipt = "op-" + "1" * 32 + ".json"
        cache = cache_fixture(self, self.config.state_root)
        with locked_state(self.config) as store:
            self.receipt(store, "2", "start-release", "staged")
        report = self.stop("stop_gateway")
        self.assertEqual(
            ("gateway_stopped", True),
            (report["status"], report["active_changed"]),
        )
        self.assertIs(report["activation_performed"], False)
        self.assertEqual(1, len(report["removed"]["container_ids"]))
        gateway_id = report["removed"]["container_ids"][0]
        self.assertEqual(
            [
                ["stop", "--time", "2", gateway_id],
                ["rm", "--force", gateway_id],
            ],
            [call for call in self.docker.calls if call[0] in {"stop", "rm"}],
        )
        self.assertEqual(set(release_ids), set(self.docker.containers))
        self.assertIn(website, self.docker.networks)
        self.assertNotIn("active.json", self.names())
        self.assertNotIn("gateway", self.names())
        self.assertFalse(cache.exists())
        self.assertEqual(
            [
                "active.json",
                "gateway",
                receipt,
                "retired.json",
            ],
            self.names("retired", "0001-gateway"),
        )
        summary = lifecycle.status(self.config)
        operations = {row["operation"] for row in summary["operations"]}
        self.assertEqual({"start-release", "stop-gateway"}, operations)
        self.assertIsNone(summary["active_release"])
        self.assertNotIn(
            "activation_pointer_missing",
            summary.get("recovery_reasons", []),
        )
        # The release is no longer routed, so it can stop next.
        self.stop("stop_release", slot=RELEASE)
        self.assertEqual(
            ["0001-gateway", "0002-release"], self.names("retired")
        )

    def test_release_stop_retires_its_standby_binding(self):
        routed, _, _ = self.release(OTHER_RELEASE)
        self.gateway(routed)
        project, _, _ = self.release()
        self.standby(project)
        self.stop("stop_release", slot=RELEASE)
        self.assertNotIn("gateway-standby", self.names())
        self.assertEqual(
            ["gateway-standby", RELEASE, "retired.json"],
            self.names("retired", "0001-release"),
        )
        self.assertIn("gateway", self.names())
        self.assertIn("active.json", self.names())

    def test_another_releases_standby_binding_stays(self):
        routed, _, _ = self.release(OTHER_RELEASE)
        self.gateway(routed)
        self.release()
        self.standby("depositar-ai-release-other")
        self.stop("stop_release", slot=RELEASE)
        self.assertIn("gateway-standby", self.names())

    def test_gateway_stop_retires_the_standby_binding_too(self):
        routed, _, _ = self.release(OTHER_RELEASE)
        self.gateway(routed)
        project, _, _ = self.release()
        self.standby(project)
        self.stop("stop_gateway")
        self.assertEqual(
            [
                "active.json",
                "gateway",
                "gateway-standby",
                "op-" + "1" * 32 + ".json",
                "retired.json",
            ],
            self.names("retired", "0001-gateway"),
        )
        self.assertNotIn("gateway-standby", self.names())
        # Neither release is routed or bound now.
        self.stop("stop_release", slot=RELEASE)

    def test_previous_release_stops_only_when_the_rollback_ends(self):
        routed, _, _ = self.release(OTHER_RELEASE)
        self.gateway(routed)
        project, _, _ = self.release()
        self.standby(project, previous=True)
        self.refused("release_previous", "stop_release", slot=RELEASE)
        self.assertEqual([], self.docker.calls)
        self.stop("stop_release", slot=RELEASE, end_rollback=True)
        self.assertEqual(
            ["gateway-standby", RELEASE, "retired.json"],
            self.names("retired", "0001-release"),
        )
        self.assertEqual(
            ["intent.json", "previous.json"],
            self.names("retired", "0001-release", "gateway-standby"),
        )

    def test_end_rollback_without_a_previous_release_is_refused(self):
        routed, _, _ = self.release(OTHER_RELEASE)
        self.gateway(routed)
        project, _, _ = self.release()
        for standby in (None, project, "depositar-ai-release-other"):
            with self.subTest(standby=standby):
                if standby is not None:
                    shutil.rmtree(
                        self.config.state_root / "gateway-standby",
                        ignore_errors=True,
                    )
                    self.standby(standby)
                self.refused(
                    "rollback_not_open",
                    "stop_release",
                    slot=RELEASE,
                    end_rollback=True,
                )
        self.assertEqual([], self.docker.calls)

    def test_an_open_switch_blocks_release_stops(self):
        routed, _, _ = self.release(OTHER_RELEASE)
        self.gateway(routed)
        self.release()
        os.mkdir(self.config.state_root / "gateway-switch", 0o700)
        self.refused("switch_open", "stop_release", slot=RELEASE)
        self.assertEqual([], self.docker.calls)

    def test_gateway_stop_recovers_an_interrupted_switch(self):
        routed, _, _ = self.release(OTHER_RELEASE)
        self.gateway(routed)
        project, _, _ = self.release()
        self.standby(project, previous=True)
        with locked_state(self.config) as store:
            journal = private_io.open_child_directory(
                store.fd, "gateway-switch", create=True
            )
            private_io.write_json(
                journal, "intent.json", {"fixture": True}, max_bytes=4096
            )
            # A failed resume or abort leaves its own records inside.
            attempt = private_io.open_child_directory(
                journal, "recovery-1", create=True
            )
            private_io.write_json(
                attempt, "recovery.json", {"fixture": True}, max_bytes=4096
            )
            os.close(attempt)
            os.close(journal)
            # Receipts of earlier routes, not only the current pointer's.
            self.receipt(
                store,
                "2",
                "switch-gateway",
                "staged",
                active_changed=True,
                bundle_id="e" * 64,
                manifest_sha256="f" * 64,
            )
        self.stop("stop_gateway")
        self.assertEqual(
            [
                "active.json",
                "gateway",
                "gateway-standby",
                "gateway-switch",
                "op-" + "1" * 32 + ".json",
                "op-" + "2" * 32 + ".json",
                "retired.json",
            ],
            self.names("retired", "0001-gateway"),
        )
        self.assertEqual(
            ["intent.json", "recovery-1"],
            self.names("retired", "0001-gateway", "gateway-switch"),
        )
        summary = lifecycle.status(self.config)
        self.assertNotIn(
            "gateway_switch_open", summary.get("recovery_reasons", [])
        )
        # Nothing is routed now, so neither release needs end_rollback.
        self.stop("stop_release", slot=RELEASE)

    def test_gateway_stop_can_force_remove_after_drain_times_out(self):
        project, _, _ = self.release()
        self.gateway(project)
        self.docker.stop_error = subprocess.TimeoutExpired("stop", 7)
        report = self.stop("stop_gateway")
        gateway_id = report["removed"]["container_ids"][0]
        self.assertIn(["stop", "--time", "2", gateway_id], self.docker.calls)
        self.assertIn(["rm", "--force", gateway_id], self.docker.calls)
        self.assertNotIn(gateway_id, self.docker.containers)

    def test_gateway_stop_without_gateway_state_is_refused(self):
        self.refused("gateway_absent", "stop_gateway")
        self.assertEqual([], self.docker.calls)

    def test_stop_gateway_receipts_may_record_either_pointer_outcome(self):
        with locked_state(self.config) as store:
            for number, changed in (("5", True), ("6", False)):
                self.receipt(
                    store,
                    number,
                    "stop-gateway",
                    "staged",
                    active_changed=changed,
                )
            self.assertEqual(2, len(state.operation_receipts(store)))
            self.receipt(
                store, "7", "stop-gateway", "failed", active_changed=True
            )
            with self.assertRaisesRegex(
                ValueError, "product_operation_receipt_invalid"
            ):
                state.operation_receipts(store)

    # Receipts --------------------------------------------------------------

    def test_retire_receipts_keeps_the_active_justification(self):
        project, _, _ = self.release()
        self.gateway(project)
        with locked_state(self.config) as store:
            self.receipt(store, "2", "start-release", "staged")
            self.receipt(store, "3", "prepare-gateway", "failed")
            self.receipt(store, "4", "activate-gateway", "failed")
            self.receipt(store, "5", "prepare-secrets", "staged")
            for number, bundle in (("6", "e"), ("7", "9")):
                self.receipt(
                    store,
                    number,
                    "import-index",
                    "staged",
                    bundle_id=bundle * 64,
                    manifest_sha256="f" * 64,
                )
        self.assertEqual(
            "recovery_required", lifecycle.status(self.config)["status"]
        )
        # Retirement reads only the candidate identity; status validates a
        # complete candidate, so this partial one exists only meanwhile.
        candidate = self.config.state_root / "candidate.json"
        with locked_state(self.config) as store:
            store.write(
                "candidate.json",
                {"bundle_id": "e" * 64, "manifest_sha256": "f" * 64},
            )
        report = lifecycle.retire_receipts(self.config)
        candidate.unlink()
        self.assertEqual(
            ({"staged": 2, "failed": 2}, 3),
            (report["counts"], report["kept"]),
        )
        # Kept: the active justification, the key-generation history and
        # the current candidate's import.
        self.assertEqual(
            ["op-" + n * 32 + ".json" for n in "156"],
            [name for name in self.names() if name.startswith("op-")],
        )
        # The synthetic pointer lacks sealed activation files, so only the
        # reasons this command owns are checked.
        reasons = lifecycle.status(self.config)["recovery_reasons"]
        self.assertNotIn("operation_failed", reasons)
        self.assertNotIn("activation_operation_unconfirmed", reasons)

    def test_retire_receipts_discards_the_verification_cache(self):
        project, _, _ = self.release()
        self.gateway(project)
        cache = cache_fixture(self, self.config.state_root)
        partial = cache.with_name(".record-interrupted")
        partial.write_text("{}")
        with locked_state(self.config) as store:
            self.receipt(store, "2", "start-release", "staged")
            self.receipt(store, "3", "prepare-gateway", "failed")
        report = lifecycle.retire_receipts(self.config)
        self.assertEqual({"staged": 1, "failed": 1}, report["counts"])
        root = self.config.state_root
        retired = root / report["retired"]
        for index, expected in (("1", root), ("2", retired), ("3", retired)):
            receipt = "op-" + index * 32 + ".json"
            self.assertTrue((expected / receipt).is_file())
        self.assertFalse(cache.exists())
        self.assertFalse(partial.exists())
        self.assertFalse((retired / cache.name).exists())

    def test_retire_receipts_refuses_an_interrupted_operation(self):
        with locked_state(self.config) as store:
            self.receipt(store, "2", "start-release", "staged")
            self.receipt(store, "3", "start-release", "started")
        with self.assertRaises(teardown.TeardownError) as raised:
            lifecycle.retire_receipts(self.config)
        self.assertEqual(
            ("teardown_receipt_recovery_required",), raised.exception.args
        )
        self.assertEqual(
            2, len([n for n in self.names() if n.startswith("op-")])
        )
        self.assertNotIn("retired", self.names())


class TeardownCodeTests(unittest.TestCase):
    def test_every_raised_code_is_closed(self):
        import ast

        source = Path(teardown.__file__).read_text(encoding="utf-8")
        syntax = ast.parse(source)
        raised = {
            "teardown_" + node.args[1].value
            for node in ast.walk(syntax)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_require"
            and isinstance(node.args[1], ast.Constant)
        }
        raised.update(
            "teardown_" + node.value.value
            for node in ast.walk(syntax)
            if isinstance(node, ast.keyword)
            and node.arg == "in_use_code"
            and isinstance(node.value, ast.Constant)
        )
        self.assertLessEqual(raised, teardown.ERROR_CODES)
        self.assertEqual(teardown.ERROR_CODES - raised, {"teardown_failed"})


class LocalStatusTests(unittest.TestCase):
    def test_retired_directory_is_outside_status_classification(self):
        self.assertNotIn(teardown.RETIRED, local_status._APP_DIRECTORIES)


if __name__ == "__main__":
    unittest.main()
