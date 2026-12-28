import json
import tempfile
import unittest
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from depositarai import eligibility
from depositarai.api.conversation import actions, catalog_answers
from depositarai.api.conversation.catalog_answers import (
    Resource,
    render_answer,
)
from depositarai.api.conversation.cues import stated_rank
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.execute.periods import (
    adjacent_request,
    adjacent_resources,
)
from depositarai.api.conversation.file_versions import filename_version
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval.schemas import ResourceLink
from depositarai.api.shared.config import Settings
from depositarai.api.shared.dates import Interval
from depositarai.catalog.resources import resource_url
from depositarai.catalog.search_terms import search_terms
from depositarai.website_backend.sessions import Session
from depositarai.website_backend.turn import _commit
from tests.support.dataset_fixtures import (
    IDS,
    PLAN,
    REFUSAL_CALLS,
    ConversationFixture,
    browse_bundle,
    evidence_document,
    formats,
    result,
)
from tests.support.dataset_fixtures import resource as format_evidence

from .test_catalog_counts import in_memory

KAOHSIUNG = "64000"
SETTINGS = Settings("a" * 40, "b" * 64, Path("/catalog"), Path("/unused"))


def resource(index: int, name: str, fmt: str, **fields: Any):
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


def about_dataset(
    query: str, record: int | None = 1, kind: str = "record_question"
):
    """Plan a question about a shown dataset.

    The program itself reads a position such as 第二筆, so a request with one
    doesn't ask for the number.
    """
    return {"kind": kind} | ({} if stated_rank(query) else {"record": record})


