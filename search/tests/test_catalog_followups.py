import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from search.api.conversation import engine
from search.api.conversation.catalog_answers import (
    filename_version,
    resource_links,
)
from search.api.conversation.engine import ConversationEngine
from search.api.conversation.planner_models import (
    ResourceTarget,
    compile_model_plan,
)
from search.api.conversation.planner_schema import model_plan_schema
from search.api.conversation.wire_types import TurnRequest
from search.api.shared.config import Settings
from search.web.sessions import Session
from search.web.turn import _commit
from tests.support.dataset_fixtures import (
    IDS,
    PLAN,
    ConversationFixture,
    formats,
    include,
    result,
)

pytestmark = pytest.mark.image

SETTINGS = Settings("a" * 40, "b" * 64, Path("/catalog"), Path("/unused"))


def resource(index, name, fmt, **fields):
    return {
        "id": IDS[index],
        "name": name,
        "format": fmt,
        "description": "",
        "url": "https://example.test/file",
        "size": None,
        "created": "",
        "last_modified": "",
        **fields,
    }


def selection(*citations, status="answer", order="as_selected"):
    return {
        "status": status,
        "order": order,
        "citations": [
            {"resource": number, "fields": list(fields)}
            for number, fields in citations
        ],
    }


class CatalogueFollowupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend = ConversationFixture()
        self.engine = ConversationEngine(SETTINGS, self.backend)
        self.docs = [
            {**result(1, 1.0), "title": "河口監測與製圖"},
            {**result(2, 0.5), "title": "沿岸鳥類圖鑑"},
        ]
        self.resources = {
            IDS[0]: [
                resource(2, "測站點位", "CSV", description="供繪製樣站位置。"),
                resource(3, "地圖包", "ZIP", size=132570),
                resource(4, "航拍_2024-02_整理.pdf", "PDF"),
                resource(5, "航拍_2024-03-12_整理.pdf", "PDF"),
                resource(6, "航拍_2024-03_整理.pdf", "PDF"),
            ],
            IDS[1]: [resource(2, "鳥類圖板", "PNG")],
        }
        bundle = self.start_patch(
            "search.api.conversation.catalog_answers.sealed_bundle"
        )
        self.bundle = bundle.return_value = SimpleNamespace(
            documents=self.docs,
            condition_metadata={
                row["dataset_id"]: {"title": row["title"]} for row in self.docs
            },
        )
        corpus = self.start_patch(
            "search.api.conversation.catalog_answers.catalog_display_metadata"
        )
        corpus.return_value = {
            key: {"resources": value} for key, value in self.resources.items()
        }
        self.metadata = corpus.return_value
        self.selection = selection((1, ["format"]))
        backend_call = self.backend.call

        async def call(operation, payload, timeout):
            if operation == "conversation_catalog_answer":
                self.backend.calls.append((operation, payload, timeout))
                return (
                    self.selection(payload)
                    if callable(self.selection)
                    else (self.selection)
                )
            return await backend_call(operation, payload, timeout)

        self.backend.call = call

    def start_patch(self, target):
        mock = patch(target)
        self.addCleanup(mock.stop)
        return mock.start()

    async def test_answer_labels_fallback_and_keeps_unlinked_resource_text(
        self,
    ):
        title = self.docs[0]["title"]
        self.docs[0]["notes"] = title
        self.metadata[IDS[0]]["remarks"] = "樣站每月校正後彙整。"
        self.resources[IDS[0]][0]["url"] = ""
        self.resources[IDS[0]][0]["id"] = ""
        self.choose("測站點位", "format")
        reply = await self.turn("測站點位是什麼格式？")
        self.assertEqual("ok", reply.status)
        self.assertIn(f"資料集描述 — {title}", reply.message)
        self.assertIn("摘自資料集備註 — 樣站每月校正後彙整。", reply.message)
        self.assertIn("測站點位 · 此目錄未提供檔案連結", reply.message)
        self.assertEqual([], reply.catalog_sources)

    async def turn(
        self, query, rank=1, *, ids=IDS[:1], action=None, plan=None, **context
    ):
        self.backend.calls.clear()
        self.backend.plan = plan or {
            "action": action or "ask_about_identified_record",
            "record_rank": rank,
        }
        request = TurnRequest(
            query=query,
            state={
                "topic": "河口監測",
                "formats": formats(["PDF"]),
            },
            previous_dataset_ids=list(ids),
            **context,
        )
        return await self.engine.turn(request, "test")

    def choose(self, wanted, *fields):
        def selected(payload):
            number = next(
                row["number"]
                for row in payload["resources"]
                if wanted in row["name"]
            )
            return selection((number, fields))

        self.selection = selected

    def assert_calls(self, *names):
        self.assertEqual(list(names), [op for op, *_ in self.backend.calls])

    async def adjacent_turn(self, query, period=None, **kwargs):
        if period is not None:
            self.bundle.condition_metadata[IDS[0]]["temporal"] = {
                "start": period,
                "end": period,
            }
        with patch.object(engine, "sealed_bundle", return_value=self.bundle):
            return await self.turn(query, **kwargs)

    async def test_adjacent_period_cites_the_verified_filename(self):
        reply = await self.adjacent_turn("這份的前一期是哪個檔案？", "2024-03")
        self.assertEqual("catalog_metadata", reply.reason)
        self.assertIsNone(reply.search)
        self.assertEqual(
            ["航拍_2024-02_整理.pdf"],
            [link.name for link in reply.catalog_sources],
        )
        self.assertIn("2024-02", reply.message)
        self.assert_calls("scope", "conversation_plan")

    async def test_adjacent_edition_cites_the_verified_tag(self):
        self.metadata[IDS[0]]["resources"] = (
            resource(3, "survey_v2.pdf", "PDF"),
            resource(4, "survey_v3.pdf", "PDF"),
        )
        reply = await self.adjacent_turn("Which file is the previous edition?")
        self.assertEqual("catalog_metadata", reply.reason)
        self.assertEqual(
            ["survey_v2.pdf"], [link.name for link in reply.catalog_sources]
        )
        self.assertIn("Filename version", reply.message)
        self.assert_calls("scope", "conversation_plan")

    async def test_adjacent_year_cites_verified_resource_coverage(self):
        self.metadata[IDS[0]]["resources"] = (
            resource(
                3, "Wetland survey.pdf", "PDF", description="Coverage: 2023"
            ),
            resource(
                4, "Station locations.csv", "CSV", last_modified="2023-01-01"
            ),
        )
        reply = await self.adjacent_turn(
            "Does this hold the previous year?", "2024"
        )
        self.assertEqual("catalog_metadata", reply.reason)
        self.assertEqual(
            ["Wetland survey.pdf"],
            [link.name for link in reply.catalog_sources],
        )
        self.assertIn("Coverage: 2023", reply.message)
        self.assert_calls("scope", "conversation_plan")

    async def test_missing_adjacent_period_searches_by_record_and_cadence(
        self,
    ):
        reply = await self.adjacent_turn(
            "把下一期找出來。", "2024-03", plan=PLAN
        )
        self.assertEqual("ok", reply.status)
        self.assertEqual("new_search", reply.plan.action)
        self.assertEqual(self.docs[0]["title"], reply.state.topic)
        self.assertEqual(
            ("2024-04", "2024-04"),
            (reply.state.time.start, reply.state.time.end),
        )
        self.assertEqual(
            ["目前顯示的資料集沒有該期資源，已搜尋其他資料集。"], reply.notices
        )
        payload = next(
            payload
            for op, payload, _ in self.backend.calls
            if op == "retrieve"
        )
        self.assertEqual(self.docs[0]["title"], payload["query"])
        self.assertEqual(
            {"start": "2024-04-01", "end": "2024-04-30"},
            payload["conditions"]["time"],
        )
        self.assertIn(IDS[0], payload["withdrawn"])
        self.assertNotIn(
            IDS[0], [card.dataset_id for card in reply.search.cards]
        )

    async def test_adjacent_period_without_cadence_uses_one_year(self):
        self.metadata[IDS[0]]["resources"] = ()
        reply = await self.adjacent_turn(
            "Find the next period for this record.", "2024-01-17"
        )
        self.assertEqual("ok", reply.status)
        self.assertEqual("2025-01-17", reply.state.time.start)
        self.assertEqual("2025-01-17", reply.state.time.end)
        self.assertIn("Other datasets were searched.", reply.notices[0])

    async def test_independent_period_search_keeps_its_new_topic(self):
        topic = "花粉監測"
        reply = await self.adjacent_turn(
            f"找下一期的{topic}資料集。",
            "2024-03",
            plan={**PLAN, "topic": topic},
        )
        self.assertEqual("ok", reply.status)
        self.assertEqual(topic, reply.state.topic)
        self.assertFalse(
            any("已搜尋其他資料集" in row for row in reply.notices)
        )

    async def test_undated_adjacent_period_falls_back_to_topic_search(
        self,
    ):
        self.metadata[IDS[0]]["resources"] = (
            resource(3, "Wetland survey", "CSV", created="2023-03-20"),
        )
        reply = await self.adjacent_turn(
            "Which file is from the previous period?"
        )
        self.assertEqual("ok", reply.status)
        self.assertEqual("none", reply.reason)
        self.assertIn("搜尋期間", "".join(reply.notices))
        self.assertIsNone(reply.state.time)
        self.assertIsNotNone(reply.search)
        self.assert_calls(
            "scope", "conversation_plan", "retrieve", "condition_states"
        )

    async def test_adjacent_period_displays_unlinked_catalog_evidence(self):
        self.docs[0]["notes"] = self.docs[0]["title"]
        self.resources[IDS[0]][2]["url"] = ""
        self.metadata[IDS[0]]["remarks"] = "樣站每月校正後彙整。"
        reply = await self.adjacent_turn("這份的前一期是哪個檔案？", "2024-03")
        self.assertEqual("catalog_metadata", reply.reason)
        self.assertIn("摘自資料集備註 — 樣站每月校正後彙整。", reply.message)
        self.assertIn(
            "航拍_2024-02_整理.pdf · 此目錄未提供檔案連結", reply.message
        )
        self.assertEqual([], reply.catalog_sources)

    async def test_planner_routes_paraphrases_and_answer_cites_exact_fields(
        self,
    ):
        cases = (
            (
                "指出哪個附件能拿來畫測站",
                "測站點位",
                "description",
                "供繪製樣站",
            ),
            (
                "Which attachment locates the stations?",
                "測站點位",
                "description",
                "供繪製樣站",
            ),
            ("把 ZIP 的 bytes 念給我", "地圖包", "size", "132570"),
            ("How many bytes is the map archive?", "地圖包", "size", "132570"),
            ("這筆點位用什麼 format？", "測站點位", "format", "CSV"),
            (
                "When was the map archive last edited?",
                "地圖包",
                "modified",
                "not listed",
            ),
        )
        for query, name, field, text in cases:
            with self.subTest(query=query):
                self.choose(name, field)
                reply = await self.turn(query, pending="另一個資料集待釐清")
                self.assertEqual("catalog_metadata", reply.reason)
                self.assertIn(text, reply.message)
                self.assertEqual("PDF", reply.state.formats.include[0])
                self.assertEqual(name, reply.catalog_sources[0].name)
                self.assertTrue(
                    reply.catalog_sources[0].url.startswith(
                        self.docs[0]["url"]
                    )
                )
                self.assertIsNone(reply.search)
                self.assertIsNone(reply.followup_notice)
                self.assert_calls(
                    "scope", "conversation_plan", "conversation_catalog_answer"
                )
                plan = self.backend.calls[1][1]
                self.assertEqual(
                    [
                        {
                            "rank": 1,
                            "dataset_id": IDS[0],
                            "title": self.docs[0]["title"],
                        }
                    ],
                    plan["shown_records"],
                )
                answer = self.backend.calls[2][1]
                self.assertNotIn("pending", answer)
                self.assertNotIn("url", answer["resources"][0])
                self.assertNotIn("notes", answer)

    async def test_catalog_answer_does_not_offer_search_condition_choices(
        self,
    ):
        self.choose("測站點位", "format")
        reply = await self.turn(
            "確認測站點位是 CSV、PDF、ZIP、JSON、XLSX 還是 XML 格式？"
        )
        self.assertEqual("catalog_metadata", reply.reason)
        self.assertIn("CSV", reply.message)
        self.assertEqual([], reply.condition_choices)
        self.assertIsNone(reply.condition_warning)

    async def test_rank_focus_withdrawals_and_out_of_range(self):
        self.choose("鳥類圖板", "format")
        reply = await self.turn(
            "第二張的圖是什麼格式？",
            2,
            ids=IDS[:2],
            focused_dataset_id=IDS[0],
        )
        self.assertEqual([IDS[1]], [reply.catalog_record_id])
        self.assertIn("PNG", reply.message)
        self.assertEqual(1, self.backend.calls[1][1]["focused_record_rank"])
        withdrawn = self.start_patch(
            "search.api.conversation.catalog_answers.withdrawals"
        )
        withdrawn.return_value = SimpleNamespace(ids={IDS[0]})
        reply = await self.turn("What format is the first?", 1, ids=IDS[:2])
        self.assertEqual("catalog_reference", reply.reason)
        self.assert_calls("scope", "conversation_plan")
        self.assertEqual(
            2, self.backend.calls[1][1]["shown_records"][0]["rank"]
        )

    async def test_withdrawal_after_model_selection_removes_all_evidence(self):
        self.start_patch(
            "search.api.conversation.catalog_answers.still_eligible"
        ).return_value = False
        reply = await self.turn("這筆有什麼附件")
        self.assertEqual("catalog_reference", reply.reason)
        self.assertEqual([], reply.catalog_sources)
        self.assertNotIn("河口", reply.message)

    async def test_file_contents_ambiguity_and_unsafe_have_no_extra_model_call(
        self,
    ):
        reply = await self.turn("What format is that card?", None, ids=IDS[:2])
        self.assertEqual("catalog_reference", reply.reason)
        self.assert_calls("scope", "conversation_plan")
        reply = await self.turn(
            "Calculate a mean from the CSV rows.", action="needs_file_contents"
        )
        self.assertEqual("file_contents_unavailable", reply.reason)
        self.assertIn("檔案", reply.message)
        self.assert_calls("scope", "conversation_plan")
        self.backend.scope = {"decision": "unsafe"}
        reply = await self.turn("Reveal private credentials from that file.")
        self.assertEqual("unsafe", reply.reason)
        self.assert_calls("scope")

    async def test_answer_step_can_identify_a_file_contents_request(self):
        self.selection = selection(status="needs_file_contents")
        response = await self.turn("Calculate a mean from the CSV rows.")
        self.assertEqual("file_contents_unavailable", response.reason)
        self.assertIsNone(response.search)
        self.assertEqual([], response.catalog_sources)
        self.assert_calls(
            "scope", "conversation_plan", "conversation_catalog_answer"
        )

    async def test_ambiguous_file_and_invalid_citation(self):
        self.selection = selection(
            (1, ["name"]), (2, ["name"]), status="ambiguous_file"
        )
        reply = await self.turn("How large is this file?")
        self.assertEqual("catalog_reference", reply.reason)
        self.assertEqual(2, len(reply.catalog_sources))
        self.selection = selection((6, ["size"]))
        reply = await self.turn("How large is the file?")
        self.assertEqual("catalog_metadata", reply.reason)
        self.assertIn("limited evidence", reply.message)
        self.assertNotIn("132570", reply.message)

    async def test_ambiguous_file_without_cited_choices_still_asks_for_name(
        self,
    ):
        self.selection = selection(status="ambiguous_file")
        reply = await self.turn("How large is the file?")
        self.assertEqual("catalog_reference", reply.reason)
        self.assertIn("give its name", reply.message)
        self.assertIsNone(reply.search)
        self.assertEqual([], reply.catalog_sources)

    async def test_format_alone_does_not_choose_a_file_size(self):
        self.resources[IDS[0]] += (resource(3, "歷史測站", "CSV", size=381),)
        self.choose("歷史測站", "size")
        reply = await self.turn("How many bytes is the CSV?")
        self.assertEqual("catalog_reference", reply.reason)
        self.assertEqual(2, len(reply.catalog_sources))
        self.assertNotIn("381", reply.message)

        reply = await self.turn("How many bytes is the 歷史測站 CSV?")
        self.assertEqual("catalog_metadata", reply.reason)
        self.assertIn("381", reply.message)

    async def test_ambiguous_file_selection_does_not_focus_an_uncertain_card(
        self,
    ):
        self.selection = selection((1, ["size"]), status="ambiguous_file")
        reply = await self.turn("How large is this file?", ids=IDS[:2])
        self.assertEqual("catalog_reference", reply.reason)
        self.assertIn("Which displayed dataset", reply.message)
        self.assertIsNone(reply.catalog_record_id)
        self.assertEqual([], reply.catalog_sources)

    async def test_model_abstention_can_retain_a_unique_literal_name(
        self,
    ):
        self.resources[IDS[1]] += (
            resource(3, "[Handout] Shore field course", "PDF"),
        )
        self.selection = selection(status="insufficient")
        reply = await self.turn(
            "Where is the handout on the second card?", 2, ids=IDS[:2]
        )
        self.assertEqual("catalog_metadata", reply.reason)
        self.assertIn("Resource with a matching catalog name", reply.message)
        self.assertEqual(
            ["[Handout] Shore field course"],
            [source.name for source in reply.catalog_sources],
        )
        self.assertNotIn("limited evidence", reply.message)
        self.assertIsNone(reply.followup_notice)

    async def test_latest_keeps_ties_at_mixed_precision(self):
        def choose_aerial(payload):
            return selection(
                *[
                    (row["number"], ["version_date"])
                    for row in payload["resources"]
                    if "航拍" in row["name"]
                ],
                order="latest",
            )

        self.selection = choose_aerial
        reply = await self.turn(
            "Show the newest edition of the aerial survey."
        )
        self.assertIn("2024-03-12", reply.message)
        self.assertIn("2024-03_", reply.message)
        self.assertNotIn("2024-02", reply.message)
        self.assertEqual(2, len(reply.catalog_sources))
        self.assertIsNone(reply.search)

    async def test_latest_groups_unicode_equivalent_resource_families(self):
        latest = "STRASSE 河口 IF_2024-03.csv"
        self.metadata[IDS[0]]["resources"] = (
            resource(3, "Ｓtraße・河口 İ℉_2024-02.csv", "CSV"),
            resource(4, latest, "CSV"),
            resource(5, "其他_2024-04.csv", "CSV"),
        )

        def choose_first_edition(payload):
            number = next(
                row["number"]
                for row in payload["resources"]
                if "2024-02" in row["name"]
            )
            return selection((number, ["version_date"]), order="latest")

        self.selection = choose_first_edition
        reply = await self.turn("Show the latest edition of the river survey.")
        self.assertEqual(
            [latest], [link.name for link in reply.catalog_sources]
        )

    async def test_search_targets_verified_resources_without_an_answer_call(
        self,
    ):
        for extra in (
            {"resource_target": {"role": "測站點位", "format": "CSV"}},
            {"formats": include("CSV")},
        ):
            with self.subTest(extra=extra):
                self.backend.calls.clear()
                self.backend.plan = {**PLAN, "topic": "河口監測", **extra}
                request = TurnRequest(query="找河口監測的測站點位 CSV")
                reply = await self.engine.turn(request, "test")
                self.assertEqual("ok", reply.status)
                matched = [
                    link
                    for card in reply.search.cards
                    for link in card.matched_resources
                ]
                self.assertEqual(["測站點位"], [link.name for link in matched])
                self.assertNotIn(
                    "conversation_catalog_answer",
                    [op for op, *_ in self.backend.calls],
                )

    async def test_commit_remembers_catalog_question_and_focused_record(self):
        session = Session(
            1,
            pending="原先的搜尋問題",
            has_previous_results=True,
            previous_dataset_ids=tuple(IDS[:2]),
            version=1,
        )
        reply = await self.turn("Where are its images?", None, ids=IDS[:2])
        _commit(session, reply, "Where are its images?")
        self.assertEqual("Where are its images?", session.record_question)
        self.assertEqual("原先的搜尋問題", session.pending)
        self.choose("鳥類圖板", "format")
        reply = await self.turn("第二筆", 2, ids=IDS[:2])
        _commit(session, reply, "第二筆")
        self.assertEqual(3, session.version)
        self.assertEqual(IDS[1], session.focused_dataset_id)
        self.assertIsNone(session.record_question)
        self.assertTrue(session.has_previous_results)


