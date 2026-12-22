"""Explicit volume-profile configuration, no daemon."""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import pytest

from search.operations.config import (
    CONFIG_KEYS,
    ProductConfig,
    load_config,
    validate_config,
)
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit

ROOT = repository_root()
PROJECT = "depositar-ai-catalog-" + "a" * 12 + "-" + "b" * 12


class VolumeConfigTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-volume-config-"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.home = self.root / "home"
        self.home.mkdir(mode=0o700)
        roots = {}
        for name in (
            "api_model_root",
            "embedding_model_root",
            "reranker_model_root",
        ):
            path = self.root / name
            path.mkdir(mode=0o700)
            roots[name] = str(path)
        self.value = {
            "schema_version": 2,
            "catalog_storage": "docker-volume",
            "state_root": str(self.home / "dedicated-state"),
            **roots,
            "gpus": {
                "scope": "GPU-00000000-0000-0000-0000-000000000001",
                "planner": [
                    "GPU-00000000-0000-0000-0000-000000000002",
                    "GPU-00000000-0000-0000-0000-000000000003",
                ],
                "reranker": "GPU-00000000-0000-0000-0000-000000000004",
            },
            "cache_ttl_seconds": 0,
        }

    def validate(self, value=None):
        return validate_config(
            self.value if value is None else value,
            repo_root=self.repo,
            home=self.home,
        )

    def test_schema_two_round_trip_is_explicit_and_read_only(self):
        config = self.validate()
        self.assertEqual("docker-volume", config.catalog_storage)
        self.assertEqual(CONFIG_KEYS, set(config.to_dict()))
        self.assertEqual(self.value, config.to_dict())
        self.assertFalse(config.state_root.exists())
        path = self.root / "config.json"
        raw = json.dumps(self.value).encode()
        path.write_bytes(raw)
        path.chmod(0o600)
        loaded = load_config(path, repo_root=self.repo, home=self.home)
        self.assertEqual(config, loaded)
        self.assertEqual(raw, path.read_bytes())

    def test_typed_config_defaults_to_named_volume(self):
        validated = self.validate()
        config = ProductConfig(
            validated.schema_version,
            validated.state_root,
            validated.api_model_root,
            validated.embedding_model_root,
            validated.reranker_model_root,
            validated.gpus,
            validated.cache_ttl_seconds,
        )
        self.assertEqual("docker-volume", config.catalog_storage)
        self.assertEqual(self.value, config.to_dict())

    def test_schema_one_is_rejected_without_upgrade_or_rewrite(self):
        value = {
            key: item
            for key, item in self.value.items()
            if key != "catalog_storage"
        }
        value["schema_version"] = 1
        path = self.root / "config.json"
        raw = json.dumps(value).encode()
        path.write_bytes(raw)
        path.chmod(0o600)
        with self.assertRaises(ValueError):
            load_config(path, repo_root=self.repo, home=self.home)
        self.assertEqual(raw, path.read_bytes())
        self.assertFalse(Path(value["state_root"]).exists())

    def test_schema_storage_mismatches_missing_and_unknown_values_fail(self):
        cases = [
            {
                key: item
                for key, item in self.value.items()
                if key != "catalog_storage"
            },
            {**self.value, "schema_version": 1},
            {**self.value, "schema_version": True},
            {**self.value, "schema_version": 2.0},
            {**self.value, "schema_version": "2"},
            {**self.value, "schema_version": 3},
            {**self.value, "unexpected": "value"},
        ]
        cases.extend(
            {**self.value, "catalog_storage": raw}
            for raw in ("bind", "local", "", "docker-volume ", None, True, [])
        )
        for value in cases:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.validate(value)

    def test_forged_typed_storage_cannot_disappear_during_serialization(self):
        config = self.validate()
        for invalid in (
            replace(config, catalog_storage="bind"),
            replace(config, catalog_storage=True),
            replace(config, catalog_storage=None),
        ):
            with (
                self.subTest(config=invalid),
                self.assertRaisesRegex(ValueError, "catalog_storage_invalid"),
            ):
                invalid.to_dict()

    def test_forged_typed_schema_cannot_serialize_as_named_volume(self):
        config = self.validate()
        for schema in (1, 3, True, 2.0, "2", None):
            with (
                self.subTest(schema=schema),
                self.assertRaisesRegex(ValueError, "config_schema"),
            ):
                replace(config, schema_version=schema).to_dict()
        with self.assertRaisesRegex(ValueError, "config_schema"):
            replace(config, schema_version=1, catalog_storage="bind").to_dict()

    def test_volume_profile_retains_home_root_repo_overlap_and_private_guards(
        self,
    ):
        for value in (
            {**self.value, "state_root": str(self.home)},
            {**self.value, "state_root": str(self.repo / "runtime")},
            {**self.value, "state_root": self.value["api_model_root"]},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.validate(value)
        self.home.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "directory_unsafe"):
            self.validate()
        self.home.chmod(0o700)
        link = self.home / "linked-state"
        link.symlink_to(self.repo, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.validate({**self.value, "state_root": str(link)})


if __name__ == "__main__":
    unittest.main()
