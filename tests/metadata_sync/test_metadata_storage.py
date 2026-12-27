"""Metadata record policy through real files, independent of sync
orchestration."""

from __future__ import annotations

import errno
import gzip
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from depositarai import private_io
from depositarai.catalog.build.policy import BundleError
from depositarai.catalog.layout import RESOURCE_CONTEXT_NAME
from depositarai.operations.documents import (
    batches,
    controller,
    enrichment,
    sets,
)
from depositarai.operations.metadata_sync import profiles, storage
from depositarai.operations.shared.paths import repository_root


class MetadataStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-metadata-storage-"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.fd = private_io.open_directory(self.root)
        self.addCleanup(os.close, self.fd)

    def record(
        self, raw: bytes, *, name: str = "record.json", mode: int = 0o600
    ):
        path = self.root / name
        path.write_bytes(raw)
        path.chmod(mode)
        return path

    def bundle(
        self,
        raw: bytes,
        *,
        name: str = "bundle",
        mode: int = 0o400,
        artifact: bytes = b"\0",
    ):
        path = self.root / name
        path.mkdir()
        self.addCleanup(path.chmod, 0o700)
        self.record(raw, name=f"{name}/bundle-manifest.json", mode=mode)
        self.record(artifact, name=f"{name}/source.jsonl.gz", mode=0o400)
        path.chmod(0o500)
        return path, hashlib.sha256(raw).hexdigest()

    def test_bundle_manifest_needs_the_digest_that_a_caller_expects(self):
        path, digest = self.bundle(
            b'{"artifacts":{"source.jsonl.gz":{"sha256":"0"}}}'
        )
        changed = ValueError("changed")
        self.assertEqual(
            {"artifacts": {"source.jsonl.gz": {"sha256": "0"}}},
            storage.bundle_manifest(path, digest, changed),
        )
        with self.assertRaises(ValueError) as caught:
            storage.bundle_manifest(path, "f" * 64, changed)
        self.assertIs(changed, caught.exception)
        for error in (enrichment.EnrichmentError, batches.BatchError):
            mismatch = error("changed")
            with self.subTest(error=error):
                self.assertEqual(
                    "0", storage.bundle_source_sha256(path, digest, mismatch)
                )
                with self.assertRaises(error) as caught:
                    storage.bundle_source_sha256(path, "f" * 64, mismatch)
                self.assertIs(mismatch, caught.exception)
        pointer = {"manifest_sha256": "f" * 64, "snapshot_sha256": "0"}
        with self.assertRaisesRegex(storage.SyncError, "manifest changed"):
            storage.cached_source_matches(path, None, b"", pointer)

    def test_bundle_manifest_must_be_private_bounded_strict_json(self):
        for name, raw, mode, error in (
            ("writable", b"{}", 0o600, storage.SyncError),
            ("empty", b"", 0o400, storage.SyncError),
            ("large", b"{}" + b" " * 65535, 0o400, storage.SyncError),
            ("repeated", b'{"a":1,"a":1}', 0o400, BundleError),
            ("deep", b"[" * 33 + b"]" * 33, 0o400, BundleError),
        ):
            path, digest = self.bundle(raw, name=name, mode=mode)
            with self.subTest(name=name), self.assertRaises(error):
                storage.bundle_manifest(path, digest, None)

    def test_source_reuse_requires_exact_expansion_and_complete_gzip(self):
        records = b'{"id":1}\n'
        raw = gzip.compress(records)
        catalog = SimpleNamespace(
            source_records_sha256=hashlib.sha256(records).hexdigest()
        )
        for size, accepted in (
            (len(records), True),
            (len(records) - 1, False),
            (len(records) + 1, False),
        ):
            manifest = {
                "artifacts": {
                    "source.jsonl.gz": {
                        "sha256": "other",
                        "expanded_bytes": size,
                    }
                }
            }
            path, digest = self.bundle(
                json.dumps(manifest).encode(), name=str(size)
            )
            pointer = {
                "manifest_sha256": digest,
                "snapshot_sha256": hashlib.sha256(raw).hexdigest(),
            }
            self.assertEqual(
                accepted,
                storage.cached_source_matches(path, catalog, raw, pointer),
            )
            self.assertFalse(
                storage.cached_source_matches(
                    path, catalog, raw[:10] + b"\xff" * 12, pointer
                )
            )

    def test_a_manifest_read_closes_the_descriptor_even_on_failure(self):
        path, digest = self.bundle(b"{}")
        descriptors = []
        real_open = private_io.open_directory

        def remember(*args, **kwargs):
            fd = real_open(*args, **kwargs)
            descriptors.append(fd)
            return fd

        with patch.object(private_io, "open_directory", side_effect=remember):
            with self.assertRaisesRegex(ValueError, "changed"):
                storage.bundle_manifest(path, "wrong", ValueError("changed"))
            self.assertEqual({}, storage.bundle_manifest(path, digest, None))
        for fd in descriptors:
            with self.assertRaises(OSError):
                os.fstat(fd)

    def test_callers_keep_their_own_error_for_an_unsafe_manifest(self):
        path, digest = self.bundle(b"{}", mode=0o600)
        pointer = {"manifest_sha256": digest, "snapshot_sha256": "0"}
        changed = batches.BatchError("changed")
        for error, read, *arguments in (
            (ValueError, storage.bundle_source_sha256, path, digest, changed),
            (ValueError, controller._catalog_artifact, path, digest, "a"),
            (storage.SyncError, storage.cached_source_matches)
            + (path, None, b"", pointer),
        ):
            with self.subTest(read=read):
                with self.assertRaises(ValueError) as caught:
                    read(*arguments)
                self.assertIs(error, type(caught.exception))

    def test_digest_is_compared_before_the_manifest_is_parsed(self):
        path, _ = self.bundle(b"{")
        changed = storage.SyncError("changed")
        with self.assertRaises(ValueError) as caught:
            storage.bundle_manifest(path, "f" * 64, changed)
        self.assertIs(changed, caught.exception)

    def test_bundle_folder_must_stay_in_place_while_it_is_read(self):
        path, digest = self.bundle(b"{}")
        spare, _ = self.bundle(b"{}", name="spare")
        read = private_io.read_file

        def read_and_replace(*arguments: Any, **options: Any):
            raw = read(*arguments, **options)
            path.rename(self.root / "moved")
            spare.rename(path)
            return raw

        with (
            patch.object(private_io, "read_file", read_and_replace),
            self.assertRaisesRegex(ValueError, "directory_changed"),
        ):
            storage.bundle_manifest(path, digest, None)
        (self.root / "moved").rename(spare)

    def test_artifact_must_match_the_manifest_of_its_bundle(self):
        expanded = b'{"id":1}\n'
        raw = gzip.compress(expanded)
        good = {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
            "expanded_bytes": len(expanded),
        }
        for number, wrong in enumerate(
            ({}, {"sha256": "0"}, {"bytes": 1}, {"expanded_bytes": 1})
        ):
            manifest = {"artifacts": {"source.jsonl.gz": {**good, **wrong}}}
            path, digest = self.bundle(
                private_io.canonical(manifest),
                name=f"bundle-{number}",
                artifact=raw,
            )
            arguments = (path, digest, "source.jsonl.gz")
            with self.subTest(wrong=wrong):
                if not wrong:
                    self.assertEqual(
                        expanded, controller._catalog_artifact(*arguments)
                    )
                    continue
                with self.assertRaisesRegex(
                    controller.ProfileError, "document_catalog_changed"
                ):
                    controller._catalog_artifact(*arguments)

    def test_profile_baseline_must_hold_the_same_source_and_manifest(self):
        def bundle(name: str, **fields: Any):
            manifest = {
                "bundle_id": name,
                "builder": {"source_sha256": name},
                "artifacts": {
                    "source.jsonl.gz": {"sha256": name, "bytes": 1},
                    RESOURCE_CONTEXT_NAME: {"sha256": "0"},
                },
                **fields,
            }
            return self.bundle(private_io.canonical(manifest), name=name)

        captured, digest = bundle("captured")
        catalog = SimpleNamespace(source_records_sha256="records")
        record = {"catalog_manifest_sha256": digest}

        def baseline(name: str, **fields: Any):
            path, sealed = bundle(name, **fields)
            built = {"bundle_path": path, "manifest_sha256": sealed}
            with (
                patch.object(sets, "read", return_value=(record, "")),
                patch.object(
                    profiles.CatalogBundle, "load", return_value=catalog
                ),
                profiles._profile_baseline(
                    built, catalog, captured, ""
                ) as used,
            ):
                return used[0]

        self.assertEqual(captured, baseline("same"))
        with self.assertRaisesRegex(enrichment.EnrichmentError, "mismatch"):
            baseline("different", dataset_count=1)

    def test_storage_error_name_and_record_limit(self):
        self.assertEqual("SyncError", storage.SyncError.__name__)
        self.assertEqual(4 * 1024**2, storage.MAX_RECORD_BYTES)

    def test_import_does_not_load_cache_or_catalog_orchestrators(self):
        root = repository_root()
        fixture = (
            repository_root()
            / "tests/operations/fixtures/import_metadata_storage.py"
        )
        completed = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                str(fixture.resolve()),
                str(root),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(
            "metadata storage imports independently\n", completed.stdout
        )

    def test_valid_unicode_and_exact_json_depth_and_number_limits(self):
        nested = 0
        for _ in range(32):
            nested = [nested]
        for raw, expected in (
            ('{"主題":"水質"}'.encode(), {"主題": "水質"}),
            (b"[" * 32 + b"0" + b"]" * 32, nested),
            (b"9" * 128, int("9" * 128)),
            (b"1." + b"0" * 126, 1.0),
        ):
            with self.subTest(size=len(raw)):
                self.record(raw)
                self.assertEqual(
                    expected, storage.read_record(self.fd, "record.json")
                )

    def test_strict_json_errors_are_not_replaced_with_sync_errors(self):
        for raw, exception in (
            (b'{"x":1,"x":2}', BundleError),
            (b'{"nested":{"x":1,"x":2}}', BundleError),
            (b"NaN", BundleError),
            (b"Infinity", BundleError),
            (b"1e999", BundleError),
            (b"9" * 129, BundleError),
            (b"1." + b"0" * 127, BundleError),
            (b"[" * 33 + b"0" + b"]" * 33, BundleError),
            (b'{"x":"\\ud800"}', BundleError),
            (b'{"\\ud800":1}', BundleError),
            (b'"\xff"', UnicodeDecodeError),
            (b"{", json.JSONDecodeError),
        ):
            with self.subTest(raw=raw[:30], size=len(raw)):
                self.record(raw)
                with self.assertRaises(exception) as caught:
                    storage.read_record(self.fd, "record.json")
                self.assertIs(type(caught.exception), exception)

    def test_record_byte_limit_accepts_exact_cap_and_rejects_one_more(self):
        raw = b"{}" + b" " * (storage.MAX_RECORD_BYTES - 2)
        self.record(raw)
        self.assertEqual({}, storage.read_record(self.fd, "record.json"))
        self.record(raw + b" ")
        with self.assertRaisesRegex(
            storage.SyncError,
            "^cache file ownership, mode, links or size are unsafe$",
        ) as caught:
            storage.read_record(self.fd, "record.json")
        self.assertIsInstance(caught.exception.__cause__, ValueError)

    def test_unsafe_file_mode_retains_cache_error_and_private_io_cause(self):
        self.record(b"{}", mode=0o644)
        with self.assertRaisesRegex(
            storage.SyncError,
            "^cache file ownership, mode, links or size are unsafe$",
        ) as caught:
            storage.read_record(self.fd, "record.json")
        self.assertEqual(
            "private_io_file_unsafe", str(caught.exception.__cause__)
        )

    def test_missing_and_symlink_files_propagate_os_errors(self):
        with self.assertRaises(FileNotFoundError):
            storage.read_record(self.fd, "missing.json")
        target = self.record(b"{}")
        (self.root / "symlink.json").symlink_to(target)
        with self.assertRaises(OSError) as caught:
            storage.read_record(self.fd, "symlink.json")
        self.assertEqual(errno.ELOOP, caught.exception.errno)

    def test_record_publication_preserves_no_clobber_and_explicit_replace(
        self,
    ):
        storage.write_record(self.fd, "record.json", {"topic": "水質"})
        self.assertEqual(
            0o600, (self.root / "record.json").stat().st_mode & 0o777
        )
        with self.assertRaises(FileExistsError):
            storage.write_record(self.fd, "record.json", {"topic": "降雨"})
        self.assertEqual(
            {"topic": "水質"}, storage.read_record(self.fd, "record.json")
        )
        storage.write_record(
            self.fd, "record.json", {"topic": "降雨"}, replace=True
        )
        self.assertEqual(
            {"topic": "降雨"}, storage.read_record(self.fd, "record.json")
        )

    def test_invalid_and_oversized_writes_keep_error_cause_and_publish_nothing(
        self,
    ):
        excess = (
            storage.MAX_RECORD_BYTES
            + 1
            - len(private_io.canonical({"value": ""}))
        )
        for value in (
            {"value": float("nan")},
            {"value": "x" * storage.MAX_RECORD_BYTES},
            {"value": "x" * excess},
        ):
            with self.subTest(value_type=type(value["value"]).__name__):
                with self.assertRaisesRegex(
                    storage.SyncError,
                    "^cache record publication invariant failed$",
                ) as caught:
                    storage.write_record(self.fd, "invalid.json", value)
                self.assertIsInstance(caught.exception.__cause__, ValueError)
                self.assertFalse((self.root / "invalid.json").exists())

    def test_private_directory_preserves_mode_cause_and_existing_path_error(
        self,
    ):
        descriptor = storage.private_directory(self.fd, "child", create=True)
        os.close(descriptor)
        self.assertEqual(0o700, (self.root / "child").stat().st_mode & 0o777)
        with self.assertRaises(FileExistsError):
            storage.private_directory(self.fd, "child", create=True)
        (self.root / "child").chmod(0o755)
        with self.assertRaisesRegex(
            storage.SyncError,
            "^cache directory must remain operator-owned mode 0700$",
        ) as caught:
            storage.private_directory(self.fd, "child")
        self.assertEqual(
            "private_io_directory_unsafe", str(caught.exception.__cause__)
        )

    def test_underlying_io_errors_pass_through_without_wrapping(self):
        for name, invoke in (
            (
                "read_file",
                lambda: storage.file_bytes(
                    self.fd, "record.json", mode=0o600, limit=64
                ),
            ),
            (
                "write_json",
                lambda: storage.write_record(self.fd, "record.json", {}),
            ),
            (
                "open_child_directory",
                lambda: storage.private_directory(self.fd, "child"),
            ),
        ):
            failure = OSError(errno.EIO, "fixture IO failure")
            with (
                self.subTest(operation=name),
                patch.object(private_io, name, side_effect=failure),
            ):
                with self.assertRaises(OSError) as caught:
                    invoke()
                self.assertIs(failure, caught.exception)

    def test_real_paths_keep_their_existing_contract(self):
        path = self.record(b"{}")
        self.assertEqual(path, storage.real_path(path))
        link = self.root / "symlink"
        link.symlink_to(path)
        for unsafe in (Path("relative.json"), link):
            with (
                self.subTest(path=unsafe),
                self.assertRaises(storage.SyncError),
            ):
                storage.real_path(unsafe)


if __name__ == "__main__":
    unittest.main()
