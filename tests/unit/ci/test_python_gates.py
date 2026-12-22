"""Exercise Python lint ratchets with real source and Git history."""

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.ci import search_syntax
from scripts.ci.python_size import GATES, baseline_path, inventory
from search.operations.shared.paths import repository_root

# This module is also imported under unittest without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = pytest.mark.integration

ROOT = repository_root()
COGNITIVE = "cognitive-complexity"
LENGTH = "module-length"
SOURCE = "search/example.py"


def nested_function(levels):
    lines = ["def calculate(value):"]
    for level in range(1, levels + 1):
        lines.append("    " * level + "if value:")
    lines.append("    " * (levels + 1) + "return value")
    return "\n".join(lines) + "\n"


class PythonGateTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="python-size-")
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        shutil.copyfile(ROOT / "ruff.toml", self.repo / "ruff.toml")
        self.git("init", "--quiet", "--template=")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.test")
        self.git("config", "commit.gpgsign", "false")
        self.git("commit", "--allow-empty", "--quiet", "-m", "base")
        for folder in ("scripts", "tests", "deploy"):
            self.write(f"{folder}/scope_probe.py", "# Scope fixture.\n")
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
        return self.run_module("scripts.ci.python_size", gate)

    def run_module(self, module, *arguments):
        return subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                module,
                *arguments,
                "--base",
                self.base,
            ],
            cwd=self.repo,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            text=True,
            capture_output=True,
            check=False,
        )

    def test_empty_type_baseline_rejects_new_entries(self):
        path = ".basedpyright/baseline.json"
        self.write(path, '{"files": {}}')
        self.commit_base()
        command = [
            sys.executable,
            "-I",
            "-B",
            str(ROOT / "scripts/ci/typecheck-baseline.py"),
            self.base,
        ]
        self.assertEqual(
            subprocess.run(command, cwd=self.repo, check=False).returncode, 0
        )
        self.write(path, '{"files": {"search/example.py": [{}]}}')
        result = subprocess.run(
            command, cwd=self.repo, capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("Type baseline grew from 0 to 1.", result.stderr)

    def test_new_function_at_limit_and_over_limit(self):
        self.baseline(COGNITIVE, {})
        result = self.run_gate(COGNITIVE)
        self.assertEqual(result.returncode, 2)
        self.assertIn("No tracked Python source in: search", result.stderr)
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
        for script in search_syntax.SCRIPTS:
            self.write(script, "# Staged syntax fixture.\n")
        self.write(SOURCE, "# Source syntax fixture.\n")
        syntax = [sys.executable, str(Path(search_syntax.__file__))]
        result = subprocess.run(syntax, cwd=self.repo, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"No Python source in: deploy/docker", result.stderr)
        self.write("deploy/docker/probe.py", "# Deployment syntax fixture.\n")
        result = subprocess.run(syntax, cwd=self.repo, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.repo / "deploy/docker/untracked.py").write_text("bad syntax!\n")
        result = subprocess.run(syntax, cwd=self.repo, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"untracked.py", result.stderr)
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

    def test_new_signature_over_seven_arguments(self):
        self.write(
            SOURCE, "async def work(a, b, c, d, /, e, *, f, g):\n    pass\n"
        )
        self.assertEqual(
            self.run_module("scripts.ci.python_signatures").returncode, 0
        )
        self.write(
            SOURCE, "async def work(a, b, c, d, /, e, *, f, g, h):\n    pass\n"
        )
        result = self.run_module("scripts.ci.python_signatures")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("PLR0913 work", result.stderr)
        self.assertIn("Group related parameters", result.stderr)

    def test_signature_ratchet_follows_existing_definitions(self):
        signature = "def work(a, b, c, d, e, f, g, h):\n"
        self.write(SOURCE, signature + "    return a\n")
        self.commit_base()
        renamed = "search/renamed.py"
        self.git("mv", SOURCE, renamed)
        self.assertEqual(
            self.run_module("scripts.ci.python_signatures").returncode, 0
        )
        self.git("mv", renamed, SOURCE)
        self.write(SOURCE, "\n" + signature + "    return b\n")
        self.assertEqual(
            self.run_module("scripts.ci.python_signatures").returncode, 0
        )
        self.write(
            SOURCE, signature.replace("h):", "h, i):") + "    return a\n"
        )
        result = self.run_module("scripts.ci.python_signatures")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("PLR0913 work", result.stderr)

    @unittest.skipUnless(
        shutil.which("reviewdog"), "requires static lint tools"
    )
    def test_ruff_ratchet_uses_changed_lines(self):
        self.write(SOURCE, "def before(unused):\n    return 0\n")
        self.commit_base()
        self.write(SOURCE, "def before(unused):\n    return 1\n")
        result = self.run_changed_ruff()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        self.write(SOURCE, "def before(revised):\n    return 1\n")
        result = self.run_changed_ruff()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("ARG001", result.stdout + result.stderr)

        self.write("search/new.py", "def added(extra):\n    return 1\n")
        result = self.run_changed_ruff()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("search/new.py", result.stdout + result.stderr)

    @unittest.skipUnless(
        shutil.which("reviewdog"), "requires static lint tools"
    )
    def test_ruff_ratchet_selects_all_scoped_families(self):
        fixture = Path(__file__).with_name("fixtures") / "ruff-ratchet.py.txt"
        source = fixture.read_text(encoding="utf-8")
        self.write(SOURCE, source)
        result = self.run_changed_ruff()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, output)
        for code in ("SIM102", "PTH109", "TRY300"):
            self.assertIn(code, output)
        self.assertNotIn("Failed to lint", output)

    @unittest.skipUnless(
        shutil.which("reviewdog"), "requires static lint tools"
    )
    def test_ruff_ratchet_checks_loop_variable_capture(self):
        self.assert_changed_ruff_rule(
            "B023",
            "def callbacks(values):\n"
            "    return [lambda: value for value in values]\n",
        )

    @unittest.skipUnless(
        shutil.which("reviewdog"), "requires static lint tools"
    )
    def test_ruff_ratchet_checks_deprecated_imports(self):
        self.assert_changed_ruff_rule(
            "UP035",
            "from typing import Iterator\n\n\n"
            "def entries() -> Iterator[str]:\n"
            '    yield "entry"\n',
        )

    @unittest.skipUnless(
        shutil.which("reviewdog"), "requires static lint tools"
    )
    def test_ruff_ratchet_checks_deprecated_generic_annotations(self):
        self.assert_changed_ruff_rule(
            "UP006", "from typing import List\n\nvalues: List[str] = []\n"
        )

    @unittest.skipUnless(
        shutil.which("reviewdog"), "requires static lint tools"
    )
    def test_ruff_ratchet_preserves_python39_runtime_annotations(self):
        self.write(
            SOURCE,
            "from __future__ import annotations\n"
            "from typing import Optional, Union\n"
            "\n"
            "value: Optional[Union[int, str]] = None\n",
        )
        result = self.run_changed_ruff()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(
        shutil.which("reviewdog"), "requires static lint tools"
    )
    def test_ruff_ratchet_checks_list_building(self):
        self.assert_changed_ruff_rule(
            "PERF401",
            "def normalize(values):\n"
            "    cleaned = []\n"
            "    for value in values:\n"
            "        cleaned.append(value.strip())\n"
            "    return cleaned\n",
        )

    @unittest.skipUnless(
        shutil.which("reviewdog"), "requires static lint tools"
    )
    def test_ruff_ratchet_checks_processes_started_with_a_shell(self):
        self.assert_changed_ruff_rule(
            "S605", 'import os\n\nos.system("true")\n'
        )

    @unittest.skipUnless(
        shutil.which("reviewdog"), "requires static lint tools"
    )
    def test_ruff_ratchet_checks_exceptions_that_are_never_raised(self):
        self.assert_changed_ruff_rule(
            "PLW0133", 'def validate():\n    ValueError("invalid value")\n'
        )

    @unittest.skipUnless(
        shutil.which("reviewdog"), "requires static lint tools"
    )
    def test_ruff_ratchet_checks_class_method_receiver_names(self):
        self.assert_changed_ruff_rule(
            "N804",
            "class Example:\n"
            "    @classmethod\n"
            "    def create(klass):\n"
            "        return klass()\n",
        )

    @unittest.skipUnless(
        shutil.which("reviewdog"), "requires static lint tools"
    )
    def test_ruff_ratchet_checks_instance_method_receiver_names(self):
        self.assert_changed_ruff_rule(
            "N805",
            "class Example:\n"
            "    def describe(instance):\n"
            "        return type(instance).__name__\n",
        )

    @unittest.skipUnless(
        shutil.which("reviewdog"), "requires static lint tools"
    )
    def test_ruff_ratchet_checks_exception_names(self):
        self.assert_changed_ruff_rule(
            "N818", "class InvalidInput(ValueError):\n    pass\n"
        )

    @unittest.skipUnless(
        shutil.which("reviewdog"), "requires static lint tools"
    )
    def test_ruff_ratchet_checks_blocking_open_in_async_code(self):
        self.assert_changed_ruff_rule(
            "ASYNC230",
            "async def read(path):\n"
            "    with open(path) as stream:\n"
            "        return stream.read()\n",
        )

    @unittest.skipUnless(
        shutil.which("reviewdog"), "requires static lint tools"
    )
    def test_ruff_ratchet_checks_blocking_path_calls_in_async_code(self):
        self.assert_changed_ruff_rule(
            "ASYNC240",
            "from pathlib import Path\n\n\n"
            "async def read(path):\n"
            "    return Path(path).read_text()\n",
        )

    @unittest.skipUnless(
        shutil.which("reviewdog"), "requires static lint tools"
    )
    def test_ruff_ratchet_checks_nested_context_managers(self):
        output = self.assert_changed_ruff_rule(
            "SIM117",
            "def read(first, second):\n"
            "    with first:\n"
            "        with second:\n"
            "            return True\n",
        )
        self.assertIn(
            "Use a single `with` statement with multiple contexts", output
        )

    def assert_changed_ruff_rule(self, code, source):
        self.write(SOURCE, source)
        self.commit_base()
        self.write(SOURCE, source + "\n# Unrelated edit.\n")
        result = self.run_changed_ruff()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        self.write("search/new.py", source)
        result = self.run_changed_ruff()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, output)
        self.assertIn(code, output)
        self.assertIn("search/new.py", output)
        self.assertNotIn(SOURCE, output)
        return output

    def run_changed_ruff(self):
        for folder in ("scripts", "tests", "deploy"):
            (self.repo / folder).mkdir(exist_ok=True)
        script_dir = self.repo / "scripts/ci"
        script_dir.mkdir(exist_ok=True)
        for name in ("tools.env", "static-check.sh", "ruff-changed.toml"):
            shutil.copyfile(ROOT / "scripts/ci" / name, script_dir / name)
        return subprocess.run(
            ["bash", "scripts/ci/static-check.sh", "ruff-changed"],
            cwd=self.repo,
            env={**os.environ, "BASE_SHA": self.base},
            capture_output=True,
            text=True,
            check=False,
        )
