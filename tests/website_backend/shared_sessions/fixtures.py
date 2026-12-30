"""Provide session records, Redis fault injection and two website clients."""

import asyncio
import json
import os
import tempfile
import unittest
import zlib
from dataclasses import replace
from pathlib import Path

import httpx
from redis.exceptions import TimeoutError as RedisTimeoutError

from depositarai.api.conversation.app import _turn_response_data
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.older_websites import (
    TURN_CONTRACT_HEADER,
)
from depositarai.api.conversation.wire.public_replies import OverviewResponse
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.results import _card
from depositarai.api.retrieval.schemas import Card, RetrievalResponse
from depositarai.secrets import read_secret
from depositarai.website_backend.app import create_app
from depositarai.website_backend.public_models import PublicSearch
from depositarai.website_backend.public_reply import browser_turn
from depositarai.website_backend.redis_sessions import RedisSessions
from depositarai.website_backend.upstream import UpstreamError
from tests.support import dataset_fixtures
from tests.support.web_support import (
    ORIGIN,
    SETTINGS,
    FakeUpstream,
    plain_search,
)
from tests.website_backend.search_replies import full_search_reply


def previous_turn():
    reply = full_search_reply()
    search = reply.model_dump()["search"]
    search["alternatives"] = {"language": ["zho"]}
    current = PublicSearch.model_validate(search)
    search = current.model_dump(mode="json")
    card = search["cards"][0]
    # A new optional field requires a value in this fixture.
    assert set(search) == PublicSearch.model_fields.keys() - {"data_version"}
    assert set(card) == type(current.cards[0]).model_fields.keys()
    assert (
        set(card["resource_context"][0])
        == type(current.cards[0].resource_context[0]).model_fields.keys()
    )
    assert set(card["presentation"]) == (
        type(current.cards[0].presentation).model_fields.keys() - {"summary"}
    )
    data = _turn_response_data(
        reply, reply.model_dump(), {TURN_CONTRACT_HEADER: "35"}
    )
    public = browser_turn(
        {
            "version": 1,
            "result": data,
            "context_used": {
                "reference_date": "2026-01-01",
                "timezone": "Asia/Taipei",
            },
        },
        SETTINGS.key_file,
    )
    # The website may ignore new fields that the older API reader rejects.
    assert data["search"]["cards"] == public["result"]["search"]["cards"]
    return public


def previous_release(attempt, state):
    # Version 5 from the previous writer, with a compressed turn.
    session = {
        "owner": None,
        "network": None,
        "schema_version": 5,
        "state": state,
        "retrieval_text": None,
        "version": 1,
        "has_previous_results": False,
        "previous_dataset_ids": [],
        "focused_dataset_id": None,
        "record_question": None,
        "message": None,
        "overview": None,
        "overview_version": None,
        "client": "3" * 32,
        "last_attempt": attempt,
        "snapshot_id": "1" * 32,
    }
    raw = json.dumps(session, separators=(",", ":")).encode()
    saved = {
        "revision": "a" * 40,
        "result": {
            "status": "degraded",
            "message": "Example",
            "state": SearchState.model_validate(state).model_dump(),
            "search": {
                **plain_search().model_dump(),
                "api_version": "1-draft",
            },
            "reason": "none",
            "timing_ms": {},
            "revision": "a" * 40,
            "notices": [],
        },
        "context_used": {
            "reference_date": "2026-01-02",
            "timezone": "Asia/Taipei",
        },
    }
    packed = zlib.compress(json.dumps(saved).encode())
    return raw, packed


def lose_reply(execute, script, *, after, error=RedisTimeoutError):
    """Lose one response, before or after the write."""
    lost = False

    async def command(*args):
        nonlocal lost
        if lost or args[:2] != ("EVAL", script):
            return await execute(*args)
        lost = True
        if after:
            await execute(*args)
        raise error

    return command


class Upstream(FakeUpstream):
    def __init__(self):
        super().__init__()
        self.entered, self.resume = asyncio.Event(), asyncio.Event()
        self.resume.set()
        self.overviews = []
        self.catalog = "b" * 64
        self.results = _results()
        self.retrieval_text = None

    async def turn(
        self,
        payload,
        client=None,
        network=None,
        session=None,
        *,
        capture_replay=False,
    ):
        self.entered.set()
        await self.resume.wait()
        result = await super().turn(
            payload, client, network, session, capture_replay=capture_replay
        )
        if result.status != "ok":
            return result
        state = SearchState.model_validate(payload["state"])
        if "edit" in payload:
            request = ConditionEditRequest.model_validate(payload)
            plan = request.plan()
            return result.model_copy(
                update={
                    "state": plan.apply(state),
                    "search": self.results,
                    "plan": plan,
                    "retrieval_text": request.retrieval_text,
                }
            )
        if not state.topic:
            state.topic = "河川水質"
            state.time = SearchState.model_validate(
                {"time": {"start": "2020", "end": "2025"}}
            ).time
        if "CSV" in payload["query"]:
            state.formats = result.state.formats
        return result.model_copy(
            update={
                "state": state,
                "search": self.results,
                "retrieval_text": self.retrieval_text,
            }
        )

    async def overview(self, payload, *, on_dispatch, **_options):
        on_dispatch()
        self.overviews.append(payload)
        if self.catalog != payload["catalog_manifest_sha256"]:
            raise UpstreamError(503)
        return OverviewResponse(status="none", sentences=[], revision="b" * 40)


