"""Check command startup, help and imports in isolated interpreters."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from depositarai.operations import cli
from depositarai.operations.shared.paths import repository_root
from tests.support.cli import LauncherProbe

ROOT = repository_root()
LAUNCHER = ROOT / "scripts/depositarai.py"


def test_python_below_3_12_gets_a_version_error(monkeypatch):
    # Python 3.9 fails in the first line that it can't evaluate.
    monkeypatch.setattr(cli, "import_module", Mock(side_effect=TypeError))
    with pytest.raises(TypeError):
        cli.main(["site"])
    monkeypatch.setattr(sys, "version_info", (3, 9, 25, "final", 0))
    with pytest.raises(SystemExit) as stopped:
        cli.main(["site"])
    assert "site needs Python 3.12 or newer" in str(stopped.value)
    assert '"Set the names"' in str(stopped.value)


class CLIStartupTests(LauncherProbe):
    def test_module_runs_the_same_commands_as_the_launcher(self):
        for command in (["--help"], ["install", "--help"], ["unknown"]):
            with self.subTest(command=command):
                result = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        "-m",
                        "depositarai.operations.cli",
                        *command,
                    ],
                    cwd=ROOT,
                    env={**os.environ, "PYTHONPATH": "src"},
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if command == ["unknown"]:
                    self.assertEqual(2, result.returncode)
                    self.assertIn("invalid choice", result.stderr)
                else:
                    self.assertEqual(0, result.returncode, result.stderr)
                    self.assertIn("usage:", result.stdout)
                    self.assertIn("install", result.stdout)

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
            (["stage-catalog"], 2),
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
                    self.assertIn("stage-catalog", report["out"])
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

    def test_operator_help_explains_actions_and_environment(self):
        for command, terms in (
            (
                "k3s-refresh",
                (
                    "interrupted",
                    "last switch",
                    "source",
                    "next refresh",
                    "preflight",
                    "scheduled",
                    "namespace",
                    "CKAN site",
                ),
            ),
            ("k3s-difference", ("30 hours", "lose the way back")),
            ("withdrawals", ("file comes first", "add --dataset-name")),
            (
                "entry",
                (
                    "asks for it",
                    "quotas",
                    "KUBECONFIG",
                    "HELM_RELEASE",
                    "SITE_NAMESPACE",
                    "REFRESH_ROOT",
                ),
            ),
            (
                "install",
                (
                    "install nothing",
                    "KUBECONFIG",
                    "SITE_NAMESPACE",
                    "HELM_RELEASE",
                    "DEPOSITAR_SITE",
                    "K3S_IMAGE_STORE",
                ),
            ),
        ):
            with self.subTest(command=command):
                output = subprocess.check_output(
                    [sys.executable, "-I", "-B", LAUNCHER, command, "--help"],
                    text=True,
                )
                for term in terms:
                    self.assertIn(term, output)

    def test_previous_stage_command_uses_the_same_error_dispatch(self):
        options = cli.parser().parse_args(["sync", "--state-root", "/state"])
        self.assertEqual("stage-catalog", options.command)

    def test_importing_launcher_does_not_expose_a_second_cli_interface(self):
        report = self.run_isolated("import_launcher")
        self.assertEqual({"exposed": [], "loaded": []}, report)
