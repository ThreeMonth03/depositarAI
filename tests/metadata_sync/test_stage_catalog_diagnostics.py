"""Closed staging lifecycle codes reach the CLI failure report."""

import ast
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from depositarai.operations import cli
from depositarai.operations.metadata_sync import errors, stage_catalog
from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()


def test_offline_staging_keeps_the_snapshot_and_comparison(tmp_path):
    snapshot = tmp_path / "records.jsonl"
    snapshot.touch()
    baseline = tmp_path / "earlier"
    baseline.mkdir()
    digest = "a" * 64
    state = tmp_path / "state"
    with patch.object(stage_catalog, "sync_metadata", return_value={}) as sync:
        assert (
            cli.main(
                [
                    "stage-catalog",
                    "--state-root",
                    str(state),
                    "--snapshot",
                    str(snapshot),
                    "--baseline-bundle",
                    str(baseline),
                    "--baseline-manifest-sha256",
                    digest,
                ]
            )
            == 0
        )
    sync.assert_called_once_with(
        state,
        cache_ttl_seconds=0,
        snapshot=snapshot,
        baseline=(baseline, digest),
    )


class ClosedCodeInventoryTests(unittest.TestCase):
    def test_lifecycle_codes_cover_every_raised_literal(self):
        tree = ast.parse(
            (
                ROOT
                / "src/depositarai/operations/metadata_sync/stage_catalog.py"
            ).read_text(encoding="utf-8")
        )
        raised = set()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Raise)
                and isinstance(node.exc, ast.Call)
                and isinstance(node.exc.func, ast.Name)
                and node.exc.func.id == "ProductLifecycleError"
                and isinstance(node.exc.args[0], ast.Constant)
            ):
                raised.add(node.exc.args[0].value)
        self.assertLessEqual(raised, errors.ERROR_CODES)
        # Plain ValueError would lose its code at the CLI boundary.
        self.assertFalse(
            [
                node.lineno
                for node in ast.walk(tree)
                if isinstance(node, ast.Raise)
                and isinstance(node.exc, ast.Call)
                and isinstance(node.exc.func, ast.Name)
                and node.exc.func.id == "ValueError"
            ]
        )


class FailureReportTests(unittest.TestCase):
    def run_error(self, error):
        output, errors = io.StringIO(), io.StringIO()
        with (
            patch.object(cli, "_command_report", side_effect=error),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            result = cli.main(["stage-catalog", "--state-root", "/unused"])
        self.assertEqual(1, result)
        self.assertEqual("", output.getvalue())
        return json.loads(errors.getvalue())

    def test_lifecycle_codes_are_reported(self):
        for code in (
            "product_invocation_source_changed",
            "product_candidate_invalid",
        ):
            with self.subTest(code=code):
                report = self.run_error(errors.ProductLifecycleError(code))
                self.assertEqual(code, report["error_code"])
                self.assertEqual("ProductLifecycleError", report["error_type"])

    def test_untrusted_codes_types_and_arguments_stay_closed(self):
        class Subclass(errors.ProductLifecycleError):
            pass

        for error in (
            errors.ProductLifecycleError("/private/path"),
            Subclass("product_candidate_invalid"),
            ValueError("product_candidate_invalid"),
        ):
            with self.subTest(error=type(error).__name__):
                report = self.run_error(error)
                self.assertNotIn("error_code", report)
                self.assertNotIn("/private/path", json.dumps(report))
