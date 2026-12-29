"""Run retrieval with a fake backend, one session and a controllable clock."""

import contextlib
import time
import unittest
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.schemas import (
    RetrievalRequest,
    RetrievalResponse,
)
from depositarai.api.shared.admission import ScoreCacheSessionKey
from depositarai.api.shared.config import Settings
from depositarai.reranker.contract import rank_scores
from tests.support.dataset_fixtures import RetrievalFixture, report

CSV = {"formats": {"include": ["CSV"]}}
# All tests share this session, so it must outlast a slow run of the suite.
SESSION = ScoreCacheSessionKey(
    "d" * 64, int(time.time() * 1000) + 24 * 3_600_000
)


@contextlib.contextmanager
def clock_for_request(seconds: Sequence[float]):
    """One clock for the whole request and for the ranking inside it."""
    clock = SimpleNamespace(monotonic=lambda: seconds[0])
    with (
        patch("depositarai.api.retrieval.search_run.time", clock),
        patch("depositarai.api.retrieval.rerank.time", clock),
    ):
        yield


class RetrievalCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend = RetrievalFixture()
        self.settings = Settings(
            "a" * 40, "b" * 64, Path("/catalog"), Path("/key"), True
        )
        self.engine = RetrievalEngine(self.backend, self.settings)

    async def search(self, **request: Any):
        result = await self.engine.search(
            RetrievalRequest(query="氣候", **request), "test", SESSION
        )
        RetrievalResponse.model_validate(result)
        return result

    def mixed_scripts(
        self,
        scores: Mapping[str, Sequence[float]] | None = None,
        query: str = "coral reef",
    ):
        """Retrieve two English rows, then two Chinese rows.

        :param scores: the reranker scores for each query text's rows;
            without them, the reranker reports only a reversed order.
        """
        retrieval = report(query, count=4)
        for row in retrieval["results"][:2]:
            row.update(
                title="Coral reef fish survey",
                notes="Monthly fish counts on two reef transects.",
                tags=["coral reef", "fish"],
            )
        self.backend.retrieval = retrieval
        self.backend.calls.clear()
        original = type(self.backend).call.__get__(self.backend)

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            if operation != "rerank":
                return value
            if scores is not None:
                return rank_scores(scores[payload["query"]])
            count = len(payload["passages"])
            return {**value, "order": list(range(count))[::-1]}

        self.backend.call = call

    def rerank_calls(self):
        return [
            (c[1]["query"], len(c[1]["passages"]))
            for c in self.backend.calls
            if c[0] == "rerank"
        ]
