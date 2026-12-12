"""``stop-catalog`` stops only an unused catalog slot and keeps its data.

The slot records are the ones ``stage-catalog`` leaves: ``plan.json``,
``runtime.json`` and the catalog operation lock. Docker is a small fake
that keeps container states and networks through stop and retirement.
"""

from __future__ import annotations

import ast
import contextlib
from dataclasses import replace
import fcntl
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from search.operations import cli, lifecycle, local_status
from search.operations.catalog import (
    execution,
    policy,
    volume_policy,
)
from search.operations.config import (
    DEFAULT_SESSION_PROJECT,
    ModelDigests,
    ProductConfig,
    model_volume_name,
)
from search.operations.deployment import (
    catalog_retire,
    catalog_stop,
    inference,
    runtime_docker,
    source_bundle,
)
from search.operations.deployment.gpu import collect as gpu_collect
from search.operations.deployment.restart import host
from search.operations.shared import private_io
from search.operations.state import CATALOG_RETIREMENT, locked_state, operation
from tests.unit.deployment.gpu.fixtures import (
    GPUS,
    LocalVolumeRunner,
    local_volume_proof,
    volume_container,
)
from tests.unit.deployment.test_composition import product

REVISION = "a" * 40
RERANKER_SOURCE = "b" * 64
OLD, ROUTED = "1" * 12 + "-" + "2" * 12, "1" * 12 + "-" + "3" * 12
RELEASE = "release-" + "1" * 12 + "-" + "4" * 12
OTHER_RELEASE = "release-" + "1" * 12 + "-" + "5" * 12
BUNDLE = {
    "bundle_id": "1" * 64,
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
        self.volumes = {}
        self.daemon = {"id": "fixture-daemon", "root": "/docker"}
        self.partial_mount_inventory = False
        self.fail_volume_remove = False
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
            "RestartCount": 0,
            "Name": value.get("name", "/" + value["project"]),
            "HostConfig": value.get("host", {}),
            "NetworkSettings": {
                "Networks": {n: {} for n in value["networks"]}
            },
            "Mounts": value.get("mounts", []),
            "Config": {
                "Labels": {
                    "com.docker.compose.project": value["project"],
                    "com.docker.compose.service": value["service"],
                    "com.docker.compose.oneoff": "False",
                    **value.get("labels", {}),
                }
            },
            "State": {
                "Status": value["status"],
                "Running": value["status"] == "running",
                "Paused": value["paused"],
                "Restarting": False,
                "Dead": False,
                "Health": {"Status": value.get("health", "healthy")},
            },
        }

    def _ps(self, arguments):
        rows = sorted(self.containers.items())
        if arguments[-1].startswith("volume="):
            name = arguments[-1].removeprefix("volume=")
            return "".join(
                key + "\n"
                for key, value in rows
                if value.get("volume") == name
                and ("--all" in arguments or key in self.running())
            ).encode()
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
        if arguments == ["ps", "--all", "--no-trunc", "--quiet"]:
            return "".join(key + "\n" for key, _ in rows).encode()
        if "label=com.docker.compose.service=ollama-embedding" in arguments:
            return "".join(
                row["project"] + "\n"
                for key, row in rows
                if key in self.running()
                and row["service"] == "ollama-embedding"
            ).encode()
        if "--quiet" in arguments:
            label, expected = (
                arguments[-1].removeprefix("label=").split("=", 1)
            )
            return "".join(
                key + "\n"
                for key, _ in rows
                if self._row(key)["Config"]["Labels"].get(label) == expected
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

    def _start(self, arguments):
        self.containers[arguments[-1]]["status"] = "running"
        return b""

    def _remove(self, arguments):
        identifier = arguments[-1]
        assert self.containers[identifier]["status"] != "running"
        if identifier == self.fail_remove:
            return None
        del self.containers[identifier]
        return b""

    def _volume(self, arguments):
        command, name = arguments[1], arguments[-1]
        if command == "ls":
            name = name.removeprefix("name=")
            return (name + "\n").encode() if name in self.volumes else b""
        if command == "inspect":
            return json.dumps(self.volumes[name]).encode()
        assert command == "rm"
        if self.fail_volume_remove:
            return None
        assert not any(
            row.get("volume") == name for row in self.containers.values()
        )
        mountpoint = Path(self.volumes.pop(name)["mountpoint"])
        mountpoint.rmdir()
        if not any(mountpoint.parent.iterdir()):
            mountpoint.parent.rmdir()
        return b""

    def _mounts(self, arguments):
        ids = [] if self.partial_mount_inventory else arguments[4:]
        rows = []
        for key in ids:
            row = self.containers[key]
            mounts = list(row.get("mounts", []))
            if row.get("volume") in self.volumes:
                mounts.append(
                    {
                        "Type": "volume",
                        "Name": row["volume"],
                        "Source": self.volumes[row["volume"]]["mountpoint"],
                    }
                )
            rows.append(json.dumps({"id": key, "mounts": mounts}))
        return "\n".join(rows).encode()

    def __call__(self, argv, *, timeout, environment, input_bytes=None):
        arguments = argv[PREFIX:]
        self.calls.append(arguments)
        handler = {
            "ps": self._ps,
            "container": self._mounts,
            "info": lambda _: json.dumps(self.daemon).encode(),
            "volume": self._volume,
            "network": self._network,
            "inspect": self._inspect,
            "start": self._start,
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

    def fresh(
        self, *, model_digit=None, session_project=DEFAULT_SESSION_PROJECT
    ):
        """An initialized state root and an empty Docker host."""
        temporary = tempfile.TemporaryDirectory(prefix="depositar-catalog-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        digests = (
            ModelDigests(*([model_digit * 64] * 3)) if model_digit else None
        )
        self.config = ProductConfig(
            2,
            root / "product",
            root / "api-models",
            root / "embedding-models",
            root / "reranker-models",
            product().gpus,
            model_digests=digests,
            model_volume=model_volume_name(digests) if digests else None,
            session_project=session_project,
        )
        with locked_state(self.config, create=True, inspect_models=False):
            pass
        self.docker = FakeDocker()
        self.ids = {}

    # State helpers -------------------------------------------------------

    def write(self, path, value, *, replace=False):
        """Write a private JSON record at a path under the state root."""
        *directories, name = path.split("/")
        with locked_state(self.config, inspect_models=False) as store:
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
                    descriptors[-1],
                    name,
                    value,
                    replace=replace,
                    max_bytes=1 << 20,
                )
            finally:
                for descriptor in descriptors[1:]:
                    os.close(descriptor)

    def path(self, *parts):
        return self.config.state_root.joinpath(*parts)

    def slot(self, name, *, runtime=True, legacy=True):
        """Record a started slot and run its containers."""
        owner = project(name)
        network = owner + "_search_backend"
        network_id = self.docker.network(network, owner)
        roles, images = {}, {}
        roles_to_start = (
            ROLES
            if legacy
            else (
                "opensearch-search",
                "ollama-embedding",
            )
        )
        for role in roles_to_start:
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
            {
                "catalog_project": project(catalog),
                "release_project": "depositar-ai-" + slot,
                "manifest_sha256": BUNDLE["manifest_sha256"],
                "bundle_id": catalog[:12] + "1" * 52,
            },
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

    def test_cutover_refuses_staged_runner_and_metadata_before_teardown(self):
        from search.operations.deployment import teardown
        from search.operations.deployment.release import peer

        self.a_routed_catalog()
        plan = json.loads(
            self.path("catalogs", ROUTED, "plan.json").read_bytes()
        )
        self.write("index-candidate.json", plan)
        lease = {
            "catalog_project": plan["project"],
            "manifest_sha256": plan["manifest_sha256"],
        }
        with (
            locked_state(self.config) as store,
            teardown._Docker(self.docker) as docker,
            patch.object(local_status, "recorded_activation", return_value={}),
            patch.object(peer, "_release", return_value={"lease.json": lease}),
            patch.object(
                lifecycle, "_candidate", return_value=plan
            ) as candidate,
        ):
            with self.assertRaisesRegex(
                ValueError, "staged_embedding_running"
            ):
                lifecycle._check_outgoing_catalog(store, docker)
            staged = self.ids[OLD]["ollama-embedding"]
            self.docker.containers[staged]["status"] = "exited"
            candidate.return_value = {**plan, "manifest_sha256": "b" * 64}
            with self.assertRaisesRegex(ValueError, "pending_candidate"):
                lifecycle._check_outgoing_catalog(store, docker)
            candidate.return_value = plan
            lifecycle._check_outgoing_catalog(store, docker)
        self.assertTrue(self.path("active.json").is_file())
        self.assertEqual([], self.docker.stops())
        self.assertEqual([], self.receipts())

    def test_cutover_requires_complete_target(self):
        from search.operations.deployment import cutover_catalog, teardown

        self.slot(OLD, runtime=False)
        plan = json.loads(self.path("catalogs", OLD, "plan.json").read_bytes())
        with (
            locked_state(self.config) as store,
            teardown._Docker(self.docker) as docker,
            patch.object(lifecycle, "_candidate", return_value=plan),
            patch.object(lifecycle, "_index_plan", return_value=plan),
            patch.object(
                cutover_catalog,
                "lock_for_plan",
                return_value=contextlib.nullcontext(),
            ),
            self.assertRaisesRegex(ValueError, "target_catalog_unready"),
        ):
            lifecycle._check_target_catalog(self.config, store, ".", docker)
        self.assertEqual([], self.docker.calls)

    def cutover_pair(
        self,
        *,
        outgoing_project=DEFAULT_SESSION_PROJECT,
        target_project="target-sessions",
    ):
        from search.operations.catalog import query
        from search.operations.deployment import cutover_catalog, edge_tls

        self.fresh(model_digit="a", session_project=outgoing_project)
        outgoing, docker = self.config, self.docker
        current = self.slot(ROUTED)
        plan = {"project": project(ROUTED), "revision": REVISION, **BUNDLE}
        self.path("inference").mkdir(mode=0o700)
        gpu = "depositar-ai-inference-" + "d" * 12
        release_id = docker.container(
            "depositar-ai-" + RELEASE, "filtered-embedding"
        )
        inference_id = docker.container(gpu, "ollama")
        holders = (current["ollama-embedding"], release_id, inference_id)
        for identifier in holders:
            docker.containers[identifier]["volume"] = outgoing.model_volume
        gpu_network = {"name": gpu + "_inference"}
        self.outgoing_inference_network = gpu_network
        records = {
            "compose.json": {
                "name": "depositar-ai-" + RELEASE,
                "networks": {"existing-inference": gpu_network},
            },
            "complete.json": {
                "container_ids": {"filtered-embedding": release_id}
            },
        }

        self.fresh(model_digit="b", session_project=target_project)
        self.outgoing, self.docker = outgoing, docker
        incoming = self.slot(OLD, legacy=False)
        runtime = json.loads(
            self.path("catalogs", OLD, "runtime.json").read_bytes()
        )
        docker.containers[incoming["ollama-embedding"]]["volume"] = (
            self.config.model_volume
        )
        for owner, name, value in (
            (lifecycle, "_check_outgoing_catalog", (plan, records)),
            (lifecycle, "_candidate", BUNDLE),
            (lifecycle, "_index_plan", {**plan, "project": project(OLD)}),
            (lifecycle, "_sealed_cutover_context", {}),
            (cutover_catalog, "lock_for_plan", contextlib.nullcontext()),
            (query, "read_authority", {"runtime": runtime}),
            (
                inference,
                "_recorded_slot_proofs",
                [SimpleNamespace(container_id=inference_id)],
            ),
            (edge_tls, "cutover_generation", None),
            (
                source_bundle,
                "committed_source_plan",
                {"services": {"reranker": {"source_sha256": RERANKER_SOURCE}}},
            ),
        ):
            self.enterContext(patch.object(owner, name, return_value=value))

    def model_cutover(self):
        return lifecycle.preflight_model_cutover(
            self.outgoing, self.config, docker_runner=self.docker
        )

    def assert_cutover_refusal(self, code):
        with self.assertRaisesRegex(
            lifecycle.ProductLifecycleError, f"^{code}$"
        ) as raised:
            self.model_cutover()
        report = cli._failure_report(
            raised.exception, "preflight-model-cutover"
        )
        self.assertEqual(code, report["error_code"])
        self.assertIs(report["active_changed"], False)

    def test_model_cutover_refuses_shared_session_project(self):
        self.cutover_pair(
            outgoing_project="shared-sessions",
            target_project="shared-sessions",
        )
        self.assert_cutover_refusal("product_cutover_session_project_shared")
        self.assertEqual([], self.docker.calls)

    def test_model_cutover_refuses_two_default_session_projects(self):
        self.cutover_pair(target_project=DEFAULT_SESSION_PROJECT)
        self.assertNotIn("session_project", self.outgoing.to_dict())
        self.assertNotIn("session_project", self.config.to_dict())
        self.assert_cutover_refusal("product_cutover_session_project_shared")
        self.assertEqual([], self.docker.calls)

    def test_model_cutover_refuses_retained_inference_project(self):
        self.cutover_pair()
        slot = inference.planned_slot(self.config, REVISION, RERANKER_SOURCE)
        (self.outgoing.state_root / "inference" / slot).mkdir(mode=0o700)
        owner = inference.PROJECT_PREFIX + slot
        # An exited container still occupies the Compose project name.
        container = self.docker.container(owner, "reranker")
        self.docker.containers[container]["status"] = "exited"
        self.assert_cutover_refusal("product_cutover_runtime_project_in_use")

    def test_model_cutover_allows_inference_project_it_will_stop(self):
        self.cutover_pair()
        slot = inference.planned_slot(self.config, REVISION, RERANKER_SOURCE)
        (self.outgoing.state_root / "inference" / slot).mkdir(mode=0o700)
        owner = inference.PROJECT_PREFIX + slot
        self.outgoing_inference_network["name"] = owner + "_inference"
        self.docker.network(owner + "_inference", owner)
        self.assertEqual("model_cutover_ready", self.model_cutover()["status"])

    def test_model_cutover_refuses_retained_release_project(self):
        self.cutover_pair()
        slot = "release-" + BUNDLE["bundle_id"][:12] + "-" + REVISION[:12]
        releases = self.outgoing.state_root / "releases"
        releases.mkdir(mode=0o700)
        (releases / slot).mkdir(mode=0o700)
        owner = "depositar-ai-" + slot
        self.docker.network(owner + "_website", owner)
        self.assert_cutover_refusal("product_cutover_runtime_project_in_use")

    def test_model_cutover_refuses_retained_session_network_lookalike(self):
        self.cutover_pair(outgoing_project="sessions-depositar-ai-gateway")
        owner = self.outgoing.session_project
        self.docker.network(owner + "_private", owner)
        self.assert_cutover_refusal(
            "product_cutover_session_network_collision"
        )

    def test_model_cutover_refuses_unhealthy_target_opensearch(self):
        self.cutover_pair()
        search = self.ids[OLD]["opensearch-search"]
        self.docker.containers[search]["health"] = "unhealthy"
        with self.assertRaisesRegex(
            policy.RuntimeError, "^catalog_runtime_not_healthy$"
        ):
            self.model_cutover()

    def test_model_cutover_names_started_operation_in_either_root(self):
        outgoing = self.config
        self.fresh(session_project="target-sessions")
        target = self.config
        for config, side, command in (
            (target, "target", "build-images"),
            (outgoing, "outgoing", "start-inference"),
        ):
            with self.subTest(side=side):
                self.config = config
                self.write(
                    "op-" + "c" * 32 + ".json",
                    {
                        "schema_version": 1,
                        "operation": command,
                        "source_revision": REVISION,
                        "status": "started",
                        "active_changed": False,
                    },
                )
                with self.assertRaisesRegex(
                    ValueError, "product_cutover_operation_started"
                ) as raised:
                    lifecycle.preflight_model_cutover(
                        outgoing, target, docker_runner=self.docker
                    )
                report = cli._failure_report(
                    raised.exception, "preflight-model-cutover"
                )
                self.assertEqual(side, report["cutover_state"])
                self.assertEqual(command, report["interrupted_operation"])
        self.assertEqual([], self.docker.calls)

    def test_model_cutover_refuses_foreign_holders_of_either_volume(self):
        self.cutover_pair()
        foreign = self.docker.container("benchmark", "ollama-embedding")
        for config in (self.outgoing, self.config):
            self.docker.containers[foreign]["volume"] = config.model_volume
            with (
                self.subTest(volume=config.model_volume),
                self.assertRaisesRegex(
                    ValueError, "product_cutover_model_volume_in_use"
                ),
            ):
                self.model_cutover()

    def test_model_cutover_is_ready_with_distinct_projects_and_known_holders(
        self,
    ):
        self.cutover_pair()
        foreign = self.docker.container("benchmark", "ollama-embedding")
        self.docker.containers[foreign].update(
            volume=self.outgoing.model_volume, status="exited"
        )
        report = self.model_cutover()
        self.assertEqual("model_cutover_ready", report["status"])
        self.assertIs(report["active_changed"], False)
        self.assertEqual([], self.docker.stops())

    def test_model_volume_cutover_and_rollback_preserve_catalog_slots(self):
        granite = self.config
        host = self.docker
        granite_slot = self.slot(OLD, legacy=False)
        self.write("index-candidate.json", {"project": project(OLD)})
        self.refused("candidate")
        self.fresh()
        gemma, self.docker = self.config, host
        gemma_slot = self.slot(ROUTED, legacy=False)
        self.write("index-candidate.json", {"project": project(ROUTED)})
        slots = (
            (granite, OLD, granite_slot, self.model_mount("a")),
            (gemma, ROUTED, gemma_slot, self.model_mount("b")),
        )
        records = {
            path: path.read_bytes()
            for config, name, _, _ in slots
            for path in (
                config.state_root / "index-candidate.json",
                config.state_root / "catalogs" / name / "runtime.json",
            )
        }
        # The ordinary outage stops have already removed both releases and
        # inference. The two catalogs still share the daemon.
        for outgoing, incoming in (slots, slots[::-1]):
            with self.subTest(incoming=incoming[1]):
                with self.assertRaisesRegex(
                    runtime_docker.InferenceError,
                    "inference_gpu_ownership_blocked",
                ):
                    self.check_inference_start(incoming, slots)
                stopped = self.set_embedding(outgoing, start=False)
                started = self.set_embedding(incoming, start=True)
                self.assertEqual(
                    "catalog_embedding_stopped", stopped["status"]
                )
                self.assertEqual(
                    "catalog_embedding_running", started["status"]
                )
                self.assertFalse(
                    self.set_embedding(incoming, start=True)["changed"]
                )
                self.check_inference_start(incoming, slots)
        self.assertEqual(
            records, {path: path.read_bytes() for path in records}
        )
        self.assertEqual(
            set(granite_slot.values()) | set(gemma_slot.values()),
            set(host.containers),
        )

    def set_embedding(self, slot, *, start):
        config, name, _, _ = slot
        return lifecycle.set_catalog_embedding(
            config, slot=name, start=start, docker_runner=self.docker
        )

    def test_failed_target_inference_restores_outgoing_catalog_and_route(self):
        granite = (self.config, OLD, self.slot(OLD), self.model_mount("a"))
        original_plan = json.loads(
            self.path("catalogs", OLD, "plan.json").read_bytes()
        )
        self.write(
            "index-candidate.json", {**original_plan, "schema_version": 1}
        )
        daemon = self.docker
        self.fresh()
        self.docker = daemon
        gemma = (self.config, ROUTED, self.slot(ROUTED), self.model_mount("b"))
        self.set_embedding(granite, start=False)
        failure = "inference_gpu_ownership_blocked"
        with (
            patch.object(
                inference,
                "start_private_inference",
                side_effect=runtime_docker.InferenceError(failure),
            ),
            self.assertRaisesRegex(ValueError, failure),
        ):
            lifecycle.start_inference(gemma[0])
        self.assertFalse(self.path("gateway").exists())
        self.assertFalse(self.path("inference").exists())

        self.set_embedding(gemma, start=False)
        self.set_embedding(granite, start=True)
        self.check_inference_start(granite, (granite, gemma))
        self.config = granite[0]
        with locked_state(self.config) as store:
            selected = lifecycle._index_plan(store, original_plan, REVISION)
        self.assertEqual(project(OLD), selected["project"])
        self.route(self.release(RELEASE, OLD))
        active = json.loads(self.path("active.json").read_bytes())
        self.assertEqual("depositar-ai-" + RELEASE, active["release_project"])

    @staticmethod
    def model_mount(digit):
        digests = ModelDigests(*([digit * 64] * 3))
        return local_volume_proof(model_volume_name(digests))

    def check_inference_start(self, incoming, slots):
        rows = []
        for _, _, roles, mount in slots:
            identifier = roles["ollama-embedding"]
            if identifier not in self.docker.running():
                continue
            row = volume_container(mount)
            row["Id"] = identifier
            row["Mounts"][0].update(Destination="/models", RW=False)
            row["HostConfig"].update(
                MountSpecsCount=1,
                VolumeMounts=[
                    {
                        "Source": mount.name,
                        "Target": "/models",
                        "ReadOnly": True,
                        "NoCopy": True,
                        "Subpath": "cache/models/embedding",
                        "DriverConfigPresent": False,
                    }
                ],
            )
            rows.append(row)
        config = replace(incoming[0], model_volume=incoming[3].name, gpus=GPUS)
        actual = gpu_collect.run_gpu_ownership(
            config, runner=LocalVolumeRunner(rows)
        )
        expected = (
            "gpu_ownership_mount_inventory_mismatch"
            if any(
                row["Mounts"][0]["Name"] != config.model_volume for row in rows
            )
            else "gpu_ownership_verified"
        )
        self.assertEqual(expected, actual["code"])
        inference._gpu(config, (), LocalVolumeRunner(rows))

    def test_cannot_stop_the_embedding_runner_of_a_routed_catalog(self):
        self.a_routed_catalog()
        with self.assertRaisesRegex(
            catalog_stop.CatalogStopError, "catalog_stop_routed"
        ):
            lifecycle.set_catalog_embedding(
                self.config,
                slot=ROUTED,
                start=False,
                docker_runner=self.docker,
            )
        self.assertEqual([], self.docker.stops())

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
            for role in catalog_stop.ORDER:
                docker.call(["stop", "--time", "30", self.ids[OLD][role]])
            self.assertEqual([project(OLD)], host._inventory(docker, routed))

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

    # Retirement -----------------------------------------------------------

    @staticmethod
    def retired_slot(index):
        return f"{index:012x}-{REVISION[:12]}"

    @staticmethod
    def index_compose(volume):
        return {
            "services": {
                "opensearch-search": {
                    "volumes": [
                        {
                            "type": "volume",
                            "source": volume_policy.ALIAS,
                            "target": volume_policy.TARGET,
                            "volume": {"nocopy": True},
                        }
                    ]
                }
            },
            "volumes": {
                volume_policy.ALIAS: {"external": True, "name": volume}
            },
        }

    def add_retirement_slot(self, index, *, stopped=True, legacy=False):
        name = self.retired_slot(index)
        ids = self.slot(name)
        work = self.path("catalogs", name)
        volume = project(name) + "-index"
        compose = self.index_compose(volume)
        identity = {
            "schema_version": 1,
            "project": project(name),
            "revision": REVISION,
            "bundle_id": name[:12] + "1" * 52,
            "manifest_sha256": BUNDLE["manifest_sha256"],
            "compose_sha256": execution.digest_record(compose),
            "security_material_sha256": "b" * 64,
            "active_changed": False,
        }
        base = "catalogs/" + name + "/"
        self.write(
            base + "plan.json",
            {
                **identity,
                "work_root": str(work),
                "data_root": str(work / "data"),
                "compose_file": str(work / "compose.json"),
                "bundle_path": "/history/sha256-" + identity["bundle_id"],
                "document_count": 7,
            },
            replace=True,
        )
        runtime = json.loads((work / "runtime.json").read_bytes())
        runtime.update({k: v for k, v in identity.items() if k not in runtime})
        self.write(base + "runtime.json", runtime, replace=True)
        self.write(base + "compose.json", compose)
        self.add_index_volume(base, work, identity, compose)
        self.docker.containers[ids["opensearch-search"]]["volume"] = volume
        self.write(
            base + "vector-cache/manifest.json",
            {
                "schema_version": 1,
                "source": identity,
                "entries": [{"record_sha256": "f" * 64}],
            },
        )
        (work / "vector-cache" / "manifest.json").chmod(0o400)
        blob = work / "vector-cache" / ("f" * 64 + ".json")
        blob.write_text("fixture vector")
        blob.chmod(0o400)
        if stopped:
            with (
                patch.object(catalog_stop._Stop, "_remove", return_value={})
                if legacy
                else contextlib.nullcontext()
            ):
                with (
                    locked_state(self.config) as store,
                    catalog_stop.session(
                        self.config, store, name, docker_runner=self.docker
                    ) as stop,
                    operation(store, "stop-catalog", REVISION),
                ):
                    stop.run()
            os.utime(work / "stopped.json", ns=(index * 10**9,) * 2)
        return name

    def add_index_volume(self, base, work, identity, compose):
        sealed = volume_policy.identity(
            identity,
            compose=compose,
            work_root=work,
            data_root=work / "data",
            uid=os.geteuid(),
            gid=os.getegid(),
        )
        helper = "sha256:" + "c" * 64
        mountpoint = self.path("docker-fixture", sealed["name"], "_data")
        mountpoint.mkdir(parents=True)
        metadata = {
            "name": sealed["name"],
            "driver": "local",
            "scope": "local",
            "options": {},
            "labels": volume_policy.labels(sealed),
            "created_at": "fixture-date",
            "mountpoint": str(mountpoint),
        }
        self.write(base + "admin-image.json", {"image_id": helper})
        self.write(
            base + "volume-started.json", volume_policy.started(sealed, helper)
        )
        self.write(
            base + "volume.json",
            volume_policy.expected_receipt(sealed, helper, metadata),
        )
        self.docker.volumes[sealed["name"]] = metadata.copy()

    def retire(self, *, dry_run=False):
        return lifecycle.retire_catalogs(
            self.config, dry_run=dry_run, docker_runner=self.docker
        )

    def retirement_batch(self, *, legacy=False):
        result = self.add_retirement_slot(1, legacy=legacy)
        self.add_retirement_slot(2)
        self.add_retirement_slot(3)
        return result

    def failed_helper(self, slot, *, record_id=None, terminal=True):
        image = "sha256:" + "e" * 64
        run_id = "7" * 32
        plan = json.loads(self.path("catalogs", slot, "plan.json").read_text())
        base = "catalogs/" + slot + "/vector-operations/" + run_id + "/"
        identity = {
            key: plan[key]
            for key in (
                "project",
                "revision",
                "bundle_id",
                "manifest_sha256",
                "compose_sha256",
                "security_material_sha256",
            )
        }
        identity.update(
            schema_version=1,
            active_changed=False,
            operation="vector-pass",
            run_id=run_id,
            admin_image_id=image,
            recipe_sha256="d" * 64,
            pass_number=2,
            expected_before_state_sha256="f" * 64,
        )
        helper = self.docker.container("", "admin", image=image)
        self.docker.containers[helper].update(
            status="exited",
            name="/" + project(slot) + "-admin-" + run_id,
            labels={
                policy.LABEL_PREFIX + "admin-project": project(slot),
                policy.LABEL_PREFIX + "admin-run": run_id,
                policy.LABEL_PREFIX + "admin-operation": "vector-pass",
            },
            host={"NetworkMode": "container:" + self.ids[slot]["fess-search"]},
            mounts=[
                {
                    "Type": "bind",
                    "Source": str(self.path("catalogs", slot, "data")),
                }
            ],
        )
        self.write(base + "started.json", {**identity, "status": "started"})
        self.write(
            base + "container.json",
            {**identity, "container_id": record_id or helper},
        )
        if terminal:
            self.write(
                base + "failure.json",
                {
                    **identity,
                    "status": "quarantined",
                    "error_type": "RuntimeError",
                },
            )
        return helper, base

    def test_stop_removes_only_verified_exited_failed_helper(self):
        slot = self.retirement_batch()
        helper, base = self.failed_helper(slot)
        plan_name = "catalogs/" + slot + "/plan.json"
        legacy_plan = json.loads(self.path(plan_name).read_text())
        del legacy_plan["bundle_id"]
        self.write(plan_name, legacy_plan, replace=True)
        self.assertEqual([], self.retire(dry_run=True)["would_retire"])
        report = self.stop(slot)
        self.assertEqual([helper], report["removed"]["helper_container_ids"])
        self.assertNotIn(helper, self.docker.containers)
        self.assertTrue(self.path(base + "container.json").exists())
        self.assertTrue(self.path(base + "failure.json").exists())
        self.assertEqual(slot, self.retire()["retired"][0]["slot"])

    def test_stop_allows_readonly_bind_of_the_recorded_bundle(self):
        slot = self.retirement_batch()
        helper, _ = self.failed_helper(slot)
        bundle_id = slot[:12] + "1" * 52
        bundle = self.path("cache", "bundles", "sha256-" + bundle_id)
        bundle.mkdir(parents=True)
        self.docker.containers[helper]["mounts"].append(
            {"Type": "bind", "Source": str(bundle), "RW": False}
        )
        self.assertEqual(
            [helper], self.stop(slot)["removed"]["helper_container_ids"]
        )
        self.assertTrue(bundle.is_dir())

    def test_stop_refuses_writable_or_unrelated_bundle_bind(self):
        for defect in ("writable", "different_digest", "outside_cache"):
            with self.subTest(defect=defect):
                self.fresh()
                slot = self.retirement_batch()
                helper, _ = self.failed_helper(slot)
                bundle_id = slot[:12] + "1" * 52
                if defect == "different_digest":
                    bundle_id = "4" * 64
                parent = self.path("cache", "bundles")
                if defect == "outside_cache":
                    parent = self.path("unrelated")
                bundle = parent / ("sha256-" + bundle_id)
                bundle.mkdir(parents=True)
                self.docker.containers[helper]["mounts"].append(
                    {
                        "Type": "bind",
                        "Source": str(bundle),
                        "RW": defect == "writable",
                    }
                )
                before = self.receipts()
                with self.assertRaisesRegex(
                    ValueError, "catalog_stop_helper_unsafe"
                ):
                    self.stop(slot)
                self.assertEqual(before, self.receipts())
                self.assertIn(helper, self.docker.containers)

    def test_stop_refuses_unverified_failed_helpers_without_removal(self):
        for defect in (
            "id",
            "terminal",
            "conflicting",
            "running",
            "created",
            "external_bind",
        ):
            with self.subTest(defect=defect):
                self.fresh()
                slot = self.retirement_batch()
                helper, base = self.failed_helper(
                    slot,
                    record_id="9" * 64 if defect == "id" else None,
                    terminal=defect != "terminal",
                )
                if defect == "conflicting":
                    self.write(base + "complete.json", {"status": "completed"})
                row = self.docker.containers[helper]
                if defect in {"running", "created"}:
                    row["status"] = defect
                if defect == "external_bind":
                    external = self.path("foreign")
                    external.mkdir()
                    alias = self.path("catalogs", slot, "alias")
                    alias.symlink_to(external)
                    row["mounts"][0]["Source"] = str(alias)
                before = self.receipts()
                with self.assertRaisesRegex(
                    ValueError, "catalog_stop_helper_unsafe"
                ):
                    self.stop(slot)
                self.assertEqual(before, self.receipts())
                self.assertIn(helper, self.docker.containers)

    def test_stop_refuses_failed_helper_with_other_users(self):
        for reference in ("VolumesFrom", "bind_slot"):
            with self.subTest(reference=reference):
                self.fresh()
                slot = self.retirement_batch()
                helper, _ = self.failed_helper(slot)
                outsider = self.docker.container("unrelated", "backup")
                row = self.docker.containers[outsider]
                row["status"] = "created"
                if reference == "VolumesFrom":
                    row["host"] = {"VolumesFrom": [helper + ":ro"]}
                else:
                    row["mounts"] = [
                        {
                            "Type": "bind",
                            "Source": str(self.path("catalogs", slot)),
                        }
                    ]
                before = self.receipts()
                with self.assertRaisesRegex(
                    ValueError, "catalog_stop_helper_in_use"
                ):
                    self.stop(slot)
                self.assertEqual(before, self.receipts())
                self.assertIn(helper, self.docker.containers)

    def test_stop_requires_verified_bind_sources(self):
        for condition in ("vanished", "unreadable"):
            with self.subTest(condition=condition):
                self.fresh()
                slot = self.add_retirement_slot(1, stopped=False)
                volume = project(slot) + "-index"
                outsider = self.docker.container("unrelated", "backup")
                source = self.path("parent", "mounted")
                source.mkdir(parents=True)
                self.docker.containers[outsider]["mounts"] = [
                    {"Type": "bind", "Source": str(source)}
                ]
                if condition == "vanished":
                    source.rmdir()
                else:
                    source.parent.chmod(0)
                try:
                    with self.assertRaisesRegex(
                        ValueError, "catalog_stop_bind_unverified"
                    ):
                        self.stop(slot)
                finally:
                    source.parent.chmod(0o700)
                self.assertEqual([], self.docker.stops())
                self.assertIn(volume, self.docker.volumes)
                self.assert_mount_failure("stop-catalog", "catalog_stop")
                source.mkdir(exist_ok=True)
                self.assertEqual("catalog_stopped", self.stop(slot)["status"])
                self.assertIn(volume, self.docker.volumes)

    def assert_mount_failure(self, operation_name, error_prefix):
        receipt = json.loads(
            self.path(operation_name + "-failure.json").read_text()
        )
        self.assertEqual(
            {
                "schema_version": 1,
                "operation": operation_name,
                "status": "failed",
                "error_code": error_prefix + "_bind_unverified",
                "active_changed": False,
            },
            receipt,
        )

    def test_retirement_preserves_references_and_two_most_recent(self):
        victim = self.retirement_batch()
        live = self.add_retirement_slot(4, stopped=False)
        rollback = self.add_retirement_slot(0, stopped=False)
        candidate = self.add_retirement_slot(5, stopped=False)
        self.route(self.release(RELEASE, live))
        standby = self.release(OTHER_RELEASE, rollback)
        self.write("gateway-standby/intent.json", {"release_project": standby})
        self.write("index-candidate.json", {"project": project(candidate)})

        report = self.retire(dry_run=True)
        self.assertEqual("catalog_retirement_planned", report["status"])
        self.assertEqual(
            [victim], [row["slot"] for row in report["would_retire"]]
        )
        self.assertEqual(
            {
                live: "live_or_rollback",
                rollback: "live_or_rollback",
                candidate: "candidate",
                self.retired_slot(2): "recent_stopped",
                self.retired_slot(3): "recent_stopped",
            },
            {row["slot"]: row["reason"] for row in report["kept"]},
        )
        self.assertFalse(self.path(catalog_retire.ARCHIVE).exists())
        self.assertTrue(self.path("catalogs", victim).is_dir())
        self.assertIn(project(victim) + "-index", self.docker.volumes)

    def test_retirement_reclaims_index_and_vector_payload_preserving_receipts(
        self,
    ):
        victim = self.retirement_batch()
        root = self.path("catalogs", victim)
        original = (root / "volume.json").read_bytes()
        intents = root / "write-intents"
        intents.mkdir(mode=0o700)
        pending = intents / ("a" * 64 + ".json")
        pending.write_text('{"pending":{"content":["fixture"],"vector":[1]}}')
        pending.chmod(0o600)
        os.link(pending, intents / (".record-" + "b" * 32))
        report = self.retire()
        self.assertEqual("catalogs_retired", report["status"])
        (result,) = report["retired"]
        archived = self.path(result["archive"])
        self.assertFalse(root.exists())
        self.assertNotIn(result["volume"], self.docker.volumes)
        self.assertTrue(
            set(self.ids[victim].values()).isdisjoint(self.docker.containers)
        )
        self.assertEqual(original, (archived / "volume.json").read_bytes())
        self.assertTrue((archived / "retirement.json").exists())
        self.assertEqual(
            ["manifest.json"], os.listdir(archived / "vector-cache")
        )
        self.assertEqual([], os.listdir(archived / "write-intents"))
        self.assertFalse(self.path(CATALOG_RETIREMENT).exists())
        self.assertEqual([], self.retire()["retired"])

    def test_retirement_rejects_nonprivate_write_intent_before_mutation(self):
        for interrupted_at in (None, "_move", "_remove_volume"):
            with self.subTest(interrupted_at=interrupted_at):
                self.fresh()
                victim = self.retirement_batch()
                root = self.path("catalogs", victim)
                journal = self.path(CATALOG_RETIREMENT)
                name = "write-intents/" + "a" * 64 + ".json"
                self.write(
                    f"catalogs/{victim}/{name}",
                    {"pending": {"content": ["fixture"], "vector": [1]}},
                )
                if interrupted_at is not None:
                    with (
                        patch.object(
                            catalog_retire, interrupted_at, side_effect=OSError
                        ),
                        self.assertRaisesRegex(
                            ValueError, "catalog_retire_invalid"
                        ),
                    ):
                        self.retire()
                if interrupted_at == "_remove_volume":
                    archive = json.loads(journal.read_bytes())["archive"]
                    root = self.path(catalog_retire.ARCHIVE, archive)
                pending = root / name
                pending.chmod(0o644)

                for dry_run in (True, False):
                    with (
                        self.subTest(dry_run=dry_run),
                        self.assertRaisesRegex(
                            ValueError, "catalog_retire_invalid"
                        ),
                    ):
                        self.retire(dry_run=dry_run)
                    self.assertTrue(pending.is_file())
                    self.assertIn(
                        project(victim) + "-index", self.docker.volumes
                    )
                    self.assertEqual(
                        interrupted_at is not None, journal.exists()
                    )

    def test_retirement_resumes_after_volume_removal_fails(self):
        victim = self.retirement_batch()
        self.docker.fail_volume_remove = True
        with self.assertRaisesRegex(
            catalog_retire.CatalogRetireError, "catalog_retire_invalid"
        ):
            self.retire()
        self.assertFalse(self.path("catalogs", victim).exists())
        self.assertTrue(self.path(CATALOG_RETIREMENT).exists())
        self.assertEqual(
            [True],
            [
                row["resume"]
                for row in self.retire(dry_run=True)["would_retire"]
            ],
        )
        self.docker.fail_volume_remove = False
        outsider = self.docker.container("unrelated", "backup")
        self.docker.containers[outsider]["mounts"] = [
            {"Type": "bind", "Source": str(self.path(catalog_retire.ARCHIVE))}
        ]
        with self.assertRaisesRegex(
            ValueError, "catalog_retire_volume_in_use"
        ):
            self.retire()
        self.assertIn(project(victim) + "-index", self.docker.volumes)
        self.assertTrue(self.path(CATALOG_RETIREMENT).exists())
        del self.docker.containers[outsider]
        self.assertEqual(victim, self.retire()["retired"][0]["slot"])
        self.assertFalse(self.path(CATALOG_RETIREMENT).exists())

    def test_retirement_resumes_after_volume_is_gone(self):
        victim = self.retirement_batch()
        with (
            patch.object(
                catalog_retire._Target, "prune_payloads", side_effect=OSError
            ),
            self.assertRaisesRegex(
                catalog_retire.CatalogRetireError, "catalog_retire_invalid"
            ),
        ):
            self.retire()
        self.assertNotIn(project(victim) + "-index", self.docker.volumes)
        self.assertEqual(victim, self.retire()["retired"][0]["slot"])

    def test_retirement_refuses_unknown_slot_and_changed_volume(self):
        victim = self.retirement_batch()
        unknown = self.path("catalogs", "unknown")
        unknown.mkdir(mode=0o700)
        with self.assertRaisesRegex(
            catalog_retire.CatalogRetireError, "catalog_retire_invalid"
        ):
            self.retire()
        unknown.rmdir()
        self.docker.volumes[project(victim) + "-index"]["created_at"] = (
            "replacement"
        )
        with self.assertRaisesRegex(
            catalog_retire.CatalogRetireError, "catalog_retire_volume_changed"
        ):
            self.retire()
        self.assertTrue(self.path("catalogs", victim).is_dir())

    def test_retirement_refuses_transaction_lock_and_external_volume_user(
        self,
    ):
        victim = self.retirement_batch()
        with (
            locked_state(self.config) as store,
            operation(store, "sync", REVISION),
        ):
            with self.assertRaisesRegex(
                catalog_stop.CatalogStopError, "catalog_stop_operation_started"
            ):
                catalog_retire.retire(
                    self.config, store, docker_runner=self.docker
                )
        lock = self.path("catalogs", victim, "data/state/operations.lock")
        with lock.open("r+b") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(
                catalog_stop.CatalogStopError, "catalog_stop_busy"
            ):
                self.retire()
        outsider = self.docker.container("unrelated", "search", image="")
        self.docker.containers[outsider]["volume"] = project(victim) + "-index"
        self.assertIn(
            {"slot": victim, "reason": "volume_in_use"},
            [
                {k: row[k] for k in ("slot", "reason")}
                for row in self.retire()["kept"]
            ],
        )
        self.assertTrue(self.path("catalogs", victim).exists())

    def test_retirement_fences_other_writes_while_its_intent_is_durable(self):
        self.retirement_batch()
        self.docker.fail_volume_remove = True
        with self.assertRaises(catalog_retire.CatalogRetireError):
            self.retire()
        with locked_state(self.config) as store:
            with self.assertRaisesRegex(
                ValueError, "product_operation_recovery_required"
            ):
                with operation(store, "sync", REVISION):
                    self.fail(
                        "retirement must finish before another product write"
                    )

    def test_stopped_legacy_v7_retires_without_query_checks(self):
        victim = self.retirement_batch(legacy=True)
        self.write(
            "catalogs/" + victim + "/query-access/ready.json",
            {
                "identity": {"projection_schema": "time-format-v7"},
            },
        )
        with patch(
            "search.operations.catalog.query.read_authority",
            side_effect=AssertionError("stopped slot has no query authority"),
        ):
            self.stop(victim)
            self.assertEqual(victim, self.retire()["retired"][0]["slot"])

    def test_retirement_keeps_legacy_runtime_remnants(self):
        victim = self.retirement_batch(legacy=True)
        report = self.retire()
        self.assertEqual([], report["retired"])
        self.assertEqual(
            "runtime_remaining",
            {row["slot"]: row["reason"] for row in report["kept"]}[victim],
        )

    def test_retirement_dry_run_loads_configuration_through_cli(self):
        victim = self.retirement_batch()
        config = self.config.state_root.parent / "product.json"
        config.write_text(json.dumps(self.config.to_dict()), encoding="utf-8")
        config.chmod(0o600)
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(catalog_retire.images, "_run", self.docker),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = cli.main(
                ["--config", str(config), "retire-catalogs", "--dry-run"]
            )
        self.assertEqual(0, code, stderr.getvalue())
        report = json.loads(stdout.getvalue())
        self.assertEqual("catalog_retirement_planned", report["status"])
        self.assertEqual(
            [victim], [row["slot"] for row in report["would_retire"]]
        )
        self.assertTrue(self.path("catalogs", victim).exists())
        self.assertFalse(self.path(CATALOG_RETIREMENT).exists())

    def test_retirement_matches_the_named_volume_without_its_source(self):
        victim = self.retirement_batch()
        outsider = self.docker.container("unrelated", "backup")
        self.docker.containers[outsider]["mounts"] = [
            {
                "Type": "volume",
                "Name": project(victim) + "-index",
                "Source": "/unavailable/mountpoint",
            }
        ]
        report = self.retire()
        self.assertEqual([], report["retired"])
        self.assertIn(
            "volume_in_use", [item["reason"] for item in report["kept"]]
        )
        self.assertTrue(self.path("catalogs", victim).exists())
        self.assertFalse(self.path(CATALOG_RETIREMENT).exists())

    def test_retirement_allows_the_named_volume_of_another_slot(self):
        victim = self.retirement_batch()
        outsider = self.docker.container("unrelated", "backup")
        volume = project(victim) + "-index"
        self.docker.containers[outsider]["mounts"] = [
            {
                "Type": "volume",
                "Name": project(self.retired_slot(2)) + "-index",
                "Source": self.docker.volumes[volume]["mountpoint"],
            }
        ]
        self.assertEqual(victim, self.retire()["retired"][0]["slot"])

    def test_retirement_refuses_unverifiable_bind_outside_docker_root(self):
        victim = self.retirement_batch()
        outsider = self.docker.container("unrelated", "backup")
        directory = self.path("unreadable")
        directory.mkdir()
        source = directory / "mounted"
        source.mkdir()
        self.docker.containers[outsider]["mounts"] = [
            {"Type": "bind", "Source": str(source)}
        ]
        directory.chmod(0)
        try:
            with self.assertRaisesRegex(
                ValueError, "catalog_retire_bind_unverified"
            ):
                self.retire()
        finally:
            directory.chmod(0o700)
        self.assertTrue(self.path("catalogs", victim).exists())
        self.assertFalse(self.path(CATALOG_RETIREMENT).exists())
        self.assertIn(project(victim) + "-index", self.docker.volumes)
        self.assert_mount_failure("retire-catalogs", "catalog_retire")

    def test_retirement_requires_existing_bind_source(self):
        victim = self.retirement_batch()
        outsider = self.docker.container("unrelated", "backup")
        source = self.path("previous-mount")
        source.mkdir()
        self.docker.containers[outsider]["mounts"] = [
            {"Type": "bind", "Source": str(source)}
        ]
        source.rmdir()
        with self.assertRaisesRegex(
            ValueError, "catalog_retire_bind_unverified"
        ):
            self.retire(dry_run=True)
        self.assertFalse(self.path("retire-catalogs-failure.json").exists())
        with self.assertRaisesRegex(
            ValueError, "catalog_retire_bind_unverified"
        ):
            self.retire()
        self.assert_mount_failure("retire-catalogs", "catalog_retire")
        self.assertTrue(self.path("catalogs", victim).exists())
        self.assertFalse(self.path(CATALOG_RETIREMENT).exists())
        self.assertIn(project(victim) + "-index", self.docker.volumes)
        source.mkdir()
        self.assertEqual(victim, self.retire()["retired"][0]["slot"])

    def test_retirement_refuses_missing_suffix_through_symlink_ancestor(self):
        victim = self.retirement_batch()
        outsider = self.docker.container("unrelated", "backup")
        alias = self.path("bind-alias")
        alias.symlink_to(self.path("catalogs", victim, "data"))
        self.docker.containers[outsider]["mounts"] = [
            {"Type": "bind", "Source": str(alias / "missing" / "child")}
        ]
        with self.assertRaisesRegex(
            ValueError, "catalog_retire_bind_unverified"
        ):
            self.retire()
        self.assertIn(project(victim) + "-index", self.docker.volumes)

    def test_retirement_refuses_unreadable_binds_under_docker_root(self):
        victim = self.retirement_batch()
        volume = project(victim) + "-index"
        mountpoint = Path(self.docker.volumes[volume]["mountpoint"])
        docker_root = mountpoint.parent.parent
        self.docker.daemon["root"] = "/"
        alias = self.path("hidden-volume-alias")
        alias.symlink_to(mountpoint / "child")
        outsider = self.docker.container("unrelated", "backup")
        row = self.docker.containers[outsider]
        docker_root.chmod(0)
        try:
            with self.assertRaises(PermissionError):
                mountpoint.resolve(strict=True)
            self.assertEqual(
                [victim],
                [
                    item["slot"]
                    for item in self.retire(dry_run=True)["would_retire"]
                ],
            )
            for source in (
                alias,
                mountpoint,
                mountpoint.with_name("_data-other"),
            ):
                with self.subTest(source=source):
                    row["mounts"] = [{"Type": "bind", "Source": str(source)}]
                    with self.assertRaisesRegex(
                        ValueError, "catalog_retire_bind_unverified"
                    ):
                        self.retire()
        finally:
            docker_root.chmod(0o700)
        self.assert_mount_failure("retire-catalogs", "catalog_retire")
        self.assertIn(volume, self.docker.volumes)

    def test_retirement_checks_external_bind_paths_and_incomplete_inventory(
        self,
    ):
        victim = self.retirement_batch()
        root = self.path("catalogs", victim)
        outsider = self.docker.container("unrelated", "search")
        row = self.docker.containers[outsider]
        mountpoint = Path(
            self.docker.volumes[project(victim) + "-index"]["mountpoint"]
        )
        nested = mountpoint / "nested"
        nested.mkdir()
        archive = self.path(catalog_retire.ARCHIVE)
        archive.mkdir(mode=0o700)
        alias = self.path("bind-alias")
        alias.symlink_to(root / "data")
        for state, source in (
            ("created", root / "data"),
            ("exited", mountpoint.parent),
            ("exited", nested),
            ("exited", root.parent),
            ("created", alias),
            ("created", archive),
        ):
            with self.subTest(state=state, source=source):
                row.update(
                    status=state,
                    mounts=[{"Type": "bind", "Source": str(source)}],
                )
                report = self.retire()
                self.assertEqual([], report["retired"])
                self.assertIn(
                    "volume_in_use",
                    [item["reason"] for item in report["kept"]],
                )
                self.assertTrue(root.exists())
                self.assertFalse(self.path(CATALOG_RETIREMENT).exists())
        nested.rmdir()
        for source in ("relative", "/invalid\x00path", None):
            with self.subTest(source=source):
                row["mounts"] = [{"Type": "bind", "Source": source}]
                with self.assertRaisesRegex(
                    ValueError, "catalog_retire_invalid"
                ):
                    self.retire()
        lookalike = mountpoint.with_name(mountpoint.name + "-other")
        lookalike.mkdir()
        row["mounts"] = [{"Type": "bind", "Source": str(lookalike)}]
        self.docker.partial_mount_inventory = True
        with self.assertRaisesRegex(ValueError, "catalog_retire_invalid"):
            self.retire()
        self.docker.partial_mount_inventory = False
        self.assertEqual(victim, self.retire()["retired"][0]["slot"])

    def test_retirement_refuses_binding_owner_and_replaced_slot_lock(self):
        victim = self.retirement_batch()
        self.write("binding-owner.json", {})
        with self.assertRaisesRegex(ValueError, "legacy_dual_host_state"):
            self.retire()
        self.path("binding-owner.json").unlink()
        root = self.path("catalogs", victim)
        lock = root / "data/state/operations.lock"
        real_move = catalog_retire._move

        def replace_lock(*args):
            lock.rename(lock.with_suffix(".old"))
            lock.touch(mode=0o600)
            return real_move(*args)

        with patch.object(catalog_retire, "_move", side_effect=replace_lock):
            with self.assertRaisesRegex(ValueError, "catalog_retire_invalid"):
                self.retire()
        self.assertTrue(root.exists())
        self.assertIn(project(victim) + "-index", self.docker.volumes)

    def test_retirement_rechecks_references_after_intent(self):
        victim = self.retirement_batch()
        move = catalog_retire._move

        def publish_reference(store, *args):
            store.write("index-candidate.json", {"project": project(victim)})
            return move(store, *args)

        with patch.object(
            catalog_retire, "_move", side_effect=publish_reference
        ):
            with self.assertRaisesRegex(ValueError, "catalog_retire_pending"):
                self.retire()
        self.assertTrue(self.path("catalogs", victim).exists())
        self.assertIn(project(victim) + "-index", self.docker.volumes)

    def test_retirement_repairs_interrupted_hard_link_publications(self):
        class Interrupted(BaseException):
            pass

        unlink = os.unlink
        for final in (CATALOG_RETIREMENT, "retirement.json"):
            with self.subTest(final=final):
                self.fresh()
                victim = self.retirement_batch()

                def crash_at_unlink(name, *, dir_fd=None):
                    if name.startswith(".record-"):
                        try:
                            info = os.stat(final, dir_fd=dir_fd)
                        except FileNotFoundError:
                            pass
                        else:
                            if (
                                info.st_ino
                                == os.stat(name, dir_fd=dir_fd).st_ino
                            ):
                                raise Interrupted
                    return unlink(name, dir_fd=dir_fd)

                with patch.object(
                    private_io.os, "unlink", side_effect=crash_at_unlink
                ):
                    with self.assertRaises(Interrupted):
                        self.retire()
                directory = self.config.state_root
                if final == "retirement.json":
                    (directory,) = list(
                        (directory / catalog_retire.ARCHIVE).iterdir()
                    )
                self.assertEqual(2, (directory / final).stat().st_nlink)
                self.assertTrue(
                    self.retire(dry_run=True)["would_retire"][0]["resume"]
                )
                self.assertEqual(2, (directory / final).stat().st_nlink)
                self.assertEqual(victim, self.retire()["retired"][0]["slot"])
                self.assertFalse(list(directory.glob(".record-*")))
                self.assertFalse(self.path(CATALOG_RETIREMENT).exists())

    def test_retirement_resume_rejects_different_daemon_or_data_root(self):
        victim = self.retirement_batch()
        self.docker.fail_volume_remove = True
        with self.assertRaisesRegex(ValueError, "catalog_retire_invalid"):
            self.retire()
        for changed in ({"id": "other-daemon"}, {"root": "/other-data"}):
            other = FakeDocker()
            other.daemon.update(changed)
            with self.assertRaisesRegex(
                ValueError, "catalog_retire_daemon_changed"
            ):
                lifecycle.retire_catalogs(self.config, docker_runner=other)
            self.assertFalse(other.volumes)
            self.assertTrue(self.path(CATALOG_RETIREMENT).exists())
        self.assertIn(project(victim) + "-index", self.docker.volumes)
        self.docker.fail_volume_remove = False
        self.assertEqual(victim, self.retire()["retired"][0]["slot"])

    def test_retirement_requires_absolute_daemon_root_on_start_and_resume(
        self,
    ):
        victim = self.retirement_batch()
        volume = project(victim) + "-index"
        saved = self.docker.daemon.copy()
        for proof in ({}, {"root": None}, {"root": ""}, {"root": "relative"}):
            with self.subTest(proof=proof):
                self.docker.daemon = {"id": saved["id"], **proof}
                with self.assertRaisesRegex(
                    ValueError, "catalog_retire_daemon_root_invalid"
                ):
                    self.retire()
                self.assertFalse(self.path(CATALOG_RETIREMENT).exists())
                self.assertTrue(self.path("catalogs", victim).exists())
        self.docker.daemon = saved
        self.docker.fail_volume_remove = True
        with self.assertRaisesRegex(ValueError, "catalog_retire_invalid"):
            self.retire()
        self.docker.daemon["root"] = None
        for _ in range(2):
            with self.assertRaisesRegex(
                ValueError, "catalog_retire_daemon_root_invalid"
            ):
                self.retire()
            self.assertIn(volume, self.docker.volumes)
            self.assertTrue(self.path(CATALOG_RETIREMENT).exists())

    def test_retirement_batch_checks_a_fresh_deadline_per_target(self):
        first = self.retirement_batch()
        latest = self.add_retirement_slot(4)
        second = self.retired_slot(2)
        with patch.object(
            catalog_retire, "monotonic", side_effect=[0, float("inf")]
        ):
            with self.assertRaisesRegex(ValueError, "catalog_retire_invalid"):
                self.retire()
        self.assertFalse(self.path("catalogs", first).exists())
        self.assertFalse(self.path(CATALOG_RETIREMENT).exists())
        self.assertTrue(self.path("catalogs", second).exists())
        self.assertEqual(second, self.retire()["retired"][0]["slot"])
        self.assertTrue(self.path("catalogs", latest).exists())

    def test_retirement_reinspects_volume_after_move(self):
        victim = self.retirement_batch()
        volume = project(victim) + "-index"
        move = catalog_retire._move

        def swap_volume(*args):
            move(*args)
            self.docker.volumes[volume]["created_at"] = "new-identity"

        with patch.object(catalog_retire, "_move", side_effect=swap_volume):
            with self.assertRaisesRegex(
                ValueError, "catalog_retire_volume_changed"
            ):
                self.retire()
        self.assertIn(volume, self.docker.volumes)
        self.assertTrue(self.path(CATALOG_RETIREMENT).exists())

    def test_retirement_refuses_an_unbound_active_record(self):
        victim = self.retirement_batch()
        live = self.add_retirement_slot(4, stopped=False)
        self.write(
            "active.json", {"release_project": self.release(RELEASE, live)}
        )
        with self.assertRaisesRegex(
            catalog_retire.CatalogRetireError, "catalog_retire_invalid"
        ):
            self.retire()
        self.assertTrue(self.path("catalogs", victim).exists())

    def test_retirement_refuses_interrupted_downtime_cutover(self):
        self.retirement_batch()
        self.write("update-preflight.json", {"cutover_status": "site_offline"})
        with self.assertRaisesRegex(
            catalog_retire.CatalogRetireError, "catalog_retire_pending"
        ):
            self.retire()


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
