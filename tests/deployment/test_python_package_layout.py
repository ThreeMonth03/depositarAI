"""Guard responsibility-based packages and side-effect-free initializers."""

from __future__ import annotations

import unittest
from pathlib import Path

from tests.deployment.fixtures.isolated import ROOT, run_isolated

FIXTURES = Path(__file__).with_name("fixtures")
PACKAGE_PATHS = (
    "src/depositarai",
    "src/depositarai/http_server",
    "src/depositarai/transport",
    "src/depositarai/catalog",
    "src/depositarai/quality",
    "src/depositarai/operations",
    "src/depositarai/operations/catalog",
    "src/depositarai/operations/deployment",
    "src/depositarai/operations/deployment/public_entry",
    "src/depositarai/operations/metadata_sync",
    "src/depositarai/operations/documents",
    "src/depositarai/operations/shared",
    "src/depositarai/api",
    "src/depositarai/api/conversation",
    "src/depositarai/api/retrieval",
    "src/depositarai/api/shared",
)


class PythonPackageLayoutTests(unittest.TestCase):
    def test_conversation_version_import_needs_only_standard_library(
        self,
    ) -> None:
        script = FIXTURES / "conversation_version_import.py"
        completed = run_isolated(str(script), str(ROOT))
        self.assertEqual(0, completed.returncode, completed.stderr)

    def test_package_imports_keep_implementations_and_heavy_deps_unloaded(
        self,
    ) -> None:
        packages = tuple(
            path.removeprefix("src/").replace("/", ".")
            for path in PACKAGE_PATHS
        )
        script = FIXTURES / "lightweight_package_imports.py"
        completed = run_isolated(str(script), str(ROOT), *packages)
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("package imports are lightweight\n", completed.stdout)
        self.assertEqual("", completed.stderr)


if __name__ == "__main__":
    unittest.main()
