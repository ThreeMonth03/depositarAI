"""Check which forms of a query recall and rank each language."""

import time
import unicodedata

from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.schemas import (
    RetrievalRequest,
    RetrievalResponse,
)
from tests.api.retrieval.fixtures.ranking import RetrievalCase
from tests.support.dataset_fixtures import IDS, report


class RetrievalTests(RetrievalCase):
    async def test_acronym_and_one_han_choose_the_ranking_text(self):
        for query, chinese in (
            ("GIS圖", True),
            ("ＧＩＳ圖", True),
            ("GIS地圖", True),
            ("GIS map", False),
            ("Taiwan 河", False),
            ("gis圖", False),
            ("A河", False),
            ("カ河", False),
        ):
            with self.subTest(query=query):
                self.mixed_scripts(query=query)
                request = RetrievalRequest(
                    query=query, query_zh="地圖", query_en=["map"]
                )
                await self.engine.search(request, "test")
                original = unicodedata.normalize("NFKC", query)
                expected = (
                    [("map", 2), (original, 2)]
                    if chinese
                    else [(original, 2), ("地圖", 2)]
                )
                self.assertEqual(expected, self.rerank_calls())
                self.assertEqual(
                    ["map" if chinese else "地圖"],
                    self.backend.calls[0][1]["alternates"],
                )

    async def test_chinese_rows_of_another_language_rank_in_chinese(self):
        # Each text scores its own rows: English rows under the query,
        # Chinese rows under its Chinese text, which they match better.
        for query in ("coral reef", "サンゴ礁", "coral reef 調查"):
            with self.subTest(query=query):
                self.engine = RetrievalEngine(self.backend, self.settings)
                self.mixed_scripts(
                    {query: [-1.0, -7.0], "珊瑚礁": [2.0, -8.0]}, query
                )
                self.backend.retrieval["results"][3]["title"] = "Reef"
                result = await self.engine.search(
                    RetrievalRequest(query=query, query_zh="珊瑚礁"), "test"
                )
                RetrievalResponse.model_validate(result)
                self.assertEqual(
                    [(query, 2), ("珊瑚礁", 2)], self.rerank_calls()
                )
                passages = [c[1]["passages"] for c in self.backend.calls[-2:]]
                self.assertIn("Coral reef fish survey", passages[0][0])
                self.assertIn("第 3 個氣候資料集", passages[1][0])
                self.assertEqual(
                    [IDS[2], IDS[0], IDS[1], IDS[3]],
                    [card["dataset_id"] for card in result["cards"]],
                )
                self.assertEqual(
                    [2.0, -1.0, -7.0, -8.0], result["rerank_scores"]
                )
                self.assertEqual(2, result["relevant_count"])
                self.assertEqual("applied", result["rerank_status"])
                self.assertIn("rerank", result["timing_ms"])

    async def test_mixed_language_passages_rank_by_score_across_calls(self):
        self.mixed_scripts({"coral reef": [-1.0, 1.0], "珊瑚礁": [3.0, 1.0]})
        order, scores = await self.engine.reranker.rank_passages(
            ["coral reef", "珊瑚礁", "coral reef", "珊瑚礁"],
            ["one", "two", "three", "four"],
            self.backend.call,
            time.monotonic() + 30,
        )
        self.assertEqual(scores, [-1.0, 3.0, 1.0, 1.0])
        self.assertEqual(order, [1, 2, 3, 0])

    async def test_english_rows_of_a_chinese_query_rank_in_english(self):
        # The first English form ranks English rows; the others never rank.
        self.mixed_scripts(
            {"coral reef": [2.0, -7.0], "珊瑚礁": [-1.0, -8.0]}, "珊瑚礁"
        )
        result = await self.engine.search(
            RetrievalRequest(
                query="珊瑚礁", query_en=["coral reef", "reef", "coral"]
            ),
            "test",
        )
        RetrievalResponse.model_validate(result)
        self.assertEqual(
            [("coral reef", 2), ("珊瑚礁", 2)], self.rerank_calls()
        )
        self.assertEqual(
            [IDS[0], IDS[2], IDS[1], IDS[3]],
            [card["dataset_id"] for card in result["cards"]],
        )
        self.assertEqual([2.0, -1.0, -7.0, -8.0], result["rerank_scores"])
        self.assertEqual(2, result["relevant_count"])

    async def test_a_query_also_retrieves_with_its_other_language_forms(
        self,
    ):
        for query, query_zh, query_en, alternates in (
            ("coral reef", "珊瑚礁 調查", [], ["珊瑚礁 調查"]),
            ("サンゴ礁", "珊瑚礁", [], ["珊瑚礁"]),
            ("珊瑚礁", None, ["coral reef", "reef"], ["coral reef", "reef"]),
            # Forms are normalized; case variants and the query add nothing.
            (
                "珊瑚礁",
                None,
                ["Coral  Reef", "coral reef", "珊瑚礁"],
                ["Coral Reef"],
            ),
            # Only forms in the other language: a Chinese query's Chinese
            # form and an English query's English forms are unused.
            ("珊瑚礁", "珊瑚礁調查", [], None),
            ("coral reef", None, ["reef"], None),
            ("coral reef", None, [], None),
            ("coral reef", "coral reef", [], None),
        ):
            with self.subTest(query=query, query_zh=query_zh, en=query_en):
                self.backend.calls.clear()
                self.backend.retrieval = report(query)
                await self.engine.search(
                    RetrievalRequest(
                        query=query, query_zh=query_zh, query_en=query_en
                    ),
                    "test",
                )
                payload = self.backend.calls[0][1]
                self.assertEqual(alternates, payload.get("alternates"))
                self.assertEqual(
                    {"query", "top_k", "conditions", "withdrawn"}
                    | ({"alternates"} if alternates else set()),
                    set(payload),
                )

    async def test_one_ranking_text_when_scripts_agree_or_none_is_given(self):
        for query, query_zh, query_en in (
            ("coral reef", None, []),
            ("coral reef", None, ["reef"]),
            ("珊瑚礁", "珊瑚礁調查", []),
            ("珊瑚礁調查 coral", "珊瑚礁", []),
        ):
            with self.subTest(query=query, query_en=query_en):
                self.mixed_scripts(query=query)
                result = await self.engine.search(
                    RetrievalRequest(
                        query=query, query_zh=query_zh, query_en=query_en
                    ),
                    "test",
                )
                self.assertEqual([(query, 4)], self.rerank_calls())
                self.assertEqual(
                    IDS[:4][::-1], [c["dataset_id"] for c in result["cards"]]
                )

    async def test_separate_rankings_without_scores_keep_retrieval_order(
        self,
    ):
        # Orders from separate calls cannot be compared without scores.
        self.mixed_scripts()
        result = await self.engine.search(
            RetrievalRequest(query="coral reef", query_zh="珊瑚礁"), "test"
        )
        self.assertEqual(2, len(self.rerank_calls()))
        self.assertEqual(IDS[:4], [c["dataset_id"] for c in result["cards"]])
        self.assertEqual("fallback", result["rerank_status"])
        self.assertEqual(["rerank_unavailable"], result["warnings"])
        self.assertIsNone(result["relevant_count"])
