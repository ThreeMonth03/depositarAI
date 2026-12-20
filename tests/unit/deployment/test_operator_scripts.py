"""Guard Helm-owned Deployment restarts in operator commands."""

import os
import re
import subprocess
import unittest
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
OPERATOR_PATHS = (
    "scripts",
    "search/operations",
    "deploy",
    ".github/actions",
    ".github/workflows",
    "*.sh",
    "*.bash",
    "*.zsh",
    "*.ksh",
    "*.fish",
    "*.mk",
    "*Makefile",
    "makefile",
    "GNUmakefile",
    "*.md",
    "*.markdown",
    ":(exclude)tests",
    ":(exclude)search/tests",
)

# Shell words and quoted argv entries can span lines. Kubectl accepts its
# persistent flags on either side of the rollout subcommand.
GAP = r"""['"]?(?:[\s,]|\\\r?\n)+['"]?"""
VALUE = r"""(?:"[^"\r\n]*"|'[^'\r\n]*'|\$\([^)\r\n]*\)|[^\s,'";&|()\\]+)"""
FLAGS = rf"(?:--?[\w-]+(?:={VALUE})?{GAP}(?:(?!-){VALUE}{GAP})?)*"
RESTART = re.compile(
    rf"(?<![\w-])kubectl{GAP}{FLAGS}rollout{GAP}{FLAGS}restart(?![\w-])"
)
FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})([^\r\n]*)$", re.MULTILINE)


def markdown_blocks(text):
    fence = ""
    start = 0
    for match in FENCE.finditer(text):
        marker, info = match.groups()
        if not fence:
            fence = marker
            start = match.end()
        elif marker.startswith(fence) and not info.strip():
            yield start, text[start : match.start()]
            fence = ""
    if fence:
        yield start, text[start:]


def operator_sources():
    paths = subprocess.check_output(
        [
            "git",
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            "--deduplicate",
            "--",
            *OPERATOR_PATHS,
        ],
        cwd=ROOT,
        timeout=10,
    )
    for name in os.fsdecode(paths).split("\0"):
        path = ROOT / name
        if path.is_file():
            yield name, path.read_text(encoding="utf-8"), path.suffix


class OperatorRestartTests(unittest.TestCase):
    def test_repository_uses_helm_values_for_deployment_restarts(self):
        violations = []
        for name, text, suffix in operator_sources():
            if suffix in {".md", ".markdown"}:
                regions = markdown_blocks(text)
            else:
                regions = ((0, text),)
            for offset, region in regions:
                for match in RESTART.finditer(region):
                    line = text.count("\n", 0, offset + match.start()) + 1
                    violations.append(f"{name}:{line}")
        self.assertFalse(
            violations, "Use Helm restartTokens in " + ", ".join(violations)
        )

    def test_restart_command_forms(self):
        for command in (
            'kubectl\t-n "$NAMESPACE" \\\n  rollout restart deployment/web',
            "kubectl --context=fixture rollout --namespace=test restart",
            '["kubectl", "--context", context,\n "rollout", "restart"]',
            '"/usr/bin/kubectl" -n fixture rollout restart deployment/web',
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(RESTART.search(command))
        self.assertIsNone(
            RESTART.search("kubectl rollout status deployment/web")
        )
