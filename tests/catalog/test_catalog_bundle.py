import base64
import contextlib
import errno
import gzip
import hashlib
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from collections.abc import (
    Callable,
    Iterable,
    Mapping,
    MutableMapping,
    Sequence,
)
from datetime import date
from pathlib import Path
from typing import Any
from unittest import mock

from depositarai.api.conversation.overview.evidence import dataset_input
from depositarai.api.shared.catalog import clear, file_texts, public_keys
from depositarai.api.shared.config import Settings
from depositarai.api.shared.identifiers import verified_public_keys
from depositarai.catalog import geometry, layout, regions, sealed, spatial
from depositarai.catalog import metadata as catalog_metadata
from depositarai.catalog import policy as catalog_policy
from depositarai.catalog.build import (
    builder,
    cli,
    codec,
    identity,
    normalize,
    policy,
    snapshot,
    storage,
)
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.coverage import (
    file_years,
    filename_periods,
    title_coverage,
)
from depositarai.catalog.document import validate_document
from depositarai.catalog.errors import BundleError
from depositarai.catalog.layout import DOCUMENTS_NAME
from depositarai.catalog.policy import recipe_source_identity
from depositarai.conditions import index_fields
from depositarai.conditions.predicates import condition_fields
from depositarai.conditions.query import classify_parts, supplemental_formats

UUID_1 = "00000000-0000-4000-8000-000000000001"
UUID_2 = "00000000-0000-4000-8000-000000000002"
RESOURCE_UUID = "00000000-0000-4000-8000-000000000003"

EXPECTED_FESS_FIELDS = {
    "url",
    "title",
    "important_content",
    "content",
    "mimetype",
    "filetype",
    "label",
    "lang",
    "role",
    "boost",
    "virtual_host",
    "dataset_id",
    "name",
    "notes",
    "organization_id",
    "organization_name",
    "organization_title",
    "tags",
    "groups",
    "resource_formats",
    "license_id",
    "license_title",
    "metadata_created",
    "metadata_modified",
    "resource_count",
    "resource_context",
}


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


