"""Run the shipped TLS origin and VM proxy on an isolated public entry."""

from hashlib import sha256
import json
import os
from pathlib import Path
from socket import socket
import ssl
from urllib.parse import urlsplit
from unittest.mock import patch

from search.operations.deployment import edge_tls, edge_tls_config
from search.operations.deployment.gpu.collect import DOCKER_PREFIX
from tests.integration.public_entry.office_edge_probe import TLSConnection


ORIGIN_NAME = "origin.example.test"


class OfficeEdgeFixture:
    def __init__(self, fixture, directory, subnet, public_origin):
        self.fixture = fixture
        self.root = directory
        self.subnet = subnet
        self.public_origin = public_origin
        self.link = fixture.project + "-edge-link"
        self.name = fixture.project + "-tls-origin"
        self.seal_root = directory / "product-state"
        self.seal_root.mkdir(mode=0o700)
        for module, field, value in (
            (edge_tls_config, "LINK", self.link),
            (edge_tls, "NAME", self.name),
        ):
            fixture.enterClassContext(patch.object(module, field, value))
        self._create_link()
        script = (
            Path(__file__).resolve().parents[3]
            / "scripts/generate-edge-tls-test-certs.sh"
        )
        self.certs = directory / "office-certs"
        fixture.command(
            [
                "bash",
                str(script),
                str(self.certs),
                urlsplit(public_origin).hostname,
                ORIGIN_NAME,
            ],
            timeout=30,
        )
        ca_bundle = self.certs / "origin/vm-ca.crt"
        with ca_bundle.open("ab") as bundle:
            bundle.write((self.certs / "ca/vm-next.crt").read_bytes())

    def _create_link(self):
        ipam = edge_tls_config.link_ipam(self.subnet)
        self.docker(
            [
                "network",
                "create",
                "--driver",
                "bridge",
                "--label",
                edge_tls_config.LINK_LABEL + "=1",
                "--subnet",
                ipam["Subnet"],
                "--gateway",
                ipam["Gateway"],
                "--ip-range",
                ipam["IPRange"],
                self.link,
            ]
        )
        self.fixture.addClassCleanup(self.docker, ["network", "rm", self.link])

    def docker(self, arguments):
        return self.fixture.command([*DOCKER_PREFIX, *arguments]).stdout

    def _prepare_origin(self, profile, source):
        fingerprints = [
            sha256(
                ssl.PEM_cert_to_DER_cert((self.certs / cert).read_text())
            ).hexdigest()
            for cert in ("vm/client.crt", "probe/expired.crt")
        ]
        return edge_tls.prepare(
            self.seal_root,
            profile,
            self.certs / "origin",
            bind_address="127.0.0.1",
            port=self.origin_port,
            vm_address=str(source),
            fingerprints=fingerprints,
        )

    def install(self, profile, services, clients):
        self._mark_health_route()
        with socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            self.origin_port = reserved.getsockname()[1]
        self.generation = self._prepare_origin(profile, self.subnet[4])
        self.fixture.addClassCleanup(
            edge_tls.stop, self.seal_root, self.docker
        )
        edge_tls.start(self.seal_root, self.generation, self.docker)
        vm = self.certs / "vm"
        (vm / "nginx.conf").write_bytes(
            edge_tls_config.render_vm(
                self.public_origin,
                ORIGIN_NAME,
                str(self.subnet[2]),
                edge_tls_config.PORT,
            )
        )
        compose = json.loads(
            (edge_tls_config.ASSETS / "vm.compose.json").read_bytes()
        )
        service = compose["services"]["edge"]
        service["ports"] = ["127.0.0.1::8443"]
        service["user"] = f"{os.geteuid()}:{os.getegid()}"
        service["volumes"][0]["source"] = str(vm)
        service["networks"] = {
            "edge-tls": {"ipv4_address": str(self.subnet[4])},
            **{name: {"aliases": [name + "-office"]} for name in clients},
        }
        services["vm-proxy"] = service
        probe = services["probe"]
        probe["volumes"].append(
            f"{self.certs / 'probe/office-ca.crt'}:/office-ca.crt:ro"
        )

    def _mark_health_route(self):
        path = self.root / "public-entry/apisix.yaml"
        routes = json.loads(path.read_text().removesuffix("#END\n"))
        health = next(
            r for r in routes["routes"] if r["id"] == "public-health"
        )
        headers = health["plugins"]["response-rewrite"]["headers"]["set"]
        headers["X-Fixture-Public-Entry"] = "apisix"
        path.write_text(json.dumps(routes) + "\n#END\n")

    def published_health(self, port):
        authority = urlsplit(self.public_origin)
        context = ssl.create_default_context(
            cafile=self.certs / "probe/office-ca.crt",
        )
        return self._health(port, authority.hostname, context)

    def published_origin_health(self, profile):
        # A host connection to a published loopback port reaches the origin
        # from the Docker bridge gateway. Seal this source for this probe.
        generation = self._prepare_origin(profile, self.subnet[1])
        context = ssl.create_default_context(
            cafile=self.certs / "probe/origin-ca.crt",
        )
        context.load_cert_chain(
            self.certs / "vm/client.crt", self.certs / "vm/client.key"
        )
        edge_tls.stop(self.seal_root, self.docker)
        try:
            edge_tls.start(self.seal_root, generation, self.docker)
            return self._health(self.origin_port, ORIGIN_NAME, context)
        finally:
            edge_tls.stop(self.seal_root, self.docker)
            edge_tls.start(self.seal_root, self.generation, self.docker)

    def _health(self, port, name, context):
        authority = urlsplit(self.public_origin).netloc
        connection = TLSConnection(
            "127.0.0.1",
            port,
            name=name,
            context=context,
            timeout=2,
        )
        try:
            connection.request("GET", "/healthz", headers={"Host": authority})
            with connection.getresponse() as response:
                return (
                    response.status == 200
                    and response.getheader("X-Fixture-Public-Entry")
                    == "apisix"
                    and json.load(response) == {"status": "ok"}
                )
        finally:
            connection.close()

    def origin_identity(self):
        output = self.docker(
            [
                "container",
                "inspect",
                "--format",
                "{{.Id}} {{.State.StartedAt}}",
                self.name,
            ]
        )
        return tuple(output.split())

    def proof(self, identifier):
        def command(arguments):
            return self.docker(arguments[len(DOCKER_PREFIX) :])

        return edge_tls.gpu_proofs(self.seal_root, (identifier,), command)

    def probe_origin(self, image, *, network, client, expected):
        certificate = self.certs / client if client else None
        mounts = [
            (self.certs / "probe/origin-ca.crt", "/origin-ca.crt"),
            (Path(__file__).with_name("office_edge_probe.py"), "/office.py"),
        ]
        if certificate is not None:
            mounts.extend(
                (certificate.with_suffix("." + ext), "/client." + ext)
                for ext in ("crt", "key")
            )
        options = [
            argument
            for source, target in mounts
            for argument in ("--volume", f"{source}:{target}:ro")
        ]
        self.docker(
            [
                "run",
                "--rm",
                "--network",
                network,
                "--user",
                f"{os.geteuid()}:{os.getegid()}",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "-e",
                "NVIDIA_VISIBLE_DEVICES=void",
                *options,
                image,
                "python",
                "-B",
                "/office.py",
                str(self.subnet[2]),
                str(edge_tls_config.PORT),
                ORIGIN_NAME,
                urlsplit(self.public_origin).netloc,
                str(expected),
                "client" if client else "none",
            ]
        )
