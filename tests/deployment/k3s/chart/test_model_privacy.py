"""Follow invented words from a conversation to the model services."""

import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from depositarai.api import backend_operations
from depositarai.api.conversation.agents.load import load
from depositarai.api.conversation.conversation_backend import (
    ConversationBackend,
)
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.agent_settings import checked_settings
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval import index
from depositarai.api.retrieval.schemas import QueryContext
from depositarai.api.shared import model_service, model_transport
from depositarai.api.shared.config import Settings
from depositarai.catalog import embedding
from depositarai.model_policy import SCOPE_MODEL, SCOPE_MODEL_DIGEST
from depositarai.reranker.contract import rank_scores
from depositarai.transport.http import HTTPRequest, HTTPResponse
from depositarai.website_backend.overview import (
    overview_query,
    overview_request,
)
from depositarai.website_backend.visitor_data import (
    read_features,
    read_services,
)
from tests.api.conversation.fixtures.agents import DONE, Site
from tests.api.conversation.fixtures.quotes import PONDS, entry
from tests.api.shared.test_model_service import completion
from tests.support.dataset_fixtures import (
    FixtureError,
    formats,
    in_memory,
    planner_reply,
)
from tests.support.model_requests import OurModel
from tests.support.projection import make_bundle
from tests.support.service_forms import strict_reply
from tests.support.web_support import SETTINGS

from .render import containers, environment, render
from .test_models import SITE, outside

WORDS = {
    "question": "quillora",
    "previous": "vellumor",
    "topic": "reedora",
    "earlier": "marshora",
    "earlier filter": "suffixora",
    "filter": "filtrora",
    "dataset": "pondora",
    "identifier": "identifierora",
    "open question": "openora",
    "date": "2031-05-06",
}
QUESTION = "Only quillora observations"
TOPIC = WORDS["topic"]
DATASET = WORDS["dataset"]
INPUTS = Path("web/src/privacy/inputs.json")
PROFILES = {
    "local": (),
    "answer": outside(
        "answer",
        provider="Answer service",
        address="https://answer.example/v1",
        temperature="none",
    ),
    "summary": outside(
        "summary",
        provider="Summary service",
        address="https://summary.example/v1",
        temperature="none",
    ),
    "literal": ("--set", "models.answer=null"),
}


def own(role: str, port: int):
    return f"http://{role}.example.test:{port}"


# These two always run on the site's own servers. The page says so.
OURS = (
    ("embedding", own("filtered-embedding", 11434) + "/api/embed"),
    ("rerank", own("reranker", 8001) + "/rerank"),
)


