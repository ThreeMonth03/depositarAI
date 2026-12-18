"""Exercise website image changes and admission against disposable services."""

from __future__ import annotations

import hashlib
import json
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from search.operations.deployment.public_entry import modes
from search.operations.deployment.public_entry import profile as edge
from tests.integration.public_entry.entry_fixture import stage_entry
from tests.integration.public_entry.test_runtime import (
    PublicEntryRuntimeFixture,
    read_entry_counters,
)

pytestmark = [pytest.mark.web, pytest.mark.oss_gateway_b]

WEBSITE_ROLES = ("public-web", "public-frontend")
ENTRANCE_ROLES = ("public-entry", "public-edge")
DEPENDENCIES = ("quota-redis", "public-entry", "fixture", "tls-front")


class PublicEntryUpdatesRuntimeFixture(PublicEntryRuntimeFixture):
    quota_per_guest = 2
    quota_per_network = 4

    @classmethod
    def setUpClass(cls):
        # The fixture registers project cleanup after this, so containers
        # are removed before the image tags they reference.
        cls.image_tags = []
        cls.addClassCleanup(cls.remove_images)
        super().setUpClass()
        root = cls.fixture_root
        composition = cls.read_composition()
        bases = {}
        for role in WEBSITE_ROLES:
            tag = f"{cls.project}-{role}:base"
            cls.command(
                [
                    "docker",
                    "image",
                    "tag",
                    composition["services"][role]["image"],
                    tag,
                ]
            )
            cls.image_tags.append(tag)
            bases[role] = tag
        cls.old_pair = cls.derive_pair(root, bases, "old")
        cls.new_pair = cls.derive_pair(root, bases, "new")
        cls.broken_pair = cls.derive_pair(root, bases, "broken")
        if len(set(cls.old_pair + cls.new_pair + cls.broken_pair)) != 6:
            raise AssertionError(
                "fixture requires six distinct immutable images"
            )

    @classmethod
    def read_composition(cls):
        return json.loads(cls.compose_file.read_text())

    @classmethod
    def derive_pair(cls, root, bases, version):
        revision = hashlib.sha1((cls.project + version).encode()).hexdigest()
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

    def pair_revision(self, pair):
        revisions = {
            self.command(
                [
                    "docker",
                    "image",
                    "inspect",
                    image,
                    "--format",
                    "{{ index .Config.Labels "
                    '"org.opencontainers.image.revision" }}',
                ]
            ).stdout.strip()
            for image in pair
        }
        self.assertEqual(len(revisions), 1, "fixture image revisions differ")
        revision = revisions.pop()
        self.assertRegex(revision, r"^[0-9a-f]{40}$")
        return revision

    def recreate(self, *roles):
        self.compose(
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
            *roles,
            timeout=40,
        )

    def replace_pair(self, pair):
        self.pair_revision(pair)
        # Close the entrance before changing either website image. Starting
        # APISIX after readiness also resolves the new frontend address.
        self.compose("stop", "--timeout", "2", "public-entry")
        composition = self.read_composition()
        for role, image in zip(WEBSITE_ROLES, pair, strict=True):
            composition["services"][role]["image"] = image
        self.compose_file.write_text(json.dumps(composition))
        self.recreate(*WEBSITE_ROLES)
        self.compose(
            "up",
            "--detach",
            "--no-deps",
            "--no-recreate",
            "--no-build",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "25",
            "public-entry",
            timeout=40,
        )

    def runtime(self, *roles):
        return {role: self.inspect_service(role) for role in roles}

    def inspect_service(self, role):
        identifier = self.compose(
            "ps", "--all", "--quiet", role
        ).stdout.strip()
        return json.loads(
            self.command(["docker", "inspect", identifier]).stdout
        )[0]

    def assert_dependencies(self, original, *, entry_restarted=False):
        current = self.runtime(*original)
        for role in original:
            self.assertEqual(current[role]["Id"], original[role]["Id"])
            self.assertEqual(current[role]["Image"], original[role]["Image"])
            if role != "public-entry" or not entry_restarted:
                self.assertEqual(
                    current[role]["State"]["StartedAt"],
                    original[role]["State"]["StartedAt"],
                )
            self.assertEqual(
                current[role]["RestartCount"], original[role]["RestartCount"]
            )

    def assert_pair(self, pair, replaced=None):
        revision = self.pair_revision(pair)
        current = self.runtime(*WEBSITE_ROLES)
        for role, image in zip(WEBSITE_ROLES, pair, strict=True):
            row = current[role]
            self.assertEqual(row["Image"], image)
            self.assertEqual(row["State"]["Health"]["Status"], "healthy")
            self.assertEqual(
                row["Config"]["Labels"]["org.opencontainers.image.revision"],
                revision,
            )
            if replaced is not None:
                self.assertNotEqual(row["Id"], replaced[role]["Id"])
        return current

    def assert_entrance(self):
        self.wait_ready()
        self.assertEqual(self.probe("access", "alice")["status"], 200)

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
    def test_pair_update_manual_rollback_and_failed_frontend_preserve_quotas(
        self,
    ):
        self.replace_pair(self.old_pair)
        for account in ("alice", "bob"):
            self.open_guest_session(account)
            for version in range(2):
                self.assertEqual(
                    self.probe(
                        "turn", account, {"query": "氣候", "version": version}
                    )["status"],
                    200,
                )
        self.assert_quotas_retained("initial-guest")
        original = self.runtime(*DEPENDENCIES)
        old = self.assert_pair(self.old_pair)
        self.assert_entrance()

        with self.assertRaisesRegex(
            AssertionError, "fixture image revisions differ"
        ):
            self.replace_pair((self.new_pair[0], self.old_pair[1]))
        self.assertEqual(
            {
                role: row["Id"]
                for role, row in self.assert_pair(self.old_pair).items()
            },
            {role: row["Id"] for role, row in old.items()},
        )
        self.assert_dependencies(original)

        self.replace_pair(self.new_pair)
        updated = self.assert_pair(self.new_pair, replaced=old)
        self.assert_entrance()
        self.assert_dependencies(original, entry_restarted=True)
        self.assert_quotas_retained("updated-guest")

        self.replace_pair(self.old_pair)
        self.assert_pair(self.old_pair, replaced=updated)
        self.assert_entrance()
        self.assert_dependencies(original, entry_restarted=True)
        self.assert_quotas_retained("rolled-back-guest")

        with self.assertRaisesRegex(
            AssertionError, "isolated runtime command failed"
        ):
            self.replace_pair(self.broken_pair)
        output = self.compose("logs", "--no-color", "public-frontend")
        self.assertIn(
            "nginx: [emerg] bind() fixture failure",
            output.stdout + output.stderr,
        )
        self.compose("rm", "--force", "--stop", *WEBSITE_ROLES)
        self.assertFalse(
            self.inspect_service("public-entry")["State"]["Running"]
        )
        self.assertIn(self.probe("access", "alice")["status"], (502, 503, 504))
        self.assertEqual(self.calls(), 4)

        self.replace_pair(self.old_pair)
        self.assert_pair(self.old_pair)
        self.assert_entrance()
        self.assert_dependencies(original, entry_restarted=True)
        self.assert_quotas_retained("recovered-guest")


