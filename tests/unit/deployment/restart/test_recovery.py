"""``recover-runtime`` with real private records and a fake Docker host.

The records are the ones the release and inference starts, a gateway
activation and a standby preparation leave. Docker is a small fake that
keeps container states, networks and process starts, so each test shows
which containers start and in which order. The expensive checks the
recovery reuses (model files, images, catalog authority, acceptance
probes) are replaced at their boundary. The host view computes each
layer's process-start proof from the fake containers with the real
fingerprint, so a restarted process passes only through the successors
the recovery recorded.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
import unittest
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from search.operations import lifecycle, local_status
from search.operations.catalog import client_lease, execution, query
from search.operations.config import DEFAULT_SESSION_PROJECT
from search.operations.deployment import (
    composition,
    credentials,
    inference,
    process_identity,
    session_store,
)
from search.operations.deployment.gateway import activation, bindings, switch
from search.operations.deployment.release import controller as release
from search.operations.deployment.release import peer as release_peer
from search.operations.deployment.restart import controller, epoch, host
from search.operations.shared import private_io
from search.operations.state import (
    CATALOG_RETIREMENT,
    locked_state,
    operation_receipts,
)
from tests.unit.deployment.test_composition import product
from tests.unit.deployment.test_session_store import (
    IDENTITY as SESSION_IDENTITY,
)
from tests.unit.deployment.test_session_store import (
    snapshot as session_snapshot,
)

pytestmark = [pytest.mark.integration, pytest.mark.host_runtime]

REVISION, S_REVISION = "a" * 40, "b" * 40
BUNDLE, MANIFEST, SOURCE = "c" * 64, "d" * 64, "e" * 64
R = "depositar-ai-release-" + BUNDLE[:12] + "-" + REVISION[:12]
S = "depositar-ai-release-" + BUNDLE[:12] + "-" + S_REVISION[:12]
CATALOG = "depositar-ai-catalog-" + BUNDLE[:12] + "-" + REVISION[:12]
INFERENCE = "depositar-ai-inference-" + "f" * 12
GATEWAY = composition.GATEWAY_PROJECT
INGRESS = GATEWAY + "_ingress"
RELEASE_ROLES = ("conversation-api", "filtered-embedding", "web")
LAYERS = {
    "catalog": (
        CATALOG,
        ("opensearch-search", "fess-search", "ollama-embedding"),
    ),
    "inference": (INFERENCE, ("answer-model", "reranker", "scope-model")),
    "release": (R, RELEASE_ROLES),
    "standby": (S, RELEASE_ROLES),
    "gateway": (GATEWAY, ("web-nginx",)),
}
ROUTE = b"route R\n"


def digest(value):
    return execution.digest_record(value)


def write(parent_fd, records):
    """Write ``{path: value}``; bytes raw, anything else as JSON."""
    for path, value in records.items():
        *directories, name = path.split("/")
        opened, fd = [], parent_fd
        try:
            for directory in directories:
                fd = private_io.open_child_directory(
                    fd, directory, create=directory not in os.listdir(fd)
                )
                opened.append(fd)
            if type(value) is bytes:
                private_io.write_file(fd, name, value, max_bytes=16384)
            else:
                private_io.write_json(fd, name, value, max_bytes=1024**2)
        finally:
            for descriptor in reversed(opened):
                os.close(descriptor)


class FakeDocker:
    """Containers, networks and process starts of one host."""

    def __init__(self, standby):
        self.containers, self.networks, self.calls = {}, {}, []
        self.clock, self.pid, self.polls = 0, 1000, {}
        self.stuck, self.failing, self.extra = set(), set(), []
        self.ids = {}
        number = 0
        for layer, (project, roles) in LAYERS.items():
            if layer == "standby" and not standby:
                continue
            self.ids[layer] = {}
            for role in roles:
                number += 1
                self.ids[layer][role] = "%064x" % number
                self.containers["%064x" % number] = self.row(
                    project, role, number
                )
        self.attach(standby)
        for identifier in self.containers:
            self.launch(identifier)

    def row(self, project, role, number):
        labels = {
            "com.docker.compose.project": project,
            "com.docker.compose.service": role,
            "com.docker.compose.oneoff": "False",
        }
        return {
            "Id": "%064x" % number,
            "Image": "sha256:%064x" % (1000 + number),
            "Config": {"Labels": labels},
            "HostConfig": {"NetworkMode": "default"},
            "NetworkSettings": {"Networks": {}},
            "RestartCount": 0,
            "State": {},
        }

    def attach(self, standby):
        catalog, gpu = self.ids["catalog"], self.ids["inference"]
        releases = ["release"] + (["standby"] if standby else [])
        apis = [self.ids[name]["conversation-api"] for name in releases]
        members = {
            CATALOG + "_search_backend": [
                catalog["opensearch-search"],
                catalog["fess-search"],
                *apis,
            ],
            INFERENCE + "_inference": [*gpu.values(), *apis],
            INFERENCE + "_ranking": [*gpu.values(), *apis],
            R + "_website": [
                *self.ids["release"].values(),
                self.ids["gateway"]["web-nginx"],
            ],
            INGRESS: [self.ids["gateway"]["web-nginx"]],
        }
        if standby:
            members[S + "_website"] = list(self.ids["standby"].values())
        self.containers[catalog["ollama-embedding"]]["HostConfig"] = {
            "NetworkMode": "container:" + catalog["fess-search"]
        }
        for index, (name, ids) in enumerate(sorted(members.items()), 1):
            self.networks[name] = "%064x" % (5000 + index)
            for identifier in ids:
                self.containers[identifier]["NetworkSettings"]["Networks"][
                    name
                ] = {}

    def attach_sessions(self, root, project):
        self.session_network_name = session_store.network_name(project)
        webs = [roles["web"] for roles in self.ids.values() if "web" in roles]
        # Recovery rejects arbitrary peers before starting any recorded layer.
        for identifier in webs:
            row = self.containers[identifier]
            row["NetworkSettings"]["Networks"][self.session_network_name] = {
                "NetworkID": SESSION_IDENTITY["network"],
            }
        (redis,), self.session_network = session_snapshot(
            root,
            [self.containers[identifier] for identifier in webs],
            project=project,
        )
        self.containers[redis["Id"]] = redis
        self.ids["sessions"] = {session_store.SERVICE: redis["Id"]}
        self.networks[self.session_network_name] = SESSION_IDENTITY["network"]
        self.launch(redis["Id"])

    # Process changes ----------------------------------------------------

    def launch(self, identifier, health="healthy"):
        self.clock += 1
        self.polls[identifier] = 0
        self.pid += 1
        self.containers[identifier]["RestartCount"] = 0
        self.containers[identifier]["State"] = {
            "Status": "running",
            "Running": True,
            "Paused": False,
            "Restarting": False,
            "Dead": False,
            "Pid": self.pid,
            "StartedAt": "2026-12-06T10:%02d:%02d.%dZ"
            % (self.clock // 60, self.clock % 60, self.clock),
            "Health": {"Status": health},
        }

    def restart(self, *layers):
        """``docker restart`` of whole layers, in start order."""
        for layer in layers:
            for identifier in self.ids[layer].values():
                self.launch(identifier)

    def stop(self, *layers):
        for layer in layers:
            for identifier in self.ids[layer].values():
                state = self.containers[identifier]["State"]
                state.update(Status="exited", Running=False, Pid=0)

    # The Docker CLI -----------------------------------------------------

    def __call__(self, argv, *, timeout, environment, **_options):
        arguments = argv[5:]
        self.calls.append(arguments)
        try:
            output = self.answer(arguments)
        except KeyError:
            return SimpleNamespace(stdout=b"", stderr=b"x", returncode=1)
        return SimpleNamespace(stdout=output, stderr=b"", returncode=0)

    def answer(self, arguments):
        if "--quiet" in arguments and arguments[0] == "ps":
            return (SESSION_IDENTITY["container"] + "\n").encode()
        if arguments[0] == "ps":
            rows = [
                {
                    "Id": row["Id"],
                    "Project": row["Config"]["Labels"][
                        "com.docker.compose.project"
                    ],
                    "State": row["State"]["Status"],
                }
                for row in [*self.containers.values(), *self.extra]
            ]
            return b"".join(json.dumps(row).encode() + b"\n" for row in rows)
        if arguments[:2] == ["network", "ls"]:
            if "--filter" in arguments:
                return json.dumps({"Name": self.session_network_name}).encode()
            return b"".join(
                json.dumps({"Name": name}).encode() + b"\n"
                for name in self.networks
            )
        if arguments[:2] == ["network", "inspect"]:
            return json.dumps(
                [self.network(name) for name in arguments[2:]]
            ).encode()
        if arguments[0] == "inspect":
            return json.dumps(
                [self.inspect(item) for item in arguments[1:]]
            ).encode()
        if arguments[0] == "start":
            for identifier in arguments[1:]:
                self.launch(identifier, "starting")
            return b""
        raise AssertionError(arguments)

    def inspect(self, identifier):
        """A started container reports "starting" once, then its health."""
        row = self.containers[identifier]
        health = row["State"].get("Health")
        if row["State"]["Running"] and health["Status"] == "starting":
            self.polls[identifier] += 1
            if identifier in self.failing:
                health["Status"] = "unhealthy"
            elif identifier not in self.stuck and self.polls[identifier] > 1:
                health["Status"] = "healthy"
        return copy.deepcopy(row)

    def network(self, name):
        members = {
            identifier: {}
            for identifier, row in self.containers.items()
            if row["State"]["Running"]
            and name in row["NetworkSettings"]["Networks"]
        }
        if name == getattr(self, "session_network_name", None):
            return {**self.session_network, "Containers": members}
        return {"Name": name, "Id": self.networks[name], "Containers": members}

    def starts(self):
        return [call[1:] for call in self.calls if call[0] == "start"]


@unittest.skipIf(os.geteuid() == 0, "product operator requires non-root")
class RuntimeRecoveryTests(unittest.TestCase):
    standby = True
    standby_catalog = CATALOG
    sessions = False
    session_project = DEFAULT_SESSION_PROJECT

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="depositar-restart-")
        self.addCleanup(temporary.cleanup)
        self.config = replace(
            product(),
            state_root=Path(temporary.name) / "state",
            session_project=self.session_project,
        )
        self.repo = Path(temporary.name)
        self.docker = FakeDocker(self.standby)
        if self.sessions:
            self.docker.attach_sessions(
                self.config.state_root / session_store.DIRECTORY,
                self.session_project,
            )
        self.events, self.sleeps = [], []
        self.write_records()
        self.patch()

    # Records -------------------------------------------------------------

    def rows(self, layer, ids=None):
        ids = self.docker.ids[layer] if ids is None else ids
        return {
            role: self.docker.containers[item] for role, item in ids.items()
        }

    def networks(self, *names):
        return {name: self.docker.networks[name] for name in names}

    def proof(self, layer, network_names):
        ids = dict(self.docker.ids[layer])
        return {
            "container_ids": ids,
            "network_ids": self.networks(*network_names),
            "start_identity_sha256": process_identity.start_identity_sha256(
                self.rows(layer)
            ),
        }

    def release_slot(self, layer, project, revision):
        shared = (
            CATALOG + "_search_backend",
            INFERENCE + "_inference",
            INFERENCE + "_ranking",
            project + "_website",
        )
        compose = {
            "name": project,
            "networks": {"website": {"name": project + "_website"}},
        }
        if self.sessions:
            name = self.docker.session_network_name
            shared += (name,)
            compose["networks"]["sessions"] = {"name": name}
            compose["services"] = {
                "web": {
                    "volumes": [
                        session_store.web_mount(self.config.state_root)
                    ]
                },
            }
        lease = {
            "release_project": project,
            "catalog_project": self.standby_catalog
            if layer == "standby"
            else CATALOG,
            "api_container_id": self.docker.ids[layer]["conversation-api"],
            "network_ids": self.networks(*shared),
        }
        started = {
            "schema_version": 1,
            "revision": revision,
            "project": project,
            "bundle_id": BUNDLE,
            "manifest_sha256": MANIFEST,
            "compose_sha256": digest(compose),
            "image_ids": {
                role: row["Image"] for role, row in self.rows(layer).items()
            },
        }
        complete = {
            **started,
            "status": "private_release_running",
            **self.proof(layer, shared),
            "lease_sha256": client_lease.lease_digest(lease),
        }
        slot = "releases/" + project.removeprefix("depositar-ai-") + "/"
        records = {
            slot + "started.json": started,
            slot + "compose.json": compose,
            slot + "lease.json": lease,
            slot + "complete.json": complete,
        }
        return records, complete, lease

    def binding(self, place, project, revision, complete, lease):
        gateway_compose = {
            "name": GATEWAY,
            "services": {"web-nginx": {"image": "fixture"}},
            "networks": {"route": {"name": project + "_website"}},
        }
        prepared = {
            "schema_version": 1,
            "status": "gateway_prepared",
            "revision": revision,
            "project": GATEWAY,
            "release_project": project,
            "source_manifest_sha256": SOURCE,
            "gateway_image_proof": {
                "image_id": self.rows("gateway")["web-nginx"]["Image"]
            },
            "release_complete_sha256": digest(complete),
            "release_lease_sha256": digest(lease),
            "route_sha256": hashlib.sha256(ROUTE).hexdigest(),
        }
        records = {
            place + "/intent.json": {
                "release_project": project,
                "revision": revision,
            },
            place + "/compose.json": gateway_compose,
            place + "/prepared.json": prepared,
            place + "/routes/candidate.conf": ROUTE,
        }
        return records, prepared, gateway_compose

    def activation_records(self, prepared, gateway_compose, release_proof):
        ids = {
            **self.docker.ids["release"],
            **self.docker.ids["gateway"],
        }
        proof = {
            "container_ids": ids,
            "network_ids": {
                **release_proof["network_ids"],
                **self.networks(INGRESS),
            },
            "start_identity_sha256": process_identity.start_identity_sha256(
                self.rows("gateway", ids)
            ),
        }
        identity = {
            "schema_version": 1,
            "revision": REVISION,
            "project": GATEWAY,
            "release_project": R,
            "bundle_id": BUNDLE,
            "manifest_sha256": MANIFEST,
        }
        complete = {
            **identity,
            **dict.fromkeys(local_status._DIGESTS, "1" * 64),
            **local_status._COMPLETED_FLAGS,
            "source_manifest_sha256": SOURCE,
            "prepared_sha256": digest(prepared),
            "private_release_proof_sha256": digest(release_proof),
            "route_sha256": hashlib.sha256(ROUTE).hexdigest(),
            "probe_run_id": "2" * 32,
            "status": "gateway_active",
            "proof": proof,
            "http_acceptance": {},
        }
        records = {
            "gateway/routes/active.conf": ROUTE,
            "gateway/activation/complete.json": complete,
            "gateway/activation/compose.json": gateway_compose,
            **{
                "gateway/activation/" + name: {"step": name}
                for name in ("intent.json", "created.json", "routed.json")
            },
            **{
                "gateway/activation/probe/" + name: {"probe": name}
                for name in activation.PROBE_FILES
            },
        }
        pointer = {
            **identity,
            "status": "gateway_active",
            "activation_complete_sha256": digest(complete),
            "active_changed": True,
        }
        return records, pointer

    def inference_records(self):
        names = (INFERENCE + "_inference", INFERENCE + "_ranking")
        complete = {
            "project": INFERENCE,
            "status": "runtime_running",
            "image_ids": {
                role: row["Image"]
                for role, row in self.rows("inference").items()
            },
            **self.proof("inference", names),
        }
        # The inference runtime keys its networks by Compose key; the
        # slot's compose.json maps each key to the Docker network name.
        keys = {name.removeprefix(INFERENCE + "_"): name for name in names}
        complete["network_ids"] = {
            key: complete["network_ids"][name] for key, name in keys.items()
        }
        compose = {
            "name": INFERENCE,
            "networks": {key: {"name": name} for key, name in keys.items()},
        }
        slot = "inference/" + INFERENCE.removeprefix("depositar-ai-") + "/"
        return {
            slot + "started.json": {"project": INFERENCE},
            slot + "compose.json": compose,
            slot + "complete.json": complete,
        }, complete

    def write_records(self):
        records, complete, lease = self.release_slot("release", R, REVISION)
        binding, prepared, gateway_compose = self.binding(
            "gateway", R, REVISION, complete, lease
        )
        records.update(binding)
        self.release_proof = {
            key: complete[key] for key in release_peer.RELEASE_PROOF
        }
        routed, pointer = self.activation_records(
            prepared, gateway_compose, self.release_proof
        )
        records.update(routed)
        self.sealed = {
            "release": complete,
            "gateway": routed["gateway/activation/complete.json"]["proof"],
        }
        if self.standby:
            slot, standby, standby_lease = self.release_slot(
                "standby", S, S_REVISION
            )
            records.update(slot)
            records.update(
                self.binding(
                    "gateway-standby", S, S_REVISION, standby, standby_lease
                )[0]
            )
            self.sealed["standby"] = standby
        slot, self.sealed["inference"] = self.inference_records()
        records.update(slot)
        with locked_state(self.config, create=True) as store:
            write(store.fd, records)
            if self.sessions:
                self.write_session_store(store)
            store.write("active.json", pointer)
            store.write("inference-candidate.json", self.sealed["inference"])
            self.receipt(store, "1", "activate-gateway", "staged")
        self.prepared, self.pointer = prepared, pointer

    def write_session_store(self, store):
        root = self.config.state_root / session_store.DIRECTORY
        fd = private_io.open_child_directory(
            store.fd, session_store.DIRECTORY, create=True
        )
        try:
            session_store._provision(
                root, fd, session_store._config(root, self.session_project)
            )
            write(fd, {"identity.json": SESSION_IDENTITY})
        finally:
            os.close(fd)

    def receipt(self, store, number, operation, status):
        changed = operation == "activate-gateway" and status == "staged"
        store.write(
            "op-" + number * 32 + ".json",
            {
                "schema_version": 1,
                "operation": operation,
                "source_revision": REVISION,
                "status": status,
                "active_changed": changed,
                "bundle_id": BUNDLE,
                "manifest_sha256": MANIFEST,
            },
        )

    # Boundaries -----------------------------------------------------------

    def patch(self):
        catalog = self.docker.ids["catalog"]
        self.authority = {
            "catalog_identity": {"fixture": "catalog"},
            "runtime": {
                "container_ids": dict(catalog),
                "network_id": self.docker.networks[
                    CATALOG + "_search_backend"
                ],
            },
        }
        self.context = {
            "plan": {"project": CATALOG, "manifest_sha256": MANIFEST},
            "bundle": SimpleNamespace(bundle_id=BUNDLE),
        }
        self.auth = SimpleNamespace(
            catalog=self.authority,
            key={"fixture": "key"},
            source_plan={},
            images={
                "source_manifest_sha256": SOURCE,
                "images": {"web-nginx": self.prepared["gateway_image_proof"]},
            },
            own_images=True,
            gpu={},
        )
        runtime = SimpleNamespace(
            docker="runtime-docker",
            verify_client=lambda: None,
            render=lambda revision: {},
            gpu_compose={},
            gpu_images={},
            host_args=(),
        )
        values = (
            (lifecycle, "revision", REVISION),
            (
                lifecycle,
                "_candidate",
                {
                    "source_revision": REVISION,
                    "bundle_id": BUNDLE,
                    "manifest_sha256": MANIFEST,
                },
            ),
            (lifecycle, "_index_plan", self.context["plan"]),
            (execution, "load_context", self.context),
            (
                execution,
                "load_images",
                {
                    role: {"image_id": row["Image"]}
                    for role, row in self.rows("catalog").items()
                },
            ),
            (activation, "_read_authorities", self.auth),
            (activation, "_open_runtime", runtime),
            (activation, "_gateway_image", {"Id": "gateway-image"}),
            (activation, "_check_authorities", None),
            (switch.gateway_runtime, "_plan", None),
            (inference, "_source_revision", None),
            (query, "read_authority", self.authority),
            (credentials, "read_api_key_authority", {"fixture": "key"}),
            (release_peer, "load_recorded", SimpleNamespace(project=S)),
            (
                controller.release_probe,
                "verify_private_release",
                {"status": "ready", "readiness_verified": True},
            ),
        )
        for owner, name, value in values:
            mock.patch.object(owner, name, return_value=value).start()
        effects = (
            (execution, "operation_lock", lambda context: nullcontext()),
            (query, "verify_authority", self.verify_authority),
            (release, "_accept_probe", self.release_probe),
            (activation, "_accept", self.gateway_probe),
            (activation, "_RoutedHost", self.host_class()),
        )
        for owner, name, effect in effects:
            mock.patch.object(owner, name, side_effect=effect).start()
        self.addCleanup(mock.patch.stopall)

    def verify_authority(self, context, *, observe_runtime):
        observe_runtime()
        return self.authority

    def release_probe(self, inputs, revision, proof):
        self.events.append(("release-probe", proof["container_ids"]))

    def gateway_probe(self, probe, runtime, auth, identity, fd, path):
        self.events.append("gateway-probe")
        records = {
            name: private_io.canonical({name: identity["probe_run_id"]})
            for name in activation.PROBE_FILES
        }
        for name, raw in records.items():
            private_io.write_file(fd, name, raw, max_bytes=16384)
        return {"status": "ready"}, records

    def require(self, layer):
        """Prove one layer as its validator does: same start or successor."""
        sealed = self.sealed[layer]
        rows = self.rows(layer, sealed["container_ids"])
        if any(not row["State"]["Running"] for row in rows.values()) or (
            process_identity.start_identity_sha256(rows)
            != sealed["start_identity_sha256"]
        ):
            raise release.ReleaseError("release_inference_receipt_changed")

    def host_class(self):
        fixture = self

        class Host:
            """The host view: inference, the standby peer, then R."""

            def __init__(self, *args, peer=None, **kwargs):
                self.peer, self.lease, self.last = peer, None, None
                self.docker = "runtime-docker"
                fixture.events.append(("host", kwargs["gateway_id"], peer))

            def verify_peer_authority(self):
                pass

            def verify_gpu_ownership(self, config, runner):
                pass

            def observe(self, *args, **kwargs):
                fixture.require("inference")
                if self.peer is not None:
                    fixture.require("standby")
                fixture.require("release")
                proof = copy.deepcopy(fixture.sealed["gateway"])
                proof["start_identity_sha256"] = (
                    process_identity.start_identity_sha256(
                        fixture.rows("gateway", proof["container_ids"])
                    )
                )
                self.last = ({"fixture": "gpu"}, proof)
                return {}, [], {}

        return Host

    # Running it -----------------------------------------------------------

    def reset(self):
        """A fresh fixture for the next subtest."""
        mock.patch.stopall()
        self.setUp()

    def recover(self):
        return lifecycle.recover_runtime(
            self.config,
            repo_root=self.repo,
            docker_runner=self.docker,
            http_probe=lambda *args, **kwargs: None,
            sleep=self.sleeps.append,
        )

    def failed(self, code):
        with self.assertRaises(controller.RestartError) as raised:
            self.recover()
        self.assertEqual((code,), raised.exception.args)

    def refused(self, code):
        """A refusal before the receipt changes nothing."""
        before = self.receipts()
        self.failed(code)
        self.assertEqual(before, self.receipts())
        self.assertEqual([], self.docker.starts())
        self.assertFalse((self.config.state_root / epoch.ROOT).exists())

    def receipts(self):
        with locked_state(self.config) as store:
            return operation_receipts(store)

    def epochs(self):
        with locked_state(self.config) as store:
            return [epoch.read(store, name) for name in epoch.names(store)]

    def status(self):
        return lifecycle.status(self.config)


class SessionRecoveryTests(RuntimeRecoveryTests):
    sessions = True
    session_project = "rehearsal-sessions"

    def test_starts_recorded_store_before_release_and_keeps_its_identity(self):
        self.docker.stop("sessions", "release", "standby", "gateway")
        result = self.recover()
        self.assertEqual(
            self.docker.starts()[0], [SESSION_IDENTITY["container"]]
        )
        self.assertEqual(result["status"], "runtime_recovered")
        self.assertNotIn("sessions", result["recovered_layers"])

    def test_store_identity_mismatch_refuses_before_start(self):
        self.docker.stop("sessions", "release", "standby", "gateway")
        self.docker.containers[SESSION_IDENTITY["container"]]["Image"] = (
            "sha256:" + "8" * 64
        )
        self.refused("runtime_recovery_image_changed")

    def test_missing_aof_refuses_before_any_routed_or_maintenance_start(self):
        self.docker.stop("sessions", "release", "standby", "gateway")
        aof = self.config.state_root / "sessions" / "data" / "appendonlydir"
        aof.rename(aof.with_name("retained-aof"))
        self.refused("release_session_store_unverified")
        self.clear_route()
        self.refused("release_session_store_unverified")

    def test_maintenance_recovers_the_same_store_without_an_active_pointer(
        self,
    ):
        self.clear_route()
        self.docker.stop("sessions", "release", "standby", "gateway")
        result = self.recover()
        self.assertEqual(result["status"], "session_store_recovered")
        self.assertEqual(
            self.docker.starts(), [[SESSION_IDENTITY["container"]]]
        )
        self.assertTrue(
            self.docker.inspect(SESSION_IDENTITY["container"])["State"][
                "Health"
            ]["Status"]
            == "healthy"
        )
        self.assertFalse((self.config.state_root / "active.json").exists())
        self.assertEqual(self.epochs(), [])

    def clear_route(self):
        root = self.config.state_root
        (root / "active.json").unlink()
        for name in (bindings.ROUTED, bindings.STANDBY):
            (root / name).rename(root.parent / name)


class RecoveryTests(RuntimeRecoveryTests):
    def test_docker_restart_of_each_layer_records_only_its_successors(self):
        for layer, recovered in (
            ("catalog", []),
            ("inference", ["inference"]),
            ("release", ["release", "gateway"]),
            ("standby", ["standby"]),
            ("gateway", ["gateway"]),
        ):
            with self.subTest(layer=layer):
                self.reset()
                self.docker.restart(layer)
                report = self.recover()
                self.assertEqual(recovered, report["recovered_layers"])
                self.assertEqual([], report["started_container_ids"])
                self.assertEqual([], self.docker.starts())
                ((_intent, complete),) = self.epochs()
                self.assertEqual(
                    recovered,
                    [entry["layer"] for entry in complete["successors"]],
                )

    def test_host_reboot_restarts_all_layers(self):
        self.docker.restart(*LAYERS)
        report = self.recover()
        self.assertEqual(
            ["inference", "release", "standby", "gateway"],
            report["recovered_layers"],
        )
        self.assertEqual("runtime_recovered", report["status"])
        self.assertEqual("epoch-0001", report["epoch"])
        # Explicit warmup and search through R; S only needs readiness.
        self.assertIn(
            ("release-probe", self.docker.ids["release"]), self.events
        )
        self.assertEqual("gateway-probe", self.events[-1])
        summary = self.status()
        self.assertEqual("active_recorded", summary["status"])
        self.assertEqual("epoch-0001", summary["runtime_epoch"]["epoch"])
        self.assertEqual(S, summary["runtime_epoch"]["standby_project"])

    def test_a_stopped_stack_starts_layer_by_layer(self):
        self.docker.stop(*LAYERS)
        report = self.recover()
        ids = self.docker.ids
        catalog = ids["catalog"]
        self.assertEqual(
            [
                [catalog["opensearch-search"]],
                [catalog["fess-search"]],
                [catalog["ollama-embedding"]],
                list(ids["inference"].values()),
                list(ids["release"].values()),
                list(ids["standby"].values()),
                list(ids["gateway"].values()),
            ],
            self.docker.starts(),
        )
        self.assertEqual(
            [item for wave in self.docker.starts() for item in wave],
            report["started_container_ids"],
        )
        # Each started container first reported "starting".
        self.assertEqual(
            [host.POLL_SECONDS] * len(self.docker.starts()), self.sleeps
        )
        ((intent, _complete),) = self.epochs()
        self.assertEqual(
            sorted(report["started_container_ids"]),
            intent["stopped_container_ids"],
        )

    def test_the_command_probes_the_website_through_the_gateway(self):
        probes = []

        def accept(http_probe, *args):
            probes.append(http_probe)
            return self.gateway_probe(http_probe, *args)

        with mock.patch.object(activation, "_accept", side_effect=accept):
            lifecycle.recover_runtime(
                self.config,
                repo_root=self.repo,
                docker_runner=self.docker,
                sleep=self.sleeps.append,
            )
        self.assertEqual(
            [controller.probe_runtime.verify_gateway_from_image], probes
        )

    def test_recovery_twice_starts_nothing_the_second_time(self):
        self.docker.stop("gateway")
        self.docker.restart("inference")
        first = self.recover()
        second = self.recover()
        self.assertEqual(1, len(self.docker.starts()))
        self.assertEqual([], second["started_container_ids"])
        self.assertEqual(first["recovered_layers"], second["recovered_layers"])
        first_epoch, second_epoch = self.epochs()
        self.assertEqual(
            first_epoch[1]["successors"], second_epoch[1]["successors"]
        )
        self.assertEqual("active_recorded", self.status()["status"])

    def test_later_commands_prove_the_recovered_runtime(self):
        for owner, name, result in (
            (switch, "require_compatible_boundary", None),
            (lifecycle, "_routed_catalog", (self.context["plan"], {}, None)),
        ):
            preflight = mock.patch.object(owner, name, return_value=result)
            preflight.start()
            self.addCleanup(preflight.stop)
        self.docker.restart(*LAYERS)

        def prove(*args, **kwargs):
            for layer in ("inference", "release", "standby", "gateway"):
                self.require(layer)
            return {
                "status": "gateway_active",
                "active_changed": True,
                "activation_performed": True,
                "confers_runtime_authority": True,
            }

        commands = (
            (lifecycle, "_start_release_locked", lifecycle.start_release),
            (switch, "switch_gateway", lifecycle.switch_gateway),
        )
        for owner, name, command in commands:
            with (
                mock.patch.object(owner, name, side_effect=prove),
                self.assertRaises(release.ReleaseError),
            ):
                command(self.config, repo_root=self.repo)
        self.recover()
        for owner, name, command in commands:
            with mock.patch.object(owner, name, side_effect=prove):
                command(self.config, repo_root=self.repo)
        # A further restart is not the attested one.
        self.docker.restart("gateway")
        with (
            mock.patch.object(switch, "switch_gateway", side_effect=prove),
            self.assertRaises(release.ReleaseError),
        ):
            lifecycle.switch_gateway(self.config, repo_root=self.repo)

    def test_a_previous_binding_and_a_single_release_are_both_recovered(
        self,
    ):
        with locked_state(self.config) as store:
            write(
                store.fd,
                {"gateway-standby/previous.json": {"status": "previous"}},
            )
        self.docker.restart("standby")
        self.assertEqual(["standby"], self.recover()["recovered_layers"])


class SingleReleaseTests(RuntimeRecoveryTests):
    standby = False

    def test_routed_release_without_standby(self):
        self.docker.restart("release")
        report = self.recover()
        self.assertIsNone(report["standby_project"])
        self.assertEqual(["release", "gateway"], report["recovered_layers"])
        hosts = [
            event
            for event in self.events
            if type(event) is tuple and event[0] == "host"
        ]
        self.assertEqual(
            [("host", self.docker.ids["gateway"]["web-nginx"], None)], hosts
        )

    def test_pending_retirement_only_fences_recovery_of_its_catalog(self):
        slot = CATALOG.removeprefix("depositar-ai-catalog-")
        intent = {
            "schema_version": 1,
            "slot": slot,
            "archive": slot + "-" + "0" * 32,
            "daemon": {"id": "fixture-daemon", "root": "/docker"},
            "proof": {},
            "vector_bytes": 0,
        }
        with locked_state(self.config) as store:
            store.write(CATALOG_RETIREMENT, intent)
        self.docker.restart("release")
        with self.assertRaisesRegex(
            ValueError, "product_operation_recovery_required"
        ):
            self.recover()
        self.assertEqual([], self.docker.starts())

        slot = "1" * 12 + "-" + "2" * 12
        with locked_state(self.config) as store:
            store.write(
                CATALOG_RETIREMENT,
                {**intent, "slot": slot, "archive": slot + "-" + "0" * 32},
                replace=True,
            )
        self.assertEqual(
            ["release", "gateway"], self.recover()["recovered_layers"]
        )


class StandbyOnAnotherCatalogTests(RuntimeRecoveryTests):
    """After a metadata refresh A may stand by on its own catalog."""

    standby_catalog = (
        "depositar-ai-catalog-" + BUNDLE[:12] + "-" + S_REVISION[:12]
    )

    def test_recovery_refuses_until_the_rollback_window_ends(self):
        self.docker.restart("standby")
        self.refused("runtime_recovery_standby_catalog_differs")


class RefusalTests(RuntimeRecoveryTests):
    def change(self, function):
        with locked_state(self.config) as store:
            function(store)

    def test_local_records_refuse_before_any_change(self):
        def started(store):
            self.receipt(store, "2", "start-release", "started")

        def route(store):
            os.unlink("gateway/routes/active.conf", dir_fd=store.fd)
            write(store.fd, {"gateway/routes/active.conf": b"other\n"})

        def unnamed_network(store):
            path = "inference/" + INFERENCE.removeprefix("depositar-ai-")
            os.unlink(path + "/compose.json", dir_fd=store.fd)
            write(
                store.fd,
                {path + "/compose.json": {"name": INFERENCE, "networks": {}}},
            )

        cases = (
            (
                "switch_open",
                lambda store: os.mkdir(
                    "gateway-switch", 0o700, dir_fd=store.fd
                ),
            ),
            ("operation_started", started),
            (
                "route_required",
                lambda store: os.unlink("active.json", dir_fd=store.fd),
            ),
            (
                "record_missing",
                lambda store: os.unlink(
                    "inference-candidate.json", dir_fd=store.fd
                ),
            ),
            ("records_invalid", route),
            ("records_invalid", unnamed_network),
        )
        for code, function in cases:
            with self.subTest(code=code):
                self.reset()
                self.change(function)
                self.refused("runtime_recovery_" + code)

    def test_revision_candidate_and_epochs_refuse(self):
        with (
            mock.patch.object(lifecycle, "revision", return_value="9" * 40),
            mock.patch.object(lifecycle, "_compatible_candidate"),
        ):
            self.refused("runtime_recovery_revision")
        self.context["bundle"] = SimpleNamespace(bundle_id="0" * 64)
        self.refused("runtime_recovery_candidate_changed")
        self.reset()
        with mock.patch.object(epoch, "MAX_EPOCHS", 0):
            self.refused("runtime_recovery_epoch_limit")
        self.reset()
        self.change(
            lambda store: write(
                store.fd, {epoch.ROOT + "/epoch-0001/other.json": {}}
            )
        )
        before = self.receipts()
        self.failed("runtime_recovery_epoch_invalid")
        self.assertEqual(before, self.receipts())

    def test_unexpected_docker_state_refuses_before_any_change(self):
        ids = self.docker.ids

        def extra(docker, state="running"):
            row = docker.row(R, "web", 9000)
            row["State"] = {"Status": state}
            return row

        def update(layer, role, **changes):
            def apply(docker):
                row = docker.containers[ids[layer][role]]
                for key, value in changes.items():
                    target = row["State"] if key in row["State"] else row
                    target[key] = value

            return apply

        cases = (
            ("container_unknown", lambda d: d.extra.append(extra(d))),
            (
                "project_unknown",
                lambda d: d.extra.append(
                    dict(
                        extra(d),
                        Config={
                            "Labels": {
                                "com.docker.compose.project": (
                                    "depositar-ai-release-other"
                                )
                            }
                        },
                    )
                ),
            ),
            (
                "container_missing",
                lambda d: d.containers.pop(ids["gateway"]["web-nginx"]),
            ),
            (
                "image_changed",
                update("inference", "reranker", Image="sha256:" + "0" * 64),
            ),
            ("container_crashed", update("release", "web", RestartCount=1)),
            (
                "container_state_ambiguous",
                update("standby", "web", Paused=True),
            ),
            (
                "network_changed",
                lambda d: d.networks.update({INGRESS: "0" * 64}),
            ),
            ("peer_unknown", self.foreign_peer),
            (
                "namespace_stale",
                lambda d: d.launch(ids["catalog"]["fess-search"]),
            ),
            (
                "container_changed",
                lambda d: d.containers[ids["catalog"]["fess-search"]][
                    "Config"
                ]["Labels"].update(
                    {"com.docker.compose.service": "opensearch-search"}
                ),
            ),
        )
        for code, change in cases:
            with self.subTest(code=code):
                self.reset()
                change(self.docker)
                self.refused("runtime_recovery_" + code)

    def foreign_peer(self, docker):
        """A running container of another application on R's website."""
        row = docker.row("other-application", "web", 9002)
        row["NetworkSettings"]["Networks"][R + "_website"] = {}
        docker.containers[row["Id"]] = row
        docker.launch(row["Id"])

    def test_a_stopped_unrecorded_project_is_reported_not_adopted(self):
        row = self.docker.row("depositar-ai-release-old", "web", 9001)
        row["State"] = {"Status": "exited"}
        self.docker.extra.append(row)
        report = self.recover()
        self.assertEqual(
            ["depositar-ai-release-old"],
            report["stopped_unrecorded_projects"],
        )


