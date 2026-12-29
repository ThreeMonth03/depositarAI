"""Check public identifiers, facets and format evidence in a bundle."""

import hashlib
from collections.abc import (
    MutableMapping,
)
from pathlib import Path
from typing import Any
from unittest import mock

from depositarai.api.shared.catalog import clear, public_keys
from depositarai.api.shared.config import Settings
from depositarai.api.shared.identifiers import verified_public_keys
from depositarai.catalog.build import (
    builder,
    normalize,
)
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import BundleError
from depositarai.conditions import index_fields
from depositarai.conditions.predicates import condition_fields
from depositarai.conditions.query import classify_parts, supplemental_formats
from tests.support.catalog_bundle import (
    UUID_1,
    UUID_2,
    BundleFixture,
    _dataset,
)
from tests.support.enrichment import RESOURCE_UUID, resource_enrichment


class CatalogBundleTests(BundleFixture):
    def test_condition_metadata_is_immutable_manifest_coverage(
        self,
    ):
        package = _dataset()
        source = self.write_jsonl([package])
        built = builder.build_bundle(source, self.output)
        path = Path(built["bundle_path"])
        digest = hashlib.sha256(
            (path / "bundle-manifest.json").read_bytes()
        ).hexdigest()
        bundle = CatalogBundle.load(path, expected_manifest_sha256=digest)
        metadata = bundle.condition_metadata[UUID_1]
        self.assertEqual(metadata["temporal"]["start"], "2020-01-01")
        self.assertNotIn("metadata_modified", metadata)
        self.assertNotIn("resources", metadata)
        self.assertIsInstance(metadata["resource_formats"], tuple)
        with self.assertRaises(TypeError):
            metadata["temporal"]["start"] = "2099"
        with self.assertRaises(TypeError):
            bundle.condition_metadata[UUID_1] = {}

    def test_public_keys_are_bounded_and_unique_across_the_verified_bundle(
        self,
    ):
        first = {
            **_dataset(UUID_1, "raingauge-east"),
            "url": "https://doi.org/10.5555/east-gauges",
            "ark": "ark:37281/shared",
        }
        second = {
            **_dataset(UUID_2, "2025"),
            "ark": "ark:37281/shared",
            "doi": "10.5555/another-gauge(2)",
        }
        source = self.write_jsonl([first, second])
        receipt = builder.build_bundle(source, self.output)
        path = Path(receipt["bundle_path"])
        digest = hashlib.sha256(
            (path / "bundle-manifest.json").read_bytes()
        ).hexdigest()
        self.addCleanup(clear)
        keys = public_keys(Settings("a" * 40, digest, path, path / "unused"))
        cases = (
            (f"請核對{UUID_1}的公開欄位", (), (UUID_1,)),
            ("Look up raingauge-east.", (), (UUID_1,)),
            ("目錄 slug＝raingauge-east。", (), (UUID_1,)),
            ("DOI 10.5555/east-gauges 的資料集是什麼？", (), (UUID_1,)),
            ("Find doi:10.5555/ANOTHER-gauge(2)", (), (UUID_2,)),
            ("Look up the catalog link /dataset/2025.", (), (UUID_2,)),
            (
                f"{UUID_1} {UUID_2} raingauge-east",
                (),
                (UUID_1, UUID_2, UUID_1),
            ),
            (f"{UUID_1} {UUID_2} raingauge-east /dataset/2025", (), ()),
            ("Find monitoring files from 2025.", (), ()),
            ("Find archive-raingauge-east.csv in the inventory.", (), ()),
            ("Find the code caféraingauge-east.", (), ()),
            ("Find the code raingauge-easté.", (), ()),
            ("查raingauge-eas這筆公開記錄", (), ()),
            (f"Find a record containing only {UUID_1[:-1]}", (), ()),
            ("Look up 10.5555/east-gauges-appendix.", (), ()),
            ("Look up 10.5555/east-gauges(2).", (), ()),
            ("Locate the record for ark:37281/shared", (), ()),
            ("Locate ark:37281/shared", (UUID_2,), ()),
            ("查raingauge-east的公開記錄", (UUID_1,), ()),
        )
        for query, withdrawn, expected in cases:
            with self.subTest(query=query):
                actual = verified_public_keys(keys, query, withdrawn)
                self.assertEqual(
                    tuple(key.dataset_id for key in actual), expected
                )

    def test_catalog_projection_uses_only_clean_facet_labels(self):
        hidden = "monitor@example.test"
        dirty = [
            hidden,
            "HTTPS://example.test/metadata",
            "www.example.test",
            "not\u200ba label",
            "line&#x09;break",
            "過" * 513,
        ]
        package = _dataset()
        package["organization"]["title"] = "Research Lab " + hidden
        package["language"] = [" ＥＮ ", *dirty]
        package["data_type"] = ["影像", *dirty]
        other = _dataset(UUID_2, "dataset-two")
        source = self.write_jsonl([package, other])
        built = builder.build_bundle(source, self.output)
        path = Path(built["bundle_path"])
        digest = hashlib.sha256(
            (path / "bundle-manifest.json").read_bytes()
        ).hexdigest()
        bundle = CatalogBundle.load(path, expected_manifest_sha256=digest)
        document = bundle.documents[0]
        self.assertIn("[email removed]", document["organization_title"])
        self.assertNotIn(hidden, document["content"])
        first = condition_fields(bundle.condition_metadata[UUID_1])
        self.assertEqual([], first["publisher"])
        self.assertEqual(["EN"], first["language"])
        self.assertEqual(["影像"], first["data_type"])
        for field in ("publisher", "language", "data_type"):
            second = condition_fields(bundle.condition_metadata[UUID_2])
            self.assertEqual(
                set(first[field]) | set(second[field]),
                bundle.condition_values[field],
            )

    def load_with_corpus(self, **fields: Any):
        """Load a sealed bundle whose corpus differs from its document."""
        original = normalize.fess_document

        def fess_document(
            corpus: dict[str, Any],
            counters: MutableMapping[str, Any],
            **options: Any,
        ):
            result = original(corpus, counters, **options)
            corpus.update(fields)
            return result

        source = self.write_jsonl([_dataset()])
        with mock.patch.object(normalize, "fess_document", fess_document):
            built = builder.build_bundle(source, self.output)
        return CatalogBundle.load(
            built["bundle_path"],
            expected_manifest_sha256=built["manifest_sha256"],
        )

    def test_catalog_labels_must_be_a_list_of_texts(self):
        for field, label in (("language", "eng"), ("data_type", "影像")):
            for value in (label, {}, None, [label, 5], [label, label], [""]):
                with (
                    self.subTest(field=field, value=value),
                    self.assertRaises(BundleError),
                ):
                    self.load_with_corpus(**{field: value})

    def test_the_publisher_is_the_checked_title_of_the_document(self):
        for organization in ({}, None, [], "Lab", {"title": 5}):
            with self.subTest(organization=organization):
                bundle = self.load_with_corpus(organization=organization)
                self.assertEqual(
                    ("Research Lab",),
                    bundle.condition_metadata[UUID_1]["publisher"],
                )

    def test_format_evidence_keeps_each_source_and_reaches_projection(self):
        package = _dataset()
        upload = (
            "https://data.depositar.io/dataset/dataset-one/resource/"
            + RESOURCE_UUID
            + "/download/"
        )
        package["resources"] = [
            {"id": RESOURCE_UUID, "format": "CSV", "url": upload + "a.csv"},
            {
                "id": "resource-b",
                "format": "",
                "url": upload + "monitoring.xabc123",
            },
            {
                "id": "resource-c",
                "format": "",
                "mimetype": "application/zip",
                "url": "https://example.test/download?filename=x.abc123",
            },
            {
                "id": "resource-d",
                "format": "",
                "url": "https://example.test/monitoring.CSV.GZ",
            },
            {
                "id": "resource-e",
                "format": "SHP",
                "url": "https://example.test/boundaries.zip",
            },
            {
                "id": "resource-f",
                "format": "",
                "url": "https://www.youtube.com/watch?v=fixture1",
            },
            {
                # A record number is not a file name.
                "id": "resource-g",
                "format": "",
                "url": "https://doi.org/10.5281/zenodo.1234567",
            },
        ]
        result = builder.build_bundle(
            self.write_jsonl([package]),
            self.output,
            resource_context={UUID_1: [resource_enrichment()]},
        )
        bundle = CatalogBundle.load(
            Path(result["bundle_path"]),
            expected_manifest_sha256=result["manifest_sha256"],
        )
        metadata = bundle.condition_metadata[UUID_1]
        self.assertNotIn("resource_declared_formats", metadata)
        evidence = {
            resource["id"]: dict(entry)
            for resource, entry in zip(
                self.read_jsonl(
                    Path(result["bundle_path"]) / "corpus.v2.jsonl.gz"
                )[0]["resources"],
                metadata["resource_evidence"],
            )
        }
        none = {"link": None, "content": None}
        self.assertEqual(
            evidence,
            {
                RESOURCE_UUID: {
                    "declared": "CSV",
                    "extensions": ("csv",),
                    "link": None,
                    "content": "CSV",
                },
                "resource-b": {
                    "declared": "",
                    "extensions": ("xabc123",),
                    **none,
                },
                "resource-c": {"declared": "", "extensions": None, **none},
                "resource-d": {
                    "declared": "",
                    "extensions": ("gz", "csv.gz"),
                    **none,
                },
                "resource-e": {
                    "declared": "SHP",
                    "extensions": ("zip",),
                    **none,
                },
                "resource-f": {
                    "declared": "",
                    "extensions": None,
                    "link": "video",
                    "content": None,
                },
                "resource-g": {"declared": "", "extensions": None, **none},
            },
        )
        with self.assertRaises(TypeError):
            metadata["resource_evidence"][0]["declared"] = "ZIP"
        projected = index_fields.metadata(metadata, bundle.bundle_id)
        self.assertEqual(
            projected["extensions"], ["csv", "csv.gz", "gz", "xabc123", "zip"]
        )
        self.assertFalse(projected["extensions_complete"])
        self.assertFalse(projected["formats_complete"])
        self.assertTrue(projected["format_ZIP"] and projected["format_SHP"])
        self.assertEqual(projected["schema"], index_fields.VERSION)

    def test_format_labels_and_conflicts_leave_embedding_text_as_declared(
        self,
    ):
        package = _dataset()
        package["resources"] = [
            {
                "id": "a",
                "format": "image/jpeg",
                "url": "https://example.test/image.jpg",
            },
            {
                "id": "b",
                "format": "TIFF",
                "mimetype": "application/pdf",
                "url": "https://example.test/paper.pdf",
            },
            {"id": "c", "url": "https://example.test/table.csv"},
            {
                "id": "d",
                "format": "SHP",
                "mimetype": "application/zip",
                "url": "https://example.test/shape.zip",
            },
            {
                "id": "e",
                "format": "GeoTIFF",
                "url": "https://example.test/uncorroborated.pdf",
            },
        ]
        source = self.write_jsonl([package])
        result = builder.build_bundle(source, self.output)
        bundle = CatalogBundle.load(
            Path(result["bundle_path"]),
            expected_manifest_sha256=result["manifest_sha256"],
        )
        doc = bundle.documents[0]
        self.assertEqual(
            ("CSV", "GEOTIFF", "JPEG", "PDF", "SHP"), doc["resource_formats"]
        )
        self.assertIn("image/jpeg", doc["content"])
        self.assertIn("GeoTIFF", doc["content"])
        metadata = bundle.condition_metadata[UUID_1]
        evidence = metadata["resource_evidence"]
        self.assertEqual("TIFF", evidence[1]["declared"])
        self.assertTrue(evidence[1]["conflict"])
        self.assertNotIn("conflict", evidence[3])
        self.assertNotIn("conflict", evidence[4])
        self.assertTrue(condition_fields(metadata)["format_TIFF"])
        projected = condition_fields(
            {**metadata, "resource_evidence": evidence[:4]}
        )
        self.assertTrue(projected["format_PDF"])
        self.assertFalse(projected["format_TIFF"])

    def test_declared_media_type_and_workbook_reach_the_format_filter(self):
        package = _dataset()
        package["resources"] = [
            {"format": "application/x-netcdf; version=4"},
            {"format": "Excel XLSX"},
        ]
        built = builder.build_bundle(self.write_jsonl([package]), self.output)
        bundle = CatalogBundle.load(
            built["bundle_path"],
            expected_manifest_sha256=built["manifest_sha256"],
        )
        self.assertEqual(
            ("NC", "XLSX"), bundle.documents[0]["resource_formats"]
        )
        metadata = bundle.condition_metadata[UUID_1]
        for fmt in ("NC", "XLSX"):
            group = {"mode": "any", "include": [fmt], "exclude": []}
            self.assertEqual(
                {"formats": "match"},
                classify_parts(
                    condition_fields(metadata),
                    {"formats": group},
                    declared=supplemental_formats(metadata),
                ),
            )
