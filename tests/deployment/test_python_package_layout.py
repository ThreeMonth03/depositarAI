"""Guard responsibility-based packages and side-effect-free initializers."""

from __future__ import annotations

import ast
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = next(
    parent
    for parent in Path(__file__).resolve().parents
    if (parent / "src/depositarai").is_dir() and (parent / "deploy").is_dir()
)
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
    def test_package_initializers_contain_only_documentation(self) -> None:
        for relative in PACKAGE_PATHS:
            with self.subTest(package=relative):
                initializer = ROOT / relative / "__init__.py"
                tree = ast.parse(
                    initializer.read_text(), filename=str(initializer)
                )
                self.assertIsNotNone(ast.get_docstring(tree), str(initializer))
                self.assertEqual(1, len(tree.body), str(initializer))

    def test_conversation_version_import_needs_only_standard_library(
        self,
    ) -> None:
        transport_modules = {
            "depositarai",
            "depositarai.transport",
            "depositarai.transport.version",
        }
        script = FIXTURES / "conversation_version_import.py"
        for module, allowed in (
            ("depositarai.transport.version", transport_modules),
            (
                "depositarai.api.shared.config",
                transport_modules
                | {
                    "depositarai.api",
                    "depositarai.api.shared",
                    "depositarai.api.shared.config",
                },
            ),
        ):
            completed = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-B",
                    str(script),
                    str(ROOT),
                    module,
                    *sorted(allowed),
                ],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
            with self.subTest(module=module):
                self.assertEqual(0, completed.returncode, completed.stderr)

    def test_package_imports_keep_implementations_and_heavy_deps_unloaded(
        self,
    ) -> None:
        # -I ignores caller PYTHONPATH/site settings; -S needs no installed app
        # dependencies; -B avoids creating source artifacts in the checkout.
        packages = tuple(
            path.removeprefix("src/").replace("/", ".")
            for path in PACKAGE_PATHS
        )
        script = FIXTURES / "lightweight_package_imports.py"
        completed = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                str(script),
                str(ROOT),
                *packages,
            ],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("package imports are lightweight\n", completed.stdout)
        self.assertEqual("", completed.stderr)


if __name__ == "__main__":
    unittest.main()
