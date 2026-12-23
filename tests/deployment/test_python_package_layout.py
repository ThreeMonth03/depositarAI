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
MODULE_MOVES = {
    "src/depositarai/operations/deployment/shared_batch_capture.py": (
        "src/depositarai/quality/capture.py"
    ),
    "src/depositarai/customer_service.py": (
        "src/depositarai/api/retrieval/results.py"
    ),
    "src/depositarai/customer_service_ollama.py": "src/depositarai/scope.py",
    "src/depositarai/operations/deployment/public_entry.py": (
        "src/depositarai/operations/deployment/public_entry/profile.py"
    ),
    "src/depositarai/operations/catalog_backend.py": (
        "src/depositarai/operations/catalog/backend.py"
    ),
    "src/depositarai/operations/catalog_execution.py": (
        "src/depositarai/operations/catalog/execution.py"
    ),
    "src/depositarai/operations/catalog_runtime_policy.py": (
        "src/depositarai/operations/catalog/policy.py"
    ),
    "src/depositarai/operations/metadata_source.py": (
        "src/depositarai/operations/metadata_sync/source.py"
    ),
    "src/depositarai/operations/catalog_sync.py": (
        "src/depositarai/operations/metadata_sync/sync.py"
    ),
    "src/depositarai/operations/private_io.py": (
        "src/depositarai/operations/shared/private_io.py"
    ),
    "src/depositarai/operations/source_identity.py": (
        "src/depositarai/operations/shared/source_identity.py"
    ),
    "src/depositarai/operations/runtime_probe.py": (
        "src/depositarai/operations/shared/runtime_probe.py"
    ),
    "src/depositarai/api/conversation_app.py": (
        "src/depositarai/api/conversation/app.py"
    ),
    "src/depositarai/api/conversation_engine.py": (
        "src/depositarai/api/conversation/engine.py"
    ),
    "src/depositarai/api/conversation_worker.py": (
        "src/depositarai/api/conversation/worker.py"
    ),
    "src/depositarai/api/conversation_contract.py": (
        "src/depositarai/api/conversation/turn_replies.py"
    ),
    "src/depositarai/api/conversation_time.py": (
        "src/depositarai/api/conversation/time.py"
    ),
    "src/depositarai/api/conversation_calendar.py": (
        "src/depositarai/api/conversation/calendar.py"
    ),
    "src/depositarai/api/planned_engine.py": (
        "src/depositarai/api/retrieval/engine.py"
    ),
    "src/depositarai/api/planned_schemas.py": (
        "src/depositarai/api/retrieval/schemas.py"
    ),
    "src/depositarai/api/planned_worker.py": (
        "src/depositarai/api/retrieval/worker.py"
    ),
    "src/depositarai/api/config.py": "src/depositarai/api/shared/config.py",
    "src/depositarai/api/middleware.py": (
        "src/depositarai/api/shared/middleware.py"
    ),
    "src/depositarai/api/backend.py": "src/depositarai/api/shared/backend.py",
}

RETIRED_PATHS = (
    "src/depositarai/operations/deployment/gateway_probe.py",
    "src/depositarai/customer_service_fess.py",
    "src/depositarai/api/retrieval/fess.py",
    "src/depositarai/api/conversation/contract.py",
    "src/depositarai/api/app.py",
    "src/depositarai/api/engine.py",
    "src/depositarai/api/schemas.py",
    "src/depositarai/api/selector.py",
    "src/depositarai/api/planned",
    "src/depositarai/api/planned_app.py",
    "src/depositarai/api/worker_io.py",
    "src/depositarai/api/shared/worker_io.py",
    "research/deployment",
)


class PythonPackageLayoutTests(unittest.TestCase):
    def test_regular_packages_have_regular_source_initializers(self) -> None:
        for relative in PACKAGE_PATHS:
            with self.subTest(package=relative):
                package = ROOT / relative
                initializer = package / "__init__.py"
                self.assertTrue(package.is_dir(), relative)
                self.assertFalse(package.is_symlink(), relative)
                self.assertTrue(initializer.is_file(), str(initializer))
                self.assertFalse(initializer.is_symlink(), str(initializer))

    def test_moved_modules_exist_without_flat_duplicate_implementations(
        self,
    ) -> None:
        for old, new in MODULE_MOVES.items():
            with self.subTest(old=old, new=new):
                source = ROOT / new
                self.assertTrue(source.is_file(), new)
                self.assertFalse(source.is_symlink(), new)
                old_source = ROOT / old
                self.assertFalse(
                    old_source.exists() or old_source.is_symlink(), old
                )

    def test_retired_entries_have_no_forwarding_files_or_packages(self):
        for relative in RETIRED_PATHS:
            with self.subTest(path=relative):
                path = ROOT / relative
                self.assertFalse(path.exists() or path.is_symlink(), relative)
        self.assertTrue(
            (ROOT / "src/depositarai/api/shared/schemas.py").is_file()
        )

    def test_public_entry_default_paths_still_reject_repository_source(self):
        from depositarai.operations.deployment.public_entry import profile

        for path in (ROOT, ROOT / "scripts", ROOT / "deploy"):
            with (
                self.subTest(path=str(path)),
                self.assertRaisesRegex(
                    profile.PublicEntryError, "public_entry_path_in_repository"
                ),
            ):
                profile._path(str(path), profile.ROOT)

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
