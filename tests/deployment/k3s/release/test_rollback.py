"""A release that fails brings back what ran before."""

from copy import deepcopy
from unittest.mock import patch

from depositarai.operations.deployment.refresh import record as refresh_record
from depositarai.operations.deployment.release import (
    commands,
    rollout,
    verify,
)
from depositarai.operations.deployment.release import run as release

from .stand_in_commands import (
    BASELINE,
    NEW,
    OLD,
    RESTART,
    REVISION,
    ROUTED,
    SLOT,
    VERSION,
    ReleaseFixture,
    deployment,
    images,
    settings,
)


class RollbackTests(ReleaseFixture):
    def test_rollback_restores_the_old_keys_of_the_synced_chart(self):
        def previous_chart(fake):
            config = fake.previous["config"]
            config["cutover"] = {
                "refreshSlot": config.pop("refresh")["slot"],
                "publicOrigin": "https://search.example.org",
                "nodeName": "fixture",
                "office": {"precheck": True},
            }
            config["monitoring"] = False
            config["sourceLogExpiryReady"] = True
            config["entryPolicy"] = {"session_limit": 7}

        self.change = previous_chart
        fake, code, _, err = self.run_release("failed", promoted=True)
        self.assertEqual(1, code)
        self.assertIn("release_rollback=ok", err)
        old = deepcopy(fake.previous["config"])
        old["cutover"]["refreshSlot"] = SLOT
        self.assertEqual(old, fake.history[7]["config"])
        self.assertEqual(old, fake.current["config"])
        self.assertEqual(SLOT, fake.live_slot)
        self.assertIn(("upgrade", NEW), fake.mutations)

    def test_failed_upgrade_rolls_back_to_sync_and_restores_drain(self):
        fake, code, _, err = self.run_release("failed", promoted=True)
        self.assertEqual(1, code)
        self.assertIn("release_rollback=ok", err)
        self.assertIn(("helm", ["rollback", "fixture", "7"]), fake.mutations)
        self.assertEqual(9, fake.current["version"])
        self.assertEqual(fake.history[7]["config"], fake.current["config"])
        self.assertEqual(SLOT, fake.live_slot)
        [rollback] = [a for a, _ in fake.calls if a[0] == "rollback"]
        self.assertEqual(commands.HELM_HISTORY, tuple(rollback[-2:]))
        # Incumbent, sync, upgrade and rollback revisions stay in history.
        self.assertGreaterEqual(int(commands.HELM_HISTORY[1]), 4)
        # The routed drain settings roll and are restored with the image.
        rolled, restored = fake.routed_specs
        self.assertEqual(NEW, rollout._api_image(rolled))
        self.assertEqual(REVISION, settings(rolled)["SOURCE_REVISION"])
        self.assertEqual(
            {"preStop": {"sleep": {"seconds": 8}}},
            commands._api_container(rolled)["lifecycle"],
        )
        self.assertEqual(145, rollout._grace(rolled))
        self.assertEqual(OLD, rollout._api_image(restored))
        self.assertEqual(45, rollout._grace(restored))
        self.assertEqual(fake.before["spec"], restored["spec"])

    def test_rollback_checks_the_incumbent_contract_through_the_service(self):
        old = {
            **BASELINE,
            "conversation_contract_version": (
                verify.CONVERSATION_CONTRACT_VERSION - 1
            ),
        }
        self.change = lambda fake: fake.answers.__setitem__(0, old)
        fake, code, _, err = self.run_release("helm-first", answers=(503, old))
        self.assertEqual(1, code)
        self.assertEqual([], fake.answers)
        self.assertIn("release_rollback=ok", err)

    def test_rollback_cannot_confirm_a_missing_or_different_reply(self):
        for answer in (503, {}, *({**BASELINE, k: None} for k in VERSION)):
            with self.subTest(answer=answer):
                fake, code, _, err = self.run_release(
                    "helm-first", answers=(503, answer)
                )
                self.assertEqual(release.HALFWAY, code)
                self.assertIn("release_rollback=failed", err)
                self.assertIn("rollback version check", err)
                self.assertEqual([], fake.answers)

    def test_rollback_without_a_baseline_is_unverified(self):
        for baseline in (503, {"revision": BASELINE["revision"]}):
            with self.subTest(baseline=baseline):
                self.change = lambda fake: fake.answers.__setitem__(
                    0, baseline
                )
                fake, code, _, err = self.run_release(
                    "helm-first", answers=(503, BASELINE)
                )
                self.assertEqual(release.HALFWAY, code)
                self.assertEqual(8, fake.current["version"])
                self.assertIn("release_rollback=failed", err)
                self.assertIn("routed version baseline unavailable", err)

    def test_rollback_stops_if_only_the_new_revision_answers(self):
        fake, code, _, err = self.run_release(
            "helm-first", answers=(503, *([VERSION] * 100))
        )
        self.assertEqual(release.HALFWAY, code)
        self.assertIn("release_rollback=failed", err)
        self.assertIn("routed version budget", err)
        self.assertEqual(8, fake.current["version"])

    def test_last_line_reports_the_upgrade_and_rollback_together(self):
        for mode, failure, outcome in (
            ("helm-first", "the new API failed verification", "succeeded"),
            ("guard-fails", "the API rollout failed", "was refused"),
            ("patch-fails", "the API rollout failed", "failed"),
        ):
            with self.subTest(mode=mode):
                _, code, _, err = self.run_release(mode, answers=(503,))
                self.assertEqual(
                    1 if outcome == "succeeded" else release.HALFWAY, code
                )
                self.assertEqual(
                    f"Helm finished, but {failure} and rollback {outcome}.",
                    err.splitlines()[-1],
                )

    def test_helm_failed_rolls_back(self):
        self.assert_full_rollback("failed")

    def test_rollback_guards_refuse_before_any_mutation(self):
        for mode, guard in (
            ("rollback-route", "Service slot"),
            ("guard-fails", "rollback Helm history"),
            (
                "rollback-identity",
                f"rollback Deployment identity {refresh_record.API}",
            ),
        ):
            with self.subTest(mode=mode):
                fake, code, _, err = self.run_release(mode)
                self.assertEqual(release.HALFWAY, code)
                self.assertIn(f"release_rollback=refused ({guard})", err)
                self.assertEqual(
                    [("upgrade", NEW), (ROUTED, NEW)], fake.mutations
                )

    def test_rollback_restores_annotations_after_helm_deletes_them(self):
        fake = self.assert_full_rollback("late-failure")
        self.assertEqual(
            ["helm", "api", "api-restored", "seed-rollout"], fake.order
        )
        self.assertEqual(
            {RESTART: "saved"},
            release._annotations(fake.live[refresh_record.API]),
        )

    def test_rollback_refuses_each_change_to_the_saved_revision(self):
        for field, value in (
            ("info", {"status": "failed"}),
            ("config", {}),
            ("manifest", ""),
        ):
            with self.subTest(field=field):

                def change(fake):
                    fake.after_helm.side_effect = lambda: fake.history.update(
                        {6: {**fake.previous, field: value}}
                    )

                self.change = change
                fake, code, _, err = self.run_release("late-failure")
                self.assertEqual(release.HALFWAY, code)
                self.assertIn("refused (rollback Helm history)", err)
                self.assertEqual(
                    [("upgrade", NEW), (ROUTED, NEW)], fake.mutations
                )

    def test_rollback_checks_the_revision_helm_restored(self):
        for field, value in (
            ("version", 9),
            ("info", {"status": "failed"}),
            ("config", {}),
            ("manifest", ""),
        ):
            with self.subTest(field=field):

                def change(fake):
                    rollback = fake.rollback

                    def restore(args):
                        result = rollback(args)
                        fake.current[field] = value
                        return result

                    self.enterContext(patch.object(fake, "rollback", restore))

                self.change = change
                self.assert_full_rollback("late-failure", result="failed")

    def test_rollback_checks_the_service_after_helm_restores_it(self):
        def change(fake):
            rollback = fake.rollback

            def restore(args):
                result = rollback(args)
                fake.live_slot = "seed"
                return result

            self.enterContext(patch.object(fake, "rollback", restore))

        self.change = change
        _, code, _, err = self.run_release("late-failure")
        self.assertEqual(release.HALFWAY, code)
        self.assertIn("release_rollback=failed (Helm rollback", err)

    def test_rollback_refuses_an_intervening_routed_change(self):
        def change(fake):
            rollout = fake.rollout

            def replace():
                result = rollout()
                fake.live[ROUTED]["metadata"]["uid"] = "replaced"
                return result

            self.enterContext(patch.object(fake, "rollout", replace))

        self.change = change
        fake, code, _, err = self.run_release("late-failure")
        self.assertEqual(release.HALFWAY, code)
        self.assertIn("refused (routed Deployment identity or settings)", err)
        self.assertEqual([("upgrade", NEW), (ROUTED, NEW)], fake.mutations)

    def test_rollback_refuses_a_revision_in_an_unexpected_state(self):
        def change(fake):
            rollout = fake.rollout

            def interrupt():
                result = rollout()
                fake.current["info"] = {"status": "pending-rollback"}
                return result

            self.enterContext(patch.object(fake, "rollout", interrupt))

        self.change = change
        fake, code, _, err = self.run_release("late-failure")
        self.assertEqual(release.HALFWAY, code)
        self.assertIn("refused (rollback Helm status)", err)
        self.assertEqual([("upgrade", NEW), (ROUTED, NEW)], fake.mutations)

    def test_rollback_waits_for_the_annotation_rollout(self):
        fake, code, _, err = self.run_release("seed-rollout-unfinished")
        self.assertEqual(release.HALFWAY, code)
        self.assertIn(
            f"release_rollback=failed (Deployment {refresh_record.API} "
            "annotations rollout)",
            err,
        )
        self.assertEqual("seed-rollout", fake.order[-1])
        self.assertEqual(
            {RESTART: "saved"},
            release._annotations(fake.live[refresh_record.API]),
        )

    def test_rollback_restores_annotations_on_a_recreated_deployment(self):
        fake, code, _, err = self.run_release("removed-deployment", slot="")
        self.assertEqual(1, code)
        self.assertIn("release_rollback=ok", err)
        row = fake.live[refresh_record.API]
        self.assertEqual("recreated", row["metadata"]["uid"])
        self.assertEqual({RESTART: "saved"}, release._annotations(row))

    def test_helm_overrun_keeps_annotation_and_routed_reserves(self):
        fake = self.assert_full_rollback(
            "rollback-budget", result="failed (Helm rollback)"
        )
        rollout = ["rollout", "status", f"deployment/{ROUTED}"]
        args, timeout = [c for c in fake.calls if c[0][:3] == rollout][-1]
        self.assertGreaterEqual(timeout, 60)
        self.assertEqual(
            timeout - 10,
            int(args[-1].removeprefix("--timeout=").removesuffix("s")),
        )

    def test_annotation_write_failure_reports_failed_rollback(self):
        self.assert_full_rollback("patch-fails", result="failed")

    def test_annotations_read_back_after_patch(self):
        self.assert_full_rollback("annotations-lost", result="failed")

    def test_rollback_reads_back_routed_images_and_ready_replicas(self):
        for mode in ("rollback-unready", "rollback-wrong-image"):
            with self.subTest(mode=mode):
                fake = self.assert_full_rollback(mode, result="failed")
                self.assertIn("api-restored", fake.order)

    def test_a_missing_ready_count_cannot_confirm_a_rollback(self):
        def change(fake):
            rollout = fake.rollout

            def omit_count():
                result = rollout()
                if "api-restored" in fake.order:
                    fake.live[ROUTED]["status"] = {}
                return result

            self.enterContext(patch.object(fake, "rollout", omit_count))

        self.change = change
        _, code, _, err = self.run_release("late-failure")
        self.assertEqual(release.HALFWAY, code)
        self.assertIn("routed API rollback read-back", err)

    def test_rollback_checks_the_selector_before_comparing_the_spec(self):
        transaction = release.Release("fixture", "fixture", SLOT)
        row = deployment(ROUTED, OLD, slot=SLOT)
        row["spec"]["selector"]["matchLabels"][commands.SLOT] = "seed"
        transaction.route = ("service", {commands.SLOT: SLOT})
        with (
            patch.object(transaction, "rollout"),
            patch.object(rollout.time, "monotonic", return_value=0),
            patch.object(transaction, "inventory", return_value={ROUTED: row}),
            self.assertRaisesRegex(
                commands.ReleaseError, "Deployment selector"
            ),
        ):
            transaction.verify_routed_rollback(row, 1000)

    def test_the_rollback_plan_refuses_a_misrouted_candidate(self):
        transaction = release.Release("fixture", "fixture", SLOT)
        transaction.route = ("service", {commands.SLOT: SLOT})
        row = deployment(ROUTED, OLD, slot=SLOT)
        row["spec"]["selector"]["matchLabels"][commands.SLOT] = "seed"
        saved = {"version": 6, "info": {"status": "deployed"}, "manifest": ""}
        current = {**saved, "version": 7}
        with (
            patch.object(transaction, "status", side_effect=[current, saved]),
            patch.object(transaction, "check_route"),
            patch.object(transaction, "inventory", return_value={ROUTED: row}),
            self.assertRaisesRegex(
                commands.ReleaseError, "Deployment selector"
            ),
        ):
            transaction.rollback_plan(saved, {ROUTED: row}, row)

    def test_helm_failure_before_revision_skips_api_patch_and_refuses_rollback(
        self,
    ):
        fake, code, _, err = self.run_release("no-revision")
        self.assertEqual(release.HALFWAY, code)
        self.assertEqual([("upgrade", NEW)], fake.mutations)
        self.assertIn("release_rollback=refused (rollback Helm revision)", err)

    def assert_full_rollback(self, mode, *, result="ok"):
        fake, code, _, err = self.run_release(mode)
        self.assertEqual(1 if result == "ok" else release.HALFWAY, code)
        self.assertIn(f"release_rollback={result}", err)
        self.assertEqual(
            [
                ("upgrade", NEW),
                (ROUTED, NEW),
                (ROUTED, OLD),
                ("helm", ["rollback", "fixture", "6"]),
                (refresh_record.API, {RESTART: "saved"}),
            ],
            fake.mutations,
        )
        if result == "ok":
            self.assertEqual({OLD}, images(fake.live[ROUTED]))
        return fake