class Models(Site):
    """Use the real adapters, stopping at the in-memory HTTP transport."""

    def __init__(self, settings: Settings, extensions):
        super().__init__(DONE, DONE, agent="search")
        self.extensions = (
            load(extensions, None) if not settings.literal_search else None
        )
        self.backend = ConversationBackend(settings=settings)
        self.operations = self.backend.operations
        self.requests = []

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        if operation in {
            "retrieve",
            "condition_states",
            "rerank",
            "filter_suggestions",
        }:
            return self.dispatch(operation, payload, None)
        if operation == "conversation_plan":
            reply = json.loads(planner_reply(payload, self.plan)["reply"])
        elif operation == "scope" and WORDS["identifier"] in payload["query"]:
            reply = {"decision": "search", "public_lookup": []}
        else:
            reply = await super().call(operation, payload, timeout)
        return self.dispatch(operation, payload, reply)

    def dispatch(self, operation, payload, reply):
        self.operation = operation
        self.reply = json.dumps(reply)
        return self.backend.dispatch(operation, payload)

    def send(self, request: HTTPRequest, **limits: Any):
        response = self.respond(request, **limits)
        return replace(
            response, headers=(("Content-Type", "application/json"),)
        )

    def respond(self, request: HTTPRequest, **limits: Any):
        if request.method == "GET":
            tags = [
                {"name": name, "digest": digest}
                for name, digest in (
                    (SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                    (embedding.MODEL, embedding.MODEL_DIGEST),
                )
            ]
            model = OurModel("")
            model.models.extend(tags)
            return model.send(request, **limits)
        assert request.body is not None
        body = json.loads(request.body)
        if request.url.endswith("/api/embed"):
            self.requests.append(("embedding", request.url, body))
            value = {
                "model": embedding.MODEL,
                "embeddings": [[1.0] * 768 for _ in body["input"]],
            }
        else:
            self.requests.append((self.operation, request.url, body))
            if request.url.endswith("/rerank"):
                value = rank_scores([1.0] * len(body["passages"]))
            elif request.url.endswith("/chat/completions"):
                answer = strict_reply(body, completion(self.reply))
                if answer.status != 200:
                    raise FixtureError(f"a service refuses {self.operation}")
                return HTTPResponse(200, (), answer.body, request.url)
            else:
                model = OurModel(self.reply)
                model.value["message"]["role"] = "assistant"
                model.value.update(
                    model=body["model"], prompt_eval_count=10, eval_count=1
                )
                return model.send(request, **limits)
        return HTTPResponse(200, (), json.dumps(value).encode(), request.url)


INDEX = index.IndexClient


def fixture_index(bundle, _excluded, models):
    client = INDEX.__new__(INDEX)
    client.by_id = bundle.by_id
    client.excluded = _excluded
    client.bundle = bundle
    client.embedding_transport = models
    client.retrieve = lambda *_args: [(PONDS, 1.0)]
    client._recall = lambda *_args, **_kwargs: []
    return client


def conversation(settings: Settings, models: Models):
    engine = ConversationEngine(settings, models, extensions=models.extensions)
    previous = {"message": WORDS["previous"], "agent": "helper"}
    state = {"topic": TOPIC, "extensions": formats(exclude=[WORDS["filter"]])}
    request = TurnRequest(
        query=QUESTION,
        state=state,
        previous_answer=previous,
        earlier_topics=[WORDS["earlier"]],
        earlier_searches=[
            {
                "topic": WORDS["earlier"],
                "extensions": formats(include=[WORDS["earlier filter"]]),
            }
        ],
        previous_dataset_ids=[PONDS],
    )
    models.plan = {"kind": "refine", "topic": "observations"}
    models.translation = {"topic_zh": "觀測"}
    result = asyncio.run(engine.turn(request, "test"))

    assert result.status == "ok", result
    assert result.search
    if settings.literal_search:
        return
    summarize(models, result, QUESTION)
    models.plan = {"kind": "record_question", "list": TOPIC}
    models.catalog_answer["status"] = "needs_file_contents"
    models.file_quotes = {"status": "found", "passages": [1]}
    clock = QueryContext(
        reference_time=f"{WORDS['date']}T04:00:00Z", timezone="Asia/Taipei"
    )
    question = request.model_copy(
        update={
            "query": "How was quillora measured in the first dataset?",
            "context": clock,
        }
    )
    answer = asyncio.run(engine.turn(question, "test"))
    assert answer.status == "ok", answer
    # The site asked which dataset this earlier question is about.
    opened = {"record_question": f"How was {WORDS['open question']} measured?"}
    models.plan = {"kind": "record_question"}
    chosen = asyncio.run(
        engine.turn(question.model_copy(update=opened), "test")
    )
    assert chosen.status == "ok", chosen
    models.agent = "helper"
    agent = asyncio.run(engine.turn(request, "test"))
    assert agent.answer

    # A new search gives the summary the submitted words instead.
    models.agent = "search"
    models.plan = {"kind": "new_search", "topic": "observations"}
    initial = TurnRequest(query=QUESTION)
    first = asyncio.run(engine.turn(initial, "test"))
    assert first.search
    summarize(models, first, QUESTION)

    models.plan = {"kind": "count", "topic": TOPIC}
    total = TurnRequest(query=f"How many datasets about {TOPIC} are there?")
    count = asyncio.run(engine.turn(total, "test"))
    assert (count.status, count.reason) == ("ok", "catalog_count"), count

    models.opinion = {"asks_for": "this_site"}
    about = asyncio.run(engine.turn(initial, "test"))
    assert about.about_site == "help#usage"
    models.opinion = {"asks_for": "nothing"}

    # Only a verified public key adds a catalog match to the subject check.
    named = TurnRequest(query=f"Look up {WORDS['identifier']}")
    models.agent = "helper"
    assert asyncio.run(engine.turn(named, "test")).answer
    assert not models.replies


def summarize(models, result, question):
    summary = overview_request(
        result.search, overview_query(result, question), question
    )
    reply = {"datasets": [{"source": 1, "match": "yes", "contains": DATASET}]}
    models.dispatch("conversation_overview", summary.model_dump(), reply)


@pytest.fixture(scope="module")
def catalog(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("privacy")
    bundle = make_bundle(
        root,
        count=1,
        overrides={
            1: {
                "name": WORDS["identifier"],
                "title": DATASET,
                "notes": DATASET,
                "license_id": "cc-by",
                "license_title": "Creative Commons Attribution",
            }
        },
        resource_context={
            PONDS: [
                entry(
                    WORDS["identifier"],
                    1,
                    f"{DATASET}.pdf",
                    "PDF",
                    "water " + DATASET + " measured in shallow water. " * 10,
                )
            ]
        },
    )
    (path,) = (root / "bundles").glob("sha256-*")
    return path, bundle.manifest_sha256


@pytest.mark.parametrize("profile", PROFILES)
def test_what_the_models_receive(profile, catalog, monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    site = containers(render(*SITE, *PROFILES[profile]))
    web = environment(site["web"])
    extensions = (
        checked_settings(
            {
                "agents": {
                    "helper": {
                        "title": {"zh": "幫手", "en": "Helper"},
                        "when": "Somebody needs help.",
                        "prompt": "You help.",
                        "tools": ["catalog_search"],
                    }
                }
            }
        )
        if not read_features(web).get("features", {}).get("literal_search")
        else checked_settings({})
    )
    settings_web = replace(
        SETTINGS,
        extensions=extensions,
        services=read_services(web),
        features=read_features(web),
    )
    policy = settings_web.data_users | settings_web.features
    api = environment(site["conversation-api"])
    path, digest = catalog
    with patch.dict(os.environ, api, clear=True):
        os.environ.pop(embedding.API_MANIFEST, None)
        settings = replace(
            Settings.from_environment(),
            bundle_path=path,
            manifest_sha256=digest,
            eligibility_root=None,
        )
        models = Models(settings, extensions)
        monkeypatch.setattr(model_service, "read_key", lambda _: "")
        for module in (model_transport, index, backend_operations):
            monkeypatch.setattr(module, "service_address", own)
            monkeypatch.setattr(module, "UrllibTransport", lambda **_: models)
        monkeypatch.setattr(
            index, "IndexClient", lambda b, e: fixture_index(b, e, models)
        )
        monkeypatch.setattr(
            "depositarai.api.conversation.overview.ask.Settings.from_environment",
            lambda: settings,
        )
        conversation(settings, models)
    received = observed(models.requests)
    for role, url in OURS:
        received.pop((role, url), None)
    assert received == disclosed(policy)


def observed(requests):
    """Collect every occurrence, including schema fields and retries."""
    received = {}
    for role, url, body in requests:
        fields = received.setdefault((role, url), set())
        text = json.dumps(body, ensure_ascii=False)
        fields.update(
            name
            for name, marker in WORDS.items()
            if name != "identifier" and marker in text
        )
        if role == "scope" and "public_catalog_matches" in text:
            fields.add("identifier")
    return received


def disclosed(policy):
    inputs = json.loads(INPUTS.read_text())
    features = policy.get("features", {})
    if features.get("literal_search"):
        return {}
    names = policy["ai_services"]
    routes = {"scope": names["scope"], "question": names["answer"]}
    if features.get("ai_summary", True):
        routes["summary"] = names.get("summary", names["answer"])
    if policy.get("agents"):
        [agent] = policy["agents"]
        routes["agents"] = next(iter(agent["providers"]), None)
    told = {
        (role, recipient(work, name)): {
            name for field in fields for name in field.split(" or ")
        }
        for work, name in routes.items()
        for role, fields in inputs[work].items()
    }
    for given in told.values():
        if "earlier" in given:
            # The page tells of the earlier subjects and filters in one line.
            given.add("earlier filter")
    return told


def recipient(work, provider):
    """Resolve only the invented services of this fixture."""
    if provider:
        return {
            "Answer service": "https://answer.example/v1/chat/completions",
            "Summary service": "https://summary.example/v1/chat/completions",
        }[provider]
    model = "scope-model" if work == "scope" else "answer-model"
    return own(model, 11434) + "/api/chat"
