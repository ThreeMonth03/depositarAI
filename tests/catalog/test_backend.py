"""Catalog recipe lists and dictionary checksums."""

from __future__ import annotations

import hashlib
import re
import subprocess
import sys
import unittest

import pytest

from search.operations.catalog import backend
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit

ROOT = repository_root()


def test_recipe_comparison_starts_in_isolated_python(tmp_path):
    script = ROOT / "tests/support/compare_catalog_recipe.py"
    result = subprocess.run(
        [sys.executable, "-I", "-S", str(script), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Compare catalog recipe and embedding input bytes" in result.stdout


def test_dictionary_files_match_their_recorded_checksums():
    dictionary = ROOT / "deploy/config/opensearch/dictionary"
    recorded = {}
    for line in (dictionary / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        recorded[name] = digest
    assert recorded == {
        path.relative_to(dictionary).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in dictionary.rglob("*.txt")
    }


class CatalogRecipeTests(unittest.TestCase):
    def test_compatibility_documentation_covers_every_recipe_input(self):
        guide = ROOT / "docs/development/PRODUCT_LIFECYCLE.md"
        _, section = guide.read_text(encoding="utf-8").split(
            "#### Catalog 配方輸入\n", 1
        )
        tables = re.findall(
            r"(?m)^##### `([A-Z_]+)`\n[^#]*?\n((?:^\|[^\n]+\n)+)",
            section,
        )
        names = ("STAGED_FILES", "BUILD_FILES", "DATA_FILES")
        self.assertCountEqual(names, [name for name, _ in tables])
        for name, table in tables:
            with self.subTest(group=name):
                inputs = []
                for row in table.splitlines()[2:]:
                    match = re.fullmatch(r"\| `([^`]+)` \| (\S[^|]*) \|", row)
                    self.assertIsNotNone(match, row)
                    inputs.append(match[1])
                self.assertCountEqual(getattr(backend, name), inputs)

    def test_bundle_builder_sources_are_compatibility_inputs(self):
        # A reused staged bundle is only valid while its builder is unchanged.
        from search.catalog.build import identity

        self.assertLessEqual(
            set(identity.SOURCE_FILES),
            {*backend.STAGED_FILES, *backend.BUILD_FILES, *backend.DATA_FILES},
        )


if __name__ == "__main__":
    unittest.main()
