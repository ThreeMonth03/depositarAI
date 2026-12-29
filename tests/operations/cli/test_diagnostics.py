"""Check which failures can expose a public diagnostic code."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout

from tests.support.cli import LauncherProbe


class CLIStartupTests(LauncherProbe):
    def test_unhandled_errors_still_propagate_without_a_failure_report(self):
        for metadata in ("ordinary", "standard", "catalog", "raising"):
            with self.subTest(metadata=metadata):
                report = self.run_isolated("unhandled_error", metadata)
                self.assertEqual(
                    {
                        "raised": True,
                        "out": "",
                        "err": "",
                        "metadata_reads": [],
                    },
                    report,
                )

    def test_foreign_error_metadata_cannot_break_or_forge_safe_diagnostics(
        self,
    ):
        for metadata in ("hostile", "list", "none", "forged"):
            with self.subTest(metadata=metadata):
                report = self.run_isolated("foreign_error", metadata)
                self.assertEqual(
                    {
                        "code": 1,
                        "out": "",
                        "err": {
                            "schema_version": 1,
                            "status": "failed",
                            "code": "product_operation_failed",
                            "error_type": "ForeignError",
                            "active_changed": False,
                        },
                    },
                    report,
                )


class OperatorErrorOwnerTests(unittest.TestCase):
    def owners(self):
        from depositarai.operations.documents import (
            batches,
            controller,
            derivation,
            extractor,
            sets,
        )
        from depositarai.operations.metadata_sync import errors

        return (
            (
                errors.ProductLifecycleError,
                "product_candidate_invalid",
                None,
            ),
            (
                extractor.ExtractorError,
                "document_extractor_operator_must_be_nonroot",
                "profile-resources",
            ),
            (
                controller.ProfileError,
                "document_state_busy",
                "profile-resources",
            ),
            (
                batches.BatchError,
                "document_batch_plan_changed",
                "profile-resources",
            ),
            (
                derivation.DerivationError,
                "document_derivation_identity_changed",
                "profile-resources",
            ),
            (
                sets.ProfileSetError,
                "document_profile_set_invalid",
                "stage-catalog",
            ),
        )

    def test_fixed_owners_keep_their_exact_class_and_command_boundaries(self):
        from depositarai.operations import cli

        for error_type, code, command in self.owners():
            with self.subTest(owner=error_type.__module__):
                for allowed in (
                    (command,) if command else ("notice", "stage-catalog")
                ):
                    self.assertEqual(
                        code,
                        cli._operator_error_code(error_type(code), allowed),
                    )
                if command:
                    self.assertIsNone(
                        cli._operator_error_code(error_type(code), "notice")
                    )

    def test_matching_module_and_name_or_inheritance_do_not_grant_ownership(
        self,
    ):
        from depositarai.operations import cli

        for error_type, code, command in self.owners():
            for base, owner in (
                (ValueError, error_type.__module__),
                (error_type, error_type.__module__),
                (error_type, "untrusted.fixture"),
            ):
                with self.subTest(
                    owner=error_type.__module__, base=base, claimed=owner
                ):
                    forged = type(
                        error_type.__name__, (base,), {"__module__": owner}
                    )
                    self.assertIsNone(
                        cli._operator_error_code(
                            forged(code), command or "notice"
                        )
                    )

    def test_only_one_exact_public_string_argument_can_be_a_diagnostic(self):
        from depositarai.operations import cli

        class HostileText(str):
            def __eq__(self, other):
                raise AssertionError(
                    "must not compare untrusted string subclasses"
                )

            def __hash__(self):
                raise AssertionError(
                    "must not hash untrusted string subclasses"
                )

        private = "private-error-detail-fixture"
        for error_type, code, command in self.owners():
            for arguments in (
                (),
                (private,),
                (HostileText(code),),
                (code, private),
            ):
                with self.subTest(
                    owner=error_type.__module__, arity=len(arguments)
                ):
                    self.assertIsNone(
                        cli._operator_error_code(
                            error_type(*arguments), command or "notice"
                        )
                    )

    def test_unknown_or_nonexact_module_metadata_is_never_an_import_target(
        self,
    ):
        import builtins
        import importlib
        from unittest.mock import patch

        from depositarai.operations import cli

        class HostileOwner(str):
            def __eq__(self, other):
                raise AssertionError(
                    "must not compare untrusted module metadata"
                )

            def __hash__(self):
                raise AssertionError("must not hash untrusted module metadata")

        for owner in (
            "untrusted.fixture.side_effect",
            "depositarai.operations.metadata_sync.errors.extra",
            None,
            17,
            ["depositarai.operations.metadata_sync.errors"],
            HostileOwner("depositarai.operations.metadata_sync.errors"),
        ):
            foreign = type(
                "ProductLifecycleError", (ValueError,), {"__module__": owner}
            )
            error = foreign("product_candidate_invalid")
            with (
                self.subTest(metadata_type=type(owner).__name__),
                patch.object(
                    builtins,
                    "__import__",
                    side_effect=AssertionError("import tripwire"),
                ) as direct,
                patch.object(
                    importlib,
                    "import_module",
                    side_effect=AssertionError("import tripwire"),
                ) as dynamic,
            ):
                diagnostic = cli._operator_error_code(error, "notice")
            self.assertIsNone(diagnostic)
            direct.assert_not_called()
            dynamic.assert_not_called()


class ExtractorDiagnosticCLITests(unittest.TestCase):
    CODES = frozenset(
        {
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
        }
    )

    def invoke_failure(self, error, command):
        from unittest.mock import patch

        from depositarai.operations import cli
        from depositarai.operations.documents import batches

        arguments = [
            "profile-resources",
            "run",
            "--bundle",
            "/private/never-read-bundle",
            "--state-root",
            "/private/never-read-state",
            "--expected-plan-sha256",
            "a" * 64,
        ]
        owner, action = batches, "run"
        if command == "stage-catalog":
            arguments = [
                "stage-catalog",
                "--state-root",
                "/private/never-read-state",
            ]
            owner, action = cli, "_sync_report"
        output, errors = io.StringIO(), io.StringIO()
        with (
            patch.object(owner, action, side_effect=error),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            status = cli.main(arguments)
        return status, output.getvalue(), errors.getvalue()

    def assert_failure(self, error, code=None, command="profile-resources"):
        status, output, errors = self.invoke_failure(error, command)
        expected = {
            "schema_version": 1,
            "status": "failed",
            "code": "product_operation_failed",
            "error_type": type(error).__name__,
            "active_changed": False,
        }
        if code is not None:
            expected["error_code"] = code
        self.assertEqual(1, status)
        self.assertEqual("", output)
        self.assertEqual(expected, json.loads(errors))
        for private in ("/private/", "example.test", "raw-docker-output"):
            self.assertNotIn(private, errors)

    def test_registered_codes_are_exact_reviewed_literals(self):
        from depositarai.operations.documents import extractor

        self.assertEqual(self.CODES, extractor.ERROR_CODES)

    def test_fixed_codes_reach_actual_cli_failure_json_and_exit(self):
        from depositarai.operations.documents import extractor

        for code in sorted(self.CODES):
            with self.subTest(code=code):
                self.assert_failure(extractor.ExtractorError(code), code)

    def test_unknown_text_arguments_and_noncanonical_types_stay_private(self):
        from depositarai.operations.documents import extractor

        class DerivedExtractorError(extractor.ExtractorError):
            pass

        class HostileText(str):
            def __eq__(self, other):
                raise AssertionError("must not compare nonexact strings")

            def __hash__(self):
                raise AssertionError("must not hash nonexact strings")

            def __str__(self):
                raise AssertionError("must not stringify exception arguments")

        code = "document_extractor_command_timeout"
        forged = type(
            "ExtractorError", (ValueError,), {"__module__": extractor.__name__}
        )
        foreign = type(
            "ExtractorError",
            (extractor.ExtractorError,),
            {"__module__": "untrusted.fixture"},
        )
        for error in (
            extractor.ExtractorError("document_extractor_unknown"),
            extractor.ExtractorError("/private/resource token=secret"),
            extractor.ExtractorError("https://example.test/private"),
            extractor.ExtractorError("raw-docker-output token=secret"),
            extractor.ExtractorError(),
            extractor.ExtractorError(code, "/private/extra-argument"),
            extractor.ExtractorError(None),
            extractor.ExtractorError(HostileText(code)),
            DerivedExtractorError(code),
            forged(code),
            foreign(code),
        ):
            with self.subTest(error_type=type(error).__name__):
                self.assert_failure(error)

    def test_wrong_command_keeps_fixed_extractor_codes_generic(self):
        from depositarai.operations.documents import extractor

        for code in sorted(self.CODES):
            with self.subTest(code=code):
                self.assert_failure(
                    extractor.ExtractorError(code), command="stage-catalog"
                )

    def test_synthetic_nul_report_preserves_its_fixed_cli_diagnostic(self):
        from depositarai.operations.documents import extractor
        from tests.support.extractor import report

        value = report()
        value["text"] = "station\x00value"
        with self.assertRaises(extractor.ExtractorError) as caught:
            extractor.validate_report(value)
        self.assertEqual(
            "document_extractor_report_invalid", str(caught.exception)
        )
        self.assert_failure(
            caught.exception, "document_extractor_report_invalid"
        )
