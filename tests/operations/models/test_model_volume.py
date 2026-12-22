"""Fail-closed model volume inventory, metadata and daemon lifecycle."""

import errno
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from search.operations import (
    cli,
    model_cache,
    model_integrity,
    model_mount,
    model_volume,
)
from search.operations.catalog import policy
from search.operations.config import (
    ModelDigests,
    NativePublicEntry,
    model_volume_name,
    validate_config,
)
from search.operations.deployment.gpu import snapshot
from search.operations.shared import persistent_usage, private_io
from tests.operations.models.test_model_cache import ModelFixture

pytestmark = pytest.mark.unit


class ModelVolumeTests(ModelFixture):
    def test_preserves_public_entry_and_trace_settings_with_volumes(self):
        entry = NativePublicEntry(
            self.root / "public.json",
            "10.0.0.0/29",
            "https://example.test",
            self.root / "edge-secret",
            self.root / "tls",
        )
        digests = ModelDigests(*(["0" * 64] * 3))
        trace_directory = self.root / "traces"
        trace_directory.mkdir(mode=0o700)
        value = self.config.to_dict()
        for role in self.config.model_roots():
            del value[f"{role}_model_root"]
        value.update(
            model_volume=model_volume_name(digests),
            model_digests=digests.to_dict(),
            native_public_entry=str(entry.config_file),
            trace_directory=str(trace_directory),
        )
        with patch(
            "search.operations.config._native_public_entry",
            return_value=(entry, (entry.config_file, entry.edge_secret_file)),
        ):
            config = validate_config(value)
        self.assertEqual(entry, config.native_public_entry)
        self.assertEqual(trace_directory, config.trace_directory)
        self.assertEqual({}, config.model_roots())
        self.assertEqual(value, config.to_dict())

    def test_worker_stages_then_publishes_the_same_digest(self):
        roots = model_integrity.source_root_identities(self.config, timeout=10)
        with (
            patch.object(model_volume, "SOURCES", self.root),
            patch.object(model_volume, "PUBLISHED", self.cache / "models"),
        ):
            staged = model_volume._worker(
                ["stage", private_io.canonical(roots).decode()]
            )
        target = self.root / "final" / "models"
        value = private_io.canonical(staged["model_digests"]).decode()
        with (
            patch.object(model_volume, "PUBLISHED", target),
            patch.object(model_volume, "STAGING", self.cache),
        ):
            self.assertEqual(
                {"status": "published"},
                model_volume._worker(["publish", value]),
            )
            self.assertEqual(
                "verified",
                model_volume._worker(["inventory", value])["status"],
            )

    def _publish(self):
        report = self.copy()
        self.digests = ModelDigests(**report["model_digests"])
        self.path = self.cache / report["generation"]
        handle = patch.object(model_volume, "PUBLISHED", self.path)
        handle.start()
        self.addCleanup(handle.stop)
        fd = private_io.open_directory(self.cache)
        try:
            model_volume._record_seal(fd, self.path, self.digests)
        finally:
            os.close(fd)
        model_volume._admit("inventory", self.digests)
        return self.path / "embedding/nested/model"

    def test_rejects_wrong_manifest_digest(self):
        self._publish()
        with self.assertRaisesRegex(
            ValueError, "product_model_digest_mismatch"
        ):
            model_volume._admit("inventory", ModelDigests(*(["0" * 64] * 3)))

    def test_rejects_added_file(self):
        model = self._publish()
        model.parent.chmod(0o700)
        extra = model.with_name("unexpected")
        extra.write_bytes(b"extra")
        extra.chmod(0o400)
        model.parent.chmod(0o500)
        with self.assertRaisesRegex(
            ValueError, "product_model_cache_inventory_mismatch"
        ):
            model_volume._admit("inventory", self.digests)

    def test_rejects_missing_file(self):
        model = self._publish()
        model.parent.chmod(0o700)
        model.unlink()
        model.parent.chmod(0o500)
        with self.assertRaisesRegex(
            ValueError, "product_model_cache_inventory_mismatch"
        ):
            model_volume._admit("inventory", self.digests)

    def test_rejects_permissions(self):
        model = self._publish()
        model.chmod(0o600)
        with self.assertRaisesRegex(
            ValueError, "product_model_cache_inventory_mismatch"
        ):
            model_volume._admit("inventory", self.digests)

    def test_rejects_wrong_label_and_remote_driver(self):
        name = "depositar-models-" + "1" * 64
        labels = model_volume._labels(name)
        metadata = {
            "Name": name,
            "Driver": "local",
            "Scope": "local",
            "Options": None,
            "Labels": labels,
            "CreatedAt": "time",
        }
        self.assertEqual(
            metadata, model_volume._check_metadata([metadata], name, labels)
        )
        for changes in ({"Labels": {}}, {"Options": {"type": "nfs"}}):
            with (
                self.subTest(changes=changes),
                self.assertRaisesRegex(
                    ValueError, "product_model_volume_metadata_invalid"
                ),
            ):
                model_volume._check_metadata(
                    [{**metadata, **changes}], name, labels
                )

    def test_timeout_removes_the_attached_container(self):
        result = SimpleNamespace(returncode=0)
        timeout = model_integrity.ModelIntegrityError(
            model_integrity.SOURCE_TIMEOUT
        )
        with (
            patch.object(
                model_volume, "_call", side_effect=[result, timeout, result]
            ) as run,
            self.assertRaisesRegex(ValueError, model_integrity.SOURCE_TIMEOUT),
        ):
            model_volume._helper([], ["stage"], 1)
        create, start, cleanup = [call.args[0] for call in run.call_args_list]
        name = create[create.index("--name") + 1]
        self.assertEqual(["start", "--attach", name], start)
        self.assertEqual(["container", "rm", "--force", name], cleanup)
        self.assertIn("--network=none", create)
        self.assertIn("--cap-drop=ALL", create)
        self.assertIn("--read-only", create)
        self.assertIn("NVIDIA_VISIBLE_DEVICES=void", create)

    def test_readonly_bind_requires_private_recursive_propagation(self):
        spec = model_volume._bind(Path("/fixture"), "/models")
        self.assertIn(
            ",ro,bind-propagation=rprivate,bind-recursive=readonly", spec
        )

    def test_cleanup_failure_after_success_or_timeout_has_a_fixed_reason(self):
        created = SimpleNamespace(returncode=0)
        ready = SimpleNamespace(returncode=0, stdout=b'{"status":"ready"}')
        timeout = model_integrity.ModelIntegrityError(
            model_integrity.SOURCE_TIMEOUT
        )
        failed = SimpleNamespace(returncode=1, stdout=b"private stderr")
        for start in (ready, timeout):
            with (
                self.subTest(start=type(start).__name__),
                patch.object(
                    model_volume,
                    "_call",
                    side_effect=[created, start, failed, failed],
                ) as run,
                self.assertRaisesRegex(
                    ValueError, model_volume.CLEANUP_FAILED
                ) as raised,
            ):
                model_volume._helper([], ["inventory"], 1)
            name = raised.exception.helper_name
            self.assertRegex(name, r"^depositar-model-helper-[0-9a-f]{32}$")
            self.assertEqual(f"name=^/{name}$", run.call_args.args[0][-1])

    def test_catalog_and_gpu_admission_require_the_exact_subpath(self):
        name = model_volume_name(ModelDigests(*(["0" * 64] * 3)))
        compose = {"volumes": model_mount.compose_volumes(name)}
        approved = model_mount.compose_mount(name, "embedding", "/models")
        expected = {"volumes": [approved]}
        actual = {
            "Type": "volume",
            "Name": name,
            "Destination": "/models",
            "Driver": "local",
            "RW": False,
            "Propagation": "",
            "Source": str(Path("/docker/volumes") / name / "_data"),
        }
        declared = {
            "Type": "volume",
            "Source": name,
            "Target": "/models",
            "ReadOnly": True,
            "VolumeOptions": {
                "NoCopy": True,
                "Subpath": "cache/models/embedding",
            },
        }
        gpu_spec = {
            "Source": name,
            "Target": "/models",
            "ReadOnly": True,
            "NoCopy": True,
            "Subpath": "cache/models/embedding",
            "DriverConfigPresent": False,
        }
        expected_mount = name, "/models", "cache/models/embedding"
        snapshot._check_volume_subpath(actual, gpu_spec, expected_mount)
        for changes in ({"Subpath": "cache/models"}, {"ReadOnly": False}):
            with self.assertRaisesRegex(
                ValueError, "gpu_ownership_mount_inventory_mismatch"
            ):
                snapshot._check_volume_subpath(
                    actual, {**gpu_spec, **changes}, expected_mount
                )
        policy._validate_mount_profile(
            compose,
            "ollama-embedding",
            {"Mounts": [actual]},
            {"Mounts": [declared]},
            expected,
        )
        self._reject_catalog_mounts(compose, actual, declared, expected)

    def _reject_catalog_mounts(self, compose, actual, declared, expected):
        for mounts, changes in (
            ([{**actual, "Name": "unrelated"}], {}),
            ([{**actual, "RW": True}], {}),
            ([actual, {**actual, "Destination": "/extra"}], {}),
            (
                [actual],
                {
                    "VolumeOptions": {
                        "NoCopy": True,
                        "Subpath": "cache/models/api",
                    }
                },
            ),
        ):
            with self.assertRaises(policy.RuntimeError):
                policy._validate_mount_profile(
                    compose,
                    "ollama-embedding",
                    {"Mounts": mounts},
                    {"Mounts": [{**declared, **changes}]},
                    expected,
                )


