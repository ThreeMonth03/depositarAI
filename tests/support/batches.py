"""Prepare a frozen batch with simulated acquisition and extraction."""

import hashlib
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from depositarai.catalog.build.builder import build_bundle
from depositarai.operations.documents import (
    batches,
    extractor,
    source,
)
from tests.support.ckan import dataset
from tests.support.document_storage import external_storage
from tests.support.extraction import csv_result

IMAGE = {
    "image_id": "sha256:" + "a" * 64,
    "source_sha256": "b" * 64,
    "base_image": extractor.BASE_IMAGE,
}


class BatchFixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(external_storage(self.root))
        self.state = self.root / "state"
        self.material = self.root / "input.csv"
        self.raw = b"pH\n7.2\n"
        self.material.write_bytes(self.raw)
        self.material.chmod(0o600)
        self.sha = hashlib.sha256(self.raw).hexdigest()
        self.result = csv_result(
            input_sha256=self.sha,
            columns=["pH"],
            text="pH: 7.2",
        )
        self.bundle, self.manifest, self.ids = self.build(2)
        self.selection = self.root / "selection.json"
        self.selection.write_text(json.dumps(self.ids))
        self.selection.chmod(0o600)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(
            patch.object(
                extractor,
                "source_identity",
                return_value=IMAGE["source_sha256"],
            )
        )
        self.image = self.stack.enter_context(
            patch.object(extractor, "build_image", return_value=IMAGE)
        )
        self.fetch = self.stack.enter_context(
            patch.object(source, "acquire", side_effect=self.acquired)
        )
        self.parse = self.stack.enter_context(
            patch.object(
                extractor,
                "extract",
                side_effect=lambda *a, **kw: dict(self.result),
            )
        )

    def build(self, count, *, same_dataset=False, title="Water"):
        rows = []
        identifiers = [
            f"{index + 1:08x}-1111-4111-8111-111111111111"
            for index in range(count)
        ]
        for index, identifier in enumerate(identifiers):
            if not rows or not same_dataset and index % 3 == 0:
                rows.append(
                    dataset(
                        id=f"{len(rows) + 1:08x}-0000-4000-8000-000000000000",
                        name="water-" + str(len(rows)),
                        title=title,
                        notes="Water",
                    )
                )
            rows[-1]["resources"].append(
                {
                    "id": identifier,
                    "format": "CSV",
                    "name": "Water",
                    "url": "https://data.depositar.io/" + identifier + ".csv",
                }
            )
        snapshot = self.root / "snapshot.jsonl"
        snapshot.write_bytes(
            b"".join(json.dumps(row).encode() + b"\n" for row in rows)
        )
        snapshot.chmod(0o600)
        output = self.root / "bundles"
        output.mkdir(mode=0o700, exist_ok=True)
        result = build_bundle(snapshot, output)
        return (
            Path(result["bundle_path"]),
            result["manifest_sha256"],
            identifiers,
        )

    def acquired(self, _root, resource):
        return {
            "local_path": self.material,
            "sha256": self.sha,
            "bytes": len(self.raw),
            "acquired_at": 100,
            "cache_hit": True,
            "source_url_sha256": hashlib.sha256(
                resource["url"].encode()
            ).hexdigest(),
        }

    def prepare(self):
        result = batches.prepare(
            self.bundle, self.manifest, self.state, self.selection
        )
        self.plan_sha = result["plan_sha256"]
        return result

    def outcome_path(self, index: int):
        return self.state / "outcomes" / (self.ids[index] + ".json")

    def outcome(self, index: int):
        return json.loads(self.outcome_path(index).read_bytes())

    def status(self):
        return batches.status(self.state, self.plan_sha)

    def assert_run_refused(self, reason: str, **options):
        with self.assertRaisesRegex(batches.BatchError, reason):
            self.run_batch(**options)

    def run_batch(self, **options):
        return batches.run(self.bundle, self.state, self.plan_sha, **options)
