"""Check that a reader verifies the manifest and each sealed artifact."""

import gzip
import hashlib
import json
import os
import stat
from pathlib import Path
from unittest import mock

from depositarai.api.shared.catalog import file_texts
from depositarai.catalog import layout, sealed
from depositarai.catalog.build import (
    builder,
    codec,
    identity,
    policy,
    storage,
)
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import BundleError
from depositarai.catalog.policy import recipe_source_identity
from tests.support.catalog_bundle import (
    UUID_1,
    UUID_2,
    BundleFixture,
    _dataset,
)


class CatalogBundleTests(BundleFixture):
    def test_manifest_binds_the_exact_shared_artifact_contract(self):
        source = self.write_jsonl(
            [_dataset()], "source.jsonl.gz", compressed=True
        )
        result = builder.build_bundle(source, self.output)
        bundle = Path(result["bundle_path"])
        manifest_raw = (bundle / layout.MANIFEST_NAME).read_bytes()
        manifest = json.loads(manifest_raw)

        self.assertRegex(manifest["bundle_id"], r"^[0-9a-f]{64}$")
        self.assertEqual(
            Path(result["bundle_path"]).name, "sha256-" + manifest["bundle_id"]
        )
        self.assertEqual(
            result["manifest_sha256"], hashlib.sha256(manifest_raw).hexdigest()
        )
        self.assertEqual(
            set(manifest),
            {
                "schema_version",
                "bundle_format",
                "bundle_id",
                "artifacts",
                "dataset_count",
                "resource_count",
                "dataset_ids_sha256",
                "builder",
                "policy",
                "normalization_counters",
            },
        )
        self.assertEqual(
            set(manifest["artifacts"]), set(layout.ARTIFACT_NAMES)
        )
        for name, descriptor in manifest["artifacts"].items():
            artifact_raw = (bundle / name).read_bytes()
            with gzip.open(bundle / name, "rb") as stream:
                expanded = stream.read()
            self.assertEqual(
                set(descriptor),
                {
                    "sha256",
                    "bytes",
                    "expanded_bytes",
                    "records",
                    "schema_version",
                    "media_type",
                },
            )
            self.assertEqual(
                descriptor["sha256"], hashlib.sha256(artifact_raw).hexdigest()
            )
            self.assertEqual(descriptor["bytes"], len(artifact_raw))
            self.assertEqual(descriptor["expanded_bytes"], len(expanded))
            self.assertEqual(expanded.count(b"\n"), descriptor["records"])
            self.assertEqual(artifact_raw[:2], b"\x1f\x8b")
            self.assertEqual(artifact_raw[4:8], b"\x00\x00\x00\x00")
            self.assertEqual(
                stat.S_IMODE((bundle / name).stat().st_mode), 0o400
            )
        self.assertEqual(
            stat.S_IMODE((bundle / layout.MANIFEST_NAME).stat().st_mode), 0o400
        )
        self.assertEqual(
            manifest["builder"]["source_sha256"],
            recipe_source_identity(identity.RECIPE_VERSION),
        )
        expected_ids = (UUID_1 + "\n").encode("ascii")
        self.assertEqual(
            manifest["dataset_ids_sha256"],
            hashlib.sha256(expected_ids).hexdigest(),
        )

    def test_the_reader_checks_the_manifest_against_the_datasets(self):
        source = self.write_jsonl([_dataset()])
        result = builder.build_bundle(source, self.output)
        folder = Path(result["bundle_path"])
        path = folder / layout.MANIFEST_NAME
        manifest = json.loads(path.read_bytes())
        del manifest["bundle_id"]
        counters = manifest["normalization_counters"].copy()
        for key in list(counters):
            if key.startswith("extent_"):
                del counters[key]
        counters["extent_file_coordinates"] = 1
        for key, value in (
            ("dataset_ids_sha256", "b" * 64),
            ("resource_count", 0),
            ("normalization_counters", counters),
        ):
            changed = {**manifest, key: value}
            digest = codec.sha256_bytes(codec.canonical_json(changed))
            raw = (
                codec.canonical_json({**changed, "bundle_id": digest}) + b"\n"
            )
            path.chmod(0o600)
            path.write_bytes(raw)
            path.chmod(0o400)
            folder = folder.rename(self.output / f"sha256-{digest}")
            path = folder / layout.MANIFEST_NAME
            with self.assertRaisesRegex(
                BundleError, "identity digest|resource count|extent counts"
            ):
                CatalogBundle.load(
                    folder,
                    expected_manifest_sha256=hashlib.sha256(raw).hexdigest(),
                )

    def test_reader_recomputes_shared_descriptions_across_records(self):
        source = self.write_jsonl([_dataset()])
        result = builder.build_bundle(source, self.output)
        with (
            mock.patch(
                "depositarai.catalog.bundle.repeated_descriptions",
                return_value={UUID_1: [0]},
            ),
            self.assertRaisesRegex(BundleError, "repeated descriptions"),
        ):
            CatalogBundle.load(
                result["bundle_path"],
                expected_manifest_sha256=result["manifest_sha256"],
            )

    def test_a_sealed_artifact_has_one_complete_record_per_line(self):
        path = self.base / "artifact.gz"
        for data in (b"{}", b"\n", b"{}\r\n"):
            raw = gzip.compress(data)
            path.write_bytes(raw)
            path.chmod(0o600)
            descriptor = {
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "records": 1,
                "expanded_bytes": len(data),
            }
            with self.assertRaisesRegex(BundleError, "exceeds its bounds"):
                sealed.read_artifact(path, descriptor)

    def test_a_sealed_catalog_cannot_grow_extra_files(self):
        result = builder.build_bundle(
            self.write_jsonl([_dataset()]), self.output
        )
        folder = Path(result["bundle_path"])
        folder.chmod(0o700)
        (folder / "extra").touch()
        folder.chmod(0o500)
        with self.assertRaises(BundleError):
            CatalogBundle.load(
                folder, expected_manifest_sha256=result["manifest_sha256"]
            )

    def test_one_dataset_cannot_appear_under_two_links(self):
        from depositarai.catalog import bundle

        result = builder.build_bundle(
            self.write_jsonl([_dataset(), _dataset(UUID_2, "other")]),
            self.output,
        )
        verify = bundle.verify_row

        def repeat_id(*args, **options):
            row = verify(*args, **options)
            return row._replace(
                document={**row.document, "dataset_id": UUID_1}
            )

        with (
            mock.patch.object(bundle, "verify_row", side_effect=repeat_id),
            self.assertRaisesRegex(BundleError, "duplicate datasets"),
        ):
            CatalogBundle.load(
                result["bundle_path"],
                expected_manifest_sha256=result["manifest_sha256"],
            )

    def test_a_sealed_artifact_must_have_the_declared_size_and_rows(self):
        result = builder.build_bundle(
            self.write_jsonl([_dataset()]), self.output
        )
        path = Path(result["bundle_path"]) / layout.DOCUMENTS_NAME
        descriptor = result["manifest"]["artifacts"][path.name]
        for field in ("bytes", "records", "expanded_bytes"):
            with self.assertRaises(BundleError):
                sealed.read_artifact(
                    path, {**descriptor, field: descriptor[field] + 1}
                )

        read = sealed._read_gzip_lines

        def replace(fd):
            lines = read(fd)
            path.rename(self.base / "old")
            path.write_bytes(b"new")
            path.chmod(0o400)
            return lines

        path.parent.chmod(0o700)
        with (
            mock.patch.object(sealed, "_read_gzip_lines", side_effect=replace),
            self.assertRaisesRegex(BundleError, "changed while reading"),
        ):
            sealed.read_artifact(path, descriptor)

    def test_bundle_rejects_same_size_artifact_rewrite_with_restored_mtime(
        self,
    ):
        for name in (layout.DOCUMENTS_NAME, layout.RESOURCE_CONTEXT_NAME):
            with self.subTest(name=name):
                root = self.base / f"of-{name}"
                root.mkdir(mode=0o700)
                report = builder.build_bundle(
                    self.write_jsonl([_dataset()]), root
                )
                bundle = Path(report["bundle_path"])
                digest = report["manifest_sha256"]
                CatalogBundle.load(bundle, expected_manifest_sha256=digest)
                self._rewrite(bundle / name)
                with self.assertRaisesRegex(
                    BundleError, "artifact digest differs from its manifest"
                ):
                    CatalogBundle.load(bundle, expected_manifest_sha256=digest)
        # The API reads this one artifact again after the start.
        with self.assertRaisesRegex(
            BundleError, "artifact digest differs from its manifest"
        ):
            file_texts(bundle, digest)

    def test_a_changed_report_does_not_change_the_policy(self):
        source = self.write_jsonl([_dataset()])
        report = builder.build_bundle(source, self.output)
        report["manifest"]["policy"]["selection"]["private"] = True
        CatalogBundle.load(
            Path(report["bundle_path"]),
            expected_manifest_sha256=report["manifest_sha256"],
        )
        second = self.base / "second"
        second.mkdir(mode=0o700)
        again = builder.build_bundle(source, second)
        self.assertEqual(again["manifest_sha256"], report["manifest_sha256"])

    def test_a_single_record_can_fill_the_artifact_budgets(self):
        with (
            mock.patch.multiple(
                storage, MAX_DOCUMENTS=1, MAX_DOCUMENT_LINE_BYTES=3
            ),
            mock.patch.multiple(
                sealed,
                MAX_DOCUMENTS=1,
                MAX_DOCUMENT_LINE_BYTES=3,
                MAX_ARTIFACT_EXPANDED_BYTES=3,
            ),
        ):
            fd = os.open(self.output, os.O_RDONLY)
            self.addCleanup(os.close, fd)
            size = storage.write_gzip_jsonl(fd, "one.gz", [{}])
            path = self.output / "one.gz"
            with mock.patch.object(
                layout, "MAX_ARTIFACT_COMPRESSED_BYTES", path.stat().st_size
            ):
                descriptor = storage._artifact_description(
                    fd, path.name, 1, 1, size
                )
            self.assertEqual(
                [b"{}"], sealed.read_artifact(path, descriptor)[0]
            )

    def test_rejects_output_artifacts_outside_importer_caps(self):
        source = self.write_jsonl([_dataset()], "output-cap.jsonl")
        with mock.patch.object(storage, "MAX_DOCUMENT_LINE_BYTES", 128):
            with self.assertRaisesRegex(policy.BundleError, "artifact record"):
                builder.build_bundle(source, self.output)
        with mock.patch.object(layout, "MAX_ARTIFACT_EXPANDED_BYTES", 128):
            with self.assertRaisesRegex(policy.BundleError, "expanded-size"):
                builder.build_bundle(source, self.output)
        with mock.patch.object(layout, "MAX_ARTIFACT_COMPRESSED_BYTES", 1):
            with self.assertRaisesRegex(policy.BundleError, "compressed-size"):
                builder.build_bundle(source, self.output)
