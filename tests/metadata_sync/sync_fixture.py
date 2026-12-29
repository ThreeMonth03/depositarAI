"""A local cache with real bundles and a synthetic CKAN source."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from depositarai.operations.metadata_sync import sync as syncer
from tests.support.ckan import keyset_page
from tests.support.ckan import sync_dataset as dataset


class SyncFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(
            prefix="depositar-sync-test-"
        )
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cache = self.root / "cache"
        self.cache.mkdir(mode=0o700)
        self.calls = []
        self.rows = [dataset(), dataset(2)]

    def fetch(self, after_id, rows, deadline):
        self.calls.append((after_id, rows, deadline))
        return keyset_page(self.rows, after_id, rows)

    def sync(self, **options):
        return syncer.sync(self.cache, fetch=self.fetch, **options)

    def pointer(self):
        return self.cache / "latest.json"

    def baseline(self, report):
        return Path(report["bundle_path"]), report["manifest_sha256"]
