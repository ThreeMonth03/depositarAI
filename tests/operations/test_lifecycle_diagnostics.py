"""Closed staging lifecycle codes reach the CLI failure report."""

import ast
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import pytest

from search.operations import cli, lifecycle_errors
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit

ROOT = repository_root()


class ClosedCodeInventoryTests(unittest.TestCase):
    def test_lifecycle_codes_cover_every_raised_literal(self):
        tree = ast.parse(
            (ROOT / "search/operations/lifecycle.py").read_text(
                encoding="utf-8"
            )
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
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "_compatible_candidate"
            ):
                # The compatibility guard raises its caller's literal code.
                raised.add(node.args[2].value)
        self.assertLessEqual(raised, lifecycle_errors.ERROR_CODES)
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
    def run_error(self, command, error):
        output, errors = io.StringIO(), io.StringIO()
        with (
            patch.object(cli, "_runtime_report", side_effect=error),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            result = cli.main(["--config", "/unused/product.json", command])
        self.assertEqual(1, result)
        self.assertEqual("", output.getvalue())
        return json.loads(errors.getvalue())

    def test_lifecycle_codes_are_reported(self):
        for code in (
            "product_invocation_source_changed",
            "product_candidate_invalid",
        ):
            with self.subTest(code=code):
                report = self.run_error(
                    "prepare-query",
                    lifecycle_errors.ProductLifecycleError(code),
                )
                self.assertEqual(code, report["error_code"])
                self.assertEqual("ProductLifecycleError", report["error_type"])

    def test_untrusted_codes_types_and_arguments_stay_closed(self):
        class Subclass(lifecycle_errors.ProductLifecycleError):
            pass

        for error in (
            lifecycle_errors.ProductLifecycleError("/private/path"),
            Subclass("product_candidate_invalid"),
            ValueError("product_candidate_invalid"),
        ):
            with self.subTest(error=type(error).__name__):
                report = self.run_error("prepare-query", error)
                self.assertNotIn("error_code", report)
                self.assertNotIn("/private/path", json.dumps(report))
