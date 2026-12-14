"""Run the shipped TLS origin and VM proxy on an isolated public entry."""

from contextlib import closing, contextmanager, suppress
from hashlib import sha256
from http.client import parse_headers
from io import BytesIO
import json
import os
from pathlib import Path
from selectors import DefaultSelector, EVENT_READ
from socket import create_connection, socket
from socketserver import BaseRequestHandler, ThreadingTCPServer
import ssl
from threading import Event, Thread
from urllib.parse import urlsplit
from unittest.mock import patch

from search.operations.deployment import edge_tls, edge_tls_config
from search.operations.deployment.gpu.collect import DOCKER_PREFIX
from tests.integration.public_entry.office_edge_probe import (
    TLSConnection,
    assert_maintenance,
    assert_response_policy,
)


ORIGIN_NAME = "origin.example.test"
DOWNLOAD_PATH = "/_fixture-download"
DOWNLOAD_BYTES = 8 * 1024 * 1024


class ForwardConnection(BaseRequestHandler):
    def handle(self):
        if self.server.stalled.is_set():
            self.server.stopping.wait()
            return
        target = ("127.0.0.1", self.server.origin_port)
        with (
            suppress(OSError),
            create_connection(target, timeout=3) as upstream,
            DefaultSelector() as selector,
        ):
            self.request.settimeout(3)
            selector.register(self.request, EVENT_READ, upstream)
            selector.register(upstream, EVENT_READ, self.request)
            while not self.server.stopping.is_set():
                for key, _ in selector.select(timeout=0.1):
                    data = key.fileobj.recv(65536)
                    if not data:
                        return
                    key.data.sendall(data)


class LoopbackServer(ThreadingTCPServer):
    allow_reuse_address = True
    request_queue_size = 64


@contextmanager
def loopback_forwarder(origin_port, *, listen_port=0):
    """Pass TLS records without terminating them, as an SSH forward does."""
    with LoopbackServer(
        ("127.0.0.1", listen_port), ForwardConnection
    ) as server:
        server.origin_port = origin_port
        server.stopping = Event()
        server.stalled = Event()
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            yield server
        finally:
            server.stopping.set()
            server.shutdown()
            worker.join()


@contextmanager
def tls_upstream(certs, *, status=None, body=b""):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certs / "server.crt", certs / "server.key")
    context.load_verify_locations(certs / "vm-ca.crt")
    context.verify_mode = ssl.CERT_REQUIRED
    requested, stopping = Event(), Event()

    class StalledResponse(BaseRequestHandler):
        def handle(self):
            self.request.settimeout(4)
            with (
                suppress(OSError),
                context.wrap_socket(self.request, server_side=True) as tls,
            ):
                if tls.recv(65536):
                    requested.set()
                    if status is None:
                        stopping.wait()
                    else:
                        response = (
                            f"HTTP/1.1 {status} Upstream\r\n"
                            f"Content-Length: {len(body)}\r\n"
                            "Content-Type: application/json\r\n"
                            "Connection: close\r\n\r\n"
                        )
                        tls.sendall(response.encode("ascii") + body)

    with LoopbackServer(("127.0.0.1", 0), StalledResponse) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            yield server.server_address[1], requested
        finally:
            stopping.set()
            server.shutdown()
            worker.join()


