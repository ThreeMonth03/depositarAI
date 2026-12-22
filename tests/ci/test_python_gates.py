"""Exercise Python lint ratchets with real source and Git history."""

import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.ci import search_syntax
from scripts.ci.python_size import cognitive_scores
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

    def test_a_type_baseline_is_rejected(self):
        settings = "[tool.basedpyright]\n"
        self.write("pyproject.toml", settings)
        command = [
            "bash",
            str(ROOT / "scripts/ci/static-check.sh"),
            "type-baseline",
        ]

        def check():
            return subprocess.run(
                command,
                cwd=self.repo,
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(check().returncode, 0)
        # Even an empty baseline fails, so nobody can start to fill it.
        self.write(".basedpyright/baseline.json", '{"files": {}}')
        result = check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Fix the type errors", result.stderr)
        self.git("rm", "--quiet", "--force", ".basedpyright/baseline.json")
        self.assertEqual(check().returncode, 0)
        self.write("pyproject.toml", settings + 'baselineFile = "debt.json"\n')
        self.assertEqual(check().returncode, 1)

    def assert_gate_fails(self, gate, *messages):
        result = self.run_gate(gate)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for message in messages:
            self.assertIn(message, result.stderr)

    def assert_gate_passes(self, gate):
        result = self.run_gate(gate)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_new_function_at_limit_and_over_limit(self):
        result = self.run_gate(COGNITIVE)
        self.assertEqual(result.returncode, 2)
        self.assertIn("No tracked Python source in: search", result.stderr)
        self.write(SOURCE, nested_function(5))
        self.assert_gate_passes(COGNITIVE)
        self.write(
            SOURCE,
            nested_function(6).replace(
                "if value:", "if (\n        value\n    ):", 1
            ),
        )
        self.assert_gate_fails(
            COGNITIVE,
            "calculate: new -> 21 (limit 15)",
            "Extract an independent decision",
        )

    def test_a_function_above_the_limit_can_only_shrink(self):
        self.write(SOURCE, nested_function(7))
        self.commit_base()
        self.assert_gate_passes(COGNITIVE)
        self.write(SOURCE, "# Moved down.\n" + nested_function(7))
        self.assert_gate_passes(COGNITIVE)
        self.write(SOURCE, nested_function(8))
        self.assert_gate_fails(COGNITIVE, "calculate: 28 -> 36 (limit 28)")
        self.write(SOURCE, nested_function(6))
        self.assert_gate_passes(COGNITIVE)
        # The smaller size becomes the ceiling once it is on the base.
        self.commit_base()
        self.write(SOURCE, nested_function(7))
        self.assert_gate_fails(COGNITIVE, "calculate: 21 -> 28 (limit 21)")

    def test_one_function_cannot_grow_while_another_shrinks(self):
        def pair(first, second):
            return (
                nested_function(first).replace("calculate", "first")
                + "\n\n"
                + nested_function(second).replace("calculate", "second")
            )

        self.write(SOURCE, pair(8, 6))
        self.commit_base()
        self.write(SOURCE, pair(4, 7))
        self.assert_gate_fails(COGNITIVE, "second: 21 -> 28 (limit 21)")
        # An allowance does not pass to a renamed or additional function.
        self.write(SOURCE, pair(8, 6).replace("second", "third"))
        self.assert_gate_fails(COGNITIVE, "third: new -> 21 (limit 15)")

    def test_a_size_allowance_follows_only_a_recognized_rename(self):
        filler = "".join(f"VALUE_{index} = {index}\n" for index in range(40))
        renamed = "search/renamed.py"
        self.write(SOURCE, filler + nested_function(6))
        self.commit_base()
        self.git("mv", SOURCE, renamed)
        self.assert_gate_passes(COGNITIVE)
        self.write(renamed, filler + nested_function(7))
        self.assert_gate_fails(COGNITIVE, "calculate: 21 -> 28 (limit 21)")
        # Rewritten beyond Git's similarity threshold, the file is new.
        self.write(renamed, nested_function(6))
        self.assert_gate_fails(COGNITIVE, "calculate: new -> 21 (limit 15)")
        # A copy is new code, even when the original keeps its allowance.
        self.write(SOURCE, filler + nested_function(6))
        self.write(renamed, filler + nested_function(6))
        self.assert_gate_fails(COGNITIVE, f"{renamed!r} calculate: new -> 21")

    def test_a_test_module_moved_into_production_gets_no_allowance(self):
        test_module = "tests/large.py"
        self.write(SOURCE, "# Scope fixture.\n")
        self.write(test_module, "# line\n" * 1002)
        self.commit_base()
        self.write(test_module, "# line\n" * 1003)
        self.assert_gate_passes(LENGTH)
        self.write(test_module, "# line\n" * 1002)
        self.git("mv", test_module, "search/large.py")
        self.assert_gate_fails(LENGTH, "<module>: new -> 1002 (limit 1000)")

    def test_a_missing_merge_base_fails(self):
        self.write(SOURCE, "# Scope fixture.\n")
        self.commit_base()
        history = self.base
        self.git("checkout", "--quiet", "--orphan", "unrelated")
        self.commit_base()
        for base in (history, "0" * 40, "origin/main"):
            for module, *gate in (
                ("scripts.ci.python_size", COGNITIVE),
                ("scripts.ci.python_size", LENGTH),
                ("scripts.ci.python_signatures",),
            ):
                with self.subTest(base=base, module=module, gate=gate):
                    self.base = base
                    result = self.run_module(module, *gate)
                    self.assertEqual(result.returncode, 2, result.stdout)
                    self.assertIn("comparison commit", result.stderr)

    def test_local_function_has_a_separate_score(self):
        inner = "".join(
            "    " + line + "\n" for line in nested_function(6).splitlines()
        )
        source = "def outer():\n" + inner + "    return calculate\n"
        scores = cognitive_scores(SOURCE, source)
        self.assertEqual(scores["outer::calculate"], 21)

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
        self.write("tests/test_large.py", "# fixture\n" * 1001)
        self.write(SOURCE, "# line\n" * 999 + "# final line without newline")
        self.assertEqual(self.run_gate(LENGTH).returncode, 0)
        self.write(SOURCE, "# line\n" * 1001)
        result = self.run_gate(LENGTH)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("<module>: new -> 1001 (limit 1000)", result.stderr)
        self.assertIn("Move an independent responsibility", result.stderr)

    def test_a_module_above_the_limit_can_only_shrink(self):
        self.write(SOURCE, "# line\n" * 1002)
        self.commit_base()
        self.write(SOURCE, "# line\n" * 1003)
        self.assert_gate_fails(LENGTH, "<module>: 1002 -> 1003 (limit 1002)")
        self.write(SOURCE, "# line\n" * 1001)
        self.assert_gate_passes(LENGTH)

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
