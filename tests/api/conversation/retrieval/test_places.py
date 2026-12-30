"""Check how nearby and foreign places affect the search area."""

from unittest.mock import patch

from depositarai.api.retrieval.facets import FacetLabels
from tests.api.conversation.fixtures.search import SearchCase
from tests.support.dataset_fixtures import (
    PLAN,
    ConversationHTTPFixture,
    searched_as_text,
)


class ColleagueSearchTests(SearchCase):
    def test_nearby_and_nearest_stations_use_the_same_named_area(self):
        cases = (
            ("找淡水區附近的測站", "near:65000100"),
            ("找淡水區最近的測站", "near:65000100"),
            ("找離淡水區最近的水文測站", "near:65000100"),
            ("座標 (25.05, 121.5) 最近的測站", "near:65000020"),
        )
        with patch.object(FacetLabels, "supports_place", True):
            for query, area in cases:
                with self.subTest(query=query):
                    self.backend.calls.clear()
                    self.backend.plan = {
                        **PLAN,
                        "topic": "測站",
                        "roles": {"1": "include"},
                    }
                    reply = self.turn(query)
                    self.assertEqual("ok", reply["status"])
                    self.assertEqual(area, reply["state"]["place"])
                    self.assertEqual(
                        area, reply["search"]["applied_conditions"]["place"]
                    )
                    self.assertNotIn("未套用", "".join(reply["notices"]))
                    self.assertNotIn("followup_notice", reply)

    def test_explicit_foreign_replacement_clears_committed_area(self):
        fixture = ConversationHTTPFixture(self)
        fixture.backend.plan = {
            **PLAN,
            "kind": "refine",
            "topic": "北海道雨量",
            "roles": {"北海道": "include"},
        }
        with patch.object(FacetLabels, "supports_place", True):
            response = fixture.turn(
                query="改成北海道",
                state={"topic": "雨量", "place": "region:北部"},
            )
        self.assertEqual(200, response.status_code, response.text)
        retrieve = next(
            body for op, body, _ in fixture.backend.calls if op == "retrieve"
        )
        self.assertEqual(
            ("北海道 雨量", {}), (retrieve["query"], retrieve["conditions"])
        )

    def test_relative_follow_up_keeps_one_verified_anchor(self):
        with patch.object(FacetLabels, "supports_place", True):
            for query, state, area in (
                (
                    "Show me water quality stations nearby.",
                    {"topic": "池上鄉灌溉水圳"},
                    "near:10014060",
                ),
                (
                    "Show me water quality stations nearby.",
                    {"topic": "Hualien County river surveys"},
                    "near:10015",
                ),
                (
                    "同一帶也找水質測站",
                    {"topic": "河道地圖", "place": "prefer:65000100"},
                    "near:65000100",
                ),
                (
                    "找附近的水質測站",
                    {"topic": "水源地", "place": "near:65000200"},
                    "near:65000200",
                ),
            ):
                with self.subTest(query=query, state=state):
                    english = query.isascii()
                    self.backend.plan = {
                        "kind": "new_search",
                        "topic": "water stations" if english else "水質測站",
                        "roles": {"1": "include"},
                    }
                    reply = self.turn(query, state=state)
                    self.assertEqual("ok", reply["status"])
                    self.assertEqual(area, reply["state"]["place"])
                    self.assertEqual(
                        area, reply["search"]["applied_conditions"]["place"]
                    )

    def test_two_unfilterable_places_keep_both_with_a_notice(self):
        topic = "台北市 宜蘭縣 雨量"
        self.backend.plan = {
            **PLAN,
            "topic": topic,
            "roles": {"台北市": "include", "宜蘭縣": "include"},
        }
        for query in (
            "找台北市和宜蘭縣的雨量資料",
            "台北市跟宜蘭縣雨量資料",
            "台北市和宜蘭縣，哪個資料集有雨量？",
            "台北市和宜蘭縣比較新的雨量資料",
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                reply = self.turn(query)
                self.assertEqual("ok", reply["status"])
                self.assertEqual(
                    [searched_as_text("台北市", "宜蘭縣")],
                    reply["notices"],
                )
                self.assertNotIn("followup_notice", reply)
                self.assertNotIn("comparison_visible_count", reply)
                (retrieval,) = [
                    p for op, p, _ in self.backend.calls if op == "retrieve"
                ]
                self.assertTrue(retrieval["query"].startswith(topic))
                self.assertNotIn("place", retrieval["conditions"])
