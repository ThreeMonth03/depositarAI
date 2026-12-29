"""Check deterministic publication, recovery and reuse of bundles."""

import contextlib
import errno
import io
import json
import os
import stat
from pathlib import Path
from unittest import mock

from depositarai.catalog import layout
from depositarai.catalog.build import (
    builder,
    cli,
    policy,
    storage,
)
from depositarai.catalog.bundle import CatalogBundle
from tests.support.catalog_bundle import (
    UUID_1,
    UUID_2,
    BundleFixture,
    _dataset,
)


class CatalogBundleTests(BundleFixture):
    def test_build_cli_prints_only_a_bounded_summary(self):
        source = self.write_jsonl([_dataset()], "cli.jsonl")
        standard_output = io.StringIO()
        standard_error = io.StringIO()
        with (
            contextlib.redirect_stdout(standard_output),
            contextlib.redirect_stderr(standard_error),
        ):
            status_code = cli.main(
                [
                    "build",
                    "--input",
                    str(source),
                    "--output-root",
                    str(self.output),
                ]
            )
        summary = json.loads(standard_output.getvalue())
        self.assertEqual(status_code, 0)
        self.assertEqual(standard_error.getvalue(), "")
        self.assertEqual(summary["dataset_count"], 1)
        self.assertRegex(summary["bundle_id"], r"^[0-9a-f]{64}$")
        self.assertRegex(summary["manifest_sha256"], r"^[0-9a-f]{64}$")
        self.assertNotIn("documents", summary)

    def test_deterministic_across_input_order_and_idempotent(self):
        first = _dataset(UUID_1, "one")
        second = _dataset(UUID_2, "two")
        source_a = self.write_jsonl([second, first], "a.jsonl")
        source_b = self.write_jsonl(
            [first, second], "b.jsonl.gz", compressed=True
        )

        result_a = builder.build_bundle(source_a, self.output)
        bytes_before = {
            name: (Path(result_a["bundle_path"]) / name).read_bytes()
            for name in layout.ARTIFACT_NAMES + (layout.MANIFEST_NAME,)
        }
        result_b = builder.build_bundle(source_b, self.output)

        self.assertEqual(result_a["bundle_id"], result_b["bundle_id"])
        self.assertEqual(result_a["bundle_path"], result_b["bundle_path"])
        self.assertFalse(result_b["created"])
        for name, expected in bytes_before.items():
            self.assertEqual(
                (Path(result_b["bundle_path"]) / name).read_bytes(), expected
            )

    def test_lost_rename_reply_preserves_the_published_bundle(self):
        source = self.write_jsonl([_dataset()])
        rename = storage.rename_noreplace

        def lose_reply(*args):
            rename(*args)
            raise OSError("lost reply")

        with (
            mock.patch.object(storage, "rename_noreplace", lose_reply),
            self.assertRaises(OSError),
        ):
            builder.build_bundle(source, self.output)

        [published] = self.output.glob("sha256-*")
        self.assertEqual(0o500, stat.S_IMODE(published.stat().st_mode))
        retry = builder.build_bundle(source, self.output)
        self.assertFalse(retry["created"])
        CatalogBundle.load(
            published, expected_manifest_sha256=retry["manifest_sha256"]
        )

    def test_ceph_compatible_publish_is_fail_closed_and_idempotent(self):
        source = self.write_jsonl([_dataset()], "ceph.jsonl")
        with mock.patch.object(
            storage,
            "rename_noreplace",
            side_effect=OSError(errno.EINVAL, "operation unsupported"),
        ):
            first = builder.build_bundle(source, self.output)
            second = builder.build_bundle(source, self.output)
        destination = Path(first["bundle_path"])
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(0o500, stat.S_IMODE(destination.stat().st_mode))
        self.assertEqual(
            set(layout.ARTIFACT_NAMES + (layout.MANIFEST_NAME,)),
            {path.name for path in destination.iterdir()},
        )

    def test_artifact_mutation_after_manifest_hash_is_caught_before_publish(
        self,
    ):
        source = self.write_jsonl([_dataset()], "mutation.jsonl")
        original = storage._artifact_description
        calls = 0

        def mutate_after_hash(
            directory_fd: int,
            name: str,
            records: int,
            schema_version: int,
            expanded_bytes: int,
        ):
            nonlocal calls
            result = original(
                directory_fd, name, records, schema_version, expanded_bytes
            )
            calls += 1
            if calls == 1:
                os.chmod(name, 0o600, dir_fd=directory_fd)
                descriptor = os.open(
                    name, os.O_WRONLY | os.O_APPEND, dir_fd=directory_fd
                )
                try:
                    os.write(descriptor, b"changed-after-hash")
                finally:
                    os.close(descriptor)
                os.chmod(name, 0o400, dir_fd=directory_fd)
            return result

        with mock.patch.object(
            storage,
            "_artifact_description",
            side_effect=mutate_after_hash,
        ):
            with self.assertRaisesRegex(
                policy.BundleError, "artifact does not match"
            ):
                builder.build_bundle(source, self.output)
        self.assertFalse(
            any(
                path.name.startswith("sha256-")
                for path in self.output.iterdir()
            )
        )

    def test_missing_renameat2_and_enosys_use_portable_publication(self):
        for index, failure in enumerate(
            (
                OSError(errno.ENOSYS, "missing syscall"),
                OSError(errno.EINVAL, "unsupported filesystem"),
            ),
            1,
        ):
            with self.subTest(error=failure.errno):
                output = self.base / ("portable-%d" % index)
                output.mkdir(mode=0o700)
                source = self.write_jsonl(
                    [_dataset(slug="portable-%d" % index)],
                    "portable-%d.jsonl" % index,
                )
                with mock.patch.object(
                    storage, "rename_noreplace", side_effect=failure
                ):
                    result = builder.build_bundle(source, output)
                self.assertTrue(result["created"])
                self.assertEqual(
                    0o500,
                    stat.S_IMODE(Path(result["bundle_path"]).stat().st_mode),
                )

    def test_a_build_cannot_reuse_a_changed_manifest_or_extra_file(self):
        source = self.write_jsonl([_dataset()])
        result = builder.build_bundle(source, self.output)
        bundle = Path(result["bundle_path"])
        bundle.chmod(0o700)
        with self.assertRaises(policy.BundleError):
            builder.build_bundle(source, self.output)
        extra = bundle / "extra"
        extra.touch()
        bundle.chmod(0o500)
        with self.assertRaises(policy.BundleError):
            builder.build_bundle(source, self.output)
        bundle.chmod(0o700)
        extra.unlink()
        bundle.chmod(0o500)
        self._rewrite(bundle / layout.MANIFEST_NAME)
        with self.assertRaises(policy.BundleError):
            builder.build_bundle(source, self.output)

    def test_existing_bundle_is_verified_not_overwritten(self):
        source = self.write_jsonl([_dataset()], "source.jsonl")
        result = builder.build_bundle(source, self.output)
        bundle = Path(result["bundle_path"])
        artifact = bundle / "corpus.v2.jsonl.gz"
        bundle.chmod(0o700)
        artifact.chmod(0o600)
        with artifact.open("ab") as stream:
            stream.write(b"corrupt")
        artifact.chmod(0o400)
        bundle.chmod(0o500)

        with self.assertRaisesRegex(
            policy.BundleError, "artifact does not match"
        ):
            builder.build_bundle(source, self.output)