def _resource_enrichment(
    *,
    kind: str = "CSV",
    columns: list[str] | None = None,
    text: str = "",
    resource_id: str = RESOURCE_UUID,
) -> dict[str, Any]:
    columns = (
        ["observation_time", "rainfall_mm"] if columns is None else columns
    )
    index_text = " ".join(columns) if kind == "CSV" else text
    return {
        "context": {
            "resource_id": resource_id,
            "name": "measurements.%s" % kind.lower(),
            "format": kind,
            "url": "https://data.depositar.io/dataset/dataset-one/resource/"
            + resource_id,
            "columns": columns if kind == "CSV" else [],
            "excerpt": "" if kind == "CSV" else index_text[:320],
        },
        "index_text": index_text,
        "profile_sha256": "a" * 64,
        "source_manifest_sha256": "b" * 64,
        "content_sha256": "c" * 64,
        "extractor_image_id": "sha256:" + "d" * 64,
        "extractor_source_sha256": "e" * 64,
        "acquired_at": 1_800_000_000,
        "truncated": False,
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


class CatalogBundleTests(unittest.TestCase):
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
    def read_jsonl(path: str | Path):
        with gzip.open(
            path, "rt", encoding="utf-8", errors="strict"
        ) as stream:
            return [json.loads(line) for line in stream]

    def test_served_recipes(self):
        # Unmodified builder output from 11085166, f1f81570 and 2380ecd0.
        for version in (2, 4, 5):
            with self.subTest(version=version):
                fixture = (
                    Path(__file__).parent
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

    def test_extents_bind_global_geometry_with_known_provenance(self):
        first = _dataset(UUID_1, "one")
        first["title"] = "司馬庫斯氣候紀錄"
        first["spatial"] = json.dumps(
            {"type": "Point", "coordinates": [139.7, 35.6]}
        )
        second = _dataset(UUID_2, "two")
        second["title"] = first["title"]
        second.pop("spatial")
        second.pop("x_min")
        source = self.write_jsonl([first, second])
        info = builder.build_bundle(source, self.output)
        bundle = CatalogBundle.load(
            info["bundle_path"],
            expected_manifest_sha256=info["manifest_sha256"],
        )
        original = bundle.condition_metadata[UUID_1]["extent"]
        inferred = bundle.condition_metadata[UUID_2]["extent"]
        self.assertEqual(
            {
                "provenance": "geometry",
                "shape": {"type": "Point", "coordinates": (139.7, 35.6)},
                "codes": (),
            },
            original,
        )
        self.assertEqual(
            {"provenance": "inferred_region", "codes": ("10004120",)}, inferred
        )

    def test_an_invalid_publisher_box_clears_every_coordinate(self):
        for change in (
            {"x_min": "bad", "x_max": None},
            {"y_min": "nan"},
            {"x_min": 123},
            {"y_max": 20},
        ):
            with self.subTest(change=change):
                package = {**_dataset(), **change}
                _, _, clean = catalog_metadata.clean_package(package, {})
                self.assertEqual(
                    clean["bbox"],
                    {
                        "status": "invalid",
                        "x_min": None,
                        "y_min": None,
                        "x_max": None,
                        "y_max": None,
                    },
                )

    def test_publisher_box_fallback_and_spatial_quality_flags(self):
        package = _dataset()
        package.update(x_min=121.28, x_max=121.31, y_min=24.55, y_max=24.59)
        package["spatial"] = {"type": "Point", "coordinates": [999, 0]}
        info = builder.build_bundle(self.write_jsonl([package]), self.output)
        bundle = CatalogBundle.load(
            info["bundle_path"],
            expected_manifest_sha256=info["manifest_sha256"],
        )
        metadata = bundle.condition_metadata[UUID_1]
        self.assertEqual(("invalid_geometry",), metadata["spatial_issues"])
        extent = metadata["extent"]
        self.assertEqual("bbox_derived", extent["provenance"])
        self.assertEqual("Polygon", extent["shape"]["type"])
        self.assertIn("10004120", extent["codes"])

        package["spatial"] = {"type": "Point", "coordinates": [139, 35]}
        extent, issues = spatial.catalog_extent(package)
        self.assertEqual("geometry", extent["provenance"])
        self.assertEqual(["disjoint_bbox"], issues)

        package.pop("spatial")
        package.update(x_min=-180, x_max=180, y_min=-90, y_max=90)
        extent, issues = spatial.catalog_extent(package)
        self.assertEqual(spatial.UNKNOWN, extent)
        self.assertEqual(["invalid_bbox"], issues)

    def test_membership_work_limit_agrees_at_build_and_load(self):
        shape = {
            "type": "LineString",
            "coordinates": [[121.28, 24.55], [121.31, 24.59]],
        }
        boxed = dict(_dataset(), spatial=shape)
        unboxed = dict(
            _dataset(UUID_2, "unboxed"),
            title="雲林縣河川監測",
            tags=[{"name": "雲林縣"}],
            spatial=shape,
            x_min=None,
        )
        self.assertEqual(shape, geometry.publisher_shape(shape))
        budget = len(shape["coordinates"]) * geometry.VALIDITY_WORK_WEIGHT
        with mock.patch.object(geometry, "GEOMETRY_WORK_BUDGET", budget):
            self.assertEqual(shape, geometry.publisher_shape(shape))
            info = builder.build_bundle(
                self.write_jsonl([boxed, unboxed]), self.output
            )
            self.assertEqual(
                {"fallbacks": 2, "fallback_dataset_ids": [UUID_1, UUID_2]},
                info["geometry_budget"],
            )
            for verified in (True, False):
                with self.subTest(verify_membership=verified):
                    bundle = CatalogBundle.load(
                        info["bundle_path"],
                        expected_manifest_sha256=info["manifest_sha256"],
                        verify_membership=verified,
                    )
                    first = bundle.condition_metadata[UUID_1]
                    second = bundle.condition_metadata[UUID_2]
                    self.assertEqual(
                        ("invalid_geometry",), first["spatial_issues"]
                    )
                    self.assertEqual(
                        "bbox_derived", first["extent"]["provenance"]
                    )
                    self.assertEqual(
                        ("invalid_geometry",), second["spatial_issues"]
                    )
                    self.assertEqual(spatial.UNKNOWN, second["extent"])
                    self.assertEqual("10009", second["inferred_county"])

    def test_county_evidence_is_sealed_separately_from_geometry(self):
        package = dict(
            _dataset(),
            title="雲林縣河川監測",
            tags=[{"name": "雲林縣"}],
            x_min=None,
            x_max=None,
            y_min=None,
            y_max=None,
            spatial=None,
        )
        source = self.write_jsonl([package])
        result = builder.build_bundle(source, self.output)
        bundle = CatalogBundle.load(
            result["bundle_path"],
            expected_manifest_sha256=result["manifest_sha256"],
        )
        condition = bundle.condition_metadata[UUID_1]
        self.assertEqual("10009", condition["inferred_county"])
        self.assertEqual(spatial.UNKNOWN, condition["extent"])
        self.assertEqual("absent", condition["bbox"]["status"])
        self.assertNotIn("推定地區", bundle.documents[0]["content"])
        package.update(tags=[], keywords=["雲林縣"])
        corpus = catalog_metadata.normalize_package(package, {})[2]
        self.assertEqual("10009", corpus["inferred_county"])
        package["spatial"] = {"type": "Point", "coordinates": [139, 35]}
        corpus = catalog_metadata.normalize_package(package, {})[2]
        self.assertNotIn("inferred_county", corpus)
        self.assertEqual("geometry", corpus["extent"]["provenance"])

    def assert_bundle_rejects_condition_change(
        self,
        package: Mapping[str, Any],
        change: Callable[[dict[str, Any], MutableMapping[str, Any]], None],
        error: str,
    ):
        fill_gaps = catalog_metadata.fill_gaps

        def fill(
            record: Mapping[str, Any],
            corpus: dict[str, Any],
            counters: MutableMapping[str, Any],
            **options: Any,
        ):
            fill_gaps(record, corpus, counters, **options)
            change(corpus, counters)

        with mock.patch.object(
            catalog_metadata, "fill_gaps", side_effect=fill
        ):
            result = builder.build_bundle(
                self.write_jsonl([package]), self.output
            )
        with self.assertRaisesRegex(BundleError, error):
            CatalogBundle.load(
                result["bundle_path"],
                expected_manifest_sha256=result["manifest_sha256"],
                verify_membership=False,
            )

    def test_inferred_county_requires_evidence_in_the_sealed_source(self):
        package = dict(
            _dataset(),
            title="彰化縣河道調查",
            spatial=None,
            x_min=None,
            x_max=None,
            y_min=None,
            y_max=None,
        )

        def change(
            corpus: dict[str, Any], _counters: MutableMapping[str, Any]
        ):
            corpus.update(keywords=["彰化縣"], inferred_county="10007")

        self.assert_bundle_rejects_condition_change(
            package, change, "inferred county disagrees"
        )

    def test_inferred_language_requires_evidence_in_the_sealed_source(self):
        package = dict(
            _dataset(),
            title="環境調査",
            notes="",
            remarks="",
            language=[],
            resources=[{"name": "調査票"}],
        )

        def change(
            corpus: dict[str, Any], _counters: MutableMapping[str, Any]
        ):
            corpus["resources"][0]["description"] = (
                "These are the readings from each station in the survey."
            )
            corpus["inferred_language"] = "eng"

        self.assert_bundle_rejects_condition_change(
            package, change, "inferred language disagrees"
        )

    def test_new_bundle_requires_the_inferred_labels_from_source(self):
        package = dict(
            _dataset(),
            title="彰化縣逐月河川流量監測資料",
            notes="",
            tags=[{"name": "彰化縣"}],
            language=[],
            spatial=None,
            x_min=None,
            x_max=None,
            y_min=None,
            y_max=None,
        )
        for field in ("inferred_county", "inferred_language"):
            with self.subTest(field=field):

                def change(
                    corpus: dict[str, Any], _counters: MutableMapping[str, Any]
                ):
                    del corpus[field]

                self.assert_bundle_rejects_condition_change(
                    package, change, field.replace("_", " ") + " disagrees"
                )

    def test_an_oversized_list_is_refused_before_its_items_are_read(self):
        limit = catalog_metadata.ARRAY_LIMITS["tags"]
        for count, message in (
            (limit, "must be strings or objects"),
            (limit + 1, "exceeds its item limit"),
        ):
            with (
                self.subTest(count=count),
                self.assertRaisesRegex(
                    catalog_metadata.MetadataError, message
                ),
            ):
                catalog_metadata.normalize_package(
                    dict(_dataset(), tags=[5] * count), {}
                )

    def test_county_only_cannot_bypass_a_sealed_publisher_bbox(self):
        package = dict(
            _dataset(),
            title="涵蓋地區：嘉義縣",
            spatial=None,
            x_min=121.45,
            x_max=121.6,
            y_min=25.02,
            y_max=25.12,
        )

        def change(corpus: dict[str, Any], counters: MutableMapping[str, Any]):
            del corpus["spatial_issues"]
            corpus.update(extent=spatial.UNKNOWN, inferred_county="10010")
            counters["extent_bbox_derived"] -= 1
            counters["extent_unknown"] = 1

        self.assert_bundle_rejects_condition_change(
            package, change, "inferred county disagrees"
        )

    def test_first_english_spelling_wins_for_matsu(self):
        self.assertEqual(("09007",), regions.ENGLISH_COUNTIES["Lienchiang"])
        self.assertEqual("Matsu", regions.ENGLISH_COUNTY_NAMES["09007"])

    def test_county_rule_requires_a_location_cue_or_exact_corroboration(self):
        self.assertEqual(
            "63000", regions.infer_county("台北市觀測", "", ["臺北市"])
        )
        self.assertEqual(
            "10009", regions.infer_county("流量監測", "地點: 雲林縣。", [])
        )
        cases = (
            ("臺北市政府工務局年報", "", ["臺北市"]),
            ("全國河川調查", "資料來源: 臺北市。", ["臺北市"]),
            ("流量監測", "地址: 臺北市。", ["臺北市"]),
            ("流量監測", "", ["臺北市"]),
            ("臺北市觀測", "", ["臺北"]),
            ("臺北市與新北市觀測", "", ["臺北市"]),
        )
        for title, notes, labels in cases:
            with self.subTest(title=title, notes=notes, labels=labels):
                self.assertIsNone(regions.infer_county(title, notes, labels))

    def test_county_tags_cannot_corroborate_agencies_or_contact_fields(self):
        cases = (
            ("宜蘭縣漁會彙整全國漁獲統計", "", "宜蘭縣"),
            ("彰化縣農會統計年報", "", "彰化縣"),
            ("河川監測", "通訊地址：臺灣，雲林縣。", "雲林縣"),
            ("河川監測", "聯絡資訊：承辦員，屏東縣，請來電。", "屏東縣"),
            ("流量資料", "資料來源：公所，嘉義縣。", "嘉義縣"),
            ("新竹市專案年報", "由新竹市政府委託製作。", "新竹市"),
        )
        for title, notes, county in cases:
            with self.subTest(title=title, notes=notes):
                self.assertIsNone(regions.infer_county(title, notes, [county]))
        self.assertIsNone(
            regions.infer_county(
                "全國流量監測", "資料提供單位設有區域據點，位於花蓮縣。", []
            )
        )

    def test_contact_labels_and_agency_names_are_not_county_coverage(self):
        cases = (
            ("花蓮縣地方稅務局彙整全國資料", "", "花蓮縣"),
            ("全國河川資料", "聯絡窗口：臺灣，臺東縣。", "臺東縣"),
            ("全國水質資料", "通訊處：臺灣，屏東縣民族路。", "屏東縣"),
            ("全國水質資料", "聯絡：臺灣，苗栗縣。", "苗栗縣"),
        )
        for title, notes, county in cases:
            with self.subTest(title=title, notes=notes):
                self.assertIsNone(regions.infer_county(title, notes, [county]))
        self.assertEqual(
            "10015",
            regions.infer_county(
                "花蓮縣地方稅務局彙整資料",
                "涵蓋地區：花蓮縣，聯絡窗口：臺東縣。",
                ["花蓮縣"],
            ),
        )
        self.assertEqual(
            "10015",
            regions.infer_county(
                "花蓮縣政府彙整流量資料，涵蓋地區：花蓮縣", "", []
            ),
        )

    def test_county_location_keeps_list_members_before_attribution(self):
        for separator in ("、", "，", ","):
            for places in (
                f"臺南市{separator}高雄市（資料來源：水利署）",
                f"臺南市（資料來源：水利署）{separator}高雄市",
                f"臺南市{separator}高雄市，資料來源：水利署",
                f"臺南市{separator}水利研究中心{separator}高雄市",
            ):
                title = f"涵蓋地區：{places}"
                with self.subTest(title=title):
                    self.assertIsNone(regions.infer_county(title, "", []))
        self.assertEqual(
            "67000",
            regions.infer_county(
                "涵蓋地區：臺南市（資料來源：水利署）", "", []
            ),
        )
        self.assertEqual(
            "67000",
            regions.infer_county(
                "流量監測", "位於臺南市，臺南市政府提供資料。", []
            ),
        )

    def test_nested_attribution_leaves_the_whole_county_list(self):
        cue = "涵蓋地區：嘉義縣（資料來源：農業部（統計組））"
        self.assertIsNone(regions.infer_county(cue + "、臺南市", "", []))
        self.assertEqual("10010", regions.infer_county(cue, "", []))

    def test_resource_metadata_can_add_inferred_language(self):
        package = dict(
            _dataset(), title="流量", notes="", remarks="", language=[]
        )
        resource = package["resources"][0]
        resource.update(name="CSV", description="")
        for field in ("name", "description", "remarks"):
            with (
                self.subTest(field=field),
                mock.patch.dict(
                    resource, {field: "各河川測站每月水位與流量觀測資料"}
                ),
            ):
                corpus = catalog_metadata.normalize_package(package, {})[2]
                self.assertEqual("zho", corpus["inferred_language"])
                self.assertEqual([], corpus["language"])
        resource["description"] = "各河川測站每月水位與流量觀測資料"
        result = builder.build_bundle(self.write_jsonl([package]), self.output)
        bundle = CatalogBundle.load(
            result["bundle_path"],
            expected_manifest_sha256=result["manifest_sha256"],
        )
        projected = condition_fields(bundle.condition_metadata[UUID_1])
        self.assertEqual("zho", projected["inferred_language"])
        self.assertEqual([], projected["language"])

    def test_numbered_volumes_of_the_same_title_do_not_pass_chinese(self):
        title = "交通調査報告書"
        for marker in ("巻", "卷"):
            with self.subTest(marker=marker):
                package = dict(
                    _dataset(),
                    title=title,
                    notes="",
                    remarks="",
                    language=[],
                    resources=[
                        {"name": f"{title}（第 {number} {marker}）"}
                        for number in (3, 4)
                    ],
                )
                result = builder.build_bundle(
                    self.write_jsonl([package]), self.output
                )
                bundle = CatalogBundle.load(
                    result["bundle_path"],
                    expected_manifest_sha256=result["manifest_sha256"],
                )
                projected = condition_fields(bundle.condition_metadata[UUID_1])
                chinese = {
                    "language": {
                        "mode": "any",
                        "include": ["zho"],
                        "exclude": [],
                    }
                }
                self.assertEqual(
                    {"language": "unknown"}, classify_parts(projected, chinese)
                )

    def test_resource_language_preserves_declared_or_confident_metadata(self):
        english = "These are the readings from each station in the survey."
        package = dict(
            _dataset(), title="Hydrology", notes="", remarks="", language=[]
        )
        package["resources"][0].update(name="", description=english)
        corpus = catalog_metadata.normalize_package(package, {})[2]
        self.assertEqual("eng", corpus["inferred_language"])
        package["title"] = "河川測站逐月水位及流量觀測紀錄"
        corpus = catalog_metadata.normalize_package(package, {})[2]
        self.assertEqual("zho", corpus["inferred_language"])
        package["language"] = ["jpn"]
        corpus = catalog_metadata.normalize_package(package, {})[2]
        self.assertNotIn("inferred_language", corpus)
        self.assertEqual(["jpn"], corpus["language"])

    def test_resource_acronyms_and_short_han_do_not_infer_language(self):
        for title, labels in (
            ("GIS API", ["UAV GPS DEM", "CSV PNG PDF"]),
            ("調査報告", ["調査報告 01", "調査報告 02"]),
            ("調査報告 https://example.test", ["調査報告 01"]),
            ("調査報告", ["調査結果の参考資料", "調査結果の一覧"]),
        ):
            with self.subTest(title=title, labels=labels):
                package = dict(
                    _dataset(),
                    title=title,
                    notes="",
                    remarks="",
                    language=[],
                    resources=[{"name": label} for label in labels],
                )
                corpus = catalog_metadata.normalize_package(package, {})[2]
                self.assertNotIn("inferred_language", corpus)

    def test_wrapped_ordinals_do_not_add_language_evidence(self):
        for title, labels in (
            ("調査票", ["調査票（第1号）", "調査票（第2号）"]),
            ("調査票", ["調査票 (第 1 号).pdf", "調査票 (第 2 号).pdf"]),
            ("環境調査報告書", ["第1號 - 環境調査報告書", "環境調査報告書"]),
            ("報告書", ["報告書", "調査票", "統計表"]),
        ):
            with self.subTest(title=title, labels=labels):
                package = dict(
                    _dataset(),
                    title=title,
                    notes="",
                    remarks="",
                    language=[],
                    resources=[{"name": label} for label in labels],
                )
                corpus = catalog_metadata.normalize_package(package, {})[2]
                self.assertNotIn("inferred_language", corpus)

    def test_boundary_codes_cover_all_gazetteer_names(self):
        areas, _ = regions._gazetteer()
        table = spatial.areas()
        missing = set(areas) - table.keys()
        self.assertEqual(14, len(missing))
        for code in missing:
            county, _, _, name = areas[code]
            current = regions.current_place_code(code)
            self.assertEqual(county, current[:5])
            self.assertEqual(name, table[current][0])

    def test_overlapping_parts_and_antimeridian_rings_are_dropped(self):
        shapes = (
            {
                "type": "MultiPolygon",
                "coordinates": [
                    [[[120, 23], [122, 23], [122, 25], [120, 25], [120, 23]]],
                    [[[121, 24], [123, 24], [123, 26], [121, 26], [121, 24]]],
                ],
            },
            {
                "type": "Polygon",
                "coordinates": [
                    [[179, 20], [-179, 20], [-179, 26], [179, 26], [179, 20]],
                ],
            },
        )
        for shape in shapes:
            with self.subTest(shape=shape):
                source = {**_dataset(), "spatial": shape, "x_min": None}
                counters = {}
                _, _, corpus = catalog_metadata.normalize_package(
                    source, counters
                )
                self.assertEqual({"provenance": "unknown"}, corpus["extent"])
                self.assertEqual(1, counters["extent_invalid_geometry"])

    def test_invalid_publisher_shape_does_not_use_inferred_region(self):
        source = _dataset()
        source["title"] = "司馬庫斯流量觀測"
        source.pop("x_min")
        source["spatial"] = {
            "type": "Polygon",
            "coordinates": [[[1, 1], [4, 4], [1, 4], [4, 1], [1, 1]]],
        }
        counters = {}
        _, _, corpus = catalog_metadata.normalize_package(source, counters)
        self.assertTrue(corpus["inferred_regions"])
        self.assertEqual({"provenance": "unknown"}, corpus["extent"])
        self.assertEqual(1, counters["extent_invalid_geometry"])

    def test_inferred_regions_only_change_derived_corpus_and_search_text(self):
        dataset = _dataset()
        dataset["title"] = "司馬庫斯聯絡道路調查"
        dataset["notes"] = "本工程位於日月潭。"
        dataset["organization"]["title"] = "臺北市大安區範例研究室"
        source = self.write_jsonl([dataset])
        result = builder.build_bundle(source, self.output)
        with mock.patch.object(regions, "infer_regions", return_value=[]):
            legacy = builder.build_bundle(source, self.output)
            comparable = CatalogBundle.load(
                legacy["bundle_path"],
                expected_manifest_sha256=legacy["manifest_sha256"],
            )
        path, before = (Path(row["bundle_path"]) for row in (result, legacy))
        self.assertEqual(
            (before / "source.jsonl.gz").read_bytes(),
            (path / "source.jsonl.gz").read_bytes(),
        )
        self.assertEqual(
            source.read_bytes(),
            gzip.decompress((path / "source.jsonl.gz").read_bytes()),
        )
        corpus = self.read_jsonl(path / "corpus.v2.jsonl.gz")[0]
        self.assertEqual(
            [
                {
                    "place": "司馬庫斯",
                    "source": "title",
                    "county_code": "10004",
                    "county": "新竹縣",
                    "town_code": "10004120",
                    "town": "尖石鄉",
                }
            ],
            corpus.pop("inferred_regions"),
        )
        self.assertEqual(
            self.read_jsonl(before / "corpus.v2.jsonl.gz")[0], corpus
        )
        before_doc, doc = [
            self.read_jsonl(directory / DOCUMENTS_NAME)[0]
            for directory in (before, path)
        ]
        prefix = "推定地區 新竹縣 尖石鄉 "
        for field in ("content", "important_content"):
            self.assertEqual(prefix + before_doc.pop(field), doc.pop(field))
        self.assertEqual(before_doc, doc)
        loaded = CatalogBundle.load(
            path, expected_manifest_sha256=result["manifest_sha256"]
        )
        metadata = dict(loaded.condition_metadata[UUID_1])
        del metadata["inferred_regions"]
        self.assertEqual(comparable.condition_metadata[UUID_1], metadata)
        with self.assertRaisesRegex(BundleError, "inferred regions disagrees"):
            CatalogBundle.load(
                before, expected_manifest_sha256=legacy["manifest_sha256"]
            )

    def test_inferred_regions_require_evidence_and_projection(self):
        dataset = dict(_dataset(), title="司馬庫斯聯絡道路調查")
        source = self.write_jsonl([dataset])
        cases = (
            ([{"county": "新竹縣"}], "inferred regions disagrees"),
            ([], "inferred regions disagrees"),
            (None, "indexed content omits inferred regions"),
        )
        for value, error in cases:
            with self.subTest(value=value):
                # A malformed or empty optional field must reach the bundle
                # reader so it can reject even a correctly hashed artifact.
                original = catalog_metadata.fill_gaps

                def fill(
                    raw: Mapping[str, Any],
                    corpus: dict[str, Any],
                    counters: MutableMapping[str, Any],
                    _original: Callable[..., None] = original,
                    _value: list[dict[str, str]] | None = value,
                    **options: Any,
                ):
                    _original(raw, corpus, counters, **options)
                    if _value is not None:
                        corpus["inferred_regions"] = _value

                with (
                    mock.patch.object(
                        catalog_metadata, "fill_gaps", side_effect=fill
                    ),
                    mock.patch.object(
                        normalize, "inferred_region_text", return_value=""
                    ),
                ):
                    result = builder.build_bundle(source, self.output)
                with self.assertRaisesRegex(BundleError, error):
                    CatalogBundle.load(
                        Path(result["bundle_path"]),
                        expected_manifest_sha256=result["manifest_sha256"],
                    )

    def test_metadata_only_bundle_has_canonical_empty_resource_context(self):
        result = builder.build_bundle(
            self.write_jsonl([_dataset()]), self.output
        )
        path = Path(result["bundle_path"])
        self.assertEqual(
            "depositar-public-metadata-v3", result["manifest"]["bundle_format"]
        )
        self.assertEqual(
            [{"schema_version": 1, "dataset_id": UUID_1, "resources": []}],
            self.read_jsonl(path / "resource-context.v1.jsonl.gz"),
        )
        bundle = CatalogBundle.load(
            path, expected_manifest_sha256=result["manifest_sha256"]
        )
        self.assertEqual((), bundle.documents[0]["resource_context"])
        self.assertEqual(
            {
                "publisher": {"Research Lab"},
                "data_type": {"CSV"},
                "language": {"en", "zh_TW"},
                "licence": {"cc-by"},
                "file_access": {"available"},
            },
            bundle.condition_values,
        )
        projected = index_fields.metadata(
            bundle.condition_metadata[UUID_1], bundle.bundle_id
        )
        self.assertEqual(["Research Lab"], projected["publisher"])
        self.assertEqual(["CSV"], projected["data_type"])
        self.assertEqual(["en", "zh_TW"], projected["language"])

    def test_csv_columns_preserve_condition_metadata(
        self,
    ):
        dataset = _dataset()
        dataset["resources"][0]["id"] = RESOURCE_UUID
        dataset["notes"] = "Long metadata " * 3000
        # Existing discovery metadata can consume the complete content cap.
        dataset["tags"] = [
            {"name": "tag%d " % number + "x" * 500} for number in range(128)
        ]
        entry = _resource_enrichment(
            columns=["unique_station_measurement", "rainfall_mm"]
        )
        result = builder.build_bundle(
            self.write_jsonl([dataset]),
            self.output,
            resource_context={UUID_1: [entry]},
        )
        path = Path(result["bundle_path"])
        document = self.read_jsonl(path / "fess-documents.jsonl.gz")[0]
        corpus = self.read_jsonl(path / "corpus.v2.jsonl.gz")[0]
        self.assertIn(entry["index_text"], document["content"])
        self.assertLess(
            document["content"].index("unique_station_measurement"), 100
        )
        self.assertEqual([entry["context"]], document["resource_context"])
        self.assertEqual(
            [entry],
            self.read_jsonl(path / "resource-context.v1.jsonl.gz")[0][
                "resources"
            ],
        )
        self.assertEqual(["CSV"], corpus["resource_formats"])
        self.assertEqual("2020-01-01", corpus["temporal"]["start"])
        self.assertEqual("complete", corpus["bbox"]["status"])
        loaded = CatalogBundle.load(
            path, expected_manifest_sha256=result["manifest_sha256"]
        )
        context = loaded.documents[0]["resource_context"][0]
        with self.assertRaises(TypeError):
            context["name"] = "mutated"
        self.assertIsInstance(context["columns"], tuple)

    def test_pdf_text_is_sanitized_before_indexing_and_public_excerpt(self):
        dataset = _dataset()
        dataset["resources"][0].update(id=RESOURCE_UUID, format="PDF")
        entry = _resource_enrichment(
            kind="PDF",
            text="<p>沿海沉積研究 owner@example.org</p><script>hidden</script>"
            "\u202e " + "研究內容 " * 200,
        )
        result = builder.build_bundle(
            self.write_jsonl([dataset]),
            self.output,
            resource_context={UUID_1: [entry]},
        )
        path = Path(result["bundle_path"])
        document = self.read_jsonl(path / "fess-documents.jsonl.gz")[0]
        saved = self.read_jsonl(path / "resource-context.v1.jsonl.gz")[0][
            "resources"
        ][0]
        self.assertNotIn("@", json.dumps(document, ensure_ascii=False))
        self.assertNotIn("hidden", saved["index_text"])
        self.assertNotIn("\u202e", saved["index_text"])
        self.assertIn("[email removed]", saved["index_text"])
        self.assertEqual(
            saved["index_text"][:320],
            document["resource_context"][0]["excerpt"],
        )
        self.assertIn(saved["index_text"], document["content"])
        self.assertEqual(entry["profile_sha256"], saved["profile_sha256"])
        self.assertEqual(entry["content_sha256"], saved["content_sha256"])
        self.assertIn("@", entry["index_text"])
        CatalogBundle.load(
            path, expected_manifest_sha256=result["manifest_sha256"]
        )

    def test_cjk_file_whitespace_is_removed_between_supported_characters(self):
        cases = (
            ("澎 \t\n\u3000湖 縣", "澎湖縣"),
            ("㐀 \uf900 \U00020000", "㐀\uf900\U00020000"),
            ("気 象 \nデー タ", "気象データ"),
            ("か \tカ ㄅ ㆠ", "かカㄅㆠ"),
            ("「 觀 測 、 資料 」 ，", "「觀測、資料」，"),
            (
                " PDF \t觀 測 \n2023 年 English ",
                " PDF \t觀測 \n2023 年 English ",
            ),
            ("水 \n， 英文 A 語 ５ 號 !", "水，英文 A 語 ５ 號 !"),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                cleaned = catalog_metadata.join_cjk_file_text(value)
                self.assertEqual(expected, cleaned)
                self.assertEqual(
                    cleaned, catalog_metadata.join_cjk_file_text(cleaned)
                )

    def test_cjk_file_whitespace_preserves_hangul_word_boundaries(self):
        cases = (
            "서울 대기 질 데이터",
            " 서울 \t\n대기\u3000질  데이터 ",
            "서울 大氣 데이터",
            "ᄒ ᅡ",
            "ㅎ ㅏ",
            "\ua960 \ua961",
            "\ud7b0 \ud7b1",
        )
        for value in cases:
            with self.subTest(value=value):
                self.assertEqual(
                    value, catalog_metadata.join_cjk_file_text(value)
                )

    def test_resource_text_normalization_preserves_metadata_and_csv_columns(
        self,
    ):
        dataset = _dataset()
        dataset.update(
            title="水 資源",
            notes="監 測說明",
            tags=[{"name": "水 文"}],
        )
        dataset["resources"][0].update(id=RESOURCE_UUID, name="監 測檔")
        entry = _resource_enrichment(columns=["水 \t位", "測\u3000站"])
        entry["context"]["name"] = "監 測檔"
        result = builder.build_bundle(
            self.write_jsonl([dataset]),
            self.output,
            resource_context={UUID_1: [entry]},
        )
        path = Path(result["bundle_path"])
        document = self.read_jsonl(path / DOCUMENTS_NAME)[0]
        corpus = self.read_jsonl(path / "corpus.v2.jsonl.gz")[0]
        for field in ("title", "notes", "tags"):
            with self.subTest(field=field):
                expected = {
                    "title": "水 資源",
                    "notes": "監 測說明",
                    "tags": ["水 文"],
                }[field]
                self.assertEqual(expected, corpus[field])
                self.assertEqual(expected, document[field])
        self.assertEqual("監 測檔", corpus["resources"][0]["name"])
        context = document["resource_context"][0]
        self.assertEqual("監 測檔", context["name"])
        self.assertEqual(["水位", "測站"], context["columns"])
        self.assertIn("水位 測站", document["content"])

    def test_resource_selection_rejects_unknown_dataset_resource_or_format(
        self,
    ):
        dataset = _dataset()
        dataset["resources"][0]["id"] = RESOURCE_UUID
        source = self.write_jsonl([dataset])
        for selection in (
            {UUID_2: [_resource_enrichment()]},
            {UUID_1: [_resource_enrichment(resource_id=UUID_2)]},
            {UUID_1: [_resource_enrichment(kind="PDF", text="body")]},
            {UUID_1: [_resource_enrichment()] * 4},
        ):
            with self.subTest(selection=selection):
                with self.assertRaises(policy.BundleError):
                    builder.build_bundle(
                        source, self.output, resource_context=selection
                    )

    def test_a_profile_needs_the_exact_source_resource_id(self):
        dataset = _dataset()
        dataset["resources"][0]["id"] = f" {RESOURCE_UUID} "
        source = self.write_jsonl([dataset])
        with self.assertRaises(policy.BundleError):
            builder.build_bundle(
                source,
                self.output,
                resource_context={UUID_1: [_resource_enrichment()]},
            )
        self.assertFalse(list(self.output.glob("sha256-*")))

    def test_profile_selection_order_does_not_change_bundle_identity(self):
        dataset = _dataset()
        dataset["resources"][0]["id"] = RESOURCE_UUID
        dataset["resources"].append({**dataset["resources"][0], "id": UUID_2})
        source = self.write_jsonl([dataset])
        entries = [
            _resource_enrichment(),
            _resource_enrichment(resource_id=UUID_2),
        ]
        first = builder.build_bundle(
            source, self.output, resource_context={UUID_1: entries}
        )
        second = builder.build_bundle(
            source,
            self.output,
            resource_context={UUID_1: list(reversed(entries))},
        )
        self.assertEqual(first["bundle_id"], second["bundle_id"])
        self.assertFalse(second["created"])
        rows = self.read_jsonl(
            Path(first["bundle_path"]) / "resource-context.v1.jsonl.gz"
        )
        self.assertEqual(
            [UUID_2, RESOURCE_UUID],
            [
                entry["context"]["resource_id"]
                for entry in rows[0]["resources"]
            ],
        )

    def test_profile_text_and_column_budgets_are_explicitly_recorded(self):
        dataset = _dataset()
        dataset["resources"][0]["id"] = RESOURCE_UUID
        entry = _resource_enrichment(
            columns=["column%02d" % number + "x" * 120 for number in range(32)]
        )
        result = builder.build_bundle(
            self.write_jsonl([dataset]),
            self.output,
            resource_context={UUID_1: [entry]},
        )
        row = self.read_jsonl(
            Path(result["bundle_path"]) / "resource-context.v1.jsonl.gz"
        )[0]["resources"][0]
        self.assertLessEqual(sum(map(len, row["context"]["columns"])), 2048)
        self.assertTrue(row["truncated"])
        self.assertEqual(
            " ".join(row["context"]["columns"]), row["index_text"]
        )

    def test_builds_rich_corpus_and_allowlisted_fess_document(self):
        package = _dataset(slug="Ｄata set/測試")
        package["title"] = "<b>Ｔitle</b>\u202e"
        package["notes"] = (
            "<p>Contact\nowner@example.org</p><script>do not index</script>"
        )
        package["resources"][0]["description"] = (
            "Ask helper@example.net for details"
        )
        source = self.write_jsonl(
            [package], name="datasets.jsonl.gz", compressed=True
        )

        result = builder.build_bundle(source, self.output)

        self.assertTrue(result["created"])
        bundle = Path(result["bundle_path"])
        self.assertEqual(stat.S_IMODE(bundle.stat().st_mode), 0o500)
        corpus = self.read_jsonl(bundle / "corpus.v2.jsonl.gz")[0]
        fess = self.read_jsonl(bundle / "fess-documents.jsonl.gz")[0]
        raw = self.read_jsonl(bundle / "source.jsonl.gz")[0]

        self.assertEqual(corpus["schema_version"], 2)
        self.assertEqual(corpus["name"], "Data set/測試")
        self.assertEqual(
            corpus["url"],
            "https://data.depositar.io/dataset/Data%20set%2F%E6%B8%AC%E8%A9%A6",
        )
        self.assertEqual(corpus["title"], "Title")
        self.assertEqual(corpus["notes"], "Contact owner@example.org")
        self.assertEqual(corpus["bbox"]["status"], "complete")
        self.assertEqual(corpus["temporal"]["status"], "complete")
        self.assertEqual(corpus["resources"][0]["last_modified"], "2022-01-02")
        self.assertEqual(corpus["keywords"], ["rainfall", "temperature"])
        self.assertEqual(corpus["language"], ["en", "zh_TW"])
        self.assertEqual(corpus["data_type"], ["CSV"])
        self.assertEqual(
            corpus["license_title"], "Creative Commons Attribution"
        )
        self.assertEqual(raw["spatial"], package["spatial"])

        self.assertEqual(set(fess), EXPECTED_FESS_FIELDS)
        self.assertEqual(layout.FESS_FIELD_ALLOWLIST, EXPECTED_FESS_FIELDS)
        self.assertEqual(fess["role"], [catalog_policy.CATALOG_SEARCH_ROLE])
        self.assertEqual(fess["boost"], 1.0)
        self.assertEqual(
            fess["virtual_host"], [catalog_policy.CATALOG_VIRTUAL_HOST]
        )
        self.assertEqual(fess["label"], [catalog_policy.CATALOG_LABEL])
        for searchable_metadata in (
            "Data set/測試",
            "Title",
            "Research Lab",
            "rainfall",
            "CSV",
            "Contact [email removed]",
        ):
            self.assertIn(searchable_metadata, fess["content"])
        self.assertTrue(fess["content"].strip())
        serialized_fess = json.dumps(fess, ensure_ascii=False)
        self.assertNotIn("owner@example.org", serialized_fess)
        self.assertNotIn("helper@example.net", serialized_fess)
        self.assertNotIn(package["resources"][0]["url"], serialized_fess)
        self.assertNotIn("do not index", serialized_fess)
        self.assertNotIn("spatial", serialized_fess)
        self.assertGreater(
            result["manifest"]["normalization_counters"][
                "bidi_characters_removed"
            ],
            0,
        )

    def test_placeholder_tags_are_removed_only_from_search_text(self):
        package = _dataset()
        package["tags"] = ["DATA", "82", "2022", "rain", "PM2.5", "資料"]
        _, _, corpus = catalog_metadata.normalize_package(package, {})
        document = normalize.fess_document(corpus, {})
        self.assertEqual(
            {"DATA", "82", "2022", "rain", "PM2.5", "資料"},
            set(document["tags"]),
        )
        self.assertEqual(set(corpus["tags"]), set(document["tags"]))
        for key in ("content", "important_content"):
            text = document[key].split()
            self.assertIn("2022", text)
            self.assertIn("PM2.5", text)
            for placeholder in ("DATA", "82", "資料"):
                self.assertNotIn(placeholder, text)

    def test_names_that_differ_only_in_case_count_once(self):
        package = _dataset()
        emails = ["a@example.org", "b@example.org"]
        package["tags"] = ["water", "Rain", *emails, "Straße", "STRASSE"]
        package["tags"].append({"name": "WATER"})
        counters: dict[str, int] = {}
        _, _, corpus = catalog_metadata.normalize_package(package, counters)
        self.assertEqual([*emails, "Rain", "STRASSE", "WATER"], corpus["tags"])
        self.assertEqual(2, counters["duplicate_list_items_removed"])
        document = normalize.fess_document(corpus, counters)
        self.assertEqual(
            ["[email removed]", "Rain", "STRASSE", "WATER"], document["tags"]
        )
        self.assertEqual(
            1, counters["fess_duplicate_list_items_removed_after_redaction"]
        )

    def test_suppressed_html_cannot_be_reopened_by_a_mismatched_close_tag(
        self,
    ):
        package = _dataset()
        package["notes"] = (
            "visible <noscript></style>HIDDEN-ONE</noscript> tail "
            "<script><noscript></script>HIDDEN-TWO</noscript> end"
        )
        source = self.write_jsonl([package])
        result = builder.build_bundle(source, self.output)
        corpus = self.read_jsonl(
            Path(result["bundle_path"]) / "corpus.v2.jsonl.gz"
        )[0]
        self.assertIn("visible", corpus["notes"])
        self.assertIn("tail", corpus["notes"])
        self.assertNotIn("HIDDEN-ONE", corpus["notes"])
        self.assertNotIn("HIDDEN-TWO", corpus["notes"])
        self.assertNotIn("end", corpus["notes"])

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
            resource_context={UUID_1: [_resource_enrichment()]},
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

    def test_file_years_come_only_from_resource_names(self):
        package = _dataset()
        package["metadata_modified"] = "2025-06-01T00:00:00"
        names = (
            "2007至2008年綠島珊瑚群聚組成",
            "2023綠島珊瑚群聚組成.csv",
            "自主檢查表_2025年10月.pdf",
            "Relocated_Catalog_1990-2020.txt",
            "2026 年預定工作",
            "1950 年代航照",
            # Versions, products, long numbers and identifiers.
            "TurtleSpot2022_v2",
            "生態檢核工具-V2024.07.zip",
            "v2023a",
            "JPEG2000 影像",
            "20240320 航拍",
            "photo(12345)",
            # Outside 1950 to the year after the last metadata change.
            "編號 2100",
            "1872 年人口",
            "2027 年計畫",
        )
        package["resources"] = [
            {
                "id": "resource-%d" % number,
                "name": name,
                "description": "2010 年的描述",
                "format": "",
                "url": "https://example.test/%d" % number,
            }
            for number, name in enumerate(names)
        ]
        result = builder.build_bundle(self.write_jsonl([package]), self.output)
        bundle = CatalogBundle.load(
            Path(result["bundle_path"]),
            expected_manifest_sha256=result["manifest_sha256"],
        )
        metadata = bundle.condition_metadata[UUID_1]
        self.assertEqual(
            metadata["file_years"],
            (1950, 1990, 2007, 2008, 2020, 2023, 2025, 2026),
        )
        # The declared coverage stays 2020; the years are separate evidence.
        self.assertEqual(metadata["temporal"]["start"], "2020-01-01")
        projected = index_fields.metadata(metadata, bundle.bundle_id)
        self.assertEqual(
            projected["file_years_outside_coverage"],
            [1950, 1990, 2007, 2008, 2023, 2025, 2026],
        )
        for names, modified in (
            (["2024 年"], None),
            (["2024 年"], "unknown"),
            (["2024 年"], "20250601"),
        ):
            with self.subTest(modified=modified):
                self.assertEqual(file_years(names, modified), ())
        with self.assertRaises(BundleError):
            file_years([None], "2025-06-01")

    def test_title_roc_period_stands_in_only_for_absent_coverage(self):
        packages = []
        for number, (start, end) in enumerate(
            ((None, None), ("2020-01-01", None), ("2023", "2024")), 1
        ):
            package = _dataset(
                "00000000-0000-4000-8000-%012d" % number, "title-%d" % number
            )
            package.update(
                title="雲林海口排水滯洪池鳥類監測工作-114年5月",
                start_time=start,
                end_time=end,
                metadata_modified="2025-06-01T00:00:00",
            )
            packages.append(package)
        result = builder.build_bundle(self.write_jsonl(packages), self.output)
        bundle = CatalogBundle.load(
            Path(result["bundle_path"]),
            expected_manifest_sha256=result["manifest_sha256"],
        )
        for package, status, source in zip(
            packages,
            ("complete", "partial", "complete"),
            ("title", "metadata", "metadata"),
        ):
            metadata = bundle.condition_metadata[package["id"]]
            self.assertEqual(
                dict(metadata["title_coverage"]),
                {"start": "2025-05", "end": "2025-05"},
            )
            projected = index_fields.metadata(metadata, bundle.bundle_id)
            self.assertEqual(projected["time_status"], status)
            self.assertEqual(condition_fields(metadata)["time_source"], source)
        # Only the dataset without declared dates takes May 2025.
        first = condition_fields(bundle.condition_metadata[packages[0]["id"]])
        self.assertEqual(
            (first["start_precision"], first["end_precision"]),
            ("month", "month"),
        )
        self.assertEqual(
            condition_fields(bundle.condition_metadata[packages[2]["id"]])[
                "end_hi"
            ],
            date(2024, 12, 31).toordinal(),
        )

    def test_external_title_period_never_overrides_a_declared_endpoint(self):
        rows = [
            dict(
                _dataset(identifier, slug),
                title="River levels 1990–2020",
                start_time=start,
                end_time=None,
                metadata_modified="2025-01-01",
            )
            for identifier, slug, start in (
                (UUID_1, "first", None),
                (UUID_2, "second", "2019-01-01"),
            )
        ]
        built = builder.build_bundle(self.write_jsonl(rows), self.output)
        with mock.patch("depositarai.catalog.coverage.SITE") as site:
            site.address = "https://open.example.org"
            bundle = CatalogBundle.load(
                built["bundle_path"],
                expected_manifest_sha256=built["manifest_sha256"],
            )
        first = condition_fields(bundle.condition_metadata[UUID_1])
        second = condition_fields(bundle.condition_metadata[UUID_2])
        self.assertEqual(first["time_source"], "title")
        self.assertEqual(first["end_hi"], date(2020, 12, 31).toordinal())
        self.assertEqual(second["time_source"], "metadata")
        self.assertEqual(second["time_status"], "partial")

    def test_nested_script_close_cannot_reopen_outer_suppression(self):
        rows = [_dataset(), _dataset(UUID_2, "dataset-two")]
        for row, tag in zip(rows, ("noscript", "style"), strict=True):
            row["notes"] = (
                f"before <{tag}><script></{tag}></script>HIDDEN</{tag}> "
                "VISIBLE"
            )
        result = builder.build_bundle(self.write_jsonl(rows), self.output)
        corpus = self.read_jsonl(
            Path(result["bundle_path"]) / "corpus.v2.jsonl.gz"
        )
        notes = {row["dataset_id"]: row["notes"] for row in corpus}
        for row in rows:
            with self.subTest(source=row["notes"]):
                text = notes[row["id"]]
                self.assertIn("before", text)
                self.assertIn("VISIBLE", text)
                self.assertNotIn("HIDDEN", text)

    def test_fess_email_scrub_is_conservative_bounded_and_loader_compatible(
        self,
    ):
        package = _dataset()
        package["title"] = "owner@example.org聯絡"
        package["notes"] = " ".join(
            [
                "alice@localhost",
                "alice@例子.測試",
                "alice@[127.0.0.1]",
                '"alice"@example.org',
            ]
            + ["a@b.co"] * 4_000
        )
        package["organization"]["title"] = "contact@example.org"
        package["tags"] = [
            {"name": "alpha@example.org"},
            {"name": "beta@example.org"},
        ]
        source = self.write_jsonl([package])
        result = builder.build_bundle(source, self.output)
        bundle = Path(result["bundle_path"])
        fess = self.read_jsonl(bundle / "fess-documents.jsonl.gz")[0]
        serialized = json.dumps(fess, ensure_ascii=False)
        self.assertNotIn("@", serialized)
        self.assertIn("[email removed]", fess["notes"])
        self.assertLessEqual(
            len(fess["notes"]), catalog_metadata.STRING_LIMITS["notes"]
        )
        self.assertEqual(["[email removed]"], fess["tags"])
        loaded = CatalogBundle.load(
            bundle, expected_manifest_sha256=result["manifest_sha256"]
        )
        self.assertEqual(1, len(loaded.documents))

    def test_dataset_slug_rejects_every_at_sign_form(self):
        for index, slug in enumerate(
            (
                "alice@localhost",
                "alice@例子.測試",
                "alice@[127.0.0.1]",
                "alice＠example.org",
            ),
            1,
        ):
            with self.subTest(slug=slug):
                source = self.write_jsonl(
                    [
                        _dataset(
                            identifier="00000000-0000-4000-8000-%012d" % index,
                            slug=slug,
                        )
                    ],
                    name="slug-%d.jsonl" % index,
                )
                with self.assertRaisesRegex(policy.BundleError, "at-sign"):
                    builder.build_bundle(source, self.output)

    def test_manifest_binds_the_exact_shared_artifact_contract(self):
        source = self.write_jsonl(
            [_dataset()], "source.jsonl.gz", compressed=True
        )
        result = builder.build_bundle(source, self.output)
        bundle = Path(result["bundle_path"])
        manifest_raw = (bundle / layout.MANIFEST_NAME).read_bytes()
        manifest = json.loads(manifest_raw)

        self.assertRegex(manifest["bundle_id"], r"^[0-9a-f]{64}$")
        self.assertEqual(
            Path(result["bundle_path"]).name, "sha256-" + manifest["bundle_id"]
        )
        self.assertEqual(
            result["manifest_sha256"], hashlib.sha256(manifest_raw).hexdigest()
        )
        self.assertEqual(
            set(manifest),
            {
                "schema_version",
                "bundle_format",
                "bundle_id",
                "artifacts",
                "dataset_count",
                "resource_count",
                "dataset_ids_sha256",
                "builder",
                "policy",
                "normalization_counters",
            },
        )
        self.assertEqual(
            set(manifest["artifacts"]), set(layout.ARTIFACT_NAMES)
        )
        for name, descriptor in manifest["artifacts"].items():
            artifact_raw = (bundle / name).read_bytes()
            with gzip.open(bundle / name, "rb") as stream:
                expanded = stream.read()
            self.assertEqual(
                set(descriptor),
                {
                    "sha256",
                    "bytes",
                    "expanded_bytes",
                    "records",
                    "schema_version",
                    "media_type",
                },
            )
            self.assertEqual(
                descriptor["sha256"], hashlib.sha256(artifact_raw).hexdigest()
            )
            self.assertEqual(descriptor["bytes"], len(artifact_raw))
            self.assertEqual(descriptor["expanded_bytes"], len(expanded))
            self.assertEqual(expanded.count(b"\n"), descriptor["records"])
            self.assertEqual(artifact_raw[:2], b"\x1f\x8b")
            self.assertEqual(artifact_raw[4:8], b"\x00\x00\x00\x00")
            self.assertEqual(
                stat.S_IMODE((bundle / name).stat().st_mode), 0o400
            )
        self.assertEqual(
            stat.S_IMODE((bundle / layout.MANIFEST_NAME).stat().st_mode), 0o400
        )
        self.assertEqual(
            manifest["builder"]["source_sha256"],
            recipe_source_identity(identity.RECIPE_VERSION),
        )
        expected_ids = (UUID_1 + "\n").encode("ascii")
        self.assertEqual(
            manifest["dataset_ids_sha256"],
            hashlib.sha256(expected_ids).hexdigest(),
        )

    def test_the_reader_checks_the_manifest_against_the_datasets(self):
        source = self.write_jsonl([_dataset()])
        result = builder.build_bundle(source, self.output)
        folder = Path(result["bundle_path"])
        path = folder / layout.MANIFEST_NAME
        manifest = json.loads(path.read_bytes())
        del manifest["bundle_id"]
        counters = manifest["normalization_counters"].copy()
        for key in list(counters):
            if key.startswith("extent_"):
                del counters[key]
        counters["extent_file_coordinates"] = 1
        for key, value in (
            ("dataset_ids_sha256", "b" * 64),
            ("resource_count", 0),
            ("normalization_counters", counters),
        ):
            changed = {**manifest, key: value}
            digest = codec.sha256_bytes(codec.canonical_json(changed))
            raw = (
                codec.canonical_json({**changed, "bundle_id": digest}) + b"\n"
            )
            path.chmod(0o600)
            path.write_bytes(raw)
            path.chmod(0o400)
            folder = folder.rename(self.output / f"sha256-{digest}")
            path = folder / layout.MANIFEST_NAME
            with self.assertRaisesRegex(
                BundleError, "identity digest|resource count|extent counts"
            ):
                CatalogBundle.load(
                    folder,
                    expected_manifest_sha256=hashlib.sha256(raw).hexdigest(),
                )

    def test_a_sealed_artifact_has_one_complete_record_per_line(self):
        path = self.base / "artifact.gz"
        for data in (b"{}", b"\n", b"{}\r\n"):
            raw = gzip.compress(data)
            path.write_bytes(raw)
            path.chmod(0o600)
            descriptor = {
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "records": 1,
                "expanded_bytes": len(data),
            }
            with self.assertRaisesRegex(BundleError, "exceeds its bounds"):
                sealed.read_artifact(path, descriptor)

    def test_a_sealed_catalog_cannot_grow_extra_files(self):
        result = builder.build_bundle(
            self.write_jsonl([_dataset()]), self.output
        )
        folder = Path(result["bundle_path"])
        folder.chmod(0o700)
        (folder / "extra").touch()
        folder.chmod(0o500)
        with self.assertRaises(BundleError):
            CatalogBundle.load(
                folder, expected_manifest_sha256=result["manifest_sha256"]
            )

    def test_one_dataset_cannot_appear_under_two_links(self):
        from depositarai.catalog import bundle

        result = builder.build_bundle(
            self.write_jsonl([_dataset(), _dataset(UUID_2, "other")]),
            self.output,
        )
        verify = bundle.verify_row

        def repeat_id(*args, **options):
            row = verify(*args, **options)
            return row._replace(
                document={**row.document, "dataset_id": UUID_1}
            )

        with (
            mock.patch.object(bundle, "verify_row", side_effect=repeat_id),
            self.assertRaisesRegex(BundleError, "duplicate datasets"),
        ):
            CatalogBundle.load(
                result["bundle_path"],
                expected_manifest_sha256=result["manifest_sha256"],
            )

    def test_a_sealed_artifact_must_have_the_declared_size_and_rows(self):
        result = builder.build_bundle(
            self.write_jsonl([_dataset()]), self.output
        )
        path = Path(result["bundle_path"]) / layout.DOCUMENTS_NAME
        descriptor = result["manifest"]["artifacts"][path.name]
        for field in ("bytes", "records", "expanded_bytes"):
            with self.assertRaises(BundleError):
                sealed.read_artifact(
                    path, {**descriptor, field: descriptor[field] + 1}
                )

        read = sealed._read_gzip_lines

        def replace(fd):
            lines = read(fd)
            path.rename(self.base / "old")
            path.write_bytes(b"new")
            path.chmod(0o400)
            return lines

        path.parent.chmod(0o700)
        with (
            mock.patch.object(sealed, "_read_gzip_lines", side_effect=replace),
            self.assertRaisesRegex(BundleError, "changed while reading"),
        ):
            sealed.read_artifact(path, descriptor)

    def test_bundle_rejects_same_size_artifact_rewrite_with_restored_mtime(
        self,
    ):
        for name in (layout.DOCUMENTS_NAME, layout.RESOURCE_CONTEXT_NAME):
            with self.subTest(name=name):
                root = self.base / f"of-{name}"
                root.mkdir(mode=0o700)
                report = builder.build_bundle(
                    self.write_jsonl([_dataset()]), root
                )
                bundle = Path(report["bundle_path"])
                digest = report["manifest_sha256"]
                CatalogBundle.load(bundle, expected_manifest_sha256=digest)
                self._rewrite(bundle / name)
                with self.assertRaisesRegex(
                    BundleError, "artifact digest differs from its manifest"
                ):
                    CatalogBundle.load(bundle, expected_manifest_sha256=digest)
        # The API reads this one artifact again after the start.
        with self.assertRaisesRegex(
            BundleError, "artifact digest differs from its manifest"
        ):
            file_texts(bundle, digest)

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

    def test_a_changed_report_does_not_change_the_policy(self):
        source = self.write_jsonl([_dataset()])
        report = builder.build_bundle(source, self.output)
        report["manifest"]["policy"]["selection"]["private"] = True
        CatalogBundle.load(
            Path(report["bundle_path"]),
            expected_manifest_sha256=report["manifest_sha256"],
        )
        second = self.base / "second"
        second.mkdir(mode=0o700)
        again = builder.build_bundle(source, second)
        self.assertEqual(again["manifest_sha256"], report["manifest_sha256"])

    def test_build_cli_prints_only_a_bounded_summary(self):
        source = self.write_jsonl([_dataset()], "cli.jsonl")
        standard_output = io.StringIO()
        standard_error = io.StringIO()
        with (
            contextlib.redirect_stdout(standard_output),
            contextlib.redirect_stderr(standard_error),
        ):
            status_code = cli.main(
                [
                    "build",
                    "--input",
                    str(source),
                    "--output-root",
                    str(self.output),
                ]
            )
        summary = json.loads(standard_output.getvalue())
        self.assertEqual(status_code, 0)
        self.assertEqual(standard_error.getvalue(), "")
        self.assertEqual(summary["dataset_count"], 1)
        self.assertRegex(summary["bundle_id"], r"^[0-9a-f]{64}$")
        self.assertRegex(summary["manifest_sha256"], r"^[0-9a-f]{64}$")
        self.assertNotIn("documents", summary)

    def test_deterministic_across_input_order_and_idempotent(self):
        first = _dataset(UUID_1, "one")
        second = _dataset(UUID_2, "two")
        source_a = self.write_jsonl([second, first], "a.jsonl")
        source_b = self.write_jsonl(
            [first, second], "b.jsonl.gz", compressed=True
        )

        result_a = builder.build_bundle(source_a, self.output)
        bytes_before = {
            name: (Path(result_a["bundle_path"]) / name).read_bytes()
            for name in layout.ARTIFACT_NAMES + (layout.MANIFEST_NAME,)
        }
        result_b = builder.build_bundle(source_b, self.output)

        self.assertEqual(result_a["bundle_id"], result_b["bundle_id"])
        self.assertEqual(result_a["bundle_path"], result_b["bundle_path"])
        self.assertFalse(result_b["created"])
        for name, expected in bytes_before.items():
            self.assertEqual(
                (Path(result_b["bundle_path"]) / name).read_bytes(), expected
            )

    def test_lost_rename_reply_preserves_the_published_bundle(self):
        source = self.write_jsonl([_dataset()])
        rename = storage.rename_noreplace

        def lose_reply(*args):
            rename(*args)
            raise OSError("lost reply")

        with (
            mock.patch.object(storage, "rename_noreplace", lose_reply),
            self.assertRaises(OSError),
        ):
            builder.build_bundle(source, self.output)

        [published] = self.output.glob("sha256-*")
        self.assertEqual(0o500, stat.S_IMODE(published.stat().st_mode))
        retry = builder.build_bundle(source, self.output)
        self.assertFalse(retry["created"])
        CatalogBundle.load(
            published, expected_manifest_sha256=retry["manifest_sha256"]
        )

    def test_ceph_compatible_publish_is_fail_closed_and_idempotent(self):
        source = self.write_jsonl([_dataset()], "ceph.jsonl")
        with mock.patch.object(
            storage,
            "rename_noreplace",
            side_effect=OSError(errno.EINVAL, "operation unsupported"),
        ):
            first = builder.build_bundle(source, self.output)
            second = builder.build_bundle(source, self.output)
        destination = Path(first["bundle_path"])
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(0o500, stat.S_IMODE(destination.stat().st_mode))
        self.assertEqual(
            set(layout.ARTIFACT_NAMES + (layout.MANIFEST_NAME,)),
            {path.name for path in destination.iterdir()},
        )

    def test_artifact_mutation_after_manifest_hash_is_caught_before_publish(
        self,
    ):
        source = self.write_jsonl([_dataset()], "mutation.jsonl")
        original = storage._artifact_description
        calls = 0

        def mutate_after_hash(
            directory_fd: int,
            name: str,
            records: int,
            schema_version: int,
            expanded_bytes: int,
        ):
            nonlocal calls
            result = original(
                directory_fd, name, records, schema_version, expanded_bytes
            )
            calls += 1
            if calls == 1:
                os.chmod(name, 0o600, dir_fd=directory_fd)
                descriptor = os.open(
                    name, os.O_WRONLY | os.O_APPEND, dir_fd=directory_fd
                )
                try:
                    os.write(descriptor, b"changed-after-hash")
                finally:
                    os.close(descriptor)
                os.chmod(name, 0o400, dir_fd=directory_fd)
            return result

        with mock.patch.object(
            storage,
            "_artifact_description",
            side_effect=mutate_after_hash,
        ):
            with self.assertRaisesRegex(
                policy.BundleError, "artifact does not match"
            ):
                builder.build_bundle(source, self.output)
        self.assertFalse(
            any(
                path.name.startswith("sha256-")
                for path in self.output.iterdir()
            )
        )

    def test_missing_renameat2_and_enosys_use_portable_publication(self):
        for index, failure in enumerate(
            (
                OSError(errno.ENOSYS, "missing syscall"),
                OSError(errno.EINVAL, "unsupported filesystem"),
            ),
            1,
        ):
            with self.subTest(error=failure.errno):
                output = self.base / ("portable-%d" % index)
                output.mkdir(mode=0o700)
                source = self.write_jsonl(
                    [_dataset(slug="portable-%d" % index)],
                    "portable-%d.jsonl" % index,
                )
                with mock.patch.object(
                    storage, "rename_noreplace", side_effect=failure
                ):
                    result = builder.build_bundle(source, output)
                self.assertTrue(result["created"])
                self.assertEqual(
                    0o500,
                    stat.S_IMODE(Path(result["bundle_path"]).stat().st_mode),
                )

    def test_rejects_non_public_inactive_and_non_dataset_records(self):
        changes = (
            ("private", True),
            ("state", "deleted"),
            ("state", "draft"),
            ("type", "showcase"),
        )
        for index, (key, value) in enumerate(changes):
            with self.subTest(key=key):
                package = _dataset()
                package[key] = value
                source = self.write_jsonl(
                    [package], "selection-%d.jsonl" % index
                )
                with self.assertRaises(policy.BundleError):
                    builder.build_bundle(source, self.output)

    def test_rejects_duplicate_uuid_and_duplicate_normalized_url(self):
        source = self.write_jsonl(
            [_dataset(UUID_1, "one"), _dataset(UUID_1, "two")],
            "duplicate-id.jsonl",
        )
        with self.assertRaisesRegex(
            policy.BundleError, "duplicate dataset UUID"
        ):
            builder.build_bundle(source, self.output)

        source = self.write_jsonl(
            [_dataset(UUID_1, "same"), _dataset(UUID_2, "ｓａｍｅ")],
            "duplicate-url.jsonl",
        )
        with self.assertRaisesRegex(
            policy.BundleError, "duplicate normalized dataset URL"
        ):
            builder.build_bundle(source, self.output)

    def test_a_document_needs_the_link_of_its_own_dataset(self):
        source = self.write_jsonl([_dataset(UUID_1, "one")])
        built = builder.build_bundle(source, self.output)
        document = self.read_jsonl(
            Path(built["bundle_path"]) / "fess-documents.jsonl.gz"
        )[0]
        self.assertEqual(document, validate_document(document))
        for url in (document["url"] + "?", document["url"][:-3] + "two"):
            with (
                self.subTest(url=url),
                self.assertRaisesRegex(BundleError, "URL is outside"),
            ):
                validate_document({**document, "url": url})

    def test_invalid_deflate_is_a_catalog_error_at_both_readers(self):
        path = self.base / "broken.jsonl.gz"
        raw = bytearray(gzip.compress(b"{}\n"))
        raw[10] = 0x07  # Reserved DEFLATE block type.
        path.write_bytes(raw)
        path.chmod(0o600)
        with self.assertRaisesRegex(policy.BundleError, "gzip"):
            snapshot.load_source(str(path))
        descriptor = {
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "records": 1,
            "expanded_bytes": 3,
        }
        with self.assertRaisesRegex(BundleError, "gzip"):
            sealed.read_artifact(path, descriptor)

    def test_rejects_gzip_expansion_bomb(self):
        source = self.base / "bomb.jsonl.gz"
        with gzip.open(source, "wb", compresslevel=9) as stream:
            stream.write(b" " * 4096)
        source.chmod(0o600)
        with mock.patch.object(policy, "MAX_EXPANDED_BYTES", 1024):
            with self.assertRaisesRegex(policy.BundleError, "expanded-size"):
                builder.build_bundle(source, self.output)

    def test_rejects_compressed_input_over_limit(self):
        source = self.write_jsonl([_dataset()], "too-large.jsonl")
        with mock.patch.object(policy, "MAX_COMPRESSED_BYTES", 16):
            with self.assertRaisesRegex(policy.BundleError, "compressed-size"):
                builder.build_bundle(source, self.output)

    def test_a_snapshot_can_fill_each_limit_exactly(self):
        source = self.write_jsonl([_dataset()])
        size = source.stat().st_size
        with mock.patch.multiple(
            policy,
            MAX_ROWS=1,
            MAX_LINE_BYTES=size,
            MAX_COMPRESSED_BYTES=size,
            MAX_EXPANDED_BYTES=size,
        ):
            self.assertEqual([_dataset()], snapshot.load_source(str(source)))

    def test_an_empty_or_non_object_snapshot_cannot_replace_a_catalog(self):
        source = self.write_jsonl([])
        for data in (b"", b"\n", b"[]\n"):
            source.write_bytes(data)
            with self.assertRaises(policy.BundleError):
                snapshot.load_source(str(source))

    def test_json_limits_include_the_last_digit_and_level(self):
        depth = policy.MAX_NESTING
        codec.strict_json(b"[" * depth + b"]" * depth)
        for number in (b"1" * 128, b"0." + b"1" * 126):
            codec.strict_json(number)
            with self.assertRaises(policy.BundleError):
                codec.strict_json(number + b"1")
        with self.assertRaises(policy.BundleError):
            codec.strict_json(b'["\\ud800"]')

    def test_rejects_overlong_line(self):
        package = _dataset()
        package["notes"] = "x" * 1024
        source = self.write_jsonl([package], "long-line.jsonl")
        with mock.patch.object(policy, "MAX_LINE_BYTES", 128):
            with self.assertRaisesRegex(policy.BundleError, "line-size"):
                builder.build_bundle(source, self.output)

    def test_a_single_record_can_fill_the_artifact_budgets(self):
        with (
            mock.patch.multiple(
                storage, MAX_DOCUMENTS=1, MAX_DOCUMENT_LINE_BYTES=3
            ),
            mock.patch.multiple(
                sealed,
                MAX_DOCUMENTS=1,
                MAX_DOCUMENT_LINE_BYTES=3,
                MAX_ARTIFACT_EXPANDED_BYTES=3,
            ),
        ):
            fd = os.open(self.output, os.O_RDONLY)
            self.addCleanup(os.close, fd)
            size = storage.write_gzip_jsonl(fd, "one.gz", [{}])
            path = self.output / "one.gz"
            with mock.patch.object(
                layout, "MAX_ARTIFACT_COMPRESSED_BYTES", path.stat().st_size
            ):
                descriptor = storage._artifact_description(
                    fd, path.name, 1, 1, size
                )
            self.assertEqual(
                [b"{}"], sealed.read_artifact(path, descriptor)[0]
            )

    def test_rejects_output_artifacts_outside_importer_caps(self):
        source = self.write_jsonl([_dataset()], "output-cap.jsonl")
        with mock.patch.object(storage, "MAX_DOCUMENT_LINE_BYTES", 128):
            with self.assertRaisesRegex(policy.BundleError, "artifact record"):
                builder.build_bundle(source, self.output)
        with mock.patch.object(layout, "MAX_ARTIFACT_EXPANDED_BYTES", 128):
            with self.assertRaisesRegex(policy.BundleError, "expanded-size"):
                builder.build_bundle(source, self.output)
        with mock.patch.object(layout, "MAX_ARTIFACT_COMPRESSED_BYTES", 1):
            with self.assertRaisesRegex(policy.BundleError, "compressed-size"):
                builder.build_bundle(source, self.output)

    def test_rejects_row_and_array_caps_and_oversized_slug(self):
        source = self.write_jsonl(
            [_dataset(UUID_1), _dataset(UUID_2)], "rows.jsonl"
        )
        with mock.patch.object(policy, "MAX_ROWS", 1):
            with self.assertRaisesRegex(policy.BundleError, "row limit"):
                builder.build_bundle(source, self.output)

        package = _dataset()
        package["keywords"] = ["keyword-%d" % index for index in range(129)]
        source = self.write_jsonl([package], "array-cap.jsonl")
        with self.assertRaisesRegex(policy.BundleError, "keywords exceeds"):
            builder.build_bundle(source, self.output)

        package = _dataset(slug="s" * 257)
        source = self.write_jsonl([package], "slug-cap.jsonl")
        with self.assertRaisesRegex(policy.BundleError, "name exceeds"):
            builder.build_bundle(source, self.output)

    def test_nesting_counts_only_brackets_outside_strings(self):
        value = {"quoted": '"]}}[[[\\' * 100, "next": ["\\", '"']}
        raw = json.dumps(value).encode()
        self.assertEqual(value, codec.strict_json(raw))
        with self.assertRaisesRegex(policy.BundleError, "nesting"):
            codec.strict_json(b"[" * policy.MAX_NESTING + raw)
        with self.assertRaisesRegex(policy.BundleError, "scalar"):
            codec.strict_json(b'{"\\ud800":1}')

    def test_rejects_excessive_json_nesting(self):
        package = _dataset()
        nested = "value"
        for _ in range(policy.MAX_NESTING + 1):
            nested = [nested]
        package["ignored"] = nested
        source = self.write_jsonl([package], "nested.jsonl")
        with self.assertRaisesRegex(policy.BundleError, "nesting"):
            builder.build_bundle(source, self.output)

    def test_rejects_invalid_utf8_and_duplicate_json_keys(self):
        invalid = self.base / "invalid.jsonl"
        invalid.write_bytes(b'{"bad":"\xff"}\n')
        invalid.chmod(0o600)
        with self.assertRaisesRegex(policy.BundleError, "UTF-8"):
            builder.build_bundle(invalid, self.output)

        duplicate = self.base / "duplicate-key.jsonl"
        duplicate.write_bytes(
            ('{"id":"%s","id":"%s"}\n' % (UUID_1, UUID_2)).encode("ascii")
        )
        duplicate.chmod(0o600)
        with self.assertRaisesRegex(
            policy.BundleError, "duplicate JSON object key"
        ):
            builder.build_bundle(duplicate, self.output)

        broken = self.base / "broken.jsonl"
        broken.write_bytes(b'{"id":}\n')
        broken.chmod(0o600)
        with self.assertRaisesRegex(policy.BundleError, "not strict JSON"):
            builder.build_bundle(broken, self.output)

    def test_rejects_surrogates_and_nonfinite_numeric_results(self):
        template = (
            '{"id":"%s","name":"safe","title":%s,"private":false,'
            '"state":"active","type":"dataset","resources":[],"ignored":%s}\n'
        )
        surrogate = self.base / "surrogate.jsonl"
        surrogate.write_bytes(
            (template % (UUID_1, '"\\ud800"', "0")).encode("ascii")
        )
        surrogate.chmod(0o600)
        with self.assertRaisesRegex(policy.BundleError, "Unicode scalar"):
            builder.build_bundle(surrogate, self.output)

        overflow = self.base / "overflow.jsonl"
        overflow.write_bytes(
            (template % (UUID_1, '"safe"', "1e9999")).encode("ascii")
        )
        overflow.chmod(0o600)
        with self.assertRaisesRegex(policy.BundleError, "non-finite JSON"):
            builder.build_bundle(overflow, self.output)

    def test_resource_limit_and_duplicate_ids(self):
        package = _dataset()
        package["resources"] = [
            {"id": "resource-%d" % index, "url": "https://example/%d" % index}
            for index in range(catalog_metadata.MAX_RESOURCES + 1)
        ]
        source = self.write_jsonl([package], "resources.jsonl")
        with self.assertRaisesRegex(policy.BundleError, "resource limit"):
            builder.build_bundle(source, self.output)

        package["resources"].pop()
        package["start_time"] = None
        source = self.write_jsonl([package], "at-limit.jsonl")
        result = builder.build_bundle(source, self.output)
        corpus = self.read_jsonl(
            Path(result["bundle_path"]) / "corpus.v2.jsonl.gz"
        )[0]
        self.assertEqual(
            len(corpus["resources"]), catalog_metadata.MAX_RESOURCES
        )
        self.assertEqual(corpus["temporal"]["status"], "partial")
        self.assertEqual(corpus["temporal"]["end"], package["end_time"])

        package["resources"][-1]["id"] = package["resources"][0]["id"]
        source = self.write_jsonl([package], "duplicate-file.jsonl")
        with self.assertRaisesRegex(policy.BundleError, "duplicate resource"):
            builder.build_bundle(source, self.output)

    def test_rejects_symlink_hardlink_and_writable_input(self):
        source = self.write_jsonl([_dataset()], "source.jsonl")
        symlink = self.base / "source-link.jsonl"
        symlink.symlink_to(source)
        with self.assertRaisesRegex(policy.BundleError, "symlink"):
            builder.build_bundle(symlink, self.output)

        hardlink = self.base / "source-hardlink.jsonl"
        os.link(source, hardlink)
        with self.assertRaisesRegex(policy.BundleError, "hard-linked"):
            builder.build_bundle(source, self.output)
        hardlink.unlink()

        source.chmod(0o666)
        with self.assertRaisesRegex(
            policy.BundleError, "group/world writable"
        ):
            builder.build_bundle(source, self.output)

    def test_rejects_unsafe_output_root_and_redirected_bundle(self):
        source = self.write_jsonl([_dataset()], "source.jsonl")
        unsafe = self.base / "unsafe"
        unsafe.mkdir(mode=0o755)
        unsafe.chmod(0o755)
        with self.assertRaisesRegex(policy.BundleError, "0700"):
            builder.build_bundle(source, unsafe)

        root_link = self.base / "root-link"
        root_link.symlink_to(self.output, target_is_directory=True)
        with self.assertRaisesRegex(policy.BundleError, "symlink"):
            builder.build_bundle(source, root_link)

        nested_source = self.output / "nested-source.jsonl"
        nested_source.write_bytes(source.read_bytes())
        nested_source.chmod(0o600)
        with self.assertRaisesRegex(
            policy.BundleError, "inside the output root"
        ):
            builder.build_bundle(nested_source, self.output)
        nested_source.unlink()

        result = builder.build_bundle(source, self.output)
        redirected_root = self.base / "redirected"
        redirected_root.mkdir(mode=0o700)
        redirected = redirected_root / Path(result["bundle_path"]).name
        redirected.symlink_to(result["bundle_path"], target_is_directory=True)
        with self.assertRaisesRegex(policy.BundleError, "safe directory"):
            builder.build_bundle(source, redirected_root)

    def test_source_leaf_is_opened_relative_to_its_pinned_parent(self):
        source_parent = self.base / "source-parent"
        source_parent.mkdir(mode=0o700)
        source = source_parent / "snapshot.jsonl"
        source.write_bytes(
            json.dumps(
                _dataset(slug="pinned-source"), separators=(",", ":")
            ).encode("utf-8")
            + b"\n"
        )
        source.chmod(0o600)

        redirected_parent = self.base / "redirected-source-parent"
        redirected_parent.mkdir(mode=0o700)
        redirected = redirected_parent / source.name
        redirected.write_bytes(
            json.dumps(
                _dataset(slug="redirected-source"), separators=(",", ":")
            ).encode("utf-8")
            + b"\n"
        )
        redirected.chmod(0o600)
        pinned_parent = self.base / "pinned-source-parent"

        original = storage._open_directory_chain
        swapped = False

        def swap_after_parent_open(path: str, description: str):
            nonlocal swapped
            descriptor = original(path, description)
            if path == str(source_parent) and not swapped:
                source_parent.rename(pinned_parent)
                source_parent.symlink_to(
                    redirected_parent, target_is_directory=True
                )
                swapped = True
            return descriptor

        try:
            with mock.patch.object(
                storage,
                "_open_directory_chain",
                side_effect=swap_after_parent_open,
            ):
                result = builder.build_bundle(source, self.output)
        finally:
            if source_parent.is_symlink():
                source_parent.unlink()
            if pinned_parent.exists():
                pinned_parent.rename(source_parent)

        corpus = self.read_jsonl(
            Path(result["bundle_path"]) / "corpus.v2.jsonl.gz"
        )[0]
        self.assertEqual("pinned-source", corpus["name"])

    def test_output_writes_stay_on_pinned_root_after_ancestor_swap(self):
        source = self.write_jsonl(
            [_dataset(slug="fd-target")], "fd-target.jsonl"
        )
        managed_parent = self.base / "managed-parent"
        managed_parent.mkdir(mode=0o700)
        output = managed_parent / "bundles"
        output.mkdir(mode=0o700)
        redirected_parent = self.base / "redirected-output-parent"
        redirected_parent.mkdir(mode=0o700)
        redirected_output = redirected_parent / "bundles"
        redirected_output.mkdir(mode=0o700)
        pinned_parent = self.base / "pinned-output-parent"

        original = storage._open_output_root

        def swap_after_root_open(path: str):
            descriptor = original(path)
            managed_parent.rename(pinned_parent)
            managed_parent.symlink_to(
                redirected_parent, target_is_directory=True
            )
            return descriptor

        try:
            with mock.patch.object(
                storage,
                "_open_output_root",
                side_effect=swap_after_root_open,
            ):
                result = builder.build_bundle(source, output)
            self.assertFalse(
                any(
                    path.name.startswith("sha256-")
                    for path in redirected_output.iterdir()
                )
            )
            self.assertTrue(
                any(
                    path.name.startswith("sha256-")
                    for path in (pinned_parent / "bundles").iterdir()
                )
            )
        finally:
            if managed_parent.is_symlink():
                managed_parent.unlink()
            if pinned_parent.exists():
                pinned_parent.rename(managed_parent)

        self.assertTrue(Path(result["bundle_path"]).is_dir())

    def test_a_build_cannot_reuse_a_changed_manifest_or_extra_file(self):
        source = self.write_jsonl([_dataset()])
        result = builder.build_bundle(source, self.output)
        bundle = Path(result["bundle_path"])
        bundle.chmod(0o700)
        with self.assertRaises(policy.BundleError):
            builder.build_bundle(source, self.output)
        extra = bundle / "extra"
        extra.touch()
        bundle.chmod(0o500)
        with self.assertRaises(policy.BundleError):
            builder.build_bundle(source, self.output)
        bundle.chmod(0o700)
        extra.unlink()
        bundle.chmod(0o500)
        self._rewrite(bundle / layout.MANIFEST_NAME)
        with self.assertRaises(policy.BundleError):
            builder.build_bundle(source, self.output)

    def test_existing_bundle_is_verified_not_overwritten(self):
        source = self.write_jsonl([_dataset()], "source.jsonl")
        result = builder.build_bundle(source, self.output)
        bundle = Path(result["bundle_path"])
        artifact = bundle / "corpus.v2.jsonl.gz"
        bundle.chmod(0o700)
        artifact.chmod(0o600)
        with artifact.open("ab") as stream:
            stream.write(b"corrupt")
        artifact.chmod(0o400)
        bundle.chmod(0o500)

        with self.assertRaisesRegex(
            policy.BundleError, "artifact does not match"
        ):
            builder.build_bundle(source, self.output)

    def test_context_copy_precedes_ordered_normalization_and_duplicate_error(
        self,
    ):
        from collections.abc import Mapping

        rows = [_dataset(), _dataset(slug="duplicate-id")]
        source = self.write_jsonl(rows, "phase-order.jsonl")
        original_rows = json.dumps(rows, sort_keys=True)
        selected = {UUID_1: []}
        events, retained = [], []
        open_root, open_lock = storage._open_output_root, storage._open_lock
        clean_package = catalog_metadata.clean_package

        class Selection(Mapping):
            def __iter__(self):
                events.append("context-keys")
                return iter(selected)

            def __len__(self):
                return len(selected)

            def __getitem__(self, name: str):
                events.append("context-value")
                return selected[name]

        def records():
            for row in rows:
                events.append("record")
                yield row
            events.append("records-exhausted")

        def normalize_record(
            row: Mapping[str, Any],
            counters: MutableMapping[str, Any],
            **options: Any,
        ):
            events.append("normalize")
            return clean_package(row, counters, **options)

        def root_descriptor(path: str):
            descriptor = open_root(path)
            retained.append(descriptor)
            return descriptor

        def lock_descriptor(descriptor: int):
            lock = open_lock(descriptor)
            retained.append(lock)
            return lock

        with (
            mock.patch.object(
                storage, "_open_output_root", side_effect=root_descriptor
            ),
            mock.patch.object(
                storage, "_open_lock", side_effect=lock_descriptor
            ),
            mock.patch.object(
                builder.snapshot, "load_source", return_value=records()
            ),
            mock.patch.object(
                catalog_metadata,
                "clean_package",
                side_effect=normalize_record,
            ),
            mock.patch.object(storage, "_make_staging_directory") as staged,
            self.assertRaisesRegex(
                policy.BundleError, "duplicate dataset UUID"
            ),
        ):
            builder.build_bundle(
                source, self.output, resource_context=Selection()
            )
        staged.assert_not_called()
        self.assertEqual(
            events,
            [
                "context-keys",
                "context-value",
                "record",
                "normalize",
                "record",
                "normalize",
            ],
        )
        self.assertEqual(selected, {UUID_1: []})
        self.assertEqual(json.dumps(rows, sort_keys=True), original_rows)
        self.assertEqual(len(retained), 2)
        for descriptor in retained:
            with self.assertRaises(OSError) as closed:
                os.fstat(descriptor)
            self.assertEqual(closed.exception.errno, errno.EBADF)

    def test_enrichment_fault_precedes_unknown_context_and_staging(self):
        source = self.write_jsonl([_dataset()], "enrichment-order.jsonl")
        selected = {UUID_1: [], RESOURCE_UUID: []}
        events, retained = [], []
        failure = ValueError("synthetic enrichment failure")
        clean_package = catalog_metadata.clean_package
        open_root, open_lock = storage._open_output_root, storage._open_lock

        def normalize_record(
            row: Mapping[str, Any],
            counters: MutableMapping[str, Any],
            **options: Any,
        ):
            events.append("normalize")
            return clean_package(row, counters, **options)

        def enrich(
            corpus: dict[str, Any],
            context: Sequence[Mapping[str, Any]],
            counters: MutableMapping[str, Any],
            *,
            sealed: bool,
        ):
            events.append("enrich")
            self.assertIs(context, selected[UUID_1])
            self.assertFalse(sealed)
            raise failure

        def root_descriptor(path: str):
            descriptor = open_root(path)
            retained.append(descriptor)
            return descriptor

        def lock_descriptor(descriptor: int):
            lock = open_lock(descriptor)
            retained.append(lock)
            return lock

        with (
            mock.patch.object(
                storage, "_open_output_root", side_effect=root_descriptor
            ),
            mock.patch.object(
                storage, "_open_lock", side_effect=lock_descriptor
            ),
            mock.patch.object(
                catalog_metadata,
                "clean_package",
                side_effect=normalize_record,
            ),
            mock.patch.object(
                builder.normalize, "resource_enrichment", side_effect=enrich
            ),
            mock.patch.object(storage, "_make_staging_directory") as staged,
            self.assertRaises(ValueError) as raised,
        ):
            builder.build_bundle(
                source, self.output, resource_context=selected
            )
        self.assertIs(raised.exception, failure)
        self.assertEqual(events, ["normalize", "enrich"])
        self.assertEqual(selected, {UUID_1: [], RESOURCE_UUID: []})
        staged.assert_not_called()
        self.assertEqual(len(retained), 2)
        for descriptor in retained:
            with self.assertRaises(OSError) as closed:
                os.fstat(descriptor)
            self.assertEqual(closed.exception.errno, errno.EBADF)

    def test_text_phase_preserves_counters_and_exception_boundaries(self):
        counters = {}
        value = " <b>２０２４</b>&nbsp;Ａ\u202e	B "
        cleaned = catalog_metadata._clean_text(
            value, "title", counters, "title"
        )
        self.assertEqual(cleaned, "2024 A B")
        self.assertEqual(
            list(counters.items()),
            [
                ("html_fields_cleaned", 1),
                ("control_characters_removed", 1),
                ("bidi_characters_removed", 1),
                ("normalized_fields", 1),
            ],
        )

        with mock.patch.object(catalog_metadata, "_TextExtractor") as parser:
            self.assertEqual(
                "plain text",
                catalog_metadata._clean_text(
                    "plain  text", "title", {}, "title"
                ),
            )
            parser.assert_not_called()

        for title, expected in (
            ("＜script＞alert(1)＜/script＞ Rain", "Rain"),
            ("&amp;lt;b&amp;gt; Rain", "<b> Rain"),
        ):
            with self.subTest(title=title):
                self.assertEqual(
                    catalog_metadata._clean_text(title, "title", {}, "title"),
                    expected,
                )

        parser_failure = RuntimeError("synthetic parser close failure")
        counters = {}
        with (
            mock.patch.object(
                catalog_metadata._TextExtractor,
                "close",
                side_effect=parser_failure,
            ),
            self.assertRaisesRegex(
                policy.BundleError, "title contains malformed HTML"
            ) as raised,
        ):
            catalog_metadata._clean_text(
                "<b>plain</b>", "title", counters, "title"
            )
        self.assertIs(raised.exception.__cause__, parser_failure)
        self.assertEqual(counters, {})

        counter_failure = ValueError("synthetic Unicode counter failure")
        with (
            mock.patch.object(
                catalog_metadata, "_increment", side_effect=counter_failure
            ),
            self.assertRaises(ValueError) as raised,
        ):
            catalog_metadata._clean_text("\u202e", "title", {}, "title")
        self.assertIs(raised.exception, counter_failure)

    def test_dataset_identity_precedes_late_fields_and_preserves_years(self):
        package = _dataset()
        package.update(private=True, id="not-a-uuid", resources={})
        counters = {}
        with (
            mock.patch.object(catalog_metadata.uuid, "UUID") as parse,
            self.assertRaisesRegex(policy.BundleError, "private=false"),
        ):
            catalog_metadata.normalize_package(package, counters)
        parse.assert_not_called()
        self.assertEqual(counters, {})

        package = _dataset()
        package.update(
            name="<b>２０２４-data</b>", resources={}, organization=False
        )
        counters = {}
        with self.assertRaisesRegex(
            policy.BundleError, "resources must be an array"
        ):
            catalog_metadata.normalize_package(package, counters)
        self.assertEqual(
            list(counters.items()),
            [("html_fields_cleaned", 1), ("normalized_fields", 1)],
        )

        package = _dataset()
        package.update(
            start_time="２０２０",
            end_time="２０２４",
            created_time="2021",
            metadata_created="2001",
            metadata_modified="2025",
        )
        before = json.dumps(package, sort_keys=True)
        _, _, corpus = catalog_metadata.normalize_package(package, {})
        self.assertEqual(
            corpus["temporal"],
            {
                "status": "complete",
                "start": "2020",
                "end": "2024",
                "created": "2021",
            },
        )
        self.assertEqual(corpus["metadata_created"], "2001")
        self.assertEqual(corpus["metadata_modified"], "2025")
        self.assertEqual(json.dumps(package, sort_keys=True), before)

    def test_enrichment_entry_projection_precedes_validation_and_binding(
        self,
    ):
        normalize = builder.normalize
        package = _dataset()
        package["resources"][0]["id"] = RESOURCE_UUID
        package["resources"].append(
            {**package["resources"][0], "id": UUID_2, "name": "second.csv"}
        )
        _, _, corpus = catalog_metadata.normalize_package(package, {})
        entries = [
            _resource_enrichment(columns=["Ｂ", "A"]),
            _resource_enrichment(resource_id=UUID_2),
        ]
        before = json.dumps(entries, sort_keys=True)
        cleaned = normalize.resource_enrichment(corpus, entries, {})
        self.assertEqual(
            [entry["context"]["resource_id"] for entry in cleaned],
            [UUID_2, RESOURCE_UUID],
        )
        self.assertEqual(cleaned[1]["context"]["columns"], ["B", "A"])
        self.assertEqual(
            cleaned[1]["profile_sha256"], entries[0]["profile_sha256"]
        )
        self.assertIsNot(cleaned[1], entries[0])
        self.assertIsNot(cleaned[1]["context"], entries[0]["context"])
        self.assertIsNot(
            cleaned[1]["context"]["columns"],
            entries[0]["context"]["columns"],
        )
        self.assertEqual(json.dumps(entries, sort_keys=True), before)

        malformed = _resource_enrichment(resource_id=UUID_1)
        malformed["truncated"] = 1
        malformed["unexpected"] = "must reach closed validation"
        del malformed["context"]["columns"]
        before = json.dumps(malformed, sort_keys=True)
        validate = normalize.provenance.validate_enrichment_resources
        with (
            mock.patch.object(
                normalize.provenance,
                "validate_enrichment_resources",
                wraps=validate,
            ) as checked,
            self.assertRaisesRegex(
                policy.BundleError, "resource enrichment is invalid:"
            ) as raised,
        ):
            normalize.resource_enrichment(corpus, [malformed], {})
        self.assertIsInstance(raised.exception.__cause__, ValueError)
        checked.assert_called_once()
        forwarded = checked.call_args.args[0][0]
        self.assertIs(type(forwarded["truncated"]), int)
        self.assertNotIn("columns", forwarded["context"])
        self.assertEqual(
            forwarded["unexpected"], "must reach closed validation"
        )
        self.assertEqual(json.dumps(malformed, sort_keys=True), before)

    def test_csv_provenance_must_match_the_file_and_the_public_layout(self):
        entry = _resource_enrichment()
        facts = {
            "encoding": "utf-8",
            "separator": ",",
            "header_line": 1,
            "column_count": 2,
            "certain": False,
        }
        entry["context"]["csv_layout"] = {**facts, "positions": [1, 2]}
        entry["csv_read"] = {**facts, "input_sha256": entry["content_sha256"]}
        checked = normalize.provenance.validate_enrichment_resources([entry])
        self.assertEqual([entry], checked)
        for field, value in (("input_sha256", "d" * 64), ("header_line", 2)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                entry["csv_read"][field] = value
                normalize.provenance.validate_enrichment_resources([entry])
            entry["csv_read"] = checked[0]["csv_read"].copy()

    def test_shortened_columns_keep_their_own_bracketed_endings(self):
        columns = [
            "失業人數" + "甲" * 128 + "（千人）",
            "失業率（%）",
            "Flow " + "a" * 128 + " (m3/s)",
            "Depth " + "b" * 128 + " [cm]",
            "Station " + "c" * 128 + " (unclosed",
        ]
        info = normalize.resource_profile_content(
            "CSV", name="sample", columns=columns, text="", counters={}
        )
        people, rate, flow, depth, station = info["columns"]
        self.assertTrue(info["truncated"])
        self.assertEqual([1, 2, 3, 4, 5], info["positions"])
        self.assertEqual("失業率(%)", rate)
        self.assertTrue(people.endswith("...[truncated](千人)"))
        self.assertTrue(flow.endswith("...[truncated] (m3/s)"))
        self.assertTrue(depth.endswith("...[truncated] [cm]"))
        self.assertTrue(station.endswith("...[truncated]"))
        self.assertTrue(
            all(len(name) == 128 for name in info["columns"] if name != rate)
        )

    def test_column_limits_keep_the_far_edge_and_original_positions(self):
        names = ["x" * 128] * 34 + ["", "east", "north", "height"]
        info = normalize.resource_profile_content(
            "CSV", name="water", columns=names, text="", counters={}
        )
        self.assertEqual(names[-3:], info["columns"][-3:])
        self.assertEqual([36, 37, 38], info["positions"][-3:])
        self.assertEqual(len(info["columns"]), len(info["positions"]))
        self.assertTrue(info["truncated"])
        self.assertLessEqual(sum(map(len, info["columns"])), 2048)
        self.assertEqual(" ".join(info["columns"]), info["index_text"])

    def test_a_profile_must_describe_a_supported_file_and_list_its_columns(
        self,
    ):
        for kind, columns in (("ZIP", []), ("CSV", "station")):
            with self.assertRaises(policy.BundleError):
                normalize.resource_profile_content(
                    kind,
                    name="water",
                    columns=columns,
                    text="data",
                    counters={},
                )
        info = normalize.resource_profile_content(
            "CSV", name="water", columns=["x" * 128] * 16, text="", counters={}
        )
        self.assertFalse(info["truncated"])

    def test_a_whole_word_at_the_work_limit_is_kept(self):
        with mock.patch.object(normalize, "_MAX_JOIN_CHARS", 5):
            self.assertEqual(
                "river",
                normalize._bounded_join(["river"], "title", {}, "clipped"),
            )

    def test_sealed_columns_keep_their_literal_text_on_the_next_build(self):
        package = _dataset()
        resources = package["resources"]
        resources[0]["id"] = UUID_1
        for key in (UUID_2, RESOURCE_UUID):
            resources.append({**resources[0], "id": key})
        _, _, corpus = catalog_metadata.normalize_package(package, {})
        entries = [
            _resource_enrichment(resource_id=key, columns=["&amp;", "水 位"])
            for key in (UUID_1, UUID_2, RESOURCE_UUID)
        ]
        checked = normalize.resource_enrichment(
            corpus, entries, {}, sealed=True
        )
        self.assertEqual("&amp; 水位", checked[0]["index_text"])
        with self.assertRaises(policy.BundleError):
            normalize.resource_enrichment(corpus, {}, {})
        with self.assertRaises(policy.BundleError):
            normalize.resource_enrichment(corpus, [{"context": None}], {})
        del entries[0]["truncated"]
        with self.assertRaises(policy.BundleError):
            normalize.resource_enrichment(corpus, entries, {})

    def test_control_removal_preserves_unicode_normalization(self):
        import unicodedata

        cases = (
            ("e\u200b\u0301", "é", "control_characters_removed"),
            ("e\x00\u0301", "é", "control_characters_removed"),
            ("e\u202e\u0301", "é", "bidi_characters_removed"),
            ("e&#8203;&#769;", "é", "control_characters_removed"),
            ("\u1100\u200b\u1161", "가", "control_characters_removed"),
        )
        for value, expected, counter in cases:
            with self.subTest(value=value):
                counters = {}
                cleaned = catalog_metadata._clean_text(
                    value, "title", counters, "synthetic title"
                )
                self.assertEqual(
                    unicodedata.normalize("NFKC", cleaned), cleaned
                )
                self.assertEqual(cleaned, expected)
                self.assertEqual(counters[counter], 1)
                self.assertEqual(counters["normalized_fields"], 1)
                self.assertEqual(
                    catalog_metadata._clean_text(
                        cleaned, "title", {}, "synthetic title"
                    ),
                    cleaned,
                )

    def test_final_unicode_normalization_precedes_character_limits(self):
        limit = catalog_metadata.STRING_LIMITS["resource_context_name"]
        marker = "...[truncated]"
        for count in (limit, limit + 1):
            with self.subTest(count=count):
                counters = {}
                cleaned = catalog_metadata._clean_text(
                    "e\u200b\u0301" * count,
                    "resource_context_name",
                    counters,
                    "synthetic resource name",
                )
                expected = "é" * count
                if count > limit:
                    expected = expected[: limit - len(marker)] + marker
                self.assertEqual(cleaned, expected)
                self.assertEqual(
                    counters.get("truncated_fields", 0), int(count > limit)
                )
                self.assertEqual(counters["control_characters_removed"], count)
        counters = {}
        self.assertEqual(
            catalog_metadata._clean_text(
                "e\n\u0301", "title", counters, "synthetic title"
            ),
            "e \u0301",
        )
        self.assertEqual(
            counters,
            {"control_characters_removed": 1, "normalized_fields": 1},
        )


class TitleCoverageTests(unittest.TestCase):
    """Titles name periods in ROC years; anything uncertain names none."""

    def coverage(self, title: str, modified: str = "2026-06-01T00:00:00"):
        found = title_coverage(title, modified)
        return None if found is None else (found["start"], found["end"])

    def test_file_ranges_include_the_interior_but_separate_years_do_not(self):
        for join in ("-", "~", "至"):
            with self.subTest(join=join):
                periods = filename_periods([f"2015{join}2020.csv"], "2024")
                self.assertIn((2015, 2020), periods)
        for names in (["2015.csv", "2020.csv"], ["2015_2020.csv"]):
            self.assertEqual(
                {(2015, 2015), (2020, 2020)}, filename_periods(names, "2024")
            )

    def test_other_catalogs_keep_the_precision_of_four_digit_dates(self):
        with mock.patch("depositarai.catalog.coverage.SITE") as site:
            site.address = "https://open.example.org"
            for title, expected in (
                ("2022 - River levels", ("2022", "2022")),
                ("Counts 1980-2017", ("1980", "2017")),
                ("River levels (2023-04)", ("2023-04", "2023-04")),
                ("2024年2月29日", ("2024-02-29", "2024-02-29")),
                ("昭和49年12月1日", None),
                ("Survey 2021-22", None),
                ("Survey 2019 and 2021", None),
                ("Survey 2021-02-29", None),
                ("Survey 2024-2020", None),
                ("Station A2020", None),
                ("Station 12-2020", None),
                ("Station 2020-12-A", None),
                ("Price index (2015 = 100)", None),
                ("Survey map 1:2000", None),
                ("Survey map 1: 2000", None),
                ("Survey map 1 : 2000", None),
                ("Survey map 1 :2000", None),
                ("Survey map 1 : 2000 (2022)", ("2022", "2022")),
                ("Water levels (2015-03-04)", ("2015-03-04", "2015-03-04")),
            ):
                with self.subTest(title=title):
                    self.assertEqual(expected, self.coverage(title))

    def test_fiscal_years_ranges_and_months(self):
        for title, expected in (
            # Fiscal and bare years.
            ("111年度應急工程", ("2022", "2022")),
            ("110 年度臺中市石岡區情人木橋整理工程", ("2021", "2021")),
            ("113年-茅埔圳幹線等強化工程", ("2024", "2024")),
            ("秀姑巒溪流域調適推動計畫Q2(114年)", ("2025", "2025")),
            ("竹子門排水護岸新建應急工程(112年提報)", ("2023", "2023")),
            ("113年前瞻基礎建設計畫", ("2024", "2024")),
            # Ranges.
            ("高雄市生態檢核工作計畫(108~109年度)", ("2019", "2020")),
            ("104-111年生活圈交通建設計畫", ("2015", "2022")),
            ("新竹市110~111 年度生態檢核", ("2021", "2022")),
            ("108年度至109年度成果", ("2019", "2020")),
            ("98-99年度水質監測", ("2009", "2010")),
            # Months and days.
            ("鳥類監測工作-114年5月", ("2025-05", "2025-05")),
            ("臺中市113年01月份交通事故資料", ("2024-01", "2024-01")),
            ("民國110年1月14日地方說明會", ("2021-01-14", "2021-01-14")),
            ("113年12月~114年1月鳥類調查", ("2024-12", "2025-01")),
            # Several months name only their year.
            ("111年5月及6月豪雨災害復建工程", ("2022", "2022")),
            # Agreeing mentions merge; a coarser one widens the period.
            ("計畫(108~109年度) 教育訓練-109年金蘋果獎", ("2019", "2020")),
            ("114年度鳥類監測-114年5月", ("2025", "2025")),
            ("100年來最大豪雨：113年度災後調查", ("2024", "2024")),
        ):
            with self.subTest(title=title):
                self.assertEqual(self.coverage(title), expected)

    def test_western_years_must_agree(self):
        for title, expected in (
            ("2023年(112年度)水質成果", ("2023", "2023")),
            ("西元2019年(民國108年)調查", ("2019", "2019")),
            ("(108~109年度)2020年報", ("2019", "2020")),
            ("112年度成果(2024年版)", None),
            ("2022年至113年度", None),
            # Years before 1950 or after the next year are not checked.
            ("1911年市街改正圖與110年度調查", ("2021", "2021")),
            ("110年度淨零路徑(2050)", ("2021", "2021")),
        ):
            with self.subTest(title=title):
                self.assertEqual(self.coverage(title), expected)

    def test_counts_distances_and_codes_name_no_period(self):
        for title in (
            "百年老街",
            "100年來首度清淤",
            "100 年來的變遷",
            "23年來首度清淤",
            "甘為霖在臺長達47年傳教",
            "建校100年紀念",
            "100年老店",
            "120年歷史建築",
            "民國70年代農村",
            "USR計畫108年下學期成果",
            "108年下學期成果",
            "(施工階段114年)陽明山排水改善工程",
            "竹子門排水1K+450~1K+550護岸",
            "台21線120k~140k邊坡",
            "南港溪堤防(斷面13~14)整建工程",
            "第4、5次一般災害",
            "計畫編號110-2621-M-001",
            "60-80年老樹調查",
            "第110年",
            "2023年鳥類調查",
            "Dataset One",
        ):
            with self.subTest(title=title):
                self.assertIsNone(self.coverage(title))

    def test_implausible_or_disjoint_years_name_no_period(self):
        for title in (
            # After the year following the last metadata change.
            "116年度疏濬作業",
            "120年淨零目標",
            # Before 1950, or the month or day does not exist.
            "民國30年地籍圖",
            "114年13月調查",
            "114年2月30日說明會",
            # A range must ascend.
            "111-110年度",
            "110-110年度",
            # Years with a gap are not one period.
            "107年與110年比較",
        ):
            with self.subTest(title=title):
                self.assertIsNone(self.coverage(title, "2025-06-01"))
        self.assertEqual(
            self.coverage("116年度疏濬作業", "2026-01-01"), ("2027", "2027")
        )

    def test_modification_year_bounds_and_text_are_required(self):
        for modified in (None, "unknown", "20250601"):
            with self.subTest(modified=modified):
                self.assertIsNone(title_coverage("111年度應急工程", modified))
        with self.assertRaises(BundleError):
            title_coverage(None, "2025-06-01")


class InferredRegionTests(unittest.TestCase):
    def test_unambiguous_places_and_explicit_parent_pins(self):
        cases = (
            ("司馬庫斯聯絡道", "", "新竹縣", "尖石鄉", "title"),
            ("七股潟湖牡蠣養殖", "", "臺南市", "七股區", "title"),
            ("台北市大安區調查", "", "臺北市", "大安區", "title"),
            ("新竹市東區水質調查", "", "新竹市", "東區", "title"),
            ("新北市紅毛城古蹟", "", "新北市", "淡水區", "title"),
            ("土城區植群調查", "", "新北市", "土城區", "title"),
            (
                "年度報告",
                "附錄載明本工程位於司馬庫斯。",
                "新竹縣",
                "尖石鄉",
                "notes",
            ),
            ("水質調查", "採樣地點：日月潭。", "南投縣", "魚池鄉", "notes"),
            (
                "水質調查",
                "承包商位於淡水區；施作範圍：新竹市 東區。",
                "新竹市",
                "東區",
                "notes",
            ),
        )
        for title, notes, county, town, source in cases:
            with self.subTest(title=title, notes=notes):
                (region,) = regions.infer_regions(title, notes)
                self.assertEqual(
                    (county, town, source),
                    (region["county"], region["town"], region["source"]),
                )

    def test_ambiguous_or_incidental_regions_are_skipped(self):
        cases = (
            ("中正區調查", ""),
            ("東區調查", ""),
            ("大安區調查", ""),
            ("中正區調查", "主管機關：臺北市"),
            ("嘉義縣東區調查", ""),
            ("紅毛城古蹟調查", ""),
            ("二重疏洪道左岸加高工程", ""),
            ("司馬庫斯及七股潟湖調查", ""),
            ("嘉義縣水質調查", "採樣地點：日月潭"),
            ("成果報告", "本文引用司馬庫斯聯絡道路報告"),
            ("成果報告", "位於沿線各地，另引用司馬庫斯聯絡道路報告"),
            ("工程成果報告", "包商公司位於阿里山鄉"),
            ("工程成果報告", "承包商聯絡地址：鹿港鎮範例路"),
            ("承辦單位：淡水區公所", ""),
            ("承包商地址：淡水區範例路 1 號", ""),
            ("成立新社區的政策", ""),
            ("https://example.test/淡水區", ""),
        )
        for title, notes in cases:
            with self.subTest(title=title, notes=notes):
                self.assertEqual([], regions.infer_regions(title, notes))


class AreaMembershipTests(unittest.TestCase):
    def test_datong_point_keeps_its_full_resolution_membership(self):
        point = {"type": "Point", "coordinates": [121.426167, 24.3816479]}
        extent, invalid = spatial.dataset_extent(point, ())
        self.assertFalse(invalid)
        self.assertIn("10002110", extent["codes"])

    def test_membership_command_requires_the_complete_snapshot(self):
        from scripts.data import check_area_membership

        for geometries, lost, options, message in (
            (700, 0, [], "^0$"),
            (699, 0, [], "Expected 700 geometries"),
            (699, 0, ["--geometries", "699"], "^0$"),
            (700, 1, [], "lose memberships"),
        ):
            with (
                self.subTest(geometries=geometries, options=options),
                mock.patch.object(
                    check_area_membership,
                    "compare_memberships",
                    return_value={"geometries": geometries, "lost": lost},
                ),
                mock.patch.object(
                    sys, "argv", ["check", "snapshot", "towns", *options]
                ),
                mock.patch("builtins.print"),
            ):
                self.assertRegex(str(check_area_membership.main()), message)

    def test_membership_comparison_counts_budget_fallbacks_separately(self):
        from scripts.data import check_area_membership

        point = {"type": "Point", "coordinates": [121.30, 24.57]}
        line = {
            "type": "LineString",
            "coordinates": [[121.28, 24.55], [121.31, 24.59]],
        }
        packages = [
            {"spatial": point},
            {
                "spatial": line,
                "x_min": 121.28,
                "y_min": 24.55,
                "x_max": 121.31,
                "y_max": 24.59,
            },
            {"spatial": line},
        ]
        budget, _ = spatial.publisher_work(point)
        full_memberships = mock.Mock(return_value={"10004120"})
        with (
            tempfile.TemporaryDirectory() as temp,
            mock.patch.object(geometry, "GEOMETRY_WORK_BUDGET", budget),
            mock.patch.object(
                check_area_membership,
                "_full_boundary_memberships",
                return_value=full_memberships,
            ),
        ):
            snapshot = Path(temp) / "snapshot.jsonl"
            snapshot.write_text(
                "".join(json.dumps(package) + "\n" for package in packages),
                encoding="utf-8",
            )
            self.assertEqual(line, geometry.publisher_shape(line))
            counts = check_area_membership.compare_memberships(
                snapshot, Path("town.zip")
            )

        full_memberships.assert_called_once_with(point)
        self.assertEqual(
            {
                "geometries": 1,
                "full_memberships": 1,
                "lost": 0,
                "extra": 0,
                "budget_fallbacks": 2,
            },
            counts,
        )


if __name__ == "__main__":
    unittest.main()
