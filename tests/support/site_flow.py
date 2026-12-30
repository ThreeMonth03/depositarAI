"""Load a site's own flow with the in-memory search and model fixtures."""

import asyncio
from collections.abc import Iterable
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any, NamedTuple
from unittest.mock import patch

from pytest import MonkeyPatch

from depositarai.api.conversation import (
    actions,
    catalog_records,
)
from depositarai.api.conversation.agents import answer
from depositarai.api.conversation.agents.ask import STEP
from depositarai.api.conversation.agents.load import load
from depositarai.api.conversation.agents.yaml_settings import read_yaml
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.execute import browse
from depositarai.api.conversation.flow import Piece
from depositarai.api.conversation.overview import ask
from depositarai.api.conversation.wire.agent_settings import (
    checked_settings,
    read_settings,
)
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.serialization import compact_json
from tests.support.asyncio_support import require_thread_wakeup
from tests.support.dataset_fixtures import (
    IDS,
    ConversationFixture,
    browse_bundle,
    in_memory,
)
from tests.support.empty_catalog import readable_catalog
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
    Use route(engine, question, *replies) to check the steps and tool calls.
    """
    backend = ConversationFixture()
    settings = replace(backend.retrieval_settings, literal_search=literal)
    agents = read_settings(None) if literal else _settings(folder)
    extensions = load(agents, folder, literal=literal)
    if monkeypatch is not None:
        bundle = browse_bundle()
        for module in (actions, browse, catalog_records):
            monkeypatch.setattr(module, "sealed_bundle", lambda _: bundle)
    return ConversationEngine(settings, backend, extensions=extensions)


class Route(NamedTuple):
    reply: TurnResponse
    steps: list[tuple[str, str | None]]
    calls: list[tuple[str, dict[str, Any]]]

    def check(
        self,
        *required: tuple[str, str],
        forbidden: Iterable[str] = (),
        calls: Iterable[tuple[str, dict[str, Any]]] = (),
    ) -> None:
        """Require these outcomes in order, allowing other steps between.

        Forbid step IDs even if the step raised and has no outcome.
        Expect exactly these calls in order, including their JSON inputs.
        By default expect none.
        """
        visited = iter(self.steps)
        for step in required:
            assert step in visited, f"expected {step} in order in {self.steps}"
        for name in forbidden:
            assert all(key != name for key, _ in self.steps), (
                f"forbidden step {name} in {self.steps}"
            )
        expected = list(calls)
        assert compact_json(self.calls) == compact_json(expected), (
            f"expected calls {expected}, got {self.calls}"
        )


def _observe(piece: Piece, steps: list[tuple[str, str | None]]):
    run = piece.run

    async def visit(turn, value):
        name = turn.step
        index = len(steps)
        steps.append((name, None))
        result = await run(turn, value)
        steps[index] = (name, result[0])
        return result

    return patch.object(piece, "run", visit)


def _turn(site: ConversationEngine, request: TurnRequest):
    if asyncio.to_thread is not in_memory:
        require_thread_wakeup()
    with readable_catalog():
        return asyncio.run(site.turn(request, "test"))


def route(
    site: ConversationEngine, query: str, *replies: Any, **fields: Any
) -> Route:
    """Run one message with exactly these replies from the agent's model.

    Set site.backend.agent_choice = {"agent": "units"} for chooser: model,
    or pass agent="units" for chooser: visitor. The other models use the
    usual site_engine fixtures. Tools really run. Use local tools or mock
    their services. Calls count dispatches, including failed attempts, after
    the agent has removed repeats and skipped unavailable tools.
    """
    steps = []
    calls = []
    pending = iter(deepcopy(replies))
    backend = site.backend
    ask, use = backend.call, answer.use_tool
    missing = False

    async def scripted(operation, payload, timeout):
        nonlocal missing
        if operation != STEP:
            return await ask(operation, payload, timeout)
        backend.record(operation, payload, timeout)
        try:
            return next(pending)
        except StopIteration:
            missing = True
            raise answer.NoAnswerError("missing agent reply") from None

    async def observe_tool(turn, extensions, name, given, *room):
        calls.append((name, deepcopy(given)))
        try:
            return await use(turn, extensions, name, given, *room)
        except answer.RepeatedCallError:
            calls.pop()
            raise

    with ExitStack() as stack:
        for step in site.extensions.steps.values():
            stack.enter_context(_observe(step.piece, steps))
        stack.enter_context(patch.object(backend, "call", scripted))
        stack.enter_context(patch.object(answer, "use_tool", observe_tool))
        reply = _turn(site, TurnRequest(query=query, **fields))
    assert not missing, "missing agent reply"
    assert not list(pending), "unused agent reply"
    return Route(reply, steps, calls)


def search(site: ConversationEngine, query: str, **fields: Any):
    """Send a message. Return the question that our steps read, and the reply.

    fields are more fields of TurnRequest, such as locale. Leave top_k out,
    because the catalog here always finds five datasets. The question is None
    if a step of the site answers before ours. The answer model chooses the
    words for the index. Its stand-in takes them from site.backend.plan.
    """
    calls = site.backend.calls
    calls.clear()
    request = TurnRequest(query=query, **fields)
    reply = _turn(site, request)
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
