"""Stand in for the catalog and for the models while an operator tries out."""

import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from depositarai.api.conversation.agents.answer import NoAnswerError
from depositarai.api.conversation.agents.ask import CHOOSE, STEP
from depositarai.api.conversation.agents.catalog_search import (
    CatalogSearch,
    shown,
)
from depositarai.api.conversation.agents.load import Extensions
from depositarai.api.conversation.second_opinion import OPERATION as OPINION
from depositarai.api.shared.answer_model import ReplyError
from depositarai.api.shared.backend_contract import BackendFailure
from depositarai.extension import Tool
from depositarai.operations.shared.check_models import Models

# How both judges see a message that is no search.
_JUDGED = {
    "scope": {"decision": "out_of_scope"},
    OPINION: {"asks_for": "nothing"},
}


class InventedSearch(Tool):
    """Find the invented datasets that share a word with the query."""

    purpose = CatalogSearch.purpose
    Input = CatalogSearch.Input

    def run(self, request: CatalogSearch.Input):
        file = Path(__file__).with_name("datasets.json")
        rows = json.loads(file.read_text(encoding="utf-8"))
        wanted = _words(request.query)
        return shown(
            (row["title"], row["note"], row["url"])
            for row in rows
            if wanted & _words(row["title"])
        )


def _words(text: str):
    """Return the longer English words, and each pair of Chinese signs."""
    pairs = re.findall(r"(?=([\u4e00-\u9fff]{2}))", text)
    return {*re.findall("[a-z]{4,}", text.lower()), *pairs}


def with_invented_datasets(extensions: Extensions):
    search = replace(extensions.tools["catalog_search"], code=InventedSearch())
    tools = {**extensions.tools, "catalog_search": search}
    return replace(extensions, tools=tools)


class Trial(Models):
    """Print each step of an agent.

    :param replies: what the model of the agent says. Then no model is asked.
    """

    def __init__(self, replies: list[Any] | None = None):
        super().__init__()
        self.replies = replies
        self.printed = 0

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        if operation == STEP:
            steps = payload["payload"]["steps"]
            for step in steps[self.printed :]:
                print_json("tool", step.get("result", step))
            self.printed = len(steps)
        if operation == STEP and self.replies == []:
            raise NoAnswerError("the file has no more replies")
        reply = await super().call(operation, payload, timeout)
        if operation in {CHOOSE, STEP}:
            print_json("model", reply)
        return reply

    def dispatch(self, operation: str, payload: dict[str, Any]):
        if self.replies is None or operation == "retrieve":
            try:
                return super().dispatch(operation, payload)
            except ReplyError as error:
                # Its words are fixed and never have the reply. Any other
                # error still becomes "backend unavailable".
                raise BackendFailure(str(error)) from None
        if operation == STEP:
            return self.replies.pop(0)
        return _JUDGED[operation]


def print_json(who: str, value: Any):
    print(f"{who}: {json.dumps(value, ensure_ascii=False)}", flush=True)
