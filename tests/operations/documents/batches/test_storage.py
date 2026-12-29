"""Check directory replacement, locking and descriptor cleanup."""

import os
from pathlib import Path
from unittest.mock import patch

from depositarai.operations.documents import (
    batches,
    controller,
    extractor,
)
from tests.support.batches import IMAGE, BatchFixture


class BatchTests(BatchFixture):
    def test_replaced_root_during_build_stops_before_acquisition(self):
        self.prepare()

        def replace(_source_root):
            self.state.rename(self.root / "retained-state")
            self.state.mkdir(mode=0o700)
            return IMAGE

        self.image.side_effect = replace
        with self.assertRaises(ValueError):
            self.run_batch()
        self.fetch.assert_not_called()

    def test_replaced_profile_directory_cannot_claim_completed_item(self):
        self.prepare()

        def replace(*args, **kwargs):
            (self.state / "profiles").rename(self.state / "retained-profiles")
            (self.state / "profiles").mkdir(mode=0o700)
            return self.result

        self.parse.side_effect = replace
        with self.assertRaisesRegex(batches.BatchError, "state_invalid"):
            self.run_batch()
        self.assertEqual(list((self.state / "profiles").iterdir()), [])
        self.assertEqual(
            batches.status(self.state, self.plan_sha)["profile_count"], 0
        )

    def test_replaced_profile_directory_during_status_is_rejected(self):
        self.prepare()
        self.run_batch()
        verify = batches._verify_profile
        changed = []

        def replace(*args):
            verify(*args)
            if not changed:
                (self.state / "profiles").rename(
                    self.state / "retained-profiles"
                )
                (self.state / "profiles").mkdir(mode=0o700)
                changed.append(True)

        with (
            patch.object(batches, "_verify_profile", side_effect=replace),
            self.assertRaisesRegex(batches.BatchError, "state_invalid"),
        ):
            batches.status(self.state, self.plan_sha)

    def test_partial_directory_open_closes_earlier_descriptors(self):
        # The test's temporary directory can itself be inside the checkout.
        self.stack.enter_context(
            patch.object(controller, "_external_root", side_effect=Path)
        )
        self.prepare()
        open_child = batches.private_io.open_child_directory
        for fail_at in (2, 4, 5):
            opened = []

            def open_until_failure(parent, name):
                if len(opened) + 1 == fail_at:
                    raise OSError("directory unavailable")
                fd = open_child(parent, name)
                opened.append(fd)
                return fd

            with (
                self.subTest(fail_at=fail_at),
                patch.object(
                    batches.private_io,
                    "open_child_directory",
                    side_effect=open_until_failure,
                ),
            ):
                with self.assertRaisesRegex(
                    batches.BatchError, "state_invalid"
                ):
                    self.run_batch()
                self.assertEqual(len(opened), fail_at - 1)
                leaked = []
                for fd in set(opened):
                    try:
                        os.fstat(fd)
                    except OSError:
                        continue
                    else:
                        os.close(fd)
                        leaked.append(fd)
                self.assertEqual(leaked, [])

    def test_existing_batch_runners_hold_exclusive_lock(self):
        self.prepare()
        with batches._state(self.state, create=False):
            with self.assertRaisesRegex(controller.ProfileError, "state_busy"):
                self.run_batch()
            with self.assertRaisesRegex(controller.ProfileError, "state_busy"):
                batches.status(self.state, self.plan_sha)
        with batches._state(self.state, create=False, read_only=True):
            self.assertEqual(
                batches.status(self.state, self.plan_sha)["status"],
                "checkpoint",
            )
            with self.assertRaisesRegex(controller.ProfileError, "state_busy"):
                self.run_batch()

    def test_concurrent_writer_lock_and_cleanup_failure_stop_progress(self):
        self.prepare()
        with (
            controller._state(self.state),
            self.assertRaisesRegex(controller.ProfileError, "state_busy"),
        ):
            self.run_batch()
        self.parse.side_effect = extractor.ExtractorError(
            "document_extractor_cleanup_failed"
        )
        with self.assertRaisesRegex(
            extractor.ExtractorError, "cleanup_failed"
        ):
            self.run_batch()
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual(
            batches.status(self.state, self.plan_sha)["pending_count"], 2
        )
