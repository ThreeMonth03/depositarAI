"""Frozen resource sets authenticate references without scanning private
caches."""

import hashlib
import json
import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from depositarai import private_io
from depositarai.operations.documents import controller, sets
from tests.support.document_storage import external_storage


class DocumentSetTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(external_storage(self.root))
        self.fd = private_io.open_directory(self.root)
        self.addCleanup(os.close, self.fd)
        self.rows = [
            {
                "dataset_id": "00000000-0000-4000-8000-%012x" % index,
                "resource_id": "10000000-0000-4000-8000-%012x" % index,
                "profile_sha256": "%064x" % index,
            }
            for index in (1, 2)
        ]

    def publish(self, rows=None, failures=None):
        result = sets.publish(
            self.fd,
            "a" * 64,
            "b" * 64,
            self.rows if rows is None else rows,
            failures or [],
        )
        return self.root / result["profile_set_file"]

    def test_sorted_content_addressed_publication_is_idempotent_and_copied(
        self,
    ):
        path = self.publish(list(reversed(self.rows)))
        record, digest = sets.read(path)
        self.assertEqual(self.rows, record["profiles"])
        self.assertEqual(self.publish(), path)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
        self.assertEqual("profile-set-" + digest + ".json", path.name)
        self.assertEqual(0o600, path.stat().st_mode & 0o777)
        validated = sets.validate(record)
        validated["profiles"][0]["dataset_id"] = "changed"
        self.assertEqual(self.rows, record["profiles"])

    def test_failure_only_set_is_explicit_and_duplicate_ids_are_rejected(self):
        failure = {
            key: self.rows[0][key] for key in ("dataset_id", "resource_id")
        }
        failure["code"] = "document_source_failed"
        record, _ = sets.read(self.publish([], [failure]))
        self.assertEqual([failure], record["failures"])
        with self.assertRaises(sets.ProfileSetError):
            self.publish(self.rows, [failure])
        changed = deepcopy(self.rows[0])
        changed["profile_sha256"] = "c" * 64
        with self.assertRaises(sets.ProfileSetError):
            self.publish([self.rows[0], changed])

    def test_closed_schema_and_canonical_order_are_required(self):
        record, _ = sets.read(self.publish())
        variants = []
        for key, value in (
            ("schema_version", True),
            ("source_sha256", "B" * 64),
            ("path", "../profile.json"),
        ):
            changed = deepcopy(record)
            changed[key] = value
            variants.append(changed)
        changed = deepcopy(record)
        changed["profiles"].reverse()
        variants.append(changed)
        for changed in variants:
            with self.subTest(changed=changed):
                with self.assertRaises(sets.ProfileSetError):
                    sets.validate(changed)

    def test_private_file_canonical_bytes_hash_and_links_are_checked(self):
        path = self.publish()
        original = path.read_bytes()
        for raw in (
            original + b" ",
            original.replace(b'"schema_version":1', b'"schema_version":true'),
        ):
            path.write_bytes(raw)
            with self.assertRaises(sets.ProfileSetError):
                sets.read(path)
        path.write_bytes(original)
        path.chmod(0o644)
        with self.assertRaises(sets.ProfileSetError):
            sets.read(path)
        path.chmod(0o600)
        link = self.root / ("profile-set-" + "f" * 64 + ".json")
        link.symlink_to(path)
        with self.assertRaises(sets.ProfileSetError):
            sets.read(link)
        link.unlink()
        os.link(path, link)
        with self.assertRaises(sets.ProfileSetError):
            sets.read(path)

    def test_record_is_canonical_and_named_after_its_digest(self):
        canonical = self.publish().read_bytes()
        record = json.loads(canonical)
        spaced = json.dumps(record, sort_keys=True).encode()
        invalid = private_io.canonical({**record, "schema_version": 2})
        for raw, name in (
            (spaced, "profile-set-{}.json"),
            (invalid, "profile-set-{}.json"),
            (canonical, "{}.json"),
            (canonical, "profile-set-" + "f" * 64 + ".json"),
        ):
            path = self.root / name.format(hashlib.sha256(raw).hexdigest())
            path.write_bytes(raw)
            path.chmod(0o600)
            with (
                self.subTest(name=name),
                self.assertRaises(sets.ProfileSetError),
            ):
                sets.read(path)

    def test_file_with_another_name_is_refused_without_reading_it(self):
        digest = "f" * 64
        for prefix, name in (
            ("", "record.json"),
            ("", f"profile-set-{digest}.json"),
            ("", f"{digest.upper()}.json"),
            ("profile-set-", f"{digest}.json"),
            ("profile-set-", f"profile-set-{digest}.json\n"),
        ):
            with (
                self.subTest(prefix=prefix, name=name),
                patch.object(private_io, "open_directory") as opened,
                self.assertRaisesRegex(ValueError, "not named"),
            ):
                controller.read_named_record(self.root / name, prefix, 1)
            opened.assert_not_called()

    def test_record_is_bounded_and_its_folder_stays_in_place(self):
        path = self.publish()
        limit = path.stat().st_size - 1
        with (
            patch.object(sets, "MAX_SET_BYTES", limit),
            self.assertRaises(sets.ProfileSetError),
        ):
            sets.read(path)
        moved = self.root.with_name(self.root.name + "-moved")
        read = private_io.read_file

        def read_and_replace(*arguments, **options):
            raw = read(*arguments, **options)
            self.root.rename(moved)
            self.root.mkdir(mode=0o700)
            return raw

        with (
            patch.object(private_io, "read_file", read_and_replace),
            self.assertRaises(sets.ProfileSetError),
        ):
            sets.read(path)
        self.root.rmdir()
        moved.rename(self.root)
        self.assertEqual(path, self.root / path.name)
        sets.read(path)

    def test_outside_git_and_private_parent_are_required(self):
        path = self.publish()
        (self.root / ".git").mkdir()
        with self.assertRaises(sets.ProfileSetError):
            sets.read(path)
        (self.root / ".git").rmdir()
        self.root.chmod(0o755)
        with self.assertRaises(sets.ProfileSetError):
            sets.read(path)
        self.root.chmod(0o700)

    def test_count_and_byte_limits_fail_before_publication(self):
        with patch.object(sets, "MAX_SELECTED", 1):
            with self.assertRaisesRegex(
                sets.ProfileSetError, "limit_exceeded"
            ):
                self.publish()
        with patch.object(sets, "MAX_SET_BYTES", 64):
            with self.assertRaisesRegex(
                sets.ProfileSetError, "limit_exceeded"
            ):
                self.publish()
        self.assertEqual([], list(self.root.iterdir()))

    def test_existing_content_addressed_file_cannot_be_overwritten(self):
        path = self.publish()
        path.write_bytes(b"{}\n")
        with self.assertRaisesRegex(sets.ProfileSetError, "conflict"):
            self.publish()
        self.assertEqual(b"{}\n", path.read_bytes())
