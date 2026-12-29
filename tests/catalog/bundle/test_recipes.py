"""Check which descriptions survive each served catalog recipe."""

import base64
import hashlib
import json
from pathlib import Path

from depositarai.api.conversation.overview.evidence import dataset_input
from depositarai.catalog import layout
from depositarai.catalog.build import (
    builder,
)
from depositarai.catalog.bundle import CatalogBundle
from tests.support.catalog_bundle import (
    UUID_1,
    UUID_2,
    BundleFixture,
    _dataset,
)


class CatalogBundleTests(BundleFixture):
    def test_served_recipes(self):
        # Unmodified builder output from 11085166, f1f81570 and 2380ecd0.
        for version in (2, 4, 5):
            with self.subTest(version=version):
                fixture = (
                    Path(__file__).parents[1]
                    / "fixtures"
                    / f"recipe-{version}.json"
                )
                files = json.loads(fixture.read_bytes())
                manifest = base64.b64decode(files[layout.MANIFEST_NAME])
                folder = self.output / (
                    "sha256-" + json.loads(manifest)["bundle_id"]
                )
                folder.mkdir(mode=0o700)
                for name, data in files.items():
                    path = folder / name
                    path.write_bytes(base64.b64decode(data))
                    path.chmod(0o400)
                folder.chmod(0o500)
                bundle = CatalogBundle.load(
                    folder,
                    expected_manifest_sha256=hashlib.sha256(
                        manifest
                    ).hexdigest(),
                )
                self.assertEqual(bundle.recipe_version, version)
                for document in bundle.documents:
                    self.assertNotIn("resource_descriptions", document)
                facts = bundle.condition_metadata[UUID_1]
                self.assertEqual(
                    facts["resource_descriptions"],
                    (
                        (
                            "resource-1",
                            "measurements.csv",
                            "Hourly measurements",
                        ),
                    ),
                )
                record = dataset_input(1, bundle.by_id[UUID_1], facts)
                self.assertEqual(
                    record["resources"][0]["description"],
                    "Hourly measurements",
                )
                self.assertEqual(
                    set(bundle.condition_metadata), {UUID_1, UUID_2}
                )

    def test_bounded_file_descriptions_survive_a_catalog_round_trip(self):
        package = _dataset()
        package["notes"] = ""
        rows = [
            ("blank", ""),
            ("repeat", "REPEAT"),
            ("title", "Dataset One."),
            ("first", "<b>試測</b> " + "lab" + "@example.test lab" + "@local"),
            ("copy", "試測。"),
            ("second", "水" * 500),
            ("third" * 40, "Only photographs"),
            ("fourth", "Outside the limit"),
        ]
        package["resources"] = [
            {"id": str(i), "name": name, "description": description}
            for i, (name, description) in enumerate(rows)
        ]
        built = builder.build_bundle(self.write_jsonl([package]), self.output)
        bundle = CatalogBundle.load(
            built["bundle_path"],
            expected_manifest_sha256=built["manifest_sha256"],
        )
        doc = bundle.by_id[UUID_1]
        self.assertNotIn("resource_descriptions", doc)
        facts = bundle.condition_metadata[UUID_1]
        raw = facts["resource_descriptions"]
        self.assertEqual(raw[2][0:2], ("3", "first"))
        self.assertTrue(raw[2][2].startswith("試測 "))
        with self.assertRaises(TypeError):
            raw[0][1] = "other"
        files = dataset_input(1, doc, facts)["resources"]
        self.assertEqual(
            [f["description"] for f in files],
            ["試測", "水" * 128, "Only photographs"],
        )
        self.assertEqual(len(files[2]["name"]), 120)
        self.assertNotIn("@", str(files))
