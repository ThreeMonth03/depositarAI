"""Check that every tracked source file is in the scope of its linter.

The web lint tests make the same check for JavaScript and TypeScript.
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from shutil import which

from scripts.ci.dockerfile_style import dockerfiles
from search.operations.shared.paths import repository_root

# This module is also imported under unittest without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = pytest.mark.integration

ROOT = repository_root()
RUFF = "ruff check --config ruff.toml --show-files"
YAMLLINT = "yamllint --list-files -c .yamllint.yml"


def lines(*command, **env):
    output = subprocess.check_output(
        command, cwd=ROOT, env={**os.environ, **env}, text=True
    )
    return {line.removeprefix(f"{ROOT}/") for line in output.splitlines()}


def tracked(*patterns):
    return lines("git", "ls-files", "--", *patterns)


def gate(path, pattern):
    return re.search(pattern, (ROOT / path).read_text(), re.MULTILINE)[1]


def passed_to(tool, *command):
    """List what a gate passes to a tool that cannot list its own files."""
    with tempfile.TemporaryDirectory() as directory:
        stub = Path(directory, tool)
        stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        stub.chmod(0o700)
        return lines(*command, PATH=f"{directory}:{os.environ['PATH']}")


@unittest.skipUnless(which("ruff") and which("yamllint"), "needs lint tools")
class LintCoverageTests(unittest.TestCase):
    def check(self, sources, checked, rendered=()):
        self.assertTrue(sources)
        missed = {p for p in sources - checked if not p.startswith(rendered)}
        self.assertEqual(set(), missed)

    def test_python(self):
        roots = gate("scripts/ci/python-lint.sh", r"^lint_paths=\((.+)\)$")
        self.check(tracked("*.py"), lines(*RUFF.split(), *roots.split()))

    def test_shell(self):
        command = gate("Makefile", r'^\tbash .*-ec "(.+ shellcheck .+)"$')
        checked = passed_to("shellcheck", "bash", "-c", command)
        self.check(tracked("*.sh", "*.bash"), checked)

    def test_lua(self):
        command = ("bash", "scripts/ci/static-check.sh", "lua")
        self.check(tracked("*.lua"), passed_to("luacheck", *command))

    def test_yaml(self):
        # The YAML gate checks the Helm sources that it ignores here after
        # rendering. The exception registry limits that list.
        ignored = gate(".yamllint.yml", r"^ignore: \|\n((?:  .+\n)+)").split()
        files = tracked("*.yml", "*.yaml")
        checked = lines(*YAMLLINT.split(), *files)
        self.check(files, checked, tuple(ignored))

    def test_dockerfiles(self):
        files = tracked("*Dockerfile", "*Dockerfile.*", "*.dockerfile")
        checked = {str(path) for path in dockerfiles(ROOT)}
        self.check(files - tracked("*.dockerignore"), checked)
