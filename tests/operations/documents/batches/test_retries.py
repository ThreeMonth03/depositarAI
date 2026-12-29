"""Check when resource errors admit retries or leave running intent."""

import json
import os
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
    def test_failures_do_not_starve_pending_and_require_explicit_bounded_retry(
        self,
    ):
        self.prepare()
        self.fetch.side_effect = source.SourceError("document_source_timeout")
        first = self.run_batch(max_resources=1)
        self.assertEqual(first["status"], "checkpoint")
        self.fetch.side_effect = self.acquired
        second = self.run_batch(max_resources=1, retry_failed=True)
        self.assertEqual(
            (second["profile_count"], second["failed_count"]), (1, 1)
        )
        self.assertEqual(self.run_batch()["attempted_count"], 0)
        self.fetch.side_effect = source.SourceError("document_source_timeout")
        self.assertEqual(
            self.run_batch(retry_failed=True)["retryable_count"], 1
        )
        final = self.run_batch(retry_failed=True)
        self.assertEqual(
            (final["status"], final["retryable_count"]), ("partial", 0)
        )
        self.assertEqual(
            self.run_batch(retry_failed=True)["attempted_count"], 0
        )
        record, _ = sets.read(self.state / final["profile_set_file"])
        self.assertEqual(
            record["failures"],
            [
                {
                    "dataset_id": "00000001-0000-4000-8000-000000000000",
                    "resource_id": self.ids[0],
                    "code": "document_source_timeout",
                }
            ],
        )

    def test_known_source_failures_remain_explicitly_retryable(self):
        codes = (
            "document_source_http_failed",
            "document_source_timeout",
            "document_source_too_large",
            "document_source_empty",
            "document_source_incomplete",
            "document_source_headers_invalid",
            "document_source_url_unsupported",
            "document_source_metadata_invalid",
        )
        process = controller.process
        for code in codes:
            with self.subTest(code=code):
                self.state = self.root / code
                self.prepare()

                def reject_first(dataset_id, resource, *args, **kwargs):
                    if resource["id"] == self.ids[0]:
                        raise source.SourceError(code)
                    return process(dataset_id, resource, *args, **kwargs)

                with patch.object(
                    controller, "process", side_effect=reject_first
                ) as attempted:
                    report = self.run_batch()
                self.assertEqual(attempted.call_count, 2)
                self.assertEqual(
                    tuple(
                        report[key]
                        for key in (
                            "status",
                            "selected_count",
                            "pending_count",
                            "profile_count",
                            "failed_count",
                            "retryable_count",
                        )
                    ),
                    ("partial", 2, 0, 1, 1, 1),
                )
                record, _ = sets.read(self.state / report["profile_set_file"])
                self.assertEqual(record["failures"][0]["code"], code)
                self.assertEqual(
                    self.run_batch(retry_failed=True)["status"], "completed"
                )
                row = json.loads(
                    (
                        self.state / "outcomes" / (self.ids[0] + ".json")
                    ).read_bytes()
                )
                self.assertEqual((row["status"], row["attempt"]), ("ok", 2))

    def _assert_fatal_resource_error(self, error):
        self.prepare()
        opened = []
        open_child = batches.private_io.open_child_directory

        def retain_descriptor(*args, **kwargs):
            descriptor = open_child(*args, **kwargs)
            opened.append(descriptor)
            return descriptor

        with (
            patch.object(
                controller, "process", side_effect=error
            ) as attempted,
            patch.object(
                batches.private_io,
                "open_child_directory",
                side_effect=retain_descriptor,
            ),
        ):
            with self.assertRaises(type(error)) as caught:
                self.run_batch()
        self.assertIs(caught.exception, error)
        self.assertEqual(attempted.call_count, 1)
        self.assertTrue(opened)
        for descriptor in opened:
            with self.assertRaises(OSError):
                os.fstat(descriptor)
        row = json.loads(
            (self.state / "outcomes" / (self.ids[0] + ".json")).read_bytes()
        )
        self.assertEqual((row["status"], row["attempt"]), ("running", 1))
        self.assertTrue(row["helper_name"].startswith("depositarai-extract-"))
        self.assertFalse(
            (self.state / "outcomes" / (self.ids[1] + ".json")).exists()
        )
        self.assertEqual(list((self.state / "profiles").iterdir()), [])
        self.assertEqual(list(self.state.glob("profile-set-*.json")), [])
        report = batches.status(self.state, self.plan_sha)
        self.assertEqual(
            tuple(
                report[key]
                for key in (
                    "selected_count",
                    "pending_count",
                    "profile_count",
                    "failed_count",
                )
            ),
            (2, 2, 0, 0),
        )

    def test_cache_runtime_and_extractor_errors_keep_running_intent(self):
        source_codes = (
            "document_cache_body_invalid",
            "document_cache_body_limit",
            "document_cache_busy",
            "document_cache_io_failed",
            "document_cache_lock_invalid",
            "document_cache_record_invalid",
            "document_cache_clock_invalid",
            "document_source_clock_invalid",
            "document_source_fetch_failed",
            "document_source_options_invalid",
            "document_source_tool_unavailable",
            "document_source_future_error",
        )
        extractor_codes = (
            "document_extractor_build_failed",
            "document_extractor_cleanup_failed",
            "document_extractor_command_failed",
            "document_extractor_command_timeout",
            "document_extractor_image_invalid",
            "document_extractor_input_changed",
            "document_extractor_input_invalid",
            "document_extractor_inspect_failed",
            "document_extractor_operator_must_be_nonroot",
            "document_extractor_output_limit",
            "document_extractor_report_invalid",
            "document_extractor_settings_invalid",
            "document_extractor_source_invalid",
            "document_extractor_future_error",
        )
        errors = [source.SourceError(code) for code in source_codes]
        errors += [extractor.ExtractorError(code) for code in extractor_codes]
        for index, error in enumerate(errors):
            with self.subTest(code=error.args[0]):
                self.state = self.root / ("fatal-" + str(index))
                self._assert_fatal_resource_error(error)

    def test_unknown_error_shapes_are_not_formatted_or_reclassified(self):
        class SourceSubclass(source.SourceError):
            def __str__(self):
                raise AssertionError(
                    "Unknown exceptions must not be formatted"
                )

        class CodeSubclass(str):
            pass

        errors = (
            SourceSubclass("document_source_timeout"),
            source.SourceError(CodeSubclass("document_source_timeout")),
            source.SourceError("document_source_timeout", "extra"),
            source.SourceError(),
            source.SourceError(42),
            source.SourceError("unclassified failure"),
        )
        for index, error in enumerate(errors):
            with self.subTest(index=index):
                self.state = self.root / ("unknown-" + str(index))
                self._assert_fatal_resource_error(error)

    def test_fatal_second_resource_preserves_prefix_and_resume_fences(self):
        self.bundle, self.manifest, self.ids = self.build(3)
        self.selection.write_text(json.dumps(self.ids))
        self.prepare()
        self.run_batch(max_resources=1)
        first = self.state / "outcomes" / (self.ids[0] + ".json")
        prefix = first.read_bytes()
        error = source.SourceError("document_cache_io_failed")
        with (
            patch.object(controller, "process", side_effect=error) as process,
            self.assertRaises(source.SourceError) as caught,
        ):
            self.run_batch()
        self.assertIs(caught.exception, error)
        self.assertEqual(process.call_count, 1)
        self.assertEqual(first.read_bytes(), prefix)
        unfinished = self.state / "outcomes" / (self.ids[1] + ".json")
        row = json.loads(unfinished.read_bytes())
        self.assertEqual((row["status"], row["attempt"]), ("running", 1))
        self.assertFalse(
            (self.state / "outcomes" / (self.ids[2] + ".json")).exists()
        )
        self.assertEqual(list(self.state.glob("profile-set-*.json")), [])
        with patch.object(
            extractor, "helper_exists", return_value=True
        ) as helper:
            with self.assertRaisesRegex(batches.BatchError, "helper_active"):
                self.run_batch()
        helper.assert_called_once_with(row["helper_name"])
        self.assertEqual(json.loads(unfinished.read_bytes()), row)
        with patch.object(extractor, "helper_exists", return_value=False):
            report = self.run_batch()
        self.assertEqual(
            (report["status"], report["attempted_count"]), ("completed", 2)
        )
        self.assertEqual(first.read_bytes(), prefix)
