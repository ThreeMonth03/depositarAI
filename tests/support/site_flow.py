"""Load a site's own flow with the in-memory search and model fixtures."""

from dataclasses import replace
from pathlib import Path

from pytest import MonkeyPatch

from depositarai.api.conversation import actions, catalog_answers
from depositarai.api.conversation.agents.load import load
from depositarai.api.conversation.agents.yaml_settings import read_yaml
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.execute import periods
from depositarai.api.conversation.wire.agent_settings import (
    checked_settings,
    read_settings,
)
from tests.support.dataset_fixtures import ConversationFixture, browse_bundle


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

    Set engine.backend.plan for the question. The default topic is 氣候.
    In engine.backend.calls and opinion_calls, each request to a model or the
    catalog is a tuple: its name, the payload and the seconds that it may
    take. There is no reranker, so relevant_count is None.
    Pass pytest's monkeypatch for the five records of browse_bundle, including
    previous titles and counts. Use literal=True for a site without an LLM.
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
