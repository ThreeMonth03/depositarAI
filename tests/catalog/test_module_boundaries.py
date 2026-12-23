"""Keep candidate orchestration and its shared execution layer acyclic."""

from __future__ import annotations

import ast
import unittest

from scripts.ci.images.source_imports import (
    ROOT,
    dependencies,
    source_dependencies,
)

OPERATIONS = ROOT / "src/depositarai/operations/catalog"
PACKAGE = "depositarai.operations.catalog"


def module_dependencies(name):
    return source_dependencies(OPERATIONS / f"{name}.py")


def imports_namespace(found, namespace):
    return any(
        name == namespace or name.startswith(namespace + ".") for name in found
    )


class CatalogModuleBoundaryTests(unittest.TestCase):
    def test_vector_cache_helpers_remain_below_the_vector_facade(self):
        for consumer in ("chunks", "connection", "reuse"):
            found = module_dependencies(consumer)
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
            with self.subTest(source=source):
                found = dependencies(ast.parse(source), PACKAGE)
                self.assertTrue(imports_namespace(found, expected))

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
                    imports_namespace(module_dependencies(name), forbidden)
                )

    def test_catalog_storage_does_not_load_metadata_sync_orchestration(self):
        for name in ("backend", "execution"):
            with self.subTest(module=name):
                found = module_dependencies(name)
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
