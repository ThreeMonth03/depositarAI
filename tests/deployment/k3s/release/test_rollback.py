"""A release that fails brings back what ran before."""

from copy import deepcopy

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

    def test_a_failed_rollback_guard_performs_zero_rollback_mutations(self):
        fake, code, _, err = self.run_release("guard-fails")
        self.assertEqual(release.HALFWAY, code)
        self.assertIn("release_rollback=refused (rollback Helm history)", err)
        self.assertEqual([("upgrade", NEW), (ROUTED, NEW)], fake.mutations)

    def test_route_and_identity_guards_refuse_before_rollback_mutations(self):
        for mode, guard in (
            ("rollback-route", "Service slot"),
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
