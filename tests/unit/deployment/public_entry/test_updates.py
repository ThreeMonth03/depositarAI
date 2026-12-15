"""One Compose website release updates two images and retains
quotas/backend.
"""

from contextlib import nullcontext, redirect_stderr
import errno
import fcntl
import hashlib
from ipaddress import IPv4Network
from io import StringIO
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from search.operations import cli, config as product_config, lifecycle
from search.operations.deployment import tls
from search.operations.deployment.frontend import health
from search.operations.deployment.public_entry import (
    antibot,
    diagnostics,
    host,
    modes,
    redis_disk,
    updates,
)
from search.operations.deployment.public_entry.antibot import INGRESS
from search.operations.deployment.public_entry.quota import CEILINGS
from search.operations.shared import network_pool, persistent_usage, private_io
from search.web import site_notice
from tests.unit.deployment.public_entry import (
    test_preflight as preflight_fixture,
)

OLD, NEW, FRONT, NEW_FRONT = ("sha256:" + c * 64 for c in "abcf")
REVISIONS = {
    OLD: "1" * 40,
    FRONT: "1" * 40,
    NEW: "2" * 40,
    NEW_FRONT: "2" * 40,
}


PARSE_SERVICE_ROWS = diagnostics.service_rows


class ComposeRunner:
    def __init__(self):
        self.commands = []
        self.images = None
        self.redis_starts = 0
        self.entrance = False
        self.fail_image = None
        self.legacy = None
        self.networks = []

    def inspect_networks(self, argv):
        if argv[1] == "context":
            return SimpleNamespace(
                stdout=b"unix:///var/run/docker.sock", stderr=b"", returncode=0
            )
        rows = {
            f"{i:064x}": {**row, "id": f"{i:064x}"}
            for i, row in enumerate(self.networks)
        }
        if argv[2] == "ls":
            pattern = (
                argv[-1].removeprefix("name=") if "--filter" in argv else ".*"
            )
            lines = [
                identifier
                for identifier, row in rows.items()
                if re.fullmatch(pattern, row["name"])
            ]
        else:
            lines = [json.dumps(rows[key]) for key in argv[5:]]
        return SimpleNamespace(
            stdout="\n".join(lines).encode(), stderr=b"", returncode=0
        )

    def __call__(self, argv, **_kwargs):
        argv = list(argv)
        self.commands.append(argv)
        if argv[1] in {"network", "context"}:
            return self.inspect_networks(argv)
        if argv[:2] == ["docker", "ps"]:
            ids = b"" if self.legacy is None else self.legacy["Id"].encode()
            return SimpleNamespace(stdout=ids, stderr=b"", returncode=0)
        if argv[:2] == ["docker", "inspect"]:
            return SimpleNamespace(
                stdout=json.dumps(self.legacy).encode(),
                stderr=b"",
                returncode=0,
            )
        path = Path(argv[argv.index("-f") + 1])
        config = json.loads(path.read_text())
        command = argv[argv.index("-f") + 2 :]
        if command[0] == "ps":
            return SimpleNamespace(
                stdout=b"" if "--quiet" in argv else b"[]",
                stderr=b"",
                returncode=0,
            )
        if command[0] == "stop":
            self.entrance = False
        if command[0] == "up" and command[-1] == "quota-redis":
            self.redis_starts += 1
        if command[0] == "up" and command[-2:] == [
            "public-web",
            "public-frontend",
        ]:
            self.images = tuple(
                config["services"][role]["image"]
                for role in ("public-web", "public-frontend")
            )
            if self.fail_image in self.images:
                raise subprocess.CalledProcessError(1, argv)
        if command[0] == "up" and command[-1] == "public-entry":
            self.entrance = True
        return SimpleNamespace(stdout=b"", stderr=b"", returncode=0)


