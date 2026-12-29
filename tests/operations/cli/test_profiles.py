"""Check profile command options, dispatch and exit statuses."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

from depositarai.operations import cli
from tests.operations.documents.operator_identity import (
    ROOT_CASES,
    root_identity,
)


def test_profile_run_explains_each_option(capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["profile-resources", "run", "--help"])
    assert stopped.value.code == 0
    help_text = " ".join(capsys.readouterr().out.lower().split())
    for phrase in (
        "catalog bundle",
        "private folder",
        "plan from prepare",
        "per run",
        "failed files",
    ):
        assert phrase in help_text


def test_profile_state_path_explains_the_rejection(tmp_path, capsys):
    folder = tmp_path / "folder"
    folder.mkdir()
    link = tmp_path / "link"
    link.symlink_to(folder)
    (folder / ".git").mkdir()
    for path, reason in (
        ("private", "absolute"),
        (link, "symbolic links"),
        (folder / "..", ".."),
        (folder / ".git", ".git"),
        (folder / "state", "repository"),
    ):
        args = [
            "profile-resources",
            "status",
            "--state-root",
            str(path),
            "--expected-plan-sha256",
            "a" * 64,
        ]
        assert cli.main(args) == 1
        failure = json.loads(capsys.readouterr().err)
        assert failure["error_code"] == "document_state_path_invalid"
        assert reason in failure["error_description"]
        assert str(path) not in failure["error_description"]


def test_derive_explains_an_invalid_source_path(capsys):
    with patch("depositarai.operations.documents.extractor.operator_ids"):
        assert (
            cli.main(
                [
                    "profile-resources",
                    "derive",
                    "--source-bundle",
                    "relative",
                    "--source-state-root",
                    "state",
                    "--expected-source-plan-sha256",
                    "a" * 64,
                    "--bundle",
                    "target",
                    "--state-root",
                    "new",
                    "--expected-plan-sha256",
                    "b" * 64,
                ]
            )
            == 1
        )
    failure = json.loads(capsys.readouterr().err)
    assert failure["error_code"] == "document_derivation_state_invalid"
    assert "absolute" in failure["error_description"]


class ResourceBatchCLITests(unittest.TestCase):
    def test_root_run_is_rejected_before_state_or_resource_operations(self):
        from unittest.mock import patch

        from depositarai.operations import cli
        from depositarai.operations.documents import batches, extractor, source

        for case in ROOT_CASES:
            output, errors = io.StringIO(), io.StringIO()
            with (
                self.subTest(case=case),
                root_identity(case),
                patch.object(batches, "_state") as state,
                patch.object(extractor, "build_image") as build,
                patch.object(source, "acquire") as acquire,
                patch.object(cli, "_sync_report") as runtime,
                redirect_stdout(output),
                redirect_stderr(errors),
            ):
                code = cli.main(
                    [
                        "profile-resources",
                        "run",
                        "--bundle",
                        "/private/never-read-bundle",
                        "--state-root",
                        "/private/never-read-state",
                        "--expected-plan-sha256",
                        "a" * 64,
                    ]
                )
            self.assertEqual(1, code)
            self.assertEqual("", output.getvalue())
            self.assertEqual(
                {
                    "schema_version": 1,
                    "status": "failed",
                    "code": "product_operation_failed",
                    "error_type": "ExtractorError",
                    "active_changed": False,
                    "error_code": (
                        "document_extractor_operator_must_be_nonroot"
                    ),
                },
                json.loads(errors.getvalue()),
            )
            for operation in (state, build, acquire, runtime):
                operation.assert_not_called()
            self.assertNotIn("/private/", errors.getvalue())

    def test_extractor_diagnostic_is_limited_to_exact_type_command_and_code(
        self,
    ):
        from depositarai.operations import cli
        from depositarai.operations.documents import extractor

        class OtherExtractorError(extractor.ExtractorError):
            pass

        code = "document_extractor_operator_must_be_nonroot"
        self.assertEqual(
            code,
            cli._operator_error_code(
                extractor.ExtractorError(code), "profile-resources"
            ),
        )
        for error, command in (
            (OtherExtractorError(code), "profile-resources"),
            (
                extractor.ExtractorError("/private/resource token=secret"),
                "profile-resources",
            ),
            (extractor.ExtractorError(code), "stage-catalog"),
        ):
            with self.subTest(error=type(error).__name__, command=command):
                self.assertIsNone(cli._operator_error_code(error, command))

    def invoke(self, arguments, action, result, *, owner=None):
        from unittest.mock import patch

        from depositarai.operations import cli
        from depositarai.operations.documents import batches

        owner = batches if owner is None else owner
        output = io.StringIO()
        with (
            patch.object(owner, action, return_value=result) as called,
            patch.object(
                cli, "_sync_report", side_effect=AssertionError("runtime")
            ),
            redirect_stdout(output),
        ):
            code = cli.main(["profile-resources", *arguments])
        self.assertEqual(result, json.loads(output.getvalue()))
        return code, called

    def test_prepare_is_config_free_and_forwards_explicit_selection_policy(
        self,
    ):
        from depositarai.operations import cli

        code, called = self.invoke(
            [
                "prepare",
                "--bundle",
                "/private/bundle",
                "--expected-manifest-sha256",
                "a" * 64,
                "--state-root",
                "/private/profiles",
                "--resource-id-file",
                "/private/selection.json",
                "--encoding",
                "cp950",
                "--header-policy",
                "absent",
            ],
            "prepare",
            {"status": "prepared", "plan_sha256": "b" * 64},
        )
        self.assertEqual(0, code)
        called.assert_called_once_with(
            Path("/private/bundle"),
            "a" * 64,
            Path("/private/profiles"),
            Path("/private/selection.json"),
            encoding="cp950",
            header_policy="absent",
            source_root=cli.ROOT,
        )

    def test_run_distinguishes_checkpoint_completion_and_partial_outcomes(
        self,
    ):
        from depositarai.operations import cli

        for status, expected in (
            ("checkpoint", 2),
            ("completed", 0),
            ("partial", 1),
        ):
            with self.subTest(status=status):
                code, called = self.invoke(
                    [
                        "run",
                        "--bundle",
                        "/private/bundle",
                        "--state-root",
                        "/private/profiles",
                        "--expected-plan-sha256",
                        "b" * 64,
                        "--max-resources",
                        "7",
                        "--retry-failed",
                    ],
                    "run",
                    {"status": status},
                )
                self.assertEqual(expected, code)
                called.assert_called_once_with(
                    Path("/private/bundle"),
                    Path("/private/profiles"),
                    "b" * 64,
                    max_resources=7,
                    retry_failed=True,
                    source_root=cli.ROOT,
                )

    def test_status_does_not_start_processing_or_require_a_bundle(self):
        code, called = self.invoke(
            [
                "status",
                "--state-root",
                "/private/profiles",
                "--expected-plan-sha256",
                "b" * 64,
            ],
            "status",
            {"status": "checkpoint", "pending_count": 3},
        )
        self.assertEqual(0, code)
        called.assert_called_once_with(Path("/private/profiles"), "b" * 64)

    def test_derive_forwards_frozen_identities_and_limits_without_config(self):
        from depositarai.operations import cli
        from depositarai.operations.documents import derivation

        arguments = [
            "derive",
            "--source-bundle",
            "/private/source-bundle",
            "--source-state-root",
            "/private/source-profiles",
            "--expected-source-plan-sha256",
            "a" * 64,
            "--bundle",
            "/private/target-bundle",
            "--state-root",
            "/private/target-profiles",
            "--expected-plan-sha256",
            "b" * 64,
            "--max-resources",
            "7",
            "--max-bytes",
            "4096",
            "--wall-seconds",
            "60",
        ]
        for status, expected in (
            ("checkpoint", 2),
            ("completed", 0),
            ("partial", 1),
        ):
            with self.subTest(status=status):
                code, called = self.invoke(
                    arguments,
                    "derive",
                    {"status": status},
                    owner=derivation,
                )
                self.assertEqual(expected, code)
                called.assert_called_once_with(
                    Path("/private/source-bundle"),
                    Path("/private/source-profiles"),
                    "a" * 64,
                    Path("/private/target-bundle"),
                    Path("/private/target-profiles"),
                    "b" * 64,
                    max_resources=7,
                    max_bytes=4096,
                    wall_seconds=60,
                    source_root=cli.ROOT,
                )

    def test_derivation_failure_exposes_only_a_closed_diagnostic(self):
        from unittest.mock import patch

        from depositarai.operations import cli
        from depositarai.operations.documents import derivation

        output, errors = io.StringIO(), io.StringIO()
        with (
            patch.object(
                cli,
                "_profile_report",
                side_effect=derivation.DerivationError(
                    "document_derivation_cache_invalid"
                ),
            ),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            code = cli.main(
                [
                    "profile-resources",
                    "derive",
                    "--source-bundle",
                    "/private/source-bundle",
                    "--source-state-root",
                    "/private/source-profiles",
                    "--expected-source-plan-sha256",
                    "a" * 64,
                    "--bundle",
                    "/private/target-bundle",
                    "--state-root",
                    "/private/target-profiles",
                    "--expected-plan-sha256",
                    "b" * 64,
                ]
            )
        self.assertEqual(1, code)
        self.assertEqual("", output.getvalue())
        report = json.loads(errors.getvalue())
        self.assertEqual(
            "document_derivation_cache_invalid", report["error_code"]
        )
        self.assertFalse(report["active_changed"])
        self.assertNotIn("/private/", errors.getvalue())
