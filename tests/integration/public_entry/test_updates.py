"""Real Compose pair updates preserve visitor admission and durable quotas.

The support fixture owns HTTPS and probe services. A managed Compose
project owns the production admission, Redis, Nginx frontend and
Django BFF roles. Failed candidates leave admission stopped until an
explicit operator rollback. Only disposable networks, images and
directories are used; no host ports or GPUs.
"""

from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import subprocess
import time
import unittest
from unittest.mock import patch
import uuid

from search.operations.deployment.public_entry import profile as edge
from search.operations.deployment.public_entry import host
from search.operations.deployment.public_entry import modes
from search.operations.deployment.public_entry import updates
from search.operations.deployment.public_entry.antibot import INGRESS
from search.transport.version import CONVERSATION_CONTRACT_VERSION
from tests.integration.public_entry.test_runtime import (
    PublicEntryRuntimeFixture,
    read_entry_counters,
    with_counter_reader,
)


class PublicEntryUpdatesRuntimeFixture(PublicEntryRuntimeFixture):
    quota_per_guest = 2
    quota_per_network = 4
    mode_settings = {}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        root = Path(cls.temporary.name)
        cls.managed_root = root / "managed-state"
        cls.managed_root.mkdir(mode=0o700)
        cls.managed_project = (
            "depositar-entry-updates-test-" + uuid.uuid4().hex[:12]
        )
        cls.managed_compose = cls.managed_root / "public-entry/compose.json"
        cls.support_id = cls.compose("ps", "--quiet", "fixture").stdout.strip()
        cls.support_before = cls.inspect(cls.support_id)
        initial = json.loads(cls.compose_file.read_text())

        # Keep the TLS and probe containers on their private networks.
        # The managed project replaces the admission service aliases there.
        roles = (
            "public-edge",
            "public-entry",
            "antibot",
            "public-frontend",
            "public-web",
            "quota-redis",
        )
        cls.compose("stop", "--timeout", "2", *roles)
        cls.compose("rm", "--force", *roles)

        selected = cls.networks(default_pool="10.253.0.0/16")
        release = (
            "depositar-ai-release-"
            + uuid.uuid4().hex[:12]
            + "-"
            + uuid.uuid4().hex[:12]
        )
        cls.release_network = release + "_website"
        outbound = cls.project + "_outbound"
        # Only the managed release backend should answer the probe's
        # conversation-api name on this network.
        cls.command(
            ["docker", "network", "disconnect", outbound, cls.support_id]
        )
        cls.support_before = cls.inspect(cls.support_id)
        backend = copy.deepcopy(initial["services"]["fixture"])
        backend["container_name"] = cls.managed_project + "-private-backend"
        backend_labels = json.loads(
            cls.command(
                [
                    "docker",
                    "image",
                    "inspect",
                    backend["image"],
                    "--format",
                    "{{json .Config.Labels}}",
                ]
            ).stdout
        )
        if (backend_labels or {}).get(host.CONVERSATION_CAPABILITY) != str(
            CONVERSATION_CONTRACT_VERSION
        ):
            raise AssertionError(
                "rebuild the CPU API fixture image for wire contract "
                + str(CONVERSATION_CONTRACT_VERSION)
            )
        backend["networks"] = {
            "website": {"aliases": ["conversation-api"]},
            "outbound": {"aliases": ["conversation-api"]},
        }
        api_key = root / "secrets/api_key"
        api_key.parent.mkdir(mode=0o700)
        api_key.write_bytes((root / "api-key").read_bytes())
        api_key.chmod(0o600)
        backend["volumes"].append(
            {
                "type": "bind",
                "source": str(api_key),
                "target": "/run/secrets/api_key",
                "read_only": True,
            }
        )
        backend["healthcheck"] = {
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
            "retries": 10,
        }
        cls.release_compose = root / "private-release-compose.json"
        cls.release_compose.write_text(
            json.dumps(
                {
                    "name": release,
                    "services": {"conversation-api": backend},
                    "networks": {
                        "website": {
                            "name": cls.release_network,
                            **selected["outbound"],
                        },
                        "outbound": {"external": True, "name": outbound},
                    },
                }
            )
        )
        cls.release_compose.chmod(0o600)
        cls.addClassCleanup(cls.remove_private_release)
        cls.private_compose(
            "up",
            "--detach",
            "--pull",
            "never",
            "--no-build",
            "--wait",
            "--wait-timeout",
            "20",
        )
        cls.fixture_id = cls.private_compose(
            "ps", "--quiet", "conversation-api"
        ).stdout.strip()
        cls.private_before = cls.inspect(cls.fixture_id)
        cls.compose_mutations = []

        original_render = edge.render_public_entry
        original_bind = host.bind_public_web

        def isolated_render(config, **kwargs):
            rendered = original_render(config, **kwargs)
            if cls.mode_settings:
                assets = rendered["assets"]
                assets["redis-start.sh"] = with_counter_reader(
                    assets["redis-start.sh"]
                )
            compose = rendered["compose"]
            compose["services"]["public-entry"].pop("ports", None)
            compose["services"]["public-edge"].pop("ports", None)
            compose["services"]["public-edge"]["networks"].pop(INGRESS, None)
            compose["networks"].pop(INGRESS, None)
            compose["networks"]["antibot-gateway"] = {
                "external": True,
                "name": cls.project + "_antibot-gateway",
            }
            for role in ("quota-redis", "public-entry"):
                compose["services"][role]["healthcheck"].update(
                    start_period="20s", start_interval="1s"
                )
            compose["networks"]["website"] = copy.deepcopy(selected["website"])
            compose["networks"]["quota"] = copy.deepcopy(selected["quota"])
            compose["networks"]["outbound"] = {
                "external": True,
                "name": cls.project + "_outbound",
            }
            return rendered

        def isolated_bind(*args, **kwargs):
            bound = original_bind(*args, **kwargs)
            # Probe disposable BFF startup promptly without changing
            # steady-state
            # health checks, their commands, or deployment readiness deadlines.
            for role in ("public-web", "public-frontend"):
                bound["compose"]["services"][role]["healthcheck"].update(
                    start_period="20s", start_interval="1s"
                )
            return bound

        cls.project_patch = patch.object(edge, "PROJECT", cls.managed_project)
        cls.render_patch = patch.object(
            edge, "render_public_entry", side_effect=isolated_render
        )
        cls.bind_patch = patch.object(
            host, "bind_public_web", side_effect=isolated_bind
        )
        cls.project_patch.start()
        cls.render_patch.start()
        cls.bind_patch.start()
        cls.addClassCleanup(cls.project_patch.stop)
        cls.addClassCleanup(cls.render_patch.stop)
        cls.addClassCleanup(cls.bind_patch.stop)

        cls.config_path = root / "managed-entry.json"
        cls.config_path.write_text(
            json.dumps(
                {
                    **cls.entry_settings,
                    **cls.mode_settings,
                    "state_root": str(cls.managed_root),
                    "network_subnets": {
                        **cls.entry_settings["network_subnets"],
                        **{
                            name: selected[name]["ipam"]["config"][0]["subnet"]
                            for name in ("website", "quota")
                        },
                    },
                }
            )
        )
        cls.config_path.chmod(0o600)
        cls.release_path = root / "managed-release.json"
        cls.release_path.write_text(
            json.dumps(
                {
                    "name": release,
                    "services": {
                        "web": {
                            "environment": {
                                "WEB_UPSTREAM": "http://conversation-api:8000"
                            },
                            "volumes": [
                                {
                                    "type": "bind",
                                    "source": str(api_key),
                                    "target": "/run/secrets/api_key",
                                    "read_only": True,
                                }
                            ],
                        },
                        "conversation-api": {"image": backend["image"]},
                    },
                    "networks": {"website": {"name": cls.release_network}},
                }
            )
        )
        cls.release_path.chmod(0o600)

        cls.image_tags = []
        cls.addClassCleanup(cls.remove_images)
        cls.addClassCleanup(cls.remove_managed_project)
        bases = {}
        for role in ("public-web", "public-frontend"):
            base = (
                "depositar-entry-update-base-" + role + ":" + uuid.uuid4().hex
            )
            cls.command(
                [
                    "docker",
                    "image",
                    "tag",
                    initial["services"][role]["image"],
                    base,
                ]
            )
            cls.image_tags.append(base)
            bases[role] = base
        cls.old_pair = cls.derive_pair(root, bases, "old")
        cls.new_pair = cls.derive_pair(root, bases, "new")
        cls.broken_pair = cls.derive_pair(root, bases, "broken")
        if len(set(cls.old_pair + cls.new_pair + cls.broken_pair)) != 6:
            raise AssertionError(
                "pair fixture requires six distinct immutable images"
            )

    @classmethod
    def inspect(cls, identifier):
        row = json.loads(
            cls.command(["docker", "inspect", identifier]).stdout
        )[0]
        return {
            "id": row["Id"],
            "image": row["Image"],
            "started_at": row["State"]["StartedAt"],
            "restart_count": row["RestartCount"],
        }

    @classmethod
    def derive_pair(cls, root, bases, version):
        revision = hashlib.sha1(
            (cls.managed_project + version).encode()
        ).hexdigest()
        images = []
        for role, base in bases.items():
            directory = root / ("image-" + version + "-" + role)
            directory.mkdir(mode=0o700)
            dockerfile = (
                "FROM "
                + base
                + "\n"
                + 'LABEL org.opencontainers.image.revision="'
                + revision
                + '"\n'
                + "ENV SOURCE_REVISION="
                + revision
                + "\n"
            )
            if version == "broken" and role == "public-frontend":
                startup = (
                    "echo 'nginx: [emerg] bind() fixture failure' >&2; exit 1"
                )
                dockerfile += (
                    "ENTRYPOINT "
                    + json.dumps(["/bin/sh", "-c", startup])
                    + "\nCMD []\n"
                )
            (directory / "Dockerfile").write_text(dockerfile)
            tag = (
                "depositar-entry-"
                + version
                + "-"
                + role
                + ":"
                + uuid.uuid4().hex
            )
            cls.image_tags.append(tag)
            cls.command(
                [
                    "docker",
                    "build",
                    "--pull=false",
                    "--network=none",
                    "--tag",
                    tag,
                    "--iidfile",
                    str(directory / "image-id"),
                    str(directory),
                ],
                timeout=60,
            )
            image = (directory / "image-id").read_text().strip()
            actual = cls.command(
                ["docker", "image", "inspect", tag, "--format", "{{.Id}}"]
            ).stdout.strip()
            if actual != image:
                raise AssertionError("derived fixture image identity changed")
            images.append(image)
        return tuple(images)

    @classmethod
    def remove_images(cls):
        for tag in reversed(cls.image_tags):
            removed = cls.command(["docker", "image", "rm", tag], check=False)
            if removed.returncode:
                exists = cls.command(
                    ["docker", "image", "inspect", tag], check=False
                )
                if exists.returncode == 0:
                    raise AssertionError(
                        "disposable pair image cleanup failed"
                    )

    @classmethod
    def private_compose(cls, *arguments):
        return cls.command(
            ["docker", "compose", "-f", str(cls.release_compose), *arguments],
            timeout=30,
        )

    @classmethod
    def remove_private_release(cls):
        cls.private_compose("down", "--timeout", "2", "--remove-orphans")

    @classmethod
    def remove_managed_project(cls):
        if cls.managed_compose.exists():
            cls.command(
                [
                    "docker",
                    "compose",
                    "-f",
                    str(cls.managed_compose),
                    "down",
                    "--timeout",
                    "2",
                    "--remove-orphans",
                ],
                timeout=30,
            )

    @classmethod
    def compose_runner(cls, argv, **kwargs):
        argv = list(argv)
        if argv[:2] == ["docker", "compose"]:
            if any(
                operation in argv
                for operation in ("up", "stop", "start", "down", "rm")
            ):
                cls.compose_mutations.append(argv)
            if "--wait-timeout" in argv and "--no-deps" in argv:
                profile = json.loads(
                    Path(argv[argv.index("-f") + 1]).read_text()
                )
                if (
                    profile["services"]["public-frontend"]["image"]
                    == cls.broken_pair[1]
                ):
                    # Keep real health checks; only shorten the intentional
                    # crash wait.
                    argv[argv.index("--wait-timeout") + 1] = "5"
        return subprocess.run(argv, **kwargs)

    @classmethod
    def smoke(cls, config):
        # Probe the actual managed entrance inside its private network. No host
        # port, alternate static server or no-op acceptance hook is required.
        if config.tightened_quotas and (
            modes.current_mode(config.state_root) == "maintenance"
        ):
            cls.maintenance_home()
            if cls.probe("health")["status"] != 200:
                raise AssertionError("backend is unhealthy during maintenance")
            updates._verify_website(
                lambda path, probe: updates._internal_check(
                    {"compose_file": str(cls.managed_compose)},
                    cls.compose_runner,
                    config.public_origin.split("://", 1)[1],
                    path,
                    probe,
                )
            )
            return
        script = (
            "import http.client,json,ssl\n"
            "context=ssl.create_default_context(cafile='/fixture/tls.crt')\n"
            "connection=http.client.HTTPSConnection('public.test',9443,"
            "timeout=5,context=context)\n"
            "for path in ('/healthz','/'):\n"
            " connection.request('GET',path,headers={'Host':"
            + repr(config.public_origin.split("://", 1)[1])
            + "})\n"
            " response=connection.getresponse(); body=response.read(262145)\n"
            " assert response.status==200 and len(body)<=262144\n"
            " if path=='/healthz': assert json.loads(body)=={'status':'ok'}\n"
            " else: assert b'<div id=\"root\"></div>' in body\n"
            "connection.close()\n"
        )
        cls.compose("exec", "--no-TTY", "probe", "python", "-c", script)

    @classmethod
    def maintenance_home(cls):
        script = """
import http.client
import ssl
context = ssl.create_default_context(cafile='/fixture/tls.crt')
connection = http.client.HTTPSConnection(
    'public.test', 9443, timeout=5, context=context
)
connection.request('GET', '/')
response = connection.getresponse()
assert response.status == 503
assert response.headers.get_content_type() == 'text/html'
assert response.headers['Cache-Control'] == 'no-store'
assert b'data-public-entry-mode="maintenance"' in response.read(4096)
connection.close()
"""
        cls.compose("exec", "--no-TTY", "probe", "python", "-c", script)

    def active(self):
        return json.loads(
            (self.managed_root / "public-entry/active.json").read_text()
        )

    def runtime(self, *, removed=()):
        output = self.command(
            [
                "docker",
                "compose",
                "-f",
                str(self.managed_compose),
                "ps",
                "--all",
                "--no-trunc",
                "--format",
                "json",
            ]
        ).stdout
        rows = (
            json.loads(output)
            if output.lstrip().startswith("[")
            else [
                json.loads(line)
                for line in output.splitlines()
                if line.strip()
            ]
        )
        self.assertEqual(
            {row["Service"] for row in rows},
            {
                "public-edge",
                "antibot",
                "public-entry",
                "quota-redis",
                "public-web",
                "public-frontend",
            }
            - set(removed),
        )
        return {row["Service"]: self.inspect(row["ID"]) for row in rows}

    def assert_unchanged_dependencies(self, original):
        current = self.runtime()
        self.assertEqual(current["quota-redis"], original["quota-redis"])
        self.assertEqual(
            current["public-entry"]["id"], original["public-entry"]["id"]
        )
        self.assertEqual(
            current["public-entry"]["image"], original["public-entry"]["image"]
        )
        self.assertEqual(self.inspect(self.fixture_id), self.private_before)
        self.assertEqual(self.inspect(self.support_id), self.support_before)
        return current

    def assert_pair(self, images):
        state, current = self.active(), self.runtime()
        for role, field, image in (
            ("public-web", "web_image", images[0]),
            ("public-frontend", "web_nginx_image", images[1]),
        ):
            self.assertEqual(state[field], image)
            self.assertEqual(current[role]["image"], image)
            row = json.loads(
                self.command(["docker", "inspect", current[role]["id"]]).stdout
            )[0]
            self.assertEqual(row["State"]["Health"]["Status"], "healthy")
            self.assertEqual(
                row["Config"]["Labels"]["org.opencontainers.image.revision"],
                state["revision"],
            )
        self.assertFalse(
            (self.managed_root / "public-entry/pending.json").exists()
        )
        self.assertEqual(self.probe("access")["status"], 403)
        self.assertEqual(self.probe("access", "alice")["status"], 200)
        return state, current

    def assert_quotas_retained(self, fresh_guest):
        # A rejection at the network rule still increments the visitor
        # counter. Use a fresh guest to reach the network rule at every step.
        self.assertEqual(self.probe("verify", fresh_guest)["status"], 200)
        self.assertEqual(self.probe("session", fresh_guest)["status"], 200)
        for account, code in (
            ("alice", "guest_quota_exceeded"),
            (fresh_guest, "pool_quota_exceeded"),
        ):
            rejected = self.probe(
                "turn", account, {"query": "氣候", "version": 0}
            )
            self.assertEqual(rejected["status"], 429)
            self.assertEqual(rejected["value"]["error"]["code"], code)
        self.assertEqual(self.calls(), 4)


