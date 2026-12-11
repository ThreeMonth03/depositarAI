"""Drive the shipped command with CPU releases and an isolated real gateway.

Catalog/model authority and model search acceptance use fixtures. Docker
gateway commands, public admission, the switch journal and rollback are real.
"""

from contextlib import (
    ExitStack,
    closing,
    nullcontext,
    redirect_stderr,
    redirect_stdout,
)
from dataclasses import replace
import hashlib
from http.client import HTTPConnection
from io import StringIO
import json
import os
from socket import socket
import time
from types import SimpleNamespace
from unittest.mock import patch

from search.operations import cli, config, lifecycle
from search.operations.catalog import execution
from search.operations.deployment import composition, runtime_docker
from search.operations.deployment.gateway import activation, bindings, switch
from search.operations.deployment.gpu import collect, snapshot
from search.operations.deployment.public_entry import profile as entry_profile
from search.operations.shared import private_io
from search.operations.state import locked_state
from tests.unit.deployment.test_composition import BUNDLE_ID, catalog, product


def _write(path, value):
    raw = value if isinstance(value, bytes) else private_io.canonical(value)
    with open(path, "xb", opener=_private_file) as output:
        output.write(raw)


def _private_file(path, flags):
    return os.open(path, flags, 0o600)


def _port():
    with socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


