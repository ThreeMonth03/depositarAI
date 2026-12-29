"""Check plan admission, operator identity and preflight limits."""

import json
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.operations.documents import (
    batches,
    extractor,
    sets,
)
from tests.operations.documents.operator_identity import (
    ROOT_CASES,
    root_identity,
)
from tests.support.batches import BatchFixture


class BatchTests(BatchFixture):
    def test_prepare_has_no_download_parser_or_docker_calls(self):
        report = self.prepare()
        self.assertEqual(report["status"], "prepared")
        self.assertEqual(report["selected_count"], 2)
        self.fetch.assert_not_called()
        self.parse.assert_not_called()
        self.image.assert_not_called()
        self.assertEqual(
            (self.state / "plan.json").stat().st_mode & 0o777, 0o600
        )

    def test_root_identities_refuse_before_state_even_without_pending_work(
        self,
    ):
        for progress in ("unprepared", "prepared", "completed"):
            self.state = self.root / progress
            self.plan_sha = "d" * 64
            if progress != "unprepared":
                self.prepare()
            if progress == "completed":
                self.assertEqual(self.run_batch()["pending_count"], 0)
            before = {
                path.relative_to(self.state): path.read_bytes()
                for path in self.state.rglob("*")
                if path.is_file()
            }
            self.fetch.reset_mock()
            self.parse.reset_mock()
            self.image.reset_mock()
            for case in ROOT_CASES:
                with (
                    self.subTest(progress=progress, root_identity=case),
                    root_identity(case),
                    patch.object(batches, "_state") as state,
                    patch.object(batches.private_io, "write_json") as write,
                ):
                    with self.assertRaisesRegex(
                        extractor.ExtractorError,
                        "^document_extractor_operator_must_be_nonroot$",
                    ):
                        self.run_batch()
                    state.assert_not_called()
                    write.assert_not_called()
                    self.image.assert_not_called()
                    self.fetch.assert_not_called()
                    self.parse.assert_not_called()
                self.assertEqual(self.state.exists(), progress != "unprepared")
                self.assertEqual(
                    before,
                    {
                        path.relative_to(self.state): path.read_bytes()
                        for path in self.state.rglob("*")
                        if path.is_file()
                    },
                )

    def test_selection_bounds_are_rejected_before_state_or_download(self):
        self.bundle, self.manifest, self.ids = self.build(4, same_dataset=True)
        self.selection.write_text(json.dumps(self.ids))
        with self.assertRaisesRegex(batches.BatchError, "plan_invalid"):
            self.prepare()
        self.assertFalse(self.state.exists())
        self.selection.write_text(json.dumps([self.ids[0]] * 2))
        with self.assertRaisesRegex(batches.BatchError, "selection_invalid"):
            self.prepare()
        self.selection.write_text(
            json.dumps([self.ids[0]] * (sets.MAX_SELECTED + 1))
        )
        with self.assertRaisesRegex(batches.BatchError, "selection_invalid"):
            self.prepare()
        self.fetch.assert_not_called()

    def test_a_saved_plan_requires_its_version_and_unique_resources(self):
        self.prepare()
        plan = json.loads((self.state / "plan.json").read_bytes())
        first = plan["resources"][0]
        for change in (
            {"schema_version": 2},
            {"resources": [first, first]},
        ):
            with self.assertRaisesRegex(batches.BatchError, "plan_invalid"):
                batches._validate_plan({**plan, **change})

    def test_space_preflight_fails_before_build_or_download(self):
        self.prepare()
        with patch.object(
            batches.shutil, "disk_usage", return_value=SimpleNamespace(free=1)
        ):
            with self.assertRaisesRegex(
                batches.BatchError, "insufficient_space"
            ):
                self.run_batch()
        self.image.assert_not_called()
        self.fetch.assert_not_called()
