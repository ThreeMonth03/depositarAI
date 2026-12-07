"""Fail-closed model volume inventory, metadata and daemon lifecycle."""

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from search.operations import model_integrity, model_mount, model_volume
from search.operations.catalog import policy
from search.operations.config import (
    ModelDigests,
    NativePublicEntry,
    model_volume_name,
    validate_config,
)
from search.operations.deployment.gpu import snapshot
from search.operations.shared import private_io
from tests.unit.operations.test_model_cache import ModelFixture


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
        snapshot._check_volume_subpath(actual, gpu_spec, name)
        for changes in ({"Subpath": "cache/models"}, {"ReadOnly": False}):
            with self.assertRaisesRegex(
                ValueError, "gpu_ownership_mount_inventory_mismatch"
            ):
                snapshot._check_volume_subpath(
                    actual, {**gpu_spec, **changes}, name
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