class ModelVolumeSyncTests(ModelFixture):
    def setUp(self):
        super().setUp()
        self.config_file = self.root / "config.json"
        self.config_file.write_text(json.dumps(self.config.to_dict()))
        self.config_file.chmod(0o600)
        self.staging = self.cache / "staging"
        self.published = self.cache / "published"
        self.staging.mkdir(mode=0o700)
        self.published.mkdir(mode=0o700)
        self.phase = None
        self.free = {}
        self.copied = sum(
            (path / "nested/model").stat().st_size
            for path in self.config.model_roots().values()
        )
        self.competitor = None
        self.contended = []
        for name, options in {
            "SYNC_LOCK_ROOT": {"new": self.root},
            "_create_volume": {"return_value": {}},
            "_inspect": {"return_value": {}},
            "_helper": {"side_effect": self.helper},
            "_call": {"side_effect": self.remove_volume},
        }.items():
            self.enterContext(patch.object(model_volume, name, **options))
        self.enterContext(patch.object(os, "fstatvfs", self.available_space))

    def available_space(self, fd):
        return SimpleNamespace(
            f_bavail=self.free.get(
                self.phase, 2 * persistent_usage.MODEL_SPACE_RESERVE_BYTES
            ),
            f_frsize=1,
        )

    def helper(self, mounts, args, deadline):
        self.phase = args[0]
        if self.competitor is not None:
            self.assert_competitor_blocked(self.phase)
        location = self.staging if self.phase == "stage" else self.published
        output = StringIO()
        with (
            patch.object(model_volume, "PUBLISHED", location / "cache/models"),
            patch.object(model_volume, "STAGING", self.staging / "cache"),
            patch.object(model_volume, "SOURCES", self.root),
            redirect_stdout(output),
        ):
            model_volume.main(args)
        return model_volume._helper_result(
            SimpleNamespace(returncode=0, stdout=output.getvalue().encode())
        )

    def remove_volume(self, args, deadline):
        self.assertEqual(args[:2], ["volume", "rm"])
        if self.competitor is not None:
            self.assert_competitor_blocked("cleanup")

    def run_sync_command(self):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = cli.main(
                ["--config", str(self.config_file), "sync-model-cache"]
            )
        return status, json.loads(err.getvalue() if status else out.getvalue())

    def assert_budget_failure(self):
        status, report = self.run_sync_command()
        self.assertEqual(status, 1)
        self.assertEqual(
            report["error_code"], "product_model_volume_insufficient_space"
        )

    def assert_checks_space_and_resumes(self, phase, folder):
        reserve = persistent_usage.MODEL_SPACE_RESERVE_BYTES
        self.free[phase] = reserve + self.copied - 1
        self.assert_budget_failure()
        self.assertFalse(
            list(folder.glob("cache/.models*.partial/*/nested/model"))
        )

        write = model_cache._write_remaining

        def fill_disk(source_fd, target_fd, *, start, size):
            write(source_fd, target_fd, start=start, size=min(size, start + 1))
            raise OSError(errno.ENOSPC, "fixture disk full")

        self.free[phase] += 1
        with patch.object(model_cache, "_write_remaining", fill_disk):
            self.assert_budget_failure()
        (partial,) = folder.glob("cache/.models*.partial/*/nested/model")
        self.assertEqual(partial.stat().st_size, 1)

        self.free[phase] -= 1
        status, report = self.run_sync_command()
        self.assertEqual(status, 0, report)
        self.assertEqual(report["status"], "published")

    def test_sync_checks_space_and_resumes_staging(self):
        self.assert_checks_space_and_resumes("stage", self.staging)

    def test_sync_checks_space_and_resumes_publication(self):
        self.assert_checks_space_and_resumes("publish", self.published)

    def assert_competitor_blocked(self, phase):
        if self.contended and self.contended[-1] == phase:
            self.fail("another sync entered a locked phase")
        self.contended.append(phase)
        with self.assertRaisesRegex(ValueError, "product_model_cache_busy"):
            model_volume.sync(self.competitor)

    def test_sync_holds_one_lock_through_staging_publication_and_cleanup(self):
        self.competitor = replace(self.config, state_root=self.root / "other")
        status, report = self.run_sync_command()
        self.assertEqual(status, 0, report)
        self.assertEqual(self.contended, ["stage", "publish", "cleanup"])
        self.competitor = None
        self.assertEqual(model_volume.sync(self.config)["status"], "reused")
