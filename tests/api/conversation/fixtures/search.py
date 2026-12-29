"""Exercise a search through the conversation HTTP fixture."""

import unittest
from collections.abc import Sequence
from typing import Any

from depositarai.reranker.contract import rank_scores
from tests.support.dataset_fixtures import ConversationHTTPFixture


class SearchCase(unittest.TestCase):
    def setUp(self):
        self.fixture = ConversationHTTPFixture(self)
        self.backend = self.fixture.backend

    def turn(self, query: str, **body: Any):
        reply = self.fixture.turn(query=query, **body)
        self.assertEqual(200, reply.status_code, reply.text)
        return reply.json()

    def score(self, scores: Sequence[float]):
        original = self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            return rank_scores(scores) if operation == "rerank" else value

        self.backend.call = call
