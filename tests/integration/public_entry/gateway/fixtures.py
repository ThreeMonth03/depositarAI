"""Start the challenge, native listeners and reverse proxy."""

import json
import os
import re
import tempfile
import time
import uuid
from contextlib import closing
from http.client import HTTPConnection
from ipaddress import ip_network
from pathlib import Path

from depositarai.operations.deployment import (
    tls,
)
from depositarai.operations.image_recipes import NGINX_BASE
from tests.integration.network_fixture import retry_networks
from tests.integration.public_entry import (
    runtime_fixture,
)
from tests.integration.public_entry.entry_fixture import (
    isolate_entry,
    reserve_port,
    stage_entry,
)
from tests.integration.public_entry.front_proxy_fixture import (
    FrontProxyFixture,
)
from tests.integration.public_entry.gateway_switch_fixture import (
    GatewaySwitchFixture,
)
from tests.support.public_entry_compose import (
    PublicEntryConfig,
)
from tests.support.public_entry_gateway import gateway_routes
from tests.support.public_entry_images import (
    PROBE_IMAGE,
    WEB_COMMAND,
)

CLIENT_NETWORKS = ("client-a", "client-b")
UPSTREAM = """events {}
http {
    access_log off;
    error_log /dev/stderr crit;
    client_body_temp_path /tmp/client_body;
    proxy_temp_path /tmp/proxy;
    fastcgi_temp_path /tmp/fastcgi;
    uwsgi_temp_path /tmp/uwsgi;
    scgi_temp_path /tmp/scgi;
    server {
        listen 8081 ssl;
        ssl_certificate /fixture-tls/native-gateway.pem;
        ssl_certificate_key /fixture-tls/native-gateway.key;
        ssl_client_certificate /fixture-tls/ca.pem;
        ssl_verify_client on;
        add_header X-Fixture-Kind $http_x_depositar_principal_kind;
        add_header X-Fixture-Subject $http_x_depositar_subject;
        return 200;
    }
}
"""


def _anonymous_profile(root, networks, overrides):
    settings = {
        "state_root": root,
        "public_origin": runtime_fixture.ORIGIN,
        "trusted_proxy_cidrs": ("127.0.0.2/32",),
        "network_subnets": {
            name: network["ipam"]["config"][0]["subnet"]
            for name, network in networks.items()
            if name not in (*CLIENT_NETWORKS, "native", "release")
        },
        **overrides,
    }
    for field in (
        "antibot_signing_key_file",
        "edge_secret_file",
        "guest_session_secret_file",
        "redis_password_file",
    ):
        path = root / field
        path.write_text(os.urandom(32).hex() + "\n")
        path.chmod(0o600)
        settings[field] = path
    return PublicEntryConfig(**settings)


def _fixture_services(root):
    fixtures = Path(__file__).resolve().parents[1]
    solver = runtime_fixture.ROOT / "tests/support/public_entry/fixture.py"
    upstream = root / "upstream.conf"
    upstream.write_text(UPSTREAM)
    common = {
        "user": f"{os.geteuid()}:{os.getegid()}",
        "runtime": "runc",
        "read_only": True,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "cpus": 0.5,
        "mem_limit": "64m",
        "pids_limit": 32,
        "tmpfs": ["/tmp:rw,nosuid,nodev,size=16m,mode=1777"],
        "environment": {"NVIDIA_VISIBLE_DEVICES": "void"},
    }
    return {
        "public-frontend": {
            **common,
            "image": NGINX_BASE,
            "entrypoint": ["nginx", "-p", "/tmp", "-c", "/fixture.conf"],
            "command": ["-g", "daemon off; pid /tmp/nginx.pid;"],
            "networks": ["website"],
            "volumes": [
                f"{upstream}:/fixture.conf:ro",
                f"{root / 'tls'}:/fixture-tls:ro",
            ],
        },
        "probe": {
            **common,
            "image": PROBE_IMAGE,
            "entrypoint": ["python", "-c", "import time; time.sleep(600)"],
            "networks": list(CLIENT_NETWORKS),
            "volumes": [
                f"{fixtures / 'anubis_identity_probe.py'}:/probe.py:ro",
                f"{fixtures / 'probes'}:/probes:ro",
                f"{fixtures / 'front_proxy_probe.py'}:"
                "/front_proxy_probe.py:ro",
                f"{solver}:/public_entry_fixture.py:ro",
            ],
        },
    }


