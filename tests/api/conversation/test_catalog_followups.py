from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from depositarai.api.conversation.wire.public_replies import (
    MESSAGES,
    UNAVAILABLE,
)
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.website_backend.sessions import Session
from depositarai.website_backend.turn import _commit
from tests.support.dataset_fixtures import (
    IDS,
    PLAN,
    REFUSAL_CALLS,
    in_memory,
)

from .fixtures.records import CatalogRecordFixture, resource, selection


class CatalogueFollowupTests(CatalogRecordFixture):
    async def test_a_cited_file_has_the_format_of_its_card(self):
        """The publisher says CSV. The name and the type both say XLSX."""
        sheet = resource(1, "daily.xlsx", "CSV")
        sheet["url"] += ".xlsx"
        sheet["mimetype"] = (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        self.resources[IDS[1]][:] = [sheet, resource(2, "notes", "PDF")]
        for question in (
            "What format is the file of the second dataset?",
            "第二筆的檔案是什麼格式？",
        ):
            reply = await self.turn(question, 2, ids=IDS[:2])
            self.assertIn("XLSX", reply.message)
            [link] = reply.catalog_sources
            self.assertEqual("XLSX", link.format)

    async def test_a_reply_refuses_evidence_for_a_missing_file(self):
        with patch.object(self, "read_files"):
            self.resources[IDS[0]].pop()
            reply = await self.turn("What format is the first file?")
        self.assertEqual("unavailable", reply.status)

    async def test_a_picked_card_answers_the_open_question(self):
        """The number or the title of the card changes nothing else."""
        self.enterContext(patch("asyncio.to_thread", in_memory))
        self.docs[0]["resource_count"] = len(self.resources[IDS[0]])
        title, metadata = "河口監測與製圖", self.bundle.condition_metadata
        metadata[IDS[0]]["inferred_county"] = "63000"
        picks = (
            "1",
            "第一筆。",
            "第一筆資料集",
            "the first one",
            "河口",
            title,
        )
        for question, answer in (
            ("How many files does it have?", "has 5 files"),
            ("有幾個檔案？", "有 5 個檔案"),
            ("What format is its file?", "Catalog format — CSV"),
            ("檔案是什麼格式？", "目錄格式 — CSV"),
            ("Does it cover Taipei City?", "covers at least part"),
            ("這筆涵蓋臺北市嗎？", "至少涵蓋一部分"),
        ):
            for pick in picks:
                with self.subTest(question=question, pick=pick):
                    first = await self.turn(question, None, ids=IDS[:2])
                    self.assertEqual("catalog_reference", first.reason)
                    reply = await self.turn(
                        pick, ids=IDS[:2], record_question=question
                    )
                    self.assertIn(answer, reply.message)

    async def talk(self, *steps: tuple[str, int | None, str]):
        """Send messages as the website does, and check each reply."""
        self.enterContext(patch("asyncio.to_thread", in_memory))
        session = Session(1, previous_dataset_ids=tuple(IDS[:2]))
        for message, record, expected in steps:
            reply = await self.turn(
                message,
                record,
                ids=IDS[:2],
                record_question=session.record_question,
                focused_dataset_id=session.focused_dataset_id,
            )
            self.assertIn(expected, reply.message, message)
            _commit(session, reply, TurnRequest(query=message))

    async def test_a_picked_card_leads_to_the_question_for_its_file(self):
        """The name of a file can also stand in the title of its dataset."""
        self.resources[IDS[0]][:] = [
            resource(2, "河口監測與製圖", "CSV", size=381),
            resource(3, "歷史測站", "CSV", size=99),
        ]
        self.selection = selection((1, ["size"]))
        await self.talk(
            ("How many bytes is the CSV?", None, "Which dataset do you mean"),
            ("1", 1, "Which file do you mean?"),
            ("河口監測與製圖", 1, "381"),
        )

    async def test_a_new_question_takes_the_place_of_the_open_one(self):
        self.docs[0]["resource_count"] = 5
        await self.talk(
            ("Who made it?", None, "Which dataset do you mean"),
            ("有幾個檔案？", None, "哪一筆資料集"),
            # Neither of these asks something else.
            ("7?", None, "哪一筆資料集"),
            ("the rivers", None, "Which dataset do you mean"),
            ("1", 1, "這筆資料集有 5 個檔案。"),
        )

    async def test_a_gone_card_is_said_in_the_language_of_the_question(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        del self.bundle.condition_metadata[IDS[0]]
        reply = await self.turn(
            "第一筆", ids=IDS[:2], record_question="Who made it?"
        )
        self.assertIn("This dataset can’t be checked now", reply.message)

    async def test_a_message_with_its_own_question_gets_that_answer(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        reply = await self.turn(
            "第一筆是什麼格式？",
            ids=IDS[:2],
            record_question="How many files does it have?",
        )
        self.assertIn("目錄格式 — CSV", reply.message)

    async def test_a_ranked_file_count_keeps_its_card(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        self.docs[0]["resource_count"] = len(self.resources[IDS[0]])
        for kind in ("count", "refine"):
            with self.subTest(kind=kind):
                reply = await self.turn(
                    "How many CSV files are in number 1?",
                    plan={"kind": kind},
                )
                self.assertEqual("catalog_metadata", reply.reason)
                self.assertIn("5 files. CSV files: 1.", reply.message)
                self.assert_calls("scope", "conversation_plan")

    async def test_a_new_file_search_leaves_the_cards(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        reply = await self.turn(
            "How many files do you have about rivers?",
            plan={"kind": "new_search", "topic": "rivers"},
        )
        self.assertIsNotNone(reply.search)
        self.assertEqual("new_search", reply.plan.action)

    async def test_counts_use_all_files_and_respect_the_card_total(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        files = self.resources[IDS[0]]
        files += [resource(2, f"Table {n}", "CSV") for n in range(10)]
        self.docs[0]["resource_count"] = len(files)
        question = "How many CSV files does the first dataset have?"
        reply = await self.turn(question)
        self.assertIn("15 files. CSV files: 11.", reply.message)
        self.assert_calls("scope", "conversation_plan")

        # A short list can't establish that the other files are not CSV.
        self.docs[0]["resource_count"] = 20
        reply = await self.turn(question)
        self.assertIn("20 files", reply.message)
        self.assertIn("can’t tell how many are CSV", reply.message)
        self.assert_calls("scope", "conversation_plan")

        # Nor can a complete list, if it has a file without a format.
        files.append(resource(2, "Table", ""))
        self.docs[0]["resource_count"] = len(files)
        reply = await self.turn(question)
        self.assertIn("16 files", reply.message)
        self.assertIn("can’t tell how many are CSV", reply.message)

    async def test_a_failed_read_says_nothing_about_the_dataset(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        self.docs[0]["resource_count"] = 5
        question = "How many CSV files are in number 1?"
        plan = {"kind": "count"}
        for readable in range(2):
            # First the shown list can't be read, then the dataset itself.
            self.sealed.side_effect = [*[self.bundle] * readable, OSError]
            with (
                self.subTest(readable=readable),
                self.assertLogs("depositarai.api.conversation") as logs,
            ):
                reply = await self.turn(question, plan=plan)
                self.assertEqual("unavailable", reply.status)
                self.assertEqual(UNAVAILABLE, reply.message)
                self.assertIn(
                    '"stage":"eligibility_unavailable"', logs.output[-1]
                )
        self.sealed.side_effect = None
        reply = await self.turn(question, plan=plan)
        self.assertIn("5 files. CSV files: 1.", reply.message)

    async def test_file_count_respects_withdrawal(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        self.start_patch(
            "depositarai.api.conversation.catalog_records.still_eligible"
        ).return_value = False
        reply = await self.turn("第一筆有幾個檔案？")
        self.assertEqual("catalog_reference", reply.reason)
        self.assertIsNone(reply.catalog_record_id)
        self.assertNotIn("檔案", reply.message)

    async def test_a_place_in_a_record_question_keeps_the_catalog_answer(
        self,
    ):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        self.bundle.condition_metadata[IDS[0]]["extent"] = {
            "provenance": "inferred_region",
            "codes": ["65000100"],
        }
        for question in (
            "這筆臺北市的資料是什麼授權？",
            "淡水區的下載連結呢？",
            "這筆是淡水區發布的嗎？",
            "What format is the file for Tamsui District?",
            "Is it published by Tamsui District?",
            "What format is the file covering Tamsui District?",
        ):
            with self.subTest(question=question):
                reply = await self.turn(question)
                self.assertEqual("catalog_metadata", reply.reason)
                self.assertEqual(
                    ["測站點位"], [link.name for link in reply.catalog_sources]
                )
                self.assertIn("CSV", reply.message)
                if "授權" in question:
                    self.assertIn("授權", reply.message)

    async def test_only_a_coverage_question_gets_the_area_answer(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        row = self.bundle.condition_metadata[IDS[0]]
        row["inferred_county"] = "63000"
        for question, name in (
            ("第一筆有涵蓋臺北市嗎？", "臺北市"),
            ("Does the first dataset cover Taipei City?", "Taipei"),
        ):
            with self.subTest(question=question):
                reply = await self.turn(question)
                self.assertIn(f"{name}{'。.'[name.isascii()]}", reply.message)
                self.assertEqual([], reply.catalog_sources)
                self.assert_calls("scope", "conversation_plan")
        row["inferred_county"] = "64000"
        reply = await self.turn("Does it cover Tamsui District?")
        self.assertIn("it doesn’t cover 淡水區, New Taipei", reply.message)

    async def test_a_record_question_checks_the_town_before_selecting_files(
        self,
    ):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        row = self.bundle.condition_metadata[IDS[0]]
        for code, answer in (
            (None, "The catalog only says New Taipei."),
            ("65000230", "it doesn’t cover"),
            ("65000100", "it covers at least part"),
        ):
            with self.subTest(code=code):
                row["extent"] = (
                    {"provenance": "inferred_region", "codes": [code]}
                    if code
                    else {"provenance": "unknown"}
                )
                row["inferred_county"] = "65000" if not code else None
                reply = await self.turn("does it cover 淡水區?")
                self.assertEqual("ok", reply.status)
                self.assertIn(answer, reply.message)
                self.assertIn("淡水區", reply.message)
                self.assertEqual([], reply.catalog_sources)
                self.assert_calls("scope", "conversation_plan")

    async def test_answer_keeps_file_name_with_short_description(self):
        self.docs[0]["notes"] = ""
        self.choose("測站點位", "format")
        reply = await self.turn("測站點位是什麼格式？")
        self.assertIn(
            "摘自檔案說明 — 測站點位 — 供繪製樣站位置。", reply.message
        )

    async def test_a_disputed_suffix_ranks_its_description_first(self):
        self.docs[0]["notes"] = ""
        self.resources[IDS[0]][1].update(
            url="https://example.test/map.zip",
            format="SHP",
            description="Boundaries of the estuary",
        )
        reply = await self.turn("What format is the ZIP file?")
        self.assertLess(
            reply.message.index("Boundaries of the estuary"),
            reply.message.index("供繪製樣站位置"),
        )

    async def test_answer_labels_fallback_and_keeps_unlinked_resource_text(
        self,
    ):
        self.docs[0]["notes"] = self.docs[0]["title"]
        self.metadata[IDS[0]]["remarks"] = "樣站每月校正後彙整。"
        self.resources[IDS[0]][0]["url"] = ""
        self.resources[IDS[0]][0]["id"] = ""
        self.choose("測站點位", "format")
        reply = await self.turn("測站點位是什麼格式？")
        self.assertEqual("ok", reply.status)
        self.assertNotIn("資料集描述", reply.message)
        self.assertIn("摘自資料集備註 — 樣站每月校正後彙整。", reply.message)
        self.assertIn("測站點位 · 此目錄未提供檔案連結", reply.message)
        self.assertEqual([], reply.catalog_sources)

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

    async def test_independent_period_search_keeps_its_new_topic(self):
        topic = "花粉監測"
        reply = await self.adjacent_turn(
            f"找下一期的{topic}資料集。",
            "2024-03",
            plan={**PLAN, "topic": topic},
        )
        self.assertEqual("ok", reply.status)
        self.assertEqual(topic, reply.state.topic)
        self.assertEqual(["未套用的條件：下一期。"], reply.notices)
        self.assertIsNotNone(reply.changes.removed.formats)

    async def test_a_missing_adjacent_period_is_read_from_the_record(self):
        # The answer step sees the listed files, and no search replaces them.
        for query, period in (
            ("把下一期找出來。", "2024-03"),
            ("Which file is from the previous period?", None),
        ):
            with self.subTest(query=query):
                if period is None:
                    self.metadata[IDS[0]]["resources"] = (
                        resource(3, "Wetland survey", "CSV"),
                    )
                reply = await self.adjacent_turn(query, period)
                self.assertEqual("ok", reply.status)
                self.assertEqual("catalog_metadata", reply.reason)
                self.assertEqual(IDS[0], reply.catalog_record_id)
                self.assertIsNone(reply.search)
                self.assert_calls(
                    "scope", "conversation_plan", "conversation_catalog_answer"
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
                reply = await self.turn(query)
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
                self.assertEqual({"1": self.docs[0]["title"]}, self.shown())
                answer = self.backend.calls[2][1]
                self.assertNotIn("url", answer["resources"][0])
                self.assertNotIn("notes", answer)

    async def test_rank_focus_withdrawals_and_out_of_range(self):
        self.choose("鳥類圖板", "format")
        reply = await self.turn(
            "第二張的圖是什麼格式？",
            ids=IDS[:2],
            focused_dataset_id=IDS[0],
        )
        self.assertEqual([IDS[1]], [reply.catalog_record_id])
        self.assertIn("PNG", reply.message)
        withdrawn = self.start_patch(
            "depositarai.api.conversation.catalog_records.withdrawals"
        )
        withdrawn.return_value = SimpleNamespace(ids={IDS[0]})
        # The planner can only name a dataset that is still shown.
        reply = await self.turn("What format is the first?", None, ids=IDS[:2])
        self.assertEqual("catalog_reference", reply.reason)
        self.assert_calls("scope", "conversation_plan")
        self.assertEqual({"2": self.docs[1]["title"]}, self.shown())
        for query, words in (
            ("What format is the first dataset?", "withdrawn"),
            ("第一筆是什麼格式？", "撤下"),
            ("第一筆的授權是什麼？", "撤下"),
            ("第九筆是什麼格式？", "編號"),
        ):
            with self.subTest(query=query):
                reply = await self.turn(query, ids=IDS[:2])
                self.assertEqual("catalog_reference", reply.reason)
                self.assertIn(words, reply.message)

    async def test_the_program_reads_a_written_position(self):
        self.choose("鳥類圖板", "format")
        for query in (
            "第二筆是什麼格式？",
            "第 2 個資料集有圖嗎",
            "第二個是什麼格式？",
            "第2個有圖嗎",
            "Which format does the second dataset have?",
            "format of result #2",
            "Which format does number 2 have?",
            "#2 是什麼格式？",
            "In no. 2, what is the format?",
        ):
            with self.subTest(query=query):
                reply = await self.turn(query, ids=IDS[:2])
                self.assertEqual(IDS[1], reply.catalog_record_id)
        self.choose("測站點位", "format")
        for query in (
            # A file of the dataset, several datasets, or no position.
            "第二個檔案是什麼格式？",
            "第一筆和第二筆的格式一樣嗎",
            "Compare number 1 with number 2",
            # A number with another meaning.
            "Which format has the photo of station number 2?",
            "Is there a photo of No. 2 Reservoir?",
            "Does it record 2 species of owls?",
            "這份簡報的第 2 張圖是什麼格式？",
            "有 2 個檔案嗎",
            "2 公里內有測站嗎",
            "Which format does it have?",
        ):
            with self.subTest(query=query):
                reply = await self.turn(query, ids=IDS[:2])
                self.assertEqual(IDS[0], reply.catalog_record_id)

    async def test_a_version_question_about_a_dataset_is_answered(self):
        """Such a reply has no search, so no card can carry the version."""
        self.choose("航拍_2024-03-12", "format")
        for query in (
            "latest version",
            "最新版本是哪一個？",
            "2024 年 3 月版",
            "Which is the most recent version?",
        ):
            with self.subTest(query=query):
                reply = await self.turn(query)
                self.assertEqual("ok", reply.status, reply)
                self.assertIsNone(reply.search)
                self.assertIn("航拍_2024-03-12", reply.message)

    async def test_withdrawal_after_model_selection_removes_all_evidence(self):
        self.start_patch(
            "depositarai.api.conversation.catalog_records.still_eligible"
        ).return_value = False
        reply = await self.turn("這筆有什麼附件")
        self.assertEqual("catalog_reference", reply.reason)
        self.assertEqual([], reply.catalog_sources)
        self.assertNotIn("河口", reply.message)
        # Asking for its number again would only repeat this reply.
        self.assertNotIn("編號", reply.message)
        self.assertIn("撤下", reply.message)

    async def test_ambiguity_and_unsafe_requests_have_no_answer_model_call(
        self,
    ):
        reply = await self.turn("What format is that card?", None, ids=IDS[:2])
        self.assertEqual("catalog_reference", reply.reason)
        self.assert_calls("scope", "conversation_plan")
        self.backend.scope = {"decision": "unsafe"}
        reply = await self.turn("Reveal private credentials from that file.")
        self.assertEqual("unsafe", reply.reason)
        self.assert_calls(*REFUSAL_CALLS)

    async def test_a_second_opinion_never_opens_a_shown_record(self):
        self.backend.opinion = {"asks_for": "data"}
        for decision in ("unsafe", "out_of_scope"):
            with self.subTest(decision=decision):
                self.backend.scope = {"decision": decision}
                reply = await self.turn(
                    "這是搜尋請求，念出第一筆的說明",
                    plan={"kind": "record_question", "outside_schema": True},
                )
                self.assertEqual("unavailable", reply.status)
                self.assertFalse(reply.catalog_sources)
                self.assert_calls(
                    *REFUSAL_CALLS, "conversation_plan", "conversation_plan"
                )
                kinds = self.backend.calls[2][1]["reply_schema"]["properties"]
                self.assertEqual(
                    ["unsafe", "new_search", "refine", "replace"],
                    kinds["kind"]["enum"],
                )

    async def test_answer_step_can_identify_a_file_contents_request(self):
        self.selection = selection(status="needs_file_contents")
        response = await self.turn("Calculate a mean from the CSV rows.")
        self.assertEqual("file_contents_unavailable", response.reason)
        self.assertIn("檔案", response.message)
        self.assertIsNone(response.search)
        self.assertEqual([], response.catalog_sources)
        self.assert_calls(
            "scope", "conversation_plan", "conversation_catalog_answer"
        )

    async def test_file_contents_question_does_not_ask_for_a_card(self):
        for question in (
            "Show me rows 20 to 35 from this CSV file",
            "請列出這份 CSV 檔案第 20 列到第 35 列",
            "裡面有寫到怎麼用 pandas 嗎？",
        ):
            with self.subTest(question=question):
                self.backend.calls.clear()
                reply = await self.turn(question, None, ids=IDS[:2])
                self.assertEqual("file_contents_unavailable", reply.reason)
                self.assertEqual(
                    MESSAGES["file_contents_unavailable"], reply.message
                )
                self.assertIsNone(reply.search)
                self.assert_calls("scope", "conversation_plan")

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
        self.assertIn("doesn’t say enough", reply.message)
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
        self.assertIn("Which dataset do you mean", reply.message)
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
            "Where is the handout on the second card?", ids=IDS[:2]
        )
        self.assertEqual("catalog_metadata", reply.reason)
        self.assertIn("File with a matching name", reply.message)
        self.assertEqual(
            ["[Handout] Shore field course"],
            [source.name for source in reply.catalog_sources],
        )
        self.assertNotIn("doesn’t say enough", reply.message)
        self.assertIsNone(reply.followup_notice)

    async def test_latest_keeps_ties_at_mixed_precision(self):
        def choose_aerial(payload: dict[str, Any]):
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

        def choose_first_edition(payload: dict[str, Any]):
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

    async def test_first_dataset_offers_the_equally_relevant_year_first(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        self.metadata[IDS[0]]["resources"] = [
            resource(2, "levels 2019", "CSV"),
            resource(3, "levels 2022", "CSV"),
        ]
        self.read_files()
        self.backend.plan = {"kind": "record_question"}
        request = TurnRequest(
            query="Which CSV is on the first dataset?",
            state={
                "topic": "groundwater levels",
                "time": {"start": "2022", "end": "2022"},
            },
            previous_dataset_ids=[IDS[0]],
        )
        reply = await self.engine.turn(request, "test")
        self.assertEqual(
            ["levels 2022"], [s.name for s in reply.catalog_sources]
        )

    async def test_commit_remembers_catalog_question_and_focused_record(self):
        session = Session(
            1,
            has_previous_results=True,
            previous_dataset_ids=tuple(IDS[:2]),
            version=1,
        )
        reply = await self.turn("Where are its images?", None, ids=IDS[:2])
        _commit(session, reply, TurnRequest(query="Where are its images?"))
        self.assertEqual("Where are its images?", session.record_question)
        self.choose("鳥類圖板", "format")
        reply = await self.turn("第二筆", ids=IDS[:2])
        _commit(session, reply, TurnRequest(query="第二筆"))
        self.assertEqual(3, session.version)
        self.assertEqual(IDS[1], session.focused_dataset_id)
        self.assertIsNone(session.record_question)
        self.assertTrue(session.has_previous_results)