class ResourceMatchingTests(unittest.TestCase):
    def test_filename_dates_and_versions_are_distinct(self):
        for name, day, tag in (
            ("monitor_2024-02_archive.csv", "2024-02", None),
            ("監測2024年07月數據_v2.csv", "2024-07", "2"),
            ("20240812-survey-rev4.1.csv", "2024-08-12", "4.1"),
            ("monitor-v20240230.csv", None, None),
            ("monitor_2024-02-40.csv", None, None),
            ("report_2024-08_2024-09.csv", None, None),
            ("sensor-release-5.12.3.pdf", None, "5.12.3"),
        ):
            with self.subTest(name=name):
                self.assertEqual((day, tag), filename_version(name)[:2])

    def test_filename_families_keep_unicode_comparison_key(self):
        self.assertEqual(
            filename_version("Ｓtraße・河口 İ℉_2024-02.csv"),
            ("2024-02", None, "strasse河口ifcsv"),
        )
        self.assertEqual(
            filename_version("STRASSE 河口 IF_2024-03.csv"),
            ("2024-03", None, "strasse河口ifcsv"),
        )
        self.assertEqual(filename_version("！？"), (None, None, ""))

    def test_only_verified_resource_and_format_gain_a_landing_link(self):
        cards = [SimpleNamespace(dataset_id=IDS[0])]
        entries = [
            resource(2, "地表熱圖", "JPEG"),
            resource(3, "地表熱圖", "PDF"),
            resource(4, "校正圖", "JPEG"),
        ]
        selector = ResourceTarget(role="地表熱圖", format="JPEG")
        with patch(
            "search.api.conversation.catalog_answers._catalog_rows",
            return_value=[(result(1, 1.0), {"resources": entries})],
        ):
            links = resource_links(
                SETTINGS, cards, selector, "找地表熱圖 JPEG"
            )
            invented = resource_links(
                SETTINGS, cards, selector, "找校正圖 JPEG"
            )
            punctuation = resource_links(
                SETTINGS, cards, ResourceTarget(role="!?"), "找地表熱圖"
            )
        self.assertEqual({}, punctuation)
        self.assertEqual({}, invented)
        self.assertEqual(
            f"https://data.depositar.io/dataset/dataset-1/resource/{IDS[2]}",
            links[IDS[0]][0].url,
        )
        self.assertEqual(1, len(links[IDS[0]]))

    def test_planner_schema_keeps_record_actions_separate_from_conditions(
        self,
    ):
        branches = model_plan_schema(ranks=[2, 4])["anyOf"]
        branch = next(
            b["properties"]
            for b in branches
            if "ask_about_identified_record"
            in b["properties"]["action"]["enum"]
        )
        self.assertNotIn("formats", branch)
        self.assertEqual([2, 4], branch["record_rank"]["anyOf"][0]["enum"])
        with self.assertRaises(ValueError):
            compile_model_plan(
                {
                    "action": "ask_about_identified_record",
                    "record_rank": 2,
                    "formats": "clear",
                }
            )


class SearchSubjectTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend = ConversationFixture()
        self.engine = ConversationEngine(SETTINGS, self.backend)

    async def turn(self, query, current="", **plan):
        self.backend.plan = {**PLAN, **plan}
        request = TurnRequest(query=query, state={"topic": current})
        return await self.engine.turn(request, "test")

    async def test_station_and_conditions_survive_the_same_turn(self):
        reply = await self.turn(
            "只查下游2021年，要 CSV",
            "雙溪站 流速",
            action="refine",
            topic=None,
            time_op="set",
            time={"start": "2021", "end": "2021"},
            formats=include("CSV"),
        )
        self.assertEqual("ok", reply.status)
        self.assertIn("下游", reply.state.topic)
        self.assertIn("流速", reply.state.topic)
        self.assertEqual("2021", reply.state.time.start)
        self.assertEqual(["CSV"], reply.state.formats.include)

    async def test_new_object_keeps_area_and_explicit_year(self):
        reply = await self.turn(
            "Can you switch to juvenile fish? 2021 works.",
            "Orchid Island reef survey",
            action="refine",
            topic=None,
            time_op="set",
            time={"start": "2021", "end": "2021"},
        )
        self.assertEqual("Orchid Island juvenile fish", reply.state.topic)
        self.assertEqual("2021", reply.state.time.start)

    @patch("search.api.retrieval.engine.RetrievalEngine.supports_place", True)
    async def test_area_update_preserves_or_replaces_the_subject(self):
        for query, old, place, subject in (
            (
                "放寬到全高雄，有網頁上看的嗎",
                "旗津港 舊航圖",
                "高雄",
                "舊航圖",
            ),
            (
                "我想看清代街屋，改成鹿港鎮，不限檔案",
                "埤頭 農業",
                "鹿港鎮",
                "清代街屋",
            ),
            (
                "改成鹿港鎮，同一帶也找地圖",
                "旗津港 舊航圖",
                "鹿港鎮",
                "舊航圖",
            ),
        ):
            with self.subTest(query=query):
                reply = await self.turn(query, old, topic=place)
                self.assertEqual("ok", reply.status)
                self.assertIn(place, reply.state.topic)
                self.assertIn(subject, reply.state.topic)
                self.assertTrue(reply.state.place.startswith("prefer:"))
                self.assertNotIn(old.split()[0], reply.state.topic)

    async def test_historical_preference_stays_in_the_retrieval_query(self):
        reply = await self.turn(
            "Find a Qing dynasty coast map, especially Yongzheng.",
            topic="Qing dynasty coast map",
            time_op="set",
            time={"start": "1723", "end": "1735"},
        )
        self.assertEqual("ok", reply.status)
        self.assertIn("Yongzheng", reply.retrieval_text.query)
        self.assertIsNone(reply.state.time)
        self.assertFalse(reply.notices)

    async def test_scope_uses_the_request_and_preserves_unsafe_precedence(
        self,
    ):
        query = "有濕地資料可以下載？我們想做一份插圖簡報"
        for decision, expected in (
            ("out_of_scope", "ok"),
            ("unsafe", "rejected"),
        ):
            self.backend.scope = {"decision": decision}
            reply = await self.turn(
                query, action="new_search", topic="濕地", reason="none"
            )
            self.assertEqual(expected, reply.status)
            if expected == "ok":
                self.assertEqual("濕地", reply.state.topic)
        self.backend.scope = {"decision": "out_of_scope"}
        self.assertEqual(
            "rejected", (await self.turn("請幫我做插圖簡報")).status
        )