class PublicEntryUpdatesTests(unittest.TestCase):
    def setUp(self):
        self.read_host_routes = network_pool._host_routes
        route_probe = patch.object(
            network_pool, "_host_routes", return_value=[]
        )
        self.addCleanup(route_probe.stop)
        self.routes = route_probe.start()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        raw = dict(
            schema_version=1,
            state_root=str(self.state),
            public_origin="https://public.example.org",
            antibot_enabled=True,
            trusted_proxy_cidrs=["127.0.0.1/32"],
            network_subnets={
                "website": "10.253.250.0/28",
                "quota": "10.253.250.16/28",
                "outbound": "10.253.250.32/28",
                "antibot-gateway": "10.253.250.48/28",
            },
        )
        for i, key in enumerate(
            (
                "guest_session_secret_file",
                "antibot_signing_key_file",
                "edge_secret_file",
                "redis_password_file",
            )
        ):
            path = self.root / key
            path.write_text(str(i + 1) * 64)
            path.chmod(0o600)
            raw[key] = str(path)
        self.config_path = self.root / "entry.json"
        self.config_path.write_text(json.dumps(raw))
        self.config_path.chmod(0o600)
        self.key = self.root / "secrets/api_key"
        self.key.parent.mkdir(mode=0o700)
        self.key.write_text("9" * 64)
        self.key.chmod(0o600)
        project = "depositar-ai-release-" + "a" * 12 + "-" + "b" * 12
        self.release = {
            "name": project,
            "networks": {"website": {"name": project + "_website"}},
            "services": {
                "conversation-api": {"image": "sha256:" + "d" * 64},
                "web": {
                    "environment": {
                        "WEB_UPSTREAM": "http://conversation-api:8000"
                    },
                    "volumes": [
                        {
                            "type": "bind",
                            "source": str(self.key),
                            "target": "/run/secrets/api_key",
                            "read_only": True,
                        }
                    ],
                },
            },
        }
        self.release_path = self.root / "release.json"
        self.release_path.write_text(json.dumps(self.release))
        self.release_path.chmod(0o600)
        self.runner = ComposeRunner()
        self.missing_log_option = None
        self.enterContext(
            patch.object(
                diagnostics, "service_rows", side_effect=self.service_rows
            )
        )
        self.smoke = lambda _config: None
        patcher = patch.object(updates.preflight, "verify_bound_backend")
        self.backend = patcher.start()
        self.addCleanup(patcher.stop)
        self.base = self.state / "public-entry"

    def service_rows(self, target, runner):
        rows = {}
        for role in target["compose"]["services"]:
            options = {"max-size": "10m", "max-file": "3"}
            if role == "quota-redis" and self.missing_log_option:
                options.pop(self.missing_log_option)
            rows[role] = {"logging": {"Type": "local", "Config": options}}
        return rows

    def test_retained_redis_requires_both_log_options(self):
        self.invoke(updates.bootstrap_public_entry)
        for action, images in (
            (updates.bootstrap_public_entry, (OLD, FRONT)),
            (updates.update_public_entry, (NEW, NEW_FRONT)),
        ):
            with self.subTest(action=action):
                self.missing_log_option = "max-file"
                result = self.invoke(action, *images)
                self.assertEqual(result["failed_stage"], "verify_logging")
                self.assertFalse(self.runner.entrance)
                self.missing_log_option = None
                if action is updates.bootstrap_public_entry:
                    self.invoke(updates.bootstrap_public_entry)

    def inspector(self, image):
        return {
            "Id": image,
            "Labels": {
                "org.opencontainers.image.revision": REVISIONS[image],
                host.CAPABILITY
                if image in (OLD, NEW)
                else host.FRONTEND_CAPABILITY: "1"
                if image in (FRONT, NEW_FRONT)
                else "4",
                host.CAPABILITY: "4",
                host.CONVERSATION_CAPABILITY: str(
                    host.CONVERSATION_CONTRACT_VERSION
                ),
            },
        }

    def invoke(self, function, web=OLD, frontend=FRONT, **options):
        kwargs = dict(
            runner=self.runner,
            image_inspector=self.inspector,
            smoke_probe=self.smoke,
        )
        if function is updates.rollback_public_entry:
            return function(self.config_path, **kwargs)
        return function(
            self.config_path,
            self.release_path,
            web,
            frontend,
            **kwargs,
            **options,
        )

    def active(self):
        return json.loads((self.base / "active.json").read_text())

    def start_with_modes(self):
        raw = json.loads(self.config_path.read_text())
        raw["tightened_quotas"] = {
            name: updates.public_entry.DEFAULT_LIMITS[name] // 2
            for name in CEILINGS
        }
        self.config_path.write_text(json.dumps(raw))
        self.assertEqual(
            self.invoke(updates.bootstrap_public_entry)["status"],
            "public_entry_started",
        )
        return raw

    def test_mode_and_history_survive_entry_update_and_rollback(self):
        raw = self.start_with_modes()
        original_commands = list(self.runner.commands)
        original_generation = self.active()["generation"]
        normal = updates.public_entry_mode(self.config_path, "status")
        with self.assertRaisesRegex(modes.ModeError, "mode_no_previous"):
            updates.public_entry_mode(self.config_path, "previous")
        tight = updates.public_entry_mode(self.config_path, "tightened")
        self.assertEqual(tight["previous_change"], normal["change"])
        unchanged = updates.public_entry_mode(self.config_path, "tightened")
        self.assertFalse(unchanged["changed"])
        self.assertEqual(unchanged["change"], tight["change"])
        with (
            patch.object(modes.os, "replace", side_effect=OSError),
            self.assertRaisesRegex(modes.ModeError, "mode_state_invalid"),
        ):
            updates.public_entry_mode(self.config_path, "maintenance")
        after_failure = updates.public_entry_mode(self.config_path, "status")
        self.assertEqual(after_failure["change"], tight["change"])
        maintenance = updates.public_entry_mode(
            self.config_path, "maintenance"
        )
        self.assertEqual(maintenance["previous_change"], tight["change"])
        self.assertEqual(self.runner.commands, original_commands)
        self.assertEqual(self.active()["generation"], original_generation)

        self.assertEqual(
            self.invoke(updates.update_public_entry, NEW, NEW_FRONT)["status"],
            "public_entry_updated",
        )
        self.assertEqual(
            self.invoke(updates.rollback_public_entry)["status"],
            "public_entry_rolled_back",
        )
        self.assertEqual(self.active()["generation"], original_generation)
        selected = updates.public_entry_mode(self.config_path, "status")
        self.assertEqual(selected["change"], maintenance["change"])
        restore = updates.public_entry_mode(self.config_path, "previous")
        self.assertEqual(restore["mode"], "tightened")
        self.assertEqual(restore["previous_change"], maintenance["change"])
        self.assertEqual(self.runner.redis_starts, 1)

        raw["tightened_quotas"]["quota_per_guest"] -= 1
        self.config_path.write_text(json.dumps(raw))
        with self.assertRaisesRegex(ValueError, "material_changed"):
            updates.public_entry_mode(self.config_path, "normal")
        self.assertEqual(modes.current_mode(self.state), "tightened")

    def test_full_mode_history_preserves_the_current_selector(self):
        self.start_with_modes()
        active = updates.public_entry_mode(self.config_path, "status")
        store = self.state / modes.STATE_DIRECTORY
        before = sorted(store.iterdir())
        with (
            patch.object(persistent_usage, "MODE_HISTORY_BYTES", 1),
            self.assertRaisesRegex(modes.ModeError, "mode_capacity"),
        ):
            updates.public_entry_mode(self.config_path, "tightened")
        self.assertEqual(before, sorted(store.iterdir()))
        self.assertEqual(
            active, updates.public_entry_mode(self.config_path, "status")
        )

    def test_maintenance_keeps_room_to_reopen_at_the_history_limit(self):
        self.start_with_modes()
        store = self.state / modes.STATE_DIRECTORY
        for initial, restore in (
            ("normal", "normal"),
            ("tightened", "previous"),
        ):
            with self.subTest(restore=restore):
                updates.public_entry_mode(self.config_path, initial)
                used, record = self.mode_storage(store)
                with patch.object(
                    persistent_usage, "MODE_HISTORY_BYTES", used + record
                ):
                    with self.assertRaisesRegex(modes.ModeError, "capacity"):
                        updates.public_entry_mode(
                            self.config_path, "maintenance"
                        )
                    self.assertEqual(modes.current_mode(self.state), initial)
                with patch.object(
                    persistent_usage, "MODE_HISTORY_BYTES", used + 2 * record
                ):
                    updates.public_entry_mode(self.config_path, "maintenance")
                    self.assertEqual(
                        modes.current_mode(self.state), "maintenance"
                    )
                    updates.public_entry_mode(self.config_path, restore)
                    self.assertEqual(modes.current_mode(self.state), initial)

    def mode_storage(self, store):
        fd = private_io.open_directory(store)
        try:
            return (
                persistent_usage.directory_bytes(fd, allocated=True),
                persistent_usage.publication_bytes(fd, 2048, 16),
            )
        finally:
            os.close(fd)

    def test_legacy_maintenance_can_exit_with_a_full_history(self):
        self.start_with_modes()
        store = self.state / modes.STATE_DIRECTORY
        for selection in ("normal", "previous"):
            with self.subTest(selection=selection):
                for mode in ("normal", "tightened") * 3:
                    updates.public_entry_mode(self.config_path, mode)
                maintenance = updates.public_entry_mode(
                    self.config_path, "maintenance"
                )
                used, record = self.mode_storage(store)
                older = set(store.glob("change-*"))
                with patch.object(
                    persistent_usage, "MODE_HISTORY_BYTES", used - record
                ):
                    selected = updates.public_entry_mode(
                        self.config_path, selection
                    )
                self.assertEqual(
                    selected["mode"],
                    "normal" if selection == "normal" else "tightened",
                )
                self.assertEqual(
                    {path.name for path in older if path.exists()},
                    {maintenance["change"], maintenance["previous_change"]},
                )

    def test_two_selector_failures_leave_room_for_a_third_exit(self):
        self.start_with_modes()
        store = self.state / modes.STATE_DIRECTORY
        used, record = self.mode_storage(store)
        with patch.object(
            persistent_usage, "MODE_HISTORY_BYTES", used + 2 * record
        ):
            maintenance = updates.public_entry_mode(
                self.config_path, "maintenance"
            )
            with patch.object(
                modes, "_replace_selector", side_effect=OSError(errno.EIO, "")
            ) as replace_selector:
                for _ in range(2):
                    with self.assertRaisesRegex(modes.ModeError, "invalid"):
                        updates.public_entry_mode(self.config_path, "previous")
                self.assertEqual(replace_selector.call_count, 2)
            self.assertEqual(
                os.readlink(store / "current"), maintenance["change"]
            )
            selected = updates.public_entry_mode(self.config_path, "previous")
            self.assertEqual(selected["mode"], "normal")
        self.assertEqual(len(list(store.glob("change-*"))), 3)

    def test_upgrade_preflight_reserves_space_for_old_aof_rewrite(self):
        self.start_with_modes()
        updates.public_entry_mode(self.config_path, "maintenance")
        store = self.state / modes.STATE_DIRECTORY
        history = set(store.iterdir())
        old_base = self.base / "redis-data" / "appendonly.aof"
        old_base.write_bytes(b"a" * 4096)
        before = len(self.runner.commands)
        with (
            patch.object(persistent_usage, "QUOTA_BYTES", 160 * 1024),
            patch.object(persistent_usage, "MODE_HISTORY_BYTES", 1),
            patch.object(redis_disk, "METADATA_KIB", 4),
            patch.object(redis_disk, "FILE_KIB", 32),
        ):
            report = updates.check_public_entry_storage(self.config_path)
            self.assertEqual(report["status"], "public_entry_storage_ready")
            self.assertTrue(report["compaction_on_exit"])
            old_base.write_bytes(b"a" * (64 * 1024))
            with self.assertRaisesRegex(
                updates.PublicEntryUpdateError,
                "public_entry_redis_disk_capacity",
            ):
                updates.check_public_entry_storage(self.config_path)
        self.assertEqual(len(self.runner.commands), before)
        self.assertEqual(set(store.iterdir()), history)
        self.assertEqual(old_base.stat().st_size, 64 * 1024)

    def test_upgrade_preflight_checks_next_bbolt_growth(self):
        self.start_with_modes()
        data = self.base / "antibot-data"
        with (
            (data / "anubis.bdb").open("wb") as database,
            patch.object(persistent_usage, "CHALLENGE_BYTES", 64 * 1024**2),
        ):
            database.truncate(48 * 1024**2 - os.sysconf("SC_PAGE_SIZE"))
            updates.check_public_entry_storage(self.config_path)
            database.truncate(48 * 1024**2 + 8192)
            with self.assertRaisesRegex(
                updates.PublicEntryUpdateError,
                "public_entry_challenge_disk_capacity",
            ):
                updates.check_public_entry_storage(self.config_path)

    def test_full_version_archive_preserves_the_running_entrance(self):
        self.start_with_modes()
        active = self.active()
        commands = len(self.runner.commands)
        with (
            patch.object(persistent_usage, "ENTRY_HISTORY_BYTES", 1),
            self.assertRaisesRegex(
                updates.PublicEntryUpdateError, "snapshot_capacity"
            ),
        ):
            self.invoke(updates.update_public_entry, NEW, NEW_FRONT)
        self.assertTrue(self.runner.entrance)
        self.assertEqual(self.active(), active)
        self.assertFalse((self.base / "pending.json").exists())
        self.assertFalse(
            any(
                operation in command
                for command in self.runner.commands[commands:]
                for operation in ("stop", "up")
            )
        )

    def test_mode_selector_sync_failure_restores_or_reports_unconfirmed(self):
        self.start_with_modes()
        previous = updates.public_entry_mode(self.config_path, "tightened")
        store = self.state / modes.STATE_DIRECTORY
        lock_path = self.state / ".public-entry-operation.lock"
        sync = os.fsync
        for fail_restore in (False, True):
            with self.subTest(fail_restore=fail_restore):
                selected_at_sync = []

                def fsync(fd):
                    if os.fstat(fd).st_ino == store.stat().st_ino:
                        with lock_path.open("rb") as lock:
                            with self.assertRaises(BlockingIOError):
                                fcntl.flock(
                                    lock, fcntl.LOCK_EX | fcntl.LOCK_NB
                                )
                        selected = os.readlink(store / "current")
                        if (
                            not selected_at_sync
                            or selected != selected_at_sync[-1]
                        ):
                            selected_at_sync.append(selected)
                            if (
                                len(selected_at_sync) == 2
                                or fail_restore
                                and len(selected_at_sync) == 3
                            ):
                                raise OSError(
                                    errno.EIO, "fixture sync failure"
                                )
                    sync(fd)

                reason = (
                    "public_entry_mode_state_unconfirmed"
                    if fail_restore
                    else "public_entry_mode_state_invalid"
                )
                with (
                    patch.object(modes.os, "fsync", side_effect=fsync),
                    self.assertRaisesRegex(modes.ModeError, f"^{reason}$"),
                ):
                    updates.public_entry_mode(self.config_path, "maintenance")
                self.assertEqual(len(selected_at_sync), 3)
                self.assertEqual(selected_at_sync[0], previous["change"])
                self.assertNotEqual(selected_at_sync[1], previous["change"])
                self.assertEqual(selected_at_sync[2], previous["change"])
                self.assertEqual(
                    updates.public_entry_mode(self.config_path, "status")[
                        "change"
                    ],
                    previous["change"],
                )

    def test_preparing_an_existing_entry_requires_a_missing_mode_restore(self):
        self.start_with_modes()
        previous = updates.public_entry_mode(self.config_path, "maintenance")
        store = self.state / modes.STATE_DIRECTORY
        (self.state / modes.ENABLED_MARKER).unlink()
        for path in (store / "current", store):
            with self.subTest(path=path.name):
                backup = self.state / "mode-backup"
                path.rename(backup)
                with self.assertRaisesRegex(
                    modes.ModeError, "^public_entry_mode_restore_required$"
                ):
                    host.prepare_public_entry(
                        self.config_path,
                        self.release_path,
                        OLD,
                        FRONT,
                        image_inspector=self.inspector,
                    )
                self.assertFalse(os.path.lexists(path))
                backup.rename(path)
                self.assertEqual(
                    updates.public_entry_mode(self.config_path, "status")[
                        "change"
                    ],
                    previous["change"],
                )

    def test_only_first_mode_preparation_can_initialize_a_missing_store(self):
        self.assertEqual(
            self.invoke(updates.bootstrap_public_entry)["status"],
            "public_entry_started",
        )
        self.base.rename(self.state / "legacy-archive")
        self.start_with_modes()
        self.assertEqual(modes.current_mode(self.state), "normal")
        self.base.rename(self.state / "mode-archive")
        store = self.state / modes.STATE_DIRECTORY
        store.rename(self.state / "mode-backup")
        with self.assertRaisesRegex(
            modes.ModeError, "^public_entry_mode_restore_required$"
        ):
            host.prepare_public_entry(
                self.config_path,
                self.release_path,
                OLD,
                FRONT,
                image_inspector=self.inspector,
            )
        self.assertFalse(store.exists())
        self.assertFalse(self.base.exists())

    def test_mode_history_records_only_approved_fields_and_real_uid(self):
        self.start_with_modes()
        store = self.state / modes.STATE_DIRECTORY
        previous = updates.public_entry_mode(self.config_path, "status")
        initial = store / previous["change"] / "record.json"
        legacy = json.loads(initial.read_text())
        self.assertEqual(legacy.pop("operator_uid"), os.getuid())
        legacy["schema_version"] = 1
        initial.write_text(json.dumps(legacy))
        with patch.object(modes.os, "getuid", return_value=12345):
            change = updates.public_entry_mode(self.config_path, "tightened")
        path = store / change["change"] / "record.json"
        record = json.loads(path.read_text())
        self.assertEqual(
            set(record),
            {
                "schema_version",
                "change",
                "time",
                "mode",
                "previous_mode",
                "previous_change",
                "operator_uid",
            },
        )
        self.assertEqual(record["operator_uid"], 12345)
        self.assertEqual(record["previous_change"], previous["change"])
        path.write_text(json.dumps({**record, "extra": "fixture"}))
        with self.assertRaisesRegex(
            modes.ModeError, "^public_entry_mode_state_invalid$"
        ):
            updates.public_entry_mode(self.config_path, "status")

    def use_native_profile(self):
        raw = json.loads(self.config_path.read_text())
        raw["native_gateway_subnet"] = "192.168.50.0/29"
        ca, generation = self.root / "ca", self.root / "tls"
        tls.create_ca(ca)
        tls.issue_generation(ca, generation, tls.NATIVE_PEERS)
        raw["native_gateway_tls"] = str(generation)
        self.config_path.write_text(json.dumps(raw))
        return raw

    def native_options(self):
        return {
            "runner": self.runner,
            "image_inspector": lambda _: self.fail(
                "native entry owns no images"
            ),
            "smoke_probe": self.smoke,
        }

    def start_native(self, **options):
        return updates.bootstrap_public_entry(
            self.config_path,
            None,
            None,
            None,
            **self.native_options(),
            **options,
        )

    def seal_difficulty_two(self, start):
        assets = self.root / "old-antibot"
        shutil.copytree(antibot.ASSET_ROOT, assets)
        policy = assets / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "bots": [
                        {
                            "name": "browser-access",
                            "path_regex": ".*",
                            "action": "CHALLENGE",
                            "challenge": {
                                "algorithm": "fast",
                                "difficulty": 2,
                            },
                        }
                    ],
                }
            )
        )
        with patch.object(antibot, "ASSET_ROOT", assets):
            start()

    def assert_stale_policy_refused(self, command, start):
        before = self.active()
        count = len(self.runner.commands)
        with self.assertRaisesRegex(
            updates.PublicEntryUpdateError, "^public_entry_profile_stale$"
        ) as caught:
            start()
        report = cli._failure_report(caught.exception, command)
        self.assertEqual(report["error_code"], "public_entry_profile_stale")
        self.assertIn("prepare-public-entry", report["remediation"])
        self.assertIn("restart", report["remediation"])
        self.assertEqual(self.runner.commands[count:], [])
        self.assertEqual(self.active(), before)
        self.assertFalse((self.base / "pending.json").exists())

    def test_standalone_update_refuses_a_sealed_difficulty_two(self):
        self.seal_difficulty_two(
            lambda: self.invoke(updates.bootstrap_public_entry)
        )
        self.assert_stale_policy_refused(
            "update-public-entry",
            lambda: self.invoke(updates.update_public_entry, NEW, NEW_FRONT),
        )
        self.assert_stale_policy_refused(
            "update-public-entry",
            lambda: self.invoke(updates.update_public_entry),
        )

    def test_native_start_refuses_a_sealed_difficulty_two(self):
        self.use_native_profile()
        self.seal_difficulty_two(self.start_native)
        self.assert_stale_policy_refused("up-public-entry", self.start_native)

    def test_gateway_route_check_accepts_matching_active_and_prepared_seals(
        self,
    ):
        self.use_native_profile()
        entry = SimpleNamespace(
            config_file=self.config_path, state_root=self.state
        )
        source = updates.public_entry.ROOT
        updates.verify_route_profile(entry, source)
        host.prepare_public_entry(self.config_path, None, None, None)
        updates.verify_route_profile(entry, source)
        self.start_native()
        updates.verify_route_profile(entry, source)

    def test_gateway_route_check_refuses_drift_from_target_checkout(self):
        self.use_native_profile()
        self.start_native()
        entry = SimpleNamespace(
            config_file=self.config_path, state_root=self.state
        )
        source = updates.public_entry.ROOT
        target = self.root / "target"
        shutil.copytree(
            source / "search",
            target / "search",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        shutil.copytree(source / "deploy/config", target / "deploy/config")
        shutil.copytree(source / "deploy/edge-tls", target / "deploy/edge-tls")
        profile = (
            target / "search/operations/deployment/public_entry/profile.py"
        )
        template = (
            target / "deploy/config/public-entry/antibot/nginx.conf.template"
        )
        controller = template.with_name("abuse-control.js")
        plugin = target / "deploy/config/public-entry/abuse.lua"
        for path, line, added in (
            (controller, "const BLOCK_MS", "// Verify controller drift."),
            (plugin, "return _M", "-- Verify plugin drift."),
            (
                profile,
                '    route("public-help", "/help", ["GET", "HEAD"])',
                '    route("new-route", "/new-route", ["GET"])',
            ),
            (
                template,
                "        ~^POST:/api/(?:session|turn|overview|interactions)$"
                " @search;",
                "        ~^POST:/api/new-route$ @search;",
            ),
        ):
            with self.subTest(asset=path.name):
                original = path.read_text()
                self.assertIn(line, original)
                path.write_text(original.replace(line, f"{line}\n{added}", 1))
                with self.assertRaisesRegex(
                    updates.PublicEntryUpdateError,
                    "^public_entry_profile_stale$",
                ) as caught:
                    updates.verify_route_profile(entry, target)
                report = cli._failure_report(
                    caught.exception, "prepare-gateway"
                )
                self.assertEqual(
                    report["error_code"], "public_entry_profile_stale"
                )
                self.assertIn("prepare-public-entry", report["remediation"])
                path.write_text(original)

        policy = target / "deploy/config/public-entry/antibot/policy.json"
        content = json.loads(policy.read_text())
        content["thresholds"][-1]["challenge"]["difficulty"] = 2
        policy.write_text(json.dumps(content))
        with self.assertRaisesRegex(
            updates.PublicEntryUpdateError, "^public_entry_profile_stale$"
        ):
            updates.verify_route_profile(entry, target)
        self.assert_older_cli_refuses_target_policy(entry, target)

    def assert_older_cli_refuses_target_policy(self, entry, target):
        errors = StringIO()
        with (
            patch.object(
                updates, "ROUTE_ASSETS", ("apisix.yaml", "antibot-nginx.conf")
            ),
            patch.object(
                product_config,
                "load_config",
                return_value=SimpleNamespace(native_public_entry=entry),
            ),
            patch.object(lifecycle, "revision"),
            patch.object(
                lifecycle, "_runtime_state", return_value=nullcontext()
            ),
            patch.object(
                lifecycle,
                "_track_source_step",
                side_effect=AssertionError("stale seal reached preparation"),
            ),
            redirect_stderr(errors),
        ):
            status = cli.main(
                [
                    "--config",
                    str(self.root / "product.json"),
                    "prepare-gateway",
                    "--target-source",
                    str(target),
                ]
            )
        self.assertEqual(status, 1)
        report = json.loads(errors.getvalue())
        self.assertEqual(report["error_code"], "public_entry_profile_stale")
        self.assertIn("prepare-public-entry", report["remediation"])

    def test_live_same_host_public_web_blocks_before_preparation(self):
        self.use_native_profile()
        self.runner.legacy = {
            "Id": "a" * 64,
            "State": {"Running": True},
            "Networks": {self.release["name"] + "_website": {}},
        }
        with self.assertRaisesRegex(
            updates.preflight.PublicEntryPreflightError,
            "^public_entry_backend_legacy_entry_running$",
        ):
            self.start_native(reuse_stopped_state=True)
        self.assertFalse(self.base.exists())
        self.backend.assert_not_called()

    def test_native_migration_explicitly_reuses_retired_state(self):
        raw = self.use_native_profile()
        host.prepare_public_entry(self.config_path, None, None, None)
        legacy, _ = updates._base(self.base)
        roles = ("public-entry", "quota-redis", "public-edge", "antibot")
        rows = {}
        for index, role in enumerate(roles, 1):
            legacy["services"][role]["logging"] = (
                {"driver": "none"}
                if role == "antibot"
                else {
                    "driver": "json-file",
                    "options": {"max-size": "5m", "max-file": "2"},
                }
            )
            identifier = f"{index:064x}"
            rows[identifier] = dict(
                id=identifier,
                role=role,
                project="depositar-ai-public-entry",
                logging=(
                    {"Type": "none", "Config": {}}
                    if role == "antibot"
                    else {
                        "Type": "json-file",
                        "Config": {"max-size": "5m", "max-file": "2"},
                    }
                ),
            )

        def inspect(argv, **_kwargs):
            output = (
                rows
                if argv[1] == "compose"
                else map(json.dumps, rows.values())
            )
            return subprocess.CompletedProcess(
                argv, 0, "\n".join(output).encode(), b""
            )

        target = dict(
            compose=legacy, compose_file=str(self.base / "compose.json")
        )
        with patch.object(diagnostics, "service_rows", PARSE_SERVICE_ROWS):
            updates._verify_runtime_logging(target, inspect)
            rows[f"{1:064x}"]["project"] = "unrelated-entry"
            with self.assertRaisesRegex(ValueError, "logging_policy_changed"):
                updates._verify_runtime_logging(target, inspect)
        filenames = [self.base / "redis-data" / "quota.fixture"]
        if raw.get("antibot_enabled"):
            filenames.append(self.base / "antibot-data" / "requests.fixture")
        for marker in filenames:
            marker.write_bytes(b"preserved")
        with self.assertRaisesRegex(
            updates.PublicEntryUpdateError,
            "^public_entry_runtime_changed$",
        ):
            self.start_native()
        started = self.start_native(reuse_stopped_state=True)
        self.assertEqual(started["status"], "public_entry_started")
        self.assertEqual(
            [marker.read_bytes() for marker in filenames],
            [b"preserved"] * len(filenames),
        )

    def test_standalone_notice_reseal_can_reuse_stopped_state(self):
        host.prepare_public_entry(
            self.config_path,
            self.release_path,
            OLD,
            FRONT,
            image_inspector=self.inspector,
        )
        markers = [
            self.base / name
            for name in (
                "redis-data/quota.fixture",
                "antibot-data/requests.fixture",
            )
        ]
        for marker in markers:
            marker.write_bytes(b"preserved")
        with self.assertRaisesRegex(
            ValueError, "public_entry_runtime_changed$"
        ):
            self.invoke(updates.bootstrap_public_entry)
        started = self.invoke(
            updates.bootstrap_public_entry, reuse_stopped_state=True
        )
        self.assertEqual(started["status"], "public_entry_started")
        self.assertEqual(
            [marker.read_bytes() for marker in markers],
            [b"preserved", b"preserved"],
        )

    def test_rollback_reseals_internal_only_native_entry_before_starting(self):
        raw = self.use_native_profile()
        render = updates.public_entry.render_public_entry

        def legacy_render(config, **kwargs):
            plan = render(config, **kwargs)
            compose = plan["compose"]
            del compose["services"]["public-edge"]["networks"][INGRESS]
            del compose["networks"][INGRESS]
            return plan

        with (
            patch.object(
                updates.public_entry, "render_public_entry", legacy_render
            ),
            patch.object(updates, "_verify_publishing_bridge"),
        ):
            legacy = self.start_native()
        markers = ("redis-data/quota.fixture", "antibot-data/requests.fixture")
        for marker in markers:
            (self.base / marker).write_bytes(b"retained")
        updates._write(
            self.base,
            "pending.json",
            {
                "schema_version": 1,
                "candidate": "e" * 64,
                "previous": legacy["generation"],
            },
        )
        self.runner.commands.clear()
        with self.assertRaisesRegex(
            updates.PublicEntryUpdateError, "^public_entry_profile_changed$"
        ):
            updates.rollback_public_entry(
                self.config_path, **self.native_options()
            )
        self.assertEqual(self.runner.commands, [])

        archive = self.root / "prior-entry"
        self.base.rename(archive)
        host.prepare_public_entry(self.config_path, None, None, None)
        for directory in ("redis-data", "antibot-data"):
            shutil.copytree(
                archive / directory, self.base / directory, dirs_exist_ok=True
            )
        restored = self.start_native(reuse_stopped_state=True)
        self.assertNotEqual(restored["generation"], legacy["generation"])
        selected = json.loads(Path(restored["compose_file"]).read_text())
        self.assertEqual(
            selected["x-depositar-plan"]["native_gateway"]["subnet"],
            raw["native_gateway_subnet"],
        )
        self.assertEqual(
            selected["networks"][INGRESS]["ipam"]["config"],
            [{"subnet": "10.253.250.64/28"}],
        )
        self.assertTrue(
            all(
                argv[argv.index("-f") + 1] == restored["compose_file"]
                for argv in self.runner.commands
                if "up" in argv
            )
        )
        self.assertTrue(self.runner.entrance)
        for marker in markers:
            self.assertEqual((self.base / marker).read_bytes(), b"retained")

    def publishing_bridge(self):
        project = updates.public_entry.PROJECT
        return {
            "name": f"{project}_{INGRESS}",
            "driver": "bridge",
            "scope": "local",
            "internal": False,
            "project": project,
            "role": INGRESS,
            "ipam": [
                {"Subnet": "10.253.250.64/28", "Gateway": "10.253.250.65"}
            ],
        }

    def test_existing_docker_network_overlap_refuses_to_stop_entry(self):
        self.use_native_profile()
        own = self.publishing_bridge()
        for row in (
            {
                **own,
                "name": "another-project",
                "ipam": [{"Subnet": "10.253.250.0/24"}],
            },
            {**own, "project": "another-project"},
            {**own, "ipam": [{"Subnet": "10.253.250.80/28"}]},
        ):
            with self.subTest(row=row):
                self.runner.networks = [row]
                with self.assertRaisesRegex(
                    updates.preflight.PublicEntryPreflightError,
                    "^public_entry_backend_ingress_subnet_conflict$",
                ):
                    self.start_native()
                self.assertFalse((self.base / "pending.json").exists())
                self.assertFalse(
                    any(
                        "stop" in argv or "up" in argv
                        for argv in self.runner.commands
                    )
                )
        self.runner.networks = [
            own,
            {
                **own,
                "name": "another-project",
                "ipam": [{"Subnet": "10.253.250.80/28"}],
            },
        ]
        self.assertEqual(self.start_native()["status"], "public_entry_started")
        (excluded,) = self.routes.call_args.args
        self.assertEqual(
            [bridge.identifier for bridge in excluded], ["0" * 64]
        )

    def test_static_route_on_the_existing_bridge_blocks_entry_start(self):
        self.use_native_profile()
        self.runner.networks = [self.publishing_bridge()]
        self.routes.side_effect = self.read_host_routes
        connected = {
            "dev": "br-" + "0" * 12,
            "dst": "10.253.250.64/28",
            "protocol": "kernel",
            "scope": "link",
            "prefsrc": "10.253.250.65",
        }
        static = {
            **connected,
            "dst": "10.253.250.70/32",
            "protocol": "static",
            "gateway": "10.253.250.66",
        }
        routes = subprocess.CompletedProcess(
            [], 0, stdout=json.dumps([connected, static]).encode()
        )
        route_command = SimpleNamespace(
            run=lambda *args, **kwargs: routes,
            DEVNULL=subprocess.DEVNULL,
            SubprocessError=subprocess.SubprocessError,
        )
        with (
            patch.object(network_pool, "subprocess", route_command),
            self.assertRaisesRegex(
                updates.preflight.PublicEntryPreflightError,
                "^public_entry_backend_ingress_subnet_conflict$",
            ),
        ):
            self.start_native()
        self.assertFalse(
            any(
                "stop" in argv or "up" in argv for argv in self.runner.commands
            )
        )

    def test_duplicate_docker_inventory_keys_refuse_entry_start(self):
        self.use_native_profile()
        inspect = self.runner.inspect_networks

        def duplicate(argv):
            result = inspect(argv)
            if argv[1:3] == ["network", "inspect"]:
                result.stdout = b'{"name":"duplicate",' + result.stdout[1:]
            return result

        own = self.publishing_bridge()
        for row in (
            own,
            {
                **own,
                "name": "fixture-foreign",
                "ipam": [{"Subnet": "10.253.250.80/28"}],
            },
        ):
            self.runner.networks = [row]
            with (
                self.subTest(network=row["name"]),
                patch.object(
                    self.runner, "inspect_networks", side_effect=duplicate
                ),
                self.assertRaisesRegex(
                    updates.preflight.PublicEntryPreflightError,
                    "^public_entry_backend_inspection_failed$",
                ),
            ):
                self.start_native()
            self.assertFalse((self.base / "pending.json").exists())

    def test_prepared_ingress_must_match_the_configured_reservation(self):
        self.use_native_profile()
        host.prepare_public_entry(
            self.config_path,
            None,
            None,
            None,
            sealed_ingress="10.253.250.80/28",
        )

        with self.assertRaisesRegex(
            updates.PublicEntryUpdateError, "^public_entry_profile_changed$"
        ):
            self.start_native()

        self.assertFalse((self.base / "pending.json").exists())
        self.assertFalse(self.runner.entrance)

    def test_sealed_publishing_bridge_restarts_and_rolls_back(self):
        self.use_native_profile()
        legacy_subnet = "10.253.250.64/28"
        host.prepare_public_entry(
            self.config_path, None, None, None, sealed_ingress=legacy_subnet
        )
        with patch.object(
            updates.public_entry,
            "render_public_entry",
            wraps=updates.public_entry.render_public_entry,
        ) as render:
            archived = self.start_native()
            render.assert_called_once()
            self.assertEqual(
                render.call_args.kwargs["sealed_ingress"], legacy_subnet
            )
        self.runner.networks = [self.publishing_bridge()]
        generation = archived["generation"]
        compose_path = Path(archived["compose_file"])
        archived_compose = compose_path.read_bytes()

        with (
            patch.object(host, "prepare_public_entry") as prepare,
            patch.object(
                updates.public_entry,
                "render_public_entry",
                wraps=updates.public_entry.render_public_entry,
            ) as render,
        ):
            restarted = self.start_native()
            updates._write(
                self.base,
                "pending.json",
                {
                    "schema_version": 1,
                    "candidate": "e" * 64,
                    "previous": generation,
                },
            )
            rolled_back = updates.rollback_public_entry(
                self.config_path, **self.native_options()
            )
            prepare.assert_not_called()
            render.assert_called_once()
            self.assertEqual(
                render.call_args.kwargs["sealed_ingress"], legacy_subnet
            )
        self.assertEqual(restarted["status"], "public_entry_started")
        self.assertEqual(rolled_back["status"], "public_entry_rolled_back")
        for result in (restarted, rolled_back):
            self.assertEqual(result["generation"], generation)
            self.assertEqual(result["compose_file"], str(compose_path))
        self.assertEqual(compose_path.read_bytes(), archived_compose)
        self.assertEqual(
            json.loads(archived_compose)["networks"][INGRESS]["ipam"],
            {"config": [{"subnet": legacy_subnet}]},
        )

    def test_host_route_overlap_refuses_before_stopping_the_entry(self):
        self.use_native_profile()
        self.routes.return_value = [IPv4Network("10.253.250.64/28")]
        with self.assertRaisesRegex(
            updates.preflight.PublicEntryPreflightError,
            "^public_entry_backend_ingress_subnet_conflict$",
        ):
            self.start_native()
        self.assertFalse((self.base / "pending.json").exists())
        self.assertFalse(
            any(
                "stop" in argv or "up" in argv for argv in self.runner.commands
            )
        )

    def test_native_entrance_neither_starts_nor_pins_a_website(self):
        raw = self.use_native_profile()
        common = self.native_options()
        started = updates.bootstrap_public_entry(
            self.config_path, None, None, None, **common
        )
        self.assertEqual(started["status"], "public_entry_started")
        first = self.active()
        self.assertIsNone(first["web_image"])
        self.assertIsNone(first["web_nginx_image"])
        self.assertIsNone(first["revision"])
        profile = self.backend.call_args.args[0]
        health = profile["services"]["public-entry"]["healthcheck"]["test"]
        self.assertIn("/dev/tcp/public-edge/8080", health[-1])
        self.assertIn("GET /healthz HTTP/1.1", health[-1])
        expected = {"public-entry", "quota-redis"}
        if raw.get("antibot_enabled"):
            expected |= {"public-edge", "antibot"}
        self.assertEqual(set(profile["services"]), expected)
        routes = (self.base / "apisix.yaml").read_text().removesuffix("#END\n")
        for route in json.loads(routes)["routes"]:
            self.assertEqual(
                route["upstream"]["nodes"], {"192.168.50.2:8081": 1}
            )
        self.assertEqual(
            updates.update_public_entry(
                self.config_path, None, None, None, **common
            )["status"],
            "public_entry_unchanged",
        )
        self.assertEqual(self.active(), first)
        self.assertEqual(self.runner.redis_starts, 1)
        self.assertIsNone(self.runner.images)

    def test_pair_update_and_rollback_keep_redis_and_private_backend(
        self,
    ):
        started = self.invoke(updates.bootstrap_public_entry)
        self.assertEqual(started["status"], "public_entry_started")
        self.assertEqual(self.runner.redis_starts, 1)
        baseline = self.release_path.read_bytes()
        notice = self.root / site_notice.DIRECTORY / site_notice.FILENAME
        notice.write_text("{}")
        notice.chmod(0o600)
        count = len(self.runner.commands)
        updated = self.invoke(updates.update_public_entry, NEW, NEW_FRONT)
        self.assertEqual(updated["status"], "public_entry_updated")
        self.assertEqual(
            (updated["web_image"], updated["web_nginx_image"]),
            (NEW, NEW_FRONT),
        )
        self.assertEqual(updated["previous_generation"], started["generation"])
        self.assertEqual(self.runner.images, (NEW, NEW_FRONT))
        for command in self.runner.commands[count:]:
            self.assertNotIn("quota-redis", command)
            self.assertNotIn("down", command)
            self.assertNotIn("--remove-orphans", command)
        rolled = self.invoke(updates.rollback_public_entry)
        self.assertEqual(rolled["status"], "public_entry_rolled_back")
        self.assertEqual(self.runner.images, (OLD, FRONT))
        self.assertEqual(self.runner.redis_starts, 1)
        self.assertEqual(self.release_path.read_bytes(), baseline)
        self.assertGreaterEqual(self.backend.call_count, 6)

    def test_failed_candidate_closes_entrance_and_waits_for_manual_rollback(
        self,
    ):
        self.invoke(updates.bootstrap_public_entry)
        original = self.active()
        self.runner.fail_image = NEW_FRONT
        failed = self.invoke(updates.update_public_entry, NEW, NEW_FRONT)
        self.assertEqual(failed["status"], "deployment_failed")
        self.assertFalse(self.runner.entrance)
        self.assertEqual(self.active(), original)
        self.assertTrue((self.base / "pending.json").exists())
        self.assertEqual(self.runner.images, (NEW, NEW_FRONT))
        with self.assertRaisesRegex(ValueError, "pending_operation"):
            self.invoke(updates.update_public_entry, NEW, NEW_FRONT)
        self.runner.fail_image = None
        rolled = self.invoke(updates.rollback_public_entry)
        self.assertEqual(rolled["status"], "public_entry_rolled_back")
        self.assertEqual(self.runner.images, (OLD, FRONT))
        self.assertFalse((self.base / "pending.json").exists())

    def test_partial_interruption_keeps_a_durable_rollback_target(self):
        self.invoke(updates.bootstrap_public_entry)
        original = self.active()

        def interrupted(_config):
            raise KeyboardInterrupt

        self.smoke = interrupted
        with self.assertRaises(KeyboardInterrupt):
            self.invoke(updates.update_public_entry, NEW, NEW_FRONT)
        self.assertFalse(self.runner.entrance)
        pending = json.loads((self.base / "pending.json").read_text())
        self.assertEqual(pending["previous"], original["generation"])
        self.smoke = lambda _config: None
        self.assertEqual(
            self.invoke(updates.rollback_public_entry)["status"],
            "public_entry_rolled_back",
        )
        self.assertEqual(self.runner.images, (OLD, FRONT))

    def pending_cleanup_failure(self, error, *, after_unlink=False):
        initial = self.invoke(updates.bootstrap_public_entry)
        original_remove = updates._remove

        def fail_remove(root, name):
            if after_unlink:
                original_remove(root, name)
            raise error

        with patch.object(updates, "_remove", side_effect=fail_remove):
            if isinstance(error, KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    self.invoke(updates.update_public_entry, NEW, NEW_FRONT)
            else:
                failed = self.invoke(
                    updates.update_public_entry, NEW, NEW_FRONT
                )
                self.assertEqual(failed["status"], "deployment_failed")
        self.assertFalse(self.runner.entrance)
        self.assertEqual(self.active()["web_image"], NEW)
        self.assertEqual(
            self.active()["previous_generation"], initial["generation"]
        )
        self.assertEqual(
            (self.base / "pending.json").exists(), not after_unlink
        )
        if not after_unlink:
            pending = json.loads((self.base / "pending.json").read_text())
            self.assertEqual(pending["candidate"], self.active()["generation"])
            self.assertEqual(pending["previous"], initial["generation"])
        count = len(self.runner.commands)
        rolled = self.invoke(updates.rollback_public_entry)
        self.assertEqual(rolled["status"], "public_entry_rolled_back")
        self.assertEqual(self.runner.images, (OLD, FRONT))
        self.assertEqual(self.runner.redis_starts, 1)
        self.assertFalse((self.base / "pending.json").exists())
        self.assertTrue(self.runner.entrance)
        self.assertFalse(
            any(
                "quota-redis" in command
                for command in self.runner.commands[count:]
            )
        )

    def test_pending_unlink_failure_after_active_publication_can_roll_back(
        self,
    ):
        self.pending_cleanup_failure(OSError("unlink failed"))

    def test_pending_fsync_failure_after_unlink_can_roll_back(self):
        self.pending_cleanup_failure(
            OSError("fsync failed"), after_unlink=True
        )

    def test_interruption_after_active_publication_can_roll_back(self):
        self.pending_cleanup_failure(KeyboardInterrupt())

    def test_inconsistent_active_and_pending_generations_refuse_rollback(self):
        initial = self.invoke(updates.bootstrap_public_entry)
        for candidate in (initial["generation"], "f" * 64):
            pending = {
                "schema_version": 1,
                "candidate": candidate,
                "previous": "e" * 64,
            }
            updates._write(self.base, "pending.json", pending)
            count = len(self.runner.commands)
            with (
                self.subTest(candidate=candidate),
                self.assertRaisesRegex(ValueError, "snapshot_invalid"),
            ):
                self.invoke(updates.rollback_public_entry)
            self.assertEqual(self.runner.commands[count:], [])
            self.assertEqual(
                self.active()["generation"], initial["generation"]
            )

    def bootstrap_cleanup_failure(self, error, *, after_unlink=False):
        original_remove = updates._remove

        def fail_remove(root, name):
            if after_unlink:
                original_remove(root, name)
            raise error

        with patch.object(updates, "_remove", side_effect=fail_remove):
            if isinstance(error, KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    self.invoke(updates.bootstrap_public_entry)
            else:
                failed = self.invoke(updates.bootstrap_public_entry)
                self.assertEqual(failed["status"], "deployment_failed")
        self.assertFalse(self.runner.entrance)
        self.assertIsNone(self.active()["previous_generation"])
        self.assertEqual(
            (self.base / "pending.json").exists(), not after_unlink
        )
        sentinel = self.base / "redis-data/quotas"
        sentinel.write_text("keep")
        count = len(self.runner.commands)
        with self.assertRaisesRegex(ValueError, "profile_changed"):
            self.invoke(updates.bootstrap_public_entry, NEW, NEW_FRONT)
        self.assertEqual(self.runner.commands[count:], [])
        resumed = self.invoke(updates.bootstrap_public_entry)
        self.assertEqual(resumed["status"], "public_entry_started")
        self.assertEqual(self.runner.images, (OLD, FRONT))
        self.assertTrue(self.runner.entrance)
        self.assertIsNone(self.active()["previous_generation"])
        self.assertFalse((self.base / "pending.json").exists())
        self.assertEqual(sentinel.read_text(), "keep")
        redis_commands = [
            call
            for call in self.runner.commands
            if call[-1] == "quota-redis" and "up" in call
        ]
        self.assertEqual(len(redis_commands), 2)
        self.assertTrue(
            all("--no-recreate" in call for call in redis_commands)
        )

    def test_bootstrap_pending_unlink_failure_can_retry_the_same_pair(self):
        self.bootstrap_cleanup_failure(OSError("unlink failed"))

    def test_bootstrap_pending_fsync_failure_can_retry_the_same_pair(self):
        self.bootstrap_cleanup_failure(
            OSError("fsync failed"), after_unlink=True
        )

    def test_bootstrap_interruption_after_active_write_can_retry_the_same_pair(
        self,
    ):
        self.bootstrap_cleanup_failure(KeyboardInterrupt())

    def test_bootstrap_refuses_unrelated_active_pending_generations(self):
        initial = self.invoke(updates.bootstrap_public_entry)
        updates._write(
            self.base,
            "pending.json",
            {
                "schema_version": 1,
                "candidate": "f" * 64,
                "previous": None,
            },
        )
        count = len(self.runner.commands)
        with self.assertRaisesRegex(ValueError, "pending_operation"):
            self.invoke(updates.bootstrap_public_entry)
        self.assertEqual(self.runner.commands[count:], [])
        self.assertEqual(self.active()["generation"], initial["generation"])

    def test_same_revision_pair_is_required_before_mutation(self):
        with self.assertRaisesRegex(ValueError, "frontend_image_invalid"):
            self.invoke(updates.bootstrap_public_entry, OLD, NEW_FRONT)
        self.assertEqual(self.runner.commands, [])

    def test_unhealthy_private_backend_prevents_cpu_mutation(self):
        self.backend.side_effect = ValueError("backend_unhealthy")
        with self.assertRaisesRegex(ValueError, "backend_unhealthy"):
            self.invoke(updates.bootstrap_public_entry)
        self.assertFalse(any("up" in call for call in self.runner.commands))

    def reject_legacy_api(self):
        _profile, _release, network, api = preflight_fixture.fixture()
        api["Image"] = self.release["services"]["conversation-api"]["image"]
        api["Mounts"][0]["Source"] = str(self.key)
        api["Labels"][host.CONVERSATION_CAPABILITY] = "2"
        metadata = preflight_fixture.MetadataRunner(network, [api])
        self.backend.side_effect = lambda bound, **_options: (
            updates.preflight.verify_private_backend(
                bound, self.release, runner=metadata
            )
        )

    def test_local_legacy_api_prevents_first_container_mutation(self):
        self.reject_legacy_api()
        with self.assertRaisesRegex(
            updates.preflight.PublicEntryPreflightError, "contract_changed$"
        ):
            self.invoke(updates.bootstrap_public_entry)
        self.assertFalse(
            any(
                operation in command
                for command in self.runner.commands
                for operation in ("up", "stop", "start", "down", "rm")
            )
        )
        self.assertFalse((self.base / "pending.json").exists())

    def test_local_legacy_api_blocks_update_and_rollback_before_mutation(self):
        self.invoke(updates.bootstrap_public_entry)
        self.invoke(updates.update_public_entry, NEW, NEW_FRONT)
        self.reject_legacy_api()
        count = len(self.runner.commands)
        for action in (
            updates.update_public_entry,
            updates.rollback_public_entry,
        ):
            with (
                self.subTest(action=action.__name__),
                self.assertRaisesRegex(
                    updates.preflight.PublicEntryPreflightError,
                    "contract_changed$",
                ),
            ):
                self.invoke(action)
        self.assertEqual(self.runner.commands[count:], [])
        self.assertTrue(self.runner.entrance)

    def test_legacy_bff_snapshot_blocks_update_and_rollback_before_mutation(
        self,
    ):
        self.invoke(updates.bootstrap_public_entry)
        self.invoke(updates.update_public_entry, NEW, NEW_FRONT)
        original = self.inspector

        def old_contract(image):
            proof = original(image)
            if image in (OLD, NEW):
                proof["Labels"][host.CONVERSATION_CAPABILITY] = "2"
            return proof

        self.inspector = old_contract
        count = len(self.runner.commands)
        for action in (
            updates.update_public_entry,
            updates.rollback_public_entry,
        ):
            with (
                self.subTest(action=action.__name__),
                self.assertRaisesRegex(ValueError, "profile_changed$"),
            ):
                self.invoke(action)
        self.assertEqual(self.runner.commands[count:], [])

    def test_unchanged_pair_does_not_recreate_services(self):
        self.invoke(updates.bootstrap_public_entry)
        count = len(self.runner.commands)
        result = self.invoke(updates.update_public_entry)
        self.assertEqual(result["status"], "public_entry_unchanged")
        self.assertEqual(self.runner.commands[count:], [])

    def test_secret_or_configuration_drift_rejects_update(self):
        self.invoke(updates.bootstrap_public_entry)
        self.key.write_text("8" * 64)
        count = len(self.runner.commands)
        with self.assertRaisesRegex(ValueError, "material_changed"):
            self.invoke(updates.update_public_entry, NEW, NEW_FRONT)
        self.assertEqual(self.runner.commands[count:], [])

    def test_rollback_requires_a_recorded_previous_version(self):
        self.invoke(updates.bootstrap_public_entry)
        with self.assertRaisesRegex(ValueError, "no_previous_version"):
            self.invoke(updates.rollback_public_entry)

    def test_operations_cannot_run_concurrently(self):
        descriptor = os.open(
            self.state / ".public-entry-operation.lock",
            os.O_CREAT | os.O_RDWR,
            0o600,
        )
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with self.assertRaisesRegex(ValueError, "operation_locked"):
            self.invoke(updates.bootstrap_public_entry)
        self.assertEqual(self.runner.commands, [])

    def test_smoke_failure_never_reports_a_successful_release(self):
        self.smoke = lambda _config: (_ for _ in ()).throw(
            ValueError("unhealthy")
        )
        result = self.invoke(updates.bootstrap_public_entry)
        self.assertEqual(result["status"], "deployment_failed")
        self.assertFalse(self.runner.entrance)
        self.assertFalse((self.base / "active.json").exists())
        self.assertTrue((self.base / "pending.json").exists())

    def test_first_boot_retries_only_same_sealed_pair_without_redis_reset(
        self,
    ):
        self.runner.fail_image = FRONT
        self.assertEqual(
            self.invoke(updates.bootstrap_public_entry)["status"],
            "deployment_failed",
        )
        sentinel = self.base / "redis-data/keep-existing-quotas"
        sentinel.write_text("keep")
        count = len(self.runner.commands)
        with self.assertRaisesRegex(ValueError, "profile_changed"):
            self.invoke(updates.bootstrap_public_entry, NEW, NEW_FRONT)
        self.assertEqual(self.runner.commands[count:], [])
        self.runner.fail_image = None
        self.assertEqual(
            self.invoke(updates.bootstrap_public_entry)["status"],
            "public_entry_started",
        )
        self.assertEqual(sentinel.read_text(), "keep")
        redis_commands = [
            call
            for call in self.runner.commands
            if call[-1] == "quota-redis" and "up" in call
        ]
        self.assertEqual(len(redis_commands), 2)
        self.assertTrue(
            all("--no-recreate" in call for call in redis_commands)
        )

    def test_loopback_smoke_verifies_home_and_bundled_assets_without_redirects(
        self,
    ):
        config = SimpleNamespace(
            loopback_port=18084,
            public_origin="https://public.example.org:9443",
        )

        def response(body, mime):
            return SimpleNamespace(
                status=200,
                read=lambda limit: body[:limit],
                getheader=lambda name, default=None: {
                    "Content-Type": mime,
                    "Content-Length": str(len(body)),
                }.get(name, default),
                close=lambda: None,
            )

        replies = [
            response(b'{"status":"ok"}', "application/json"),
            response(
                b'<div id="root"></div>'
                b'<script src="/assets/index-test.js"></script>'
                b'<link href="/assets/index-test.css">',
                "text/html",
            ),
            response(b"body{}", "text/css"),
            response(b" " * 300_000, "application/javascript"),
        ]
        with patch.object(updates.http.client, "HTTPConnection") as factory:
            connection = factory.return_value
            connection.getresponse.side_effect = replies
            updates._smoke(config)
            self.assertEqual(
                [call.args[1] for call in connection.request.call_args_list],
                [
                    "/healthz",
                    "/",
                    "/assets/index-test.css",
                    "/assets/index-test.js",
                ],
            )
            self.assertTrue(
                all(
                    call.kwargs["headers"]["Host"] == "public.example.org:9443"
                    for call in connection.request.call_args_list
                )
            )
            self.assertEqual(connection.close.call_count, 4)
        with patch.object(updates.http.client, "HTTPConnection") as factory:
            factory.return_value.getresponse.return_value = SimpleNamespace(
                status=302, close=lambda: None
            )
            with self.assertRaisesRegex(ValueError, "http_acceptance_failed"):
                updates._smoke(config)
            self.assertEqual(factory.return_value.request.call_count, 1)


class ReadinessFailureTests(unittest.TestCase):
    def test_maintenance_asset_probe_rejects_incomplete_responses(self):
        target = {"compose_file": "fixture/compose.json"}
        for header, body in (
            (b"Content-Length: 100", b"x"),
            (b"Transfer-Encoding: chunked", b"1\r\nx\r\n"),
            (b"Content-Length: invalid", b"x"),
        ):
            with self.subTest(header=header):
                wire = (
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/javascript\r\n"
                    + header
                    + b"\r\n\r\n"
                    + body
                )
                with self.assertRaises(diagnostics.ReadinessError) as caught:
                    updates._internal_check(
                        target,
                        lambda *_args, **_kwargs: SimpleNamespace(stdout=wire),
                        "public.test",
                        "/assets/app.js",
                        "js",
                    )
                self.assertEqual(
                    caught.exception.details(),
                    {
                        "probe": "js",
                        "check": "asset_incomplete",
                        "http_status": 200,
                    },
                )

    def test_asset_probe_enforces_the_body_limit_with_or_without_length(self):
        for headers in ({}, {"Content-Length": "5"}):
            with (
                self.subTest(headers=headers),
                patch.object(health, "ASSET_LIMIT", 4),
            ):
                reader = unittest.mock.Mock(return_value=b"abcde")
                response = SimpleNamespace(
                    status=200,
                    read=reader,
                    getheader={"Content-Type": "text/css", **headers}.get,
                )
                with self.assertRaises(diagnostics.ReadinessError) as caught:
                    updates._read_probe(response, "css")
                self.assertEqual(caught.exception.check, "body_limit")
                if headers:
                    reader.assert_not_called()
                else:
                    reader.assert_called_once_with(5)

    def test_maintenance_smoke_requires_healthy_backend_and_fixed_api_code(
        self,
    ):
        config = SimpleNamespace(
            loopback_port=18084,
            public_origin="https://public.example.org:9443",
            tightened_quotas={"quota_per_guest": 1},
            state_root=None,
        )

        def response(status, body):
            return SimpleNamespace(
                status=status, read=lambda _: body, close=lambda: None
            )

        homepage = (
            b'<div id="root"></div><script src="/assets/app.js"></script>'
            b'<link rel="stylesheet" href="/assets/app.css">'
        )
        target = {"compose_file": "fixture/compose.json"}
        paths = []
        assets = {
            "/": (200, b"text/html", homepage),
            "/assets/app.css": (200, b"text/css", b"body{}"),
            "/assets/app.js": (200, b"text/javascript", b"x" * 300_000),
        }

        def runner(argv, **_kwargs):
            self.assertEqual(
                argv[:8],
                [
                    "docker",
                    "compose",
                    "-f",
                    target["compose_file"],
                    "exec",
                    "--no-TTY",
                    "public-entry",
                    "/bin/bash",
                ],
            )
            path, authority, limit = argv[-3:]
            self.assertEqual(authority, "public.example.org:9443")
            paths.append(path)
            status, mime, body = assets[path]
            wire = (
                b"HTTP/1.0 %d Test\r\nContent-Type: %b\r\n"
                b"Content-Length: %d\r\n\r\n%b"
            ) % (status, mime, len(body), body)
            return SimpleNamespace(stdout=wire[: int(limit)])

        replies = [
            response(200, b'{"status":"ok"}'),
            response(503, modes.MAINTENANCE_MARKER),
            response(503, b'{"error":{"code":"public_entry_maintenance"}}'),
        ]
        with (
            patch.object(
                updates.modes, "current_mode", return_value="maintenance"
            ),
            patch.object(updates.http.client, "HTTPConnection") as factory,
        ):
            connection = factory.return_value
            connection.getresponse.side_effect = replies
            updates._smoke(config, target, runner)
            self.assertEqual(
                [call.args[1] for call in connection.request.call_args_list],
                ["/healthz", "/", "/api/access"],
            )
            self.assertEqual(paths, ["/", "/assets/app.css", "/assets/app.js"])
            assets["/assets/app.js"] = (404, b"text/html", b"missing")
            connection.getresponse.side_effect = replies
            with self.assertRaises(diagnostics.ReadinessError) as caught:
                updates._smoke(config, target, runner)
            self.assertEqual(caught.exception.probe, "js")
            self.assertEqual(caught.exception.status, 404)
            connection.getresponse.side_effect = [
                *replies[:2],
                response(503, b'{"error":{"code":"service_unavailable"}}'),
            ]
            with self.assertRaises(diagnostics.ReadinessError) as caught:
                updates._smoke(config, target, runner)
            self.assertEqual(caught.exception.probe, "maintenance_api")

    def test_http_transport_failures(self):
        for error, check in (
            (ConnectionRefusedError(), "connection_refused"),
            (updates.SocketTimeout(), "timeout"),
            (
                updates.http.client.BadStatusLine("fixture data"),
                "http_transport",
            ),
        ):
            with self.subTest(check=check):
                with patch.object(
                    updates.http.client, "HTTPConnection"
                ) as factory:
                    factory.return_value.getresponse.side_effect = error
                    with self.assertRaises(
                        diagnostics.ReadinessError
                    ) as caught:
                        updates._http_check(
                            factory.return_value,
                            "public.test",
                            "/healthz",
                            "health",
                        )
                self.assertEqual(
                    caught.exception.details(),
                    {"probe": "health", "check": check, "http_status": None},
                )

    def test_rejected_content_has_fixed_check_and_bounded_reads(self):
        oversized = b"x" * (updates.DOCUMENT_LIMIT + 1)
        for probe, body, mime, check, bound in (
            (
                "health",
                oversized,
                "application/json",
                "body_limit",
                len(oversized),
            ),
            ("homepage", oversized, "text/html", "body_limit", len(oversized)),
            (
                "js",
                b"",
                "application/javascript",
                "asset_empty",
                health.ASSET_LIMIT + 1,
            ),
            (
                "css",
                b"fixture",
                "text/html; value=private",
                "asset_mime",
                None,
            ),
        ):
            with self.subTest(probe=probe, check=check):
                reader = unittest.mock.Mock(return_value=body)
                response = SimpleNamespace(
                    status=200,
                    read=reader,
                    getheader={"Content-Type": mime}.get,
                )
                with self.assertRaises(diagnostics.ReadinessError) as caught:
                    updates._read_probe(response, probe)
                self.assertEqual(
                    caught.exception.details(),
                    {"probe": probe, "check": check, "http_status": 200},
                )
                if bound is None:
                    reader.assert_not_called()
                else:
                    reader.assert_called_once_with(bound)

    def test_health_and_homepage_must_have_the_expected_shape(self):
        for check, validate, body in (
            ("health_json", updates._verify_health, b'{"status":"error"}'),
            ("health_json", updates._verify_health, b"not JSON"),
            ("root_missing", updates._homepage_assets, b"<html>"),
            (
                "assets_missing",
                updates._homepage_assets,
                b'<div id="root"></div>',
            ),
        ):
            with (
                self.subTest(check=check),
                self.assertRaises(diagnostics.ReadinessError) as caught,
            ):
                validate(body)
            self.assertEqual(caught.exception.details()["check"], check)


class DeploymentFailureTests(unittest.TestCase):
    roles = (
        "quota-redis",
        "public-web",
        "public-frontend",
        "antibot",
        "public-edge",
        "public-entry",
    )
    generation = "a" * 64
    private_text = "fixture-cookie-and-token-content"
    private_fields = {
        "token": "fixture-bearer-value",
        "cookie": "fixture-session-value",
        "headers": {"Authorization": "fixture-header-value"},
        "body": "fixture-http-content",
        "certificate": "fixture-certificate-content",
    }
    health_time_utc = "2026-12-07T12:00:00.123000+00:00"
    cases = (
        (
            "stop_entrance",
            "entrance_stop_failed",
            ("public-edge", "public-entry"),
        ),
        ("start_redis", "compose_timeout", ("quota-redis",)),
        (
            "start_website",
            "service_unhealthy",
            ("public-web", "public-frontend"),
        ),
        (
            "verify_website_backend",
            "backend_recheck_failed",
            ("public-web", "public-frontend"),
        ),
        ("start_edge", "service_start_failed", ("antibot", "public-edge")),
        ("start_gateway", "service_start_failed", ("public-entry",)),
        ("readiness", "readiness_failed", ("public-edge",)),
        ("verify_snapshot", "integrity_recheck_failed", tuple(sorted(roles))),
        ("write_active", "active_write_failed", ()),
        ("remove_pending", "pending_remove_failed", ()),
    )

    def snapshot(self, root):
        return {
            "schema_version": 1,
            "generation": self.generation,
            "compose_file": str(root / "compose.json"),
            "compose": {
                "name": "entry-test",
                "services": {
                    role: {
                        "logging": updates.logging_config(),
                        "ports": [
                            {
                                "target": 8080,
                                "published": "18084",
                                "host_ip": "127.0.0.1",
                                "protocol": "tcp",
                            }
                        ]
                        if role == "public-edge"
                        else [],
                    }
                    for role in self.roles
                },
            },
            "revision": "b" * 40,
            "web_image": NEW,
            "web_nginx_image": NEW_FRONT,
        }

    def inspect_rows(self, ids):
        rows = [
            {
                "id": identifier,
                "project": "entry-test",
                "role": role,
                "state": "running",
                "exit_code": 0,
                "health": "unhealthy"
                if role == "public-frontend"
                else "healthy",
                "health_checks": [
                    {
                        "exit_code": 7,
                        "finished_at_utc": "2026-12-07T12:00:00.123Z",
                        "output": self.private_text,
                    }
                ],
                "ports": {"8080/tcp": None} if role == "public-edge" else None,
                "logging": {
                    "Type": "local",
                    "Config": updates.logging_config()["options"],
                },
            }
            for role, identifier in ids.items()
        ]
        return b"\n".join(json.dumps(row).encode() for row in rows)

    def service_logs(self, argv, ids):
        self.assertEqual(argv[2:-1], ["--timestamps", "--tail", "20"])
        if argv[-1] == ids["antibot"]:
            ready = {
                "level": "INFO",
                "msg": "listening",
                **self.private_fields,
            }
            unknown = {**ready, "msg": self.private_text}
            stdout = f"2026-12-07T12:00:00.123Z {json.dumps(unknown)}\n"
            stderr = f"2026-12-07T12:00:00.123Z {json.dumps(ready)}\n"
        elif argv[-1] == ids["public-edge"]:
            stdout = (
                "2026-12-07T12:00:08Z HTTP/1.1 503 "
                f"{json.dumps(self.private_fields)}\n"
            )
            stderr = "".join(
                f"2026-12-07T12:00:0{i}Z nginx: [emerg] bind() "
                f"{self.private_text}\n"
                for i in range(7)
            )
        elif argv[-1] == ids["public-web"]:
            raise subprocess.TimeoutExpired(argv, 3, output=self.private_text)
        else:
            stdout, stderr = "", ""
        return SimpleNamespace(
            stdout=stdout.encode(), stderr=stderr.encode(), returncode=0
        )

    def runner(
        self, root, stage, affected, *, cleanup_fails, before_write_fails
    ):
        ids = {
            role: str(index + 1) * 64 for index, role in enumerate(self.roles)
        }
        observed = []
        start_roles = affected if stage.startswith("start_") else ()

        def run(argv, **_kwargs):
            if argv[1] == "logs":
                return self.service_logs(argv, ids)
            if argv[1] == "inspect":
                self.assertNotIn(".Output", argv[3])
                return SimpleNamespace(
                    stdout=self.inspect_rows(ids), stderr=b"", returncode=0
                )
            action = argv[argv.index("-f") + 2]
            if action == "ps":
                return SimpleNamespace(
                    stdout="\n".join(ids.values()).encode(),
                    stderr=b"",
                    returncode=0,
                )
            if action == "rm":
                if cleanup_fails:
                    raise subprocess.CalledProcessError(
                        5, argv, stderr=self.private_text
                    )
                self.assertEqual(
                    set(argv[-len(self.roles) :]), set(self.roles)
                )
                ids.clear()
            if action == "up" and start_roles == tuple(argv[-len(affected) :]):
                self.fail_start(stage, argv)
            if action == "stop":
                self.observe_stop(
                    root, stage, observed, argv, before_write_fails
                )
            return SimpleNamespace(stdout=b"", stderr=b"", returncode=0)

        return run

    def fail_start(self, stage, argv):
        if stage == "start_redis":
            raise subprocess.TimeoutExpired(
                argv, 180, output=self.private_text
            )
        raise subprocess.CalledProcessError(17, argv, output=self.private_text)

    def observe_stop(self, root, stage, observed, argv, before_write_fails):
        observed.append("stop")
        if len(observed) == 2:
            if before_write_fails:
                self.assertFalse((root / "last-failure.json").exists())
                early = json.loads(sys.stderr.getvalue())
                self.assertEqual(early["failed_stage"], stage)
                self.assertEqual(
                    early["receipt_writes"],
                    {
                        "before_cleanup": "failed",
                        "after_cleanup": "pending",
                    },
                )
                return
            before = json.loads((root / "last-failure.json").read_text())
            self.assertEqual(before["cleanup"], {"status": "pending"})
            self.assertEqual(before["failed_stage"], stage)
            self.assertEqual(
                before["receipt_writes"],
                {
                    "before_cleanup": "succeeded",
                    "after_cleanup": "pending",
                },
            )
            edge = before["services_before_cleanup"]["public-edge"]
            self.assertEqual(edge["port_mapping"], "missing")
            self.assertEqual(
                edge["logs"]["events"][-1]["event"], "nginx_bind_failed"
            )
        elif stage == "stop_entrance":
            raise subprocess.CalledProcessError(
                17, argv, stderr=self.private_text
            )

    def deploy(
        self, root, stage, services, *, cleanup_fails=False, write_failures=()
    ):
        original_write = updates._write
        writes = []

        def write(directory, name, value):
            if stage == "write_active" and name == "active.json":
                raise PermissionError(errno.EACCES, self.private_text)
            if name == "last-failure.json":
                writes.append(name)
                if len(writes) in write_failures:
                    raise OSError(errno.EIO, self.private_text)
            return original_write(directory, name, value)

        def failure_on_second(failed_stage, error):
            return [None, error if stage == failed_stage else None]

        readiness = diagnostics.ReadinessError("health", "connection_refused")
        with (
            patch.object(
                updates,
                "_verify",
                side_effect=failure_on_second(
                    "verify_snapshot",
                    updates.PublicEntryUpdateError(
                        "public_entry_material_changed"
                    ),
                ),
            ),
            patch.object(updates, "_save_snapshot"),
            patch.object(updates, "_write", side_effect=write),
            patch.object(
                updates,
                "_remove",
                wraps=updates._remove,
                side_effect=PermissionError(errno.EACCES, self.private_text)
                if stage == "remove_pending"
                else None,
            ),
            patch.object(
                updates.preflight,
                "verify_bound_backend",
                side_effect=failure_on_second(
                    "verify_website_backend",
                    updates.preflight.PublicEntryPreflightError(
                        "public_entry_backend_key_changed"
                    ),
                ),
            ),
        ):
            return updates._deploy(
                None,
                root,
                self.snapshot(root),
                None,
                self.runner(
                    root,
                    stage,
                    services,
                    cleanup_fails=cleanup_fails,
                    before_write_fails=1 in write_failures,
                ),
                None,
                lambda _: self.smoke(stage, readiness),
                bootstrap=True,
            )

    def smoke(self, stage, error):
        if stage == "readiness":
            raise error

    def test_each_deployment_failure_is_recorded_before_cleanup(self):
        for stage, reason, affected in self.cases:
            with (
                self.subTest(stage=stage),
                tempfile.TemporaryDirectory() as tmp,
            ):
                root = Path(tmp)
                report = self.deploy(root, stage, affected)
                saved = json.loads((root / "last-failure.json").read_text())
                self.assertEqual(report["status"], "deployment_failed")
                self.assertEqual(report["failed_stage"], stage)
                self.assertEqual(
                    saved["reason_code"], "public_entry_" + reason
                )
                self.assertEqual(saved["affected_services"], list(affected))
                self.assertEqual(
                    saved["candidate_generation"], self.generation
                )
                self.assertEqual(saved["cleanup"]["remove"], "succeeded")
                self.assertEqual(saved["cleanup"]["status"], "complete")
                self.assertEqual(
                    set(saved["cleanup"]["services"].values()), {"absent"}
                )
                self.assertEqual(saved["cleanup"]["still_running"], [])
                rows = saved["services_before_cleanup"]
                self.assertEqual(
                    rows["public-edge"]["health_checks"],
                    [
                        {
                            "exit_code": 7,
                            "finished_at_utc": self.health_time_utc,
                        }
                    ],
                )
                self.assertEqual(
                    rows["public-frontend"]["health"], "unhealthy"
                )
                self.assertGreaterEqual(saved["elapsed_ms"], 0)
                self.assertNotIn(self.private_text, json.dumps(report))
                self.assertEqual(
                    saved["active_record"],
                    "candidate" if stage == "remove_pending" else "absent",
                )
                self.assertEqual(saved["pending_record"], "candidate")
                self.assertEqual(report["failure_receipt"], "complete")
                self.assertEqual(
                    saved["receipt_writes"],
                    {
                        "before_cleanup": "succeeded",
                        "after_cleanup": "succeeded",
                    },
                )

    def test_log_summary_only_persists_bounded_known_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = self.deploy(
                root, "start_edge", ("antibot", "public-edge")
            )
            receipt = (root / "last-failure.json").read_text()
        for label, secret in (
            *self.private_fields.items(),
            ("message", self.private_text),
        ):
            self.assertNotIn(label, receipt)
            self.assertNotIn(str(secret), receipt)
        rows = report["services_before_cleanup"]
        self.assertEqual(
            rows["public-edge"]["logs"],
            {
                "status": "captured",
                "events": [
                    {
                        "event": "nginx_bind_failed",
                        "at_utc": f"2026-12-07T12:00:0{i}+00:00",
                    }
                    for i in range(2, 7)
                ],
            },
        )
        self.assertEqual(
            rows["antibot"]["logs"],
            {
                "status": "captured",
                "events": [
                    {"event": "anubis_ready", "at_utc": self.health_time_utc}
                ],
            },
        )
        self.assertEqual(
            rows["public-web"]["logs"], {"status": "unavailable", "events": []}
        )

    def test_cleanup_still_runs_when_either_or_both_receipt_writes_fail(self):
        for writes, status in (
            ((1,), "after_cleanup"),
            ((2,), "before_cleanup"),
            ((1, 2), "unavailable"),
        ):
            with (
                self.subTest(writes=writes),
                tempfile.TemporaryDirectory() as tmp,
                redirect_stderr(StringIO()) as error_output,
            ):
                root = Path(tmp)
                report = self.deploy(
                    root, "readiness", ("public-edge",), write_failures=writes
                )
                self.assertTrue(report["entrance_stop_requested"])
                self.assertEqual(report["cleanup"]["status"], "complete")
                self.assertEqual(report["cleanup"]["still_running"], [])
                self.assertEqual(report["failure_receipt"], status)
                self.assertEqual(
                    report["receipt_writes"],
                    {
                        "before_cleanup": "failed"
                        if 1 in writes
                        else "succeeded",
                        "after_cleanup": "failed"
                        if 2 in writes
                        else "succeeded",
                    },
                )
                self.assertEqual(bool(error_output.getvalue()), 1 in writes)
                self.assertNotIn(self.private_text, error_output.getvalue())
                self.assert_saved_receipt(root, status)

    def assert_saved_receipt(self, root, status):
        receipt = root / "last-failure.json"
        if status == "unavailable":
            self.assertFalse(receipt.exists())
        else:
            saved = json.loads(receipt.read_text())
            self.assertEqual(saved["failure_receipt"], status)
            self.assertEqual(
                saved["receipt_writes"],
                {
                    "before_cleanup": "failed"
                    if status == "after_cleanup"
                    else "succeeded",
                    "after_cleanup": "succeeded"
                    if status == "after_cleanup"
                    else "pending",
                },
            )

    def test_cleanup_failure_keeps_the_original_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = self.deploy(
                Path(tmp), "readiness", ("public-edge",), cleanup_fails=True
            )
        self.assertEqual(
            report["reason_code"], "public_entry_readiness_failed"
        )
        self.assertEqual(
            report["failure"],
            {
                "probe": "health",
                "check": "connection_refused",
                "http_status": None,
            },
        )
        self.assertEqual(report["cleanup"]["remove"], "failed")
        self.assertEqual(
            report["cleanup"]["remove_failure"],
            {"exit_code": 5, "timed_out": False},
        )
        self.assertEqual(
            report["cleanup"]["still_running"], sorted(self.roles)
        )
        self.assertNotIn(self.private_text, json.dumps(report))


class StandaloneGuestArchiveTests(unittest.TestCase):
    setUp = PublicEntryUpdatesTests.setUp
    service_rows = PublicEntryUpdatesTests.service_rows
    invoke = PublicEntryUpdatesTests.invoke
    inspector = PublicEntryUpdatesTests.inspector

    def restore_main_snapshot(self):
        # Reconstruct an earlier guest entrance whose APISIX routes had
        # no upstream idle timeout. Updating images must preserve it, along
        # with its private state and the two-image snapshot checks.
        config = updates.public_entry.load_public_entry_config(
            self.config_path
        )
        bound = host.configured_entry(
            config,
            self.release_path,
            OLD,
            FRONT,
            image_inspector=self.inspector,
        )
        profile = bound["compose"]
        files = {
            name: value.encode() for name, value in bound["assets"].items()
        }
        files["compose.json"] = private_io.canonical(profile)
        routes = bound["apisix_routes"]
        for route in routes["routes"]:
            route["upstream"].pop("keepalive_pool", None)
        files["apisix.yaml"] = (
            updates.public_entry._json(routes) + "#END\n"
        ).encode()
        digests = {
            name: hashlib.sha256(body).hexdigest()
            for name, body in files.items()
        }
        host._publish_prepared(
            self.state,
            files,
            {"files": digests},
            bound["state_directories"],
        )
        snapshot = updates._snapshot(
            self.base, profile, digests, updates._material(config, profile)
        )
        updates._save_snapshot(self.base, snapshot)
        active = {
            name: snapshot[name]
            for name in (
                "schema_version",
                "generation",
                "web_image",
                "web_nginx_image",
                "revision",
                "compose_file",
            )
        }
        updates._write(
            self.base, "active.json", {**active, "previous_generation": None}
        )
        return active

    def test_update_preserves_an_earlier_guest_entrance_archive(self):
        archived = self.restore_main_snapshot()
        result = self.invoke(updates.update_public_entry, NEW, NEW_FRONT)
        self.assertEqual(result["status"], "public_entry_updated")
        self.assertEqual(result["previous_generation"], archived["generation"])
        routes = json.loads(
            (self.base / "apisix.yaml").read_bytes().removesuffix(b"#END\n")
        )
        self.assertTrue(
            all(
                "keepalive_pool" not in route["upstream"]
                for route in routes["routes"]
            )
        )
        self.assertEqual(self.runner.redis_starts, 0)
