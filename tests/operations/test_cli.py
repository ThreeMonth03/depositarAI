"""Native CLI startup and selected-command dependency boundaries."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
LAUNCHER = ROOT / "scripts/depositarai.py"
EXISTING = str(Path(__file__).resolve())
CLI_PROBE = Path(__file__).resolve().with_name("fixtures") / "cli_startup.py"


class CLIStartupTests(unittest.TestCase):
    def test_launcher_help_leaves_checkout_without_bytecode(self):
        checkout = Path(self.enterContext(tempfile.TemporaryDirectory()))
        scripts = checkout / "scripts"
        scripts.mkdir()
        launcher = shutil.copy(LAUNCHER, scripts)
        shutil.copytree(
            ROOT / "src/depositarai",
            checkout / "src/depositarai",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        for command in ([], ["edge-tls"]):
            with self.subTest(command=command):
                # Isolate Python from parent environment settings.
                result = subprocess.run(
                    [sys.executable, "-I", "-S", launcher, *command, "--help"],
                    cwd=checkout,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("usage:", result.stdout)
                self.assertEqual([], list(checkout.rglob("__pycache__")))

    def run_isolated(self, scenario, *arguments):
        with tempfile.TemporaryDirectory(
            prefix="depositar-cli-startup-"
        ) as cwd:
            result = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-B",
                    str(CLI_PROBE),
                    str(repository_root()),
                    scenario,
                    *arguments,
                ],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("", result.stderr)
        return json.loads(result.stdout)

    def test_importing_cli_does_not_load_operator_implementations(self):
        report = self.run_isolated("import_cli")
        self.assertEqual(
            [
                "depositarai",
                "depositarai.operations",
                "depositarai.operations.cli",
            ],
            report,
        )

    def test_native_help_and_argument_errors_load_only_the_cli_owner(self):
        for arguments, expected_code in (
            (["--help"], 0),
            ([], 2),
            (["unknown"], 2),
            (["recover-public-entry"], 2),
            (["up-private"], 2),
            (["notice", "show"], 2),
            (["sync"], 2),
            (["--", "edge-tls"], 2),
        ):
            with self.subTest(arguments=arguments):
                report = self.run_isolated("launcher_help", *arguments)
                self.assertEqual(expected_code, report["code"])
                self.assertEqual(
                    [
                        "depositarai",
                        "depositarai.operations",
                        "depositarai.operations.cli",
                    ],
                    report["loaded"],
                )
                if expected_code == 0:
                    self.assertIn("usage: depositarai.py", report["out"])
                    self.assertIn("k3s-refresh", report["out"])
                    self.assertEqual("", report["err"])
                else:
                    self.assertEqual("", report["out"])
                    self.assertIn("usage: depositarai.py", report["err"])

    def test_a_command_with_its_own_options_explains_them(self):
        from depositarai.operations import cli

        for command in cli.MODULES:
            with self.subTest(command=command):
                output = subprocess.check_output(
                    [sys.executable, "-I", "-B", LAUNCHER, command, "--help"],
                    text=True,
                )
                usage = f"usage: depositarai.py {command} "
                self.assertEqual(usage, output[: len(usage)])

    def test_importing_launcher_does_not_expose_a_second_cli_interface(self):
        report = self.run_isolated("import_launcher")
        self.assertEqual({"exposed": [], "loaded": []}, report)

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
        from depositarai.operations import lifecycle_errors, state

        return (
            (
                lifecycle_errors.ProductLifecycleError,
                "product_candidate_invalid",
            ),
            (state.ProductStateError, "product_operation_busy"),
        )

    def test_fixed_owners_keep_their_exact_class(self):
        from depositarai.operations import cli

        for error_type, code in self.owners():
            with self.subTest(owner=error_type.__module__):
                self.assertEqual(
                    code, cli._operator_error_code(error_type(code))
                )

    def test_matching_module_and_name_or_inheritance_do_not_grant_ownership(
        self,
    ):
        from depositarai.operations import cli

        for error_type, code in self.owners():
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
        for error_type, code in self.owners():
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
            "depositarai.operations.lifecycle_errors.extra",
            None,
            17,
            ["depositarai.operations.lifecycle_errors"],
            HostileOwner("depositarai.operations.lifecycle_errors"),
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
