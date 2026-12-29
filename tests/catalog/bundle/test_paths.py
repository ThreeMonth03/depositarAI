"""Check that input and output paths stay bound to their original folders."""

import json
import os
from pathlib import Path
from unittest import mock

from depositarai.catalog.build import (
    builder,
    policy,
    storage,
)
from tests.support.catalog_bundle import BundleFixture, _dataset


class CatalogBundleTests(BundleFixture):
    def test_rejects_symlink_hardlink_and_writable_input(self):
        source = self.write_jsonl([_dataset()], "source.jsonl")
        symlink = self.base / "source-link.jsonl"
        symlink.symlink_to(source)
        with self.assertRaisesRegex(policy.BundleError, "symlink"):
            builder.build_bundle(symlink, self.output)

        hardlink = self.base / "source-hardlink.jsonl"
        os.link(source, hardlink)
        with self.assertRaisesRegex(policy.BundleError, "hard-linked"):
            builder.build_bundle(source, self.output)
        hardlink.unlink()

        source.chmod(0o666)
        with self.assertRaisesRegex(
            policy.BundleError, "group/world writable"
        ):
            builder.build_bundle(source, self.output)

    def test_rejects_unsafe_output_root_and_redirected_bundle(self):
        source = self.write_jsonl([_dataset()], "source.jsonl")
        unsafe = self.base / "unsafe"
        unsafe.mkdir(mode=0o755)
        unsafe.chmod(0o755)
        with self.assertRaisesRegex(policy.BundleError, "0700"):
            builder.build_bundle(source, unsafe)

        root_link = self.base / "root-link"
        root_link.symlink_to(self.output, target_is_directory=True)
        with self.assertRaisesRegex(policy.BundleError, "symlink"):
            builder.build_bundle(source, root_link)

        nested_source = self.output / "nested-source.jsonl"
        nested_source.write_bytes(source.read_bytes())
        nested_source.chmod(0o600)
        with self.assertRaisesRegex(
            policy.BundleError, "inside the output root"
        ):
            builder.build_bundle(nested_source, self.output)
        nested_source.unlink()

        result = builder.build_bundle(source, self.output)
        redirected_root = self.base / "redirected"
        redirected_root.mkdir(mode=0o700)
        redirected = redirected_root / Path(result["bundle_path"]).name
        redirected.symlink_to(result["bundle_path"], target_is_directory=True)
        with self.assertRaisesRegex(policy.BundleError, "safe directory"):
            builder.build_bundle(source, redirected_root)

    def test_source_leaf_is_opened_relative_to_its_pinned_parent(self):
        source_parent = self.base / "source-parent"
        source_parent.mkdir(mode=0o700)
        source = source_parent / "snapshot.jsonl"
        source.write_bytes(
            json.dumps(
                _dataset(slug="pinned-source"), separators=(",", ":")
            ).encode("utf-8")
            + b"\n"
        )
        source.chmod(0o600)

        redirected_parent = self.base / "redirected-source-parent"
        redirected_parent.mkdir(mode=0o700)
        redirected = redirected_parent / source.name
        redirected.write_bytes(
            json.dumps(
                _dataset(slug="redirected-source"), separators=(",", ":")
            ).encode("utf-8")
            + b"\n"
        )
        redirected.chmod(0o600)
        pinned_parent = self.base / "pinned-source-parent"

        original = storage._open_directory_chain
        swapped = False

        def swap_after_parent_open(path: str, description: str):
            nonlocal swapped
            descriptor = original(path, description)
            if path == str(source_parent) and not swapped:
                source_parent.rename(pinned_parent)
                source_parent.symlink_to(
                    redirected_parent, target_is_directory=True
                )
                swapped = True
            return descriptor

        try:
            with mock.patch.object(
                storage,
                "_open_directory_chain",
                side_effect=swap_after_parent_open,
            ):
                result = builder.build_bundle(source, self.output)
        finally:
            if source_parent.is_symlink():
                source_parent.unlink()
            if pinned_parent.exists():
                pinned_parent.rename(source_parent)

        corpus = self.read_jsonl(
            Path(result["bundle_path"]) / "corpus.v2.jsonl.gz"
        )[0]
        self.assertEqual("pinned-source", corpus["name"])

    def test_output_writes_stay_on_pinned_root_after_ancestor_swap(self):
        source = self.write_jsonl(
            [_dataset(slug="fd-target")], "fd-target.jsonl"
        )
        managed_parent = self.base / "managed-parent"
        managed_parent.mkdir(mode=0o700)
        output = managed_parent / "bundles"
        output.mkdir(mode=0o700)
        redirected_parent = self.base / "redirected-output-parent"
        redirected_parent.mkdir(mode=0o700)
        redirected_output = redirected_parent / "bundles"
        redirected_output.mkdir(mode=0o700)
        pinned_parent = self.base / "pinned-output-parent"

        original = storage._open_output_root

        def swap_after_root_open(path: str):
            descriptor = original(path)
            managed_parent.rename(pinned_parent)
            managed_parent.symlink_to(
                redirected_parent, target_is_directory=True
            )
            return descriptor

        try:
            with mock.patch.object(
                storage,
                "_open_output_root",
                side_effect=swap_after_root_open,
            ):
                result = builder.build_bundle(source, output)
            self.assertFalse(
                any(
                    path.name.startswith("sha256-")
                    for path in redirected_output.iterdir()
                )
            )
            self.assertTrue(
                any(
                    path.name.startswith("sha256-")
                    for path in (pinned_parent / "bundles").iterdir()
                )
            )
        finally:
            if managed_parent.is_symlink():
                managed_parent.unlink()
            if pinned_parent.exists():
                pinned_parent.rename(managed_parent)

        self.assertTrue(Path(result["bundle_path"]).is_dir())
