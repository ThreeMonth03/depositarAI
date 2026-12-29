"""Exercise the reverse tunnel and its failure responses."""

import json
import ssl
import time
from contextlib import ExitStack, closing
from ipaddress import ip_network
from socket import create_connection
from urllib.parse import urlsplit

import pytest

from depositarai.operations.deployment import (
    front_proxy_config,
    proxy_tls_config,
)
from tests.integration.public_entry.entry_fixture import (
    reserve_port,
)
from tests.integration.public_entry.front_proxy_fixture import (
    ORIGIN_NAME,
    FrontProxyFixture,
    loopback_forwarder,
    tls_upstream,
)
from tests.integration.public_entry.front_proxy_probe import (
    TLSConnection,
    assert_response_policy,
)
from tests.support.public_entry_images import (
    PROBE_IMAGE,
)

from .fixtures import NativePublicGatewayFixture

HTML_ACCEPT = "text/html,application/xhtml+xml,*/*;q=0.8"
BAD_GATEWAY = b'{"error":{"code":"bad_gateway"}}'
GATEWAY_TIMEOUT = b'{"error":{"code":"gateway_timeout"}}'


@pytest.mark.docker(job="entry-policy")
class SSHReverseFrontProxyTests(NativePublicGatewayFixture):
    @classmethod
    def profile_overrides(cls, root):
        native = super().profile_overrides(root)
        subnet = ip_network(cls.subnet)
        proxy_subnet = ip_network(
            (subnet.broadcast_address + 1, subnet.prefixlen)
        )
        cls.listener = cls.enterClassContext(reserve_port())
        cls.public_port = cls.listener.getsockname()[1]
        public_origin = f"https://public.test:{cls.public_port}"
        cls.proxy = FrontProxyFixture(cls, root, proxy_subnet, public_origin)
        return {
            **native,
            "public_origin": public_origin,
            "edge_tls_subnet": str(proxy_subnet),
            "trusted_proxy_cidrs": (),
        }

    @classmethod
    def configure_website(cls, root, services):
        super().configure_website(root, services)
        cls.proxy.start_origin(transport=proxy_tls_config.SSH_REVERSE)

    @classmethod
    def start_entry(cls):
        super().start_entry()
        cls.forward = cls.enterClassContext(ExitStack())
        cls.relay = cls.forward.enter_context(
            loopback_forwarder(cls.proxy.origin_port)
        )
        forward_port = cls.relay.server_address[1]
        cls.compose_proxy = compose_proxy = cls.proxy.reverse_proxy_command(
            forward_port
        )
        cls.addClassCleanup(
            cls.command, [*compose_proxy, "down", "--timeout", "2"]
        )
        merged = json.loads(
            cls.command([*compose_proxy, "config", "--format", "json"]).stdout
        )["services"]["edge"]
        if merged["network_mode"] != "host" or merged.get("ports"):
            raise AssertionError("expected host network without publication")
        cls.command(
            [
                *compose_proxy,
                "run",
                "--rm",
                "--no-deps",
                "--pull",
                "never",
                "edge",
                "-t",
                "-c",
                "/run/edge-tls/nginx-rendered.conf",
            ]
        )
        cls.listener.close()
        try:
            cls.command([*compose_proxy, "up", "--wait", "--pull", "never"])
            cls.assert_proxy_ready()
        except AssertionError as error:
            logs = cls.command(
                [*compose_proxy, "logs", "--tail", "10", "edge"]
            )
            raise AssertionError(
                f"{error}\n{logs.stdout}\n{logs.stderr}"
            ) from None
        cls.identity = cls.command(
            [*compose_proxy, "ps", "-q", "edge"]
        ).stdout.strip()
        if not cls.identity:
            raise AssertionError("missing proxy fixture")

    @classmethod
    def assert_proxy_ready(cls):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                if not cls.proxy.published_health(cls.public_port):
                    raise AssertionError("proxy health check failed")
            except ConnectionRefusedError:
                time.sleep(0.1)
            else:
                return
        raise AssertionError("proxy HTTPS listener did not start")

    def test_forwarded_mtls_reaches_apisix_and_fails_closed(self):
        with self.forward:
            relay = self.relay
            forward_port = relay.server_address[1]
            self.assert_proxy_rejects_unlisted_peer()
            relay.stalled.set()
            self.assert_proxy_outage_html(504)
            self.assert_proxy_outage_html(504, method="HEAD")
            self.proxy.assert_proxy_json_failure(
                self.public_port,
                "GET",
                "/api/turn",
                504,
                GATEWAY_TIMEOUT,
                accept=HTML_ACCEPT,
            )
            relay.stalled.clear()
            for status in (None, 503, 502, 504):
                with self.subTest(upstream_status=status):
                    self.assert_upstream_failure(relay, status=status)

        self.assert_proxy_outage_html(502)
        self.assert_proxy_outage_html(502, method="HEAD")
        self.assert_proxy_outage_html(
            502, path="/apiary?next=/api/turn", accept="Text/HTML;q=0.5"
        )
        self.assert_proxy_non_navigation_json()
        self.assert_proxy_maintenance_during_outage()
        with loopback_forwarder(
            self.proxy.origin_port, listen_port=forward_port
        ):
            self.assert_proxy_ready()
            current = self.command(
                [*self.compose_proxy, "ps", "-q", "edge"]
            ).stdout.strip()
            self.assertEqual(current, self.identity)

    def assert_proxy_outage_html(
        self, status, *, method="GET", path="/", accept=HTML_ACCEPT
    ):
        if method == "HEAD":
            actual_status, headers, raw_body = self.proxy.proxy_head_response(
                self.public_port, path, accept=accept
            )
        else:
            with self.proxy.proxy_response(
                self.public_port, method, path, accept=accept
            ) as response:
                actual_status = response.status
                headers = response.headers
                raw_body = response.read()
        self.assertEqual(actual_status, status)
        assert_response_policy(headers, hsts=self.proxy.hsts)
        self.assertEqual(
            headers.get_all("Content-Type"), ["text/html; charset=utf-8"]
        )
        self.assertEqual(headers.get_all("Retry-After"), ["60"])
        self.assertIsNone(headers.get("X-DepositAR-Maintenance"))
        if method == "HEAD":
            self.assertEqual(len(raw_body), 0, "unexpected HEAD body bytes")
            return
        body = raw_body.decode()
        self.assertIn("服務暫時無法使用", body)
        self.assertIn("請稍後再試。", body)
        self.assertIn("Service temporarily unavailable", body)
        self.assertIn("Please try again shortly.", body)
        self.assertNotIn(ORIGIN_NAME, body)
        self.assertNotIn(proxy_tls_config.LOOPBACK, body)
        self.assertNotIn('"error"', body)
        self.assertNotIn("Traceback", body)

    def assert_proxy_non_navigation_json(self):
        for method, path, accept in (
            ("GET", "/api", HTML_ACCEPT),
            ("GET", "/api/turn", HTML_ACCEPT),
            ("POST", "/", HTML_ACCEPT),
            ("GET", "/", "application/json"),
            ("GET", "/", "text/html;q=0, */*"),
            ("GET", "/", None),
        ):
            with self.subTest(method=method, path=path, accept=accept):
                self.proxy.assert_proxy_json_failure(
                    self.public_port,
                    method,
                    path,
                    502,
                    BAD_GATEWAY,
                    accept=accept,
                )

    def assert_proxy_maintenance_during_outage(self):
        marker = (
            self.proxy.certs / "vm" / front_proxy_config.VM_MAINTENANCE_FILE
        )
        marker.write_text("2000-01-01T00:00:00Z\n")
        try:
            for path in ("/", "/api/turn"):
                with self.subTest(maintenance_path=path):
                    self.proxy.assert_proxy_maintenance(
                        self.public_port,
                        path=path,
                        accept=HTML_ACCEPT,
                        planned=True,
                    )
        finally:
            marker.unlink()
        self.assert_proxy_outage_html(502)

    def assert_proxy_rejects_unlisted_peer(self):
        with create_connection(
            (proxy_tls_config.LOOPBACK, self.public_port),
            timeout=2,
            source_address=("127.0.0.2", 0),
        ) as peer:
            try:
                received = peer.recv(1)
            except ConnectionResetError:
                return
            self.assertEqual(received, b"")

    def assert_upstream_failure(self, relay, *, status):
        body = b'{ "error": { "code": "upstream_unavailable" } }'
        with tls_upstream(
            self.proxy.certs / "origin", status=status, body=body
        ) as (
            port,
            requested,
        ):
            relay.origin_port = port
            self.proxy.assert_proxy_json_failure(
                self.public_port,
                "POST",
                "/api/turn",
                status if status is not None else 504,
                body if status is not None else GATEWAY_TIMEOUT,
                accept=HTML_ACCEPT,
            )
            self.assertTrue(
                requested.is_set(), "origin received no HTTP request"
            )

    def test_loopback_still_requires_the_enrolled_client_leaf(self):
        try:
            status, _, _ = self.proxy.origin_health()
        except ssl.SSLError:
            pass
        else:
            self.assertEqual(status, 400)
        status, _, _ = self.proxy.origin_health("probe/unapproved")
        self.assertEqual(status, 403)
        self.proxy.probe_origin(
            PROBE_IMAGE,
            network=self.proxy.link,
            client="vm/client",
            expected=403,
        )

    def test_reverse_origin_shares_total_budget_without_peer_throttle(self):
        with (
            loopback_forwarder(self.proxy.origin_port) as relay,
            ExitStack() as peers,
        ):
            host, port = relay.server_address
            context = self.proxy.origin_context("vm/client")
            started = time.monotonic()
            # All forwarded streams have the same physical peer at the origin.
            # The proxy already limited each client separately.
            transfers = []
            for _ in range(48):
                connection = peers.enter_context(
                    closing(
                        TLSConnection(
                            host, port, name=ORIGIN_NAME, context=context
                        )
                    )
                )
                connection.connect()
                transfers.append(connection.sock)
            with self.assertRaises((ConnectionResetError, ssl.SSLEOFError)):
                self.proxy.origin_health("vm/client", port=port)
            host_header = urlsplit(self.profile.public_origin).netloc
            connection.request(
                "GET", "/healthz", headers={"Host": host_header}
            )
            with connection.getresponse() as response:
                self.assertEqual(response.status, 200)
                response.read()
            # The health request has its own HTTP keepalive deadline.
            transfers.pop()
            for peer in transfers:
                peer.settimeout(max(0.05, started + 7 - time.monotonic()))
                self.assertEqual(peer.recv(1), b"")
            self.assertEqual(
                self.proxy.origin_health("vm/client", port=port)[0], 200
            )
