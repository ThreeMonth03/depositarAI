"""Check which terminal outcomes and profiles can be reused."""

import json
from unittest.mock import patch

from depositarai.operations.documents import (
    batches,
    controller,
    sets,
)
from tests.support.batches import BatchFixture


class BatchTests(BatchFixture):
    def test_parse_error_profile_is_terminal_and_explicitly_exported(self):
        self.prepare()
        self.result.update(
            status="parse_error", columns=[], text="", rows_observed=None
        )
        first = self.run_batch()
        self.assertEqual(
            (first["status"], first["profile_count"]), ("partial", 2)
        )
        self.assertEqual(
            (first["failed_count"], first["pending_count"]), (2, 0)
        )
        record, _ = sets.read(self.state / first["profile_set_file"])
        self.assertEqual(len(record["profiles"]), 2)
        self.assertEqual(record["failures"], [])
        self.assertEqual(
            self.run_batch(retry_failed=True)["attempted_count"], 0
        )
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(self.parse.call_count, 1)

    def test_empty_and_unsupported_profiles_are_not_retried(self):
        for status in ("empty_text", "unsupported_format"):
            with self.subTest(status=status):
                self.state = self.root / status
                self.prepare()
                self.result.update(
                    status=status,
                    columns=[],
                    text="",
                    rows_observed=None
                    if status == "unsupported_format"
                    else 0,
                )
                final = self.run_batch()
                self.assertEqual(
                    (final["status"], final["profile_count"]), ("completed", 2)
                )
                before = self.fetch.call_count
                self.assertEqual(
                    self.run_batch(retry_failed=True)["attempted_count"], 0
                )
                self.assertEqual(self.fetch.call_count, before)

    def test_corrupt_outcome_does_not_trigger_download(self):
        self.prepare()
        self.run_batch(max_resources=1)
        path = self.state / "outcomes" / (self.ids[0] + ".json")
        value = json.loads(path.read_text())
        value["attempt"] = True
        path.write_bytes(batches.private_io.canonical(value))
        with self.assertRaisesRegex(batches.BatchError, "outcome_invalid"):
            self.run_batch()
        self.assertEqual(self.fetch.call_count, 1)

    def test_failure_to_read_an_outcome_is_not_a_pending_item(self):
        with (
            patch.object(batches, "_read", side_effect=PermissionError),
            self.assertRaises(PermissionError),
        ):
            batches._outcome(0, {"resource_id": self.ids[0]}, "a" * 64)

    def test_a_valid_profile_must_use_the_policy_in_the_plan(self):
        self.prepare()
        self.run_batch(max_resources=1)
        outcome = self.state / "outcomes" / (self.ids[0] + ".json")
        row = json.loads(outcome.read_bytes())
        path = self.state / "profiles" / (row["profile_sha256"] + ".json")
        profile = json.loads(path.read_bytes())
        profile["policy"]["encoding"] = "cp950"
        row["profile_sha256"] = controller.digest(profile)
        changed = path.with_name(row["profile_sha256"] + ".json")
        changed.write_bytes(batches.private_io.canonical(profile))
        changed.chmod(0o600)
        outcome.write_bytes(batches.private_io.canonical(row))
        with self.assertRaisesRegex(batches.BatchError, "profile_invalid"):
            batches.status(self.state, self.plan_sha)

    def test_tampered_success_profile_fails_closed_without_retry(self):
        self.prepare()
        self.run_batch(max_resources=1)
        profile = next((self.state / "profiles").glob("*.json"))
        value = json.loads(profile.read_text())
        value["result"]["text"] = "tampered"
        profile.write_text(json.dumps(value))
        with self.assertRaisesRegex(batches.BatchError, "profile_invalid"):
            self.run_batch()
        self.assertEqual(self.fetch.call_count, 1)
