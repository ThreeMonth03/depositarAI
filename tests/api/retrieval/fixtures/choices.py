"""Search a sealed catalog with real filters and simulated index calls."""

import asyncio
import json
import unittest
from dataclasses import replace
from functools import partial
from pathlib import Path
from unittest.mock import patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.retrieval import index
from depositarai.api.retrieval.retrieval_backend import RetrievalBackend
from depositarai.api.shared.config import Settings
from depositarai.catalog import embedding, steps
from depositarai.catalog.build import identity
from depositarai.catalog.index_name import catalog_index
from depositarai.reranker.contract import rank_scores
from tests.support.conversation_http import ConversationHTTPCase
from tests.support.dataset_fixtures import ConversationFixture, in_memory
from tests.support.sealed_catalog_fixture import (
    SealedCatalogFixture,
    _record,
    indexed_documents,
    search_index,
)


class IndexServer(index.IndexClient):
    embedding_transport = object()

    def __init__(self, bundle, excluded, *, recorder):
        self.bundle, self.excluded = bundle, excluded
        self.binding = {"index": catalog_index(bundle.bundle_id)}
        self.by_id = bundle.by_id
        self.recorder = recorder

    def json_request(
        self, transport, url, payload=None, *, authorization=None
    ):
        if url.endswith("/api/tags"):
            return {
                "models": [
                    {"name": embedding.MODEL, "digest": embedding.MODEL_DIGEST}
                ]
            }
        assert url.endswith("/api/embed")
        inputs = payload["input"]
        self.recorder.embeddings.append(inputs)
        return {
            "model": embedding.MODEL,
            "embeddings": [[0.1] * embedding.DIMENSIONS for _ in inputs],
        }

    def _search(self, body):
        self.recorder.requests.append(body)
        return search_index(
            body, indexed_documents(self.bundle), self.binding["index"]
        )


class RealRetrieval(ConversationFixture):
    operations = RetrievalBackend.operations & {
        "retrieve",
        "condition_states",
        "filter_suggestions",
    }

    def __init__(self, settings):
        super().__init__()
        self.worker = RetrievalBackend(settings=settings)
        self.requests = []
        self.embeddings = []

    async def call(self, operation, payload, timeout):
        if operation not in self.operations and operation != "rerank":
            return await super().call(operation, payload, timeout)
        self.record(operation, payload, timeout)
        if operation == "rerank":
            return rank_scores([1.0] * len(payload["passages"]))
        return self.worker._exchange(operation, json.dumps(payload).encode())


class SealedSearch(unittest.TestCase):
    settings = Settings(
        "a" * 40, "b" * 64, Path("catalog"), Path("key"), True, 20
    )

    def setUp(self):
        super().setUp()

        self.enterContext(patch("asyncio.to_thread", in_memory))

    def publish(self, records, *, recipe=identity.RECIPE_VERSION):
        """Search these CKAN records from now on."""
        rows = [
            _record(number, name) | record
            for number, (name, record) in enumerate(records.items(), 1)
        ]
        known = [step for step in steps.STEPS if step.since <= recipe]
        with (
            patch.object(steps, "STEPS", known),
            patch.object(identity, "RECIPE_VERSION", recipe),
        ):
            built = SealedCatalogFixture(rows)
        self.addCleanup(built.close)
        self.settings = replace(
            self.settings,
            bundle_path=built.path,
            manifest_sha256=built.manifest_sha256,
        )
        self.backend = RealRetrieval(self.settings)
        self.enterContext(
            patch.object(
                index,
                "IndexClient",
                partial(IndexServer, recorder=self.backend),
            )
        )
        self.enterContext(
            patch.object(index, "service_address", return_value="")
        )
        self.engine = ConversationEngine(self.settings, self.backend)
        self.engine.search.facets.bundle = built.bundle
        self.requests = self.backend.requests
        self.addCleanup(index.area_members.cache_clear)


MAP = "bbox:121.0000000,24.0000000,122.0000000,25.0000000"


class ChoiceCase(SealedSearch, ConversationHTTPCase):
    def publish(self, records, *, recipe=identity.RECIPE_VERSION):
        super().publish(records, recipe=recipe)
        # The labels of the catalog are loaded here.
        self.client = self.facet_test_client()

    def reply(self, query, state=None, **plan):
        topic = "water" if query.isascii() else "水質"
        self.backend.plan = {"kind": "new_search", "topic": topic, **plan}
        reply = self.send(query=query, state=state or {})
        self.assertEqual(200, reply.status_code, reply.text)
        return reply.json()

    def search(self, query, state=None, **plan):
        search = self.reply(query, state, **plan)["search"]
        # The page shows no more than five cards, and here it shows them all.
        self.assertEqual(search["candidate_count"], len(search["cards"]))
        return search

    def cards(self, query, state=None, **plan):
        return self.search(query, state, **plan)["cards"]

    def found(self, query, state=None, **plan):
        """Return the names of the matches and of the unconfirmed datasets."""
        names = {"match": set(), "unknown": set()}
        for card in self.cards(query, state, **plan):
            name = card["url"].rsplit("/", 1)[-1]
            names[card["condition_status"]].add(name)
        return names["match"], names["unknown"]


class SuggestionCase(SealedSearch):
    def search(self, state, **kwargs):
        request = ConditionEditRequest(
            edit={"op": "repeat"}, state=state, **kwargs
        )
        reply = asyncio.run(self.engine.turn(request, "test"))
        self.assertEqual("ok", reply.status, reply)
        return reply.model_dump()["search"]
