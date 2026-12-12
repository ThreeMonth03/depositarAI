import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from search.api.conversation.contract import TurnRequest
from search.api.conversation.engine import ConversationEngine
from search.api.shared.config import Settings
from search.tests.fixtures import (
    IDS,
    PLAN,
    ConversationFixture,
    include,
    result,
)
from search.web.sessions import Session
from search.web.turn import _commit


SETTINGS = Settings("a" * 40, "b" * 64, Path("/catalog"), Path("/unused"))


class CatalogueFollowupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend = ConversationFixture()
        self.engine = ConversationEngine(SETTINGS, self.backend)
        self.documents = [
            {
                **result(1, 1.0),
                "name": "atlas-745",
                "title": "Estuary oxygen survey at Amber Bay",
                "notes": (
                    "Field measurements from 2010 to 2012. "
                    "The printed atlas samples three surveys from the "
                    "original 1985–2020 series."
                ),
            },
            {
                **result(2, 0.5),
                "name": "simulation-312",
                "title": "Coastal circulation hindcast",
                "notes": "Hourly simulated currents on a one kilometre grid.",
            },
        ]
        self.bundle = SimpleNamespace(
            documents=self.documents,
            condition_metadata={
                IDS[0]: {
                    "resource_names": (
                        ("Field atlas", "PDF"),
                        ("station_coordinates", "CSV"),
                        ("union_lower_reaches", "CSV"),
                    )
                },
                IDS[1]: {
                    "resource_names": (("Monthly current grids", "CSV"),)
                },
            },
        )

    async def turn(self, query, *, ids=(), pending=None, state=None):
        request = TurnRequest(
            query=query,
            state=state or {},
            pending=pending,
            previous_dataset_ids=list(ids),
        )
        with patch(
            "search.api.conversation.catalog_answers.sealed_bundle",
            return_value=self.bundle,
        ):
            return await self.engine.turn(request, "test")

    @patch("search.api.retrieval.engine.RetrievalEngine.supports_place", True)
    async def test_catalog_fields_answer_without_search_or_condition_edits(
        self,
    ):
        state = {
            "topic": "Amber Bay survey",
            "formats": {"mode": "any", "include": ["PDF"], "exclude": []},
        }
        cases = (
            ("Is this dataset a report or a shapefile?", "Field atlas (PDF)"),
            ("Does this file list coordinates?", "station_coordinates (CSV)"),
            (
                "Does this file list coordinates for nearby gauges?",
                "station_coordinates (CSV)",
            ),
            (
                "Does this dataset cover the whole 1985–2020 period?",
                "samples three surveys",
            ),
            ("Where does the atlas layer come from?", "Field measurements"),
            ("What is the CSV for in this dataset?", "station_coordinates"),
        )
        for query, evidence in cases:
            with self.subTest(query=query):
                self.backend.calls.clear()
                reply = await self.turn(query, ids=(IDS[0],), state=state)
                self.assertEqual(
                    ("ok", "catalog_metadata"), (reply.status, reply.reason)
                )
                self.assertIn(evidence, reply.message)
                self.assertEqual(
                    state["formats"], reply.state.formats.model_dump()
                )
                self.assertIsNone(reply.search)
                self.assertEqual(
                    ["scope"], [op for op, *_ in self.backend.calls]
                )

    async def test_identifier_and_pending_reference_select_the_record(self):
        query = "Does the atlas-745 record include coordinates?"
        reply = await self.turn(query, ids=(IDS[1],))
        self.assertIn("Amber Bay", reply.message)
        reply = await self.turn("Is the second record CSV?", ids=IDS[:2])
        self.assertIn("Coastal circulation", reply.message)
        reply = await self.turn(
            "Which file covers the two reaches together?",
            pending="Looking for oxygen at Amber Bay estuary",
        )
        self.assertEqual("catalog_metadata", reply.reason)
        self.assertIn("union_lower_reaches", reply.message)

    async def test_catalog_comparison_names_the_distinct_sources(self):
        self.documents[1]["title"] = "臺灣近海環流模擬資料"
        self.backend.translation = {"topic_zh": "台灣近海環流模擬"}
        reply = await self.turn(
            "Could the coastal circulation hindcast replace this dataset?",
            ids=(IDS[0],),
        )
        self.assertEqual("catalog_metadata", reply.reason)
        self.assertIn("Field measurements", reply.message)
        self.assertIn("simulated currents", reply.message)
        self.assertEqual(
            ["scope", "conversation_translate"],
            [op for op, *_ in self.backend.calls],
        )

    async def test_withdrawal_or_unresolved_reference_does_not_trigger_search(
        self,
    ):
        with patch(
            "search.api.conversation.catalog_answers.withdrawals",
            return_value=SimpleNamespace(ids={IDS[0]}),
        ):
            reply = await self.turn(
                "Is this record a PDF?", ids=(IDS[0], IDS[1])
            )
        self.assertEqual("clarification_required", reply.status)
        self.assertIsNone(reply.search)
        self.assertEqual(["scope"], [op for op, *_ in self.backend.calls])

    async def test_catalog_scope_gate_still_rejects_unsafe(self):
        self.backend.scope = {"decision": "unsafe"}
        reply = await self.turn("Is this a PDF?", ids=(IDS[0],))
        self.assertEqual("unsafe", reply.reason)

    async def test_catalog_answer_preserves_the_bff_result_reference(self):
        reply = await self.turn("Is this record a PDF?", ids=(IDS[0],))
        session = Session(
            1,
            has_previous_results=True,
            previous_dataset_ids=(IDS[0],),
            version=1,
        )
        _commit(session, reply, "Is this record a PDF?")
        self.assertEqual(2, session.version)
        self.assertTrue(session.has_previous_results)
        self.assertEqual((IDS[0],), session.previous_dataset_ids)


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
                query, action="reject", topic=None, reason="off_topic"
            )
            self.assertEqual(expected, reply.status)
            if expected == "ok":
                self.assertEqual("濕地", reply.state.topic)
        self.backend.scope = {"decision": "out_of_scope"}
        self.assertEqual(
            "rejected", (await self.turn("請幫我做插圖簡報")).status
        )
