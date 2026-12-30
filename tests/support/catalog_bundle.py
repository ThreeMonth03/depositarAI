"""Build public dataset records and temporary snapshots for bundle tests."""

import contextlib
import gzip
import json
import os
import tempfile
import unittest
from collections.abc import (
    Iterable,
    Mapping,
)
from pathlib import Path
from typing import Any

from depositarai.catalog.bundle import CatalogBundle

UUID_1 = "00000000-0000-4000-8000-000000000001"
UUID_2 = "00000000-0000-4000-8000-000000000002"


def _dataset(
    identifier: str = UUID_1, slug: str = "dataset-one"
) -> dict[str, Any]:
    return {
        "id": identifier,
        "name": slug,
        "title": "Dataset One",
        "notes": "A public dataset",
        "remarks": "Verified",
        "process_step": "Collected in the field",
        "private": False,
        "state": "active",
        "type": "dataset",
        "author": "Researcher",
        "maintainer": "Curator",
        "organization": {
            "id": "org-1",
            "name": "lab",
            "title": "Research Lab",
        },
        "tags": [{"name": "climate"}],
        "groups": [{"display_name": "Earth Science"}],
        "keywords": ["rainfall", "temperature"],
        "language": ["en", "zh_TW"],
        "data_type": ["CSV"],
        "license_id": "cc-by",
        "license_title": "Creative Commons Attribution",
        "start_time": "2020-01-01",
        "end_time": "2020-12-31",
        "created_time": "2021-01-02",
        "x_min": "120.0",
        "y_min": "21.0",
        "x_max": "122.0",
        "y_max": "25.0",
        "spatial": '{"type":"Polygon","coordinates":[]}',
        "metadata_created": "2021-01-02T00:00:00",
        "metadata_modified": "2022-01-02T00:00:00",
        "resources": [
            {
                "id": "resource-1",
                "name": "measurements.csv",
                "description": "Hourly measurements",
                "format": "CSV",
                "mimetype": "text/csv",
                "url": "https://files.example/private-path.csv?token=secret",
                "size": 1234,
                "created": "2021-01-02",
                "last_modified": "2022-01-02",
            }
        ],
    }


def _make_writable(path: str | Path):
    """Unlock a sealed folder for removal, without following any link."""
    root = Path(path)
    if root.is_symlink():
        return
    with contextlib.suppress(OSError):
        root.chmod(0o700)
    for folder, directories, files in root.walk():
        modes = dict.fromkeys(directories, 0o700)
        modes |= dict.fromkeys(files, 0o600)
        for name, mode in modes.items():
            with contextlib.suppress(OSError):
                if not (candidate := folder / name).is_symlink():
                    candidate.chmod(mode)


class BundleFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(_make_writable, self.temporary.name)
        self.base = Path(self.temporary.name)
        self.output = self.base / "bundles"
        self.output.mkdir(mode=0o700)

    def write_jsonl(
        self,
        records: Iterable[Mapping[str, Any]],
        name: str = "datasets.jsonl",
        compressed: bool = False,
    ):
        path = self.base / name
        opener = gzip.open if compressed else open
        with opener(path, "wb") as stream:
            for record in records:
                stream.write(
                    json.dumps(
                        record,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                )
                stream.write(b"\n")
        path.chmod(0o600)
        return path

    @staticmethod
    def load_built(report: Mapping[str, Any]):
        return CatalogBundle.load(
            report["bundle_path"],
            expected_manifest_sha256=report["manifest_sha256"],
        )

    @staticmethod
    def read_jsonl(path: str | Path):
        with gzip.open(
            path, "rt", encoding="utf-8", errors="strict"
        ) as stream:
            return [json.loads(line) for line in stream]

    def _rewrite(self, path):
        """Change one bit, and leave the size and the time as they were."""
        raw = bytearray(path.read_bytes())
        path.chmod(0o600)
        before = path.stat()
        raw[len(raw) // 2] ^= 1
        path.write_bytes(raw)
        path.chmod(0o400)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = path.stat()
        self.assertEqual(
            (before.st_ino, before.st_size, before.st_mtime_ns),
            (after.st_ino, after.st_size, after.st_mtime_ns),
        )
