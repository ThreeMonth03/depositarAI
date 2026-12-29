"""Provide a website client and a pending summary for browser tests."""

import unittest

from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.website_backend.app import create_app
from depositarai.website_backend.sessions import Sessions
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import ConversationHTTPFixture
from tests.support.web_support import ORIGIN, SETTINGS

from .fixtures import OverviewUpstream, ScoredFixture


class OverviewFixture(unittest.TestCase):
    def setUp(self):
        api = ConversationHTTPFixture(self, ScoredFixture())
        turn = api.turn()
        self.assertEqual(200, turn.status_code, turn.text)
        self.result = TurnResponse.model_validate(turn.json())
        self.assertEqual(2, self.result.search.relevant_count)
        self.upstream = OverviewUpstream(self.result)
        self.store = Sessions()
        self.client = ASGITestClient(
            create_app(SETTINGS, self.upstream, self.store),
            raise_app_exceptions=False,
        )
        self.addCleanup(self.client.close)
        self.headers = {"Origin": ORIGIN}
        self.token = self.client.post(
            "/api/session", json={}, headers=self.headers
        ).json()["token"]
        self.headers["Authorization"] = "Bearer " + self.token

    def turn(self, version=0, query="找氣候資料"):
        return self.client.post(
            "/api/turn",
            json={"query": query, "version": version},
            headers=self.headers,
        )

    def overview(self, version=1, headers=None):
        return self.client.post(
            "/api/overview",
            json={"version": version},
            headers=headers or self.headers,
        )
