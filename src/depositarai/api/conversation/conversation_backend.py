"""Run the conversation's model calls in the API backend."""

from collections.abc import Mapping
from typing import Any

from depositarai.api.retrieval.retrieval_backend import RetrievalBackend
from depositarai.api.shared.model_replies import record_model_call
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.model_policy import QUESTION_MODEL, QUESTION_MODEL_DIGEST
from depositarai.ollama import AnswerModelClient

from . import (
    catalog_answers,
    file_quotes,
    second_opinion,
    site_section,
    translation,
)
from .agents import ask as agents
from .flow import PlacedPiece
from .overview import ask as overview
from .turn.ask import PlannerRequest, generate


def planner_client(request: PlannerRequest):
    """Return the client of the model that plans this message."""
    # The small model reads later messages worse than the answer model.
    role = "answer" if request.follow_up else "question"
    transport = ModelTransport(role, keep_alive=-1)
    if transport.role == "question" and transport.pinned:
        return AnswerModelClient(
            transport, QUESTION_MODEL, QUESTION_MODEL_DIGEST
        )
    return AnswerModelClient(transport)


def plan(payload: Mapping[str, Any]):
    """Return the planner's reply as text; the engine validates it."""
    request = PlannerRequest.model_validate(payload)
    return plan_reply(request, generate(planner_client(request), request))


def plan_reply(request: PlannerRequest, result: dict[str, Any]):
    """Measure the reply and decide whether to pass it to the planner."""
    outcome = record_model_call(
        "conversation_plan", result, request.reply_schema
    )
    if result["status"] != "ok" and outcome != "complete_at_limit":
        return {"error": "planner_incomplete"}
    return {"reply": result["visible_output"]}


MODEL_TASKS = {
    second_opinion.OPERATION: second_opinion.generate,
    site_section.OPERATION: site_section.generate,
    "conversation_plan": plan,
    "conversation_translate": translation.generate,
    "conversation_overview": overview.generate,
    "conversation_catalog_answer": catalog_answers.generate,
    file_quotes.OPERATION: file_quotes.generate,
    **agents.TASKS,
}


class ConversationBackend(RetrievalBackend):
    operations = RetrievalBackend.operations | MODEL_TASKS.keys()
    summary: dict[str, PlacedPiece[overview.Summary]] | None = None

    def dispatch(self, operation: str, payload: dict[str, Any]):
        if operation not in ConversationBackend.operations:
            raise ValueError("unsupported operation")
        if operation == "scope" and "message" in payload:
            return second_opinion.subject(payload)
        if task := MODEL_TASKS.get(operation):
            if task is overview.generate:
                return overview.generate(payload, steps=self.summary)
            return task(payload)
        return super().dispatch(operation, payload)