class PublicEntryUpdatesRuntimeTests(PublicEntryUpdatesRuntimeFixture):
    def assert_bootstrap_failure_removes_all_services(self):
        def fail_after_readiness(config):
            self.smoke(config)
            raise updates.diagnostics.ReadinessError(
                "health", "http_status", 503
            )

        failed = updates.bootstrap_public_entry(
            self.config_path,
            self.release_path,
            *self.old_pair,
            runner=self.compose_runner,
            smoke_probe=fail_after_readiness,
        )
        self.assertEqual(failed["status"], "deployment_failed", failed)
        self.assertEqual(
            failed["reason_code"], "public_entry_readiness_failed"
        )
        self.assertEqual(failed["cleanup"]["status"], "complete")
        for row in failed["services_before_cleanup"].values():
            self.assertEqual(row["state"], "running")
            self.assertEqual(row["health"], "healthy")
            self.assertTrue(row["health_checks"])
        self.assertEqual(failed["failure"]["http_status"], 503)
        self.assertEqual(
            set(failed["cleanup"]["services"].values()), {"absent"}
        )
        result = self.command(
            [
                "docker",
                "compose",
                "-f",
                str(self.managed_compose),
                "ps",
                "--quiet",
                "--all",
            ]
        )
        self.assertEqual(result.stdout.strip(), "")
        self.assertFalse(
            (self.managed_compose.parent / "active.json").exists()
        )

    def test_pair_update_manual_rollback_and_failed_frontend_preserve_quotas(
        self,
    ):
        self.assert_bootstrap_failure_removes_all_services()
        started = updates.bootstrap_public_entry(
            self.config_path,
            self.release_path,
            *self.old_pair,
            runner=self.compose_runner,
            smoke_probe=self.smoke,
        )
        self.assertEqual(started["status"], "public_entry_started", started)
        for account in ("alice", "bob"):
            self.assertEqual(self.probe("verify", account)["status"], 200)
            self.assertEqual(self.probe("session", account)["status"], 200)
        for account in ("alice", "bob"):
            for version in range(2):
                self.assertEqual(
                    self.probe(
                        "turn", account, {"query": "氣候", "version": version}
                    )["status"],
                    200,
                )
        self.assert_quotas_retained("initial-guest")
        original_state, original_runtime = self.assert_pair(self.old_pair)

        # A frontend from a different revision is rejected before touching the
        # healthy entrance or accepting a half-updated website.
        self.__class__.compose_mutations.clear()
        with self.assertRaisesRegex(
            ValueError, "public_entry_frontend_image_invalid"
        ):
            updates.update_public_entry(
                self.config_path,
                self.release_path,
                self.new_pair[0],
                self.old_pair[1],
                runner=self.compose_runner,
                smoke_probe=self.smoke,
            )
        self.assertEqual(self.compose_mutations, [])
        self.assertEqual(self.active(), original_state)
        self.assert_unchanged_dependencies(original_runtime)

        updated = updates.update_public_entry(
            self.config_path,
            self.release_path,
            *self.new_pair,
            runner=self.compose_runner,
            smoke_probe=self.smoke,
        )
        self.assertEqual(updated["status"], "public_entry_updated", updated)
        current_state, current_runtime = self.assert_pair(self.new_pair)
        self.assertEqual(
            current_state["previous_generation"], original_state["generation"]
        )
        for role in ("public-web", "public-frontend"):
            self.assertNotEqual(
                current_runtime[role]["id"], original_runtime[role]["id"]
            )
        self.assert_unchanged_dependencies(original_runtime)
        self.assert_quotas_retained("updated-guest")

        rolled_back = updates.rollback_public_entry(
            self.config_path,
            runner=self.compose_runner,
            smoke_probe=self.smoke,
        )
        self.assertEqual(
            rolled_back["status"], "public_entry_rolled_back", rolled_back
        )
        previous_state, previous_runtime = self.assert_pair(self.old_pair)
        self.assertEqual(
            previous_state["generation"], original_state["generation"]
        )
        for role in ("public-web", "public-frontend"):
            self.assertNotEqual(
                previous_runtime[role]["id"], current_runtime[role]["id"]
            )
        self.assert_unchanged_dependencies(original_runtime)
        self.assert_quotas_retained("rolled-back-guest")

        failed = updates.update_public_entry(
            self.config_path,
            self.release_path,
            *self.broken_pair,
            runner=self.compose_runner,
            smoke_probe=self.smoke,
        )
        self.assertEqual(failed["status"], "deployment_failed", failed)
        frontend = failed["services_before_cleanup"]["public-frontend"]
        self.assertIn(
            "nginx_bind_failed",
            {item["event"] for item in frontend["logs"]["events"]},
        )
        self.assertTrue(failed["entrance_stop_requested"])
        self.assertTrue(failed["manual_rollback_required"])
        self.assertEqual(self.active(), previous_state)
        self.assertTrue(
            (self.managed_root / "public-entry/pending.json").is_file()
        )
        remaining = self.runtime(removed=("public-web", "public-frontend"))
        self.assertEqual(
            remaining["quota-redis"], original_runtime["quota-redis"]
        )
        entrance_id = remaining["public-entry"]["id"]
        self.assertEqual(entrance_id, previous_runtime["public-entry"]["id"])
        entrance = json.loads(
            self.command(["docker", "inspect", entrance_id]).stdout
        )[0]
        self.assertFalse(entrance["State"]["Running"])
        self.assertIn(self.probe("access", "alice")["status"], (502, 503, 504))
        self.assertEqual(self.inspect(self.fixture_id), self.private_before)
        self.assertEqual(self.inspect(self.support_id), self.support_before)
        self.assertEqual(self.calls(), 4)

        restored = updates.rollback_public_entry(
            self.config_path,
            runner=self.compose_runner,
            smoke_probe=self.smoke,
        )
        self.assertEqual(
            restored["status"], "public_entry_rolled_back", restored
        )
        self.assert_pair(self.old_pair)
        self.assert_unchanged_dependencies(original_runtime)
        self.assert_quotas_retained("recovered-guest")


