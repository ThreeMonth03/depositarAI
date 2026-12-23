"""Check that every tracked source file is in the scope of its linter.

The web lint tests make the same check for JavaScript and TypeScript.
"""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from shutil import which

from depositarai.operations.shared.paths import repository_root
from scripts.ci.source.dockerfile_style import dockerfiles

ROOT = repository_root()
RUFF = "ruff check --config ruff.toml --show-files"
YAMLLINT = "yamllint --list-files -c .yamllint.yml --"
PYTHON = ("*.py", "*.pyi", "*.pyw", "*.ipynb")
SHELL = ("*.sh", "*.bash", "*.dash", "*.ksh", "*.zsh")


def lines(*command, **env):
    output = subprocess.check_output(
        command, cwd=ROOT, env={**os.environ, **env}, text=True
    )
    return {line.removeprefix(f"{ROOT}/") for line in output.splitlines()}


def tracked(*patterns):
    # Without -z, Git quotes names that have characters outside ASCII.
    command = ("git", "ls-files", "-z", "--", *patterns)
    output = subprocess.check_output(command, cwd=ROOT)
    return {os.fsdecode(name) for name in output.split(b"\0") if name}


def started_by(interpreter):
    """List tracked files whose first line names an interpreter."""
    first = re.compile(rb"#!.*\b" + interpreter + rb"\b")
    found = set()
    for name in tracked():
        with (ROOT / name).open("rb") as source:
            if first.match(source.readline(128)):
                found.add(name)
    return found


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
        roots = gate(
            "scripts/ci/source/python-lint.sh", r"^lint_paths=\((.+)\)$"
        )
        checked = lines(*RUFF.split(), *roots.split())
        self.check(tracked(*PYTHON) | started_by(rb"python[0-9.]*"), checked)

    def test_shell(self):
        command = ("bash", "scripts/ci/source/shell-check.sh")
        scripts = tracked(*SHELL) | started_by(rb"[a-z]*sh")
        for tool in ("shfmt", "shellcheck"):
            with self.subTest(tool=tool):
                self.check(scripts, passed_to(tool, *command))

    def test_lua(self):
        command = ("bash", "scripts/ci/source/lua-check.sh")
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