class AnubisRuntimeFixture(runtime_fixture.PublicEntryRuntimeFixture):
    antibot = True
    publish_entry = False

    @classmethod
    def profile_overrides(cls, root):
        tls.create_ca(root / "ca")
        tls.issue_generation(root / "ca", root / "tls", tls.NATIVE_PEERS)
        return {"native_gateway_tls": root / "tls"}

    @classmethod
    def configure_website(cls, root, services):
        if root != cls.compose_file.parent:
            raise AssertionError("unexpected fixture root")
        services["public-entry"]["depends_on"]["public-frontend"] = {
            "condition": "service_started"
        }
        # Check disposable startup promptly while preserving the probes and
        # their steady-state cadence.
        for role in ("quota-redis", "antibot", "public-edge", "public-entry"):
            services[role]["healthcheck"].update(
                start_period="20s", start_interval="1s"
            )

    @classmethod
    def client_networks(cls):
        return cls.networks(
            extra=CLIENT_NETWORKS, default_pool="10.253.0.0/16"
        )

    @classmethod
    @retry_networks
    def setUpClass(cls):
        if os.geteuid() == 0:
            raise AssertionError("isolated Anubis test requires non-root")
        temporary = tempfile.TemporaryDirectory(prefix="anubis-identity-")
        cls.addClassCleanup(temporary.cleanup)
        root = Path(temporary.name)
        cls.project = "depositar-anubis-test-" + uuid.uuid4().hex[:12]
        cls.compose_file = root / "compose.json"
        networks = cls.client_networks()
        cls.profile = _anonymous_profile(
            root, networks, cls.profile_overrides(root)
        )
        cls.composition = stage_entry(cls.profile)
        cls.composition["name"] = cls.project
        cls.composition["networks"]["outbound"]["internal"] = True
        services = cls.composition["services"]
        services.update(_fixture_services(root))
        cls.configure_website(root, services)
        edge = services["public-edge"]
        if not cls.publish_entry:
            isolate_entry(cls.composition)
        # Separate client networks let the probe use two real source addresses.
        for name in CLIENT_NETWORKS:
            cls.composition["networks"][name] = networks[name]
            edge["networks"][name] = {"aliases": [name + "-edge"]}
        cls.write_compose()
        cls.addClassCleanup(cls.remove_project)
        cls.start_entry()

    @classmethod
    def start_entry(cls):
        cls.compose("up", "--wait", "--pull", "never", timeout=90)

    @classmethod
    def write_compose(cls):
        cls.compose_file.write_text(json.dumps(cls.composition))

    @classmethod
    def remove_project(cls):
        cls.compose("down", "--volumes", "--timeout", "2", timeout=60)
        if cls.compose("ps", "--all", "--quiet").stdout.strip():
            raise AssertionError("isolated Anubis containers remain")
        networks = cls.command(
            [
                "docker",
                "network",
                "ls",
                "--quiet",
                "--filter",
                f"label=com.docker.compose.project={cls.project}",
            ]
        )
        if networks.stdout.strip():
            raise AssertionError("isolated Anubis networks remain")


