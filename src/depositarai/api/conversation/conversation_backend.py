"""Run the conversation's model calls in the API backend."""

from collections.abc import Mapping
from typing import Any

from depositarai.api.retrieval.retrieval_backend import RetrievalBackend
from depositarai.api.retrieval.retrieval_backend import run as retrieval_run
from depositarai.api.shared.config import Settings
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.api.shared.stages import record_model_call
from depositarai.ollama import AnswerModelClient

from . import catalog_answers, file_quotes, second_opinion, translation
from .agents import ask as agents
from .flow import PlacedPiece
from .overview import ask as overview
from .turn.ask import PlannerRequest, generate


def plan(payload: Mapping[str, Any]):
    """Return the planner's reply as text; the engine validates it."""
    result = generate(
        AnswerModelClient(ModelTransport("answer", keep_alive=-1)),
        PlannerRequest.model_validate(payload),
    )
    record_model_call("conversation_plan", result)
    if result["status"] != "ok":
        return {"error": "planner_incomplete"}
    return {"reply": result["visible_output"]}


MODEL_TASKS = {
    second_opinion.OPERATION: second_opinion.generate,
    "conversation_plan": plan,
    "conversation_translate": translation.generate,
    "conversation_overview": overview.generate,
    "conversation_catalog_answer": catalog_answers.generate,
    file_quotes.OPERATION: file_quotes.generate,
    **agents.TASKS,
}


class ConversationBackend(RetrievalBackend):
    operations = RetrievalBackend.operations | MODEL_TASKS.keys()
    summary: dict[str, PlacedPiece] | None = None

    def __init__(self, *, settings: Settings | None = None, **kwargs: Any):
        super().__init__(**kwargs)
        self._settings = settings

    def dispatch(self, operation: str, payload: dict[str, Any]):
        if operation not in ConversationBackend.operations:
            raise ValueError("unsupported operation")
        if task := MODEL_TASKS.get(operation):
            if task is overview.generate:
                return overview.generate(payload, steps=self.summary)
            return task(payload)
        settings = self._settings or Settings.from_environment()
        return retrieval_run(operation, payload, settings)
