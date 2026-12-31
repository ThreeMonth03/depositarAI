"""Before the upgrade, Helm gets the slot that the refresh chose."""

from copy import deepcopy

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
    def test_the_first_catalog_has_no_separate_routed_api(self):
        for slot in (None, "first", "seed"):
            release = commands.ReleaseCommands("site", "site", slot)
            self.assertIsNone(release.routed)

    def test_promotion_syncs_incumbent_values_before_upgrade(self):
        fake, out = self.successful_release("helm-first", promoted=True)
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
        _, sync, last = upgrades
        self.assertEqual(commands.WAIT, tuple(last[-len(commands.WAIT) :]))
        chart, values = sync[2], sync[sync.index("-f") + 1]
        self.assertTrue(chart.endswith("/incumbent"))
        options = (
            f"--reset-values --no-hooks --server-side=false -f {values} "
            "--wait --timeout 300s --history-max 10"
        )
        self.assertEqual(["upgrade", "fixture", chart, *options.split()], sync)

    def test_interrupted_slot_sync_rolls_forward(self):
        for mode in ("resume-failed", "resume-pending"):
            with self.subTest(mode=mode):
                fake, out = self.successful_release(mode, promoted=True)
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
        out, err = self.refused_release(
            "helm-first", promoted=True, incumbent_chart=False
        )
        self.assertIn("incumbent chart required for slot-sync", err)
        self.assertNotIn("release_slot_sync=", out)

    def test_slot_sync_checks_the_deployed_revision_before_upgrade(self):
        for field, value in (
            ("info", {"status": "failed"}),
            ("config", {}),
            ("manifest", manifest(None, SLOT)),
        ):
            with self.subTest(field=field):

                def change(fake):
                    fake.current[field] = value

                self.change_after("slot_sync", change)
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
                self.assertEqual([], fake.mutations)
                self.assertEqual(release.HALFWAY, code)
                self.assertIn("incumbent Helm status", err)

    def test_a_release_that_changes_during_render_refuses_slot_sync(self):
        for other in ({"version": 7}, {"config": {}}):

            def change(fake, other=other):
                fake.current = {**fake.current, **other}

            with self.subTest(other=other):
                self.change_after("render", change)
                _, err = self.refused_release("helm-first", promoted=True)
                self.assertIn("slot-sync incumbent revision", err)

    def test_the_slot_sync_needs_its_own_time_reserve(self):
        def change(fake):
            fake.clock_offset = commands.RUN_SECONDS

        self.change_after("render", change)
        _, err = self.refused_release("helm-first", promoted=True)
        self.assertIn("release run deadline before slot-sync", err)

    def test_a_route_change_during_sync_stops_before_upgrade(self):
        def change(fake):
            fake.live_slot = "seed"

        self.change_after("slot_sync", change)
        fake, code, _, err = self.run_release("helm-first", promoted=True)
        self.assertEqual(release.HALFWAY, code)
        self.assertIn("Service slot", err)
        self.assertEqual(["slot-sync"], [m[0] for m in fake.mutations])

    def test_a_release_that_ends_after_the_sync_is_not_halfway(self):
        """Exit status 1 means that the site still runs one version."""

        def change(fake):
            fake.clock_offset = commands.RUN_SECONDS

        self.change_after("slot_sync", change)
        fake, code, out, err = self.run_release("helm-first", promoted=True)
        self.assertEqual(1, code)
        self.assertIn("release_slot_sync=ok", out)
        self.assertIn("release run deadline before Helm upgrade", err)
        self.assertEqual(["slot-sync"], [m[0] for m in fake.mutations])

    def test_equal_slots_skip_sync(self):
        fake, out = self.successful_release("helm-first")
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
                self.assertEqual([], fake.mutations)
                expected = release.HALFWAY if mode.startswith("resume") else 1
                self.assertEqual(expected, code)
                self.assertIn(guard, err)
