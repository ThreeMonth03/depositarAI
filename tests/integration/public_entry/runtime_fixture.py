"""Run a disposable public entry and inspect its counters."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from typing import ClassVar

from depositarai.operations.deployment import gateway_config, tls
from depositarai.operations.image_recipes import (
    APISIX_IMAGE,
    NGINX_BASE,
    REDIS_BASE,
)
from depositarai.operations.shared.paths import repository_root
from scripts.ci.web.web_sessions import bind_mount
from tests.integration import network_fixture
from tests.integration.public_entry.entry_fixture import (
    isolate_entry,
    stage_entry,
    with_redis_acl_user,
)
from tests.integration.public_entry.session_fixture import (
    configure_session_fixture,
    session_failure,
)
from tests.support.public_entry_compose import (
    PublicEntryConfig,
    gateway_mounts,
)

ROOT = repository_root()
ORIGIN = "https://public.test:9443"
DEFAULT_FIXTURE_SOURCE = "203.0.113.9"


def _install_counter_reader(root):
    """Observe only the disposable fixture's admission keys."""
    path = root / "public-entry/redis-start.sh"
    path.write_text(with_counter_reader(path.read_text()))


def with_counter_reader(script):
    return with_redis_acl_user(
        script,
        "user fixture-counter-reader on #%s "
        "~plugin-limit-count:v1:/routes/turn:* "
        "~plugin-limit-count:v1:/routes/session-create:* "
        "-@all +auth +ping +eval +scan +get +pexpiretime",
    )


def turn_counts(snapshot):
    # Match the entire native name. A rule number on either side of the
    # resolved value would make the refund target a different key.
    digest = r"[a-f0-9]{64}"
    pattern = re.compile(
        r"plugin-limit-count:v1:/routes/(turn|session-create):\d+:"
        rf"(?:(individual):guest:{digest}|(network):{digest}|(global)):"
        rf"{digest}:\d+",
    )
    counts = {"individual": [], "network": [], "global": []}
    for key, value in snapshot.items():
        match = pattern.fullmatch(key)
        if match is None:
            raise AssertionError("Unexpected APISIX quota counter format")
        if match[1] == "turn":
            counts[match[2] or match[3] or match[4]].append(value)
    for values in counts.values():
        values.sort()
    return counts


def read_entry_counters(compose):
    script = """local values = {}
for _, pattern in ipairs({
 'plugin-limit-count:v1:/routes/turn:*',
 'plugin-limit-count:v1:/routes/session-create:*'
}) do
 local cursor = '0'
 repeat
  local page = redis.call('SCAN', cursor, 'MATCH', pattern, 'COUNT', 1000)
  cursor = page[1]
  for _, key in ipairs(page[2]) do
   table.insert(values, {
    key, redis.call('GET', key), redis.call('PEXPIRETIME', key)
   })
  end
 until cursor == '0'
end
return values"""
    result = compose(
        "exec",
        "--no-TTY",
        "quota-redis",
        "/bin/sh",
        "-c",
        'export REDISCLI_AUTH="$(cat /run/secrets/redis-password)"; '
        "exec redis-cli --no-auth-warning --user fixture-counter-reader "
        '--json "$@"',
        "fixture-read",
        "EVAL",
        script,
        "0",
    )
    return {
        key: (int(value), expiry)
        for key, value, expiry in json.loads(result.stdout)
    }


