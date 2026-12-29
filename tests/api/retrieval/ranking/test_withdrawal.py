"""Check withdrawal at recall, condition verification and ranking."""

from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.retrieval import candidates
from depositarai.api.shared.backend import BackendFailure
from depositarai.reranker.contract import rank_scores
from tests.api.retrieval.fixtures.ranking import CSV, RetrievalCase
from tests.support.dataset_fixtures import IDS


class RetrievalTests(RetrievalCase):
    async def test_withdrawals_at_each_stage_of_a_search(self):
        def listed(*ids):
            return SimpleNamespace(ids=frozenset(ids))

        self.backend.rerank = rank_scores([1, 2, 3, 4, 5])
        await self.search(conditions=CSV)
        self.backend.calls.clear()
        with patch.object(
            candidates,
            "withdrawals",
            side_effect=[
                listed(IDS[0]),
                listed(IDS[0]),
                listed(*IDS[:2]),
                listed(*IDS[:2]),
            ],
        ):
            self.backend.states.pop(IDS[0])
            self.backend.rerank = rank_scores([1, 2, 3])
            result = await self.search(conditions=CSV)
        recall, checked, ranked = self.backend.calls
        self.assertEqual([IDS[0]], recall[1]["withdrawn"])
        self.assertEqual(IDS[1:5], checked[1]["ids"])
        self.assertEqual(3, len(ranked[1]["passages"]))
        self.assertEqual(3, result["candidate_count"])

    async def test_a_withdrawal_invalidates_a_failed_ranking(self):
        empty = SimpleNamespace(ids=frozenset())
        changed = SimpleNamespace(ids=frozenset({IDS[0]}))
        self.backend.rerank = BackendFailure("unavailable")
        with patch.object(
            candidates,
            "withdrawals",
            side_effect=[empty, empty, changed, changed],
        ):
            result = await self.search()
        self.assertEqual("unavailable", result["status"])
        self.assertFalse(result["cards"])

    async def test_a_withdrawal_during_ranking_stops_the_reply(self):
        empty = SimpleNamespace(ids=frozenset())
        changed = SimpleNamespace(ids=frozenset({IDS[0]}))
        with patch.object(
            candidates,
            "withdrawals",
            side_effect=[empty, empty, empty, changed],
        ):
            result = await self.search()
        self.assertEqual("unavailable", result["status"])
        self.assertFalse(result["cards"])
