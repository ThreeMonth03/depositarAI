import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from hypothesis import example, given
from hypothesis import strategies as st

from depositarai.api.retrieval import index
from depositarai.api.retrieval import metadata as presentation_metadata
from depositarai.api.retrieval.metadata import (
    DISPLAY_STRING_LIMITS,
    _display_text,
    card_coverage,
    card_presentation,
    file_matches_period,
    licence_line,
    validate_card_presentation,
)
from depositarai.api.retrieval.results import catalog_card
from depositarai.api.shared.catalog import catalog_display_metadata
from depositarai.api.shared.config import Settings
from depositarai.catalog import presentation
from depositarai.catalog.licences import card_licence
from depositarai.catalog.metadata import STRING_LIMITS
from depositarai.catalog.presentation import repeated_descriptions
from depositarai.conditions.predicates import condition_fields, date_bounds
from depositarai.conditions.query import classify_parts
from depositarai.website_backend.public_models import PublicCardPresentation
from tests.support.dataset_fixtures import (
    IDS,
    condition_document,
    csv_context,
    formats,
    result,
)
from tests.support.sealed_catalog_fixture import SealedCatalogFixture, _record


def test_display_limits_match_catalog_normalization():
    assert {
        field: STRING_LIMITS[field] for field in DISPLAY_STRING_LIMITS
    } == DISPLAY_STRING_LIMITS


def test_repetition_counts_unrelated_datasets_once_per_publisher():
    rows = []
    for number, title in enumerate(
        ["River salinity", "Bird counts", "Bus routes", "Soil pH"]
    ):
        row = _record(number, f"d-{number}")
        row.update(title=title, notes="")
        if number == 3:
            row["organization"]["id"] = "other"
        file = row["resources"][0]
        file.update(description="下載本資料集")
        row["resources"].append(
            dict(file, id=f"copy-{number}", description="下載本資料集。")
        )
        if number == 0:
            row["resources"].append(
                dict(file, id="local", description="河口逐日鹽度")
            )
        rows.append(row)
    built = SealedCatalogFixture(rows)
    try:
        display = catalog_display_metadata(built.path, built.manifest_sha256)
        texts = []
        for document in built.bundle.documents:
            card = card_presentation(
                document,
                display[document["dataset_id"]],
                {"status": "absent", "start": None, "end": None},
            )
            texts.append(
                [f["text"] for f in card.get("file_descriptions", [])]
            )
        assert texts == [["河口逐日鹽度"], [], [], ["下載本資料集。"]]
    finally:
        built.close()


def _marks(titles):
    rows = [
        {
            "dataset_id": f"d-{index:04d}",
            "organization": {"id": "lab"},
            "title": title,
            "resources": [{"description": "Download the report"}],
        }
        for index, title in enumerate(titles)
    ]
    return set(repeated_descriptions(rows, 6))


def test_a_shared_subject_needs_at_most_one_intersection_per_title():
    class Terms(frozenset):
        comparisons = 0

        def __and__(self, other):
            Terms.comparisons += 1
            return super().__and__(other)

    titles = [f"River salinity station site{i}" for i in range(100)]
    with patch.object(presentation, "frozenset", Terms, create=True):
        assert not _marks(titles)
    assert Terms.comparisons <= len(titles)
    assert len(_marks([*titles, "Bird counts", "Bus routes"])) == 102


def test_coverage_does_not_project_file_formats():
    row = condition_document("2020", "2021", formats=["CSV", "PDF"])
    with patch(
        "depositarai.conditions.predicates._project_formats",
        return_value={},
    ) as files:
        assert card_coverage(row)["start"] == "2020"
    files.assert_not_called()


def test_a_combined_title_cannot_unmark_183_editions():
    subjects = ["River salinity", "Bird counts", "Bus routes"]
    titles = [
        f"{subject} {year}"
        for year in range(1960, 2021)
        for subject in subjects
    ]
    assert len(_marks(titles)) == 183
    combined = " ".join(subjects)
    assert len(_marks([combined, *titles])) == 184
    assert len(_marks([*titles, combined])) == 184


_title = st.sets(
    st.sampled_from(["river", "bird", "bus", "soil", "rain", "lake"]),
    min_size=1,
).map(" ".join)


@given(st.lists(_title, max_size=12), _title)
@example(["river", "bird", "bus"], "river bird bus")
def test_an_added_title_preserves_every_existing_mark(titles, added):
    before = _marks(titles)
    after = _marks([added, *titles])
    assert len(after) == len(_marks([*titles, added]))
    assert len(after) == len(_marks([*reversed(titles), added]))
    # The inserted record takes d-0000. Count changes on the old IDs.
    changed = sum(
        (f"d-{index:04d}" in before) != (f"d-{index + 1:04d}" in after)
        for index in range(len(titles))
    )
    assert changed == (len(titles) if after and not before else 0)
    if before:
        assert len(after) == len(before) + 1


