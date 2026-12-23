"""Keep candidate orchestration and its shared execution layer acyclic."""

from __future__ import annotations

import ast
import unittest
from importlib.util import resolve_name
from pathlib import Path
from unittest.mock import patch

ROOT = next(
    path
    for path in Path(__file__).resolve().parents
    if (path / "src/depositarai").is_dir() and (path / "deploy").is_dir()
)
OPERATIONS = ROOT / "src/depositarai/operations/catalog"
PACKAGE = "depositarai.operations.catalog"


def source_tree(name):
    return ast.parse((OPERATIONS / (name + ".py")).read_text(encoding="utf-8"))


def imported_module(node):
    module = node.module or ""
    return (
        resolve_name("." * node.level + module, PACKAGE)
        if node.level
        else module
    )


def dependencies(name):
    """Include deferred imports."""
    found = set()
    for node in ast.walk(source_tree(name)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = imported_module(node)
            found.add(module)
            found.update(module + "." + alias.name for alias in node.names)
    return found


def imports_namespace(found, namespace):
    return any(
        name == namespace or name.startswith(namespace + ".") for name in found
    )


class CatalogModuleBoundaryTests(unittest.TestCase):
    def test_vector_cache_helpers_remain_below_the_vector_facade(self):
        for consumer in ("chunks", "connection", "reuse"):
            found = dependencies(consumer)
            for namespace in (
                PACKAGE + ".vectors",
                "depositarai.operations.lifecycle",
                "depositarai.operations.deployment",
                "depositarai.api",
                "torch",
                "transformers",
            ):
                with self.subTest(consumer=consumer, forbidden=namespace):
                    self.assertFalse(imports_namespace(found, namespace))

    def test_import_parser_keeps_absolute_relative_and_aliased_boundaries(
        self,
    ):
        for source, expected in (
            ("from . import runtime", PACKAGE + ".runtime"),
            ("from .runtime import start", PACKAGE + ".runtime"),
            ("from .. import lifecycle", "depositarai.operations.lifecycle"),
            (
                "import depositarai.operations.catalog.runtime as entry",
                PACKAGE + ".runtime",
            ),
        ):
            with (
                self.subTest(source=source),
                patch(
                    __name__ + ".source_tree", return_value=ast.parse(source)
                ),
            ):
                self.assertTrue(
                    imports_namespace(dependencies("ignored"), expected)
                )

    def test_namespace_matching_does_not_confuse_similarly_named_modules(self):
        self.assertFalse(
            imports_namespace(
                {PACKAGE + ".runtime_utils"}, PACKAGE + ".runtime"
            )
        )
        self.assertTrue(
            imports_namespace(
                {PACKAGE + ".runtime.nested"}, PACKAGE + ".runtime"
            )
        )

    def test_policy_and_execution_do_not_import_orchestration(self):
        for name, forbidden in (
            ("execution", "depositarai.operations.lifecycle"),
            ("policy", "depositarai.operations.lifecycle"),
            ("policy", PACKAGE + ".execution"),
            ("policy", "subprocess"),
        ):
            with self.subTest(module=name, forbidden=forbidden):
                self.assertFalse(
                    imports_namespace(dependencies(name), forbidden)
                )

    def test_catalog_storage_does_not_load_metadata_sync_orchestration(self):
        for name in ("backend", "execution"):
            with self.subTest(module=name):
                found = dependencies(name)
                self.assertFalse(
                    imports_namespace(
                        found, "depositarai.operations.metadata_sync.sync"
                    )
                )
                self.assertIn(
                    "depositarai.operations.metadata_sync.storage", found
                )


if __name__ == "__main__":
    unittest.main()
