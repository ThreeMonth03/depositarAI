"""Check checkpoint recovery, resumed work and profile set export."""

import json
from unittest.mock import patch

from depositarai.operations.documents import (
    batches,
    controller,
    extractor,
    sets,
    source,
)
from tests.support.batches import BatchFixture


class BatchTests(BatchFixture):
    def test_checkpoint_resume_skips_complete_sources_and_exports_set(
        self,
    ):
        self.prepare()
        first = self.run_batch(max_resources=1)
        self.assertEqual(
            (first["status"], first["profile_count"], first["pending_count"]),
            ("checkpoint", 1, 1),
        )
        with patch(
            "time.time", return_value=100 + 3 * source.CACHE_TTL_SECONDS
        ):
            final = self.run_batch()
        self.assertEqual(final["status"], "completed")
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(self.parse.call_count, 1)
        record, digest = sets.read(self.state / final["profile_set_file"])
        self.assertEqual(digest, final["profile_set_sha256"])
        self.assertEqual(
            [row["resource_id"] for row in record["profiles"]], self.ids
        )
        self.assertEqual(record["failures"], [])
        self.assertNotIn("https://", json.dumps(final))
        self.assertNotIn("7.2", json.dumps(final))
        self.assertEqual(self.run_batch()["attempted_count"], 0)
        self.assertEqual(self.fetch.call_count, 2)

    def test_interrupt_keeps_first_success_and_exact_unfinished_helper(self):
        self.prepare()
        actual = controller.process
        calls = []

        def interrupt(*args, **kwargs):
            calls.append(kwargs["container_name"])
            if len(calls) == 2:
                raise KeyboardInterrupt
            return actual(*args, **kwargs)

        with (
            patch.object(controller, "process", side_effect=interrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.run_batch()
        first = batches.status(self.state, self.plan_sha)
        self.assertEqual(
            (first["profile_count"], first["pending_count"]), (1, 1)
        )
        with patch.object(
            extractor, "helper_exists", return_value=True
        ) as active:
            with self.assertRaisesRegex(batches.BatchError, "helper_active"):
                self.run_batch()
        active.assert_called_once_with(calls[-1])
        self.assertEqual(self.fetch.call_count, 1)
        with patch.object(extractor, "helper_exists", return_value=False):
            self.assertEqual(self.run_batch()["status"], "completed")
        self.assertEqual(self.fetch.call_count, 2)

    def test_twenty_attempt_limit_leaves_durable_pending_items(self):
        self.bundle, self.manifest, self.ids = self.build(23)
        self.selection.write_text(json.dumps(self.ids))
        self.prepare()
        first = self.run_batch()
        self.assertEqual(
            (
                first["attempted_count"],
                first["profile_count"],
                first["pending_count"],
            ),
            (20, 20, 3),
        )
        final = self.run_batch()
        self.assertEqual(
            (final["status"], final["attempted_count"]), ("completed", 3)
        )
        self.assertEqual(self.fetch.call_count, 23)
        with self.assertRaisesRegex(batches.BatchError, "options_invalid"):
            self.run_batch(max_resources=21)

    def test_outcome_commit_failure_cannot_claim_completion(self):
        self.prepare()
        write = batches.private_io.write_json

        def fail_outcome(parent, name, value, **kwargs):
            if name == self.ids[0] + ".json" and value["status"] == "ok":
                raise OSError("disk unavailable")
            return write(parent, name, value, **kwargs)

        with (
            patch.object(
                batches.private_io, "write_json", side_effect=fail_outcome
            ),
            self.assertRaisesRegex(batches.BatchError, "state_invalid"),
        ):
            self.run_batch()
        report = batches.status(self.state, self.plan_sha)
        self.assertEqual(
            (report["profile_count"], report["pending_count"]), (0, 2)
        )
        self.assertEqual(
            len(list((self.state / "profiles").glob("*.json"))), 1
        )
        with patch.object(extractor, "helper_exists", return_value=False):
            self.assertEqual(self.run_batch()["status"], "completed")
        self.assertEqual(self.parse.call_count, 1)

    def test_reprepare_preserves_verified_existing_progress(self):
        self.prepare()
        self.run_batch(max_resources=1)
        report = self.prepare()
        self.assertEqual(
            (
                report["status"],
                report["profile_count"],
                report["pending_count"],
            ),
            ("checkpoint", 1, 1),
        )
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual(self.run_batch()["status"], "completed")

    def test_status_does_not_write_or_repair_and_final_export_can_resume(self):
        self.prepare()
        self.run_batch()
        before = {
            path: path.stat().st_mtime_ns for path in self.state.rglob("*")
        }
        self.assertEqual(
            batches.status(self.state, self.plan_sha)["status"], "completed"
        )
        self.assertEqual(
            before,
            {path: path.stat().st_mtime_ns for path in self.state.rglob("*")},
        )
        for path in self.state.glob("profile-set-*.json"):
            path.unlink()
        self.assertTrue(
            batches.status(self.state, self.plan_sha)["export_pending"]
        )
        self.assertEqual(self.run_batch()["status"], "completed")
        self.assertEqual(self.fetch.call_count, 2)
