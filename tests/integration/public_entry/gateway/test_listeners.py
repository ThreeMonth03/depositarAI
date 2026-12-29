"""Check public routes, keepalive and ingress isolation."""

import json
from contextlib import closing
from http.client import HTTPConnection
from socket import create_connection
from urllib.parse import urlsplit

import pytest

from tests.integration.public_entry.entry_fixture import (
    reserve_port,
)
from tests.support.public_entry_antibot import INGRESS
from tests.support.public_entry_compose import (
    publishing_subnet,
)
from tests.support.public_entry_gateway import gateway_routes

from .fixtures import CLIENT_NETWORKS, NativePublicGatewayFixture


@pytest.mark.docker(job="entry-policy")
class NativePublicKeepaliveTests(NativePublicGatewayFixture):
    publish_entry = True

    @classmethod
    def profile_overrides(cls, root):
        cls.listener = cls.enterClassContext(reserve_port())
        return {
            **super().profile_overrides(root),
            "loopback_port": cls.listener.getsockname()[1],
        }

    @classmethod
    def start_entry(cls):
        cls.listener.close()
        super().start_entry()

    @staticmethod
    def render_route(alias, *, native_public):
        # Label the TLS hop without changing its keepalive behavior.
        include = "include /etc/nginx/public-website.conf;"
        routes = gateway_routes(alias, native_public=native_public).replace(
            include,
            include + "\n        add_header X-Fixture-Connection $connection;",
        )
        private = "include /etc/nginx/website-private.conf;"
        return routes.replace(
            private,
            private + "\n        add_header X-Fixture-Upstream "
            "$upstream_status always;",
        )

    @classmethod
    def configure_website(cls, root, services):
        super().configure_website(root, services)
        # Avoid periodic health traffic refreshing the pool during the sample.
        services["public-entry"]["healthcheck"].update(
            interval="60s", start_period="30s", start_interval="1s"
        )

    def test_mtls_upstream_pool_expires_before_five_second_boundary(self):
        self.public_probe("mtls-keepalive")

    def test_hidden_api_paths_stop_before_the_website_backend(self):
        # APISIX rejects unknown routes before the website can select one.
        authority = f"127.0.0.1:{self.gateway.port}"
        with closing(HTTPConnection(authority, timeout=5)) as client:
            client.request("GET", "/healthz")
            with client.getresponse() as response:
                self.assertEqual(
                    response.getheader("X-Fixture-Upstream"), "200"
                )
        for path in ("/api/.hidden", "/api/nested/%2ehidden"):
            with self.subTest(path=path):
                with closing(HTTPConnection(authority, timeout=5)) as client:
                    client.request("GET", path)
                    with client.getresponse() as response:
                        self.assertEqual(response.status, 404)
                        self.assertIsNone(
                            response.getheader("X-Fixture-Upstream"), path
                        )

    def test_published_information_routes_serve_the_app_shell(self):
        authority = urlsplit(self.profile.public_origin).netloc
        with closing(
            HTTPConnection("127.0.0.1", self.profile.loopback_port, timeout=5)
        ) as connection:
            connection.request("GET", "/", headers={"Host": authority})
            with connection.getresponse() as response:
                self.assertEqual(response.status, 200)
                shell = response.read()
            for path in ("/help", "/privacy", "/privacy?lang=en"):
                with self.subTest(path=path):
                    connection.request(
                        "GET", path, headers={"Host": authority}
                    )
                    with connection.getresponse() as response:
                        self.assertEqual(response.status, 200)
                        self.assertEqual(
                            response.getheader("Cache-Control"), "no-store"
                        )
                        self.assertEqual(response.read(), shell)

    def test_only_edge_is_on_ingress_and_publishes_loopback(self):
        roles = (
            "public-edge",
            "public-entry",
            "quota-redis",
            "antibot",
            "release-a",
            "release-b",
        )
        rows = {}
        for role in roles:
            identifier = self.compose("ps", "--quiet", role).stdout.strip()
            rows[role] = json.loads(
                self.command(["docker", "inspect", identifier]).stdout
            )[0]
        edge = rows.pop("public-edge")
        ingress = self.project + "_" + INGRESS
        settings = edge["NetworkSettings"]
        self.assertEqual(
            set(settings["Networks"]),
            {
                ingress,
                *(
                    self.project + "_" + name
                    for name in ("antibot-gateway", *CLIENT_NETWORKS)
                ),
            },
        )
        expected = {
            "8080/tcp": [
                {
                    "HostIp": "127.0.0.1",
                    "HostPort": str(self.profile.loopback_port),
                }
            ]
        }
        self.assertEqual(
            {
                port: bindings
                for port, bindings in settings["Ports"].items()
                if bindings
            },
            expected,
        )
        bridge = json.loads(
            self.command(["docker", "network", "inspect", ingress]).stdout
        )[0]
        self.assertFalse(bridge["Internal"])
        self.assertEqual(bridge["Driver"], "bridge")
        configured = self.composition["networks"][INGRESS]["ipam"]["config"]
        self.assertEqual(
            configured, [{"subnet": str(publishing_subnet(self.profile))}]
        )
        self.assertEqual(
            [item["Subnet"] for item in bridge["IPAM"]["Config"]],
            [item["subnet"] for item in configured],
        )
        self.assertEqual(set(bridge["Containers"]), {edge["Id"]})
        expected_networks = {
            "public-entry": {
                self.gateway.ingress,
                *(
                    self.project + "_" + name
                    for name in (
                        "antibot-gateway",
                        "website",
                        "quota",
                        "outbound",
                    )
                ),
            },
            "quota-redis": {self.project + "_quota"},
            "antibot": set(),
            "release-a": {self.gateway.network},
            "release-b": {self.gateway.network},
        }
        for role, row in rows.items():
            with self.subTest(role=role):
                self.assertTrue(row["State"]["Running"])
                self.assertEqual(
                    set(row["NetworkSettings"]["Networks"]),
                    expected_networks[role],
                )
                self.assertFalse(
                    any((row["NetworkSettings"]["Ports"] or {}).values())
                )
                self.assertFalse(row["HostConfig"]["PortBindings"])
        self.assertEqual(
            rows["antibot"]["HostConfig"]["NetworkMode"],
            "container:" + edge["Id"],
        )
        address = settings["Networks"][ingress]["IPAddress"]
        for port in (8923, 9090):
            with (
                self.subTest(port=port),
                self.assertRaises(ConnectionRefusedError),
            ):
                with create_connection((address, port), timeout=2):
                    self.fail("Anubis listener exposed on ingress")
