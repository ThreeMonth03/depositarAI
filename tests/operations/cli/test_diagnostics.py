"""Check which failures can expose a public diagnostic code."""

import unittest
from unittest.mock import patch

from depositarai.operations import cli
from depositarai.operations.metadata_sync import errors, receipts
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
    owners = (
        (errors.ProductLifecycleError, "product_candidate_invalid"),
        (receipts.ProductStateError, "product_operation_busy"),
    )

    def test_an_owner_can_show_its_own_codes(self):
        for error_type, code in self.owners:
            with self.subTest(owner=error_type.__module__):
                self.assertEqual(
                    code, cli._operator_error_code(error_type(code))
                )

    def test_matching_module_and_name_or_inheritance_do_not_grant_ownership(
        self,
    ):
        for error_type, code in self.owners:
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
                    self.assertIsNone(cli._operator_error_code(forged(code)))

    def test_only_one_exact_public_string_argument_can_be_a_diagnostic(self):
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
        for error_type, code in self.owners:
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
                        cli._operator_error_code(error_type(*arguments))
                    )

    def test_unknown_or_nonexact_module_metadata_is_never_an_import_target(
        self,
    ):
        import builtins
        import importlib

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
                diagnostic = cli._operator_error_code(error)
            self.assertIsNone(diagnostic)
            direct.assert_not_called()
            dynamic.assert_not_called()