def test_the_third_subject_can_mark_a_whole_series():
    titles = ["River salinity"] * 182 + ["Bird counts"]
    assert not _marks(titles)
    assert len(_marks([*titles, "Bus routes"])) == 184


def test_a_series_of_editions_can_repeat_its_description():
    rows = []
    for number in range(3):
        row = _record(number, f"river-{number}")
        row.update(title=f"River salinity {2020 + number}", notes="")
        row["resources"][0]["description"] = "Daily estuary salinity"
        rows.append(row)
    built = SealedCatalogFixture(rows)
    try:
        display = catalog_display_metadata(built.path, built.manifest_sha256)
        assert all(
            not row["repeated_descriptions"] for row in display.values()
        )
    finally:
        built.close()


def test_a_card_and_the_filter_see_the_same_licence():
    rows = (
        ("cc-by", "Creative Commons Attribution", True),
        ("cc-by", "CC BY 4.0", True),
        ("cc-by-sa", "CC BY-SA 3.0", True),
        ("cc-by", "CC-BY 4.0", True),
        ("cc-by", "cc-by 2.01 International", True),
        ("cc-by", "CC-BY 4x0", True),
        ("cc-by", "CC-BY 4.0 with restrictions", True),
        ("cc-by-sa", "CC-BY-SA 4.0", True),
        ("cc-by-nc-sa", "CC-BY-NC-SA 4.0", False),
        ("cc-by", "CC-BY-NC-SA 4.0", True),
        ("cc-by", "CC BY-NC-SA 4.0", False),
        ("cc-by-nc-sa", "CC BY-NC-SA", False),
        # The words of a record can look like an ID or a group of ours.
        ("other-open", "cc-by", True),
        ("my-own", "open", False),
        ("my-own", "cc-zero", False),
        ("station-1", "<b>Terms</b> of the station", False),
        ("station-1", "", False),
        ("open", "open", False),
        ("notspecified", "License not specified", False),
        ("", "", False),
    )
    built = SealedCatalogFixture(
        [
            _record(n, f"d-{n}")
            | {"license_id": name, "license_title": title, "isopen": is_open}
            for n, (name, title, is_open) in enumerate(rows)
        ]
    )
    built.close()
    wanted = {"licence": formats(["open"])}
    metadata = built.bundle.condition_metadata
    documents = sorted(
        built.bundle.documents, key=lambda document: document["dataset_id"]
    )
    found = []
    for document in documents:
        record = metadata[document["dataset_id"]]
        parts = classify_parts(condition_fields(record), wanted)
        licence = card_licence(document, record)
        assert catalog_card(document, record, 1)["licence"] == licence
        if licence == {"text": "CC BY 4.0"}:
            assert licence_line(document, record) == (
                "授權 — CC BY 4.0",
                "Licence — CC BY 4.0",
            )
        found.append((licence, parts["licence"]))
    assert found == [
        ({"id": "cc-by"}, "match"),
        ({"text": "CC BY 4.0"}, "match"),
        ({"text": "CC BY-SA 3.0"}, "match"),
        ({"text": "CC-BY 4.0"}, "match"),
        ({"text": "cc-by 2.01 International"}, "match"),
        ({"id": "cc-by"}, "match"),
        ({"id": "cc-by"}, "match"),
        ({"text": "CC-BY-SA 4.0"}, "match"),
        ({"text": "CC-BY-NC-SA 4.0"}, "outside"),
        ({"id": "cc-by"}, "match"),
        ({"id": "cc-by"}, "outside"),
        ({"id": "cc-by-nc-sa"}, "outside"),
        ({"text": "cc-by"}, "match"),
        ({"text": "open"}, "outside"),
        ({"text": "cc-zero"}, "outside"),
        # The catalog drops markup.
        ({"text": "Terms of the station"}, "outside"),
        ({"text": "station-1"}, "outside"),
        (None, "unknown"),
        (None, "unknown"),
        (None, "unknown"),
    ]


