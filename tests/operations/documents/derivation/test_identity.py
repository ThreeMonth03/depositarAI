"""Check the identity of the operator, catalog, parser and resource keys."""

import json
from copy import deepcopy
from unittest.mock import patch

from depositarai.operations.documents import (
    batches,
    derivation,
    extractor,
)
from tests.operations.documents.operator_identity import IDENTITIES
from tests.support.derivation import IMAGE, DerivationFixture


class DerivationTests(DerivationFixture):
    def test_wrong_hashes_and_same_manifest_publish_nothing(self):
        variants = (
            {"expected_source_plan_sha256": "e" * 64},
            {"expected_plan_sha256": "e" * 64},
            {"bundle": self.a["bundle_path"]},
        )
        before = self.snapshot(self.target)
        for options in variants:
            with (
                self.subTest(options=options),
                self.assertRaises(derivation.DerivationError),
            ):
                self.derive(**options)
            self.assertEqual(before, self.snapshot(self.target))

    def test_alias_nested_and_symlink_roots_refuse_without_repair(self):
        alias = self.root / "alias"
        alias.symlink_to(self.origin, target_is_directory=True)
        for path in (self.origin, self.origin / "nested", alias):
            with (
                self.subTest(path=path),
                self.assertRaises(derivation.DerivationError),
            ):
                self.derive(state_root=path)
        self.assertFalse((self.origin / "nested").exists())

    def test_alternate_source_checkout_cannot_label_the_operator(self):
        with patch.object(batches, "_state") as state:
            with self.assertRaisesRegex(
                derivation.DerivationError, "operator_changed"
            ):
                self.derive(source_root=self.root)
            state.assert_not_called()

    def test_root_identity_refuses_before_state_or_source_validation(self):
        for name in IDENTITIES:
            with (
                self.subTest(name=name),
                patch.object(extractor.os, name, return_value=0),
            ):
                with patch.object(batches, "_state") as state:
                    with self.assertRaisesRegex(
                        extractor.ExtractorError, "must_be_nonroot"
                    ):
                        self.derive()
                    state.assert_not_called()

    def test_resource_key_drift_refuses_before_profile_publication(self):
        changes = (
            ("url", "https://data.depositar.io/fixture/changed.csv"),
            ("format", "PDF"),
            ("size", 999),
            ("last_modified", "2026-10-02"),
            ("hash", "changed"),
            ("metadata_modified", "2026-10-02T00:00:00Z"),
        )
        for index, (key, value) in enumerate(changes):
            rows = deepcopy(self.rows)
            rows[0]["resources"][0][key] = value
            self.b = self.build(str(index + 4), rows=rows)
            self.target = self.root / ("key-target-" + str(index))
            self.bplan = self.prepare(self.b, self.target)
            with self.subTest(key=key):
                with self.assertRaisesRegex(
                    derivation.DerivationError, "identity_changed"
                ):
                    self.derive()
                self.assertEqual(
                    list((self.target / "profiles").iterdir()), []
                )

    def test_parser_identity_and_policy_drift_refuse(self):
        self.write(
            self.target / "tool.json",
            dict(IMAGE, image_id="sha256:" + "c" * 64),
        )
        with self.assertRaisesRegex(
            derivation.DerivationError, "identity_changed"
        ):
            self.derive()
        (self.target / "tool.json").unlink()
        with patch.object(extractor, "source_identity", return_value="d" * 64):
            with self.assertRaisesRegex(
                derivation.DerivationError, "identity_changed"
            ):
                self.derive()
        self.target = self.root / "different-policy"
        self.bplan = batches.prepare(
            self.b["bundle_path"],
            self.b["manifest_sha256"],
            self.target,
            self.selection,
            header_policy="absent",
        )["plan_sha256"]
        with self.assertRaisesRegex(
            derivation.DerivationError, "identity_changed"
        ):
            self.derive()

    def test_future_acquisition_time_is_not_renewed_or_accepted(self):
        identifier = self.ids[0]
        old = self.profile(self.origin, identifier)
        old["source"]["acquired_at"] = 9999999999
        self.replace_profile(identifier, old)
        record = next(
            p
            for p in (self.origin / "acquisition").glob("resource-*.json")
            if json.loads(p.read_bytes())["source"]["resource_id"]
            == identifier
        )
        value = json.loads(record.read_bytes())
        value["acquired_at"] = old["source"]["acquired_at"]
        self.write(record, value)
        before = self.snapshot(self.origin)
        with self.assertRaisesRegex(
            derivation.DerivationError, "identity_changed"
        ):
            self.derive()
        self.assertEqual(self.snapshot(self.origin), before)
        self.assertEqual(list((self.target / "profiles").iterdir()), [])
