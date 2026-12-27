"""Load a site's own flow with the in-memory search and model fixtures."""

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from pytest import MonkeyPatch

from depositarai.api.conversation import actions, catalog_answers
from depositarai.api.conversation.agents.load import load
from depositarai.api.conversation.agents.yaml_settings import read_yaml
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.execute import periods
from depositarai.api.conversation.overview import ask
from depositarai.api.conversation.wire.agent_settings import (
    checked_settings,
    read_settings,
)
from depositarai.api.conversation.wire.types import TurnRequest
from tests.support.dataset_fixtures import (
    IDS,
    ConversationFixture,
    browse_bundle,
)
from tests.support.overview_fixtures import FakePlanner, draft


def _settings(folder: Path):
    installed = folder / "extensions.json"
    source = folder / "extensions.yaml"
    if installed.exists() or installed.is_symlink():
        return read_settings(str(installed))
    if source.exists() or source.is_symlink():
        return checked_settings(read_yaml(source, dict))
    return read_settings(None)


def site_engine(
    folder: Path,
    *,
    literal: bool = False,
    monkeypatch: MonkeyPatch | None = None,
):
    """Run a site's flow offline with extensions.json or its source YAML.

    The stand-in answer model always names the topic 氣候. For another, set
    engine.backend.plan = {"kind": "new_search", "topic": "water quality"}.
    In engine.backend.calls and opinion_calls, each request to a model or the
    catalog is a tuple: its name, the payload and the seconds that it may
    take. There is no reranker, so relevant_count is None.
    Pass pytest's monkeypatch for the five records of browse_bundle, including
    previous titles and counts. Use literal=True for a site without an LLM.
    Python keeps your modules, so use one folder in each run of pytest.
    """
    backend = ConversationFixture()
    settings = replace(backend.retrieval_settings, literal_search=literal)
    agents = read_settings(None) if literal else _settings(folder)
    extensions = load(agents, folder, literal=literal)
    if monkeypatch is not None:
        bundle = browse_bundle()
        for module in (actions, catalog_answers, periods):
            monkeypatch.setattr(module, "sealed_bundle", lambda _: bundle)
    return ConversationEngine(settings, backend, extensions=extensions)


def search(site: ConversationEngine, query: str, **fields: Any):
    """Send a message. Return the question that our steps read, and the reply.

    fields are more fields of TurnRequest, such as locale. The question is
    None if a step of the site answers before ours.
    """
    calls = site.backend.calls
    calls.clear()
    request = TurnRequest(query=query, **fields)
    reply = asyncio.run(site.turn(request, "test"))
    if site.settings.literal_search:
        return reply.state.topic, reply
    checked = [sent for name, sent, _ in calls if name == "scope"]
    return checked[0]["literal_query"] if checked else None, reply


def summarize(site: ConversationEngine, query: str):
    """Sum up one dataset. Return the question for the model, and the reply.

    The question is None if a step of the site writes the summary itself.
    """
    bundle = browse_bundle()
    request = {
        "query": query,
        "catalog_manifest_sha256": site.settings.manifest_sha256,
        "dataset_ids": IDS[:1],
    }
    writer = FakePlanner(draft(1, "收錄氣候觀測資料"))
    with patch.object(ask, "sealed_bundle", return_value=bundle):
        reply = ask.generate(
            request, writer, site.settings, steps=site.extensions.summary
        )
    read = [sent["request"] for _, sent, *_ in writer.calls]
    return read[0] if read else None, reply
