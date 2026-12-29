"""Run the launcher probe in an isolated interpreter."""

import json
import subprocess
import sys
import tempfile
import unittest

from depositarai.operations.shared.paths import repository_root

CLI_PROBE = repository_root() / "tests/operations/fixtures/cli_startup.py"


class LauncherProbe(unittest.TestCase):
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
