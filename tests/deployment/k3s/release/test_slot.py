"""Before the upgrade, Helm gets the slot that the refresh chose."""

from copy import deepcopy
from unittest.mock import patch

from depositarai.operations.deployment.release import commands
from depositarai.operations.deployment.release import run as release
from depositarai.operations.deployment.release.slot import stored_slot

from .stand_in_commands import (
    NEW,
    ROUTED,
    SLOT,
    ReleaseFixture,
    manifest,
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

    def test_slot_sync_checks_the_deployed_revision_before_upgrade(self):
        for field, value in (
            ("info", {"status": "failed"}),
            ("config", {}),
            ("manifest", manifest(None, SLOT)),
        ):
            with self.subTest(field=field):

                def change(fake):
                    sync = fake.slot_sync

                    def wrong_readback(args):
                        result = sync(args)
                        fake.current[field] = value
                        return result

                    self.enterContext(
                        patch.object(fake, "slot_sync", wrong_readback)
                    )

                self.change = change
                fake, code, _, err = self.run_release(
                    "helm-first", promoted=True
                )
                self.assertEqual(release.HALFWAY, code)
                self.assertIn("slot-sync Helm read-back", err)
                self.assertEqual(["slot-sync"], [m[0] for m in fake.mutations])

    def test_resume_requires_the_preceding_deployed_revision(self):
        for field, value in (
            ("version", 5),
            ("info", {"status": "failed"}),
        ):
            with self.subTest(field=field):
                self.change = lambda fake: fake.previous.update({field: value})
                fake, code, _, err = self.run_release(
                    "resume-failed", promoted=True
                )
                self.assertEqual(1, code)
                self.assertIn("incumbent Helm status", err)
                self.assertEqual([], fake.mutations)

    def test_a_revision_change_during_render_refuses_slot_sync(self):
        def change(fake):
            render = fake.render

            def changed(args):
                output = render(args)
                fake.current = {**fake.current, "version": 7}
                return output

            self.enterContext(patch.object(fake, "render", changed))

        self.change = change
        fake, code, _, err = self.run_release("helm-first", promoted=True)
        self.assertEqual(1, code)
        self.assertIn("slot-sync incumbent revision", err)
        self.assertEqual([], fake.mutations)

    def test_the_slot_sync_needs_its_own_time_reserve(self):
        def change(fake):
            render = fake.render

            def delayed(args):
                result = render(args)
                fake.clock_offset = commands.RUN_SECONDS
                return result

            self.enterContext(patch.object(fake, "render", delayed))

        self.change = change
        fake, code, _, err = self.run_release("helm-first", promoted=True)
        self.assertEqual(1, code)
        self.assertIn("release run deadline before slot-sync", err)
        self.assertEqual([], fake.mutations)

    def test_a_route_change_during_sync_stops_before_upgrade(self):
        def change(fake):
            sync = fake.slot_sync

            def changed(args):
                result = sync(args)
                fake.live_slot = "seed"
                return result

            self.enterContext(patch.object(fake, "slot_sync", changed))

        self.change = change
        fake, code, _, err = self.run_release("helm-first", promoted=True)
        self.assertEqual(release.HALFWAY, code)
        self.assertIn("Service slot", err)
        self.assertEqual(["slot-sync"], [m[0] for m in fake.mutations])

    def test_a_release_that_ends_after_the_sync_is_not_halfway(self):
        """Exit status 1 means that the site still runs one version."""

        def change(fake):
            sync = fake.slot_sync

            def delayed(args):
                result = sync(args)
                fake.clock_offset = commands.RUN_SECONDS
                return result

            self.enterContext(patch.object(fake, "slot_sync", delayed))

        self.change = change
        fake, code, out, err = self.run_release("helm-first", promoted=True)
        self.assertEqual(1, code)
        self.assertIn("release_slot_sync=ok", out)
        self.assertIn("release run deadline before Helm upgrade", err)
        self.assertEqual(["slot-sync"], [m[0] for m in fake.mutations])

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