class GatewaySwitchFixture:
    def __init__(self, fixture, stack, subnet, image):
        self.fixture = fixture
        self.port = _port()
        self.project = fixture.project + "-gateway"
        self.ingress = self.project + "_ingress"
        for owner, name, value in (
            (composition, "GATEWAY_PROJECT", self.project),
            (composition, "GATEWAY_INGRESS", self.ingress),
            (composition, "LOOPBACK_PORT", self.port),
            (switch, "INGRESS", self.ingress),
            (entry_profile, "PROJECT", fixture.project),
        ):
            stack.enter_context(patch.object(owner, name, value))
        self.root = fixture.compose_file.parent / "product"
        client = self.root.parent / "docker-client"
        client.mkdir(mode=0o700)
        self.docker = runtime_docker.Docker(client, None, max_commands=128)
        public = config.NativePublicEntry(
            self.root / "entry.json",
            subnet,
            fixture.profile.public_origin,
            fixture.profile.edge_secret_file,
            fixture.profile.native_gateway_tls,
            fixture.profile.edge_tls_subnet,
        )
        self.config = replace(
            product(), state_root=self.root, native_public_entry=public
        )
        self.catalog = catalog(self.config)
        self.context = {
            "plan": self.catalog,
            "bundle": SimpleNamespace(bundle_id=BUNDLE_ID),
        }
        self.image = self.docker.inspect(image)
        self.releases = {}
        self.network = fixture.project + "_release"
        self.private_proof = {"container_ids": {"web": "a" * 64}}
        with locked_state(self.config, create=True):
            for name, revision in zip(
                (bindings.ROUTED, bindings.STANDBY), fixture.revisions
            ):
                self._write_binding(name, revision)

    def _write_binding(self, name, revision):
        bundle = composition.render_composition(
            self.config,
            self.catalog,
            composition.QueryBindingPaths.for_catalog(
                self.config, self.catalog
            ),
            revision,
            uid=os.geteuid(),
            gid=os.getegid(),
            inference_source_sha256="a" * 64,
        )
        release, gateway = bundle["release"], bundle["gateway"]
        release["networks"]["website"]["name"] = self.network
        gateway["networks"]["route"]["name"] = self.network
        proof = {
            "schema_version": 1,
            "service": "web-nginx",
            "revision": revision,
            "image_id": self.image["Id"],
            "source_sha256": "c" * 64,
            "image_environment_sha256": "d" * 64,
        }
        lease = {"revision": revision, "bundle_id": BUNDLE_ID}
        service = gateway["services"]["web-nginx"]
        service["image"] = proof["image_id"]
        service["labels"] = activation.release.release_runtime._labels(
            lease,
            "web-nginx",
            proof["source_sha256"],
        )
        route = gateway["x-depositar-plan"]["route_text"].encode()
        prepared = {
            "revision": revision,
            "release_project": release["name"],
            "source_manifest_sha256": "e" * 64,
            "gateway_image_proof": proof,
            "compose_sha256": execution.digest_record(gateway),
            "route_sha256": hashlib.sha256(route).hexdigest(),
            "release_complete_sha256": execution.digest_record(
                self.private_proof
            ),
            "release_lease_sha256": execution.digest_record(lease),
        }
        binding = self.root / name
        routes = binding / "routes"
        binding.mkdir(mode=0o700)
        routes.mkdir(mode=0o700)
        _write(binding / "compose.json", gateway)
        _write(
            binding / "intent.json",
            {
                "revision": revision,
                "release_project": release["name"],
            },
        )
        _write(binding / "prepared.json", prepared)
        _write(routes / "candidate.conf", route)
        if name == bindings.ROUTED:
            _write(routes / "active.conf", route)
        slot = (
            self.root
            / "releases"
            / release["name"].removeprefix("depositar-ai-")
        )
        slot.parent.mkdir(mode=0o700, exist_ok=True)
        slot.mkdir(mode=0o700)
        for filename, body in {
            "compose.json": release,
            "lease.json": lease,
            "complete.json": self.private_proof,
            "started.json": {
                "revision": revision,
                **bindings.public_entry_receipt(self.config),
            },
        }.items():
            _write(slot / filename, body)
        self.releases[revision] = SimpleNamespace(
            release=release,
            gateway=gateway,
            prepared=prepared,
            proof=proof,
            slot=slot,
            binding=binding,
        )

    def bind_web_proofs(self):
        for role, revision in zip(
            ("release-a", "release-b"), self.fixture.revisions
        ):
            release = self.releases[revision]
            identifier = self.fixture.compose("ps", "-q", role).stdout.strip()
            release.private_proof = {"container_ids": {"web": identifier}}
            complete = {
                **release.private_proof,
                **bindings.public_entry_receipt(self.config),
                "revision": revision,
                "project": release.release["name"],
                "status": "private_release_running",
                "compose_sha256": execution.digest_record(release.release),
                "lease_sha256": release.prepared["release_lease_sha256"],
            }
            release.prepared["release_complete_sha256"] = (
                execution.digest_record(complete)
            )
            (release.slot / "complete.json").write_bytes(
                private_io.canonical(complete)
            )
            (release.binding / "prepared.json").write_bytes(
                private_io.canonical(release.prepared)
            )
        with locked_state(self.config) as store:
            self._bind_active(store)

    def _bind_active(self, store):
        revision = self.fixture.revisions[0]
        active = self.releases[revision]
        complete = {
            "revision": revision,
            "release_project": active.release["name"],
            "status": "gateway_active",
            "prepared_sha256": execution.digest_record(active.prepared),
            "route_sha256": active.prepared["route_sha256"],
            "proof": {},
        }
        directory = active.binding / "activation"
        directory.mkdir(mode=0o700)
        _write(directory / "complete.json", complete)
        store.write(
            "active.json",
            activation._pointer(
                {
                    "revision": revision,
                    "release_project": active.release["name"],
                    "bundle_id": BUNDLE_ID,
                    "manifest_sha256": self.catalog["manifest_sha256"],
                },
                complete,
            ),
        )

    def prepare_gateway(self):
        """Create the gateway-owned networks before starting the releases."""
        active = self.releases[self.fixture.revisions[0]]
        path = self.root / "initial-gateway.json"
        _write(
            path,
            {k: active.gateway[k] for k in ("name", "services", "networks")},
        )
        self.initial_compose = activation.compose_prefix(self.root, path)
        self.docker.call([*self.initial_compose, "create", "--pull", "never"])

    def start_gateway(self):
        """Wait for the initial gateway to route to the ready release."""
        self.docker.call(
            [*self.initial_compose, "up", "--wait", "--pull", "never"],
            timeout=45,
        )

    def cleanup_gateway(self):
        self.docker.deadline = time.monotonic() + 60
        self.docker.call([*self.initial_compose, "down", "--timeout", "2"])
        if runtime_docker.project_inventory(self.docker, self.project) != (
            [],
            set(),
        ):
            raise AssertionError("isolated gateway resources remain")

    def gpu_mount_check(self, *_args):
        roles = ["public-entry", "quota-redis", "antibot"]
        ids = self.fixture.compose("ps", "-q", *roles).stdout.split()
        if len(ids) != len(roles):
            raise AssertionError("edge is not running")

        def inspect(argv):
            return self.fixture.command(argv).stdout

        rows = [collect._inspect(inspect, cid) for cid in ids]
        sources = {
            mount["Source"]
            for row in rows
            for mount in row["Mounts"]
            if mount["Type"] == "bind"
        }
        for source in sorted(sources):
            collect.probe_bind_source(source)
        snapshot._containers(rows, {}, {}, frozenset(sources))

    def peer(self, _config, _store, docker, pointer, **_options):
        ids, names = runtime_docker.project_inventory(docker, self.project)
        networks = {
            row["Name"]: row["Id"]
            for row in json.loads(
                docker.call(["network", "inspect", *sorted(names)])
            )
        }
        return SimpleNamespace(
            project=pointer["release_project"],
            gateway_id=ids[0],
            ingress_id=networks[self.ingress],
            private_network_id=networks[self.project + "_private"],
            gateway_networks=names,
            unrouted=lambda: None,
        )

    def routable(self, *_args, gateway_id=None, **_options):
        proof = self.target.private_proof
        if gateway_id is not None:
            (network,) = json.loads(
                self.docker.call(["network", "inspect", self.ingress])
            )
            profile = self.config.native_public_entry
            if not switch.gateway_runtime._ingress_peers(
                network,
                gateway_id,
                {"subnet": profile.subnet},
            ):
                raise AssertionError("gateway network peers changed")
            proof = {"container_ids": {"web-nginx": gateway_id}}
        return SimpleNamespace(
            observe=lambda: None,
            verify_peer_authority=lambda **_options: None,
            verify_gpu_ownership=self.gpu_mount_check,
            last=({}, proof),
        )

    def loopback_accept(self, *_args):
        deadline = time.monotonic() + 5
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                with closing(
                    HTTPConnection(
                        "127.0.0.1", self.port, timeout=min(3, remaining)
                    )
                ) as connection:
                    connection.request("GET", "/")
                    response = connection.getresponse()
                    if (
                        response.status == 200
                        and b'<div id="root"></div>' in response.read()
                    ):
                        return {"fixture_loopback": True}, {}
            except (ConnectionError, TimeoutError):
                # Reload can close a socket accepted by a draining worker.
                pass
            time.sleep(0.1)
        raise AssertionError("reloaded private route did not become ready")

    def switch(self, revision, web_image):
        target = self.releases[revision]
        self.target = target
        auth = SimpleNamespace(
            source_plan={},
            catalog={},
            key={},
            images={
                "source_manifest_sha256": target.prepared[
                    "source_manifest_sha256"
                ],
                "images": {"web-nginx": target.proof},
            },
        )
        runtime = SimpleNamespace(
            docker=self.docker,
            images={"web": self.docker.inspect(web_image)},
            host_args=(),
            render=None,
            verify_client=lambda: None,
            gpu_compose={},
            gpu_images={},
        )
        self.docker.calls = self.docker.total_bytes = 0
        self.docker.deadline = time.monotonic() + 120
        out, err = StringIO(), StringIO()
        with ExitStack() as stack:
            for owner, name, value in (
                (config, "load_config", self.config),
                (lifecycle, "revision", revision),
                (lifecycle, "_routed_catalog", (self.catalog, {}, {})),
                (
                    switch.gateway,
                    "read_prepared_gateway",
                    {
                        **target.prepared,
                        "binding": bindings.STANDBY,
                        "preparation_reused": True,
                    },
                ),
                (execution, "load_context", self.context),
                (execution, "operation_lock", nullcontext()),
                (activation, "_read_authorities", auth),
                (activation, "_open_runtime", runtime),
                (activation, "_gateway_image", self.image),
                (activation.query, "read_authority", auth.catalog),
                (activation.query, "verify_authority", auth.catalog),
                (activation.credentials, "read_api_key_authority", auth.key),
                (activation.inference, "_source_revision", revision),
            ):
                stack.enter_context(
                    patch.object(owner, name, return_value=value)
                )
            for owner, name, action in (
                (switch.release_peer, "load", self.peer),
                (activation.release, "_Host", self.routable),
                (activation, "_RoutedHost", self.routable),
                (activation, "_accept", self.loopback_accept),
            ):
                stack.enter_context(
                    patch.object(owner, name, side_effect=action)
                )
            for owner, name in (
                (activation, "_check_authorities"),
                (switch.release_peer, "catalogs"),
            ):
                stack.enter_context(patch.object(owner, name))
            stack.enter_context(redirect_stdout(out))
            stack.enter_context(redirect_stderr(err))
            result = cli.main(["--config", "fixture.json", "switch-gateway"])
        if result != 0:
            journal = self.root / bindings.JOURNAL
            steps = sorted(path.stem for path in journal.glob("*.json"))
            active = self.root / bindings.ROUTED / "activation"
            activation_steps = sorted(
                path.stem for path in active.glob("*.json")
            )
            raise AssertionError(
                f"switch-gateway failed {err.getvalue().strip()}\n"
                f"Fixture journal steps {steps}, activation {activation_steps}"
            )
        return json.loads(out.getvalue())