class PublicEntryModeRuntimeTests(PublicEntryUpdatesRuntimeFixture):
    mode_settings = {
        "session_limit": 2,
        "tightened_quotas": {
            "quota_per_guest": 1,
            "quota_per_network": 2,
            "quota_global": 8,
            "session_limit": 1,
            "session_per_network": 4,
            "session_global": 16,
        },
    }

    def select_mode(self, selection):
        return updates.public_entry_mode(self.config_path, selection)

    def turn(self, version=0):
        return self.probe(
            "turn", "alice", {"query": "氣候", "version": version}
        )

    def change_while_serving(self):
        hold = self.fixture_root / "hold-turn"
        hold.touch()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.turn)
            try:
                deadline = time.monotonic() + 5
                while self.calls() == 0 and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(self.calls(), 1)
                self.assertFalse(future.done())
                self.assertEqual(
                    self.select_mode("tightened")["mode"], "tightened"
                )
                maintenance = self.select_mode("maintenance")
                self.assertEqual(maintenance["previous_mode"], "tightened")
                expected = {"error": {"code": "public_entry_maintenance"}}
                for response in (self.probe("access"), self.probe("session")):
                    self.assertEqual(response["status"], 503)
                    self.assertEqual(response["value"], expected)
                self.assertFalse(future.done())
            finally:
                hold.unlink()
            self.assertEqual(future.result(timeout=12)["status"], 200)
        return maintenance

    def test_switch_modes_preserves_inflight_requests_and_rollback_state(self):
        started = updates.bootstrap_public_entry(
            self.config_path,
            self.release_path,
            *self.old_pair,
            runner=self.compose_runner,
            smoke_probe=self.smoke,
        )
        self.assertEqual(started["status"], "public_entry_started", started)
        self.open_guest_session("alice")
        original = self.runtime()
        maintenance = self.change_while_serving()
        self.maintenance_home()
        self.assertEqual(self.runtime(), original)

        updated = updates.update_public_entry(
            self.config_path,
            self.release_path,
            *self.new_pair,
            runner=self.compose_runner,
            smoke_probe=self.smoke,
        )
        self.assertEqual(updated["status"], "public_entry_updated", updated)
        rolled_back = updates.rollback_public_entry(
            self.config_path,
            runner=self.compose_runner,
            smoke_probe=self.smoke,
        )
        self.assertEqual(
            rolled_back["status"], "public_entry_rolled_back", rolled_back
        )
        self.assertEqual(
            self.select_mode("status")["change"], maintenance["change"]
        )
        self.assert_unchanged_dependencies(original)
        self.assert_tightened_counts()
        self.assert_archive_switch_preserves_counters()

    def assert_tightened_counts(self):
        self.assertEqual(self.select_mode("previous")["mode"], "tightened")
        access = self.probe("access", "alice")
        self.assertEqual(access["value"]["limits"]["turns"], 1)
        # A normal-mode turn and session still consume their tightened windows.
        rejected = self.turn(1)
        self.assertEqual(rejected["status"], 429, rejected)
        self.assertEqual(
            rejected["value"]["error"]["code"], "guest_quota_exceeded"
        )
        self.assertEqual(self.probe("session", "alice")["status"], 429)
        self.assertEqual(self.calls(), 1)
        self.assertEqual(self.select_mode("normal")["mode"], "normal")
        access = self.probe("access", "alice")
        self.assertEqual(access["value"]["limits"]["turns"], 2)
        self.open_guest_session("bob")
        for version in range(2):
            admitted = self.probe(
                "turn", "bob", {"query": "氣候", "version": version}
            )
            self.assertEqual(admitted["status"], 200, admitted)

    def managed_command(self, *arguments):
        return self.command(
            ["docker", "compose", "-f", str(self.managed_compose), *arguments]
        )

    def legacy_archive(self):
        raw = json.loads(self.config_path.read_text())
        del raw["tightened_quotas"]
        state = self.managed_root.parent / "legacy-state"
        state.mkdir(mode=0o700)
        raw["state_root"] = str(state)
        config = state / "entry.json"
        config.write_text(json.dumps(raw))
        config.chmod(0o600)
        report = host.prepare_public_entry(
            config, self.release_path, *self.old_pair
        )
        return report["compose_file"]

    def switch_archive(self, compose_file):
        self.command(
            [
                "docker",
                "compose",
                "-f",
                str(compose_file),
                "up",
                "--detach",
                "--no-deps",
                "--no-build",
                "--pull",
                "never",
                "--force-recreate",
                "--wait",
                "--wait-timeout",
                "25",
                "public-edge",
                "public-entry",
            ],
            timeout=40,
        )
        self.wait_ready()

    def assert_archive_switch_preserves_counters(self):
        legacy = self.legacy_archive()
        original = self.runtime()
        existing = read_entry_counters(self.managed_command)
        self.assertTrue(existing)
        self.switch_archive(legacy)
        self.assertEqual(read_entry_counters(self.managed_command), existing)
        used, busy = "source-1-legacy-used", "source-2-legacy-busy"
        for account in (used, busy):
            self.open_guest_session(account)
        turn = {"query": "氣候", "version": 0}
        self.assertEqual(self.probe("session", used)["status"], 200)
        self.assertEqual(self.probe("turn", used, turn)["status"], 200)
        self.assertEqual(
            self.probe("turn", used, {**turn, "version": 1})["status"], 200
        )
        legacy_counts = read_entry_counters(self.managed_command)
        self.assertGreater(len(legacy_counts), len(existing))

        self.switch_archive(self.managed_compose)
        self.assertEqual(
            read_entry_counters(self.managed_command), legacy_counts
        )
        self.select_mode("tightened")
        self.assertEqual(self.probe("session", used)["status"], 429)
        rejected = self.probe("turn", used, {**turn, "version": 2})
        self.assertEqual(rejected["status"], 429, rejected)
        self.assertEqual(
            rejected["value"]["error"]["code"], "guest_quota_exceeded"
        )
        self.assert_busy_refund(busy, turn)

        current = read_entry_counters(self.managed_command)
        self.assertEqual(
            {
                key: expiry
                for key, (_, expiry) in current.items()
                if key in legacy_counts
            },
            {key: expiry for key, (_, expiry) in legacy_counts.items()},
        )
        self.switch_archive(legacy)
        self.assertEqual(read_entry_counters(self.managed_command), current)
        self.assertEqual(
            self.runtime()["quota-redis"], original["quota-redis"]
        )
        self.assertEqual(
            self.probe("turn", busy, {**turn, "version": 1})["status"], 200
        )
        self.assertEqual(
            self.probe("turn", busy, {**turn, "version": 2})["status"], 429
        )

    def assert_busy_refund(self, account, turn):
        before = read_entry_counters(self.managed_command)
        busy = self.fixture_root / "turn-busy"
        busy.touch()
        try:
            response = self.probe("turn", account, turn)
            self.assertEqual(response["status"], 429, response)
            self.assertEqual(response["value"]["error"]["code"], "busy")
        finally:
            busy.unlink()
        deadline = time.monotonic() + 5
        while True:
            after = read_entry_counters(self.managed_command)
            nonzero = {
                key: value
                for key, value in after.items()
                if key in before or value[0] != 0
            }
            if nonzero == before or time.monotonic() >= deadline:
                break
            time.sleep(0.2)
        self.assertEqual(nonzero, before)
        response = self.probe("turn", account, turn)
        self.assertEqual(response["status"], 200, response)


if __name__ == "__main__":
    unittest.main()
