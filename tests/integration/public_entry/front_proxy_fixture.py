"""Run the shipped TLS origin and front proxy on an isolated public entry."""

import json
import os
import re
import ssl
from contextlib import closing, contextmanager, suppress
from hashlib import sha256
from http.client import parse_headers
from io import BytesIO
from pathlib import Path
from selectors import EVENT_READ, DefaultSelector
from socket import create_connection
from socketserver import BaseRequestHandler, ThreadingTCPServer
from tempfile import mkdtemp
from threading import Event, Thread
from unittest.mock import patch
from urllib.parse import urlsplit

from depositarai.operations.deployment import (
    entry_settings,
    front_proxy_config,
    proxy_tls_config,
    tls,
)
from depositarai.operations.shared.container_logging import logging_config
from depositarai.operations.shared.paths import repository_root
from tests.integration.public_entry.front_proxy_probe import (
    TLSConnection,
    assert_maintenance,
    assert_response_policy,
)
from tests.support import public_entry_compose
from tests.support.public_entry_images import front_proxy_service

ORIGIN_NAME = "origin.example.test"
DOWNLOAD_PATH = "/_fixture-download"
DOWNLOAD_BYTES = 8 * 1024 * 1024
MATERIAL = ("server.crt", "server.key", "vm-ca.crt")
HOP = ("office-origin-hop.pem", "office-origin-hop.key", "office-hop-ca.pem")
FILES = ("nginx.conf", proxy_tls_config.FINGERPRINT_SCRIPT, *MATERIAL, *HOP)
NGINX = "/usr/sbin/nginx"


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


