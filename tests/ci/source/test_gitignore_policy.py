from __future__ import annotations

import subprocess
import unittest

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()


def check_ignore(path: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "check-ignore", "-q", "--", path],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )


class SearchGitIgnorePolicyTests(unittest.TestCase):
    def test_editable_install_leaves_a_clean_checkout(self):
        # Releases refuse a checkout with files that Git doesn't know.
        # An install from before the rename has its folder at the root.
        for folder in ("src/depositarai.egg-info", "depositarai.egg-info"):
            with self.subTest(folder=folder):
                result = check_ignore(f"{folder}/PKG-INFO")
                self.assertEqual(0, result.returncode, result.stderr)


if __name__ == "__main__":
    unittest.main()