class CatalogPresentationTests(unittest.TestCase):
    def setUp(self):
        self.document = {
            "title": "河口資料",
            "notes": " 河口資料。 ",
            "organization_id": "organization-a",
            "organization_title": "資料中心",
            "metadata_modified": "2026-12-13",
            "resource_context": [{"columns": ["日期", "水位"], "excerpt": ""}],
        }
        self.metadata = {"resources": [], "remarks": "", "process_step": ""}
        self.coverage = {"start": None, "end": None, "status": "absent"}

    def presentation(self):
        return validate_card_presentation(
            card_presentation(self.document, self.metadata, self.coverage)
        )

    def test_fallback_reads_link_labels_before_removing_addresses(self):
        text = "逐日[河口鹽度](https://example.test/map)測量"
        self.metadata["resources"] = [
            {"name": "levels.csv", "description": text, "format": "CSV"}
        ]
        [file] = self.presentation()["file_descriptions"]
        self.assertEqual("逐日河口鹽度測量", file["text"])
        self.metadata["remarks"] = text
        self.assertEqual(
            "逐日河口鹽度測量", self.presentation()["summary"]["text"]
        )

    def test_link_labels_cannot_rescue_an_overlong_description(self):
        prefix = "河口每日[水位](./map)"
        exact = prefix.ljust(16_384)
        file = {"name": "water", "format": "CSV", "description": exact}
        self.metadata["resources"] = [file]
        [shown] = self.presentation()["file_descriptions"]
        self.assertEqual("河口每日水位", shown["text"])
        file["description"] += " "
        self.assertNotIn("file_descriptions", self.presentation())

    def test_file_descriptions_follow_format_then_topic_before_id(self):
        files = [
            ("guide.pdf", "Installation guide", "PDF"),
            ("salinity.pdf", "Daily estuary salinity", "PDF"),
            ("readings.csv", "河口逐日鹽度", "CSV"),
            ("other.csv", "河口逐日鹽度。", "CSV"),
        ]
        for ids in ((1, 2, 3, 4), (4, 3, 2, 1)):
            self.metadata["resources"] = [
                {
                    "id": str(i),
                    "name": name,
                    "description": text,
                    "format": fmt,
                }
                for i, (name, text, fmt) in zip(ids, files, strict=True)
            ]
            shown = card_presentation(
                self.document,
                self.metadata,
                self.coverage,
                topic="salinity",
                wanted_formats={"CSV"},
            )
            public = PublicCardPresentation.model_validate(
                validate_card_presentation(shown)
            ).model_dump(exclude_unset=True)
            first, second = public["file_descriptions"]
            self.assertIn(first["name"], ("readings.csv", "other.csv"))
            self.assertEqual("河口逐日鹽度", first["text"].rstrip("。"))
            self.assertEqual(
                {"name": "salinity.pdf", "text": "Daily estuary salinity"},
                second,
            )
            self.assertNotIn("summary", public)

    def test_declared_netcdf_beats_a_topic_match_in_another_format(self):
        row = _record(1, "estuary")
        row.update(title="Estuary", notes="")
        row["resources"] = [
            {
                "id": "a",
                "format": "CSV",
                "name": "rain",
                "description": "Rainfall",
            },
            {
                "id": "c",
                "format": "PDF",
                "name": "guide",
                "description": "Salinity methods",
            },
            {
                "id": "b",
                "format": "application/x-netcdf",
                "name": "grid",
                "description": "Daily readings",
            },
        ]
        fixture = SealedCatalogFixture([row])
        self.addCleanup(fixture.close)
        bundle = fixture.bundle
        key = row["id"]
        (found,) = index._result_rows(
            Settings(
                "a" * 40, fixture.manifest_sha256, fixture.path, fixture.path
            ),
            [SimpleNamespace(id=key, score=0.25)],
            {},
            bundle.by_id,
            bundle.condition_metadata,
            "salinity",
            {"formats": ("any", ["NC"], [])},
        )
        files = found["presentation"]["file_descriptions"]
        self.assertEqual(["grid", "guide"], [f["name"] for f in files])

    def test_upload_year_uses_the_download_name(self):
        segment = "Tide%25202021%252Ecsv"
        self.metadata["resources"] = [
            {
                "name": "",
                "description": "",
                "upload_segment": segment,
                "url": "https://example.test/" + segment,
            }
        ]
        self.assertEqual([2021], self.presentation()["filename_years"])

    def test_file_name_ranges_cover_2018(self):
        low, high, _ = date_bounds("2018")
        for name in ("2015~2020.csv", "2015至2020.csv"):
            with self.subTest(name=name):
                self.assertTrue(
                    file_matches_period(
                        {"name": name}, "2025-06-01", (low, high)
                    )
                )

    def test_a_range_covers_its_interior_but_separate_years_do_not(self):
        low, high, _ = date_bounds("2022-05")
        for name, fits in (
            ("levels_2019-2023.csv", True),
            ("levels_2019_2023.csv", False),
            ("民國110至112年度水位", True),
            ("民國110年度水位", False),
            ("levels_２０２２.csv", True),
            ("levels_2022.csv", True),
            ("levels_2022a.csv", False),
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    fits,
                    file_matches_period(
                        {"name": name}, "2025-06-01", (low, high)
                    ),
                )

    def test_fallback_uses_the_year_before_id_or_preview_order(self):
        document = {**result(1, 1.0), **self.document, "resource_count": 4}
        self.metadata["resources"] = [
            {
                "id": str(year),
                "name": f"levels {year}.csv",
                "description": "Daily readings for every station",
                "format": "CSV",
            }
            for year in range(2019, 2023)
        ]
        self.metadata["resources"][0]["name"] = "levels 2019 and 2050.csv"
        document["resource_context"] = [
            csv_context(
                document["url"], IDS[i], f"levels {year}.csv", [str(year)]
            )
            for i, year in enumerate(range(2020, 2023), 1)
        ]
        low, high, _ = date_bounds("2022")

        def show():
            return catalog_card(
                document,
                condition_document(formats=["CSV"] * 4),
                1,
                display=self.metadata,
                interval=(low, high),
            )

        card = show()
        previews = card["resource_context"]
        self.assertEqual(
            ["2020", "2021", "2022"], [file["columns"][0] for file in previews]
        )
        wanted = {key: previews[2][key] for key in ("name", "format", "url")}
        self.assertEqual([wanted], card["matched_resources"])
        presentation = card["presentation"]
        [file] = presentation["file_descriptions"]
        self.assertEqual("levels 2022.csv", file["name"])
        self.assertEqual(
            [2019, 2020, 2021, 2022], presentation["filename_years"]
        )
        self.metadata["resources"] = []
        self.assertEqual("2022", show()["presentation"]["summary"]["text"])
        self.assertEqual("2020", document["resource_context"][0]["columns"][0])

    def test_the_card_keeps_both_limits_of_the_file_years(self):
        self.document["metadata_modified"] = "2098-01-01"
        self.metadata["resources"] = [
            {"name": "1950.csv", "description": ""},
            {"name": "2099.csv", "description": ""},
        ]
        self.assertEqual([1950, 2099], self.presentation()["filename_years"])
        for year in (1950, 2099):
            meta = condition_document("2000", "2001", file_years=[year])
            card = catalog_card(
                result(1, 1), meta, 1, interval=date_bounds(str(year))[:2]
            )
            self.assertEqual([year], card["presentation"]["filename_years"])

    def test_short_description_and_filename_year_are_separate(self):
        self.metadata["resources"] = [
            {"name": "2021.csv", "description": "河口逐日鹽度"},
            {"name": "2022.csv", "description": "2022.csv"},
        ]
        result = self.presentation()
        self.assertEqual(
            [{"name": "2021.csv", "text": "河口逐日鹽度"}],
            result["file_descriptions"],
        )
        self.assertEqual([2021, 2022], result["filename_years"])
        self.assertEqual("absent", self.coverage["status"])

    def test_file_description_validation_copies_and_bounds_each_pair(self):
        file = {"name": "water.csv", "text": "河口逐日鹽度"}
        data = {"file_descriptions": [file]}
        copy = validate_card_presentation(data)
        self.assertIsNot(file, copy["file_descriptions"][0])
        for entries in (
            [],
            [file, file],
            [{**file, "name": ""}],
            [{**file, "text": "字" * 321}],
            [{**file, "id": "private"}],
        ):
            with self.assertRaises(ValueError):
                validate_card_presentation({"file_descriptions": entries})

    def test_direct_card_uses_the_matching_file_description(self):
        built = SealedCatalogFixture([_record(1, "water")])
        self.addCleanup(built.close)
        document = built.bundle.documents[0]
        key = document["dataset_id"]
        identifier = "11111111-1111-4111-8111-111111111111"
        context = {
            "resource_id": identifier,
            "url": document["url"] + "/resource/" + identifier,
            "format": "CSV",
            "name": "water.csv",
            "columns": ["station"],
            "excerpt": "",
        }
        display = {
            "resources": [
                {
                    "id": "other",
                    "name": "days.csv",
                    "description": "One row per day.",
                },
                {
                    "id": identifier,
                    "name": "water.csv",
                    "description": "One row per station.",
                },
            ]
        }
        card = catalog_card(
            {**document, "resource_context": [context]},
            built.bundle.condition_metadata[key],
            1,
            display=display,
        )
        self.assertEqual(
            "One row per station.", card["resource_context"][0]["one_row"]
        )
        self.assertNotIn("one_row", context)

    def test_row_evidence_belongs_to_this_file_only(self):
        descriptions = [
            "Measurements. Each row represents one station. See notes.",
            "每一列代表一筆水溫紀錄。另附圖表。",
            "One row per station? Each row may contain a sample.",
            "Each row represents a station or a district.",
            "Each row represents a sample. Each row represents a day.",
        ]
        files = [
            {"id": str(i), "description": text}
            for i, text in enumerate(descriptions)
        ]
        contexts = [
            {"resource_id": str(i), "format": "CSV"}
            for i in reversed(range(len(files)))
        ]
        contexts.extend(
            [
                {"resource_id": "0", "format": "JSON"},
                {"resource_id": "missing", "format": "CSV"},
            ]
        )
        presentation_metadata.add_row_descriptions(contexts, files)
        self.assertEqual(
            [
                None,
                None,
                None,
                "每一列代表一筆水溫紀錄。",
                "Each row represents one station.",
                None,
                None,
            ],
            [item.get("one_row") for item in contexts],
        )

    def test_labels_rank_by_topic_then_new_words_then_catalog_order(self):
        self.document["resource_context"] = []
        names = [
            "河口水溫.csv",
            "每日鹽度變化",
            "每月鹽度變化",
            "河口潮汐.csv",
            "河口風速.csv",
        ]
        self.metadata["resources"] = [
            {"name": name, "description": ""} for name in names
        ]
        card = card_presentation(
            self.document, self.metadata, self.coverage, topic="潮汐"
        )
        self.assertEqual(
            {"source": "resource_name", "text": "河口潮汐.csv、每日鹽度變化"},
            card["summary"],
        )

    def test_only_whole_unmasked_labels_with_two_new_words_count(self):
        self.document.update(
            title="River levels", notes="", resource_context=[]
        )
        names = [
            "River levels",
            "River levels.csv",
            ".pdf",
            "River levels daily.csv",
            "daily [email removed] levels",
            "weekly rainfall ...[truncated]",
            "weekly rainfall " + "x" * 320,
            "daily salinity.csv",
        ]
        self.metadata["resources"] = [
            {"name": name, "description": ""} for name in names
        ]
        self.assertEqual(
            {"source": "resource_name", "text": names[-1]},
            self.presentation()["summary"],
        )
        self.metadata["resources"].pop()
        self.assertNotIn("summary", self.presentation())

    def test_a_label_leaves_out_the_title_that_it_begins_with(self):
        self.document.update(
            title="River levels", notes="", resource_context=[]
        )
        self.metadata["resources"] = [
            {"name": "River levels - planning form.pdf", "description": ""},
            {"name": "River levels", "description": ""},
        ]
        self.assertEqual(
            "planning form.pdf", self.presentation()["summary"]["text"]
        )

    def test_a_second_label_must_fit_whole_and_be_distinct(self):
        self.document["resource_context"] = []
        first = "daily salinity " + "x" * 290
        names = [first, first, "monthly water depth", "rain gauge"]
        self.metadata["resources"] = [
            {"name": name, "description": ""} for name in names
        ]
        self.assertEqual(
            first + "、rain gauge", self.presentation()["summary"]["text"]
        )

    def test_fallback_order_and_original_description(self):
        resource = {
            "name": "測站水位",
            "description": "水庫集水區與河口監測的長期資料收錄與統整",
        }
        self.metadata["resources"].append(resource)
        self.metadata.update(remarks="每期經校正。", process_step="以月彙整。")
        for field, source in (
            ("remarks", "remarks"),
            ("process_step", "process_step"),
            ("description", "file_descriptions"),
            ("columns", "archived_extract"),
        ):
            with self.subTest(source=source):
                if field == "description":
                    self.assertEqual(
                        [
                            {
                                "name": resource["name"],
                                "text": resource["description"],
                            }
                        ],
                        self.presentation()["file_descriptions"],
                    )
                else:
                    self.assertEqual(
                        source, self.presentation()["summary"]["source"]
                    )
                if field == "description":
                    resource["description"] = resource["name"]
                elif field == "columns":
                    self.document["resource_context"][0]["columns"] = []
                else:
                    self.metadata[field] = "未提供"
        self.document["resource_context"][0]["excerpt"] = (
            "測站逐月彙整資料 " * 50 + "https://example.test/hidden"
        )
        summary = self.presentation()["summary"]["text"]
        self.assertLessEqual(len(summary), 320)
        self.assertNotIn("https", summary)
        self.document["resource_context"][0]["excerpt"] = ""
        self.assertEqual(
            {"source": "resource_name", "text": resource["name"]},
            self.presentation()["summary"],
        )
        self.assertEqual(" 河口資料。 ", self.document["notes"])
        self.document["notes"] = "發布者描述的測站資料"
        self.assertNotIn("summary", self.presentation())

    def test_processing_steps_with_a_description_or_a_fallback(self):
        self.document["notes"] = "河口測站的逐月觀測資料"
        self.assertNotIn("process_step", self.presentation())
        self.metadata["process_step"] = "逐月彙整。 https://example.test/"
        self.assertEqual("逐月彙整。", self.presentation()["process_step"])
        self.document["notes"] = ""
        fallback = self.presentation()
        self.assertEqual(
            {"source": "process_step", "text": "逐月彙整。"},
            fallback["summary"],
        )
        self.assertNotIn("process_step", fallback)
        self.metadata["remarks"] = "每期經校正。"
        self.assertEqual("逐月彙整。", self.presentation()["process_step"])
        self.metadata["process_step"] = "未提供"
        self.assertNotIn("process_step", self.presentation())

    def test_processing_steps_leave_out_labels_of_removed_links(self):
        self.document["notes"] = "河口測站的逐月觀測資料"
        link = "https://example.test/"
        for raw, shown in (
            (f"雨量: {link}rain 溫度: {link}air", None),
            (f"1. 雨量:{link}rain 2. 溫度:{link}air", None),
            (f"Rainfall data: {link}rain Air temperature: {link}air", None),
            (f"逐月彙整。資料來源: {link}", "逐月彙整。"),
            (f"雨量: {link}rain 溫度: 每日平均", "溫度: 每日平均"),
            (
                f"原始資料由氣象單位提供並經本團隊校正: {link}",
                "原始資料由氣象單位提供並經本團隊校正:",
            ),
            ("方法: 逐月彙整", "方法: 逐月彙整"),
            (f"雨量：{link}rain 溫度：{link}air", None),
            (f"內插補值\n資料來源：{link}", "內插補值"),
            (f"逐月彙整 資料來源: {link}", "逐月彙整"),
            (f"平均 方法: 內插 來源: {link}", "平均 方法: 內插"),
            (f"Monthly means\nSource: {link}", "Monthly means"),
            (f"Monthly means. Source: {link}", "Monthly means."),
            (f"Monthly means of rain: {link}", "Monthly means of rain:"),
        ):
            with self.subTest(raw):
                self.metadata["process_step"] = raw
                self.assertEqual(
                    shown, self.presentation().get("process_step")
                )

    def test_repeated_steps_do_not_repeat_the_description_or_remarks(self):
        self.metadata["process_step"] = "逐月彙整。"
        self.document["notes"] = "逐月彙整"
        self.assertNotIn("process_step", self.presentation())
        self.document["notes"] = ""
        self.metadata["remarks"] = "逐月彙整。"
        self.assertNotIn("process_step", self.presentation())

    def test_display_redaction_preserves_surrounding_text(self):
        for raw, expected in (
            ("說明 https://example.test/file 文本", "說明 文本"),
            ("See (www.example.test), please", "See ( please"),
            ("See +42https://example.test, please", "See +42 please"),
            ("Email publisher@example.test for details", "Email for details"),
            (
                "A file says version 2.1, with no link",
                "A file says version 2.1, with no link",
            ),
            ("ＡＢＣ\u200b測站", "ABC 測站"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(expected, _display_text(raw, len(raw)))

    def test_summary_respects_limits_before_redaction(self):
        limit = STRING_LIMITS["remarks"]
        self.metadata.update(remarks="校正。 " * (limit // 4))
        self.assertEqual(limit, len(self.metadata["remarks"]))
        self.assertEqual("remarks", self.presentation()["summary"]["source"])
        self.metadata["remarks"] += "校正。"
        self.metadata["process_step"] = "以月彙整。"
        with patch.object(
            presentation_metadata,
            "_LINK_OR_EMAIL",
            wraps=presentation_metadata._LINK_OR_EMAIL,
        ) as pattern:
            self.assertEqual(
                "process_step", self.presentation()["summary"]["source"]
            )
        self.assertNotIn(
            self.metadata["remarks"],
            [call.args[1] for call in pattern.sub.call_args_list],
        )

    def test_duplicate_identity_preserves_edition_period_and_set(self):
        url = "https://example.test/measurements.csv"
        self.metadata["resources"] = [
            {"name": "測站 v1.2", "url": url, "description": ""}
        ]
        key = self.presentation()["duplicate_key"]
        self.document["title"] = " 河口・資料 "
        self.document["organization_title"] = "資 料 中 心"
        self.metadata["resources"] *= 2
        self.assertEqual(key, self.presentation()["duplicate_key"])
        self.metadata["resources"][0]["name"] = "測站 v12"
        self.assertNotEqual(key, self.presentation()["duplicate_key"])
        self.metadata["resources"][0]["name"] = "測站 v1.2"
        self.coverage.update(start="2024", end="2025", status="complete")
        self.assertNotEqual(key, self.presentation()["duplicate_key"])
        self.coverage.update(start=None, end=None, status="absent")
        self.metadata["resources"][0]["url"] = ""
        self.assertNotIn("duplicate_key", self.presentation())

    def test_duplicate_identity_uses_organization_id(self):
        self.metadata["resources"] = [
            {
                "name": "測站",
                "url": "https://example.test/measurements.csv",
                "description": "",
            }
        ]
        key = self.presentation()["duplicate_key"]
        self.document["organization_id"] = "organization-b"
        self.assertNotEqual(key, self.presentation()["duplicate_key"])
        self.document.update(
            organization_id="organization-a", organization_title="新資料中心"
        )
        self.assertEqual(key, self.presentation()["duplicate_key"])
        self.document["organization_id"] = ""
        self.assertNotIn("duplicate_key", self.presentation())

    def test_duplicate_identity_uses_calendar_and_edition_names(self):
        self.metadata["resources"] = [
            {
                "name": "測站",
                "url": "https://example.test/file",
                "description": "",
            }
        ]
        key = self.presentation()["duplicate_key"]
        for name, changes_key in (
            ("測站 2.5", False),
            ("測站第 2.5版", True),
            ("測站版次： 2.5", True),
            ("測站2021.csv", True),
        ):
            with self.subTest(name=name):
                self.metadata["resources"][0]["name"] = name
                self.assertEqual(
                    changes_key, key != self.presentation()["duplicate_key"]
                )
        self.metadata["resources"][0]["name"] = "測站 3.2三期"
        key = self.presentation()["duplicate_key"]
        self.metadata["resources"][0]["name"] = "測站 2三期"
        self.assertEqual(key, self.presentation()["duplicate_key"])

    def test_duplicate_identity_keeps_unicode_comparison_digest(self):
        digest = (
            "bde8b60772d5461e2105c94f842e172751dddbc4c858649ea86f4b585bb85614"
        )
        self.document.update(
            title="Ａ－Straße・河口 İ℉", organization_title="資料．中心"
        )
        self.metadata["resources"] = [
            {"name": "測站", "url": "https://example.test/measurements.csv"}
        ]
        self.assertEqual(self.presentation()["duplicate_key"], digest)
        self.document.update(
            title=" A STRASSE 河口 IF ", organization_title="資料中心"
        )
        self.assertEqual(self.presentation()["duplicate_key"], digest)
        self.document["title"] = "！？"
        self.assertNotIn("duplicate_key", self.presentation())

    def test_verified_bundle_supplies_separate_years_and_all_unlinked_rows(
        self,
    ):
        raw = _record(1, "catalog-display")
        raw["notes"] = raw["title"]
        raw["remarks"] = "逐月彙整後校正。"
        raw["edition"] = 2
        raw["resources"].extend(
            [
                {
                    "id": "resource-2",
                    "name": "封存資料",
                    "file_name": "民國108年度.csv",
                    "url": "",
                    "original_url": "https://example.test/records_2021.csv",
                },
                {"id": "resource-3", "name": ""},
            ]
        )
        fixture = SealedCatalogFixture([raw])
        self.addCleanup(fixture.close)
        document = fixture.bundle.documents[0]
        coverage = card_coverage(fixture.bundle.condition_metadata[raw["id"]])
        metadata = catalog_display_metadata(
            fixture.path, fixture.manifest_sha256
        )
        self.assertEqual(metadata[raw["id"]]["edition"], (2,))
        presentation = card_presentation(
            document, metadata[raw["id"]], coverage
        )
        self.assertEqual([2019, 2021], presentation["filename_years"])
        self.assertEqual(["測站 CSV", ""], presentation["missing_links"])
        self.assertEqual("absent", coverage["status"])
        self.assertEqual(3, document["resource_count"])
        self.assertEqual(raw["notes"], document["notes"])
        self.assertEqual(
            raw["organization"]["id"], document["organization_id"]
        )
        specified = {**coverage, "start": "2020", "status": "partial"}
        self.assertNotIn(
            "filename_years",
            card_presentation(document, metadata[raw["id"]], specified),
        )

    def test_idless_files_keep_their_own_links_after_cleaning_and_sorting(
        self,
    ):
        raw = _record(1, "catalog-display")
        raw["resources"] = [
            {"name": "B"},
            {"name": " Ａ ", "original_url": "https://example.test/2021.csv"},
            {"name": "A", "edition": 2},
            {"name": "A", "edition": 3},
        ]
        fixture = SealedCatalogFixture([raw])
        self.addCleanup(fixture.close)
        metadata = catalog_display_metadata(
            fixture.path, fixture.manifest_sha256
        )[raw["id"]]
        presentation = card_presentation(
            fixture.bundle.documents[0], metadata, self.coverage
        )
        self.assertEqual([2021], presentation["filename_years"])
        self.assertEqual(["A", "A", "B"], presentation["missing_links"])
        self.assertEqual(
            [(), (2,), (3,), ()],
            [row["edition"] for row in metadata["resources"]],
        )

    def test_file_access_and_card_agree_on_links_in_a_sealed_bundle(self):
        for fields, access in (
            ({"original_url": "https://example.org/data"}, "available"),
            ({"url": "https://example.org/login?next=/data.csv"}, "none"),
            ({"url": "https://example.org/project/index.html"}, "none"),
            ({"cache_url": "https://example.org/sign-in/"}, "none"),
            ({"ckan_url": "https://example.org/user/login"}, "none"),
            ({"original_url": "https://example.org/info.htm"}, "none"),
            ({"url": "https://example.org/login/data.csv"}, "available"),
            (
                {
                    "url": "https://example.org/login",
                    "cache_url": "https://example.org/data.csv",
                },
                "available",
            ),
            ({"url": "a.csv"}, "none"),
            ({"url": "https://"}, "none"),
            ({"url": "https://youtu.be/clip"}, "none"),
            ({"cache_url": "https://example.org/data".ljust(2049)}, "none"),
        ):
            with self.subTest(fields=fields):
                raw = _record(1, "catalog-display")
                raw["resources"][0].update(fields)
                fixture = SealedCatalogFixture([raw])
                self.addCleanup(fixture.close)
                row = fixture.bundle.condition_metadata[raw["id"]]
                display = catalog_display_metadata(
                    fixture.path, fixture.manifest_sha256
                )
                card = card_presentation(
                    fixture.bundle.documents[0],
                    display[raw["id"]],
                    card_coverage(row),
                )
                self.assertEqual("missing_links" in card, access == "none")
                self.assertEqual(row["inferred_file_access"], access)
                result = catalog_card(fixture.bundle.documents[0], row, 1)
                self.assertEqual(result["file_access"], access)
                row = dict(row)
                del row["inferred_file_access"]
                old = catalog_card(fixture.bundle.documents[0], row, 1)
                self.assertNotIn("file_access", old)

    def test_verified_bundle_bounds_raw_display_fields(self):
        raw = _record(1, "catalog-display")
        raw["resources"].append(
            {
                "id": "resource-2",
                "name": "歷年資料",
                "file_name": "民國108年度.csv".ljust(
                    STRING_LIMITS["resource_name"] + 1, "x"
                ),
                "url": "",
                "original_url": "https://example.test/2021/".ljust(
                    STRING_LIMITS["resource_url"] + 1, "x"
                ),
                "ckan_url": "https://example.test/records_2022.csv",
                "edition": "x" * (STRING_LIMITS["list_item"] + 1),
            }
        )
        fixture = SealedCatalogFixture([raw])
        self.addCleanup(fixture.close)
        document = fixture.bundle.documents[0]
        coverage = card_coverage(fixture.bundle.condition_metadata[raw["id"]])
        metadata = catalog_display_metadata(
            fixture.path, fixture.manifest_sha256
        )
        display = metadata[raw["id"]]
        row = display["resources"][1]
        self.assertIsNone(row["file_name"])
        self.assertIsNone(row["alternate_urls"][0])
        self.assertEqual((), row["edition"])
        with patch.object(
            presentation_metadata,
            "_filename_years",
            wraps=presentation_metadata._filename_years,
        ) as filename_years:
            presentation = card_presentation(document, display, coverage)
        filename_years.assert_called_once_with(
            ["測站 CSV", "歷年資料", "records_2022.csv"],
            document["metadata_modified"],
        )
        self.assertEqual([2022], presentation["filename_years"])

    def test_presentation_does_not_mutate_input(self):
        before = copy.deepcopy((self.document, self.metadata, self.coverage))
        self.presentation()
        self.assertEqual(before, (self.document, self.metadata, self.coverage))
