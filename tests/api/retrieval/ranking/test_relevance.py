"""Check how verified evidence and score thresholds give a card relevance."""

from pydantic import ValidationError

from depositarai.api.retrieval.candidates import SearchHints
from depositarai.api.retrieval.schemas import (
    RetrievalRequest,
    RetrievalResponse,
)
from depositarai.reranker.contract import rank_scores
from tests.api.retrieval.fixtures.ranking import RetrievalCase
from tests.support.dataset_fixtures import IDS, formats, report


class RetrievalTests(RetrievalCase):
    async def test_calibrated_band_checks_the_floor_and_the_top_score(self):
        self.backend.retrieval = report("氣候", count=3)
        for scores, expected in (
            ([9.0, 1.0, 0.99], 2),
            ([-9.0, -10.0, -10.01], 2),
            ([-10.01, -11.0, -12.0], 0),
        ):
            with self.subTest(scores=scores):
                self.backend.rerank = rank_scores(scores)
                result = await self.engine.search(
                    RetrievalRequest(query="氣候", top_k=3), "test"
                )
                response = RetrievalResponse.model_validate(result)
                self.assertEqual(expected, response.relevant_count)
                self.assertEqual(scores, response.rerank_scores)
                self.assertNotIn(
                    "rerank_relevance_cutoff", response.model_dump()
                )

        self.backend.rerank = rank_scores([9.0, 1.0, 0.99])
        result = await self.engine.search(
            RetrievalRequest(query="氣候", top_k=3), "test"
        )
        for update in (
            {"relevant_count": 1},
            {"rerank_scores": [9.0, 0.99, 1.0]},
        ):
            with (
                self.subTest(update=update),
                self.assertRaisesRegex(
                    ValidationError, "rerank scores disagree with ranking"
                ),
            ):
                RetrievalResponse.model_validate({**result, **update})

    async def test_first_band_uses_verified_subject_and_coverage(self):
        subject = "台灣海龜目擊紀錄"
        title = "海洋生物調查 - 台灣海龜目擊紀錄"
        cases = (
            (title, "海蛙目擊紀錄", "match", True),
            ("海洋生物調查 - 日本海龜目擊紀錄", title, "match", False),
            ("海洋生物調查 - 台灣海豚目擊紀錄", title, "match", False),
            (title, "台灣海龜目擊紀錄摘要", "match", False),
            (title, "海蛙目擊紀錄", "unknown", False),
        )
        for first_title, second_title, state, qualifies in cases:
            with self.subTest(
                first=first_title, second=second_title, state=state
            ):
                conditions = {
                    "time": {"start": "2018", "end": "2018"},
                    "formats": formats(["CSV"]),
                }
                self.backend.retrieval = report(
                    subject, count=2, conditions=conditions
                )
                first, second = self.backend.retrieval["results"]
                first.update(
                    title=first_title,
                    temporal_coverage={
                        "start": "2010-03-23",
                        "end": "2021-12-29",
                        "status": "complete",
                        "source": "metadata",
                    },
                    resource_formats=["CSV"] if state == "match" else [],
                )
                second.update(title=second_title, resource_formats=["CSV"])
                self.backend.states = {IDS[0]: state, IDS[1]: "match"}
                self.backend.parts = {
                    IDS[0]: {"time": "match", "formats": state},
                    IDS[1]: {"time": "match", "formats": "match"},
                }
                self.backend.rerank = rank_scores([-14.0, -17.0])
                value = await self.engine.search(
                    RetrievalRequest(
                        query=subject, top_k=2, conditions=conditions
                    ),
                    "test",
                    hints=SearchHints(
                        literal_query="請找 2018 年台灣海龜目擊紀錄的 CSV"
                    ),
                )
                value.pop("_pinned_first", None)
                search = RetrievalResponse.model_validate(value)
                self.assertEqual(int(qualifies), search.relevant_count)
                self.assertEqual({-14.0, -17.0}, set(search.rerank_scores))

    async def test_resource_evidence_requires_positive_verified_subject(self):
        for query, spoken, conditions, count in (
            (
                "Cuc Phuong National Park",
                "Only WAV recordings from Cuc Phuong National Park.",
                {"formats": formats(["WAV"])},
                1,
            ),
            (
                "Cuc Phuong National Park",
                "Find WAV recordings from Ba Be National Park.",
                {"formats": formats(["WAV"])},
                0,
            ),
            (
                "Cuc Phuong National Park",
                "Cuc Phuong National Park 聲景",
                {},
                0,
            ),
            (
                "Cuc Phuong National Park",
                "Cuc Phuong National Park 聲景，不要 WAV",
                {"formats": formats(exclude=["WAV"])},
                0,
            ),
        ):
            with self.subTest(spoken=spoken):
                self.backend.retrieval = report(
                    query, count=2, conditions=conditions
                )
                first, second = self.backend.retrieval["results"]
                first["title"] = "Soundscape of Cuc Phuong National Park"
                second["title"] = "Soundscape of Ba Be National Park"
                self.backend.states = dict.fromkeys(IDS[:2], "match")
                self.backend.rerank = rank_scores([-15.0, -18.0])
                value = await self.engine.search(
                    RetrievalRequest(
                        query=query, top_k=2, conditions=conditions
                    ),
                    "test",
                    hints=SearchHints(literal_query=spoken),
                )
                value.pop("_pinned_first", None)
                search = RetrievalResponse.model_validate(value)
                self.assertEqual(count, search.relevant_count)
                self.assertEqual(IDS[:2], [c.dataset_id for c in search.cards])
                self.assertEqual([-15.0, -18.0], search.rerank_scores)

    async def test_exact_title_with_unknown_hard_condition_stays_weak(self):
        query = "Soundscape of Cuc Phuong National Park"
        conditions = {"formats": formats(["HEIC"])}
        self.backend.retrieval = report(query, count=2, conditions=conditions)
        self.backend.retrieval["results"][0]["title"] = query
        self.backend.states = {IDS[0]: "unknown", IDS[1]: "match"}
        self.backend.rerank = rank_scores([-15.0, 1.0])
        result = await self.engine.search(
            RetrievalRequest(query=query, top_k=2, conditions=conditions),
            "test",
        )
        search = RetrievalResponse.model_validate(result)
        self.assertEqual(1, search.relevant_count)
        self.assertEqual(IDS[1::-1], [c.dataset_id for c in search.cards])
        self.assertEqual([1.0, -15.0], search.rerank_scores)