class FrontProxyFixture:
    def __init__(self, fixture, directory, subnet, public_origin):
        self.fixture = fixture
        self.root = directory
        self.subnet = subnet
        self.public_origin = public_origin
        self.hsts = True
        self.link = fixture.project + "-edge-link"
        self.name = fixture.project + "-tls-origin"
        self.container = None
        fixture.enterClassContext(
            patch.object(public_entry_compose, "EDGE_LINK", self.link)
        )
        self._create_link()
        script = (
            repository_root() / "tests/support/generate-edge-tls-test-certs.sh"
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
        ca, hop = self.certs / "hop-ca", self.certs / "hop"
        tls.create_ca(ca)
        tls.issue_generation(ca, hop, tls.ENTRY_HOP_PEERS)
        (hop / tls.CA_CERT).rename(hop / "office-hop-ca.pem")
        ca_bundle = self.certs / "origin/vm-ca.crt"
        with ca_bundle.open("ab") as bundle:
            bundle.write((self.certs / "ca/vm-next.crt").read_bytes())

    def _create_link(self):
        self.docker(
            [
                "network",
                "create",
                "--driver",
                "bridge",
                "--label",
                "io.depositar.edge-tls.link=1",
                "--subnet",
                str(self.subnet),
                "--gateway",
                str(self.subnet[1]),
                "--ip-range",
                f"{self.subnet[4]}/30",
                self.link,
            ]
        )
        self.fixture.addClassCleanup(self.docker, ["network", "rm", self.link])

    def docker(self, arguments):
        return self.fixture.command(["docker", *arguments]).stdout

    def _prepare_origin(
        self, source, *, entry_port=entry_settings.ENTRY_HOP_PORT
    ):
        fingerprints = [
            sha256(
                ssl.PEM_cert_to_DER_cert((self.certs / cert).read_text())
            ).hexdigest()
            for cert in ("vm/client.crt", "probe/expired.crt")
        ]
        directory = Path(mkdtemp(prefix="office-origin-", dir=self.root))
        for name in MATERIAL:
            destination = directory / name
            destination.touch(mode=0o600)
            destination.write_bytes(
                (self.certs / "origin" / name).read_bytes()
            )
        for name in HOP:
            (directory / name).hardlink_to(self.certs / "hop" / name)
        config = proxy_tls_config.render_origin(
            self.public_origin,
            str(source),
            fingerprints,
            "public-edge.fixture.test",
            entry_port,
            entry_dns_resolver="127.0.0.11",
        )
        (directory / "nginx.conf").write_bytes(config)
        (directory / proxy_tls_config.FINGERPRINT_SCRIPT).write_bytes(
            proxy_tls_config.origin_script()
        )
        return directory

    def _start_container(self, directory):
        edge = proxy_tls_config
        logging = logging_config()
        args = [
            "container",
            "create",
            "--name",
            self.name,
            "--pull",
            "never",
            "--network",
            self.link,
            "--ip",
            str(self.subnet[2]),
            "--publish",
            f"127.0.0.1::{edge.PORT}/tcp",
            "--user",
            f"{os.geteuid()}:{os.getegid()}",
            "--runtime",
            "runc",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--pids-limit",
            "32",
            "--cpus",
            "0.5",
            "--memory",
            "64m",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,size=16777216,mode=1777",
            "--env",
            "NVIDIA_VISIBLE_DEVICES=void",
            "--log-driver",
            logging["driver"],
        ]
        for key, value in logging["options"].items():
            args += ["--log-opt", f"{key}={value}"]
        for name in FILES:
            source, target = directory / name, f"{edge.DIRECTORY}/{name}"
            args += [
                "--mount",
                f"type=bind,src={source},dst={target},readonly",
            ]
        identifier = self.docker(
            [
                *args,
                "--entrypoint",
                NGINX,
                front_proxy_service()["image"],
                "-c",
                edge.DIRECTORY + "/nginx.conf",
                "-g",
                "daemon off;",
            ]
        ).strip()
        if not re.fullmatch(r"[0-9a-f]{64}", identifier):
            raise AssertionError("fixture origin requires a full container ID")
        self.container = identifier
        self.docker(["container", "start", identifier])
        published = self.docker(
            ["container", "port", identifier, f"{edge.PORT}/tcp"]
        ).strip()
        host, port = published.rsplit(":", 1)
        if host != proxy_tls_config.LOOPBACK:
            raise AssertionError("fixture origin must publish on loopback")
        self.origin_port = int(port)
        self.docker(
            [
                "container",
                "exec",
                identifier,
                NGINX,
                "-t",
                "-c",
                f"{edge.DIRECTORY}/nginx.conf",
            ]
        )

    def _remove_container(self):
        if self.container is not None:
            self.docker(["container", "rm", "--force", self.container])
            self.container = None

    def start_origin(self, *, transport):
        self._mark_health_route()
        # Nginx sees the loopback publication as the bridge gateway.
        reverse = transport == proxy_tls_config.SSH_REVERSE
        source = str(self.subnet[1 if reverse else 4])
        self.origin_directory = self._prepare_origin(source)
        self.fixture.addClassCleanup(self._remove_container)
        self._start_container(self.origin_directory)

    def install(self, services, clients):
        self.start_origin(transport=proxy_tls_config.DIRECT)
        proxy = self.certs / "vm"
        config = front_proxy_config.render_front_proxy(
            self.public_origin,
            ORIGIN_NAME,
            str(self.subnet[2]),
            proxy_tls_config.PORT,
            client_cidrs=(str(self.subnet.supernet(new_prefix=16)),),
        )
        # Serve a bounded fixture at the outer HTTPS writer. The production
        # socket admission and timeout directives still apply to this path.
        with (proxy / "download.bin").open("wb") as artifact:
            artifact.truncate(DOWNLOAD_BYTES)
        (proxy / "nginx.conf").write_bytes(
            config.replace(
                b"        location / {",
                (
                    f"        location = {DOWNLOAD_PATH} {{ "
                    "alias /run/edge-tls/download.bin; }\n"
                    "        location / {"
                ).encode(),
            )
        )
        service = front_proxy_service()
        service["ports"] = ["127.0.0.1::8443"]
        service["user"] = f"{os.geteuid()}:{os.getegid()}"
        service["volumes"][0]["source"] = str(proxy)
        service["volumes"][1]["source"] = str(
            proxy_tls_config.ASSETS / proxy_tls_config.ABUSE_SCRIPT
        )
        service["volumes"][2]["source"] = str(
            proxy_tls_config.ASSETS / "vm-maintenance.js"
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

    def reverse_proxy_command(self, forward_port):
        assets = proxy_tls_config.ASSETS
        proxy_dir = self.certs / "vm"
        port = urlsplit(self.public_origin).port
        config = front_proxy_config.render_front_proxy(
            self.public_origin,
            ORIGIN_NAME,
            "127.0.0.1",
            forward_port,
            transport=proxy_tls_config.SSH_REVERSE,
            front_bind_address="127.0.0.1",
            client_cidrs=(f"{proxy_tls_config.LOOPBACK}/32",),
        )
        (proxy_dir / "nginx-rendered.conf").write_bytes(config)
        (proxy_dir / "nginx.conf").write_bytes(
            config.replace(
                b"proxy_read_timeout 140s;", b"proxy_read_timeout 2s;"
            )
        )
        environment = self.root / "edge-reverse.env"
        environment.write_text(
            f"EDGE_TLS_UID={os.geteuid()}\nEDGE_TLS_GID={os.getegid()}\n"
            f"EDGE_TLS_VM_DIR={proxy_dir}\nEDGE_TLS_VM_BIND=127.0.0.1\n"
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
        status, backend, payload = self.proxy_health(port)
        return (
            status == 200
            and backend == "apisix"
            and payload == {"status": "ok"}
        )

    def proxy_health(self, port, *, timeout=2):
        return self._health(
            port,
            urlsplit(self.public_origin).hostname,
            self._proxy_context(),
            timeout=timeout,
        )

    @contextmanager
    def _proxy_request(self, port, method, path, *, accept, close=False):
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
                context=self._proxy_context(),
                timeout=8,
            )
        ) as connection:
            connection.request(method, path, headers=headers)
            yield connection

    @contextmanager
    def proxy_response(self, port, method, path, *, accept=None):
        with (
            self._proxy_request(
                port, method, path, accept=accept
            ) as connection,
            connection.getresponse() as response,
        ):
            yield response

    def proxy_head_response(self, port, path, *, accept):
        with self._proxy_request(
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

    def assert_proxy_maintenance(
        self, port, *, path="/", accept=None, **expected
    ):
        api = path.startswith("/api/")
        with self.proxy_response(
            port, "POST" if api else "GET", path, accept=accept
        ) as response:
            assert_maintenance(response, hsts=self.hsts, api=api, **expected)

    def assert_proxy_json_failure(
        self, port, method, path, status, body, *, accept
    ):
        with self.proxy_response(
            port, method, path, accept=accept
        ) as response:
            assert response.status == status, response.status
            assert_response_policy(response.headers, hsts=self.hsts)
            assert response.headers.get_all("Content-Type") == [
                "application/json"
            ]
            assert response.getheader("Retry-After") is None
            assert response.getheader("X-DepositAR-Maintenance") is None
            assert response.read() == body

    def _proxy_context(self):
        return ssl.create_default_context(
            cafile=self.certs / "probe/office-ca.crt",
        )

    def proxy_connection(self, *, receive_buffer=None):
        return TLSConnection(
            str(self.subnet[4]),
            proxy_tls_config.PORT,
            name=urlsplit(self.public_origin).hostname,
            context=self._proxy_context(),
            timeout=2,
            receive_buffer=receive_buffer,
        )

    def published_origin_health(self):
        # The bridge gateway is the peer for the published loopback port.
        directory = self._prepare_origin(self.subnet[1])
        with self._using_origin(directory):
            return self.origin_health("vm/client") == (
                200,
                "apisix",
                {"status": "ok"},
            )

    @contextmanager
    def refused_origin_upstream(self):
        # Leave the upstream on the same network and target a closed port.
        directory = self._prepare_origin(self.subnet[4], entry_port=65534)
        with self._using_origin(directory):
            yield

    @contextmanager
    def _using_origin(self, directory):
        self._remove_container()
        try:
            self._start_container(directory)
            yield
        finally:
            self._remove_container()
            self._start_container(self.origin_directory)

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

    def origin_runtime(self):
        """Check the actual mounts and CPU-only mode at the switch boundary."""
        (row,) = json.loads(
            self.docker(["container", "inspect", self.container])
        )
        spec = row["HostConfig"]
        if (
            not row["State"]["Running"]
            or spec["Runtime"] != "runc"
            or spec.get("Privileged")
            or spec.get("DeviceRequests")
            or spec.get("Devices")
            or not spec["ReadonlyRootfs"]
            or "NVIDIA_VISIBLE_DEVICES=void" not in row["Config"]["Env"]
        ):
            raise AssertionError(
                "fixture origin is not a read-only CPU fixture"
            )
        mounts = {
            mount["Destination"]: mount["Source"]
            for mount in row["Mounts"]
            if mount["Type"] == "bind" and mount["RW"] is False
        }
        expected = {
            f"{proxy_tls_config.DIRECTORY}/{name}": str(
                self.origin_directory / name
            )
            for name in FILES
        }
        if mounts != expected or any(
            mount["Type"] != "tmpfs" and mount["Destination"] not in expected
            for mount in row["Mounts"]
        ):
            raise AssertionError("fixture origin mounts changed")
        return row["Image"], mounts

    def probe_origin(self, image, *, network, client, expected):
        certificate = self.certs / client if client else None
        mounts = [
            (self.certs / "probe/origin-ca.crt", "/origin-ca.crt"),
            (Path(__file__).with_name("front_proxy_probe.py"), "/office.py"),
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
                str(proxy_tls_config.PORT),
                ORIGIN_NAME,
                urlsplit(self.public_origin).netloc,
                str(expected),
                "client" if client else "none",
            ]
        )
