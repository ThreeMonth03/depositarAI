"""Protect durable, manifest-bound resource progress and explicit retry
policy."""

import hashlib
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.catalog.build.builder import build_bundle
from depositarai.operations.documents import (
    batches,
    controller,
    extractor,
    sets,
    source,
)

IMAGE = {
    "image_id": "sha256:" + "a" * 64,
    "source_sha256": "b" * 64,
    "base_image": extractor.BASE_IMAGE,
}


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.state = self.root / "state"
        self.material = self.root / "input.csv"
        self.raw = b"pH\n7.2\n"
        self.material.write_bytes(self.raw)
        self.material.chmod(0o600)
        self.sha = hashlib.sha256(self.raw).hexdigest()
        self.result = {
            "schema_version": 1,
            "input_sha256": self.sha,
            "status": "ok",
            "detected_mime": "text/csv",
            "columns": ["pH"],
            "text": "pH: 7.2",
            "text_truncated": False,
            "rows_observed": 1,
            "rows_complete": False,
            "may_require_ocr": False,
        }
        self.bundle, self.manifest, self.ids = self.build(2)
        self.selection = self.root / "selection.json"
        self.selection.write_text(json.dumps(self.ids))
        self.selection.chmod(0o600)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(
            patch.object(
                extractor,
                "source_identity",
                return_value=IMAGE["source_sha256"],
            )
        )
        self.image = self.stack.enter_context(
            patch.object(extractor, "build_image", return_value=IMAGE)
        )
        self.fetch = self.stack.enter_context(
            patch.object(source, "acquire", side_effect=self.acquired)
        )
        self.parse = self.stack.enter_context(
            patch.object(
                extractor,
                "extract",
                side_effect=lambda *a, **kw: dict(self.result),
            )
        )

    def build(self, count, *, same_dataset=False, title="Water"):
        rows = []
        identifiers = [
            f"{index + 1:08x}-1111-4111-8111-111111111111"
            for index in range(count)
        ]
        for index, identifier in enumerate(identifiers):
            if not rows or not same_dataset and index % 3 == 0:
                rows.append(
                    {
                        "id": (
                            f"{len(rows) + 1:08x}-0000-4000-8000-000000000000"
                        ),
                        "name": "water-" + str(len(rows)),
                        "title": title,
                        "notes": "Water",
                        "private": False,
                        "state": "active",
                        "type": "dataset",
                        "resources": [],
                    }
                )
            rows[-1]["resources"].append(
                {
                    "id": identifier,
                    "format": "CSV",
                    "name": "Water",
                    "url": "https://data.depositar.io/" + identifier + ".csv",
                }
            )
        snapshot = self.root / "snapshot.jsonl"
        snapshot.write_bytes(
            b"".join(json.dumps(row).encode() + b"\n" for row in rows)
        )
        snapshot.chmod(0o600)
        output = self.root / "bundles"
        output.mkdir(mode=0o700, exist_ok=True)
        result = build_bundle(snapshot, output)
        return (
            Path(result["bundle_path"]),
            result["manifest_sha256"],
            identifiers,
        )

    def acquired(self, _root, resource):
        return {
            "local_path": self.material,
            "sha256": self.sha,
            "bytes": len(self.raw),
            "acquired_at": 100,
            "cache_hit": True,
            "source_url_sha256": hashlib.sha256(
                resource["url"].encode()
            ).hexdigest(),
        }

    def prepare(self):
        result = batches.prepare(
            self.bundle, self.manifest, self.state, self.selection
        )
        self.plan_sha = result["plan_sha256"]
        return result

    def run_batch(self, **options):
        return batches.run(self.bundle, self.state, self.plan_sha, **options)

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
        identity_names = ("getuid", "getgid", "geteuid", "getegid")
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
            for root_identity in (*identity_names, "all"):
                with (
                    self.subTest(
                        progress=progress, root_identity=root_identity
                    ),
                    ExitStack() as stack,
                    patch.object(batches, "_state") as state,
                    patch.object(batches.private_io, "write_json") as write,
                ):
                    for name in identity_names:
                        stack.enter_context(
                            patch.object(
                                extractor.os,
                                name,
                                return_value=0
                                if root_identity in (name, "all")
                                else 1001,
                            )
                        )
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

    def test_selection_bounds_are_rejected_before_state_or_download(self):
        self.bundle, self.manifest, self.ids = self.build(4, same_dataset=True)
        self.selection.write_text(json.dumps(self.ids))
        with self.assertRaisesRegex(batches.BatchError, "plan_invalid"):
            self.prepare()
        self.assertFalse(self.state.exists())
        self.selection.write_text(
            json.dumps([self.ids[0]] * (sets.MAX_SELECTED + 1))
        )
        with self.assertRaisesRegex(batches.BatchError, "selection_invalid"):
            self.prepare()
        self.fetch.assert_not_called()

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

    def test_changed_manifest_plan_and_recipe_stop_before_acquisition(self):
        self.prepare()
        original = self.bundle
        self.bundle, _, _ = self.build(2, title="Changed")
        with self.assertRaisesRegex(batches.BatchError, "plan_changed"):
            self.run_batch()
        self.bundle = original
        with patch.object(extractor, "source_identity", return_value="c" * 64):
            with self.assertRaisesRegex(batches.BatchError, "tool_changed"):
                self.run_batch()
        with self.assertRaisesRegex(batches.BatchError, "plan_changed"):
            batches.run(self.bundle, self.state, "d" * 64)
        self.fetch.assert_not_called()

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

    def test_legacy_checkpoint_requires_fresh_plan_for_new_extractor(self):
        legacy = dict(
            IMAGE,
            base_image=extractor.LEGACY_BASE_IMAGE,
            source_sha256=(
                "6f053634cd38d18354400359767a114c7e6673cab908748c0dbfbb8e2c00cb6c"
            ),
        )
        with (
            patch.object(
                extractor,
                "source_identity",
                return_value=legacy["source_sha256"],
            ),
            patch.object(extractor, "build_image", return_value=legacy),
        ):
            self.prepare()
            self.run_batch(max_resources=1)
        legacy_state, legacy_sha = self.state, self.plan_sha
        self.assertEqual(
            1, batches.status(legacy_state, legacy_sha)["profile_count"]
        )
        with self.assertRaisesRegex(batches.BatchError, "tool_changed"):
            self.run_batch()
        self.image.assert_not_called()
        self.assertEqual(1, self.fetch.call_count)

        self.state = self.root / "temurin-state"
        self.prepare()
        self.assertNotEqual(legacy_sha, self.plan_sha)
        self.assertEqual("completed", self.run_batch()["status"])
        self.image.assert_called_once()
        self.assertEqual(3, self.fetch.call_count)
        self.assertEqual(
            legacy, json.loads((legacy_state / "tool.json").read_bytes())
        )

    def test_previous_temurin_checkpoint_keeps_its_receipt(self):
        previous = dict(
            IMAGE,
            base_image=(
                "eclipse-temurin:21-jdk-jammy@sha256:"
                "4e61d0b3471137e239397789661f6adeaf8db9adcfae45916b22f628c8a32dc0"
            ),
            source_sha256=(
                "13ba82d17737b51434643ca7ec5cd0dd3760dcb9872a25174ec056023022ffa1"
            ),
        )
        with (
            patch.object(
                extractor,
                "source_identity",
                return_value=previous["source_sha256"],
            ),
            patch.object(extractor, "build_image", return_value=previous),
        ):
            self.prepare()
            self.run_batch(max_resources=1)
        self.assertEqual(
            1, batches.status(self.state, self.plan_sha)["profile_count"]
        )
        with self.assertRaisesRegex(batches.BatchError, "tool_changed"):
            self.run_batch()
        self.assertEqual(
            previous, json.loads((self.state / "tool.json").read_bytes())
        )

    def test_terminal_run_still_requires_matching_bundle_and_recipe(self):
        self.prepare()
        self.run_batch()
        self.image.reset_mock()
        before = self.fetch.call_count
        original = self.bundle
        self.bundle, _, _ = self.build(2, title="Changed")
        with self.assertRaisesRegex(batches.BatchError, "plan_changed"):
            self.run_batch()
        self.bundle = self.root / "missing-bundle"
        with self.assertRaisesRegex(batches.BatchError, "plan_changed"):
            self.run_batch()
        self.bundle = original
        with patch.object(extractor, "source_identity", return_value="c" * 64):
            with self.assertRaisesRegex(batches.BatchError, "tool_changed"):
                self.run_batch()
        self.assertEqual(self.run_batch()["attempted_count"], 0)
        self.assertEqual(self.fetch.call_count, before)
        self.image.assert_not_called()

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

    def _use_literal_sources(self):
        return self._use_sources(
            (
                "https://data.depositar.io/synthetic-literal/report[final].csv",
                "https://data.depositar.io/synthetic-literal/report{draft.csv",
            )
        )

    def _use_sources(self, urls):
        snapshot = self.root / "snapshot.jsonl"
        rows = [
            json.loads(line) for line in snapshot.read_bytes().splitlines()
        ]
        self.assertEqual(len(rows[0]["resources"]), len(urls))
        for index, item in enumerate(rows[0]["resources"]):
            item["url"] = urls[index]
        snapshot.write_bytes(
            b"".join(json.dumps(row).encode() + b"\n" for row in rows)
        )
        output = self.root / "literal-bundles"
        output.mkdir(mode=0o700)
        result = build_bundle(snapshot, output)
        self.bundle = Path(result["bundle_path"])
        self.manifest = result["manifest_sha256"]
        return urls

    def _acquire_downloaded_fixture(self, root, item):
        body, _ = source.fetch(item)
        self.assertEqual(body, self.raw)
        return self.acquired(root, item)

    def test_literal_sources_complete_once_without_running_leftovers(self):
        urls = self._use_literal_sources()
        self.prepare()
        self.fetch.side_effect = self._acquire_downloaded_fixture
        raw = (
            "HTTP/2 200\r\nContent-Type: text/csv\r\nContent-Length: "
            + str(len(self.raw))
            + "\r\n\r\n"
        ).encode() + self.raw

        def guarded_transport(command):
            if "--globoff" not in command:
                return 3, b"synthetic curl URL glob error"
            return 0, raw

        with patch.object(
            source, "_run", side_effect=guarded_transport
        ) as run:
            report = self.run_batch()
            self.assertEqual(
                tuple(
                    report[key]
                    for key in (
                        "status",
                        "profile_count",
                        "pending_count",
                        "failed_count",
                    )
                ),
                ("completed", 2, 0, 0),
            )
            self.assertEqual(
                [call.args[0][-1] for call in run.call_args_list], list(urls)
            )
            self.assertEqual(self.fetch.call_count, 2)
            for identifier in self.ids:
                row = json.loads(
                    (
                        self.state / "outcomes" / (identifier + ".json")
                    ).read_bytes()
                )
                self.assertEqual(row["status"], "ok")
            record, _ = sets.read(self.state / report["profile_set_file"])
            self.assertEqual(
                [row["resource_id"] for row in record["profiles"]], self.ids
            )
            self.assertEqual(record["failures"], [])
            self.assertEqual(self.run_batch()["attempted_count"], 0)
            self.assertEqual(run.call_count, 2)

    def test_malformed_url_is_terminal_while_the_batch_continues(self):
        bad, good = self._use_sources(
            (
                "https://data.depositar.io:+443/synthetic-bad.csv",
                "https://data.depositar.io/synthetic-good.csv",
            )
        )
        self.prepare()
        self.fetch.side_effect = self._acquire_downloaded_fixture
        raw = (
            "HTTP/2 200\r\nContent-Length: " + str(len(self.raw)) + "\r\n\r\n"
        ).encode() + self.raw

        def transport(command):
            # Like curl, refuse the signed port that older Pythons admit.
            if command[-1] == bad:
                return 3, b"synthetic curl URL diagnostic"
            return 0, raw

        counts = (
            "status",
            "attempted_count",
            "pending_count",
            "profile_count",
            "failed_count",
            "retryable_count",
        )
        with patch.object(source, "_run", side_effect=transport) as run:
            first = self.run_batch(max_resources=1)
            self.assertEqual(
                tuple(first[key] for key in counts),
                ("checkpoint", 1, 1, 0, 1, 0),
            )
            final = self.run_batch(retry_failed=True)
            self.assertEqual(
                tuple(final[key] for key in counts),
                ("partial", 1, 0, 1, 1, 0),
            )
            again = self.run_batch(retry_failed=True)
        self.assertEqual(again["attempted_count"], 0)
        self.assertEqual(
            [call.args[0][-1] for call in run.call_args_list], [good]
        )
        row = json.loads(
            (self.state / "outcomes" / (self.ids[0] + ".json")).read_bytes()
        )
        self.assertEqual(
            (row["status"], row["code"], row["attempt"]),
            ("failed", "document_source_url_malformed", 1),
        )
        record, _ = sets.read(self.state / final["profile_set_file"])
        self.assertEqual(
            [row["resource_id"] for row in record["profiles"]], self.ids[1:]
        )
        self.assertEqual(
            record["failures"],
            [
                {
                    "dataset_id": "00000001-0000-4000-8000-000000000000",
                    "resource_id": self.ids[0],
                    "code": "document_source_url_malformed",
                }
            ],
        )
        report = batches.status(self.state, self.plan_sha)
        self.assertEqual(
            (report["status"], report["retryable_count"]), ("partial", 0)
        )

    def test_unknown_curl_exit_three_keeps_fatal_intent_on_resume(self):
        urls = self._use_literal_sources()
        self.prepare()
        self.fetch.side_effect = self._acquire_downloaded_fixture
        with (
            patch.object(
                source,
                "_run",
                return_value=(3, b"synthetic private transport diagnostic"),
            ) as run,
            patch.object(extractor, "helper_exists", return_value=False),
        ):
            for _ in range(2):
                with self.assertRaises(source.SourceError) as caught:
                    self.run_batch()
                self.assertEqual(
                    caught.exception.args, ("document_source_fetch_failed",)
                )
                row = json.loads(
                    (
                        self.state / "outcomes" / (self.ids[0] + ".json")
                    ).read_bytes()
                )
                self.assertEqual(
                    (row["status"], row["attempt"]), ("running", 1)
                )
                self.assertFalse(
                    (
                        self.state / "outcomes" / (self.ids[1] + ".json")
                    ).exists()
                )
                self.assertEqual(list((self.state / "profiles").iterdir()), [])
                self.assertEqual(
                    list(self.state.glob("profile-set-*.json")), []
                )
            self.assertEqual(
                [call.args[0][-1] for call in run.call_args_list],
                [urls[0], urls[0]],
            )
        self.assertEqual(self.fetch.call_count, 2)
        self.parse.assert_not_called()


if __name__ == "__main__":
    unittest.main()
