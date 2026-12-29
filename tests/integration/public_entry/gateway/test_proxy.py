"""Check proxy admission, connection budgets and outages."""

import json
import ssl
import time
from contextlib import ExitStack, closing
from socket import create_connection
from urllib.parse import urlsplit

import pytest

from depositarai.operations.deployment import (
    front_proxy_config,
    proxy_tls_config,
)
from tests.integration.public_entry.front_proxy_fixture import (
    DOWNLOAD_BYTES,
    DOWNLOAD_PATH,
)
from tests.support import public_entry_modes as modes
from tests.support.public_entry_images import (
    PROBE_IMAGE,
)

from .fixtures import ProxyGatewayFixture


@pytest.mark.docker(job="entry-policy-native")
class NativePublicGatewayTests(ProxyGatewayFixture):
    def test_origin_requires_source_and_approved_certificate(self):
        proxy = self.compose("ps", "-q", "vm-proxy").stdout.strip()
        for network, client, expected in (
            ("container:" + proxy, "vm/client", 200),
            ("container:" + proxy, "probe/unapproved", 403),
            ("container:" + proxy, "probe/same-serial", 403),
            ("container:" + proxy, "probe/expired", "tls-denied"),
            ("container:" + proxy, "probe/wrong-ca", "tls-denied"),
            ("container:" + proxy, None, "tls-denied"),
            (self.proxy.link, "vm/client", 403),
        ):
            with self.subTest(client=client, expected=expected):
                self.proxy.probe_origin(
                    PROBE_IMAGE,
                    network=network,
                    client=client,
                    expected=expected,
                )

    def test_origin_published_port_reaches_apisix(self):
        self.assertTrue(self.proxy.published_origin_health())

    def test_proxy_https_response_policy_and_cache(self):
        self.public_probe("office-policy")

    def test_proxy_https_local_denial_and_rate_limit(self):
        self.public_probe("office-local-denial-and-limit")

    def test_proxy_https_maintenance_still_applies_http_rate_limit(self):
        modes.select(self.profile.state_root, "maintenance")
        self.addCleanup(modes.select, self.profile.state_root, "normal")
        self.public_probe("office-maintenance-limit")

    def test_incomplete_proxy_transfers_release_the_source_budget(self):
        # Connect on the fixture bridge so the Docker publish proxy does not
        # add buffering between the paused reader and the proxy.
        limit = proxy_tls_config.ConnectionBudget().peer
        for kind in ("handshake", "headers", "body", "download"):
            with self.subTest(kind=kind), ExitStack() as peers:
                started = time.monotonic()
                transfers = [
                    self.open_proxy_transfer(peers, kind) for _ in range(limit)
                ]
                self.assert_proxy_source_at_capacity()
                if kind == "headers":
                    # A later fragment must leave the original deadline intact.
                    time.sleep(max(0, started + 2.5 - time.monotonic()))
                    transfers[0].sendall(b"X-Fixture: pending\r\n")
                self.public_probe("office-guest-access")
                self.assert_private_turn()
                self.assert_proxy_transfers_closed(
                    transfers, kind, started=started
                )
                # The timed-out clients are still owned by the ExitStack.
                self.assert_proxy_budget_reusable()

    def open_proxy_transfer(self, peers, kind):
        if kind == "handshake":
            peer = create_connection(
                (str(self.proxy.subnet[4]), proxy_tls_config.PORT), timeout=2
            )
            return peers.enter_context(peer)
        receive_buffer = 4096 if kind == "download" else None
        connection = peers.enter_context(
            closing(self.proxy.proxy_connection(receive_buffer=receive_buffer))
        )
        connection.connect()
        authority = urlsplit(self.profile.public_origin).netloc
        if kind == "download":
            connection.request(
                "GET", DOWNLOAD_PATH, headers={"Host": authority}
            )
            response = peers.enter_context(connection.getresponse())
            self.assertEqual(response.status, 200)
            self.assertEqual(response.length, DOWNLOAD_BYTES)
            self.assertTrue(response.read(1))
            return response
        if kind == "body":
            prefix = (
                f"POST /api/turn HTTP/1.1\r\nHost: {authority}\r\n"
                "Content-Type: application/json\r\nContent-Length: 16\r\n\r\n{"
            )
        else:
            prefix = f"GET / HTTP/1.1\r\nHost: {authority}\r\n"
        connection.send(prefix.encode())
        return connection.sock

    def assert_proxy_source_at_capacity(self):
        with (
            closing(self.proxy.proxy_connection()) as connection,
            self.assertRaises((ConnectionResetError, ssl.SSLEOFError)),
        ):
            connection.connect()

    def assert_proxy_budget_reusable(self):
        with ExitStack() as peers:
            for _ in range(proxy_tls_config.ConnectionBudget().peer):
                connection = peers.enter_context(
                    closing(self.proxy.proxy_connection())
                )
                connection.connect()
            authority = urlsplit(self.profile.public_origin).netloc
            connection.request("GET", "/healthz", headers={"Host": authority})
            with connection.getresponse() as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(json.load(response), {"status": "ok"})

    def assert_proxy_transfers_closed(self, transfers, kind, *, started):
        if kind == "download":
            # Stream can retain pending output after the HTTP writer stops.
            # Let its 150-second idle timer run without draining the responses.
            time.sleep(160)
            return
        deadline = started + 12
        for peer in transfers:
            peer.settimeout(max(0.05, deadline - time.monotonic()))
            try:
                data = peer.recv(4096)
            except (ConnectionResetError, ssl.SSLEOFError):
                continue
            if data.startswith(b"HTTP/1.1 408 "):
                data = peer.recv(4096)
            self.assertEqual(data, b"", kind)

    def test_proxy_https_local_anubis_upstream_failure(self):
        self.compose("stop", "--timeout", "2", "antibot")
        try:
            self.public_probe("office-without-browser-check")
        finally:
            self.compose(
                "up", "--wait", "--pull", "never", "antibot", timeout=60
            )

    def test_proxy_https_local_origin_upstream_failure(self):
        with self.proxy.refused_origin_upstream():
            proxy = self.compose("ps", "-q", "vm-proxy").stdout.strip()
            self.proxy.probe_origin(
                PROBE_IMAGE,
                network="container:" + proxy,
                client="vm/client",
                expected=502,
            )
            self.public_probe(
                "office-unavailable", "/healthz", "502", "bad_gateway"
            )

    def test_proxy_planned_maintenance_keeps_healthy_origin_closed(self):
        published = self.compose("port", "vm-proxy", "8443").stdout.strip()
        port = int(published.rsplit(":", 1)[-1])
        marker = (
            self.proxy.certs / "vm" / front_proxy_config.VM_MAINTENANCE_FILE
        )
        self.assertTrue(self.proxy.published_health(port))
        marker.write_text("2099-01-01T00:00:00Z\n")
        try:
            for path in ("/", "/api/turn"):
                self.proxy.assert_proxy_maintenance(
                    port,
                    path=path,
                    retry_after="Thu, 01 Jan 2099 00:00:00 GMT",
                    planned=True,
                )
            marker.write_text("2000-01-01T00:00:00Z\n")
            self.proxy.assert_proxy_maintenance(port, planned=True)
        finally:
            marker.unlink()
        self.assertTrue(self.proxy.published_health(port))
