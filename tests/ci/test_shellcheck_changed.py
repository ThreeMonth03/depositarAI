"""Check which optional ShellCheck findings the shared gate blocks."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from shutil import which

from search.operations.shared.paths import repository_root

# This module is also imported under unittest without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = pytest.mark.integration

ROOT = repository_root()
SHELL_SOURCE = """#!/usr/bin/env bash
set -e
printf '%s\\n' "$EXISTING_UNSET"
"""


@unittest.skipUnless(
    which("shellcheck") and which("reviewdog"), "requires the CI shell tools"
)
class ShellCheckChangedTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.test")
        self.git("config", "commit.gpgsign", "false")
        (self.repo / "scripts/ci").mkdir(parents=True)
        (self.repo / "scripts/ci/shellcheck-changed.sh").write_bytes(
            (ROOT / "scripts/ci/shellcheck-changed.sh").read_bytes()
        )
        self.script = self.repo / "shell fixture"
        self.script.write_text(SHELL_SOURCE)
        self.base = self.commit("base")

    def git(self, *args):
        return subprocess.check_output(
            ["git", *args], cwd=self.repo, text=True
        ).strip()

    def commit(self, label):
        self.git("add", ".")
        self.git("commit", "-qm", label)
        return self.git("rev-parse", "HEAD")

    def check(self, source):
        self.script.write_text(SHELL_SOURCE + source)
        self.commit("change")
        return subprocess.run(
            ["bash", ROOT / "scripts/ci/static-check.sh", "shell"],
            cwd=self.repo,
            env={**os.environ, "BASE_SHA": self.base},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_unchanged_findings_and_unbraced_expansions_pass(self):
        result = self.check("value=ready\nprintf '%s\\n' \"$value\"\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_change_without_shell_sources_passes(self):
        (self.repo / "notes.txt").write_text("not a shell source\n")
        self.commit("change")
        result = subprocess.run(
            ["bash", ROOT / "scripts/ci/static-check.sh", "shell"],
            cwd=self.repo,
            env={**os.environ, "BASE_SHA": self.base},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_whole_tree_check_rejects_missing_defaults_and_brackets(self):
        command = next(
            line.strip()
            for line in (ROOT / "Makefile").read_text().splitlines()
            if "xargs -0 -r shellcheck" in line
        )
        source = '[ "$1" = a ]\ncase "$1" in a) echo ;; esac\n'
        for text, codes in ((source, {"SC2249", "SC2292"}), ("true\n", {})):
            (self.repo / "tree.sh").write_text("#!/bin/bash\n" + text)
            self.git("add", ".")
            result = subprocess.run(
                ["bash", "-c", command],
                cwd=self.repo,
                capture_output=True,
                text=True,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertEqual(bool(result.returncode), bool(codes), output)
            for code in codes:
                self.assertIn(code, output)

    def test_new_optional_findings_fail(self):
        fixture = Path(__file__).with_name("fixtures") / (
            "shellcheck-optional.sh.txt"
        )
        result = self.check(fixture.read_text())
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("shell fixture", output)
        self.assertNotIn("EXISTING_UNSET", output)
        for code in ("SC2154", "SC2244", "SC2310", "SC2312"):
            with self.subTest(code=code):
                self.assertIn(code, output)
