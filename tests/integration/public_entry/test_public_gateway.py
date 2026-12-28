"""Opt-in check of the real anonymous challenge and identity contract."""

import json
import os
import re
import shutil
import ssl
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from http.client import HTTPConnection, HTTPException
from ipaddress import IPv4Network, ip_network
from pathlib import Path
from socket import create_connection
from threading import Event
from urllib.parse import urlsplit

import pytest

from depositarai import private_io
from depositarai.operations.deployment import (
    front_proxy_config,
    proxy_tls_config,
    session_redis_config,
    tls,
)
from depositarai.operations.image_recipes import ANUBIS_IMAGE, NGINX_BASE
from depositarai.website_backend.origin import OPERATOR_PREFIX
from depositarai.website_backend.site_notice import ALLOWANCE_KEY_FILE
from depositarai.website_backend.site_notice import MOUNT as NOTICE_MOUNT
from scripts.ci.web import web_sessions
from tests.integration.network_fixture import retry_networks
from tests.integration.public_entry import native_listener_probe
from tests.integration.public_entry import test_runtime as runtime_fixture
from tests.integration.public_entry.entry_fixture import (
    isolate_entry,
    reserve_port,
    stage_entry,
)
from tests.integration.public_entry.front_proxy_fixture import (
    DOWNLOAD_BYTES,
    DOWNLOAD_PATH,
    ORIGIN_NAME,
    FrontProxyFixture,
    loopback_forwarder,
    tls_upstream,
)
from tests.integration.public_entry.front_proxy_probe import (
    TLSConnection,
    assert_response_policy,
)
from tests.integration.public_entry.gateway_switch_fixture import (
    GatewaySwitchFixture,
)
from tests.support import public_entry_modes as modes
from tests.support.public_entry_antibot import INGRESS
from tests.support.public_entry_compose import (
    PublicEntryConfig,
    publishing_subnet,
)
from tests.support.public_entry_gateway import gateway_routes
from tests.support.public_entry_images import (
    OLD_ANUBIS_IMAGE,
    PROBE_IMAGE,
    WEB_COMMAND,
)

