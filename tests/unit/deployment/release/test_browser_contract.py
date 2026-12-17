"""Run release acceptance against real BFF replies and a CPU fixture API."""

import json
import os
import unittest
from dataclasses import replace
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest

from search.operations.deployment.release import probe
from search.tests.asgi_client import ASGITestClient
from search.tests.fixtures import (
    ConversationFixture,
    ConversationHTTPFixture,
    condition_parts,
    include,
)
from search.tests.test_app_events import FixtureUpstream
from search.tests.web_support import SETTINGS
from search.transport.http import HTTPResponse
from search.web.app import create_app
from search.web.upstream import WebSettings
from tests.unit.deployment.release.test_probe import assert_failure, execute

pytestmark = [pytest.mark.image, pytest.mark.api_checkout]


class AcceptanceBackend(ConversationFixture):
    async def call(self, operation, payload, timeout):
        if operation == "conversation_plan" and payload["query"] == "CSV":
            return {
                **self.plan,
                "action": "refine",
                "topic": None,
                "formats": include("CSV"),
            }
        if operation == "condition_states":
            states = dict.fromkeys(payload["ids"], "match")
            return {
                "states": states,
                "parts": condition_parts(states, payload["conditions"]),
                "manifest_sha256": "b" * 64,
            }
        return await super().call(operation, payload, timeout)


class BFFTransport:
    def __init__(self, client, edit_turn):
        self.client = client
        self.edit_turn = edit_turn
        self.turns = 0

    def send(self, request, *, timeout, max_bytes):
        path = urlsplit(request.url).path
        response = self.client.request(
            request.method,
            path,
            content=request.body,
            headers=request.headers,
        )
        body = response.content
        if path.endswith("/api/turn") and response.status_code == 200:
            self.turns += 1
            if self.edit_turn is not None and self.turns == 1:
                turn = response.json()
                self.edit_turn(turn)
                body = json.dumps(turn).encode()
        return HTTPResponse(response.status_code, (), body, request.url)


class BrowserContractTests(unittest.TestCase):
    def run_probe(self, edit_turn=None):
        with patch.dict(os.environ, {"DEPOSITAR_APP_EVENTS": "0"}):
            api = ConversationHTTPFixture(self, AcceptanceBackend())
            settings = replace(
                SETTINGS,
                origin="http://127.0.0.1:18083",
                key_file=api.key_file,
            )
            with (
                ASGITestClient(
                    create_app(settings, FixtureUpstream(settings, api.client))
                ) as client,
                patch.object(
                    WebSettings, "from_environment", return_value=settings
                ),
            ):
                transport = BFFTransport(client, edit_turn)
                return execute(
                    probe._WEB_SCRIPT,
                    transport,
                    manifest=api.settings.manifest_sha256,
                )

    def test_real_bff_session_turns_health_and_reset_pass(self):
        report = self.run_probe()
        self.assertEqual(report["code"], "ready", report)
        self.assertTrue(report["website_ready"])
        self.assertTrue(report["two_turn_search_verified"])
        self.assertTrue(report["session_reset_verified"])

    def test_unknown_turn_key_is_rejected(self):
        report = self.run_probe(lambda turn: turn.update(unexpected=True))
        assert_failure(self, report, "first_turn", "turn", http_status=200)

    def test_missing_or_malformed_interaction_is_rejected(self):
        edits = {
            "missing": lambda turn: turn.pop("interaction"),
            "null": lambda turn: turn.update(interaction=None),
            "unknown field": lambda turn: turn["interaction"].update(extra=1),
            "bad answer": lambda turn: turn["interaction"].update(answer=1),
            "bad card": lambda turn: turn["interaction"].update(
                cards=["F" * 32] * len(turn["interaction"]["cards"])
            ),
            "wrong count": lambda turn: turn["interaction"].update(cards=[]),
        }
        for name, edit in edits.items():
            with self.subTest(name=name):
                report = self.run_probe(edit)
                assert_failure(
                    self, report, "first_turn", "turn", http_status=200
                )
