"""Keep native unused-code checks narrow without hiding future dead code."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
SCRIPT = ROOT / "scripts/ci/source/python-unused.sh"


@unittest.skipUnless(
    importlib.util.find_spec("vulture"),
    "Vulture is installed in the CI test image",
)
class PythonUnusedGateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="python-unused-gate-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for relative in (
            "scripts/ci/source",
            "src",
            "tests",
            "deploy/docker",
        ):
            (self.root / relative).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(
            SCRIPT, self.root / "scripts/ci/source/python-unused.sh"
        )
        # The interpreter running these tests owns the installed Vulture.
        self.environment = {
            **os.environ,
            "PATH": str(Path(sys.executable).parent)
            + os.pathsep
            + os.environ["PATH"],
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        signatures = {
            "src/depositarai/catalog/metadata.py": "attrs",
            "src/depositarai/operations/metadata_sync/source.py": (
                "req, fp, code, msg, newurl"
            ),
            "src/depositarai/reranker/server.py": "message, explain",
            "src/depositarai/transport/http.py": "req, msg, newurl",
            "tests/operations/shared/test_runtime_helpers.py": (
                "exc_type, exc, traceback"
            ),
        }
        for relative, arguments in signatures.items():
            self.write(
                relative, f"def framework_override({arguments}):\n    pass\n"
            )
        self.write("src/depositarai/caller.py", "framework_override\n")

    def write(self, relative, source):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    def run_gate(self):
        return subprocess.run(
            ["bash", str(self.root / "scripts/ci/source/python-unused.sh")],
            cwd=self.root.parent,
            env=self.environment,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def test_required_framework_arguments_are_accepted(self):
        result = self.run_gate()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Python unused-code checks passed.", result.stdout)

    def test_new_unused_argument_in_each_product_root_is_rejected(self):
        for root in ("src", "scripts", "tests", "deploy/docker"):
            with self.subTest(root=root):
                relative = root + "/new_component.py"
                self.write(
                    relative,
                    "def component(unread_argument_probe):\n    pass\n",
                )
                result = self.run_gate()
                self.assertEqual(
                    3, result.returncode, result.stdout + result.stderr
                )
                self.assertIn(
                    "unused variable 'unread_argument_probe'", result.stdout
                )
                self.assertNotIn(
                    "Python unused-code checks passed.", result.stdout
                )
                (self.root / relative).unlink()

    def test_a_function_that_only_a_test_calls_is_rejected(self):
        self.write("src/depositarai/new.py", "def left_over():\n    pass\n")
        self.write("tests/test_new.py", "left_over()\n")
        result = self.run_gate()
        self.assertEqual(3, result.returncode, result.stdout + result.stderr)
        self.assertIn("unused function 'left_over'", result.stdout)

    def test_waived_names_in_a_different_file_are_still_rejected(self):
        self.write(
            "src/depositarai/new_component.py",
            "def component(fp, message, req, code, msg, newurl, "
            "explain, exc_type, exc, traceback):\n"
            "    pass\n",
        )
        result = self.run_gate()
        self.assertEqual(3, result.returncode, result.stdout + result.stderr)
        for name in (
            "fp",
            "message",
            "req",
            "code",
            "msg",
            "newurl",
            "explain",
            "exc_type",
            "exc",
            "traceback",
        ):
            with self.subTest(name=name):
                self.assertIn(f"unused variable '{name}'", result.stdout)

    def test_framework_files_still_reject_other_unused_arguments(self):
        self.write(
            "src/depositarai/catalog/metadata.py",
            (
                "def framework_override(attrs, unexpected_unused_probe):\n"
                "    pass\n"
            ),
        )
        result = self.run_gate()
        self.assertEqual(3, result.returncode, result.stdout + result.stderr)
        self.assertIn(
            "unused variable 'unexpected_unused_probe'", result.stdout
        )
        self.assertNotIn("unused variable 'newurl'", result.stdout)

    def test_framework_files_still_reject_unreachable_code(self):
        self.write(
            "src/depositarai/reranker/server.py",
            (
                "def framework_override(explain):\n"
                "    return\n"
                "    print('unreachable')\n"
            ),
        )
        result = self.run_gate()
        self.assertEqual(3, result.returncode, result.stdout + result.stderr)
        self.assertIn("unreachable code after 'return'", result.stdout)


if __name__ == "__main__":
    unittest.main()
