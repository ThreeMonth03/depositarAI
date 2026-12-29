"""Follow public routes and quotas through a release switch."""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.client import HTTPConnection, HTTPException
from ipaddress import IPv4Network
from threading import Event
from urllib.parse import urlsplit

import pytest

from depositarai.operations.deployment import (
    tls,
)
from depositarai.website_backend.origin import OPERATOR_PREFIX
from tests.integration.public_entry import (
    native_listener_probe,
    runtime_fixture,
)
from tests.support.public_entry_images import (
    PROBE_IMAGE,
)

from .fixtures import ProxyGatewayFixture


@pytest.mark.docker(job="entry-gateway")
class NativePublicGatewaySwitchTests(ProxyGatewayFixture):
    @contextmanager
    def monitor_proxy_edge(self):
        ready, stop = Event(), Event()
        published = self.compose("port", "vm-proxy", "8443").stdout.strip()
        host, port = published.split(":")
        self.assertEqual(host, "127.0.0.1")

        def watch():
            last_ok = time.monotonic()
            max_gap = 0
            while not stop.is_set():
                if self.proxy_available(int(port)):
                    now = time.monotonic()
                    max_gap = max(max_gap, now - last_ok)
                    last_ok = now
                    ready.set()
                stop.wait(0.5)
            return max(max_gap, time.monotonic() - last_ok)

        with ThreadPoolExecutor(max_workers=1) as pool:
            monitor = pool.submit(watch)
            try:
                self.assertTrue(ready.wait(10), "proxy HTTPS probe not ready")
                yield
            finally:
                stop.set()
                self.assertLess(monitor.result(), 15, "proxy health probe gap")
        # The machine in front may need a moment to find the new route.
        for _ in range(30):
            if self.proxy_available(int(port)):
                break
            time.sleep(0.5)
        else:
            self.fail("proxy probe failed")

    def proxy_available(self, port):
        try:
            return self.proxy.published_health(port)
        except (OSError, HTTPException):
            return False

    def change_route(self, revision):
        with self.monitor_proxy_edge():
            self.gateway.switch(revision)

    def assert_direct_denied(self):
        authority = urlsplit(self.profile.public_origin).netloc
        key = self.profile.edge_secret_file.read_text().strip()
        headers = {"Host": authority, "X-Depositar-Edge-Key": key}
        with closing(
            HTTPConnection("127.0.0.1", self.gateway.port, timeout=5)
        ) as connection:
            connection.request("GET", "/_depositar_check", headers=headers)
            self.assertEqual(connection.getresponse().status, 404)
        network = IPv4Network(self.subnet)
        address, entry = str(network[2]), str(network[3])
        ca = self.profile.native_gateway_tls / tls.CA_CERT
        native_listener_probe.closed(address, 8080)
        native_listener_probe.closed(entry, 9080)
        native_listener_probe.denied(address, 8081, authority, key, ca)
        native_listener_probe.denied(entry, 9443, authority, key, ca)
        self.compose(
            "exec",
            "-T",
            "probe",
            "python",
            "-B",
            "/probe.py",
            "isolated",
            address,
            entry,
        )

    def bridge_client(self, *, reuse=False):
        network = IPv4Network(self.subnet)
        ca = self.profile.native_gateway_tls / tls.CA_CERT
        volumes = [
            f"{self.profile.edge_secret_file}:/fixture-key:ro",
            f"{ca}:/fixture-ca.pem:ro",
            f"{native_listener_probe.__file__}:/probe.py:ro",
        ]
        root = self.compose_file.parent
        if reuse:
            wrong_peer = root / "wrong-peer"
            tls.issue_generation(
                root / "ca", wrong_peer, {"other-client": "client"}
            )
            volumes.extend(
                f"{wrong_peer / ('other-client.' + ext)}:/wrong-peer.{ext}:ro"
                for ext in ("pem", "key")
            )
        self.command(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                self.gateway.ingress,
                *(["--ip", str(network[3])] if reuse else []),
                "--user",
                f"{os.geteuid()}:{os.getegid()}",
                "--cap-drop",
                "ALL",
                "--read-only",
                "--security-opt",
                "no-new-privileges",
                "-e",
                "NVIDIA_VISIBLE_DEVICES=void",
                *(
                    option
                    for volume in volumes
                    for option in ("--volume", volume)
                ),
                PROBE_IMAGE,
                "python",
                "-B",
                "/probe.py",
                str(network[2]),
                str(network[3]),
                urlsplit(self.profile.public_origin).netloc,
                "reuse" if reuse else "same-bridge",
            ]
        )

    def assert_reused_address_denied(self):
        entry = self.compose("ps", "-q", "public-entry").stdout.strip()
        self.command(
            ["docker", "network", "disconnect", self.gateway.ingress, entry]
        )
        try:
            self.bridge_client(reuse=True)
        finally:
            subnet = IPv4Network(self.subnet)
            self.command(
                [
                    "docker",
                    "network",
                    "connect",
                    "--ip",
                    str(subnet[3]),
                    self.gateway.ingress,
                    entry,
                ]
            )
        # The network needs a moment until it carries requests again.
        self.public_probe("office-guest-access", "15")

    def native_turn(self, revision, source, expect=200):
        self.public_probe("office", source, str(expect))
        path = OPERATOR_PREFIX + "/api/session"
        status, session = self.private_json("POST", path, payload={})
        self.assertEqual(status, 200)
        try:
            self.assertEqual(session["revision"], revision)
        finally:
            status, _ = self.private_json(
                "DELETE",
                path,
                headers={"Authorization": "Bearer " + session["token"]},
            )
            self.assertEqual(status, 200)

    def test_public_route_and_counters_follow_switch_and_rollback(self):
        origin = self.proxy.origin_identity()
        origin_runtime = self.proxy.origin_runtime()
        entry = self.compose(
            "ps", "-q", "public-entry", "quota-redis", "antibot"
        ).stdout
        self.assert_direct_denied()
        self.bridge_client()
        self.compose(
            "exec",
            "-T",
            "probe",
            "python",
            "-B",
            "/probe.py",
            "unverified-challenge",
        )
        self.native_turn(self.revisions[0], "client-a")
        status, access = self.private_json("GET", "/api/access")
        self.assertEqual(status, 200)
        self.assertEqual(access["mode"], "private")
        self.assertEqual(access["principal"]["kind"], "private")
        status, session = self.private_json("POST", "/api/session", payload={})
        self.assertEqual(status, 200)
        self.assertNotIn("revision", session)
        first = self.counter_snapshot()
        self.change_route(self.revisions[1])
        self.native_turn(self.revisions[1], "client-a")
        self.native_turn(self.revisions[1], "client-b")
        second = self.counter_snapshot()
        self.change_route(self.revisions[0])
        self.native_turn(self.revisions[0], "client-a", expect=429)
        self.native_turn(self.revisions[0], "client-b")
        last = self.counter_snapshot()
        self.assert_turn_counts(
            first, {"individual": [1], "network": [1], "global": [1]}
        )
        self.assert_turn_counts(
            second, {"individual": [1, 2], "network": [1, 2], "global": [3]}
        )
        # The individual rule counts the rejected attempt before APISIX
        # reaches the network and global rules.
        self.assert_turn_counts(
            last, {"individual": [2, 3], "network": [2, 2], "global": [4]}
        )
        self.assertEqual(
            self.compose(
                "ps", "-q", "public-entry", "quota-redis", "antibot"
            ).stdout,
            entry,
        )
        self.assertEqual(self.proxy.origin_identity(), origin)
        self.assertEqual(self.proxy.origin_runtime(), origin_runtime)
        self.assert_direct_denied()
        self.assert_reused_address_denied()
        self.assert_long_proxy_turn()
        self.assert_disabled_public_mode_reports_upgrade_required()

    def assert_long_proxy_turn(self):
        flag = self.compose_file.parent / "allow-long-turn"
        flag.touch()
        request = ("exec", "-T", "probe", "python", "-B", "/probe.py")
        try:
            with ThreadPoolExecutor(max_workers=1) as worker:
                running = worker.submit(
                    self.compose, *request, "office-long-turn", timeout=145
                )
                self.wait_for_long_turn(running)
                self.public_probe("office-guest-access")
                self.assert_private_turn()
                running.result()
        finally:
            flag.unlink()

    def wait_for_long_turn(self, running):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if running.done():
                running.result()
                self.fail("public search completed without its fixture delay")
            probe = self.compose(
                "exec",
                "-T",
                "release-a",
                "python",
                "-B",
                "-c",
                "import urllib.request; print(urllib.request.urlopen("
                "'http://conversation-api:8000/__calls', timeout=2)"
                ".read().decode())",
                timeout=5,
            )
            if json.loads(probe.stdout).get("long_turn_active"):
                return
            time.sleep(0.5)
        self.fail("public search did not reach its fixture delay")

    def assert_disabled_public_mode_reports_upgrade_required(self):
        web = self.composition["services"]["release-a"]
        web["environment"].pop("WEB_PUBLIC_ORIGIN")
        self.check_incompatible_release()
        web["entrypoint"] = ["python", "-I", "-S", "-m", "http.server", "8000"]
        web["command"] = []
        web["healthcheck"]["test"] = [
            "CMD",
            "python",
            "-I",
            "-S",
            "-c",
            "from http.client import HTTPConnection; "
            "conn = HTTPConnection('127.0.0.1', 8000, timeout=2); "
            "conn.request('GET', '/_depositar_public/v1/auth'); "
            "assert conn.getresponse().status == 404",
        ]
        self.check_incompatible_release()

    def check_incompatible_release(self):
        self.write_compose()
        self.compose(
            "up",
            "--wait",
            "--wait-timeout",
            "30",
            "--no-deps",
            "--pull",
            "never",
            "release-a",
            timeout=45,
        )
        self.compose(
            "exec",
            "-T",
            "probe",
            "python",
            "-B",
            "/probe.py",
            "incompatible",
            timeout=40,
        )

    def assert_turn_counts(self, snapshot, expected):
        self.assertEqual(runtime_fixture.turn_counts(snapshot), expected)
