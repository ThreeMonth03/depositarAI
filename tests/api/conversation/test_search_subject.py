import unittest
from typing import Any
from unittest.mock import patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.types import TurnRequest
from tests.support.dataset_fixtures import (
    PLAN,
    ConversationFixture,
)

from .fixtures.records import KAOHSIUNG, SETTINGS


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
