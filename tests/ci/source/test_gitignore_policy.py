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
    def test_generated_private_search_paths_are_ignored(self):
        paths = (
            ".env.catalog",
            ".env.search-api",
            ".env.search-rerank",
            ".env.search-web",
            "deploy/env/.env.catalog",
            "deploy/env/.env.search-api",
            "deploy/env/.env.search-rerank",
            "search-api-runtime",
            "search-runtime",
            "catalog-data/opensearch/nodes/0",
            "catalog-secrets/opensearch-password",
            "catalog-models/blobs/model",
            "catalog-index/nodes/0",
            "catalog-corpus/depositar.jsonl.gz",
            "search/secrets/opensearch-password",
            "search/models/blobs/model",
            "search/index/nodes/0",
            "search/corpus/depositar.jsonl.gz",
        )
        for path in paths:
            with self.subTest(path=path):
                result = check_ignore(path)
                self.assertIn(result.returncode, (0, 1), result.stderr)
                self.assertEqual(
                    0, result.returncode, f"must be ignored: {path}"
                )

    def test_editable_install_leaves_a_clean_checkout(self):
        # Releases refuse a checkout with files that Git doesn't know.
        # An install from before the rename has its folder at the root.
        for folder in ("src/depositarai.egg-info", "depositarai.egg-info"):
            with self.subTest(folder=folder):
                result = check_ignore(f"{folder}/PKG-INFO")
                self.assertEqual(0, result.returncode, result.stderr)

    def test_reviewable_search_inputs_are_not_ignored(self):
        result = check_ignore("deploy/env/public-entry.example.json")
        self.assertEqual(1, result.returncode, result.stderr)


if __name__ == "__main__":
    unittest.main()
