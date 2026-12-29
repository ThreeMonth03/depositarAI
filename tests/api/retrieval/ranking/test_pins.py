"""Check when a name or title pins a dataset ahead of its score."""

import pytest

from depositarai.api.retrieval.candidates import SearchHints
from depositarai.api.retrieval.pins import catalog_time
from depositarai.api.retrieval.schemas import (
    RetrievalRequest,
    RetrievalResponse,
)
from depositarai.reranker.contract import rank_scores
from tests.api.retrieval.fixtures.ranking import RetrievalCase
from tests.support.dataset_fixtures import IDS, report


class RetrievalTests(RetrievalCase):
    async def test_unique_exact_lookup_survives_a_low_reranker_score(self):
        for query, duplicate, expected in (
            ("Can you locate dataset-3?", False, IDS[2]),
            ("Show me «Coastal atlas».", False, IDS[2]),
            ("Can you locate dataset-30?", False, IDS[0]),
            ("Can you locate x-dataset-3?", False, IDS[0]),
            ("Compare dataset-1 with dataset-3", False, IDS[0]),
            ("Compare dataset-2 with dataset-3", False, IDS[0]),
            ("Show me «Coastal atlas».", True, IDS[0]),
        ):
            with self.subTest(query=query, duplicate=duplicate):
                self.backend.retrieval = report(query, count=3)
                rows = self.backend.retrieval["results"]
                rows[2]["title"] = "Coastal atlas"
                if duplicate:
                    rows[1]["title"] = rows[2]["title"]
                self.backend.rerank = rank_scores([2.0, -7.0, -18.0])
                result = await self.engine.search(
                    RetrievalRequest(query=query, top_k=2), "test"
                )
                search = RetrievalResponse.model_validate(result)
                self.assertEqual(expected, search.cards[0].dataset_id)
                self.assertEqual(
                    2 if expected == IDS[2] else 1, search.relevant_count
                )
                if expected == IDS[2]:
                    self.assertEqual([-18.0, 2.0], search.rerank_scores)

    async def test_title_coverage_controls_below_cutoff_promotion(self):
        title = "Coastal Habitat Survey Atlas"
        for query, pinned in (
            (f"{title} maps", True),
            (f"{title} winter maps", False),
        ):
            with self.subTest(query=query):
                self.backend.retrieval = report(query, count=2)
                self.backend.retrieval["results"][1]["title"] = title
                self.backend.rerank = rank_scores([3.0, -16.0])
                reply = await self.engine.search(
                    RetrievalRequest(query=query), "test"
                )
                self.assertEqual(
                    IDS[int(pinned)], reply["cards"][0]["dataset_id"]
                )
        for title, long_query in (
            ("Coastal Atlas", "Coastal Atlas winter habitat migration"),
            ("沿岸生態圖冊", "沿岸生態圖冊冬季候鳥遷徙"),
        ):
            for query, score, pinned in (
                (long_query, -16.0, False),
                (long_query, 1.0, False),
                (title, -16.0, True),
            ):
                with self.subTest(query=query, score=score):
                    self.backend.retrieval = report(query, count=2)
                    self.backend.retrieval["results"][1]["title"] = title
                    self.backend.rerank = rank_scores([3.0, score])
                    request = RetrievalRequest(query=query, top_k=2)
                    reply = await self.engine.search(request, "test")
                    self.assertEqual(
                        IDS[int(pinned)], reply["cards"][0]["dataset_id"]
                    )
                    self.assertEqual(
                        2 if pinned or score > 0 else 1,
                        reply["relevant_count"],
                    )

    async def test_longer_title_and_oldest_identical_record_keep_the_pin(self):
        for title, short, query in (
            (
                "Coastal Habitat Atlas",
                "Coastal Habitat",
                "Show me Coastal Habitat Atlas.",
            ),
            ("沿岸潮間帶生態圖冊", "潮間帶生態", "請找沿岸潮間帶生態圖冊"),
            ("潮間帶魚", "潮間帶", "請找潮間帶魚"),
        ):
            for other in (short, title):
                with self.subTest(query=query, other=other):
                    self.backend.retrieval = report(query, count=2)
                    first, second = self.backend.retrieval["results"]
                    first.update(
                        title=other, metadata_created="2026-05-10T00:00:00"
                    )
                    second.update(
                        title=title, metadata_created="2020-01-01T00:00:00Z"
                    )
                    self.backend.rerank = rank_scores([4.0, -15.0])
                    request = RetrievalRequest(query=query, top_k=2)
                    reply = await self.engine.search(request, "test")
                    self.assertEqual(IDS[1], reply["cards"][0]["dataset_id"])

    async def test_literal_title_beats_a_copy_with_the_search_wrapper(self):
        for title, query in (
            ("Coastal Habitat Atlas", "Find Coastal Habitat Atlas"),
            ("沿岸潮間帶生態圖冊", "請找沿岸潮間帶生態圖冊"),
            ("臺灣空氣品質", "請找台灣空氣品質"),
        ):
            with self.subTest(query=query):
                self.backend.retrieval = report(query, count=2)
                copy, original = self.backend.retrieval["results"]
                copy["title"], original["title"] = query, title
                self.backend.rerank = rank_scores([4.0, -15.0])
                result = await self.engine.search(
                    RetrievalRequest(query=query), "test"
                )
                self.assertEqual(IDS[1], result["cards"][0]["dataset_id"])

    async def test_title_ending_in_dataset_beats_the_shorter_title(self):
        for title, short, query in (
            (
                "Coastal Habitat Dataset",
                "Coastal Habitat",
                "Find Coastal Habitat Dataset",
            ),
            ("沿岸生態資料集", "沿岸生態", "沿岸生態資料集"),
        ):
            with self.subTest(query=query):
                self.backend.retrieval = report(query, count=2)
                first, second = self.backend.retrieval["results"]
                first["title"], second["title"] = short, title
                self.backend.rerank = rank_scores([4.0, -15.0])
                result = await self.engine.search(
                    RetrievalRequest(query=query), "test"
                )
                self.assertEqual(IDS[1], result["cards"][0]["dataset_id"])

    async def test_count_matching_a_slug_does_not_pin_an_ordinary_result(self):
        for slug, expected in (("r-12", IDS[0]), ("r-123", IDS[1])):
            with self.subTest(slug=slug):
                query = f"Find {slug} rainfall measurements"
                self.backend.retrieval = report(query, count=2)
                row = self.backend.retrieval["results"][1]
                row["url"] = row["url"].replace(row["name"], slug)
                row["name"] = slug
                self.backend.rerank = rank_scores([2.0, -15.0])
                value = await self.engine.search(
                    RetrievalRequest(query=query), "test"
                )
                self.assertEqual(value["cards"][0]["dataset_id"], expected)
        query = "Find 76576 rainfall measurements"
        self.backend.retrieval = report(query, count=2)
        self.backend.retrieval["results"][1].update(
            name="76576", url="https://data.depositar.io/dataset/76576"
        )
        self.backend.rerank = rank_scores([2.0, -15.0])
        value = await self.engine.search(
            RetrievalRequest(query=query, top_k=2),
            "test",
            hints=SearchHints(exact_ids=()),
        )
        search = RetrievalResponse.model_validate(value)
        self.assertEqual(search.cards[0].dataset_id, IDS[0])
        self.assertEqual(search.relevant_count, 1)


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ("2020-01-02T03:04:05", "2020-01-02T03:04:05+00:00"),
        ("2020-01-02T03:04:05Z", "2020-01-02T03:04:05+00:00"),
        ("2020-01-02T03:04:05+08:00", "2020-01-02T03:04:05+08:00"),
        ("2020-01-02", "2020-01-02T00:00:00+00:00"),
        ("2020-13-02", None),
        ("", None),
    ],
)
def test_a_catalog_time_without_a_zone_is_utc(written: str, read: str):
    stamp = catalog_time(written)
    assert (stamp and stamp.isoformat()) == read
