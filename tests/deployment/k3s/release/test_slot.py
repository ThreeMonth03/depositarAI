"""Before the upgrade, Helm gets the slot that the refresh chose."""

from copy import deepcopy

from depositarai.operations.deployment.release import (
    commands,
)
from depositarai.operations.deployment.release import run as release
from depositarai.operations.deployment.release.slot import stored_slot

from .stand_in_commands import (
    NEW,
    ROUTED,
    SLOT,
    ReleaseFixture,
)


class SlotTests(ReleaseFixture):
    def test_promotion_syncs_incumbent_values_before_upgrade(self):
        fake, code, out, err = self.run_release("helm-first", promoted=True)
        self.assertEqual(0, code, err)
        [listing] = [a for a, _ in fake.calls if a[0] == "list"]
        self.assertNotIn("--all", listing)
        self.assertIn("--pending", listing)
        self.assertIn("--failed", listing)
        renders = [a for a, _ in fake.calls if a[0] == "template"]
        self.assertEqual(2, len(renders))
        for args in renders:
            self.assertIn("--kube-version", args)
        config = deepcopy(fake.previous["config"])
        config["refresh"]["slot"] = SLOT
        self.assertEqual(
            [("slot-sync", config), ("upgrade", NEW), (ROUTED, NEW)],
            fake.mutations,
        )
        self.assertEqual(SLOT, fake.live_slot)
        self.assertIn("release_slot_sync=ok", out)
        self.assertIn("release_slot_sync_revision=7", out)
        self.assertIn("release_revision=8", out)
        upgrades = [a for a, _ in fake.calls if a[0] == "upgrade"]
        self.assertEqual(3, len(upgrades))  # preview, slot-sync and release
        for args in upgrades[1:]:
            self.assertEqual(commands.WAIT, tuple(args[-len(commands.WAIT) :]))

    def test_interrupted_slot_sync_rolls_forward(self):
        for mode in ("resume-failed", "resume-pending"):
            with self.subTest(mode=mode):
                fake, code, out, err = self.run_release(mode, promoted=True)
                self.assertEqual(0, code, err)
                self.assertEqual(
                    [
                        ("helm", ["rollback", "fixture", "7"]),
                        ("upgrade", NEW),
                        (ROUTED, NEW),
                    ],
                    fake.mutations,
                )
                self.assertIn("release_slot_sync=resumed", out)
                self.assertIn("release_slot_sync_revision=8", out)
                self.assertIn("release_revision=9", out)

    def test_failed_slot_sync_reports_without_rollback(self):
        for mode, guard in (
            ("sync-fails", "helm upgrade failed"),
            ("sync-readback", "slot-sync Helm read-back"),
        ):
            with self.subTest(mode=mode):
                fake, code, out, err = self.run_release(mode, promoted=True)
                self.assertEqual(release.HALFWAY, code)
                self.assertIn(guard, err)
                self.assertIn("release_slot_sync=failed", out)
                self.assertEqual(["slot-sync"], [m[0] for m in fake.mutations])

    def test_slot_sync_requires_the_incumbent_chart(self):
        fake, code, out, err = self.run_release(
            "helm-first", promoted=True, incumbent_chart=False
        )
        self.assertEqual(1, code)
        self.assertIn("incumbent chart required for slot-sync", err)
        self.assertNotIn("release_slot_sync=", out)
        self.assertEqual([], fake.mutations)

    def test_equal_slots_skip_sync(self):
        fake, code, out, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        self.assertNotIn(7, fake.history)
        self.assertIn("release_revision=7", out)
        conflict = {
            "refresh": {"slot": SLOT},
            "cutover": {"refreshSlot": "seed"},
        }
        with self.assertRaisesRegex(commands.ReleaseError, "disagree"):
            stored_slot(conflict)

    def test_unplanned_renders_and_failed_revisions_refuse_first(self):
        for mode, guard, promoted in (
            ("sync-extra-change", "slot-sync render diff", True),
            ("sync-chart-mismatch", "incumbent chart and values", True),
            ("sync-wrong-selector", "slot-sync Service selector", True),
            ("resume-upgrade", "slot-sync resume target", True),
            ("resume-failed", "incumbent Helm status", False),
        ):
            with self.subTest(mode=mode):
                fake, code, _, err = self.run_release(mode, promoted=promoted)
                self.assertEqual(1, code)
                self.assertIn(guard, err)
                self.assertEqual([], fake.mutations)
