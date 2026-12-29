"""Check how inferred places reach the corpus and the search index."""

import gzip
import unittest
from collections.abc import (
    Callable,
    Mapping,
    MutableMapping,
)
from pathlib import Path
from typing import Any
from unittest import mock

from depositarai.catalog import metadata as catalog_metadata
from depositarai.catalog import regions
from depositarai.catalog.build import (
    builder,
    normalize,
)
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import BundleError
from depositarai.catalog.layout import DOCUMENTS_NAME
from tests.support.catalog_bundle import UUID_1, BundleFixture, _dataset


class CatalogBundleTests(BundleFixture):
    def test_inferred_regions_only_change_derived_corpus_and_search_text(self):
        dataset = _dataset()
        dataset["title"] = "司馬庫斯聯絡道路調查"
        dataset["notes"] = "本工程位於日月潭。"
        dataset["organization"]["title"] = "臺北市大安區範例研究室"
        source = self.write_jsonl([dataset])
        result = builder.build_bundle(source, self.output)
        with mock.patch.object(regions, "infer_regions", return_value=[]):
            legacy = builder.build_bundle(source, self.output)
            comparable = self.load_built(legacy)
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
        loaded = self.load_built(result)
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
                    self.load_built(result)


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
            ("大社區調查", ""),
            ("https://example.test/淡水區", ""),
        )
        for title, notes in cases:
            with self.subTest(title=title, notes=notes):
                self.assertEqual([], regions.infer_regions(title, notes))

    def test_a_county_name_settles_which_town_is_meant(self):
        for place, codes in (
            ("台北大安區", ("63000030",)),
            ("Taipei大安區", ("63000030",)),
            # Hsinchu is a city and a county.
            ("Hsinchu東區", ()),
            ("新竹", ("10004", "10018")),
        ):
            with self.subTest(place=place):
                self.assertEqual(codes, regions.lookup_query_place(place))

    def test_only_localities_with_several_entries_are_shared(self):
        names = set(regions.shared_place_names())
        self.assertIn("一甲里", names)
        # One is a town, the other stands in the gazetteer once.
        self.assertTrue(names.isdisjoint({"東區", "新竹圍仔"}))

    def test_a_landmark_counts_less_than_the_place_in_the_description(self):
        there = "採樣地點：臺南市龍崎區。"
        for title, notes, towns in (
            ("夢幻湖水質調查", there, ["龍崎區"]),
            ("夢幻湖及青年公園", there, ["龍崎區"]),
            ("夢幻湖水質調查", "", ["北投區"]),
            ("夢幻湖水質調查", "採樣地點：臺北市北投區。", ["北投區"]),
            ("夢幻湖水質調查", "採樣地點：北投區及淡水區。", ["北投區"]),
            # Only a clause about the location counts.
            ("夢幻湖水質調查", "另有臺南市龍崎區的報告。", ["北投區"]),
            # The title says more than the name of the lake.
            ("臺北市北投區夢幻湖", there, ["北投區"]),
            ("夢幻湖及大安區", there, ["北投區"]),
            ("司馬庫斯調查", there, ["尖石鄉"]),
            ("臺北市夢幻湖", there, []),
            ("臺北市及臺南市夢幻湖", there, []),
            ("夢幻湖", there + "採樣地點：臺北市。", []),
        ):
            with self.subTest(title=title, notes=notes):
                found = regions.infer_regions(title, notes)
                self.assertEqual(towns, [row["town"] for row in found])
        [old] = regions.infer_regions(
            "夢幻湖水質調查", there, doubt_landmarks=False
        )
        self.assertEqual("北投區", old["town"])
        [same] = regions.infer_regions("夢幻湖", "採樣地點：北投區。")
        self.assertEqual("title", same["source"])

        # A new record without a recipe number uses the latest rule.
        row = dict(_dataset(), title="夢幻湖", notes=there)
        _, _, corpus = catalog_metadata.normalize_package(row, {})
        [place] = corpus["inferred_regions"]
        self.assertEqual("龍崎區", place["town"])
