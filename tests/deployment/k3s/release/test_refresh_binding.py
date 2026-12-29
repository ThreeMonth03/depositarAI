"""A release writes the new commit into the journal of the refresh."""

import json
import os
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.catalog.policy import recipe_source_identity
from depositarai.operations.deployment.release import (
    refresh_binding,
)
from depositarai.operations.deployment.release import run as release
from depositarai.operations.metadata_sync import storage

from .stand_in_commands import (
    BASELINE,
    MANIFEST,
    REVISION,
    SLOT,
    ReleaseFixture,
)


class RefreshBindingTests(ReleaseFixture):
    def test_the_release_warns_before_helm_for_an_old_catalog(self):
        active = {
            "slot": SLOT,
            "manifest": MANIFEST,
            "revision": BASELINE["revision"],
            "bundle_path": "/example/bundle",
        }
        for version in (RECIPE_VERSION - 1, RECIPE_VERSION):
            manifest = {
                "builder": {"source_sha256": recipe_source_identity(version)}
            }
            with patch.object(
                storage,
                "bundle_manifest",
                return_value=manifest,
            ):
                _, code, out, err = self.run_release(
                    "helm-first", binding={"active": active}
                )
            self.assertEqual(0, code, err)
            warning = "update-the-site.md#after-the-first-refresh"
            self.assertEqual(
                out.count(warning), int(version != RECIPE_VERSION)
            )
            if version != RECIPE_VERSION:
                self.assertLess(
                    out.index(warning), out.index("release_revision=")
                )

    def test_first_catalog_warning_explains_the_limit_of_use_previous(self):
        manifest = {
            "builder": {
                "source_sha256": recipe_source_identity(RECIPE_VERSION - 1)
            }
        }
        for slot in ("seed", "first"):
            active = {
                "slot": slot,
                "manifest": MANIFEST,
                "bundle_path": "/example/bundle",
            }
            with (
                patch.object(
                    storage, "bundle_manifest", return_value=manifest
                ),
                redirect_stdout(StringIO()) as output,
            ):
                refresh_binding.warn_before_refresh(active)
            self.assertIn("second changed night", output.getvalue())
            self.assertIn("--use-previous", output.getvalue())
            self.assertNotIn("approval", output.getvalue())

    def test_release_moves_binding_and_retry_keeps_the_same_file(self):
        fake, code, out, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        self.assertTrue(fake.version.request.called)
        self.assertTrue(fake.binding_replaced)
        self.assertEqual(["download"], fake.cache)
        self.assertEqual(
            {
                "active": {
                    "slot": SLOT,
                    "manifest": MANIFEST,
                    "revision": REVISION,
                },
                "day": "2026-12-21",
            },
            fake.binding,
        )
        self.assertEqual(
            REVISION,
            json.loads(out.splitlines()[-1])["release_receipt"][
                "refresh_source_revision"
            ],
        )
        retry, code, _, err = self.run_release(
            "helm-first", binding=fake.binding
        )
        self.assertEqual(0, code, err)
        self.assertEqual(fake.binding, retry.binding)
        self.assertFalse(retry.binding_replaced)

    def test_a_retry_moves_a_binding_that_helm_left_behind(self):
        with patch.dict(os.environ, {"K3S_INCUMBENT_REVISION": REVISION}):
            fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        self.assertEqual(REVISION, fake.binding["active"]["revision"])

    def test_unsuccessful_upgrade_preserves_incumbent_binding(self):
        for mode, answers in (("failed", ()), ("helm-first", (503,))):
            with self.subTest(mode=mode):
                fake, code, out, _ = self.run_release(mode, answers=answers)
                self.assertEqual(1, code)
                self.assertEqual(
                    BASELINE["revision"], fake.binding["active"]["revision"]
                )
                self.assertFalse(fake.binding_replaced)
                self.assertNotIn("release_receipt", out)

    def test_unexpected_record_values_block_the_release(self):
        bad_revision = {
            "slot": SLOT,
            "manifest": MANIFEST,
            "revision": "e" * 40,
        }
        bad_slot = {**bad_revision, "slot": "seed,images.web=other"}
        for binding, reason in (
            ({"active": bad_slot}, "refresh journal active slot"),
            ({"active": bad_revision}, "incumbent refresh binding revision"),
            (
                {
                    "active": {
                        **bad_revision,
                        "revision": BASELINE["revision"],
                    },
                    "pending": {},
                },
                "refresh journal active slot",
            ),
        ):
            with self.subTest(reason=reason):
                fake, code, _, err = self.run_release(
                    "helm-first", binding=binding
                )
                self.assertEqual(1, code)
                self.assertIn(reason, err)
                self.assertEqual([], fake.calls)
                self.assertEqual(binding, fake.binding)

    def assert_reports_a_changed_site(self, after_helm):
        with patch.object(self, "after_helm", after_helm):
            fake, code, out, err = self.run_release("helm-first")
        self.assertEqual(release.HALFWAY, code)
        self.assertEqual(7, fake.current["version"])
        self.assertIn("Helm upgraded but refresh binding update failed", err)
        self.assertNotIn("release_receipt", out)

    def test_a_damaged_record_after_helm_doesn_t_hide_the_release(self):
        nested = "[" * 20_000
        for record in ("[]", "{}", '{"active": []}', '{"active', nested):
            with self.subTest(record=record[:20]):
                self.assert_reports_a_changed_site(
                    lambda journal, record=record: journal.write_text(record)
                )
        self.assert_reports_a_changed_site(Path.unlink)

    def test_a_concurrent_catalog_change_stops_the_binding_write(self):
        def changed(journal):
            record = json.loads(journal.read_text())
            record["active"]["manifest"] = "a" * 64
            journal.write_text(json.dumps(record))

        self.assert_reports_a_changed_site(changed)

    def test_a_lost_refresh_account_doesn_t_hide_the_release(self):
        for error in (KeyError("no such user ID"), PermissionError("root")):
            lost = patch.object(refresh_binding, "as_owner", side_effect=error)
            with self.subTest(error=error):
                try:
                    self.assert_reports_a_changed_site(
                        lambda _journal, lost=lost: lost.start()
                    )
                finally:
                    lost.stop()

    def test_a_record_of_another_catalog_changes_nothing(self):
        for manifest_sha256 in ("c" * 64, MANIFEST + "\n", None):
            with self.subTest(manifest=manifest_sha256):
                active = {
                    "slot": SLOT,
                    "manifest": manifest_sha256,
                    "revision": BASELINE["revision"],
                }
                binding = {"active": active}
                fake, code, _, err = self.run_release(
                    "helm-first", binding=binding
                )
                self.assertEqual(1, code)
                self.assertIn("routed API manifest", err)
                self.assertEqual(6, fake.current["version"])
                self.assertEqual(binding, fake.binding)
