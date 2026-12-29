"""Provide scored results and an upstream for website summaries."""

from depositarai.api.conversation.wire.public_replies import OverviewResponse
from depositarai.reranker.contract import rank_scores
from tests.support.dataset_fixtures import ConversationFixture
from tests.support.web_support import FakeUpstream


class ScoredFixture(ConversationFixture):
    """The first two of five results reach the relevance floor."""

    async def call(self, operation, payload, timeout):
        if operation == "rerank":
            return rank_scores(
                [5.0 - i if i < 2 else -9.0 - i for i in range(5)]
            )
        return await super().call(operation, payload, timeout)


class OverviewUpstream(FakeUpstream):
    def __init__(self, result):
        super().__init__()
        self.result, self.overviews, self.options = result, [], []
        self.overview_error, self.gate = None, None
        self.sentences = OverviewResponse(
            status="ok",
            sentences=[{"text": "氣候觀測涵蓋 2020 年。", "sources": [1, 2]}],
            revision="b" * 40,
        )

    async def turn(self, *request, **options):
        await super().turn(*request, **options)
        return self.result

    async def overview(self, payload, *, on_dispatch, **options):
        on_dispatch()
        self.overviews.append(payload)
        self.options.append(options)
        if self.gate is not None:
            await self.gate.wait()
        if self.overview_error:
            raise self.overview_error
        return self.sentences
