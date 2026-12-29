"""Check which periods file names and titles add to declared coverage."""

import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from depositarai.catalog.build import (
    builder,
)
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.coverage import (
    file_years,
    filename_periods,
    title_coverage,
)
from depositarai.catalog.errors import BundleError
from depositarai.conditions import index_fields
from depositarai.conditions.predicates import condition_fields
from tests.support.catalog_bundle import (
    UUID_1,
    UUID_2,
    BundleFixture,
    _dataset,
)


class CatalogBundleTests(BundleFixture):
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
        for names in (
            ["2015.csv", "2020.csv"],
            ["2015_2020.csv"],
            # An index names its base year too.
            ["2015=100 2015-2020.csv"],
            ["2015-2020 2015=100.csv"],
        ):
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
            ("114年1月1日與114年1月", ("2025-01", "2025-01")),
            ("114年5月31日與114年5月", ("2025-05", "2025-05")),
            ("110年5月來水量", ("2021-05", "2021-05")),
            ("108~109年度來水量", ("2019", "2020")),
            ("110至99年及111年度", ("2022", "2022")),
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