HTML_ACCEPT = "text/html,application/xhtml+xml,*/*;q=0.8"
BAD_GATEWAY = b'{"error":{"code":"bad_gateway"}}'
GATEWAY_TIMEOUT = b'{"error":{"code":"gateway_timeout"}}'
CLIENT_NETWORKS = ("client-a", "client-b")
SHORT_LIFETIME_SECONDS = 8
AUDIT_IPV6 = "2001:db8:abcd:12ff::73"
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
        listen 8080;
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
    fixtures = Path(__file__).resolve().parent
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
            "volumes": [f"{upstream}:/fixture.conf:ro"],
        },
        "probe": {
            **common,
            "image": PROBE_IMAGE,
            "entrypoint": ["python", "-c", "import time; time.sleep(600)"],
            "networks": list(CLIENT_NETWORKS),
            "volumes": [
                f"{fixtures / 'anubis_identity_probe.py'}:/probe.py:ro",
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
    def profile_overrides(cls, _root):
        return {}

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


@pytest.mark.docker(job="entry-policy")
class RealAnubisIdentityTests(AnubisRuntimeFixture):
    @classmethod
    def configure_website(cls, root, services):
        super().configure_website(root, services)
        config = root / "public-entry/antibot-nginx.conf"
        config.write_text(
            config.read_text()
            .replace(
                "    limit_req_zone $server_name zone=entry_global",
                "    map $http_x_fixture_saturated $fixture_site_key {\n"
                '        default "";\n        1 site;\n    }\n'
                "    limit_req_zone $fixture_site_key "
                "zone=fixture_site:1m rate=1r/m;\n"
                "    limit_req_zone $server_name zone=entry_global",
            )
            .replace(
                "        limit_req zone=entry_global",
                "        limit_req zone=fixture_site;\n"
                "        limit_req zone=entry_global",
            )
        )

    def test_global_rate_saturation_does_not_block_visitors(self):
        result = self.compose(
            "exec", "-T", "probe", "python", "-B", "/probe.py", "saturation"
        )
        rejected = set(json.loads(result.stdout))
        lines = self.compose("logs", "--no-log-prefix", "public-edge")
        events = [
            json.loads(line)
            for line in lines.stdout.splitlines()
            if line.startswith("{")
        ]
        samples = [
            event
            for event in events
            if event.get("request_id") in rejected
            and event["event"] == "rate_limit"
        ]
        self.assertTrue(samples)
        for event in samples:
            self.assertEqual(event["blocked"], "0")
            self.assertGreater(event["sample_count"], 0)
            self.assertNotIn("client_ip", event)
        self.assertNotIn('"event":"abuse_block_started"', lines.stdout)
        if shutil.which("alloy") and shutil.which("loki"):
            from tests.integration.observability.test_abuse_alerts import (
                AbuseAlertFixture,
            )

            AbuseAlertFixture(self).check_shared_saturation(samples[0])

    def test_anubis_version_switch_keeps_pass_and_renews_challenge(self):
        def switch(image):
            self.composition["services"]["antibot"]["image"] = image
            self.write_compose()
            self.compose(
                "up", "--wait", "--pull", "never", "antibot", timeout=60
            )

        for previous, target in (
            (OLD_ANUBIS_IMAGE, ANUBIS_IMAGE),
            (ANUBIS_IMAGE, OLD_ANUBIS_IMAGE),
        ):
            with self.subTest(target=target.split("@")[0]):
                try:
                    switch(previous)
                    self.anubis_version_probe("prepare", previous)
                    switch(target)
                    self.anubis_version_probe("check", target)
                finally:
                    switch(ANUBIS_IMAGE)

    def anubis_version_probe(self, action, image):
        self.compose(
            "exec",
            "-T",
            "probe",
            "python",
            "-B",
            "/probe.py",
            "version-transition",
            action,
            str(int(image == ANUBIS_IMAGE)),
        )

    def test_adaptive_tiers_and_pass_continuity(self):
        self.compose(
            "exec",
            "-T",
            "probe",
            "python",
            "-B",
            "/probe.py",
            "adaptive-before-restart",
        )
        policy = self.profile.state_root / "public-entry/antibot-policy.yaml"
        original = policy.read_text()
        modified = json.loads(original)
        modified["thresholds"][0]["challenge"]["difficulty"] = 4
        try:
            policy.write_text(json.dumps(modified))
            self.compose("restart", "antibot", timeout=60)
            self.start_entry()
            self.compose(
                "exec",
                "-T",
                "probe",
                "python",
                "-B",
                "/probe.py",
                "adaptive-after-restart",
            )
        finally:
            policy.write_text(original)
            self.compose("restart", "antibot", timeout=60)
            self.start_entry()

    def test_real_pass_cookie_and_guest_binding(self):
        result = self.compose(
            "exec", "-T", "probe", "python", "-B", "/probe.py", "binding"
        )
        self.assertEqual(result.stdout.strip(), "cookie and binding passed")

        # Only the disposable Anubis lifetime changes. A real pass is first
        # accepted, then replayed after it expires during this same run.
        env = self.composition["services"]["antibot"]["environment"]
        env["COOKIE_EXPIRATION_TIME"] = f"{SHORT_LIFETIME_SECONDS}s"
        self.write_compose()
        self.compose("up", "--wait", "--pull", "never", "antibot", timeout=60)
        result = self.compose(
            "exec",
            "-T",
            "probe",
            "python",
            "-B",
            "/probe.py",
            "expiry",
            str(SHORT_LIFETIME_SECONDS),
        )
        self.assertEqual(result.stdout.strip(), "expiry passed")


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
        ca, directory = root / "ca", root / "tls"
        tls.create_ca(ca)
        tls.issue_generation(ca, directory, tls.NATIVE_PEERS)
        now = int(time.time())
        window = next(
            seconds
            for seconds in range(3600, 86401)
            if seconds - now % seconds >= 900
        )
        return {
            "native_gateway_subnet": cls.subnet,
            "native_gateway_tls": directory,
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


@pytest.mark.docker(job="entry-policy")
class NativePublicTraceTests(NativePublicGatewayFixture):
    @classmethod
    def configure_website_servers(cls, root, services, base):
        super().configure_website_servers(root, services, base)
        cls.trace_root = root / "traces"
        cls.trace_root.mkdir(mode=0o700)
        web = services["release-a"]
        web["environment"]["WEB_SHARED_SEARCHES_ROOT"] = (
            "/run/depositar/traces"
        )
        web["volumes"].append(f"{cls.trace_root}:/run/depositar/traces")
        cls.configure_capture_allowances(root, services, web)

    @classmethod
    def configure_capture_allowances(cls, root, services, web):
        service = web_sessions.provision(root)
        service["networks"] = ["release"]
        services[session_redis_config.SERVICE] = service
        web["depends_on"] = {
            session_redis_config.SERVICE: {"condition": "service_healthy"}
        }
        web["environment"].update(
            WEB_SESSION_REDIS_HOST=session_redis_config.SERVICE,
            WEB_SESSION_REDIS_PASSWORD_FILE=session_redis_config.SECRET_TARGET,
            WEB_OPERATOR_NAME="Example Operator",
            WEB_OPERATOR_EMAIL="privacy@example.test",
        )
        web["volumes"].append(web_sessions.password_mount(root))

        fd = private_io.open_directory(root / "site-notice", create=True)
        try:
            private_io.write_file(
                fd, ALLOWANCE_KEY_FILE, b"e" * 64, max_bytes=64
            )
        finally:
            os.close(fd)
        web["volumes"].append(
            web_sessions.bind_mount(root / "site-notice", str(NOTICE_MOUNT))
        )

    def test_both_listeners_capture_consented_turns(self):
        self.check_public_capture()
        self.check_private_capture()

    def check_public_capture(self):
        query = "尋找沿岸潮位觀測"
        identifier = self.public_probe("native-trace", query).stdout.strip()
        self.assertRegex(identifier, r"^[0-9a-f]{32}$")
        event = self.read_captured_turn(identifier)
        self.assertEqual(event["input"]["query"], query)
        self.assertEqual(event["shared_search_id"], identifier)
        self.assertEqual(
            event["identities"]["bff_revision"], self.revisions[0]
        )

    def check_private_capture(self):
        status, access = self.private_json(
            "GET", "/api/access", headers={"X-Depositar-Access-Version": "3"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(access["mode"], "private")
        policy = access["trace_policy"]
        self.assertIs(policy["available"], True)
        status, session = self.private_json(
            "POST",
            "/api/session",
            payload={
                "capture": True,
                "consent_version": policy["consent_version"],
            },
        )
        self.assertEqual(status, 200)
        self.assertNotIn("revision", session)
        self.assertIs(session["trace"]["enabled"], True)

        query = "尋找河口潮汐資料"
        status, turn = self.private_json(
            "POST",
            "/api/turn",
            payload={"query": query, "version": 0},
            headers={"Authorization": "Bearer " + session["token"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(turn["version"], 1)
        identifier = session["trace"]["shared_search_id"]
        self.assertRegex(identifier, r"^[0-9a-f]{32}$")
        event = self.read_captured_turn(identifier)
        self.assertEqual(
            event["identities"]["bff_revision"], self.revisions[0]
        )
        self.assertEqual(event["shared_search_id"], identifier)
        self.assertEqual(
            event["consent"]["consent_version"], policy["consent_version"]
        )
        self.assertEqual(event["input"]["query"], query)

    def read_captured_turn(self, identifier):
        path = self.trace_root / identifier / "turn-001.json"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not path.is_file():
            time.sleep(0.05)
        self.assertTrue(path.is_file(), "consented turn was not written")
        return json.loads(path.read_text(encoding="utf-8"))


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


class ProxyAuditFixture(ProxyGatewayFixture):
    @classmethod
    def configure_website_servers(cls, root, services, base):
        super().configure_website_servers(root, services, base)
        api = services["conversation-api"]
        api["mem_limit"] = "256m"
        api["entrypoint"] = [
            "python",
            "-B",
            "-m",
            "uvicorn",
            "tests.support.public_entry.fixture:audit_api",
            "--factory",
            "--host",
            "0.0.0.0",
            "--port",
            "8000",
            "--limit-concurrency",
            "16",
            "--no-access-log",
            "--no-proxy-headers",
        ]

    def _records(self, identifier):
        logs = self.command(["docker", "logs", identifier])
        rows, audit_text = [], []
        for line in (logs.stdout + logs.stderr).splitlines():
            if line.startswith("{"):
                row = json.loads(line)
                if row.get("event") == "defense_count":
                    self.assertEqual(row.keys(), {"event", "defense", "total"})
                    self.assertIs(type(row["total"]), int)
                rows.append(row)
                line = self._audit_text(row, line)
            audit_text.append(line)
        self._assert_private("\n".join(audit_text))
        return rows

    def _audit_text(self, row, line):
        # The synthetic query is allowed only in the versioned turn event's
        # analysis field. Scan the rest of the log for all private inputs.
        if (
            row.get("schema_version") == 1
            and row.get("event") == "turn"
            and row.get("source") in {"api", "bff"}
        ):
            self.assertNotIn("question_raw", row)
            question = row.get("question_analysis")
            if isinstance(question, str):
                return json.dumps(
                    {
                        **row,
                        "question_analysis": question.replace(
                            "synthetic_audit_query", "[fixture question]"
                        ),
                    },
                    ensure_ascii=False,
                )
        return line

    def _assert_private(self, raw):
        forbidden = {
            "user_agent": (
                "synthetic-audit-agent",
                "public-entry-contract-fixture",
            ),
            "query": ("synthetic_audit_query",),
            "path": ("synthetic-audit-path",),
            "cookie": ("synthetic-audit-cookie",),
            "source_ipv4": ("192.0.2.73",),
            "source_ipv6": (AUDIT_IPV6,),
            "client_request_id": ("0123456789abcdef" * 2,),
            "credential": tuple(secret * 64 for secret in "abcdef"),
        }
        path = self.compose_file.parent / "audit-secrets.json"
        if path.is_file() and path.stat().st_size:
            secrets = json.loads(path.read_text())
            forbidden.update(
                {name: (value,) for name, value in secrets.items()}
            )
        for field, values in forbidden.items():
            if any(value in raw for value in values):
                self.fail(field)
        text = raw.replace("http://0.0.0.0:8000", "[listener]")
        if re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", text):
            self.fail("source_ipv4")

    def _service_records(self, role):
        identifier = self.compose("ps", "-q", role).stdout.strip()
        self.assertTrue(identifier, role)
        return self._records(identifier)

    def _assert_application_record(self, rows, request_id, event, route):
        self.assertTrue(
            any(
                (row.get("request_id"), row.get("event"), row.get("route"))
                == (request_id, event, route)
                for row in rows
            ),
            (request_id, event, route),
        )

    def _assert_anubis_request_logging_is_suppressed(self):
        identifier = self.compose("ps", "-q", "antibot").stdout.strip()
        logging = self.command(
            [
                "docker",
                "inspect",
                "--format",
                "{{json .HostConfig.LogConfig}}",
                identifier,
            ]
        ).stdout.strip()
        self.assertEqual(
            json.loads(logging),
            {"Type": "local", "Config": {"max-size": "10m", "max-file": "3"}},
        )

        logs = self.command(["docker", "logs", identifier])
        self.assertFalse(logs.stdout or logs.stderr, "Anubis emitted logs")


@pytest.mark.docker(job="entry-policy-runtime")
class ProxyAnubisLoggingMutationTests(ProxyAuditFixture):
    @classmethod
    def configure_website(cls, root, services):
        super().configure_website(root, services)
        services["antibot"]["environment"]["SLOG_LEVEL"] = "ERROR"

    def test_error_level_fails_the_privacy_assertion(self):
        self.public_probe("office-audit-invalid-proof")
        with self.assertRaisesRegex(AssertionError, "Anubis emitted logs"):
            self._assert_anubis_request_logging_is_suppressed()
        identifier = self.compose("ps", "-q", "antibot").stdout.strip()
        logs = self.command(["docker", "logs", identifier])
        self.assertIn('"msg":"challenge failed"', logs.stderr)


@pytest.mark.docker(job="entry-policy")
class ProxyAbuseTests(ProxyAuditFixture):
    @classmethod
    def profile_overrides(cls, root):
        return {
            **super().profile_overrides(root),
            "abuse_allowlist": (f"{AUDIT_IPV6}/128",),
        }

    @classmethod
    def configure_website(cls, root, services):
        super().configure_website(root, services)
        # Model an IPv6 browser at the trusted proxy with an IPv4 bridge.
        config = cls.proxy.certs / "vm/nginx.conf"
        source = config.read_text()
        source = source.replace(
            "http {\n",
            "http {\n    map $http_x_fixture_ipv6 $fixture_address {\n"
            f"        1 {AUDIT_IPV6};\n"
            "        default $remote_addr;\n    }\n",
        )
        forwarded = "proxy_set_header X-Real-IP $proxy_protocol_addr;"
        if forwarded not in source:
            raise AssertionError("proxy fixture lost its forwarding rule")
        config.write_text(
            source.replace(
                forwarded, "proxy_set_header X-Real-IP $fixture_address;"
            )
        )
        path = root / "audit-secrets.json"
        path.touch(mode=0o600)
        services["probe"]["volumes"].append(f"{path}:/audit-secrets.json:rw")

    def _assert_edge_record(
        self, rows, name, request_id, event, route, status
    ):
        matching = [
            row
            for row in rows[name]
            if row.get("request_id") == request_id and row["event"] == event
        ]
        self.assertEqual(len(matching), 1, (name, request_id, event))
        record = matching[0]
        self.assertEqual(record["route"], route)
        fields = {"event", "request_id", "route", "status", "duration_ms"}
        optional = {"source"} if name != "native" else set()
        if name in {"native", "public-entry"}:
            optional.add("upstream_request_id")
        if name == "public-edge" and event != "challenge_failed":
            fields.update({"sample_count", "blocked"})
            self.assertIs(type(record["sample_count"]), int)
            self.assertGreaterEqual(record["sample_count"], 1)
            self.assertIn(record["blocked"], {"0", "1"})
        if name == "public-entry":
            fields.add("sample_count")
            self.assertRegex(record["sample_count"], r"^(?:[1-9][0-9]*)?$")
        self.assertLessEqual(fields, record.keys())
        self.assertLessEqual(record.keys(), fields | optional)
        self.assertIs(type(record["status"]), int)
        self.assertEqual(record["status"], status)
        self.assertIs(type(record["duration_ms"]), int)
        self.assertGreaterEqual(record["duration_ms"], 0)
        if name != "native" and event != "request":
            self.assertRegex(record["source"], r"^[0-9a-f]{32}$")
        return record.get("source")

    def test_classifies_apisix_rejections(self):
        ids = json.loads(self.public_probe("office-audit-apisix").stdout)
        rows = {"public-entry": self._service_records("public-entry")}
        for event, route in (("quota", "turn"), ("rate_limit", "health")):
            with self.subTest(event=event):
                self._assert_edge_record(
                    rows, "public-entry", ids[event], event, route, 429
                )

    def test_classifies_anubis_proof_responses(self):
        ids = json.loads(self.public_probe("office-audit-proofs").stdout)
        self._assert_anubis_request_logging_is_suppressed()
        rows = {"public-edge": self._service_records("public-edge")}
        for event, status in (
            ("challenge_passed", 302),
            ("challenge_retry", 302),
            ("challenge_rejected", 403),
        ):
            with self.subTest(event=event):
                self._assert_edge_record(
                    rows, "public-edge", ids[event], event, "static", status
                )

    def test_joins_edge_events_and_real_application_records(self):
        ids = json.loads(self.public_probe("office-audit").stdout)
        secrets = self.compose_file.parent / "audit-secrets.json"
        self.assertEqual(
            set(json.loads(secrets.read_text())),
            {
                "pass_cookie",
                "search_token",
            },
        )
        edge, direct = json.loads(self.public_probe("direct-audit").stdout)
        rows = {
            role: self._service_records(role)
            for role in (
                "vm-proxy",
                "public-edge",
                "public-entry",
                "release-a",
                "conversation-api",
            )
        }
        rows["origin"] = self._records(self.proxy.origin_identity()[0])
        rows["native"] = self._records(self.gateway.project + "-web-nginx-1")
        for name in (
            "vm-proxy",
            "origin",
            "public-edge",
            "public-entry",
            "native",
        ):
            with self.subTest(hop=name):
                self._assert_edge_record(
                    rows, name, ids["turn"], "request", "turn", 200
                )
        for name in ("release-a", "conversation-api"):
            self._assert_application_record(
                rows[name], ids["turn"], "request", "turn"
            )
        self._assert_observed_denials(rows, ids)
        self._assert_listener_overload(rows, ids)
        self._assert_application_record(
            rows["release-a"], direct, "request", "static"
        )
        self._assert_application_record(
            rows["release-a"], edge, "request", "health"
        )

    def _assert_listener_overload(self, rows, ids):
        self._assert_edge_record(
            rows,
            "native",
            ids["website_overload"],
            "upstream_503",
            "health",
            502,
        )
        self._assert_application_record(
            rows["release-a"], ids["api_overload"], "upstream_503", "turn"
        )
        for name, event in (
            ("release-a", "website_overload"),
            ("conversation-api", "api_overload"),
        ):
            self.assertFalse(
                any(row["request_id"] == ids[event] for row in rows[name])
            )

    def _assert_observed_denials(self, rows, ids):
        first = self._assert_edge_record(
            rows, "public-edge", ids["issued"], "challenge", "static", 403
        )
        second = self._assert_edge_record(
            rows, "public-edge", ids["gated"], "challenge_failed", "turn", 401
        )
        self.assertEqual(first, second)
        self._assert_edge_record(
            rows, "public-entry", ids["denied"], "deny", "other", 404
        )


@pytest.mark.docker(job="entry-policy")
class ProxyRollbackAuditTests(ProxyAuditFixture):
    @classmethod
    def configure_website_servers(cls, root, services, base):
        super().configure_website_servers(root, services, base)
        old = services["release-a"]
        if os.environ.get("DEPOSITAR_TEST_ROLLBACK_WEB_IMAGE"):
            old["image"] = cls.image("DEPOSITAR_TEST_ROLLBACK_WEB_IMAGE", "")
        else:
            # Keep the old website server's IDs with the regular CI image.
            # All requests still go through its real ASGI and API clients.
            old["command"] = [
                "python",
                "-c",
                "from unittest.mock import patch; "
                "patch('depositarai.website_backend.boundary."
                "adopt_authenticated_id', lambda scope: None).start(); "
                "from uvicorn.main import main; main()",
                *WEB_COMMAND[3:],
            ]

    def _assert_browser_join(self, release, source, *, rolled_back):
        browser_id = self.public_probe(
            "office-audit-rollback", source
        ).stdout.strip()
        native = self._records(self.gateway.project + "-web-nginx-1")
        records = [
            row
            for row in native
            if row.get("request_id") == browser_id
            and row.get("route") == "turn"
        ]
        self.assertEqual(len(records), 1)
        upstream_id = records[0].get("upstream_request_id", "")
        if rolled_back:
            self.assertRegex(upstream_id, r"^[0-9a-f]{32}$")
            self.assertNotEqual(upstream_id, browser_id)
        else:
            self.assertEqual(upstream_id, "")
        for role in (release, "conversation-api"):
            self._assert_application_record(
                self._service_records(role),
                upstream_id or browser_id,
                "request",
                "turn",
            )

    def test_can_follow_browser_id_after_website_rollback(self):
        self.gateway.switch(self.revisions[1])
        self._assert_browser_join("release-b", "client-a", rolled_back=False)
        self.gateway.switch(self.revisions[0])
        self._assert_browser_join("release-a", "client-b", rolled_back=True)
