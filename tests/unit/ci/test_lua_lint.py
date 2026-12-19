"""Check the shared Lua gate rejects undefined globals."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from shutil import which

ROOT = Path(__file__).resolve().parents[3]


@unittest.skipUnless(which("luacheck"), "requires the pinned Luacheck tool")
class LuaLintTests(unittest.TestCase):
    def test_undefined_global_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "fixture.lua").write_text("return misspelled_name\n")
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "add", "fixture.lua"], cwd=repo, check=True)
            result = subprocess.run(
                ["bash", ROOT / "scripts/ci/static-check.sh", "lua"],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fixture.lua", result.stdout)
        self.assertIn("W113", result.stdout)