def _results():
    return plain_search().model_copy(
        update={
            "relevant_count": 1,
            "cards": [
                Card.model_validate(
                    {
                        **_card(dataset_fixtures.result(1, 1.0), 1),
                        "dataset_id": "00000000-0000-4000-8000-000000000001",
                        "condition_status": "not_checked",
                    }
                )
            ],
        }
    )


def _full_results():
    card = _results().cards[0].model_dump()
    cards = []
    for rank in range(1, 21):
        dataset_id = f"00000000-0000-4000-8000-{rank:012x}"
        cards.append(
            {
                **card,
                "rank": rank,
                "dataset_id": dataset_id,
                "url": f"https://example.test/dataset/{dataset_id}",
                "snippet": "河川測站監測資料。水位與水質定期更新。" * 103,
            }
        )
    return RetrievalResponse.model_validate(
        {
            **plain_search().model_dump(),
            "cards": cards,
            "candidate_count": 20,
            "relevant_count": 20,
            "ranking": "nvidia-rerank",
            "rerank_status": "applied",
        }
    )


class SharedSessionsFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store_class = RedisSessions
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.key_file = Path(directory.name) / "api-key"
        self.key_file.write_text("1" * 64)
        self.key_file.chmod(0o600)
        self.password = read_secret(
            Path(os.environ["DEPOSITAR_TEST_SESSION_REDIS_PASSWORD_FILE"])
        )
        self.a, self.upstream_a, self.store_a = self.website("a")
        self.b, self.upstream_b, self.store_b = self.website("b")

    def backend(
        self, *, password=None, trace_allowance_key=b"t" * 32, **limits
    ):
        store = self.store_class(
            os.environ["DEPOSITAR_TEST_SESSION_REDIS_HOST"],
            password if password is not None else self.password,
            port=int(os.getenv("DEPOSITAR_TEST_SESSION_REDIS_PORT", "6379")),
            trace_allowance_key=trace_allowance_key,
            **limits,
        )
        self.addAsyncCleanup(store.close)
        return store

    def website(self, revision, *, trace_root=None, **limits):
        upstream, store = Upstream(), self.backend(**limits)
        settings = replace(
            SETTINGS,
            revision=revision,
            key_file=self.key_file,
            session_redis_host=os.environ["DEPOSITAR_TEST_SESSION_REDIS_HOST"],
            session_redis_password_file=Path(
                os.environ["DEPOSITAR_TEST_SESSION_REDIS_PASSWORD_FILE"]
            ),
            trace_root=trace_root,
        )
        app = create_app(settings, upstream, store)
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=ORIGIN,
            headers={"Origin": ORIGIN},
        )
        self.addAsyncCleanup(client.aclose)
        return client, upstream, store

    async def start(self, client):
        response = await client.post("/api/session", json={})
        self.assertEqual(response.status_code, 200, response.text)
        token = response.json()["token"]
        self.addAsyncCleanup(self.store_a.clear, token, None, bool)
        return token

    @staticmethod
    def bearer(token):
        return {"Authorization": "Bearer " + token}

    async def turn(
        self,
        client,
        token,
        version,
        query="河川水質",
        *,
        attempt=None,
        protected=False,
    ):
        headers = self.bearer(token)
        if attempt is not None:
            prefix = "v2:" if protected else ""
            headers["X-Search-Turn"] = f"{prefix}{version}:{attempt}"
        return await client.post(
            "/api/turn",
            json={"query": query, "version": version},
            headers=headers,
        )

    async def reconcile(self, token, version=0, attempt="a" * 32):
        headers = {
            **self.bearer(token),
            "X-Search-Turn": f"{version}:{attempt}",
        }
        return await self.b.get("/api/session", headers=headers)

    async def edit(self, client, token, edit, attempt, version=1):
        return await client.post(
            "/api/turn",
            json={"version": version, "edit": edit},
            headers={
                **self.bearer(token),
                "X-Search-Turn": f"{version}:{attempt}",
            },
        )

    def assert_committed_without_reply(self, response, version=1):
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json(), {"status": "committed", "version": version}
        )

    def problem(self, response, status, code):
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.json()["error"]["code"], code)

    async def open_owned(self, store, network="home", owner="owner:a"):
        token, _ = await store.open(owner, network=network)
        self.addAsyncCleanup(self.clear_owned, token, owner)
        return token

    async def clear_owned(self, token, owner):
        await self.store_a.clear(token, owner, bool)
