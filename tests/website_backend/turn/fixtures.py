"""Provide a website client and a conversation engine for turn tests."""

import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.admission import ScoreCacheSessionKey
from depositarai.api.shared.config import Settings
from depositarai.website_backend.app import create_app
from depositarai.website_backend.origin import OPERATOR_PREFIX
from depositarai.website_backend.sessions import Sessions
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import PLAN, ConversationFixture
from tests.support.web_support import (
    ORIGIN,
    SETTINGS,
    BrowserTurnResponse,
    FakeUpstream,
)


class TurnFixture(unittest.TestCase):
    def setUp(self):
        self.store, self.upstream = Sessions(), FakeUpstream()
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

    def turn(self, **kwargs: Any):
        return self.client.post(
            "/api/turn",
            json={"query": "氣候", "version": 0, **kwargs},
            headers=self.headers,
        )

    def edit(
        self,
        edit: dict[str, Any],
        version: int = 1,
        *,
        attempt: str | None = None,
        **extra: Any,
    ):
        return self.client.post(
            "/api/turn",
            headers=self.headers
            if attempt is None
            else {**self.headers, "X-Search-Turn": f"{version}:{attempt}"},
            json={"edit": edit, "version": version, **extra},
        )

    def assert_edit_error(
        self, edit: dict[str, Any], code: str, status: int = 422, **fields: Any
    ):
        response = self.edit(edit, **fields)
        self.assertEqual(status, response.status_code, response.text)
        self.assertEqual(code, response.json()["error"]["code"])

    def use_conversation_engine(
        self, backend: ConversationFixture | None = None, **settings: Any
    ):
        clock = patch(
            "depositarai.website_backend.turn.utc_now",
            return_value="2026-09-18T00:00:00Z",
        )
        clock.start()
        self.addCleanup(clock.stop)
        backend = backend or ConversationFixture()
        engine = ConversationEngine(
            Settings(
                "a" * 40,
                "b" * 64,
                Path("/catalog"),
                Path("/unused"),
                **settings,
            ),
            backend,
        )

        async def turn(
            payload: dict[str, Any],
            client: str | None = None,
            network: str | None = None,
            session: ScoreCacheSessionKey | None = None,
        ):
            self.upstream.calls.append(payload)
            model = ConditionEditRequest if "edit" in payload else TurnRequest
            return await engine.turn(
                model.model_validate(payload),
                "reference",
                client,
                network,
                session,
            )

        self.upstream.turn = turn
        return backend

    def reference_turn(self, query: str, version: int, status: str = "ok"):
        response = self.client.post(
            OPERATOR_PREFIX + "/api/turn",
            json={"query": query, "version": version},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        self.assertEqual(value["version"], version + 1)
        result = BrowserTurnResponse.model_validate(value["result"])
        self.assertEqual(result.status, status, result.message)
        return result

    def start_reference_session(
        self, backend: ConversationFixture, format_name: str
    ):
        self.token = self.client.post(
            "/api/session", json={}, headers={"Origin": ORIGIN}
        ).json()["token"]
        self.headers["Authorization"] = "Bearer " + self.token
        backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "roles": {
                "2021 年": "include",
                format_name: "include",
                "ZIP": "exclude",
            },
        }
        return self.reference_turn(
            f"找 2021 年的河川水質資料，只要 {format_name}，不要 ZIP", 0
        ).state
