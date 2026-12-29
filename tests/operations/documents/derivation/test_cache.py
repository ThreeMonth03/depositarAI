"""Check the integrity and availability of the original bodies and results."""

import json
import os

from depositarai.operations.documents import (
    batches,
    cache,
    derivation,
)
from tests.support.derivation import DerivationFixture


class DerivationTests(DerivationFixture):
    def test_terminal_profile_cache_faults_have_no_fallback(self):
        for status in ("unsupported_format", "parse_error"):
            for fault in ("missing_body", "missing_extraction", "result_hash"):
                with self.subTest(status=status, fault=fault):
                    self.terminal_profiles(selected={status})
                    identifier = next(
                        key
                        for key, value in self.terminal_statuses.items()
                        if value == status
                    )
                    profile = self.profile(self.origin, identifier)
                    body_sha = profile["source"]["content_sha256"]
                    paths = [
                        path
                        for path in (self.origin / "extractions").iterdir()
                        if json.loads(path.read_bytes())["result"][
                            "input_sha256"
                        ]
                        == body_sha
                    ]
                    self.assertEqual(len(paths), 1)
                    if fault == "missing_body":
                        (
                            self.origin
                            / "acquisition"
                            / cache.body_name(body_sha)
                        ).unlink()
                    elif fault == "missing_extraction":
                        paths[0].unlink()
                    else:
                        value = json.loads(paths[0].read_bytes())
                        value["result"]["input_sha256"] = "e" * 64
                        self.write(paths[0], value)
                    before = self.snapshot(self.origin)
                    with self.assertRaises(derivation.DerivationError):
                        self.derive()
                    self.assertEqual(self.snapshot(self.origin), before)
                    self.assertEqual(
                        list((self.target / "profiles").iterdir()), []
                    )
                    self.assertEqual(
                        list((self.target / "outcomes").iterdir()), []
                    )

    def test_source_profile_corruption_is_not_repaired(self):
        path = next((self.origin / "profiles").iterdir())
        original = json.loads(path.read_bytes())
        original["source"]["acquired_at"] += 1
        self.write(path, original)
        before = self.snapshot(self.origin)
        with self.assertRaises(derivation.DerivationError):
            self.derive()
        self.assertEqual(before, self.snapshot(self.origin))

    def test_body_corruption_and_absence_have_no_fallback(self):
        first = self.profile(self.origin, self.ids[0])
        path = (
            self.origin
            / "acquisition"
            / cache.body_name(first["source"]["content_sha256"])
        )
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(
            derivation.DerivationError, "cache_invalid"
        ):
            self.derive()
        path.unlink()
        with self.assertRaisesRegex(
            derivation.DerivationError, "cache_invalid"
        ):
            self.derive()
        self.assertEqual(list((self.target / "profiles").iterdir()), [])

    def test_missing_extraction_refuses_without_parser_or_write(self):
        for path in (self.origin / "extractions").iterdir():
            path.unlink()
        with self.assertRaisesRegex(
            derivation.DerivationError, "cache_missing"
        ):
            self.derive()
        self.assertEqual(list((self.target / "profiles").iterdir()), [])

    def test_invalid_extraction_is_not_recomputed(self):
        for path in (self.origin / "extractions").iterdir():
            value = json.loads(path.read_bytes())
            value["identity"]["encoding"] = "cp950"
            self.write(path, value)
        with self.assertRaisesRegex(
            derivation.DerivationError, "cache_invalid"
        ):
            self.derive()
        self.assertEqual(list((self.target / "profiles").iterdir()), [])

    def test_unsafe_source_body_is_refused_without_publication(self):
        first = self.profile(self.origin, self.ids[0])
        path = (
            self.origin
            / "acquisition"
            / cache.body_name(first["source"]["content_sha256"])
        )
        path.chmod(0o644)
        with self.assertRaisesRegex(
            derivation.DerivationError, "cache_invalid"
        ):
            self.derive()
        self.assertEqual(list((self.target / "profiles").iterdir()), [])

    def test_missing_receipt_remains_pending_without_download(self):
        for path in (self.origin / "acquisition").glob("resource-*.json"):
            path.unlink()
        with self.assertRaisesRegex(
            derivation.DerivationError, "cache_missing"
        ):
            self.derive()
        self.assertEqual(
            batches.status(self.target, self.bplan)["pending_count"], 3
        )

    def test_linked_source_body_cannot_be_reused(self):
        first = self.profile(self.origin, self.ids[0])
        path = (
            self.origin
            / "acquisition"
            / cache.body_name(first["source"]["content_sha256"])
        )
        os.link(path, self.root / "body-alias")
        with self.assertRaisesRegex(
            derivation.DerivationError, "cache_invalid"
        ):
            self.derive()
        self.assertEqual(list((self.target / "profiles").iterdir()), [])