class PublicEntryRuntimeFixture(unittest.TestCase):
    quota_per_guest = 1
    quota_per_network = 2
    counter_observer = False
    burst_fixture = False
    session_diagnostics = False
    pace_shared_nat = False
    challenge_lifetime = "24h"
    web_environment: ClassVar[dict[str, str]] = {}
    mode_settings: ClassVar[dict[str, int | dict[str, int]]] = {}
    web_app = "depositarai.website_backend.app:create_app"

    @classmethod
    def configure_storage_fixture(cls, root):
        if cls.counter_observer:
            _install_counter_reader(root)

    @classmethod
    def command(cls, argv, *, timeout=30, check=True):
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if check and result.returncode:
            # Command arguments contain paths and test fixture values only.
            diagnostic = result.stderr[-2000:]
            for secret in (c * 64 for c in "abcdef"):
                diagnostic = diagnostic.replace(secret, "[redacted]")
            raise AssertionError(
                "isolated runtime command failed: "
                + " ".join(argv[:5])
                + "\n"
                + diagnostic
            )
        return result

    @classmethod
    def compose(cls, *arguments, timeout=30):
        return cls.command(
            [
                "docker",
                "compose",
                "--project-name",
                cls.project,
                "--file",
                str(cls.compose_file),
                *arguments,
            ],
            timeout=timeout,
        )

    @classmethod
    def image(cls, variable, default):
        selected = os.environ.get(variable, default)
        result = cls.command(
            ["docker", "image", "inspect", selected, "--format", "{{.Id}}"]
        )
        identifier = result.stdout.strip()
        if re.fullmatch(r"sha256:[0-9a-f]{64}", identifier) is None:
            raise AssertionError("test requires a local immutable image")
        return identifier

    @classmethod
    def networks(
        cls, *, extra=(), default_pool="198.18.0.0/15", allocation_prefix=28
    ):
        return network_fixture.compose_networks(
            cls.command,
            ("website", "quota", "outbound", "antibot-gateway", *extra),
            default_pool=default_pool,
            allocation_prefix=allocation_prefix,
        )

    @classmethod
    @network_fixture.retry_networks
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(
            prefix="depositar-public-runtime-"
        )
        cls.addClassCleanup(cls.temporary.cleanup)
        root = Path(cls.temporary.name)
        root.chmod(0o700)
        # Persistence scenarios must stay inside one epoch-aligned window.
        # Boundary resets are covered separately by the deterministic Lua test.
        now = int(time.time())
        cls.quota_window_seconds = next(
            seconds
            for seconds in range(3600, 86401)
            if seconds - now % seconds >= 900
        )
        cls.project = "depositar-public-test-" + uuid.uuid4().hex[:12]
        cls.compose_file = root / "runtime-compose.json"
        cls.fixture_root = root
        uid, gid = os.geteuid(), os.getegid()
        if uid == 0:
            raise unittest.SkipTest(
                "runtime fixture must run as a non-root operator"
            )
        images = {
            "apisix": cls.image("DEPOSITAR_TEST_APISIX_IMAGE", APISIX_IMAGE),
            "redis": cls.image("DEPOSITAR_TEST_REDIS_IMAGE", REDIS_BASE),
            "web": cls.image(
                "DEPOSITAR_TEST_PUBLIC_WEB_IMAGE", "depositar-search-web:ci"
            ),
            "python": cls.image(
                "DEPOSITAR_TEST_PUBLIC_FIXTURE_IMAGE",
                "depositar-search-api-tests:ci",
            ),
            "nginx": cls.image("DEPOSITAR_TEST_PUBLIC_TLS_IMAGE", NGINX_BASE),
            "frontend": cls.image(
                "DEPOSITAR_TEST_PUBLIC_FRONTEND_IMAGE",
                "depositar-search-web-nginx:ci",
            ),
        }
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
                "-keyout",
                str(root / "tls.key"),
                "-out",
                str(root / "tls.crt"),
                "-subj",
                "/CN=public-entry-fixture",
                "-addext",
                "subjectAltName=DNS:public.test",
                "-addext",
                "basicConstraints=critical,CA:TRUE",
            ]
        )
        secrets = {
            "edge-key": "d" * 64,
            "redis-password": "f" * 64,
            "api-key": "c" * 64,
            "guest-secret": "b" * 64,
            "antibot-key": "a" * 64,
        }
        for name, value in secrets.items():
            (root / name).write_text(value + "\n")
        for path in root.iterdir():
            path.chmod(0o600)
        networks = cls.networks(default_pool="10.253.0.0/16")
        subnets = {
            name: value["ipam"]["config"][0]["subnet"]
            for name, value in networks.items()
        }
        cls.tls_front_address = str(
            ipaddress.ip_network(subnets["antibot-gateway"])[-3]
        )
        tls.create_ca(root / "ca")
        tls.issue_generation(root / "ca", root / "tls", tls.NATIVE_PEERS)
        cls.entry_settings = {
            "native_gateway_tls": root / "tls",
            "state_root": root,
            "public_origin": ORIGIN,
            "edge_secret_file": root / "edge-key",
            "redis_password_file": root / "redis-password",
            "quota_per_guest": cls.quota_per_guest,
            "quota_per_network": cls.quota_per_network,
            "quota_global": 4 * cls.quota_per_network,
            "quota_window_seconds": cls.quota_window_seconds,
            "session_window_seconds": cls.quota_window_seconds,
            "guest_session_secret_file": root / "guest-secret",
            "antibot_signing_key_file": root / "antibot-key",
            "network_subnets": subnets,
            "trusted_proxy_cidrs": (cls.tls_front_address + "/32",),
            **cls.mode_settings,
        }
        if cls.burst_fixture:
            # These cases isolate the existing visitor and network quotas.
            # The default test source generates deliberately abusive load.
            cls.entry_settings["abuse_allowlist"] = (
                f"{DEFAULT_FIXTURE_SOURCE}/32",
            )
        composition = stage_entry(PublicEntryConfig(**cls.entry_settings))
        if cls.session_diagnostics:
            configure_session_fixture(
                root / "public-entry", paced=cls.pace_shared_nat
            )
        composition["name"] = cls.project
        composition["networks"]["outbound"]["internal"] = True
        if cls.burst_fixture:
            settings = root / "public-entry/antibot-nginx.conf"
            settings.write_text(
                settings.read_text().replace(
                    "zone=expensive_ip burst=6", "zone=expensive_ip burst=24"
                )
            )
        services = isolate_entry(composition)
        services["public-entry"]["image"] = images["apisix"]
        services["antibot"]["environment"]["COOKIE_EXPIRATION_TIME"] = (
            cls.challenge_lifetime
        )
        services["quota-redis"]["image"] = images["redis"]
        # Check disposable startup promptly while preserving steady-state
        # commands, intervals, retries and the actual HTTPS readiness probe.
        for role in ("quota-redis", "public-entry"):
            services[role]["healthcheck"].update(
                start_period="20s", start_interval="1s"
            )
        common = {
            "user": f"{uid}:{gid}",
            "runtime": "runc",
            "read_only": True,
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
            "mem_limit": "256m",
            "pids_limit": 48,
            "cpus": 1,
            "tmpfs": ["/tmp:rw,nosuid,nodev,size=32m,mode=1777"],
            "environment": {
                "PYTHONDONTWRITEBYTECODE": "1",
                "NVIDIA_VISIBLE_DEVICES": "void",
            },
        }
        fixture_mount = {
            "type": "bind",
            "source": str(root),
            "target": "/fixture",
            "read_only": True,
        }
        # The fixture server and probe run from the checkout's test tree.
        mounts = [
            *(
                {
                    "type": "bind",
                    "source": str(ROOT / folder),
                    "target": f"/app/{Path(folder).name}",
                    "read_only": True,
                }
                for folder in ("src/depositarai", "tests")
            ),
            fixture_mount,
        ]
        services["fixture"] = {
            **common,
            "image": images["python"],
            "volumes": mounts,
            "entrypoint": [
                "python",
                "-m",
                "tests.support.public_entry.fixture",
                "serve",
            ],
            "networks": {
                "website": {"aliases": ["conversation-api"]},
                "outbound": {"aliases": ["conversation-api"]},
            },
        }
        services["public-web"] = {
            **common,
            "image": images["web"],
            "environment": {
                **common["environment"],
                "WEB_ORIGIN": "http://127.0.0.1:8080",
                "WEB_PUBLIC_ORIGIN": ORIGIN,
                "WEB_UPSTREAM": "http://conversation-api:8000",
                "WEB_EDGE_SECRET_FILE": "/run/secrets/edge-key",
                **cls.web_environment,
            },
            "volumes": [
                *mounts,
                {
                    "type": "bind",
                    "source": str(root / "api-key"),
                    "target": "/run/secrets/api_key",
                    "read_only": True,
                },
                {
                    "type": "bind",
                    "source": str(root / "edge-key"),
                    "target": "/run/secrets/edge-key",
                    "read_only": True,
                },
            ],
            "entrypoint": [
                "python",
                "-m",
                "uvicorn",
                cls.web_app,
                "--factory",
                "--host",
                "0.0.0.0",
                "--port",
                "8000",
                "--no-access-log",
            ],
            "networks": {"website": {"aliases": ["web"]}},
        }
        services["fixture"]["healthcheck"] = {
            "test": [
                "CMD",
                "python",
                "-c",
                "import urllib.request; urllib.request."
                "urlopen('http://127.0.0.1:8000/__calls', "
                "timeout=2).read()",
            ],
            "interval": "1s",
            "timeout": "3s",
            "retries": 15,
        }
        services["public-web"]["depends_on"] = {
            "fixture": {"condition": "service_healthy"}
        }
        services["public-web"]["healthcheck"] = {
            "test": [
                "CMD",
                "python",
                "-c",
                "import urllib.request; urllib.request."
                "urlopen('http://127.0.0.1:8000/healthz', "
                "timeout=2).read()",
            ],
            "interval": "1s",
            "timeout": "3s",
            "retries": 15,
        }
        serial = tls.certificate_serial(root / "tls/public-entry.pem")
        gateway = gateway_config.render_cluster_gateway(serial).replace(
            "server web:8000;", "server public-web:8000 resolve;"
        )
        (root / "active.conf").write_text(gateway)
        services["public-frontend"] = {
            "volumes": [
                *gateway_mounts(root / "tls", "native-gateway"),
                bind_mount(root / "active.conf", "/etc/nginx/nginx.conf"),
            ],
            **common,
            "image": images["frontend"],
            "networks": ["website"],
            "depends_on": {"public-web": {"condition": "service_healthy"}},
            "healthcheck": {
                "test": [
                    "CMD-SHELL",
                    "wget -q -O /dev/null http://127.0.0.1:8080/healthz",
                ],
                "interval": "1s",
                "timeout": "3s",
                "retries": 15,
            },
        }
        services["public-entry"]["depends_on"]["public-frontend"] = {
            "condition": "service_healthy"
        }
        nginx = """worker_processes 1;
pid /tmp/nginx.pid;
error_log /dev/stderr crit;
events { worker_connections 128; }
http {
 access_log off;
 resolver 127.0.0.11 valid=1s;
 map $http_x_fixture_source $fixture_address {
  default @DEFAULT_FIXTURE_SOURCE@;
  1 198.51.100.9;
  2 192.0.2.9;
  3 198.18.0.9;
  4 198.18.1.9;
  5 198.18.2.9;
  6 198.18.3.9;
  7 198.18.4.9;
 }
 client_body_temp_path /tmp/client_body;
 proxy_temp_path /tmp/proxy;
 fastcgi_temp_path /tmp/fastcgi;
 uwsgi_temp_path /tmp/uwsgi;
 scgi_temp_path /tmp/scgi;
 server {
  listen 9443 ssl;
  server_name public.test;
  ssl_certificate /fixture/tls.crt;
  ssl_certificate_key /fixture/tls.key;
  location / {
   set $gateway public-edge:8080;
   proxy_pass http://$gateway;
   proxy_set_header Host $http_host;
   # The fixture's TLS peer supplies only the synthetic test addresses.
   proxy_set_header X-Real-IP $fixture_address;
   proxy_set_header X-Forwarded-Proto https;
  }
 }
}
""".replace("@DEFAULT_FIXTURE_SOURCE@", DEFAULT_FIXTURE_SOURCE)
        (root / "nginx.conf").write_text(nginx)
        (root / "nginx.conf").chmod(0o600)
        services["tls-front"] = {
            **common,
            "image": images["nginx"],
            "volumes": [fixture_mount],
            "entrypoint": [
                "nginx",
                "-c",
                "/fixture/nginx.conf",
                "-g",
                "daemon off;",
            ],
            "networks": {"outbound": {"aliases": ["public.test"]}},
            "depends_on": {"public-entry": {"condition": "service_healthy"}},
        }
        services["tls-front"]["networks"]["antibot-gateway"] = {
            "ipv4_address": cls.tls_front_address
        }
        services["probe"] = {
            **common,
            "image": images["python"],
            "volumes": mounts,
            "entrypoint": ["python", "-c", "import time; time.sleep(600)"],
            "networks": ["outbound"],
        }
        cls.configure_storage_fixture(root)
        cls.compose_file.write_text(json.dumps(composition))
        cls.compose_file.chmod(0o600)
        cls.addClassCleanup(
            lambda: cls.compose("down", "--timeout", "2", timeout=30)
        )
        cls.compose(
            "up", "--detach", "--pull", "never", "--no-build", timeout=60
        )
        cls.wait_ready()

    @classmethod
    def probe(cls, action, account="anonymous", payload=None):
        command = [
            "exec",
            "--no-TTY",
            "probe",
            "python",
            "-m",
            "tests.support.public_entry.fixture",
            "probe",
            "--action",
            action,
            "--account",
            account,
        ]
        if payload is not None:
            command.extend(["--payload", json.dumps(payload)])
        result = json.loads(
            cls.compose(
                *command, timeout=25 if action == "burst" else 15
            ).stdout
        )
        if result.get("status") in (429, 503):
            (delay,) = result["retry_after"]
            assert re.fullmatch(r"[1-9][0-9]*", delay), result
        if (
            cls.session_diagnostics
            and action == "session"
            and result["status"] == 503
        ):
            result["diagnostic"] = session_failure(cls.compose)
            print(json.dumps(result["diagnostic"]))
        return result

    def open_guest_session(self, guest):
        self.assertEqual(self.probe("verify", guest)["status"], 200)
        result = self.probe("session", guest)
        self.assertEqual(result["status"], 200, result.get("diagnostic"))

    def assert_admission_unavailable(self, result):
        self.assertEqual(result["status"], 503, result)
        self.assertEqual(
            result["value"], {"error": {"code": "service_unavailable"}}
        )
        self.assertEqual(result["retry_after"], ["2"])

    def spend_turns_on_source_networks(self, turns_per_network):
        for network, count in enumerate(turns_per_network, start=1):
            for offset in range(0, count, self.quota_per_guest):
                guest = f"source-{network}-seed-{offset}"
                self.open_guest_session(guest)
                for version in range(
                    min(self.quota_per_guest, count - offset)
                ):
                    result = self.probe(
                        "turn", guest, {"query": "氣候", "version": version}
                    )
                    self.assertEqual(result["status"], 200, result)

    def assert_site_quota_denies_fresh_guest(self, guest):
        calls = self.calls()
        self.open_guest_session(guest)
        result = self.probe("turn", guest, {"query": "氣候", "version": 0})
        self.assertEqual(result["status"], 429, result)
        error = result["value"]["error"]
        self.assertEqual(error["code"], "global_quota_exceeded")
        self.assertEqual(
            result["retry_after"], [str(error["retry_after_seconds"])]
        )
        self.assertEqual(self.calls(), calls)

    @classmethod
    def wait_ready(cls):
        deadline = time.monotonic() + 25
        last = None
        while time.monotonic() < deadline:
            try:
                last = (
                    cls.probe("access")["status"],
                    cls.probe("health")["status"],
                )
                if last == (403, 200):
                    return
            except (AssertionError, ValueError):
                pass
            time.sleep(0.5)
        raise AssertionError(
            "isolated HTTPS entrance did not become ready: " + str(last)
        )

    def wait_for_redis(self):
        # Use the fixture's authenticated health check without spending quota.
        services = json.loads(self.compose_file.read_text())["services"]
        health = services["quota-redis"]["healthcheck"]
        _, command = health["test"]
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                self.compose(
                    "exec",
                    "-T",
                    "quota-redis",
                    "/bin/sh",
                    "-c",
                    command,
                    timeout=deadline - time.monotonic(),
                )
            except AssertionError:
                time.sleep(0.1)
            else:
                return
        self.fail("quota Redis did not become ready")

    def calls(self):
        return self.probe("counter")["value"]["calls"]

    def counter_snapshot(self):
        return {
            key: value
            for key, (value, _) in read_entry_counters(self.compose).items()
        }

    def wait_for_turn_counts(self, *, individual, network, global_counts):
        expected = {
            "individual": individual,
            "network": network,
            "global": global_counts,
        }
        deadline = time.monotonic() + 5
        while True:
            counts = turn_counts(self.counter_snapshot())
            if counts == expected or time.monotonic() >= deadline:
                break
            time.sleep(0.2)
        self.assertEqual(counts, expected)
