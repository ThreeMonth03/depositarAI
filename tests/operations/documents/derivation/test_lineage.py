"""Check that lineage precedes publication and survives interruptions."""

import json
from unittest.mock import patch

from depositarai.operations.documents import (
    batches,
    controller,
    derivation,
)
from tests.support.derivation import REVISION, DerivationFixture


class DerivationTests(DerivationFixture):
    def test_unsupported_profile_fields_cannot_supply_lineage(self):
        profile = self.profile(self.origin, self.ids[0])
        profile["lineage"] = {"schema_version": 2}
        self.replace_profile(self.ids[0], profile)
        with self.assertRaises(derivation.DerivationError):
            self.derive()
        self.assertEqual(list((self.target / "profiles").iterdir()), [])

    def test_derive_preserves_origin_and_records_real_new_provenance(self):
        before = self.snapshot(self.origin)
        report = self.derive()
        self.assertEqual(report["derived_count"], 3)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["fresh_acquisitions"], 0)
        self.assertEqual(
            report["verified_body_bytes"], 2 * len(self.csv) + len(self.pdf)
        )
        self.assertEqual(self.snapshot(self.origin), before)
        self.assertEqual(
            batches.status(self.target, self.bplan)["status"], "completed"
        )
        proofs = list((self.target / "derivations").iterdir())
        self.assertEqual(len(proofs), 3)
        for identifier in self.ids:
            old, new = (
                self.profile(self.origin, identifier),
                self.profile(self.target, identifier),
            )
            self.assertEqual(old["result"], new["result"])
            self.assertEqual(
                old["source"]["acquired_at"], new["source"]["acquired_at"]
            )
            self.assertEqual(
                new["source"]["catalog_manifest_sha256"],
                self.b["manifest_sha256"],
            )
        proof = json.loads(proofs[0].read_bytes())
        self.assertEqual(proof["operator_revision"], REVISION)
        self.assertEqual(proof["original_acquired_at"], 100)
        self.assertFalse(proof["fresh_acquisition"])
        self.assertFalse(proof["parser_executed"])
        self.assertNotIn("https://", json.dumps(report))
        self.assertNotIn("fixtureValue", json.dumps(report))

    def test_lineage_is_durable_before_profile_or_outcome(self):
        actual = controller.publish_profile
        observed = []

        def publish(profiles, profile):
            proofs = [
                json.loads(p.read_bytes())
                for p in (self.target / "derivations").iterdir()
            ]
            sha = controller.digest(profile)
            self.assertTrue(
                any(p["target_profile_sha256"] == sha for p in proofs)
            )
            self.assertFalse(
                (
                    self.target
                    / "outcomes"
                    / (profile["source"]["resource_id"] + ".json")
                ).exists()
            )
            observed.append(sha)
            return actual(profiles, profile)

        with patch.object(controller, "publish_profile", side_effect=publish):
            self.derive()
        self.assertEqual(len(observed), 3)

    def test_interruption_preserves_lineage_and_resumes_without_overwrite(
        self,
    ):
        actual = controller.publish_profile

        def interrupted(*args):
            actual(*args)
            raise KeyboardInterrupt

        with patch.object(
            controller, "publish_profile", side_effect=interrupted
        ):
            with self.assertRaises(KeyboardInterrupt):
                self.derive()
        self.assertEqual(list((self.target / "outcomes").iterdir()), [])
        evidence = self.snapshot(self.target / "derivations")
        self.assertEqual(len(evidence), 1)
        self.assertEqual(self.derive()["status"], "completed")
        for path, data in evidence.items():
            self.assertEqual(
                (self.target / "derivations" / path).read_bytes(), data
            )

    def test_replaced_target_profile_directory_cannot_publish(self):
        actual = derivation._lineage

        def replaced(*args):
            (self.target / "profiles").rename(
                self.target / "displaced-profiles"
            )
            (self.target / "profiles").mkdir(mode=0o700)
            return actual(*args)

        with patch.object(derivation, "_lineage", side_effect=replaced):
            with self.assertRaises(derivation.DerivationError):
                self.derive()
        self.assertEqual(list((self.target / "outcomes").iterdir()), [])
        self.assertEqual(list((self.target / "profiles").iterdir()), [])

    def test_replaced_evidence_directory_cannot_complete_outcome(self):
        actual = controller.publish_profile

        def replaced(*args):
            result = actual(*args)
            (self.target / "derivations").rename(
                self.target / "displaced-proofs"
            )
            (self.target / "derivations").mkdir(mode=0o700)
            return result

        with patch.object(controller, "publish_profile", side_effect=replaced):
            with self.assertRaises(derivation.DerivationError):
                self.derive()
        self.assertEqual(list((self.target / "outcomes").iterdir()), [])

    def test_corrupt_orphan_lineage_is_not_overwritten_on_resume(self):
        with patch.object(
            controller, "publish_profile", side_effect=KeyboardInterrupt
        ):
            with self.assertRaises(KeyboardInterrupt):
                self.derive(max_resources=1)
        path = next((self.target / "derivations").iterdir())
        path.write_bytes(b"corrupt")
        with self.assertRaises(derivation.DerivationError):
            self.derive(max_resources=1)
        self.assertEqual(path.read_bytes(), b"corrupt")
        self.assertEqual(list((self.target / "outcomes").iterdir()), [])

    def test_profile_publisher_cannot_break_the_lineage_link(self):
        with patch.object(
            controller, "publish_profile", return_value="e" * 64
        ):
            with self.assertRaises(derivation.DerivationError):
                self.derive(max_resources=1)
        self.assertEqual(list((self.target / "outcomes").iterdir()), [])
