"""Opt-in check of the real anonymous challenge and identity contract."""

import json
import os
from pathlib import Path
import tempfile
import uuid

from search.operations.deployment.public_entry.profile import (
    validate_public_entry_config,
    write_public_entry,
)
from search.operations.deployment.source_bundle import NGINX_BASE, PYTHON_BASE
from tests.integration.public_entry import test_runtime as runtime_fixture


PROBE_IMAGE = (
    "public.ecr.aws/docker/library/python@" + PYTHON_BASE.split("@", 1)[1]
)
CLIENT_NETWORKS = ("client-a", "client-b")
SHORT_LIFETIME_SECONDS = 8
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


def _anonymous_profile(root, networks):
    raw = {
        "schema_version": 1,
        "state_root": str(root),
        "public_origin": runtime_fixture.ORIGIN,
        "access_mode": "anonymous",
        "antibot_enabled": True,
        "trusted_proxy_cidrs": ["127.0.0.2/32"],
        "network_subnets": {
            name: network["ipam"]["config"][0]["subnet"]
            for name, network in networks.items()
            if name not in CLIENT_NETWORKS
        },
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
        raw[field] = str(path)
    return validate_public_entry_config(raw)


def _fixture_services(root):
    fixtures = Path(__file__).resolve().parent
    solver = runtime_fixture.ROOT / "search/tests/public_entry/fixture.py"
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
                f"{solver}:/public_entry_fixture.py:ro",
            ],
        },
    }


class RealAnubisIdentityTests(runtime_fixture.PublicEntryRuntimeFixture):
    antibot = True

    @classmethod
    def setUpClass(cls):
        if os.geteuid() == 0:
            raise AssertionError("isolated Anubis test requires non-root")
        temporary = tempfile.TemporaryDirectory(prefix="anubis-identity-")
        cls.addClassCleanup(temporary.cleanup)
        root = Path(temporary.name)
        cls.project = "depositar-anubis-test-" + uuid.uuid4().hex[:12]
        cls.compose_file = root / "compose.json"
        networks = cls.networks(
            extra=CLIENT_NETWORKS, default_pool="10.253.0.0/16"
        )
        profile = _anonymous_profile(root, networks)
        cls.composition = write_public_entry(profile)["compose"]
        cls.composition["name"] = cls.project
        cls.composition["networks"]["outbound"]["internal"] = True
        services = cls.composition["services"]
        services.update(_fixture_services(root))
        services["public-entry"]["depends_on"]["public-frontend"] = {
            "condition": "service_started"
        }
        edge = services["public-edge"]
        edge.pop("ports")
        # Separate client networks let the probe use two real source addresses.
        for name in CLIENT_NETWORKS:
            cls.composition["networks"][name] = networks[name]
            edge["networks"][name] = {"aliases": [name + "-edge"]}
        cls.write_compose()
        cls.addClassCleanup(cls.remove_project)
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
