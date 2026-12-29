"""Check how the bundle derives and verifies county and language evidence."""

from collections.abc import (
    Callable,
    Mapping,
    MutableMapping,
)
from typing import Any
from unittest import mock

from depositarai.catalog import metadata as catalog_metadata
from depositarai.catalog import regions, spatial
from depositarai.catalog.build import (
    builder,
)
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import BundleError
from depositarai.catalog.language import infer_language
from depositarai.conditions.predicates import condition_fields
from depositarai.conditions.query import classify_parts
from tests.support.catalog_bundle import UUID_1, BundleFixture, _dataset


class CatalogBundleTests(BundleFixture):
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

    def test_one_english_passage_makes_a_chinese_text_ambiguous(self):
        han = "河川水位逐月紀錄" * 25
        english = "water is in the river and two lakes"
        self.assertEqual("zho", infer_language(han, "", ()))
        self.assertIsNone(infer_language(han, english, ()))
        self.assertIsNone(infer_language(english, han, ()))

    def test_resource_acronyms_and_short_han_do_not_infer_language(self):
        for title, labels in (
            ("GIS API", ["UAV GPS DEM", "CSV PNG PDF"]),
            ("調査報告", ["調査報告 01", "調査報告 02"]),
            (
                "water is in the river and lakes",
                ["Water is in the river and lakes"],
            ),
            ("water", ["is in the river and lakes"] * 2),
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
