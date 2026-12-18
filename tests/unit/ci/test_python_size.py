"""Exercise the Python size checks with real source and Git history."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.ci.python_size import GATES, baseline_path, inventory

ROOT = Path(__file__).resolve().parents[3]
COGNITIVE = "cognitive-complexity"
LENGTH = "module-length"
SOURCE = "search/example.py"


def nested_function(levels):
    lines = ["def calculate(value):"]
    for level in range(1, levels + 1):
        lines.append("    " * level + "if value:")
    lines.append("    " * (levels + 1) + "return value")
    return "\n".join(lines) + "\n"


class PythonSizeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="python-size-")
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        self.git("init", "--quiet", "--template=")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.test")
        self.git("config", "commit.gpgsign", "false")
        self.git("commit", "--allow-empty", "--quiet", "-m", "base")
        self.base = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        return subprocess.check_output(
            ["git", *args], cwd=self.repo, text=True
        )

    def write(self, path, source):
        destination = self.repo / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(source, encoding="utf-8")
        self.git("add", "--", path)

    def baseline(self, name, entries):
        book = {
            "kind": "debt baseline",
            "tracking_issue": 913,
            "entries": entries,
        }
        self.write(baseline_path(name), json.dumps(book))

    def commit_base(self):
        self.git("commit", "--quiet", "-m", "inherit debt")
        self.base = self.git("rev-parse", "HEAD").strip()

    def run_gate(self, gate):
        return subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "scripts.ci.python_size",
                gate,
                "--base",
                self.base,
            ],
            cwd=self.repo,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            text=True,
            capture_output=True,
            check=False,
        )

    def test_new_function_at_limit_and_over_limit(self):
        self.baseline(COGNITIVE, {})
        self.write(SOURCE, nested_function(5))
        self.assertEqual(self.run_gate(COGNITIVE).returncode, 0)
        self.write(
            SOURCE,
            nested_function(6).replace(
                "if value:", "if (\n        value\n    ):", 1
            ),
        )
        result = self.run_gate(COGNITIVE)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("calculate: new -> 21 (limit 15)", result.stderr)
        self.assertIn("Extract an independent decision", result.stderr)

    def test_cognitive_baseline_can_only_shrink(self):
        self.write(SOURCE, nested_function(6))
        self.commit_base()
        self.baseline(COGNITIVE, {SOURCE: {"calculate": 21}})
        self.assertEqual(self.run_gate(COGNITIVE).returncode, 0)
        self.commit_base()
        self.write(SOURCE, nested_function(7))
        self.baseline(COGNITIVE, {SOURCE: {"calculate": 28}})
        result = self.run_gate(COGNITIVE)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("calculate: 21 -> 28 (limit 21)", result.stderr)
        self.write(SOURCE, nested_function(5))
        result = self.run_gate(COGNITIVE)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("remove its entry", result.stderr)
        self.baseline(COGNITIVE, {})
        self.assertEqual(self.run_gate(COGNITIVE).returncode, 0)

    def test_first_baseline_cannot_hide_new_debt(self):
        self.write(SOURCE, nested_function(6))
        self.baseline(COGNITIVE, {SOURCE: {"calculate": 21}})
        result = self.run_gate(COGNITIVE)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("calculate: new -> 21", result.stderr)

    def test_local_function_has_a_separate_score(self):
        inner = "".join(
            "    " + line + "\n" for line in nested_function(6).splitlines()
        )
        self.write(SOURCE, "def outer():\n" + inner + "    return calculate\n")
        entries = inventory(self.repo, GATES[COGNITIVE])
        self.assertEqual(entries[SOURCE]["outer::calculate"], 21)

    def test_new_module_at_limit_and_over_limit(self):
        self.baseline(LENGTH, {})
        self.write("tests/test_large.py", "# fixture\n" * 1001)
        self.write(SOURCE, "# line\n" * 999 + "# final line without newline")
        self.assertEqual(self.run_gate(LENGTH).returncode, 0)
        self.write(SOURCE, "# line\n" * 1001)
        result = self.run_gate(LENGTH)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("<module>: new -> 1001 (limit 1000)", result.stderr)
        self.assertIn("Move an independent responsibility", result.stderr)

    def test_module_length_baseline_can_only_shrink(self):
        self.write(SOURCE, "# line\n" * 1002)
        self.commit_base()
        self.baseline(LENGTH, {SOURCE: {"<module>": 1002}})
        self.assertEqual(self.run_gate(LENGTH).returncode, 0)
        self.commit_base()
        self.write(SOURCE, "# line\n" * 1003)
        self.baseline(LENGTH, {SOURCE: {"<module>": 1003}})
        result = self.run_gate(LENGTH)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("<module>: 1002 -> 1003 (limit 1002)", result.stderr)
        self.write(SOURCE, "# line\n" * 1001)
        self.baseline(LENGTH, {SOURCE: {"<module>": 1001}})
        self.assertEqual(self.run_gate(LENGTH).returncode, 0)
