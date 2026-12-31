from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.retrieval import card_text, index
from depositarai.api.retrieval.card_fields import (
    DISPLAY_STRING_LIMITS,
    validate_card_presentation,
)
from depositarai.api.retrieval.card_presentation import card_presentation
from depositarai.api.retrieval.card_text import _display_text
from depositarai.api.retrieval.results import catalog_card
from depositarai.api.shared.config import Settings
from depositarai.catalog.metadata import STRING_LIMITS
from depositarai.conditions.predicates import date_bounds
from depositarai.website_backend.public_models import PublicCardPresentation
from tests.api.retrieval.fixtures.presentation import CardPresentationFixture
from tests.support.dataset_fixtures import (
    IDS,
    condition_document,
    csv_context,
    result,
)
from tests.support.sealed_catalog_fixture import SealedCatalogFixture, _record


def test_display_limits_match_catalog_normalization():
    assert {
        field: STRING_LIMITS[field] for field in DISPLAY_STRING_LIMITS
    } == DISPLAY_STRING_LIMITS


class CardTextTests(CardPresentationFixture):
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

    def test_unusable_row_text_keeps_the_csv_preview(self):
        document = result(1, 1.0)
        preview = csv_context(document["url"], IDS[1], "rain.csv", ["rain"])
        document["resource_context"] = [preview]
        display = {
            "resources": [
                {
                    "id": IDS[1],
                    "name": "rain.csv",
                    "description": "Each row represents a station @ noon.",
                }
            ]
        }
        card = catalog_card(
            document, condition_document(formats=["CSV"]), 1, display=display
        )
        self.assertEqual([preview], card["resource_context"])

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
        card_text.add_row_descriptions(contexts, files)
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

    def file_names(self, title: str, names: list[str], topic: str = ""):
        self.document.update(title=title, notes="", resource_context=[])
        self.metadata["resources"] = [
            {"name": name, "description": ""} for name in names
        ]
        card = card_presentation(
            self.document, self.metadata, self.coverage, topic=topic
        )
        self.assertNotIn("summary", card)
        return card.get("file_names")

    def test_file_names_rank_by_topic_then_new_words_then_catalog_order(self):
        names = [
            "河口水溫.csv",
            "每日鹽度變化",
            "每月鹽度變化",
            "河口潮汐.csv",
            "河口風速.csv",
        ]
        self.assertEqual(
            ["河口潮汐.csv", "每日鹽度變化"],
            self.file_names("河口資料", names, "潮汐"),
        )

    def test_the_file_with_the_most_words_of_the_topic_comes_first(self):
        names = [
            "2018_water_level_monthly_mean.csv",
            "2019_air_pressure.csv",
            "2019_water_temperature.csv",
        ]
        self.assertEqual(
            [names[2], names[0]],
            self.file_names("River survey", names, "2019 water temperature"),
        )

    def test_words_that_a_file_repeats_from_the_title_hide_no_answer(self):
        names = [
            "River levels daily depth.csv",
            "water depth for stations.csv",
            "River levels weekly depth.csv",
            "River gauges with their owners.csv",
        ]
        for topic, expected in (
            (
                "River levels water depth",
                ["water depth for stations.csv", "daily depth.csv"],
            ),
            (
                "River levels",
                ["River gauges with their owners.csv", "daily depth.csv"],
            ),
        ):
            with self.subTest(topic=topic):
                self.assertEqual(
                    expected, self.file_names("River levels", names, topic)
                )

    def test_only_whole_file_names_with_two_new_words_count(self):
        names = [
            "River levels",
            "River levels.csv",
            ".pdf",
            "River levels daily.csv",
            "River levels daily.db",
            "River levels daily.jsonl",
            "daily [email removed] rainfall",
            "daily rainfall [e-mail removed]",
            "daily rainfall [phone number removed]",
            "daily rainfall https://example.test",
            "weekly rainfall ...[truncated]",
            "weekly rainfall " + "x" * 160,
        ]
        self.assertIsNone(self.file_names("River levels", names))
        self.assertEqual(
            ["daily salinity.csv"],
            self.file_names(
                "River levels", [*names, *["daily salinity.csv"] * 2]
            ),
        )

    def test_file_names_rank_before_shortening_and_ignore_extensions(self):
        names = ["weekly stages.csv", "daily depths.csv", "River daily depths"]
        self.assertEqual(
            ["daily depths", "weekly stages.csv"],
            self.file_names("River", names, "River"),
        )
        self.assertEqual(
            ["weekly stages.csv", "daily depths.csv"],
            self.file_names("River", names, "csv"),
        )

    def test_the_first_file_keeps_its_rank_after_title_removal(self):
        names = [
            "weekly levels.csv",
            "River daily depth.csv",
            "daily depth.csv",
        ]
        self.assertEqual(
            ["daily depth.csv", "weekly levels.csv"],
            self.file_names("River", names, "River"),
        )

    def test_whole_names_can_fill_the_card_limit(self):
        name = "水位" * 78 + ".csv"
        self.assertEqual([name], self.file_names("River", [name, name + "x"]))

    def test_a_file_name_leaves_out_the_title_that_it_begins_with(self):
        for title, name, shown in (
            ("River", "River_daily depth.csv", "daily depth.csv"),
            ("River", "River：daily depth.csv", "daily depth.csv"),
            ("River", "River: [daily depth].csv", "[daily depth].csv"),
            ("River", "Other daily rainfall.csv", "Other daily rainfall.csv"),
            (
                "Rain 2019",
                "Rain 2019-٢٠٢٠ daily gauge.csv",
                "Rain 2019-٢٠٢٠ daily gauge.csv",
            ),
            (
                "River levels",
                "River levels - planning form.pdf",
                "planning form.pdf",
            ),
            ("河堤工程", "河堤工程-02.規劃階段表單", "02.規劃階段表單"),
            (
                "River",
                "Rivers daily rainfall.csv",
                "Rivers daily rainfall.csv",
            ),
            ("海", "海水溫度.csv", "海水溫度.csv"),
            (
                "Rainfall 2019",
                "Rainfall 2019-2020 daily gauge.csv",
                "Rainfall 2019-2020 daily gauge.csv",
            ),
            (
                "雨量2019",
                "雨量２０１９ － ２０２０每日測站.csv",
                "雨量2019 - 2020每日測站.csv",
            ),
            (
                "Rainfall 2019",
                "Rainfall 2019_01_02 daily gauge.csv",
                "Rainfall 2019_01_02 daily gauge.csv",
            ),
            (
                "Rainfall 2019",
                "Rainfall 2019-daily gauge.csv",
                "daily gauge.csv",
            ),
            ("水質", "水質、底泥與生物.csv", "水質、底泥與生物.csv"),
            ("河堤工程", "河堤工程(規劃附件).pdf", "河堤工程(規劃附件).pdf"),
        ):
            with self.subTest(name=name):
                self.assertEqual([shown], self.file_names(title, [name]))

    def test_fallback_order_and_original_description(self):
        resource = {
            "name": "測站",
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
        self.assertEqual(" 河口資料。 ", self.document["notes"])
        self.document["notes"] = "發布者描述的測站資料"
        self.assertNotIn("summary", self.presentation())

    def test_a_quoted_pdf_has_a_gap_for_a_contact_and_ends_with_a_word(self):
        for excerpt, shown in (
            ("Rain. 電話 02-1234-5678 Gauge.", "Rain. 電話... Gauge."),
            (
                "雨" * 300 + " Rainfall by station",
                "雨" * 300 + " Rainfall by...",
            ),
            ("雨" * 300 + " Pluie de prévisions", "雨" * 300 + " Pluie de..."),
            ("雨" * 304 + "。電話 02-2345-6789", "雨" * 304 + "。電話..."),
            ("雨" * 306 + "。電話 02 2345 67", "雨" * 306 + "。電話..."),
            ("雨" * 307 + " Tel. 02 2345", "雨" * 307 + " Tel...."),
            ("雨" * 305 + " someone@exampl", "雨" * 305 + "..."),
            ("雨" * 311 + " 3,570 公尺", "雨" * 311 + "..."),
            ("雨" * 309 + "X:22.417 公尺", "雨" * 309 + "X:..."),
            (
                "雨" * 297 + "12345 2020 2021 2022 20",
                "雨" * 297 + "12345...",
            ),
            (
                "雨" * 294 + " https://a.test/map-7 0212",
                "雨" * 294 + "...",
            ),
            ("雨" * 320, "雨" * 317 + "..."),
            ("雨" * 319, "雨" * 319),
        ):
            self.document["resource_context"] = [
                {"columns": [], "excerpt": excerpt}
            ]
            with self.subTest(shown=shown):
                summary = self.presentation()["summary"]
                self.assertEqual(shown, summary["text"])

    def test_columns_at_the_limit_still_supply_a_summary(self):
        columns = [str(i).zfill(64) for i in range(32)]
        self.document["resource_context"][0]["columns"] = columns
        summary = self.presentation()["summary"]
        self.assertEqual("archived_extract", summary["source"])
        self.assertEqual("、".join(columns[:4]) + "、...", summary["text"])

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

    def test_a_reference_without_its_link_is_not_a_description(self):
        self.document["notes"] = ""
        self.metadata["remarks"] = "參考資料: 1. https://example.test/rain"
        self.document["resource_context"] = [
            {"columns": [], "excerpt": "Daily observations."}
        ]
        summary = self.presentation()["summary"]
        self.assertEqual(summary["text"], "Daily observations.")
        self.metadata["remarks"] = (
            "雨量逐日統計。參考資料: 1. https://example.test/rain"
        )
        summary = self.presentation()["summary"]
        self.assertEqual(summary["text"], "雨量逐日統計。")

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
        for size, shown in ((320, "水" * 320), (321, "水" * 317 + "...")):
            self.metadata["remarks"] = "水" * size
            self.assertEqual(shown, self.presentation()["summary"]["text"])
        limit = STRING_LIMITS["remarks"]
        self.metadata.update(remarks="校正。 " * (limit // 4))
        self.assertEqual(limit, len(self.metadata["remarks"]))
        self.assertEqual("remarks", self.presentation()["summary"]["source"])
        self.metadata["remarks"] += "校正。"
        self.metadata["process_step"] = "以月彙整。"
        with patch.object(
            card_text,
            "_LINK_OR_EMAIL",
            wraps=card_text._LINK_OR_EMAIL,
        ) as pattern:
            self.assertEqual(
                "process_step", self.presentation()["summary"]["source"]
            )
        self.assertNotIn(
            self.metadata["remarks"],
            [call.args[1] for call in pattern.sub.call_args_list],
        )
