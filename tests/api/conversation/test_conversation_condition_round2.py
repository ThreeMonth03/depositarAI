"""Replay independently grounded condition and topic turns through the API."""

from unittest.mock import patch

import pytest

from search.api.conversation.planner_models import ModelTurnPlan
from search.api.conversation.wire_types import SearchState
from search.api.retrieval.engine import RetrievalEngine
from search.catalog import spatial
from tests.api.conversation.test_conversation_decisions import (
    coverage,
    decision,
)
from tests.support.conversation_http import (
    CLOCK,
    ConversationHTTPCase,
    slot_replies,
)
from tests.support.dataset_fixtures import IDS, KEY, include

pytestmark = pytest.mark.image


def decisions(topic, *, date, file, place):
    return {
        "subject": decision(
            "set" if topic else "keep",
            topic or "topic",
            source="turn" if topic else "previous",
        ),
        "time": date,
        "format": file,
        "place": place,
    }


def foreign_decision(operation, place):
    if operation == "keep":
        return decision("keep", "place", source="previous")
    if operation == "set":
        return decision("set", place, reference="unresolved", role="area")
    return decision("clear", place)


class ConditionRoundTwoTests(ConversationHTTPCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )

    def planned_turn(self, query, previous=None, **fields):
        self.use_model_output(**fields)
        request = {}
        if previous:
            request.update(
                state=previous["state"],
                previous_search=previous["retrieval_text"],
            )
        response = self.send(query=query, **request)
        self.assertEqual(200, response.status_code, response.text)
        result = response.json()
        self.assertEqual("ok", result["status"], result)
        return result

    @slot_replies(
        "exclude",
        variants={
            ("CSV", "PDF"): (
                "include_add",
                "include_add",
            ),
            ("CSV", "PDFs"): (
                "include_only",
                "exclude",
            ),
            ("CSV", "ZIP"): (
                "include_only",
                "exclude",
            ),
        },
    )
    def test_negated_formats_keep_their_polarity(self):
        for action, query, topic, included, excluded in (
            ("first", "Find kelp surveys with no PDFs.", "kelp", [], "PDF"),
            ("first", "找玻璃回收不需要 ZIP 壓縮檔", "玻璃回收", [], "ZIP"),
            ("refine", "Not PDF documents.", "harbor depths", ["CSV"], "PDF"),
            ("refine", "不含 PDF 文件", "harbor depths", ["CSV"], "PDF"),
            ("switch", "Find ore, CSV but not PDFs.", "ore", ["CSV"], "PDF"),
            ("switch", "改找米價 CSV，除了 ZIP 以外", "米價", ["CSV"], "ZIP"),
            ("first", "Find fares without Parquets.", "fares", [], "PARQUET"),
            ("first", "找樹冠影像，排除 WEBP 圖檔", "樹冠影像", [], "WEBP"),
        ):
            with self.subTest(query=query):
                self.assert_negated_format(
                    action, query, topic, included, excluded
                )

    def assert_negated_format(self, action, query, topic, included, excluded):
        prior = None
        if action != "first":
            prior = self.planned_turn(
                "Find harbor depths in CSV or PDF",
                topic="harbor depths",
                formats=include("CSV", "PDF"),
            )
        supported = excluded in {"ZIP", "PDF"}
        operand = {
            "include": {"mode": "any", "values": included}
            if included
            else "keep",
            "exclude": [excluded],
        }
        result = self.planned_turn(
            query,
            prior,
            action="refine" if action == "refine" else "new_search",
            topic=None if action == "refine" else topic,
            formats=operand if supported else "keep",
            decisions=decisions(
                None if action == "refine" else topic,
                date=decision("keep", "time", source="previous"),
                file=decision("keep", "formats", source="previous"),
                place=decision("clear", topic),
            ),
        )
        self.assertEqual(topic, result["state"]["topic"])
        applied = (result["search"]["applied_conditions"] or {}).get("formats")
        self.assertEqual(applied, result["state"]["formats"])
        self.assertEqual(included, (applied or {}).get("include", []))
        committed = excluded in (applied or {}).get("exclude", [])
        omitted = excluded.casefold() in " ".join(result["notices"]).casefold()
        self.assertNotEqual(committed, omitted, result)
        self.assertEqual(supported, committed)

    @slot_replies("include_add", "include_add")
    def test_format_in_title_or_not_only_is_not_excluded(self):
        for query, topic in (
            ('Find the dataset "No PDFs in Archives".', "No PDFs in Archives"),
            ("找《不要 PDF 的印刷史》資料集", "不要 PDF 的印刷史"),
            ("Find bicycle counts in CSV, not only PDFs.", "bicycle counts"),
            ("找公園人流資料，不只 PDF，也要 CSV", "公園人流"),
        ):
            with self.subTest(query=query):
                result = self.planned_turn(query, topic=topic)
                applied = result["state"]["formats"] or {}
                self.assertNotIn("PDF", applied.get("exclude", []))

    def test_model_topic_sentinels_are_omitted(self):
        for sentinel in ("clear", "keep", " Ｋｅｅｐ ", "ＣＬＥＡＲ"):
            with self.subTest(sentinel=sentinel):
                plan = ModelTurnPlan(
                    action="new_search",
                    topic=sentinel,
                    time="keep",
                    formats=include("CSV"),
                    reason="none",
                ).compile()
                self.assertEqual("", plan.apply(SearchState()).topic)

    def test_literal_topics_survive_fallback_and_edits(self):
        for topic in ("Keep", "ＣＬＥＡＲ"):
            with self.subTest(topic=topic):
                self.use_model_output(topic=None)
                fresh = self.send(query=topic)
                self.assertEqual(200, fresh.status_code, fresh.text)
                self.assertEqual("degraded", fresh.json()["status"])
                state = {"topic": topic, "formats": {"include": ["CSV"]}}
                for edit in (
                    {"op": "repeat"},
                    {"op": "remove", "group": "formats_include"},
                ):
                    reply = self.client.post(
                        "/v1/turn",
                        headers={"Authorization": "Bearer " + KEY},
                        json={"state": state, "edit": edit, "context": CLOCK},
                    )
                    self.assertEqual(200, reply.status_code, reply.text)
                    self.assertEqual(
                        SearchState(topic=topic).topic,
                        reply.json()["state"]["topic"],
                    )

    def test_topicless_fallback_keeps_written_conditions(self):
        for query, excluded in (
            ("Browse coverage 2012 to 2016 without TIFF.", "TIFF"),
            ("主題不拘，涵蓋2012年至2016年，不含 PDF 文件", "PDF"),
        ):
            with self.subTest(query=query):
                state = self.planned_turn(
                    query, action="clarify", topic=None, reason="missing_topic"
                )["state"]
                self.assertEqual("", state["topic"])
                self.assertTrue(state["browse"])
                self.assertEqual(
                    {"start": "2012", "end": "2016"}, state["time"]
                )
                self.assertEqual([excluded], state["formats"]["exclude"])

    @slot_replies(
        "include_only",
        variants={
            ("2012", "2014", "CSV"): (
                "start",
                "end",
                "include_only",
            ),
            ("2012年", "2014年", "CSV"): (
                "start",
                "end",
                "include_only",
            ),
        },
    )
    def test_initial_browse_keeps_written_area_and_year(self):
        self.enterContext(
            patch(
                "search.api.conversation.periods.area_members",
                return_value={IDS[0]},
            )
        )
        for query, place, bounds, csv in (
            (
                "List datasets in southern Taiwan "
                "from 2012 to 2014, CSV only.",
                "region:南部",
                ("2012", "2014"),
                True,
            ),
            (
                "找2012年至2014年的南台湾 CSV 数据集",
                "region:南部",
                ("2012", "2014"),
                True,
            ),
            ("Browse datasets in southern Taiwan", "region:南部", None, False),
            ("列出南台湾的数据集", "region:南部", None, False),
            (
                "List CSV datasets last year",
                None,
                ("2025-01-01", "2025-12-31"),
                True,
            ),
            (
                "Browse last year’s CSV datasets",
                None,
                ("2025-01-01", "2025-12-31"),
                True,
            ),
            (
                "列出去年所有 CSV 数据集",
                None,
                ("2025-01-01", "2025-12-31"),
                True,
            ),
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                reply = self.planned_turn(
                    query, action="clarify", topic=None, reason="missing_topic"
                )
                state = reply["state"]
                self.assertTrue(state.get("browse"), reply)
                self.assertEqual("", state["topic"])
                self.assertEqual(place, state.get("place"))
                if place:
                    self.assertEqual(
                        place, reply["search"]["applied_conditions"]["place"]
                    )
                self.assertEqual(
                    dict(zip(("start", "end"), bounds, strict=True))
                    if bounds
                    else None,
                    state["time"],
                )
                self.assertEqual(
                    ["CSV"] if csv else None,
                    state["formats"]["include"] if state["formats"] else None,
                )
                self.assertNotIn(
                    "retrieve", [op for op, _, _ in self.backend.calls]
                )

    @slot_replies("single", "include_only")
    def test_browse_subject_switch_clears_prior_conditions(self):
        prior = SearchState(
            browse=True,
            place="region:北部",
            formats={"include": ["CSV"]},
            time={"start": "2010", "end": "2012"},
        ).model_dump()
        for query, topic, action in (
            (
                "Instead find kite launch counts",
                "kite launch counts",
                "new_search",
            ),
            ("改找纸鸢放飞次数", "纸鸢放飞次数", "refine"),
        ):
            with self.subTest(query=query):
                self.use_model_output(topic=topic, action=action)
                reply = self.send(query=query, state=prior).json()
                self.assertEqual("ok", reply["status"], reply)
                state = reply["state"]
                self.assertEqual(topic, state["topic"])
                self.assertFalse(state.get("browse"))
                for field in ("place", "time", "formats"):
                    self.assertIsNone(state.get(field), state)

    def test_unsupported_file_requirement_browses_with_notice(self):
        for query in ("List data in DBF format.", "列出 DBF 格式的資料"):
            with self.subTest(query=query):
                result = self.planned_turn(query, topic="DBF")
                self.assertEqual("", result["state"]["topic"])
                self.assertTrue(result["state"]["browse"])
                self.assertIn("DBF", " ".join(result["notices"]))

    @slot_replies("include_only")
    def test_spelled_format_names_commit_canonical_extensions(self):
        for query, topic, extension in (
            ("只列出 Keyhole Markup Language 格式的資料", "", "KML"),
            ("渡輪班次，OpenDocument Spreadsheet 格式", "渡輪班次", "ODS"),
            ("Show hymns in Tape Archive format.", "hymns", "TAR"),
            ("Find snowfall in GPS Exchange Format.", "snowfall", "GPX"),
            ("Rainfall in Tab-Separated Values format", "rainfall", "TSV"),
        ):
            with self.subTest(query=query):
                state = self.planned_turn(query, topic=topic or "KML")["state"]
                self.assertEqual(topic, state["topic"])
                self.assertEqual([extension], state["formats"]["include"])

    def test_descending_date_only_edit_confirms_and_preserves_search(self):
        prior = SearchState(
            topic="river levels",
            formats={"mode": "any", "include": ["CSV"]},
            time={"start": "2001", "end": "2003"},
        ).model_dump()
        for query in (
            "Set coverage to 2018 through 2014.",
            "期間改成2018年至2014年",
        ):
            with self.subTest(query=query):
                result = self.send(
                    query=query,
                    state=prior,
                    clarification=True,
                    previous_dataset_ids=[
                        "00000000-0000-0000-0000-000000000001"
                    ],
                ).json()
                self.assertEqual("clarification_required", result["status"])
                self.assertEqual("reversed_time", result["reason"])
                self.assertEqual(prior, result["state"])

    def test_open_whole_years_replace_a_closed_planner_year(self):
        for query, topic, upper in (
            ("Seal counts for 2014 or earlier", "Seal counts", True),
            ("Fire permits for 2014 or before", "Fire permits", True),
            ("Rain totals for 2014 and earlier", "Rain totals", True),
            ("Pollen readings up to 2014", "Pollen readings", True),
            ("Tidal readings until 2014", "Tidal readings", True),
            ("Taxi trips from 2014 or later", "Taxi trips", False),
            ("School totals for 2014 and after", "School totals", False),
            ("查2014年以前的候鳥清冊", "候鳥清冊", True),
            ("找2014年之前的戲院統計", "戲院統計", True),
            ("找2014年以後的公車班次", "公車班次", False),
            ("查2014年之後的井水觀測", "井水觀測", False),
            ("查診所名冊，到2014年為止", "診所名冊", True),
        ):
            with self.subTest(query=query):
                state = self.planned_turn(
                    query,
                    topic=topic,
                    mention_roles={"1": {"role": "end" if upper else "start"}},
                )["state"]
                interval = (
                    {"start": None, "end": "2014"}
                    if upper
                    else {"start": "2014", "end": None}
                )
                self.assertEqual(interval, state["time"])

    def test_named_year_role_and_quotes(self):
        for query, topic, omitted in (
            (
                "Find kite launch counts without last year's records",
                "kite launch counts",
                True,
            ),
            (
                "Find kite launch counts published last year",
                "kite launch counts",
                True,
            ),
            ("查去年發布的潮位觀測", "潮位觀測", True),
            ("查询雨量，不要去年的记录", "雨量", True),
            (
                'Find "Last Year" book catalogs',
                "Last Year book catalogs",
                False,
            ),
            ("查「去年」劇團典藏", "去年 劇團典藏", False),
        ):
            with self.subTest(query=query):
                result = self.planned_turn(query, topic=topic)
                self.assertIsNone(result["state"]["time"])
                self.assertEqual(omitted, bool(result["notices"]), result)

    @slot_replies(
        "not_time",
        variants={("2016年",): ("excluded",), ("2018",): ("excluded",)},
    )
    def test_open_year_role_and_postposed_negation(self):
        for query, topic in (
            ("找2014年之前發布的紙鳶放飛次數", "紙鳶放飛次數"),
            ("查询2014年以前发布的纸鸢放飞次数", "纸鸢放飞次数"),
            ("找2020年以後更新的雨量資料", "雨量"),
            ("查询2018年以后上架的降雨报告", "降雨报告"),
            ("找雨量資料，2020年以前的不要", "雨量"),
            ("查询流量记录，2016年以前的排除", "流量记录"),
            ("Find rainfall data, 2020 or earlier excluded", "rainfall"),
            ("Find river levels, 2018 or later omitted", "river levels"),
            ("Find rainfall data updated in 2020 or later", "rainfall"),
        ):
            with self.subTest(query=query):
                result = self.planned_turn(query, topic=topic)
                self.assertIsNone(result["state"]["time"])
                self.assertTrue(result["notices"], result)

    @slot_replies("not_time", preserve_fields=True)
    def test_open_year_respects_planner_time_role(self):
        query = "Find rainfall data for 2020 or earlier"
        for requested in (
            {"start": None, "end": "2020", "role": "published"},
            {"start": None, "end": "2020", "role": "modified"},
        ):
            with self.subTest(requested=requested):
                result = self.planned_turn(
                    query, topic="rainfall", time=requested
                )
                self.assertIsNone(result["state"]["time"])
                self.assertTrue(result["notices"], result)

    @slot_replies("exclude", "exclude", variants={("PDF",): ("exclude",)})
    def test_postposed_format_exclusions_are_additive(self):
        for query, topic in (
            ("找紙鳶放飛次數，CSV 不要、PDF 不要", "紙鳶放飛次數"),
            ("查询纸鸢放飞次数，CSV 不选、PDF 不用", "纸鸢放飞次数"),
            ("Find kite launch counts, no CSV, no PDF", "kite launch counts"),
        ):
            with self.subTest(query=query):
                state = self.planned_turn(query, topic=topic)["state"]
                self.assertEqual([], state["formats"]["include"])
                self.assertCountEqual(
                    ["CSV", "PDF"], state["formats"]["exclude"]
                )
        for query in ("PDF 不要", "PDF 不用", "No PDF"):
            with self.subTest(query=query):
                self.use_model_output(action="refine", topic=None)
                state = self.send(
                    query=query,
                    state={
                        "topic": "紙鳶放飛次數",
                        "formats": {"include": ["CSV"], "exclude": ["SHP"]},
                    },
                ).json()["state"]
                self.assertEqual(["CSV"], state["formats"]["include"])
                self.assertCountEqual(
                    ["SHP", "PDF"], state["formats"]["exclude"]
                )

    @slot_replies("exclude", "exclude", "exclude", "exclude", "exclude")
    def test_oversized_exclusion_preserves_required_format(self):
        for query in (
            "排除 PDF、CSV、JSON、SHP、XLSX",
            "Exclude PDF, CSV, JSON, SHP and XLSX",
        ):
            with self.subTest(query=query):
                self.use_model_output(action="refine", topic=None)
                result = self.send(
                    query=query,
                    state={
                        "topic": "紙鳶放飛次數",
                        "formats": {"include": ["CSV"]},
                    },
                ).json()
                self.assertEqual(
                    ["CSV"], result["state"]["formats"]["include"]
                )
                self.assertEqual([], result["state"]["formats"]["exclude"])
                self.assertTrue(result["notices"], result)

    @slot_replies(
        "include_add",
        "include_add",
        variants={
            ("CSV",): ("include_add",),
            ("CSV", "JSON"): (
                "include_add",
                "include_add",
            ),
        },
    )
    def test_concessive_format_clauses_preserve_planner_inclusion(self):
        for query, topic, names in (
            ("找空氣品質資料，除了CSV也要JSON", "空氣品質", ("CSV", "JSON")),
            (
                "查询空气质量，除了 CSV 之外还要 XLSX",
                "空气质量",
                ("CSV", "XLSX"),
            ),
            ("找雨量資料，CSV 優先，不是 CSV 也沒關係", "雨量", ("CSV",)),
            ("找雨量資料，CSV優先，不是CSV也可以", "雨量", ("CSV",)),
            (
                "Find air quality data in CSV, whether or not JSON exists",
                "air quality",
                ("CSV",),
            ),
        ):
            with self.subTest(query=query):
                result = self.planned_turn(
                    query, topic=topic, formats=include(*names)
                )
                self.assertCountEqual(
                    names, result["state"]["formats"]["include"]
                )
                self.assertEqual([], result["state"]["formats"]["exclude"])

    def test_region_aliases_inside_named_subjects(self):
        for topic in (
            "南臺灣科技大學的太陽能發電",
            "花東縱谷的稻米產量",
            "東臺灣研究會的期刊",
            "中臺灣科學園區的用水",
            "南台湾科技大学的发电量",
        ):
            with self.subTest(topic=topic):
                state = self.planned_turn(f"找{topic}", topic=topic)["state"]
                self.assertIsNone(state.get("place"))
                self.assertEqual(topic, state["topic"])

    @slot_replies(
        "title",
        "title",
        variants={("2014",): ("title",), ("2014年",): ("title",)},
    )
    def test_condition_words_in_dataset_titles_remain_subject_text(self):
        for title in (
            "DBF adoption by libraries",
            "The Tape Archive Survey",
            "Ice Cores 2021 to 2017",
            "Ferry timetables until 2014",
            "DBF 檔案的館藏演變",
            "OpenDocument Spreadsheet 教學調查",
            "2019年至2012年劇團年鑑",
            "2014年以前的劇院",
        ):
            with self.subTest(title=title):
                query = (
                    f'Find the dataset "{title}".'
                    if title.isascii()
                    else f"找《{title}》資料集"
                )
                state = self.planned_turn(query, topic=title)["state"]
                self.assertEqual(title, state["topic"])
                self.assertIsNone(state["time"])
                self.assertIsNone(state["formats"])

    @slot_replies(
        "include_add",
        "include_add",
        variants={
            ("ODS",): ("include_only",),
            ("XLSX",): ("include_only",),
        },
    )
    def test_specific_format_overrides_neighboring_family(self):
        for query, family, expected in (
            (
                "Fares: spreadsheets, XLSX specifically",
                "spreadsheets",
                ["XLSX"],
            ),
            ("種苗: 試算表，指定 ODS 格式", "試算表", ["ODS"]),
            ("Runoff: spreadsheets or XLSX", "spreadsheets", ["CSV", "XLSX"]),
            ("港口: 試算表或 XLSX 都可", "試算表", ["CSV", "XLSX"]),
        ):
            with self.subTest(query=query):
                topic = query.split(":", 1)[0]
                result = self.planned_turn(
                    query,
                    topic=topic,
                    formats=include("CSV", "XLSX"),
                    decisions=decisions(
                        topic,
                        date=None,
                        file=decision("set", family),
                        place=None,
                    ),
                )
                self.assertEqual(
                    expected, result["state"]["formats"]["include"]
                )
                self.assertFalse(result["notices"])

    def test_region_alias_applies_or_has_a_named_notice(self):
        for alias, region, topic in (
            ("北臺灣", "北部", "河口地形"),
            ("台湾中部", "中部", "山崩紀錄"),
            ("南台灣", "南部", "農地租金"),
            ("花东地区", "東部", "茶園土壤"),
            ("外島", "離島", "候鳥調查"),
            ("金马澎", "離島", "渡輪班次"),
            ("西臺灣", None, "潮間帶樣點"),
            ("Taiwanese outlying islands", "離島", "seabird nests"),
            ("Taiwan east region", "東部", "orchard acreage"),
        ):
            with self.subTest(alias=alias):
                query = (
                    f"Find {topic} only in {alias}"
                    if alias.isascii()
                    else f"找{topic}，僅限{alias}"
                )
                result = self.planned_turn(
                    query,
                    topic=f"{alias} {topic}",
                    decisions=decisions(
                        topic,
                        date=decision("clear", topic),
                        file=decision("clear", topic),
                        place=decision("clear", alias),
                    ),
                )
                applied = result["search"]["applied_conditions"] or {}
                committed = bool(
                    region and applied.get("place") == f"region:{region}"
                )
                # One notice names an unsupported alias by its region.
                named = alias if region else "西部"
                omitted = sum(named in notice for notice in result["notices"])
                self.assertEqual(int(not committed), omitted, result)
                self.assertEqual(region is not None, committed, result)
                if committed:
                    self.assertNotIn(alias, result["state"]["topic"])

    def test_country_and_county_names_are_not_macro_regions(self):
        for query, topic in (
            ("Find legislative records from Taiwan", "legislative records"),
            ("找臺灣的職業訓練課程", "職業訓練課程"),
            ("找台東縣的古道調查", "古道調查"),
        ):
            with self.subTest(query=query):
                result = self.planned_turn(query, topic=topic)
                self.assertFalse(
                    (result["state"].get("place") or "").startswith("region:")
                )

    @slot_replies("include_add", "include_add")
    def test_first_turn_named_year_with_region_and_alternative_formats(self):
        for region, phrase, year in (
            ("花東", "去年", "2025"),
            ("中部", "前年", "2024"),
            ("Northern Taiwan", "this year", "2026"),
            ("Central Taiwan", "since last year", None),
            ("Central Taiwan", "Not last year", None),
        ):
            topic = "fire permits" if region.isascii() else "漁獲"
            query = (
                f"Find {topic} {phrase}, only in {region}, JSON or CSV."
                if region.isascii()
                else f"找{phrase}的{region}{topic}，只限{region}，"
                "CSV 或 JSON 皆可"
            )
            if phrase.startswith("Not "):
                query = (
                    f"{phrase}. Find {topic} only in {region}, JSON or CSV."
                )
            with self.subTest(query=query):
                result = self.planned_turn(
                    query,
                    topic=topic,
                    formats=include("CSV", "JSON"),
                    decisions=decisions(
                        topic,
                        date=decision("clear", topic),
                        file=decision("set", "CSV"),
                        place=decision(
                            "set", region, reference="named", role="area"
                        ),
                    ),
                )
                applied = result["state"]["time"]
                conditions = result["search"]["applied_conditions"]
                self.assertCountEqual(
                    ["CSV", "JSON"], conditions["formats"]["include"]
                )
                self.assertTrue(conditions["place"].startswith("region:"))
                named = phrase.removeprefix("since ").removeprefix("Not ")
                omitted = named in " ".join(result["notices"])
                self.assertNotEqual(bool(applied), omitted, result)
                self.assertEqual(
                    coverage(f"{year}-01-01") | {"end": f"{year}-12-31"}
                    if year
                    else None,
                    applied,
                )

    @slot_replies(
        "single",
        "include_only",
        variants={
            ("2020", "2025 年", "CSV"): (
                "start",
                "end",
                "include_only",
            )
        },
    )
    def test_home_page_switch_recovers_the_written_subject(self):
        for (
            first_query,
            first_topic,
            period,
            region,
            second_query,
            topic,
            city,
        ) in (
            (
                "Find soil samples for 2024 only in northern Taiwan, "
                "CSV only.",
                "northern Taiwan soil samples",
                coverage("2024"),
                "northern Taiwan",
                "Find river water quality monitoring data for 2024, CSV only, "
                "only in Taipei City.",
                "river water quality monitoring",
                "Taipei City",
            ),
            (
                "找從 2020 到 2025 年的土壤樣本 CSV，只限北部",
                "土壤樣本",
                {"start": "2020", "end": "2025"},
                "北部",
                "找 2024 年臺北市的河川水質監測 CSV，只限臺北市",
                "河川水質監測",
                "臺北市",
            ),
        ):
            first = self.planned_turn(
                first_query,
                topic=first_topic,
                time=period,
                formats=include("CSV"),
                decisions=decisions(
                    first_topic,
                    date=decision(
                        "set",
                        "2020 到 2025 年" if region == "北部" else "2024",
                    ),
                    file=decision("set", "CSV"),
                    place=decision(
                        "set", region, reference="named", role="area"
                    ),
                ),
            )
            self.assertEqual(
                "region:北部", first["search"]["applied_conditions"]["place"]
            )
            for action, proposed, role in (
                ("refine", None, None),
                ("refine", None, "preference"),
                ("refine", None, "area"),
                (
                    "refine",
                    "河川水質監測"
                    if city == "Taipei City"
                    else "rail schedules",
                    "area",
                ),
                (
                    "new_search",
                    "臺北市 河川水質監測"
                    if city == "Taipei City"
                    else "rail schedules",
                    "area",
                ),
            ):
                with self.subTest(
                    query=second_query,
                    proposed=proposed,
                    action=action,
                    role=role,
                ):
                    fields = {}
                    if role:
                        fields["decisions"] = decisions(
                            None,
                            date=decision("keep", "2024"),
                            file=decision("keep", "CSV"),
                            place=decision(
                                "set", city, reference="named", role=role
                            ),
                        )
                    reply = self.planned_turn(
                        second_query,
                        first,
                        action=action,
                        topic=proposed,
                        **fields,
                    )
                    applied = reply["search"]["applied_conditions"]
                    self.assertEqual("new_search", reply["plan"]["action"])
                    self.assertEqual(topic, reply["state"]["topic"])
                    self.assertEqual(topic, reply["retrieval_text"]["query"])
                    self.assertEqual(coverage("2024"), reply["state"]["time"])
                    self.assertEqual("2024-01-01", applied["time"]["start"])
                    self.assertEqual("2024-12-31", applied["time"]["end"])
                    self.assertIn(
                        applied["place"],
                        {f"county:{63000}", f"prefer:{63000}"},
                    )
                    self.assertEqual(["CSV"], applied["formats"]["include"])

    @slot_replies("single", "include_only")
    def test_foreign_place_switch_never_carries_the_prior_county(self):
        for first_query, first_topic, old_place, query, topic, place in (
            (
                "Find Hsinchu City noise measurements",
                "noise measurements",
                "Hsinchu City",
                "Find Portugal cork export data for 2017 in CSV.",
                "Portugal cork export",
                "Portugal",
            ),
            (
                "找新竹市的噪音監測",
                "噪音監測",
                "新竹市",
                "找葡萄牙的軟木出口資料，2017 年，CSV",
                "葡萄牙的軟木出口",
                "葡萄牙",
            ),
        ):
            first = self.planned_turn(
                first_query,
                topic=first_topic,
                decisions=decisions(
                    first_topic,
                    date=decision("clear", first_topic),
                    file=decision("clear", first_topic),
                    place=decision(
                        "set", old_place, reference="named", role="preference"
                    ),
                ),
            )
            for action, proposed, operation in (
                ("refine", None, None),
                (
                    "new_search",
                    "出口 葡萄牙" if place == "Portugal" else "cork exports",
                    None,
                ),
                ("refine", None, "clear"),
                ("refine", None, "keep"),
                ("refine", None, "set"),
            ):
                with self.subTest(
                    query=query, action=action, operation=operation
                ):
                    fields = {}
                    if operation:
                        fields["decisions"] = decisions(
                            None,
                            date=decision("keep", "2017"),
                            file=decision("keep", "CSV"),
                            place=foreign_decision(operation, place),
                        )
                    result = self.planned_turn(
                        query, first, action=action, topic=proposed, **fields
                    )
                    self.assertEqual("new_search", result["plan"]["action"])
                    self.assertEqual(topic, result["state"]["topic"])
                    self.assertIsNone(result["state"].get("place"))
                    self.assertEqual(coverage("2017"), result["state"]["time"])
                    self.assertEqual(
                        ["CSV"], result["state"]["formats"]["include"]
                    )

    def test_english_region_aliases_account_for_all_catalog_groups(self):
        regions = {
            "北部": (
                "North Taiwan",
                "Taiwan’s north",
                "the north of Taiwan",
                "the northern part of Taiwan",
            ),
            "中部": (
                "Central Taiwan",
                "Taiwan’s central region",
                "the center of Taiwan",
                "central Taiwanese counties",
            ),
            "南部": (
                "South Taiwan",
                "Taiwan’s south coast",
                "the south of Taiwan",
                "the southern part of Taiwan",
            ),
            "東部": (
                "East Taiwan",
                "Taiwan’s eastern region",
                "the east of Taiwan",
                "the eastern part of Taiwan",
            ),
            "離島": (
                "Taiwan’s offshore islands",
                "outlying islands of Taiwan",
                "islands off Taiwan",
                "Taiwan offshore islands",
            ),
        }
        self.assertEqual(set(spatial.regions()), set(regions))
        for region, aliases in regions.items():
            self.assert_region_aliases(region, aliases)

    def assert_region_aliases(self, region, aliases):
        for alias in aliases:
            for operation, options in (
                (None, {}),
                ("keep", {}),
                ("clear", {}),
                ("set", {"reference": "named", "role": "area"}),
                ("set", {"reference": "named", "role": "preference"}),
                ("set", {"reference": "named", "role": "anchor"}),
                ("set", {"reference": "unresolved", "role": "area"}),
            ):
                with self.subTest(alias=alias, operation=operation, **options):
                    self.assert_region_alias(region, alias, operation, options)

    def assert_region_alias(self, region, alias, operation, options):
        fields = {}
        if operation:
            fields["decisions"] = decisions(
                "lichen counts",
                date=decision("clear", "lichen counts"),
                file=decision("clear", "lichen counts"),
                place=decision(operation, alias, **options),
            )
        reply = self.planned_turn(
            f"Find lichen counts only in {alias}.",
            topic="lichen counts",
            **fields,
        )
        if region is None or options.get("reference") == "unresolved":
            self.assertIn(alias, " ".join(reply["notices"]))
        else:
            self.assertEqual(f"region:{region}", reply["state"].get("place"))

    def test_unsupported_english_region_names_appear_in_omission_notices(self):
        self.assert_region_aliases(None, ("Taiwan’s northeastern region",))

    @slot_replies("start", "end", "include_only")
    def test_repeated_area_and_years_do_not_join_distinct_subjects(self):
        for name, old, subject, query, key in (
            (
                "Yilan County",
                "coastal erosion",
                "library accessibility",
                "Find Yilan County library accessibility for 2019 "
                "to 2021 in JSON.",
                f"prefer:{10002}",
            ),
            (
                "eastern Taiwan",
                "truck counts",
                "reef species inventories",
                "Find eastern Taiwan reef species inventories for 2019 "
                "to 2021 in JSON, only in eastern Taiwan.",
                "region:東部",
            ),
            (
                "屏東縣",
                "潮汐觀測",
                "鄉鎮醫療量能",
                "找屏東縣 2019 到 2021 年的鄉鎮醫療量能 JSON",
                f"prefer:{10013}",
            ),
        ):
            self.assert_repeated_area_switch(name, old, subject, query, key)

    def assert_repeated_area_switch(self, name, old, subject, query, key):
        previous = {
            "state": {
                "topic": f"{name} {old}",
                "place": key,
                "time": {"start": "2019", "end": "2021"},
            },
            "retrieval_text": {"query": f"{name} {old}"},
        }
        compact = f"{name}{subject}" if "找" in query else f"{name} {subject}"
        role = "area" if key.startswith("region:") else "preference"
        date = "2019 到 2021 年" if "找" in query else "2019 to 2021"
        for action, planned, where in (
            ("refine", f"{name} {subject}", None),
            ("refine", compact, "set"),
            ("refine", f"{name} {subject}", "keep"),
            ("new_search", compact, "set"),
        ):
            with self.subTest(
                query=query, planned=planned, action=action, where=where
            ):
                fields = {}
                if where:
                    fields["decisions"] = decisions(
                        subject,
                        date=decision("keep", date),
                        file=decision("keep", "JSON"),
                        place=decision(
                            where,
                            name,
                            **(
                                {"reference": "named", "role": role}
                                if where == "set"
                                else {}
                            ),
                        ),
                    )
                reply = self.planned_turn(
                    query, previous, action=action, topic=planned, **fields
                )
                self.assertEqual("new_search", reply["plan"]["action"])
                self.assertNotIn(old, reply["state"]["topic"])
                self.assertIn(subject, reply["state"]["topic"])
                self.assertEqual(key, reply["state"]["place"])
                self.assertEqual(
                    previous["state"]["time"], reply["state"]["time"]
                )
                self.assertEqual(
                    ["JSON"], reply["state"]["formats"]["include"]
                )

    def test_committed_place_keeps_chip_policy_and_leaves_recall(self):
        cases = (
            (
                "Find East Taiwan marine species counts, only in East Taiwan",
                "eastern Taiwan marine species counts",
                "East Taiwan",
                "region:東部",
                "marine species counts",
                "marine species counts",
            ),
            (
                "找漁獲統計，只限東部",
                "東部的漁獲統計",
                "東部",
                "region:東部",
                "漁獲統計",
                "漁獲統計",
            ),
            (
                "Find Yilan County well levels",
                "Yilan well levels",
                "Yilan County",
                f"prefer:{10002}",
                "Yilan well levels",
                "Yilan well levels",
            ),
            (
                "找花蓮縣的河岸監測",
                "花蓮的河岸監測",
                "花蓮縣",
                f"prefer:{10015}",
                "花蓮的河岸監測",
                "花蓮的河岸監測",
            ),
        )
        for query, proposed, name, key, chip, wanted in cases:
            for legacy in (False, True):
                with self.subTest(query=query, legacy=legacy):
                    reply = self.area_topic_turn(
                        query, proposed, name, key, legacy
                    )
                    self.assertEqual(
                        key, reply["search"]["applied_conditions"]["place"]
                    )
                    self.assertEqual(chip, reply["state"]["topic"])
                    self.assertEqual(wanted, reply["retrieval_text"]["query"])
        title = "Taipei City river samples"
        quoted = self.area_topic_turn(
            f'Find "{title}" in Taipei City',
            title,
            "Taipei City",
            f"prefer:{63000}",
            False,
        )
        self.assertEqual(f"prefer:{63000}", quoted["state"]["place"])
        self.assertIn(title, quoted["state"]["topic"])

    def area_topic_turn(self, query, proposed, name, key, legacy):
        fields = {}
        if not legacy:
            fields["decisions"] = decisions(
                query,
                date=decision("clear", query),
                file=decision("clear", query),
                place=decision(
                    "set",
                    name,
                    reference="named",
                    role="area" if key.startswith("region:") else "preference",
                ),
            )
        return self.planned_turn(query, topic=proposed, **fields)

    @slot_replies("single", "include_only")
    def test_english_subject_uses_grounded_quote_form_or_request(self):
        query = (
            "Find Hsinchu City municipal noise measurements for 2020 in CSV."
        )
        for quote, forms, wanted in (
            (
                "municipal noise measurements",
                ["noise measurements"],
                "municipal noise measurements",
            ),
            (None, ["noise measurements"], "noise measurements"),
            (None, ["urban acoustics"], "municipal noise measurements"),
            (None, [], "municipal noise measurements"),
        ):
            with self.subTest(quote=quote, forms=forms):
                fields = {}
                if quote:
                    fields["decisions"] = decisions(
                        quote,
                        date=decision("set", "2020"),
                        file=decision("set", "CSV"),
                        place=decision(
                            "set",
                            "Hsinchu City",
                            reference="named",
                            role="preference",
                        ),
                    )
                self.backend.english = {"topic_en": forms}
                reply = self.planned_turn(
                    query,
                    topic="新竹市 噪音監測",
                    time=coverage("2020"),
                    formats=include("CSV"),
                    **fields,
                )
                self.assertEqual(wanted, reply["state"]["topic"])
                self.assertEqual(wanted, reply["retrieval_text"]["query"])
                self.assertEqual(
                    "新竹市 噪音監測", reply["retrieval_text"]["query_zh"]
                )
                self.assertEqual(f"prefer:{10018}", reply["state"]["place"])
                self.assertEqual(coverage("2020"), reply["state"]["time"])
                self.assertEqual(["CSV"], reply["state"]["formats"]["include"])
        chinese = self.planned_turn("找 PM2.5 濃度資料", topic="PM2.5 濃度")
        self.assertEqual("PM2.5 濃度", chinese["state"]["topic"])
