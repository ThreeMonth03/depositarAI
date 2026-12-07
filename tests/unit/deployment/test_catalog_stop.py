"""``stop-catalog`` stops only an unused catalog slot and keeps its data.

The slot records are the ones ``stage-catalog`` leaves: ``plan.json``,
``runtime.json`` and the catalog operation lock. Docker is a small fake
that keeps container states and networks through stop and retirement.
"""

from __future__ import annotations

import ast
import fcntl
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from search.operations import lifecycle
from search.operations.config import GPUConfig, ProductConfig
from search.operations.deployment import catalog_stop, runtime_docker
from search.operations.deployment.restart import host
from search.operations.shared import private_io
from search.operations.state import locked_state

REVISION = "a" * 40
OLD, ROUTED = "1" * 12 + "-" + "2" * 12, "1" * 12 + "-" + "3" * 12
RELEASE = "release-" + "1" * 12 + "-" + "4" * 12
OTHER_RELEASE = "release-" + "1" * 12 + "-" + "5" * 12
BUNDLE = {
    "bundle_path": "/state/cache/bundles/sha256-" + "1" * 64,
    "manifest_sha256": "6" * 64,
    "document_count": 7,
}
ROLES = ("opensearch-search", "fess-search", "ollama-embedding")
PREFIX = 5  # docker --host HOST --config DIRECTORY


def project(slot):
    return catalog_stop.PREFIX + slot


class FakeDocker:
    """Containers, networks and the commands a stop may send."""

    def __init__(self):
        self.containers, self.networks, self.calls = {}, {}, []
        self.serial = 0
        self.fail_remove = None

    def identifier(self):
        self.serial += 1
        return f"{self.serial:064x}"

    def network(self, name, owner):
        self.networks[name] = {
            "Name": name,
            "Id": self.identifier(),
            "Labels": {"com.docker.compose.project": owner},
        }
        return self.networks[name]["Id"]

    def container(self, owner, service, *, image="", networks=()):
        identifier = self.identifier()
        self.containers[identifier] = {
            "project": owner,
            "service": service,
            "image": image,
            "networks": set(networks),
            "status": "running",
            "paused": False,
        }
        return identifier

    def running(self):
        return {
            identifier
            for identifier, value in self.containers.items()
            if value["status"] == "running"
        }

    def _row(self, identifier):
        value = self.containers[identifier]
        return {
            "Id": identifier,
            "Image": value["image"],
            "Config": {
                "Labels": {
                    "com.docker.compose.project": value["project"],
                    "com.docker.compose.service": value["service"],
                    "com.docker.compose.oneoff": "False",
                }
            },
            "State": {
                "Status": value["status"],
                "Running": value["status"] == "running",
                "Paused": value["paused"],
                "Restarting": False,
                "Dead": False,
            },
        }

    def _ps(self, arguments):
        rows = sorted(self.containers.items())
        if arguments[-1].startswith("network="):
            references = {
                value.removeprefix("network=")
                for value in arguments
                if value.startswith("network=")
            }
            allowed = (
                set(self.containers)
                if "--all" in arguments
                else self.running()
            )
            return "".join(
                key + "\n"
                for key, value in rows
                if key in allowed and references & value["networks"]
            ).encode()
        if "--quiet" in arguments:
            owner = arguments[-1].split("=", 2)[2]
            return "".join(
                key + "\n" for key, value in rows if value["project"] == owner
            ).encode()
        # The inventory that recover-runtime reads.
        return "".join(
            json.dumps(
                {
                    "Id": key,
                    "Project": value["project"],
                    "State": value["status"],
                }
            )
            + "\n"
            for key, value in rows
        ).encode()

    def _network(self, arguments):
        if arguments[1] == "ls":
            project = arguments[-1].removeprefix("name=")
            return "".join(
                json.dumps({"Name": name}) + "\n"
                for name in self.networks
                if project in name
            ).encode()
        if arguments[1] == "rm":
            (name,) = [
                name
                for name, row in self.networks.items()
                if row["Id"] == arguments[-1]
            ]
            assert not any(
                name in self.containers[key]["networks"]
                for key in self.running()
            )
            del self.networks[name]
            return b""
        row = self.networks.get(arguments[2])
        if row is None:
            return None
        members = {
            identifier: {}
            for identifier in self.running()
            if row["Name"] in self.containers[identifier]["networks"]
        }
        return json.dumps([{**row, "Containers": members}]).encode()

    def _inspect(self, arguments):
        return json.dumps([self._row(item) for item in arguments[1:]]).encode()

    def _stop(self, arguments):
        self.containers[arguments[-1]]["status"] = "exited"
        return b""

    def _remove(self, arguments):
        identifier = arguments[-1]
        assert self.containers[identifier]["status"] != "running"
        if identifier == self.fail_remove:
            return None
        del self.containers[identifier]
        return b""

    def __call__(self, argv, *, timeout, environment, input_bytes=None):
        arguments = argv[PREFIX:]
        self.calls.append(arguments)
        handler = {
            "ps": self._ps,
            "network": self._network,
            "inspect": self._inspect,
            "stop": self._stop,
            "rm": self._remove,
        }[arguments[0]]
        output = handler(arguments)
        code = 1 if output is None else 0
        return subprocess.CompletedProcess(argv, code, output or b"", b"")

    def stops(self):
        return [call[-1] for call in self.calls if call[0] == "stop"]


class CatalogStopTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.object(lifecycle, "revision", return_value=REVISION).start()
        self.fresh()

    def fresh(self):
        """An initialized state root and an empty Docker host."""
        temporary = tempfile.TemporaryDirectory(prefix="depositar-catalog-")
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
        self.ids = {}

    # State helpers -------------------------------------------------------

    def write(self, path, value):
        """Write a private JSON record at a path under the state root."""
        *directories, name = path.split("/")
        with locked_state(self.config) as store:
            descriptors = [store.fd]
            try:
                for directory in directories:
                    parent = descriptors[-1]
                    descriptors.append(
                        private_io.open_child_directory(
                            parent,
                            directory,
                            create=directory not in os.listdir(parent),
                        )
                    )
                private_io.write_json(
                    descriptors[-1], name, value, max_bytes=1 << 20
                )
            finally:
                for descriptor in descriptors[1:]:
                    os.close(descriptor)

    def path(self, *parts):
        return self.config.state_root.joinpath(*parts)

    def slot(self, name, *, runtime=True):
        """Record a started slot and run its three containers."""
        owner = project(name)
        network = owner + "_search_backend"
        network_id = self.docker.network(network, owner)
        roles, images = {}, {}
        for role in ROLES:
            images[role] = "sha256:" + role[0] * 64
            roles[role] = self.docker.container(
                owner,
                role,
                image=images[role],
                networks=() if role == "ollama-embedding" else (network,),
            )
        self.write(
            "catalogs/" + name + "/plan.json",
            {"project": owner, "revision": REVISION, **BUNDLE},
        )
        if runtime:
            self.write(
                "catalogs/" + name + "/runtime.json",
                {
                    "project": owner,
                    "status": "running",
                    "container_ids": roles,
                    "image_ids": images,
                    "network_id": network_id,
                },
            )
        state = self.path("catalogs", name, "data", "state")
        os.makedirs(state, mode=0o700)
        os.chmod(state.parent, 0o700)
        os.close(os.open(state / "operations.lock", os.O_CREAT, 0o600))
        os.chmod(state / "operations.lock", 0o600)
        self.ids[name] = roles
        return roles

    def release(self, slot, catalog):
        """Record a release whose compose and lease name the catalog."""
        self.write(
            "releases/" + slot + "/compose.json",
            {
                "name": "depositar-ai-" + slot,
                "networks": {
                    "catalog": {
                        "external": True,
                        "name": project(catalog) + "_search_backend",
                    }
                },
            },
        )
        self.write(
            "releases/" + slot + "/lease.json",
            {"catalog_project": project(catalog)},
        )
        return "depositar-ai-" + slot

    def route(self, release_project):
        self.write("active.json", {"release_project": release_project})
        self.write("gateway/intent.json", {"release_project": release_project})

    def receipts(self):
        return sorted(
            name for name in os.listdir(self.path()) if name.startswith("op-")
        )

    def stop(self, slot=OLD):
        return lifecycle.stop_catalog(
            self.config, slot=slot, docker_runner=self.docker
        )

    def refused(self, code, slot=OLD):
        """The stop refuses with ``code`` and changes nothing."""
        running = self.docker.running()
        record = self.path("catalogs", OLD, "stopped.json")
        before = record.read_bytes() if record.exists() else None
        with self.assertRaises(catalog_stop.CatalogStopError) as raised:
            self.stop(slot)
        self.assertEqual(("catalog_stop_" + code,), raised.exception.args)
        self.assertEqual([], self.docker.stops())
        self.assertEqual(running, self.docker.running())
        self.assertEqual([], self.receipts())
        self.assertEqual(
            before, record.read_bytes() if record.exists() else None
        )

    def a_routed_catalog(self):
        """The routed release uses ROUTED; OLD is left over."""
        self.slot(ROUTED)
        self.route(self.release(RELEASE, ROUTED))
        self.slot(OLD)

    # Stopping --------------------------------------------------------------

    def test_unused_slot_removes_its_containers_and_network_and_keeps_evidence(
        self,
    ):
        self.a_routed_catalog()
        records = {
            name: self.path("catalogs", OLD, name).read_bytes()
            for name in ("plan.json", "runtime.json")
        }
        old, network = self.ids[OLD], project(OLD) + "_search_backend"
        network_id = self.docker.networks[network]["Id"]
        report = self.stop()
        self.assertEqual(
            ("catalog_stopped", [old[role] for role in catalog_stop.ORDER]),
            (report["status"], report["stopped_container_ids"]),
        )
        self.assertEqual(2, report["schema_version"])
        self.assertEqual(
            {
                "container_ids": [old[role] for role in catalog_stop.ORDER],
                "network_id": network_id,
            },
            report["removed"],
        )
        self.assertEqual(project(OLD) + "-index", report["kept"]["volume"])
        self.assertEqual(set(self.ids[ROUTED].values()), self.docker.running())
        self.assertTrue(set(old.values()).isdisjoint(self.docker.containers))
        self.assertNotIn(network, self.docker.networks)
        for name, raw in records.items():
            self.assertEqual(
                raw, self.path("catalogs", OLD, name).read_bytes()
            )
        stopped = self.path("catalogs", OLD, "stopped.json").read_text()
        self.assertEqual(old, json.loads(stopped)["container_ids"])
        summary = lifecycle.status(self.config)
        self.assertEqual(
            {"slots": [OLD, ROUTED], "stopped": [OLD], "limit": 16},
            summary["catalog_slots"],
        )
        receipt = summary["operations"][-1]
        self.assertEqual(
            ("stop-catalog", "staged"),
            (receipt["operation"], receipt["status"]),
        )

    def test_repeated_and_hand_made_stops_send_no_docker_stop(self):
        self.a_routed_catalog()
        for identifier in self.ids[OLD].values():  # a Compose stop by hand
            self.docker.containers[identifier]["status"] = "exited"
        self.assertEqual([], self.stop()["stopped_container_ids"])
        record = self.path("catalogs", OLD, "stopped.json").read_bytes()
        self.assertEqual([], self.stop()["stopped_container_ids"])
        self.assertEqual([], self.docker.stops())
        self.assertEqual(
            record, self.path("catalogs", OLD, "stopped.json").read_bytes()
        )
        self.assertEqual(2, len(self.receipts()))

    def test_recover_runtime_accepts_the_stopped_slot(self):
        self.a_routed_catalog()
        routed = [host.Layer("catalog", project(ROUTED), self.ids[ROUTED], {})]
        with tempfile.TemporaryDirectory() as client:
            docker = runtime_docker.Docker(Path(client), self.docker)
            with self.assertRaises(host.HostError) as raised:
                host._inventory(docker, routed)
            self.assertEqual(
                ("runtime_recovery_project_unknown",), raised.exception.args
            )
            self.stop()
            self.assertEqual([], host._inventory(docker, routed))

    def test_retirement_resumes_after_partial_removal(self):
        self.a_routed_catalog()
        fess = self.ids[OLD]["fess-search"]
        self.docker.fail_remove = fess
        with self.assertRaisesRegex(
            catalog_stop.CatalogStopError, "catalog_stop_failed"
        ):
            self.stop()
        stopped = self.path("catalogs", OLD, "stopped.json")
        before = stopped.read_bytes()
        self.assertNotIn(
            self.ids[OLD]["ollama-embedding"], self.docker.containers
        )
        self.docker.fail_remove = None
        report = self.stop()
        self.assertEqual([], report["stopped_container_ids"])
        self.assertEqual(
            [fess, self.ids[OLD]["opensearch-search"]],
            report["removed"]["container_ids"],
        )
        self.assertEqual(before, stopped.read_bytes())

    def test_legacy_stopped_slot_releases_its_network(self):
        roles = self.slot(OLD)
        for identifier in roles.values():
            self.docker.containers[identifier]["status"] = "exited"
        root = self.path("catalogs", OLD)
        sealed = catalog_stop.Slot(
            OLD,
            json.loads((root / "plan.json").read_bytes()),
            json.loads((root / "runtime.json").read_bytes()),
        )
        self.write("catalogs/" + OLD + "/stopped.json", sealed.record())
        report = self.stop()
        self.assertEqual([], report["stopped_container_ids"])
        self.assertEqual(
            sealed.runtime["network_id"], report["removed"]["network_id"]
        )
        self.assertNotIn(sealed.network, self.docker.networks)

    # Records that use the slot ----------------------------------------------

    def test_the_routed_slot_is_never_stopped(self):
        self.a_routed_catalog()
        self.docker.calls.clear()
        self.refused("routed", ROUTED)
        self.assertEqual([], self.docker.calls)

    def test_inactive_research_references_keep_catalog_bridge(self):
        self.a_routed_catalog()
        name = project(OLD) + "_search_backend"
        identifier = self.docker.networks[name]["Id"]
        for status, reference in (("exited", name), ("created", identifier)):
            with self.subTest(status=status):
                client = self.docker.container(
                    "research", "reader", networks={reference}
                )
                self.docker.containers[client]["status"] = status
                self.refused("clients_attached")
                del self.docker.containers[client]
        self.assertIn(name, self.docker.networks)

    def test_catalog_bridge_is_rechecked_after_own_containers_are_removed(
        self,
    ):
        self.a_routed_catalog()
        name = project(OLD) + "_search_backend"
        remove = self.docker._remove
        last = self.ids[OLD]["opensearch-search"]

        def remove_and_attach(arguments):
            result = remove(arguments)
            if arguments[-1] == last:
                client = self.docker.container(
                    "research", "reader", networks={name}
                )
                self.docker.containers[client]["status"] = "exited"
            return result

        with patch.object(
            self.docker, "_remove", side_effect=remove_and_attach
        ):
            with self.assertRaisesRegex(
                catalog_stop.CatalogStopError,
                "^catalog_stop_clients_attached$",
            ):
                self.stop()
        self.assertIn(name, self.docker.networks)
        self.assertTrue(self.path("catalogs", OLD, "stopped.json").exists())

    def test_a_slot_routed_only_by_a_binding_is_refused(self):
        self.slot(OLD)
        release_project = self.release(RELEASE, OLD)
        for binding in ("gateway", "gateway-standby"):
            with self.subTest(binding=binding):
                self.write(
                    binding + "/intent.json",
                    {"release_project": release_project},
                )
                self.refused("routed")
                os.remove(self.path(binding, "intent.json"))

    def test_any_release_naming_the_slot_is_refused(self):
        self.a_routed_catalog()
        self.release(OTHER_RELEASE, OLD)
        self.refused("release_referenced")
        os.remove(self.path("releases", OTHER_RELEASE, "compose.json"))
        self.refused("release_referenced")  # lease.json alone

    def test_state_root_records_naming_the_slot_are_refused(self):
        self.a_routed_catalog()
        network = project(OLD) + "_search_backend"
        for record, value, code in (
            (
                "release-candidate.json",
                {"network_ids": {network: "x"}},
                "release_referenced",
            ),
            ("index-candidate.json", {"project": project(OLD)}, "candidate"),
            (
                "query-candidate.json",
                {"work_root": str(self.path("catalogs", OLD))},
                "candidate",
            ),
        ):
            with self.subTest(record=record):
                self.write(record, value)
                self.refused(code)
                os.remove(self.path(record))

    def test_staged_metadata_uses_the_slot_until_another_is_bound(self):
        self.a_routed_catalog()
        self.write("candidate.json", dict(BUNDLE))
        self.refused("candidate")
        # prepare-index bound the same metadata to the routed slot.
        self.write(
            "index-candidate.json", {"project": project(ROUTED), **BUNDLE}
        )
        self.assertEqual("catalog_stopped", self.stop()["status"])

    def test_metadata_of_another_bundle_does_not_use_the_slot(self):
        self.a_routed_catalog()
        self.write("candidate.json", {**BUNDLE, "manifest_sha256": "9" * 64})
        self.assertEqual("catalog_stopped", self.stop()["status"])

    def test_a_routed_release_without_records_is_refused(self):
        self.slot(OLD)
        self.write(
            "active.json", {"release_project": "depositar-ai-" + RELEASE}
        )
        self.refused("records_invalid")

    # State and slot refusals ------------------------------------------------

    def test_an_open_switch_or_a_started_operation_is_refused(self):
        self.a_routed_catalog()
        os.mkdir(self.path("gateway-switch"), 0o700)
        self.refused("switch_open")
        os.rmdir(self.path("gateway-switch"))
        self.write(
            "op-" + "1" * 32 + ".json",
            {
                "schema_version": 1,
                "operation": "start-release",
                "source_revision": REVISION,
                "status": "started",
                "active_changed": False,
            },
        )
        with self.assertRaises(catalog_stop.CatalogStopError) as raised:
            self.stop()
        self.assertEqual(
            ("catalog_stop_operation_started",), raised.exception.args
        )
        self.assertEqual([], self.docker.stops())

    def test_unknown_and_unstarted_slots_are_refused(self):
        self.refused("unknown")  # no catalogs/ yet
        self.assertEqual(
            {"slots": [], "stopped": [], "limit": 16},
            lifecycle.status(self.config)["catalog_slots"],
        )
        self.slot(OLD)
        for slot in (ROUTED, "../" + OLD, OLD + "/", project(OLD), 7):
            with self.subTest(slot=slot):
                self.refused("unknown", slot)
        self.slot(ROUTED, runtime=False)
        self.refused("runtime_unrecorded", ROUTED)

    def test_a_changed_stop_record_is_refused(self):
        self.a_routed_catalog()
        self.write("catalogs/" + OLD + "/stopped.json", {"status": "other"})
        self.refused("records_invalid")

    def test_a_busy_catalog_is_refused(self):
        self.a_routed_catalog()
        lock = self.path("catalogs", OLD, "data", "state", "operations.lock")
        descriptor = os.open(lock, os.O_RDWR)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.refused("busy")

    # Docker identity ---------------------------------------------------------

    def test_a_host_that_differs_from_the_record_is_refused(self):
        changes = {
            "runtime_changed": (
                lambda roles: self.docker.container(project(OLD), "extra"),
                lambda roles: self.docker.containers[
                    roles["fess-search"]
                ].update(image="sha256:" + "0" * 64),
                lambda roles: self.docker.containers.pop(
                    roles["ollama-embedding"]
                ),
                lambda roles: self.docker.networks[
                    project(OLD) + "_search_backend"
                ].update(Id="0" * 64),
            ),
            "clients_attached": (
                lambda roles: self.docker.container(
                    "depositar-ai-" + OTHER_RELEASE,
                    "conversation-api",
                    networks=(project(OLD) + "_search_backend",),
                ),
            ),
            "container_state_ambiguous": (
                lambda roles: self.docker.containers[
                    roles["opensearch-search"]
                ].update(paused=True),
            ),
        }
        for code, actions in changes.items():
            for action in actions:
                with self.subTest(code=code, action=action):
                    self.fresh()
                    action(self.slot(OLD))
                    self.refused(code)


class CatalogStopCodeTests(unittest.TestCase):
    def test_every_raised_code_is_closed(self):
        source = Path(catalog_stop.__file__).read_text(encoding="utf-8")
        raised = {"catalog_stop_failed"}  # the default of _closed
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None)
            values = [
                argument.value
                for argument in node.args
                if isinstance(argument, ast.Constant)
                and type(argument.value) is str
            ]
            if name in {"_require", "_closed"}:
                raised |= {"catalog_stop_" + value for value in values}
            elif name == "CatalogStopError":
                raised |= set(values)
        self.assertEqual(catalog_stop.ERROR_CODES, raised)


if __name__ == "__main__":
    unittest.main()