class OfficeEdgeFixture:
    def __init__(self, fixture, directory, subnet, public_origin):
        self.fixture = fixture
        self.root = directory
        self.subnet = subnet
        self.public_origin = public_origin
        self.hsts = True
        self.link = fixture.project + "-edge-link"
        self.name = fixture.project + "-tls-origin"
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

    def _prepare_origin(
        self, profile, source, *, transport=edge_tls_config.DIRECT
    ):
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
            transport=transport,
        )

    def start_origin(self, profile, state_root, *, transport):
        self.seal_root = state_root
        self._mark_health_route()
        with socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            self.origin_port = reserved.getsockname()[1]
        source = (
            edge_tls_config.LOOPBACK
            if transport == edge_tls_config.SSH_REVERSE
            else self.subnet[4]
        )
        self.generation = self._prepare_origin(
            profile, source, transport=transport
        )
        self.fixture.addClassCleanup(
            edge_tls.stop, self.seal_root, self.docker
        )
        edge_tls.start(self.seal_root, self.generation, self.docker)

    def install(self, profile, services, clients, state_root):
        self.start_origin(
            profile, state_root, transport=edge_tls_config.DIRECT
        )
        vm = self.certs / "vm"
        config = edge_tls_config.render_vm(
            self.public_origin,
            ORIGIN_NAME,
            str(self.subnet[2]),
            edge_tls_config.PORT,
            client_cidrs=(str(self.subnet.supernet(new_prefix=16)),),
        )
        # Serve a bounded fixture at the outer HTTPS writer. The production
        # socket admission and timeout directives still apply to this path.
        with (vm / "download.bin").open("wb") as artifact:
            artifact.truncate(DOWNLOAD_BYTES)
        (vm / "nginx.conf").write_bytes(
            config.replace(
                b"        location / {",
                (
                    f"        location = {DOWNLOAD_PATH} {{ "
                    "alias /run/edge-tls/download.bin; }\n"
                    "        location / {"
                ).encode(),
            )
        )
        compose = json.loads(
            (edge_tls_config.ASSETS / "vm.compose.json").read_bytes()
        )
        service = compose["services"]["edge"]
        service["ports"] = ["127.0.0.1::8443"]
        service["user"] = f"{os.geteuid()}:{os.getegid()}"
        service["volumes"][0]["source"] = str(vm)
        service["volumes"][1]["source"] = str(
            edge_tls_config.ASSETS / edge_tls_config.ABUSE_SCRIPT
        )
        service["volumes"][2]["source"] = str(
            edge_tls_config.ASSETS / "vm-maintenance.js"
        )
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

    def reverse_vm_command(self, forward_port):
        assets = edge_tls_config.ASSETS
        vm_dir = self.certs / "vm"
        port = urlsplit(self.public_origin).port
        config = edge_tls_config.render_vm(
            self.public_origin,
            ORIGIN_NAME,
            "127.0.0.1",
            forward_port,
            transport=edge_tls_config.SSH_REVERSE,
            vm_bind_address="127.0.0.1",
            client_cidrs=(f"{edge_tls_config.LOOPBACK}/32",),
        )
        (vm_dir / "nginx-rendered.conf").write_bytes(config)
        (vm_dir / "nginx.conf").write_bytes(
            config.replace(
                b"proxy_read_timeout 140s;", b"proxy_read_timeout 2s;"
            )
        )
        environment = self.root / "edge-reverse.env"
        environment.write_text(
            f"EDGE_TLS_UID={os.geteuid()}\nEDGE_TLS_GID={os.getegid()}\n"
            f"EDGE_TLS_VM_DIR={vm_dir}\nEDGE_TLS_VM_BIND=127.0.0.1\n"
            f"EDGE_TLS_PUBLIC_PORT={port}\n"
        )
        return [
            "docker",
            "compose",
            "--project-name",
            self.fixture.project + "-vm",
            "--env-file",
            str(environment),
            "-f",
            str(assets / "vm.compose.json"),
            "-f",
            str(assets / "vm.ssh-reverse.compose.yaml"),
        ]

    def published_health(self, port):
        status, backend, payload = self.vm_health(port)
        return (
            status == 200
            and backend == "apisix"
            and payload == {"status": "ok"}
        )

    def vm_health(self, port, *, timeout=2):
        return self._health(
            port,
            urlsplit(self.public_origin).hostname,
            self._office_context(),
            timeout=timeout,
        )

    @contextmanager
    def _vm_request(self, port, method, path, *, accept, close=False):
        origin = urlsplit(self.public_origin)
        headers = {"Host": origin.netloc}
        if accept is not None:
            headers["Accept"] = accept
        if close:
            headers["Connection"] = "close"
        with closing(
            TLSConnection(
                "127.0.0.1",
                port,
                name=origin.hostname,
                context=self._office_context(),
                timeout=8,
            )
        ) as connection:
            connection.request(method, path, headers=headers)
            yield connection

    @contextmanager
    def vm_response(self, port, method, path, *, accept=None):
        with (
            self._vm_request(port, method, path, accept=accept) as connection,
            connection.getresponse() as response,
        ):
            yield response

    def vm_head_response(self, port, path, *, accept):
        with self._vm_request(
            port, "HEAD", path, accept=accept, close=True
        ) as connection:
            # HTTPResponse.read() hides any bytes sent after HEAD headers.
            with connection.sock.makefile("rb") as wire:
                raw = wire.read()
        head, terminator, body = raw.partition(b"\r\n\r\n")
        assert terminator, "missing HTTP header terminator"
        with BytesIO(head + terminator) as fields:
            _, status, _ = fields.readline().split(b" ", 2)
            return int(status), parse_headers(fields), body

    def assert_vm_maintenance(
        self, port, *, path="/", accept=None, **expected
    ):
        api = path.startswith("/api/")
        with self.vm_response(
            port, "POST" if api else "GET", path, accept=accept
        ) as response:
            assert_maintenance(response, hsts=self.hsts, api=api, **expected)

    def assert_vm_json_failure(
        self, port, method, path, status, body, *, accept
    ):
        with self.vm_response(port, method, path, accept=accept) as response:
            assert response.status == status, response.status
            assert_response_policy(response.headers, hsts=self.hsts)
            assert response.headers.get_all("Content-Type") == [
                "application/json"
            ]
            assert response.getheader("Retry-After") is None
            assert response.getheader("X-DepositAR-Maintenance") is None
            assert response.read() == body

    def _office_context(self):
        return ssl.create_default_context(
            cafile=self.certs / "probe/office-ca.crt",
        )

    def vm_connection(self, *, receive_buffer=None):
        return TLSConnection(
            str(self.subnet[4]),
            edge_tls_config.PORT,
            name=urlsplit(self.public_origin).hostname,
            context=self._office_context(),
            timeout=2,
            receive_buffer=receive_buffer,
        )

    def published_origin_health(self, profile):
        # A host connection to a published loopback port reaches the origin
        # from the Docker bridge gateway. Seal this source for this probe.
        generation = self._prepare_origin(profile, self.subnet[1])
        with self._using_origin(generation):
            return self.origin_health("vm/client") == (
                200,
                "apisix",
                {"status": "ok"},
            )

    @contextmanager
    def refused_origin_upstream(self, profile):
        render = edge_tls_config.render_origin

        def render_with_closed_port(
            origin, source, fingerprints, entry, _port
        ):
            return render(origin, source, fingerprints, entry, 65534)

        # Keep the approved upstream host attached to the fixture network.
        # A refused TCP connection produces 502 rather than a timeout.
        with patch.object(
            edge_tls_config, "render_origin", render_with_closed_port
        ):
            generation = self._prepare_origin(profile, self.subnet[4])
        with self._using_origin(generation):
            yield

    @contextmanager
    def _using_origin(self, generation):
        edge_tls.stop(self.seal_root, self.docker)
        try:
            edge_tls.start(self.seal_root, generation, self.docker)
            yield
        finally:
            edge_tls.stop(self.seal_root, self.docker)
            edge_tls.start(self.seal_root, self.generation, self.docker)

    def origin_health(self, client=None, *, port=None):
        return self._health(
            port or self.origin_port, ORIGIN_NAME, self.origin_context(client)
        )

    def origin_context(self, client):
        context = ssl.create_default_context(
            cafile=self.certs / "probe/origin-ca.crt",
        )
        if client is not None:
            certificate = self.certs / client
            context.load_cert_chain(
                certificate.with_suffix(".crt"),
                certificate.with_suffix(".key"),
            )
        return context

    def _health(self, port, name, context, *, timeout=2):
        authority = urlsplit(self.public_origin).netloc
        connection = TLSConnection(
            "127.0.0.1",
            port,
            name=name,
            context=context,
            timeout=timeout,
        )
        try:
            connection.request("GET", "/healthz", headers={"Host": authority})
            with connection.getresponse() as response:
                hsts = name != ORIGIN_NAME and self.hsts
                assert_response_policy(response.headers, hsts=hsts)
                payload = (
                    json.load(response) if response.status == 200 else None
                )
                return (
                    response.status,
                    response.getheader("X-Fixture-Public-Entry"),
                    payload,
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
