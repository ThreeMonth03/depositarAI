"""Check the shared Lua gate rejects undefined globals and long branches."""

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


@unittest.skipUnless(which("luacheck"), "requires the pinned Luacheck tool")
class LuaLintTests(unittest.TestCase):
    def check(self, path, source):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "tests").mkdir()
            (repo / path).write_text(source)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "add", path], cwd=repo, check=True)
            return subprocess.run(
                ["bash", ROOT / "scripts/ci/static-check.sh", "lua"],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )

    def test_only_the_main_chunk_of_a_test_has_a_higher_limit(self):
        for path, function, limit in (
            ("fixture.lua", False, 10),
            ("fixture.lua", True, 10),
            ("tests/fixture.lua", False, 30),
            ("tests/fixture.lua", True, 10),
        ):
            for branches in (limit - 1, limit):
                with self.subTest(path=path, function=function):
                    source = "if ... then print() end\n" * branches
                    if function:
                        source = f"return function(...)\n{source}end\n"
                    result = self.check(path, source)
                    self.assertEqual(
                        "W561" in result.stdout, branches == limit
                    )
                    self.assertEqual(
                        bool(result.returncode), branches == limit
                    )

    def test_undefined_global_fails(self):
        result = self.check("fixture.lua", "return misspelled_name\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fixture.lua", result.stdout)
        self.assertIn("W113", result.stdout)