class PublicEntryModeRuntimeTests(PublicEntryUpdatesRuntimeFixture):
    counter_observer = True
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
        return modes.select(self.fixture_root, selection)[0]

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
        self.replace_pair(self.old_pair)
        self.open_guest_session("alice")
        original = self.runtime(*DEPENDENCIES, *WEBSITE_ROLES)
        maintenance = self.change_while_serving()
        self.maintenance_home()
        self.assert_dependencies(original)

        self.replace_pair(self.new_pair)
        self.assert_pair(self.new_pair, replaced=original)
        self.maintenance_home()
        self.replace_pair(self.old_pair)
        self.assert_pair(self.old_pair)
        self.maintenance_home()
        self.assertEqual(
            self.select_mode("status")["change"], maintenance["change"]
        )
        self.assert_dependencies(
            {role: original[role] for role in DEPENDENCIES},
            entry_restarted=True,
        )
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

    def legacy_archive(self):
        raw = dict(self.entry_settings)
        del raw["tightened_quotas"]
        state = self.fixture_root / "legacy-state"
        state.mkdir(mode=0o700)
        raw["state_root"] = str(state)
        config = edge.validate_public_entry_config(raw)
        return stage_entry(config)

    def switch_archive(self, archive):
        composition = self.read_composition()
        for role in ENTRANCE_ROLES:
            composition["services"][role]["volumes"] = archive["services"][
                role
            ]["volumes"]
        self.compose_file.write_text(json.dumps(composition))
        self.recreate(*ENTRANCE_ROLES)
        self.wait_ready()

    def assert_archive_switch_preserves_counters(self):
        legacy = self.legacy_archive()
        current_archive = self.read_composition()
        original = self.runtime("quota-redis")
        existing = read_entry_counters(self.compose)
        self.assertTrue(existing)
        self.switch_archive(legacy)
        self.assertEqual(read_entry_counters(self.compose), existing)
        used, busy = "source-1-legacy-used", "source-2-legacy-busy"
        for account in (used, busy):
            self.open_guest_session(account)
        turn = {"query": "氣候", "version": 0}
        self.assertEqual(self.probe("session", used)["status"], 200)
        self.assertEqual(self.probe("turn", used, turn)["status"], 200)
        self.assertEqual(
            self.probe("turn", used, {**turn, "version": 1})["status"], 200
        )
        legacy_counts = read_entry_counters(self.compose)
        self.assertGreater(len(legacy_counts), len(existing))

        self.switch_archive(current_archive)
        self.assertEqual(read_entry_counters(self.compose), legacy_counts)
        self.select_mode("tightened")
        self.assertEqual(self.probe("session", used)["status"], 429)
        rejected = self.probe("turn", used, {**turn, "version": 2})
        self.assertEqual(rejected["status"], 429, rejected)
        self.assertEqual(
            rejected["value"]["error"]["code"], "guest_quota_exceeded"
        )
        self.assert_busy_refund(busy, turn)

        current = read_entry_counters(self.compose)
        self.assertEqual(
            {
                key: expiry
                for key, (_, expiry) in current.items()
                if key in legacy_counts
            },
            {key: expiry for key, (_, expiry) in legacy_counts.items()},
        )
        self.switch_archive(legacy)
        self.assertEqual(read_entry_counters(self.compose), current)
        self.assert_dependencies(original)
        self.assertEqual(
            self.probe("turn", busy, {**turn, "version": 1})["status"], 200
        )
        self.assertEqual(
            self.probe("turn", busy, {**turn, "version": 2})["status"], 429
        )

    def assert_busy_refund(self, account, turn):
        before = read_entry_counters(self.compose)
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
            after = read_entry_counters(self.compose)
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
