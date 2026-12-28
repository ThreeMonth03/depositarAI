"""Opt-in guest challenge, HTTPS cookie and durable admission tests.

Uses only disposable Compose resources and existing explicitly selected images.
No host port is published and every network is internal.
"""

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
from collections import Counter
from pathlib import Path
from typing import ClassVar

import pytest

from depositarai.operations.deployment.public_entry.policy import (
    QUOTA_DEFAULTS,
)
from depositarai.operations.image_recipes import (
    APISIX_IMAGE,
    NGINX_BASE,
    REDIS_BASE,
)
from depositarai.operations.shared.paths import repository_root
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
from tests.support.public_entry_compose import PublicEntryConfig

pytestmark = pytest.mark.docker(job="entry-policy-runtime")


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
        cls.entry_settings = {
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
                "WEB_ORIGIN": ORIGIN,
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
        services["public-frontend"] = {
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


class PublicEntrySessionManagementTests(PublicEntryRuntimeFixture):
    counter_observer = True
    quota_per_network = 8

    def management(self, action, account, options=None):
        # Keep these checks inside the unchanged gateway's ordinary IP rate.
        time.sleep(0.35)
        return self.probe(action, account, options)

    def assert_disabled_management(self, account):
        status = self.management("session-status", account)
        withdrawn = self.management("session-withdraw", account)
        for response in (status, withdrawn):
            self.assertEqual(response["status"], 200, response)
            self.assertEqual(set(response["value"]), {"trace"})
            trace = response["value"]["trace"]
            self.assertFalse(trace["enabled"])
            self.assertIsNone(trace["shared_search_id"])
            self.assertEqual(trace["capture_status"], "disabled")
            self.assertEqual(trace["deletion_status"], "none")
        self.assertEqual(status["value"], withdrawn["value"])

    def management_accounts(self):
        owners = ["management-guest", "management-other"]
        for visitor in owners:
            self.assertEqual(self.probe("verify", visitor)["status"], 200)
            self.assertEqual(self.probe("session", visitor)["status"], 200)
        return [(visitor, self.quota_per_guest) for visitor in owners]

    def assert_busy_turns_keep_allowance(self, account, allowance):
        """A turn the API never ran gives its counted quota back."""
        before = self.counter_snapshot()
        calls = self.calls()
        busy = self.fixture_root / "turn-busy"
        busy.touch()
        try:
            # More busy replies than the allowance: none may use it up, and
            # none advances the session.
            for _ in range(allowance + 1):
                response = self.probe(
                    "turn", account, {"query": "氣候", "version": 0}
                )
                self.assertEqual(response["status"], 429, response)
                self.assertEqual(response["value"]["error"]["code"], "busy")
                self.assertEqual(response["retry_after"], ["1"])
        finally:
            busy.unlink()
        self.assertEqual(self.calls(), calls)
        # Refunds run just after each reply; a key first made by these
        # turns must fall back to zero.
        expected = {
            key: before.get(key, 0)
            for key in self.counter_snapshot()
            if "/routes/turn:" in key
        }
        deadline = time.monotonic() + 5
        while True:
            now = {
                key: value
                for key, value in self.counter_snapshot().items()
                if "/routes/turn:" in key
            }
            if now == expected or time.monotonic() > deadline:
                break
            time.sleep(0.2)
        self.assertEqual(now, expected)

    def exhaust_turn_allowances(self, owners):
        for account, allowance in owners:
            self.assertEqual(
                self.probe("verify", account, {"renew": True})["status"], 200
            )
            self.assert_busy_turns_keep_allowance(account, allowance)
            for version in range(allowance):
                response = self.probe(
                    "turn", account, {"query": "氣候", "version": version}
                )
                self.assertEqual(response["status"], 200, response)
            response = self.probe(
                "turn", account, {"query": "氣候", "version": allowance}
            )
            self.assertEqual(response["status"], 429, response)
            self.assertEqual(
                response["value"]["error"]["code"], "guest_quota_exceeded"
            )

    def assert_management_denials(self, owner, other):
        for action in ("session-status", "session-withdraw"):
            for options, expected in (
                ({"token_account": None}, (401,)),
                ({"token": "invalid-browser-token"}, (401, 410)),
                ({"token": "test-session-00000000"}, (401, 410)),
                ({"origin": "https://other.example"}, (403,)),
                ({"query": "?unexpected=1"}, (400,)),
            ):
                response = self.management(action, owner, options)
                self.assertIn(response["status"], expected, response)
            for account in (other, "management-anonymous"):
                response = self.management(
                    action, account, {"token_account": owner, "spoof": True}
                )
                expected = 410 if account == other else 403
                self.assertEqual(response["status"], expected, response)
        for options, expected in (
            ({"origin": None}, 403),
            ({"body": {"capture": True}}, 422),
            ({"body": {"capture": False, "extra": True}}, 422),
        ):
            response = self.management("session-withdraw", owner, options)
            self.assertEqual(response["status"], expected, response)
        for method in ("HEAD", "PUT", "OPTIONS"):
            response = self.management(
                "session-status", owner, {"method": method}
            )
            self.assertIn(response["status"], (404, 405), response)

    def expired_challenge_management(self, owners):
        time.sleep(11)
        for account, _ in owners:
            self.assert_disabled_management(account)
        owner, allowance = owners[0]
        for action, payload in (
            ("session", None),
            ("turn", {"query": "氣候", "version": allowance}),
        ):
            response = self.probe(action, owner, payload)
            self.assertEqual(response["status"], 403, response)
            self.assertEqual(
                response["value"]["error"]["code"], "challenge_required"
            )
        deleted = self.management("session-delete", owner)
        self.assertEqual(deleted["status"], 200, deleted)
        self.assertEqual(self.probe("verify", owner)["status"], 200)
        self.assertEqual(self.probe("session", owner)["status"], 200)

    def redis_down_management(self, owners):
        self.compose("stop", "--timeout", "2", "quota-redis", timeout=15)
        for account, _ in owners:
            self.assert_disabled_management(account)
        owner, allowance = owners[0]
        for action, payload in (
            ("session", None),
            ("turn", {"query": "氣候", "version": allowance}),
        ):
            self.assertEqual(
                self.probe("verify", owner, {"renew": True})["status"], 200
            )
            response = self.probe(action, owner, payload)
            self.assert_admission_unavailable(response)
        self.assertEqual(
            self.management("session-delete", owner)["status"], 200
        )

    def test_session_management_keeps_identity_and_quota_boundaries(self):
        owners = self.management_accounts()
        owner = owners[0][0]
        self.assert_disabled_management(owner)
        self.assertEqual(
            self.management("session-delete", owner)["status"], 200
        )
        self.assertEqual(self.probe("session", owner)["status"], 200)
        for account, _ in owners[1:]:
            self.assert_disabled_management(account)
        self.exhaust_turn_allowances(owners)
        before = self.counter_snapshot()
        for route in ("turn", "session-create"):
            prefix = f"plugin-limit-count:v1:/routes/{route}:"
            self.assertTrue(any(key.startswith(prefix) for key in before))
        calls = self.calls()
        for account, _ in owners:
            self.assert_disabled_management(account)
        self.assert_management_denials(owner, owners[-1][0])
        self.assertEqual(self.counter_snapshot(), before)
        self.assertEqual(self.calls(), calls)
        self.redis_down_management(owners)
        self.assertEqual(self.calls(), calls)


class PublicEntryRuntimeTests(PublicEntryRuntimeFixture):
    counter_observer = True
    quota_per_guest = 2
    quota_per_network = 4

    def test_guest_quotas_restart_and_fail_closed(self):
        self.assertEqual(self.probe("access")["status"], 403)
        self.assertEqual(self.probe("spoof")["status"], 403)
        self.assertEqual(self.calls(), 0)

        for account in ("alice", "bob"):
            self.assertEqual(self.probe("verify", account)["status"], 200)
            guest = self.probe("access", account)
            self.assertEqual(guest["status"], 200)
            identity_cookies = [
                cookie
                for cookie in guest["cookies"]
                if cookie["name"].startswith("__Host-depositar-guest")
            ]
            self.assertTrue(identity_cookies)
            for cookie in identity_cookies:
                self.assertTrue(cookie["secure"])
                self.assertTrue(cookie["http_only"])
                self.assertFalse(cookie["domain_specified"])
                self.assertEqual(cookie["path"], "/")
                self.assertEqual(cookie["same_site"], "Lax")
            access = self.probe("access", account)["value"]
            self.assertEqual(access["mode"], "anonymous")
            self.assertEqual(access["principal"]["kind"], "guest")
            self.assertEqual(
                access["limits"],
                {"turns": 2, "window_seconds": self.quota_window_seconds},
            )
            self.assertEqual(self.probe("session", account)["status"], 200)
        # Even a stolen search token and correct internal headers cannot turn
        # an anonymous alternate/encoded route into an authenticated request.
        for path in (
            "/assets/../api/turn",
            "/assets/%2e%2e/api/turn",
            "/api/%74urn",
            "/api//turn",
        ):
            self.assertIn(
                self.probe("path", payload={"path": path})["status"],
                (400, 401, 403, 404, 405),
            )
        self.assertIn(
            self.probe(
                "path",
                payload={
                    "path": "/api/turn",
                    "method": "PUT",
                },
            )["status"],
            (400, 401, 403, 404, 405),
        )
        self.assertEqual(self.calls(), 0)
        for version in (0, 1):
            self.assertEqual(
                self.probe(
                    "turn",
                    "alice",
                    {
                        "query": "氣候",
                        "version": version,
                    },
                )["status"],
                200,
            )
        self.assertEqual(self.calls(), 2)
        self.assertEqual(
            self.probe(
                "turn",
                "alice",
                {
                    "query": "氣候",
                    "version": 2,
                },
            )["status"],
            429,
        )
        self.assertEqual(self.calls(), 2)
        self.assertEqual(
            self.probe(
                "turn",
                "bob",
                {
                    "query": "氣候",
                    "version": 0,
                },
            )["status"],
            200,
        )
        self.assertEqual(self.calls(), 3)
        self.spend_turns_on_source_networks([4, 4, 4])
        self.assertEqual(self.calls(), 15)

        self.compose("stop", "--timeout", "2", "quota-redis", timeout=15)
        self.assert_admission_unavailable(
            self.probe(
                "turn",
                "bob",
                {
                    "query": "氣候",
                    "version": 1,
                },
            )
        )
        self.assertEqual(self.calls(), 15)
        self.compose("start", "quota-redis", timeout=15)
        self.wait_for_redis()
        self.assertEqual(
            self.probe(
                "turn",
                "alice",
                {
                    "query": "氣候",
                    "version": 2,
                },
            )["status"],
            429,
        )
        self.assertEqual(
            self.probe(
                "turn",
                "bob",
                {
                    "query": "氣候",
                    "version": 1,
                },
            )["status"],
            200,
        )
        self.assertEqual(self.calls(), 16)
        # Bob used the last site-wide turn after Redis came back. Use a
        # different network so the network limit cannot mask a lost counter.
        self.assert_site_quota_denies_fresh_guest("source-4-after-redis")
        for _ in range(self.quota_per_guest):
            rejected = self.probe(
                "turn", "source-4-after-redis", {"query": "氣候", "version": 0}
            )
            self.assertEqual(rejected["status"], 429)
            self.assertEqual(
                rejected["value"]["error"]["code"], "global_quota_exceeded"
            )
        self.wait_for_turn_counts(
            individual=[0] + [2] * 7 + [4],
            network=[0] + [4] * 4,
            global_counts=[19],
        )

        self.compose("restart", "--timeout", "2", "quota-redis", timeout=15)
        self.wait_for_redis()
        self.assert_site_quota_denies_fresh_guest("source-5-after-full-redis")

        self.compose("restart", "public-entry", timeout=30)
        self.wait_ready()
        self.assertEqual(
            self.probe(
                "turn",
                "alice",
                {
                    "query": "氣候",
                    "version": 2,
                },
            )["status"],
            429,
        )
        self.assertEqual(self.calls(), 16)
        self.assert_site_quota_denies_fresh_guest("source-6-after-apisix")


class PublicEntryConcurrencyTests(PublicEntryRuntimeFixture):
    counter_observer = True
    quota_per_guest = 2
    quota_per_network = 4
    burst_fixture = True

    def burst(self, action, accounts):
        payload = {"query": "氣候", "version": 0} if action == "turn" else {}
        results = self.probe(
            "burst",
            payload={
                "action": action,
                "requests": [
                    {"account": account, "payload": payload}
                    for account in accounts
                ],
            },
        )["results"]
        self.assertEqual(len(results), len(accounts))
        return results

    def turn_admissions(self, results):
        admitted = Counter()
        for result in results:
            status, code = result["status"], result["code"]
            # The fixture API is never busy here, and a proven busy reply
            # would be refunded rather than admitted.
            if status == 200 or (status, code) in {
                (429, "session_busy"),
                (409, "session_changed"),
            }:
                admitted[result["account"]] += 1
            else:
                self.assertEqual(status, 429, result)
                self.assertIn(
                    code,
                    {
                        "quota_exceeded",
                        "guest_quota_exceeded",
                        "pool_quota_exceeded",
                        "global_quota_exceeded",
                    },
                    result,
                )
        return admitted

    def assert_site_cap_across_source_networks(self):
        # Top up the four counted turns to fourteen using other networks.
        calls = self.calls()
        self.spend_turns_on_source_networks([4, 4, 2])
        self.assertEqual(self.calls(), calls + 10)

        # Each guest has unused allowance and each of these networks could
        # admit all four of its guests. Only the last two site slots bind.
        guests = [
            f"source-{network}-visitor-{number}"
            for network in range(5, 8)
            for number in range(4)
        ]
        for guest in guests:
            self.open_guest_session(guest)
        calls = self.calls()
        results = self.burst("turn", guests)
        admitted = self.turn_admissions(results)
        self.assertEqual(sum(admitted.values()), 2, results)
        self.assertTrue(all(count == 1 for count in admitted.values()))
        site_rejections = [
            result
            for result in results
            if result["code"] == "global_quota_exceeded"
        ]
        self.assertEqual(
            [result["status"] for result in site_rejections],
            [429] * 10,
            results,
        )
        self.assertEqual(self.calls(), calls + 2)
        self.assert_site_quota_denies_fresh_guest("source-4-after-burst")

    def test_guest_bursts_keep_individual_network_and_session_caps(self):
        guests = ("alice", "bob", "carol", "dave")
        for account in guests:
            self.assertEqual(self.probe("verify", account)["status"], 200)
            self.assertEqual(self.probe("session", account)["status"], 200)
        self.assertEqual(self.calls(), 0)

        # Input validation happens after gateway admission. This malformed
        # query consumes one of Alice's two entries without starting inference.
        malformed = self.probe(
            "turn", "alice", {"query": {"bad": "input"}, "version": 0}
        )
        self.assertEqual(malformed["status"], 422)
        self.assertEqual(
            malformed["value"], {"error": {"code": "invalid_request"}}
        )
        self.assertEqual(self.calls(), 0)
        admissions = Counter({"alice": 1})

        first = self.burst("turn", ["alice"] * 4)
        alice = self.turn_admissions(first)
        self.assertEqual(alice, Counter({"alice": 1}))
        admissions.update(alice)
        self.assertEqual(self.calls(), 1)

        # Refill the shared edge bucket, then race twelve requests for the
        # two remaining source-network admissions.
        time.sleep(2)
        results = self.burst("turn", ["bob", "carol", "dave"] * 4)
        others = self.turn_admissions(results)
        self.assertEqual(sum(others.values()), 2)
        admissions.update(others)
        self.assertEqual(sum(admissions.values()), 4)
        self.assertTrue(all(count <= 2 for count in admissions.values()))
        calls = self.calls()
        self.assertGreaterEqual(calls, 2)
        self.assertLessEqual(calls, 3)
        # Version failures count as admitted HTTP requests. Comparing only
        # successful model calls would let a failed reply hide overshoot.
        personal = Counter(
            r["account"]
            for r in first + results
            if r["code"] == "guest_quota_exceeded"
        )
        spent = admissions + personal
        self.wait_for_turn_counts(
            individual=sorted(spent[guest] for guest in guests),
            network=[1 + len(first) + len(results) - personal.total()],
            global_counts=[admissions.total()],
        )
        for account in guests:
            rejected = self.probe(
                "turn", account, {"query": "氣候", "version": 0}
            )
            self.assertEqual(rejected["status"], 429)
            expected = (
                "guest_quota_exceeded"
                if spent[account] >= self.quota_per_guest
                else "pool_quota_exceeded"
            )
            self.assertEqual(rejected["value"]["error"]["code"], expected)
        self.assertEqual(self.calls(), calls)

        # A new session ends Alice's oldest idle one, so only the counter of
        # new sessions stops her. It includes the session from above.
        sessions = Counter(
            (result["status"], result["code"])
            for result in self.burst("session", ["alice"] * 12)
        )
        refused = sessions.pop((429, "quota_exceeded"))
        self.assertEqual(refused, 13 - QUOTA_DEFAULTS["session_per_guest"])
        self.assertEqual([200], [status for status, _ in sessions], sessions)
        # One visitor cannot monopolize another guest's session allowance.
        time.sleep(1)
        self.assertEqual(self.probe("session", "bob")["status"], 200)
        self.assertEqual(self.calls(), calls)
        self.assert_site_cap_across_source_networks()


class PublicEntryTracePolicyTests(PublicEntryRuntimeFixture):
    web_environment: ClassVar[dict[str, str]] = {
        "WEB_SHARED_SEARCHES_ROOT": "/tmp/public-trace-fixture"
    }

    def test_public_gateway_without_persistent_capture_keeps_search(self):
        account = "trace-guest"
        self.assertEqual(self.probe("verify", account)["status"], 200)
        access = self.probe("access", account)
        self.assertEqual(access["status"], 200, access)
        policy = access["value"]["trace_policy"]
        self.assertFalse(policy["available"])
        self.assertEqual(
            "deletion_contact_missing", policy["unavailable_reason"]
        )
        opened = self.probe(
            "session",
            account,
            {"capture": True, "consent_version": policy["consent_version"]},
        )
        self.assertEqual(opened["status"], 200, opened)
        trace = opened["value"]["trace"]
        self.assertFalse(trace["enabled"])
        self.assertIsNone(trace["shared_search_id"])
        self.assertEqual("unavailable", trace["capture_status"])
        response = self.probe(
            "turn", account, {"query": "尋找海岸潮位觀測", "version": 0}
        )
        self.assertEqual(response["status"], 200, response)
        self.assertEqual(response["value"]["version"], 1)


class PublicEntryGuestAccessTests(PublicEntryRuntimeFixture):
    counter_observer = True

    def test_guest_identity_network_limits_and_durable_quotas(self):
        self.assertEqual(self.probe("verify", "visitor-one")["status"], 200)
        first = self.probe("access", "visitor-one")
        self.assertEqual(first["status"], 200)
        access = first["value"]
        self.assertEqual(access["mode"], "anonymous")
        self.assertEqual(access["principal"]["kind"], "guest")
        self.assertEqual(
            access["limits"],
            {"turns": 1, "window_seconds": self.quota_window_seconds},
        )
        self.assertEqual(self.probe("access", "visitor-one")["value"], access)
        flags = next(
            c
            for c in first["cookies"]
            if c["name"] == "__Host-depositar-guest"
        )
        self.assertTrue(flags["secure"] and flags["http_only"])
        self.assertFalse(flags["domain_specified"])
        self.assertEqual((flags["path"], flags["same_site"]), ("/", "Lax"))
        for account in ("visitor-two", "visitor-three"):
            self.assertEqual(self.probe("verify", account)["status"], 200)
        for account in ("visitor-one", "visitor-two", "visitor-three"):
            self.assertEqual(self.probe("session", account)["status"], 200)
        self.assertEqual(
            self.probe("turn", "visitor-one", {"query": "氣候", "version": 0})[
                "status"
            ],
            200,
        )
        # A new search session retains the visitor's budget.
        self.assertEqual(self.probe("session", "visitor-one")["status"], 200)
        rejected = self.probe(
            "turn", "visitor-one", {"query": "氣候", "version": 0}
        )
        self.assertEqual(rejected["status"], 429)
        self.assertEqual(
            rejected["value"]["error"]["code"], "guest_quota_exceeded"
        )
        self.assertEqual(
            self.probe("turn", "visitor-two", {"query": "氣候", "version": 0})[
                "status"
            ],
            200,
        )
        rejected = self.probe(
            "turn", "visitor-three", {"query": "氣候", "version": 0}
        )
        self.assertEqual(rejected["status"], 429)
        self.assertEqual(
            rejected["value"]["error"]["code"], "pool_quota_exceeded"
        )
        self.wait_for_turn_counts(
            individual=[0, 1, 2], network=[3], global_counts=[2]
        )
        self.assertEqual(self.calls(), 2)
        self.compose("restart", "public-entry", timeout=30)
        self.wait_ready()
        rejected = self.probe(
            "turn", "visitor-three", {"query": "氣候", "version": 0}
        )
        self.assertEqual(rejected["status"], 429)
        self.assertEqual(
            rejected["value"]["error"]["code"], "pool_quota_exceeded"
        )
        self.compose("stop", "--timeout", "2", "quota-redis", timeout=15)
        rejected = self.probe(
            "turn", "visitor-one", {"query": "氣候", "version": 0}
        )
        self.assert_admission_unavailable(rejected)
        self.assertEqual(self.calls(), 2)


class PublicEntryNetworkConcurrencyTests(PublicEntryRuntimeFixture):
    counter_observer = True
    burst = PublicEntryConcurrencyTests.burst
    turn_admissions = PublicEntryConcurrencyTests.turn_admissions
    burst_fixture = True
    quota_per_guest = 1
    quota_per_network = 2

    def test_parallel_guests_share_a_source_network_budget(self):
        guests = ["visitor-" + str(i) for i in range(4)]
        for visitor in guests:
            self.assertEqual(self.probe("verify", visitor)["status"], 200)
            self.assertEqual(self.probe("session", visitor)["status"], 200)
        time.sleep(2)
        results = self.burst("turn", guests)
        admitted = self.turn_admissions(results)
        self.assertEqual(sum(admitted.values()), 2)
        self.assertTrue(all(count <= 1 for count in admitted.values()))
        self.assertEqual(
            sum(result["code"] == "pool_quota_exceeded" for result in results),
            2,
        )
        self.assertEqual(self.calls(), 2)
        self.wait_for_turn_counts(
            individual=[0, 0, 1, 1], network=[4], global_counts=[2]
        )
        self.race_for_last_network_place()

    def race_for_last_network_place(self):
        guests = ["source-1-first", "source-1-second"]
        for account in guests:
            self.open_guest_session(account)
        self.spend_turns_on_source_networks([1])
        before = self.calls()
        results = self.burst("turn", guests)
        self.assertCountEqual(
            [(r["status"], r["code"]) for r in results],
            [(200, None), (429, "pool_quota_exceeded")],
        )
        self.assertEqual(self.calls(), before + 1)
        self.wait_for_turn_counts(
            individual=[0, 0, 0, 1, 1, 1, 1],
            network=[3, 4],
            global_counts=[4],
        )


class PublicEntrySpeedTests(PublicEntryRuntimeFixture):
    counter_observer = True
    burst = PublicEntryConcurrencyTests.burst
    burst_fixture = True
    quota_per_guest = 3
    quota_per_network = 4

    @classmethod
    def configure_storage_fixture(cls, root):
        super().configure_storage_fixture(root)
        path = root / "public-entry/apisix.yaml"
        routes = json.loads(path.read_text().removesuffix("#END\n"))
        (turn,) = [r for r in routes["routes"] if r["id"] == "turn"]
        turn["plugins"]["limit-req"].update(rate=1, burst=0)
        path.write_text(json.dumps(routes) + "\n#END\n")

    def test_speed_refusal_leaves_all_quotas_free(self):
        guests = ["slow", "fast"]
        for guest in guests:
            self.open_guest_session(guest)
        results = self.burst("turn", guests)
        self.assertCountEqual(
            [(r["status"], r["code"]) for r in results],
            [(200, None), (429, "rate_limited")],
        )
        self.assertEqual(self.calls(), 1)
        self.wait_for_turn_counts(
            individual=[1], network=[1], global_counts=[1]
        )


if __name__ == "__main__":
    unittest.main()
