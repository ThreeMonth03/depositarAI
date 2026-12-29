"""Build snapshots and profile sets for offline enrichment tests."""

import gzip
import hashlib
import json
import os
import tempfile
import unittest
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import patch

from depositarai import private_io
from depositarai.catalog import policy as catalog_policy
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.layout import RESOURCE_CONTEXT_NAME
from depositarai.operations.documents import enrichment, sets
from depositarai.operations.metadata_sync import sync as metadata_sync
from depositarai.operations.metadata_sync.options import SyncPolicy
from depositarai.operations.metadata_sync.profiles import ProfileSelection
from tests.metadata_sync.fixtures import keyset_page
from tests.support.ckan import dataset as ckan_dataset
from tests.support.document_storage import external_storage
from tests.support.extraction import csv_result

DATASET = "00000000-0000-4000-8000-000000000001"
RESOURCE = "11111111-1111-4111-8111-111111111111"


def another_recipe():
    """Let the next build give its catalog another identity."""
    return patch.object(
        catalog_policy, "recipe_source_identity", return_value="c" * 64
    )


class ProfileImportFixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(external_storage(self.root))
        self.cache = self.root / "cache"
        self.cache.mkdir(mode=0o700)
        self.profiles = self.root / "profiles"
        self.profiles.mkdir(mode=0o700)
        self.rows = [
            ckan_dataset(
                id=DATASET,
                name="water",
                title="Water observations",
                resources=[
                    {
                        "id": RESOURCE,
                        "name": "Water samples",
                        "format": "CSV",
                        "url": "https://data.depositar.io/water.csv",
                        "size": 26,
                        "last_modified": "2026-01-01T00:00:00",
                    }
                ],
            )
        ]
        self.fetches = 0
        self.base = self.sync()
        self.profile = self.make_profile()

    def fetch(self, after_id: str | None, size: int, _deadline: float):
        self.fetches += 1
        return keyset_page(self.rows, after_id, size)

    def sync(self, **options: Any):
        return metadata_sync.sync(self.cache, fetch=self.fetch, **options)

    def import_set(self, selected: Path):
        """Fetch the catalog and take over the profiles of this set."""
        return self.sync(selection=ProfileSelection(profile_set=selected))

    def import_warm_set(self, selected: Path):
        """Take over the profiles while the fetched catalog is still fresh."""
        return self.sync(
            settings=SyncPolicy(ttl_seconds=3600),
            selection=ProfileSelection(profile_set=selected),
        )

    def import_captured_set(self, selected: Path, baseline: Path):
        """Like `import_warm_set`, for the bundle that the set was made for."""
        return self.sync(
            settings=SyncPolicy(ttl_seconds=3600),
            selection=ProfileSelection(
                profile_set=selected, profile_baseline_bundle=baseline
            ),
        )

    def import_memory_profile(self):
        """Take over a profile without the reader of files.

        That reader refuses a folder inside the working tree.
        """
        path = self.publish()
        selected = self.single_set(path)
        record = json.loads(selected.read_bytes())
        with (
            patch.object(sets, "read", return_value=(record, "a" * 64)),
            patch.object(
                enrichment,
                "_read_profile",
                return_value=(path.stem, self.profile),
            ),
        ):
            return self.import_set(selected)

    def make_profile(self, row: dict[str, Any] | None = None):
        row = self.rows[0] if row is None else row
        resource = row["resources"][0]
        content = hashlib.sha256(b"uniqueColumn42\nsecretValue\n").hexdigest()
        return {
            "schema_version": 1,
            "source": {
                "catalog_manifest_sha256": self.base["manifest_sha256"],
                "dataset_id": row["id"],
                "resource_id": resource["id"],
                "url_sha256": hashlib.sha256(
                    resource["url"].encode()
                ).hexdigest(),
                "content_sha256": content,
                "bytes": 26,
                "acquired_at": 100,
                "complete": True,
            },
            "extractor": {
                "image_id": "sha256:" + "a" * 64,
                "source_sha256": "b" * 64,
            },
            "policy": {"encoding": "utf-8", "header_policy": "first_record"},
            "result": csv_result(
                input_sha256=content,
                columns=["uniqueColumn42"],
                text="uniqueColumn42\nsecretValue",
            ),
        }

    def publish(self, profile: Mapping[str, Any] | None = None):
        raw = private_io.canonical(profile or self.profile)
        path = self.profiles / (hashlib.sha256(raw).hexdigest() + ".json")
        path.write_bytes(raw)
        path.chmod(0o600)
        return path

    def single_set(self, path: Path):
        return self.publish_set(
            [
                {
                    "dataset_id": DATASET,
                    "resource_id": RESOURCE,
                    "profile_sha256": path.stem,
                }
            ]
        )

    @contextmanager
    def reads_and_checks(self) -> Generator[list[str]]:
        """List each read of a profile and each check of its result."""
        events = []
        original_read = enrichment._read_profile
        original_validate = enrichment.extractor.validate_report

        def read(profile_path: str | Path):
            events.append("read")
            return original_read(profile_path)

        def consume(*args: Any, **kwargs: Any):
            events.append("consume")
            return original_validate(*args, **kwargs)

        with (
            patch.object(enrichment, "_read_profile", side_effect=read),
            patch.object(
                enrichment.extractor, "validate_report", side_effect=consume
            ),
        ):
            yield events

    def carry(self, baseline: Mapping[str, Any]):
        return self.sync(
            baseline=(baseline["bundle_path"], baseline["manifest_sha256"]),
            selection=ProfileSelection(carry_profiles=True),
        )

    def sealed_profile(self, report: Mapping[str, Any]):
        path = Path(report["bundle_path"])
        bundle = CatalogBundle.load(
            path, expected_manifest_sha256=report["manifest_sha256"]
        )
        with gzip.open(path / RESOURCE_CONTEXT_NAME, "rt") as artifact:
            entry = json.loads(artifact.readline())["resources"][0]
        return bundle.documents[0], entry

    def many_profiles(self, count: int, *, dataset_groups: int | None = None):
        template = deepcopy(self.rows[0])
        groups = {}
        for index in range(count):
            group = index if dataset_groups is None else index % dataset_groups
            dataset_id = "00000000-0000-4000-8000-%012x" % group
            if dataset_id not in groups:
                groups[dataset_id] = {
                    **deepcopy(template),
                    "id": dataset_id,
                    "name": "water-%d" % group,
                    "resources": [],
                }
            groups[dataset_id]["resources"].append(
                {
                    "id": "10000000-0000-4000-8000-%012x" % index,
                    "name": "Resource %d" % index,
                    "format": "CSV",
                    "url": "https://data.depositar.io/resource-%d.csv" % index,
                }
            )
        self.rows = list(groups.values())
        self.base = self.sync(settings=SyncPolicy(force=True))
        references = []
        for dataset in self.rows:
            for resource in dataset["resources"]:
                profile = self.make_profile()
                profile["source"].update(
                    dataset_id=dataset["id"],
                    resource_id=resource["id"],
                    url_sha256=hashlib.sha256(
                        resource["url"].encode()
                    ).hexdigest(),
                )
                path = self.publish(profile)
                references.append(
                    {
                        "dataset_id": dataset["id"],
                        "resource_id": resource["id"],
                        "profile_sha256": path.stem,
                    }
                )
        return sorted(
            references, key=lambda row: (row["dataset_id"], row["resource_id"])
        )

    def publish_set(
        self,
        references: Sequence[Mapping[str, Any]],
        failures: Sequence[Mapping[str, Any]] = (),
        *,
        source_sha256: str | None = None,
    ):
        manifest = json.loads(
            (
                Path(self.base["bundle_path"]) / "bundle-manifest.json"
            ).read_bytes()
        )
        descriptor = private_io.open_directory(self.root)
        try:
            result = sets.publish(
                descriptor,
                self.base["manifest_sha256"],
                source_sha256
                or manifest["artifacts"]["source.jsonl.gz"]["sha256"],
                references,
                list(failures),
            )
        finally:
            os.close(descriptor)
        return self.root / result["profile_set_file"]

    def load_set(self, path: Path, **kwargs: Any):
        return enrichment.load_profiles(
            self.base["bundle_path"],
            self.base["manifest_sha256"],
            self.base["snapshot_path"],
            profile_set=path,
            **kwargs,
        )