def selection(
    *citations: tuple[int, Sequence[str]],
    status: str = "answer",
    order: str = "as_selected",
):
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
        self.sealed = self.start_patch(
            "depositarai.api.conversation.catalog_answers.sealed_bundle"
        )
        self.bundle = self.sealed.return_value = SimpleNamespace(
            documents=self.docs,
            by_id={row["dataset_id"]: row for row in self.docs},
            condition_metadata={
                row["dataset_id"]: {
                    "title": row["title"],
                    "resource_evidence": [
                        format_evidence(item["url"], item["format"])
                        for item in self.resources[row["dataset_id"]]
                    ],
                }
                for row in self.docs
            },
        )
        corpus = self.start_patch(
            "depositarai.api.conversation.catalog_answers.catalog_display_metadata"
        )
        corpus.return_value = {
            key: {"resources": value} for key, value in self.resources.items()
        }
        self.metadata = corpus.return_value
        self.selection = selection((1, ["format"]))
        backend_call = self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "conversation_catalog_answer":
                self.backend.calls.append((operation, payload, timeout))
                return (
                    self.selection(payload)
                    if callable(self.selection)
                    else (self.selection)
                )
            return await backend_call(operation, payload, timeout)

        self.backend.call = call

    def start_patch(self, target: str):
        mock = patch(target)
        self.addCleanup(mock.stop)
        return mock.start()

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
        evidence = self.bundle.condition_metadata[IDS[0]]["resource_evidence"]
        for n in range(10):
            files.append(resource(2, f"Table {n}", "CSV"))
            evidence.append(format_evidence(declared="CSV"))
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
        evidence.append(format_evidence())
        self.docs[0]["resource_count"] = len(files)
        reply = await self.turn(question)
        self.assertIn("16 files", reply.message)
        self.assertIn("can’t tell how many are CSV", reply.message)

    async def test_file_count_respects_withdrawal(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        self.start_patch(
            "depositarai.api.conversation.catalog_answers.still_eligible"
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
        for question in (
            "第一筆有涵蓋臺北市嗎？",
            "Does the first dataset cover Taipei City?",
        ):
            with self.subTest(question=question):
                reply = await self.turn(question)
                self.assertIn("臺北市", reply.message)
                self.assertEqual([], reply.catalog_sources)
                self.assert_calls("scope", "conversation_plan")
        row["inferred_county"] = "64000"
        reply = await self.turn("Does it cover Tamsui District?")
        self.assertIn("it doesn’t cover 新北市淡水區", reply.message)

    async def test_a_record_question_checks_the_town_before_selecting_files(
        self,
    ):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        row = self.bundle.condition_metadata[IDS[0]]
        for code, answer in (
            (None, "The catalog only says"),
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
            "摘自資源說明 — 測站點位 — 供繪製樣站位置。", reply.message
        )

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
        self,
        query: str,
        record: int | None = 1,
        *,
        ids: Sequence[str] = IDS[:1],
        plan: dict[str, Any] | None = None,
        **context: Any,
    ):
        self.backend.calls.clear()
        self.backend.plan = plan or about_dataset(query, record)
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

    def choose(self, wanted: str, *fields: str):
        def selected(payload: dict[str, Any]):
            number = next(
                row["number"]
                for row in payload["resources"]
                if wanted in row["name"]
            )
            return selection((number, fields))

        self.selection = selected

    def shown(self):
        """Return the titles that the planner saw, by their number."""
        return json.loads(self.backend.calls[1][1]["message"])["shown"]

    def assert_calls(self, *names: str):
        self.assertEqual(list(names), [op for op, *_ in self.backend.calls])

    async def adjacent_turn(
        self, query: str, period: str | None = None, **kwargs: Any
    ):
        if period is not None:
            self.bundle.condition_metadata[IDS[0]]["temporal"] = {
                "start": period,
                "end": period,
            }
        with patch.object(actions, "sealed_bundle", return_value=self.bundle):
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
            "depositarai.api.conversation.catalog_answers.withdrawals"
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
            ("第九筆是什麼格式？", "序號"),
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
            "depositarai.api.conversation.catalog_answers.still_eligible"
        ).return_value = False
        reply = await self.turn("這筆有什麼附件")
        self.assertEqual("catalog_reference", reply.reason)
        self.assertEqual([], reply.catalog_sources)
        self.assertNotIn("河口", reply.message)
        # Asking for its number again would only repeat this reply.
        self.assertNotIn("序號", reply.message)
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
            "Where is the handout on the second card?", ids=IDS[:2]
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

    async def test_search_targets_verified_resources_without_an_answer_call(
        self,
    ):
        self.backend.plan = {
            **PLAN,
            "topic": "河口監測",
            "roles": {"CSV": "include"},
        }
        request = TurnRequest(query="找河口監測的測站點位 CSV")
        reply = await self.engine.turn(request, "test")
        self.assertEqual("ok", reply.status)
        matched = [
            link
            for card in reply.search.cards
            for link in card.matched_resources
        ]
        self.assertEqual(["測站點位"], [link.name for link in matched])
        more = ConditionEditRequest(
            edit={"op": "repeat"},
            state=reply.state,
            retrieval_text=reply.retrieval_text,
            previous_message=request.query,
        )
        longer = await self.engine.turn(more, "test")
        self.assertEqual(reply.search.cards, longer.search.cards)
        self.assertNotIn(
            "conversation_catalog_answer",
            [op for op, *_ in self.backend.calls],
        )

    async def test_fourth_csv_matches_the_year_kept_on_repeat(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        topic = "groundwater levels"
        names = [
            f"groundwater_levels_{year}.csv" for year in range(2019, 2023)
        ]
        self.docs[0].update(title=topic, resource_count=4)
        self.metadata[IDS[0]]["resources"] = [
            resource(i, name, "CSV") for i, name in enumerate(names, 2)
        ]
        self.bundle.condition_metadata[IDS[0]] = evidence_document(
            *(format_evidence(declared="CSV") for _ in names),
            start="2019",
            end="2022",
        )
        self.backend.plan = {
            **PLAN,
            "topic": topic,
            "roles": {"CSV": "include", "2022": "include"},
        }
        first = await self.engine.turn(
            TurnRequest(query="groundwater levels 2022 CSV"), "test"
        )
        self.assertEqual("2022", first.state.time.start)
        self.assertEqual(names[-1], self.link_names(first)[0])
        repeat = ConditionEditRequest(
            edit={"op": "repeat"},
            state=first.state,
            retrieval_text=first.retrieval_text,
            previous_message="groundwater levels CSV",
        )
        again = await self.engine.turn(repeat, "test")
        self.assertEqual(names[-1], self.link_names(again)[0])

    async def test_file_year_breaks_ties_after_topic_and_format(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        request = self.csv_browse()
        names = ["tide 2019", "level 2019", "level 2020", "level"]
        files = [resource(i, name, "CSV") for i, name in enumerate(names, 1)]
        files[-1].update(file_name="2019-2023.csv")
        files.append(resource(5, "level 2022", "PDF"))
        self.metadata[IDS[2]]["resources"] = files
        self.sealed.return_value.condition_metadata[IDS[2]] = (
            evidence_document(
                *(format_evidence(declared=row["format"]) for row in files),
                start="2019",
                end="2025",
            )
        )
        for period, expected in (
            (None, names[:3]),
            (Interval(start="2025", end="2025"), names[:3]),
            (Interval(start="2019", end="2020"), names[:3]),
            (
                Interval(start="2022", end="2022"),
                [names[0], names[3], names[1]],
            ),
        ):
            with self.subTest(period=period):
                repeat = request.model_copy(
                    update={
                        "state": request.state.updated({"time": period}),
                        "previous_message": "tide CSV",
                    }
                )
                reply = await self.engine.turn(repeat, "test")
                self.assertEqual(expected, self.link_names(reply))

    async def test_first_dataset_offers_the_equally_relevant_year_first(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        self.metadata[IDS[0]]["resources"] = [
            resource(2, "levels 2019", "CSV"),
            resource(3, "levels 2022", "CSV"),
        ]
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

    async def test_csv_links_survive_a_year_change_and_load_more(self):
        self.backend.plan = {
            **PLAN,
            "topic": "河口監測",
            "roles": {"CSV": "include"},
        }
        first = await self.engine.turn(
            TurnRequest(query="河口監測 CSV"), "test"
        )
        self.backend.plan = {"kind": "refine", "roles": {"1": "include"}}
        for query in ("2024 only", "只要 2024 年"):
            with self.subTest(query):
                reply = await self.engine.turn(
                    TurnRequest(query=query, state=first.state), "test"
                )
                self.assertEqual(["CSV"], reply.state.formats.include)
                self.assertEqual("2024", reply.state.time.start)
                more = ConditionEditRequest(
                    edit={"op": "repeat"},
                    state=reply.state,
                    retrieval_text=reply.retrieval_text,
                    previous_message=query,
                )
                longer = await self.engine.turn(more, "test")
                for page in (reply, longer):
                    self.assertEqual(["測站點位"], self.link_names(page))

    @staticmethod
    def link_names(reply: TurnResponse):
        assert reply.search is not None
        return [
            link.name
            for card in reply.search.cards
            for link in card.matched_resources
        ]

    async def test_a_filter_without_a_message_ranks_files_by_topic(self):
        files = self.resources[IDS[0]]
        files.insert(0, resource(1, "鳥類", "CSV"))
        evidence = self.bundle.condition_metadata[IDS[0]]["resource_evidence"]
        evidence.insert(0, format_evidence(files[0]["url"], "CSV"))
        request = ConditionEditRequest(
            edit={
                "op": "add",
                "value": {
                    "group": "formats_include",
                    "values": ["CSV"],
                    "mode": "any",
                },
            },
            state={"topic": "測站點位"},
        )
        reply = await self.engine.turn(request, "test")
        self.assertEqual(["測站點位", "鳥類"], self.link_names(reply))

    async def test_filter_row_links_only_an_included_format(self):
        for value, expected in (
            (
                {"group": "formats_include", "values": ["CSV"], "mode": "any"},
                ["測站點位"],
            ),
            ({"group": "formats_exclude", "values": ["CSV"]}, []),
        ):
            with self.subTest(value):
                request = ConditionEditRequest(
                    edit={"op": "add", "value": value},
                    state={"topic": "河口監測"},
                )
                reply = await self.engine.turn(request, "test")
                self.assertEqual("ok", reply.status)
                self.assertEqual(expected, self.link_names(reply))

    def csv_browse(self):
        bundle = self.sealed.return_value = browse_bundle()
        self.start_patch(
            "depositarai.api.conversation.execute.periods.sealed_bundle"
        ).return_value = bundle
        self.metadata[IDS[2]] = {
            "resources": [resource(3, "潮位", "CSV")],
        }
        bundle.condition_metadata[IDS[2]] = evidence_document(
            format_evidence(declared="CSV")
        )
        return ConditionEditRequest(
            edit={"op": "repeat"},
            state={"browse": True, "formats": formats(["CSV"])},
        )

    async def test_browsing_by_format_links_the_matching_file(self):
        request = self.csv_browse()
        reply = await self.engine.turn(request, "test")
        (card,) = reply.search.cards
        self.assertEqual(
            ["潮位"], [link.name for link in card.matched_resources]
        )

    async def test_withdrawal_during_link_lookup_fails_the_search(self):
        browse = self.csv_browse()
        ranked = ConditionEditRequest(
            edit={"op": "repeat"},
            state={"topic": "河口監測", "formats": formats(["CSV"])},
        )
        for request, key in ((browse, IDS[2]), (ranked, IDS[1])):
            with self.subTest(key=key):
                if request is ranked:
                    self.sealed.return_value = self.bundle
                entry = {
                    "evidence": "manual",
                    "observed_at": "2026-01-01T00:00:00Z",
                }
                await self.check_link_race(
                    request,
                    key,
                    eligibility.encode(2, {key: entry}),
                    after_lookup=False,
                )

    async def test_unreadable_withdrawals_after_link_lookup_fail_search(self):
        await self.check_link_race(
            self.csv_browse(), IDS[2], b"invalid", after_lookup=True
        )

    async def check_link_race(
        self,
        request: ConditionEditRequest,
        key: str,
        replacement: bytes,
        *,
        after_lookup: bool,
    ):
        lookup = catalog_answers.resource_links
        with tempfile.TemporaryDirectory() as root:
            settings = replace(SETTINGS, eligibility_root=Path(root))
            service = ConversationEngine(settings, self.backend)
            path = Path(root) / eligibility.FILE_NAME
            path.write_bytes(eligibility.encode(1, {}))
            first = await service.turn(request, "test")
            self.assertEqual("ok", first.status)
            self.assertIn(
                key, [card.dataset_id for card in first.search.cards]
            )

            def change_list(*args: Any):
                if not after_lookup:
                    path.write_bytes(replacement)
                links = lookup(*args)
                if after_lookup:
                    path.write_bytes(replacement)
                return links

            with patch.object(catalog_answers, "resource_links", change_list):
                reply = await service.turn(request, "test")
            self.assertEqual("unavailable", reply.status)
            self.assertIsNone(reply.search)

    async def test_csv_links_follow_evidence_on_browse_and_year_edit(self):
        request = self.csv_browse()
        wrong = "https://example.test/wrong.pdf"
        right = "https://example.test/right.csv"
        self.metadata[IDS[2]]["resources"] = [
            resource(3, "wrong", "CSV", url=wrong),
            resource(4, "right", "", url=right),
        ]
        self.sealed.return_value.condition_metadata[IDS[2]] = (
            evidence_document(
                format_evidence(wrong, "CSV", "PDF"),
                format_evidence(right),
                start="2020",
                end="2025",
            )
        )
        first = await self.engine.turn(request, "test")
        edit = ConditionEditRequest(
            edit={
                "op": "add",
                "value": {
                    "group": "time",
                    "start_year": 2024,
                    "end_year": 2024,
                },
            },
            state=first.state,
        )
        changed = await self.engine.turn(edit, "test")
        for reply in (first, changed):
            with self.subTest(state=reply.state):
                self.assertEqual("ok", reply.status)
                (card,) = reply.search.cards
                self.assertEqual("match", card.condition_parts["formats"])
                self.assertEqual(["right"], self.link_names(reply))

    async def test_multiple_formats_need_one_named_in_the_message(self):
        state = {
            "topic": "河口監測",
            "formats": formats(["CSV", "PDF"]),
        }
        self.backend.plan = {"kind": "refine"}
        for query, expected in (("2024 only", []), ("CSV", ["測站點位"])):
            with self.subTest(query):
                reply = await self.engine.turn(
                    TurnRequest(query=query, state=state), "test"
                )
                self.assertEqual(expected, self.link_names(reply))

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


class ResourceMatchingTests(unittest.TestCase):
    def test_where_to_look_uses_the_visitors_spelling(self):
        row = Resource(
            "臺北空氣品質",
            "CSV",
            None,
            False,
            "",
            "",
            "",
            None,
            None,
            None,
            "sample",
        )
        question = "台北空氣品質"
        self.assertIs(catalog_answers._named_resource(question, [row]), row)
        self.assertGreater(
            catalog_answers._relevance(row, search_terms(question)), 0
        )

    def test_adjacent_period_uses_the_full_span_of_annual_files(self):
        rows = [
            Resource(
                name=f"rain_{year}.csv",
                format="CSV",
                link=None,
                has_file_url=False,
                description="",
                created="",
                modified="",
                size=None,
                version_date=None,
                version_tag=None,
                family=f"rain{year}csv",
            )
            for year in range(2020, 2029)
        ]
        for start, end in (
            ("2023", "2025"),
            ("2023-01", "2025-12"),
            ("2023-01-01", "2025-12-31"),
        ):
            metadata = {"temporal": {"start": start, "end": end}}
            for query, expected in (
                ("這份的前一期是哪個檔案？", rows[:3]),
                ("這份的下一期是哪個檔案？", rows[-3:]),
            ):
                with self.subTest(start=start, query=query):
                    direction = adjacent_request(query)
                    assert direction is not None
                    matches = adjacent_resources(
                        query, rows, metadata, [], *direction
                    )
                    self.assertEqual(expected, [row for row, _ in matches])

    def test_latest_keeps_both_formats_and_their_requested_fields(self):
        doc = result(1, 1.0)
        rows = []
        for number, (name, fmt) in enumerate(
            [("rain_v1", "CSV"), ("rain_v2", "CSV"), ("rain_v2", "PDF")]
        ):
            day, tag, family = filename_version(name)
            link = ResourceLink(
                name=name,
                format=fmt,
                url=resource_url(doc["url"], IDS[number]),
            )
            rows.append(
                Resource(
                    name, fmt, link, True, "", "", "", 123, day, tag, family
                )
            )
        csv, pdf = (2, ["size"]), (3, ["format"])
        for citations in ((csv, pdf), (pdf, csv)):
            with self.subTest(citations=citations):
                status, text, links = render_answer(
                    selection(*citations, order="latest"),
                    (doc, {}, None, rows, tuple(rows)),
                    "Latest files?",
                    True,
                )
                self.assertEqual("answer", status)
                self.assertCountEqual(
                    ["CSV", "PDF"], [link.format for link in links]
                )
                self.assertNotIn("rain_v1", text)
                self.assertEqual(1, text.count("Size (bytes) — 123"))
                self.assertIn("Catalog format — PDF", text)

        # Tied CSV versions must leave room for the other cited format.
        tied = [*rows, *([rows[1]] * 7)]
        _, _, links = render_answer(
            selection(csv, pdf, order="latest"),
            (doc, {}, None, rows, tuple(tied)),
            "Latest files?",
            True,
        )
        self.assertEqual(8, len(links))
        self.assertIn("PDF", [link.format for link in links])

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


class SearchSubjectTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend = ConversationFixture()
        self.engine = ConversationEngine(SETTINGS, self.backend)

    async def turn(self, query: str, current: str = "", **plan: Any):
        self.backend.plan = {**PLAN, **plan}
        request = TurnRequest(query=query, state={"topic": current})
        return await self.engine.turn(request, "test")

    async def test_station_and_conditions_survive_the_same_turn(self):
        reply = await self.turn(
            "只查下游2021年，要 CSV",
            "雙溪站 流速",
            kind="replace",
            topic="雙溪站下游2021年流速",
            roles={"2021年": "include", "CSV": "include"},
        )
        self.assertEqual("ok", reply.status)
        self.assertEqual("雙溪站下游 流速", reply.state.topic)
        self.assertEqual("2021", reply.state.time.start)
        self.assertEqual(["CSV"], reply.state.formats.include)

    async def test_new_object_keeps_area_and_explicit_year(self):
        reply = await self.turn(
            "Can you switch to juvenile fish? 2021 works.",
            "Orchid Island reef survey",
            kind="replace",
            topic="Orchid Island juvenile fish",
            roles={"2021": "include"},
        )
        self.assertEqual("Orchid Island juvenile fish", reply.state.topic)
        self.assertEqual("2021", reply.state.time.start)

    @patch("depositarai.api.retrieval.facets.FacetLabels.supports_place", True)
    async def test_area_update_preserves_or_replaces_the_subject(self):
        for query, old, kind, place, area, subject in (
            (
                "放寬到全高雄，有網頁上看的嗎",
                "旗津港 舊航圖",
                "replace",
                "高雄",
                f"prefer:{KAOHSIUNG}",
                "舊航圖",
            ),
            (
                "我想看清代街屋，改成鹿港鎮，不限檔案",
                "埤頭 農業",
                "new_search",
                "鹿港鎮",
                "prefer:10007020",
                "清代街屋",
            ),
            (
                "改成鹿港鎮，同一帶也找地圖",
                "旗津港 舊航圖",
                "replace",
                "鹿港鎮",
                "near:10007020",
                "舊航圖",
            ),
        ):
            with self.subTest(query=query):
                reply = await self.turn(
                    query,
                    old,
                    kind=kind,
                    topic=f"{place}的{subject}",
                    roles={place: "include"},
                )
                self.assertEqual("ok", reply.status)
                self.assertEqual(subject, reply.state.topic)
                self.assertEqual(area, reply.state.place)

    async def test_historical_preference_stays_in_the_retrieval_query(self):
        reply = await self.turn(
            "Find a Qing dynasty coast map, especially Yongzheng.",
            topic="Qing dynasty coast map Yongzheng",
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
            reply = await self.turn(query, kind="new_search", topic="濕地")
            self.assertEqual(expected, reply.status)
            if expected == "ok":
                self.assertEqual("濕地", reply.state.topic)
        self.backend.scope = {"decision": "out_of_scope"}
        self.assertEqual(
            "rejected", (await self.turn("請幫我做插圖簡報")).status
        )
