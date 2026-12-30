"""Follow the evidence from a search to the answer model."""

import asyncio
import json

import httpx
import pytest
from asgi_lifespan import LifespanManager

from depositarai import eligibility
from depositarai.api.conversation import file_quotes
from depositarai.api.conversation.app import create_app
from depositarai.api.conversation.overview import ask as overview
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared import answer_model
from depositarai.api.shared.config import Settings
from tests.support.conversation_http import ConversationHTTPCase
from tests.support.dataset_fixtures import KEY, PLAN, in_memory
from tests.support.model_requests import OurModel
from tests.support.private_files import private_text
from tests.support.projection import make_bundle

from .fixtures.quotes import PONDS, entry, projected_backend
from .fixtures.records import about_dataset

TITLE = "北溪水質調查"
FACT = "每週採集紫藻孢子"
PASSAGE = "水溫以玻璃溫度計量測。"
QUERY = "北溪水質"


async def _search(tmp_path, monkeypatch, file):
    bundle = make_bundle(
        tmp_path,
        count=1,
        overrides={1: {"title": TITLE, "notes": FACT + "。"}},
        resource_context={
            PONDS: [entry("dataset-1", 1, "調查.pdf", "PDF", PASSAGE)]
        },
    )
    (path,) = (tmp_path / "bundles").glob("sha256-*")
    key = private_text(tmp_path / "key", KEY + "\n")
    settings = Settings(
        "a" * 40,
        bundle.manifest_sha256,
        path,
        key,
        rerank_enabled=True,
        eligibility_root=tmp_path,
    )
    listing = tmp_path / eligibility.FILE_NAME
    listing.write_bytes(eligibility.encode(0, {}))
    backend = projected_backend(settings, bundle, QUERY, monkeypatch)
    model = OurModel("")
    monkeypatch.setattr(overview, "ModelTransport", lambda *a, **kw: model)
    monkeypatch.setattr(answer_model, "ModelTransport", lambda *a, **kw: model)
    worker = asyncio.to_thread
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    fake = backend.call

    async def call(operation, payload, timeout):
        if operation == "conversation_overview":
            return await worker(overview.generate, payload, settings=settings)
        if operation == file_quotes.OPERATION:
            return file_quotes.generate(payload)
        return await fake(operation, payload, timeout)

    backend.call = call
    async with (
        LifespanManager(create_app(settings, backend)) as api,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app),
            base_url="http://testserver",
            headers={"Authorization": "Bearer " + KEY},
        ) as client,
    ):

        async def post(route, **body):
            response = await client.post(
                "/v1/" + route,
                json=body,
            )
            assert response.status_code in (200, 503), response.text
            return response.json()

        hit = await post("turn", query=QUERY)
        [card] = hit["search"]["cards"]
        assert card["title"] == TITLE
        assert FACT in card["snippet"]
        assert model.requests == []
        await _check(post, hit, backend, model, listing, file)


@pytest.mark.parametrize("file", [False, True], ids=["summary", "passage"])
def test_only_public_evidence_reaches_the_answer_model(
    tmp_path, monkeypatch, file
):
    asyncio.run(_search(tmp_path, monkeypatch, file))


async def _check(post, hit, backend, model, listing, file):
    ids = [card["dataset_id"] for card in hit["search"]["cards"]]
    if file:
        question = "第一筆的檔案裡有寫水溫怎麼量嗎？"

        def plan(payload):
            if json.loads(payload["message"])["shown"]:
                return about_dataset(question)
            return {"kind": "new_search", "topic": "水溫"}

        backend.plan = plan
        backend.catalog_answer["status"] = "needs_file_contents"
        model.value["message"]["content"] = '{"status":"found","passages":[1]}'
        route = "turn"
        body = {
            "query": question,
            "state": hit["state"],
            "previous_dataset_ids": ids,
        }
    else:
        model.value["message"]["content"] = json.dumps(
            {"datasets": [{"source": 1, "contains": FACT, "match": "yes"}]}
        )
        route = "overview"
        body = {
            "query": QUERY,
            "catalog_manifest_sha256": hit["search"][
                "catalog_manifest_sha256"
            ],
            "dataset_ids": ids,
        }
    reply = await post(route, **body)
    [(_, sent)] = model.requests
    given = json.loads(json.loads(sent)["messages"][1]["content"])
    if file:
        [passage] = given["passages"]
        assert (passage["dataset"], passage["text"]) == (TITLE, PASSAGE)
        assert reply["quotes"][0]["text"] == PASSAGE
    else:
        [record] = given["datasets"]
        assert record["title"] == TITLE
        assert FACT in record["description"]
        assert FACT in reply["sentences"][0]["text"]

    model.requests.clear()
    backend.calls.clear()
    withdrawal = {"evidence": "private", "observed_at": "2026-12-05T12:00:00Z"}
    listing.write_bytes(eligibility.encode(1, {ids[0]: withdrawal}))
    reply = await post(route, **body)
    assert model.requests == []
    if not file:
        assert reply["status"] == "unavailable"
    assert not any(
        marker in str((backend.calls, reply))
        for marker in (TITLE, FACT, PASSAGE)
    )


class ConversationHTTPTests(ConversationHTTPCase):
    def test_pipeline_uses_one_planner_no_summary(self):
        response = self.send()
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        self.assertEqual(value["status"], "ok")
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            [
                "scope",
                "conversation_plan",
                "conversation_translate",
                "retrieve",
                "rerank",
            ],
        )
        self.assertEqual(value["state"]["topic"], "氣候")
        self.assertEqual(
            value["search"]["context_used"]["reference_date"], "2026-09-18"
        )
        self.assertTrue(
            {"answer", "planning_status", "clarification"}.isdisjoint(
                value["search"]
            )
        )

    def test_overview_question_wording_does_not_change_search(self):
        for query, topic in (
            ("北溪有多深？", "北溪 河深"),
            ("How deep is North Creek?", "deep North Creek"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {**PLAN, "topic": topic}
                self.backend.calls.clear()
                value = self.send(query=query).json()
                self.assertEqual(
                    ("ok", []), (value["status"], value["notices"])
                )
                calls = {op: payload for op, payload, _ in self.backend.calls}
                self.assertEqual(
                    TurnRequest(query=query).query, calls["scope"]["query"]
                )
                # The question can only add words to the topic.
                self.assertIn(topic, calls["retrieve"]["query"])