class NativePublicGatewayFixture(AnubisRuntimeFixture):
    """Use the same website servers for both gateway listeners."""

    revisions = ("a" * 40, "b" * 40)

    @classmethod
    def client_networks(cls):
        networks = cls.networks(
            extra=(*CLIENT_NETWORKS, "native", "release"),
            default_pool="10.253.0.0/16",
            allocation_prefix=24,
        )
        reserved = ip_network(
            networks["native"]["ipam"]["config"][0]["subnet"]
        )
        cls.subnet = str(next(reserved.subnets(new_prefix=29)))
        cls.release_subnet = networks["release"]["ipam"]["config"][0]["subnet"]
        return networks

    @classmethod
    def profile_overrides(cls, root):
        native = super().profile_overrides(root)
        now = int(time.time())
        window = next(
            seconds
            for seconds in range(3600, 86401)
            if seconds - now % seconds >= 900
        )
        return {
            "native_gateway_subnet": cls.subnet,
            **native,
            "quota_per_guest": 2,
            "quota_per_network": 3,
            "quota_global": 12,
            "quota_window_seconds": window,
            "quota_guest_window_seconds": window,
            "quota_network_window_seconds": window,
            "quota_global_window_seconds": window,
        }

    @classmethod
    def configure_website(cls, root, services):
        cls.gateway = GatewaySwitchFixture(
            cls,
            cls.subnet,
            cls.image(
                "DEPOSITAR_TEST_PUBLIC_FRONTEND_IMAGE",
                "depositar-search-web-nginx:ci",
            ),
            render_route=cls.render_route,
            listener=cls.enterClassContext(reserve_port()),
        )
        cls.command(
            [
                "docker",
                "network",
                "create",
                "--internal",
                "--subnet",
                cls.release_subnet,
                cls.gateway.network,
            ]
        )
        cls.addClassCleanup(
            cls.command, ["docker", "network", "rm", cls.gateway.network]
        )
        cls.addClassCleanup(cls.gateway.cleanup_gateway)
        cls.composition["networks"]["native-gateway"]["name"] = (
            cls.gateway.ingress
        )
        cls.composition["networks"]["release"] = {
            "external": True,
            "name": cls.gateway.network,
        }
        base = services.pop("public-frontend")
        services["probe"]["networks"].append("release")
        services["probe"]["volumes"].append(
            f"{cls.profile.edge_secret_file}:/run/secrets/fixture-edge-key:ro"
        )
        cls.configure_website_servers(root, services, base)
        runtime_fixture._install_counter_reader(root)
        cls.gateway.prepare_gateway()

    render_route = staticmethod(gateway_routes)

    @classmethod
    def configure_website_servers(cls, root, services, base):
        cls.command(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=native.example.test",
                "-keyout",
                str(root / "idp.key"),
                "-out",
                str(root / "tls.crt"),
            ]
        )
        tls_key = root / "tls.key"
        tls_key.touch(mode=0o600)
        tls_key.write_bytes((root / "idp.key").read_bytes())
        api_key = root / "api-key"
        api_key.write_text("c" * 64)
        api_key.chmod(0o600)
        services["conversation-api"] = {
            **base,
            "image": cls.image(
                "DEPOSITAR_TEST_PUBLIC_FIXTURE_IMAGE",
                "depositar-search-api-tests:ci",
            ),
            "networks": ["release"],
            "volumes": [
                f"{root}:/fixture:ro",
                f"{runtime_fixture.ROOT}/src/depositarai:/app/depositarai:ro",
                f"{runtime_fixture.ROOT}/tests:/app/tests:ro",
            ],
            "entrypoint": [
                "python",
                "-B",
                "-m",
                "tests.support.public_entry.fixture",
                "serve",
            ],
            "command": [],
        }
        cls.web_image = cls.image(
            "DEPOSITAR_TEST_PUBLIC_WEB_IMAGE", "depositar-search-web:ci"
        )
        for release, revision in zip(
            ("release-a", "release-b"), cls.revisions
        ):
            services[release] = {
                **base,
                "image": cls.web_image,
                "mem_limit": "512m",
                "networks": {
                    "release": {
                        "aliases": [cls.gateway.aliases[revision]],
                    },
                },
                "environment": {
                    **base["environment"],
                    "WEB_ORIGIN": f"http://127.0.0.1:{cls.gateway.port}",
                    "WEB_UPSTREAM": "http://conversation-api:8000",
                    "WEB_PUBLIC_ORIGIN": cls.profile.public_origin,
                    "WEB_EDGE_SECRET_FILE": "/run/secrets/public_edge_key",
                    "SOURCE_REVISION": revision,
                },
                "volumes": [
                    f"{api_key}:/run/secrets/api_key:ro",
                    f"{cls.profile.edge_secret_file}:/run/secrets/public_edge_key:ro",
                ],
                "entrypoint": [],
                "command": list(WEB_COMMAND),
                "healthcheck": {
                    "test": [
                        "CMD",
                        "python",
                        "-I",
                        "-S",
                        "-c",
                        "import urllib.request; "
                        "urllib.request.urlopen("
                        "'http://127.0.0.1:8000/healthz', timeout=2).close()",
                    ],
                    "interval": "1s",
                    "timeout": "3s",
                    "retries": 20,
                },
            }

    @classmethod
    def start_entry(cls):
        # Nginx resolves the route after the website server aliases exist.
        cls.compose(
            "up",
            "--wait",
            "--pull",
            "never",
            "conversation-api",
            "release-a",
            "release-b",
            timeout=70,
        )
        cls.gateway.start_gateway()
        try:
            super().start_entry()
        except AssertionError as error:
            server_log = cls.command(
                [
                    "docker",
                    "logs",
                    "--tail",
                    "16",
                    cls.gateway.project + "-web-nginx-1",
                ],
                check=False,
            )
            # The gateway's access log includes only method and status.
            statuses = re.findall(
                r"\b(?:GET|POST) ([1-5][0-9]{2})\b", server_log.stdout
            )
            raise AssertionError(
                f"{error}\nGateway fixture HTTP statuses {statuses}"
            ) from None

    def public_probe(self, *arguments):
        """Run a public edge probe from the isolated client networks."""
        return self.compose(
            "exec", "-T", "probe", "python", "-B", "/probe.py", *arguments
        )

    def private_json(self, method, path, *, payload=None, headers=None):
        """Make a JSON request through the real private loopback listener."""
        authority = f"127.0.0.1:{self.gateway.port}"
        request_headers = {"Origin": f"http://{authority}", **(headers or {})}
        body = None
        if payload is not None:
            body = json.dumps(payload)
            request_headers["Content-Type"] = "application/json"
        with closing(HTTPConnection(authority, timeout=10)) as connection:
            connection.request(
                method, path, body=body, headers=request_headers
            )
            with connection.getresponse() as response:
                return response.status, json.load(response)


class ProxyGatewayFixture(NativePublicGatewayFixture):
    @classmethod
    def profile_overrides(cls, root):
        native = super().profile_overrides(root)
        subnet = ip_network(cls.subnet)
        proxy_subnet = ip_network(
            (subnet.broadcast_address + 1, subnet.prefixlen)
        )
        cls.proxy = FrontProxyFixture(
            cls, root, proxy_subnet, runtime_fixture.ORIGIN
        )
        return {
            **native,
            "edge_tls_subnet": str(proxy_subnet),
            "trusted_proxy_cidrs": (),
            "tightened_quotas": {
                "quota_per_guest": 1,
                "quota_per_network": 2,
                "quota_global": 8,
                "session_per_guest": 1,
                "session_per_network": 4,
                "session_global": 16,
            },
        }

    @classmethod
    def configure_website(cls, root, services):
        super().configure_website(root, services)
        cls.proxy.install(services, CLIENT_NETWORKS)

    def assert_private_turn(self):
        status, session = self.private_json("POST", "/api/session", payload={})
        self.assertEqual(status, 200)
        status, result = self.private_json(
            "POST",
            "/api/turn",
            payload={"query": "氣候", "version": 0},
            headers={"Authorization": "Bearer " + session["token"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["version"], 1)
