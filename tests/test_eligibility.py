"""The withdrawal list accepts only its canonical form and fails closed."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from depositarai import eligibility
from depositarai.api.shared import catalog, setup_errors

ID = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
ENTRY = {"evidence": "private", "observed_at": "2026-12-05T12:00:00Z"}


def raw(value):
    return (
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        + b"\n"
    )


class FormatTests(unittest.TestCase):
    def test_canonical_bytes_round_trip_and_hash_is_the_version(self):
        encoded = eligibility.encode(3, {OTHER: ENTRY, ID: ENTRY})
        parsed = eligibility.parse(encoded)
        self.assertEqual(frozenset({ID, OTHER}), parsed.ids)
        self.assertEqual(
            {
                "version": 3,
                "sha256": hashlib.sha256(encoded).hexdigest(),
                "count": 2,
            },
            parsed.report(),
        )
        # Equal lists encode to equal bytes whatever the input order.
        self.assertEqual(
            encoded, eligibility.encode(3, {ID: ENTRY, OTHER: ENTRY})
        )
        with self.assertRaises(TypeError):
            parsed.datasets[ID] = ENTRY

    def test_empty_versions(self):
        self.assertEqual(0, eligibility.EMPTY.report()["count"])
        # A later version may be empty again after every restoration.
        self.assertEqual(
            4, eligibility.parse(eligibility.encode(4, {})).version
        )
        with self.assertRaises(eligibility.EligibilityError):
            eligibility.parse(eligibility.encode(0, {ID: ENTRY}))

    def test_other_shapes_encodings_and_values_are_refused(self):
        good = {
            "schema_version": 1,
            "version": 1,
            "datasets": {ID: ENTRY},
        }
        invalid = [
            b"",
            b"[]\n",
            raw(good)[:-1],
            json.dumps(good, sort_keys=True).encode() + b"\n",
            raw(good).replace(b"{", b"{ ", 1),
            raw({**good, "extra": 1}),
            raw({**good, "schema_version": 2}),
            raw({**good, "version": -1}),
            raw({**good, "version": True}),
            raw({**good, "version": 1.0}),
            raw({**good, "version": 2**53}),
            raw({**good, "datasets": []}),
            raw({**good, "datasets": {"A" * 8 + ID[8:]: ENTRY}}),
            raw({**good, "datasets": {"not-a-uuid": ENTRY}}),
            raw({**good, "datasets": {ID: {**ENTRY, "evidence": "gone"}}}),
            raw({**good, "datasets": {ID: {**ENTRY, "source": "x"}}}),
            raw(
                {
                    **good,
                    "datasets": {
                        ID: {**ENTRY, "observed_at": "2026-12-05 12:00:00"}
                    },
                }
            ),
            raw(good).replace(b'"}}', b'"},}'),
            b'{"datasets":{},"datasets":{},"schema_version":1,"version":1}\n',
            b"\xef\xbb\xbf" + raw(good),
            b"x" * (eligibility.MAX_BYTES + 1),
        ]
        for value in invalid:
            with self.subTest(value=value[:80]):
                with self.assertRaises(eligibility.EligibilityError):
                    eligibility.parse(value)
        self.assertEqual(1, eligibility.parse(raw(good)).version)

    def test_list_size_is_bounded(self):
        datasets = {
            f"00000000-0000-4000-8000-{index:012d}": ENTRY
            for index in range(eligibility.MAX_DATASETS + 1)
        }
        with self.assertRaises(eligibility.EligibilityError):
            eligibility.parse(eligibility.encode(1, datasets))


class ReaderTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / eligibility.FILE_NAME
        self.reader = eligibility.Reader(self.root)

    def test_mount_requires_an_explicit_list(self):
        for reader in (self.reader, eligibility.Reader(self.root / "absent")):
            with (
                self.subTest(root=reader.root),
                self.assertRaisesRegex(
                    eligibility.EligibilityError, "eligibility_unavailable"
                ),
            ):
                reader.current()
        self.path.write_bytes(eligibility.encode(0, {}))
        self.assertEqual(eligibility.EMPTY, self.reader.current())

    def test_the_log_names_what_is_wrong_with_a_list(self):
        settings = Mock(eligibility_root=self.root)
        good = eligibility.encode(1, {ID: ENTRY})
        self.addCleanup(catalog.clear)
        # An earlier test can have logged the first reason already.
        self.enterContext(patch.dict(setup_errors._reasons, clear=True))
        with self.assertLogs(setup_errors.LOGGER) as logs:
            for raw in (
                None,
                good[:-1],
                good[:-1],
                good.replace(b'"schema_version":1', b'"schema_version":2'),
                good.replace(ID.encode(), b"geheim"),
                b"{",
            ):
                if raw is not None:
                    self.path.write_bytes(raw)
                with self.assertRaises(eligibility.EligibilityError):
                    catalog.withdrawals(settings)
            self.path.write_bytes(good)
            self.assertEqual({ID}, catalog.withdrawals(settings).ids)
        self.assertEqual(
            [
                "eligibility_unavailable: withdrawn.json is missing",
                "expected sorted keys, no spaces and one line break at the "
                "end",
                "expected schema_version 1, a whole version, and at most "
                "10000 datasets, none in version 0",
                "entry 1 of datasets: expected a dataset ID with evidence "
                "(manual, not_found, private) and observed_at such as "
                "2026-01-31T09:00:00Z",
                "expected valid JSON",
            ],
            [
                record.getMessage().removeprefix("withdrawal list: ")
                for record in logs.records
            ],
        )

    def test_replacement_applies_on_the_next_call(self):
        self.path.write_bytes(eligibility.encode(1, {ID: ENTRY}))
        self.assertEqual(frozenset({ID}), self.reader.current().ids)
        # Same size and possibly the same timestamp; the bytes differ.
        self.path.write_bytes(eligibility.encode(1, {OTHER: ENTRY}))
        self.assertEqual(frozenset({OTHER}), self.reader.current().ids)
        replacement = self.root / "next"
        replacement.write_bytes(eligibility.encode(2, {}))
        replacement.replace(self.path)
        self.assertEqual(0, self.reader.current().report()["count"])

    def test_invalid_replacement_fails_closed_instead_of_keeping_old(self):
        self.path.write_bytes(eligibility.encode(1, {ID: ENTRY}))
        self.reader.current()
        self.path.write_bytes(b"{}\n")
        for _ in range(2):
            with self.assertRaises(eligibility.EligibilityError):
                self.reader.current()


if __name__ == "__main__":
    unittest.main()