class FailureTests(RuntimeRecoveryTests):
    def test_a_failure_after_start_keeps_evidence_until_a_later_success(self):
        for code, attribute, polls in (
            ("health_timeout", "stuck", host.HEALTH_POLLS),
            ("container_unhealthy", "failing", 1),
        ):
            with self.subTest(code=code):
                self.reset()
                self.docker.stop("gateway")
                gateway = self.docker.ids["gateway"]["web-nginx"]
                getattr(self.docker, attribute).add(gateway)
                self.failed("runtime_recovery_" + code)
                self.assertEqual(polls - 1, len(self.sleeps))
                self.assertEqual(
                    ["failed"],
                    [
                        item["status"]
                        for item in self.receipts()
                        if item["operation"] == "recover-runtime"
                    ],
                )
                ((intent, complete),) = self.epochs()
                self.assertEqual([gateway], intent["stopped_container_ids"])
                self.assertIsNone(complete)
                self.assertEqual(
                    ["operation_failed", "runtime_recovery_incomplete"],
                    self.status()["recovery_reasons"],
                )
                # The fault is cleared by hand; a new run supersedes it.
                getattr(self.docker, attribute).clear()
                self.docker.stop("gateway")
                report = self.recover()
                self.assertEqual(1, len(report["superseded_receipts"]))
                self.assertEqual("active_recorded", self.status()["status"])

    def test_a_runtime_change_during_checks_is_not_retried(self):
        observed = []

        def changed(context, *, observe_runtime):
            observe_runtime()
            if not observed:
                observed.append(True)
                self.docker.restart("gateway")
            return self.authority

        self.docker.restart("gateway")
        with mock.patch.object(query, "verify_authority", side_effect=changed):
            self.failed("runtime_recovery_runtime_changed")
        self.assertEqual([], self.docker.starts())
        self.assertEqual(
            ["failed"],
            [
                item["status"]
                for item in self.receipts()
                if item["operation"] == "recover-runtime"
            ],
        )

    def test_an_interrupted_recovery_is_closed_and_superseded(self):
        with locked_state(self.config) as store:
            self.receipt(store, "3", "recover-runtime", "started")
        self.docker.restart("inference")
        report = self.recover()
        self.assertEqual(
            ["op-" + "3" * 32 + ".json"], report["superseded_receipts"]
        )
        ((intent, _complete),) = self.epochs()
        self.assertEqual(
            "op-" + "3" * 32 + ".json", intent["interrupted_receipt"]
        )
        self.assertEqual("active_recorded", self.status()["status"])


class ClosedCodeTests(unittest.TestCase):
    def test_codes_are_every_literal_their_modules_raise(self):
        from tests.unit.operations.test_lifecycle_diagnostics import (
            _literal_codes,
        )

        for path, error, codes in (
            ("controller.py", "RestartError", controller.OWN_CODES),
            ("host.py", "HostError", host.ERROR_CODES),
        ):
            with self.subTest(path=path):
                self.assertEqual(
                    codes,
                    _literal_codes(
                        "search/operations/deployment/restart/" + path,
                        error,
                        "runtime_recovery_",
                    ),
                )
        self.assertLessEqual(
            controller.PASSED_CODES,
            controller.ERROR_CODES - controller.OWN_CODES,
        )


if __name__ == "__main__":
    unittest.main()
