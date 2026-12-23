"""Check which findings the shared shell gate rejects."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
SOURCE = """#!/usr/bin/env bash
set -e
printf '%s\\n' "$1"
"""
FINDINGS = """
[ "$1" ]
case "$1" in a) echo ;; esac
work() { false; }
work && printf 'ok'
printf '%s\\n' "$(false)" "$UNASSIGNED"
"""


@unittest.skipUnless(
    shutil.which("shellcheck") and shutil.which("shfmt"), "needs lint tools"
)
class ShellLintTests(unittest.TestCase):
    def check(self, source, name="fixture.sh"):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / name).write_text(source)
            shutil.copy(ROOT / ".editorconfig", repo)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            return subprocess.run(
                ["bash", ROOT / "scripts/ci/source/shell-check.sh"],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )

    def test_file_name_is_never_an_option(self):
        result = self.check(SOURCE + FINDINGS, "--exclude=all.sh")
        self.assertIn("SC2154", result.stdout)

    def test_a_script_in_another_format_fails(self):
        result = self.check(SOURCE + "if true; then\n\ttrue\nfi\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fixture.sh.orig", result.stdout)

    def test_optional_checks_apply_to_every_script(self):
        self.assertEqual(self.check(SOURCE).returncode, 0)
        result = self.check(SOURCE + FINDINGS)
        self.assertNotEqual(result.returncode, 0)
        for code in (
            "SC2154",
            "SC2244",
            "SC2249",
            "SC2292",
            "SC2310",
            "SC2312",
        ):
            with self.subTest(code=code):
                self.assertIn(code, result.stdout)
