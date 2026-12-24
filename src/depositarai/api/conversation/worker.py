"""Run the conversation's model calls in the private worker process."""

from depositarai.api.retrieval.worker import RetrievalBackend
from depositarai.api.retrieval.worker import run as retrieval_run
from depositarai.api.shared.config import Settings
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.api.shared.stages import record_model_call
from depositarai.ollama import LocalPlanner

from . import catalog_answers, file_quotes, second_opinion, translation
from .overview import ask as overview
from .turn.ask import PlannerRequest, generate


def plan(payload):
    """Return the planner's reply as text; the engine validates it."""
    result = generate(
        LocalPlanner(ModelTransport("answer", keep_alive=-1)),
        PlannerRequest.model_validate(payload),
    )
    record_model_call("conversation_plan", result)
    if result["status"] != "ok":
        return {"error": "planner_incomplete"}
    return {"reply": result["visible_output"]}


class ConversationBackend(RetrievalBackend):
    operations = RetrievalBackend.operations | {
        "conversation_second_opinion",
        "conversation_plan",
        "conversation_translate",
        "conversation_overview",
        "conversation_catalog_answer",
        "conversation_file_quotes",
    }

    def __init__(self, *, settings: Settings | None = None, **kwargs):
        super().__init__(**kwargs)
        self._settings = settings

    def dispatch(self, operation, payload):
        if operation not in ConversationBackend.operations:
            raise ValueError("unsupported operation")
        if operation == "conversation_second_opinion":
            return second_opinion.generate(payload)
        if operation == "conversation_plan":
            return plan(payload)
        if operation == "conversation_translate":
            return translation.generate(payload)
        if operation == "conversation_catalog_answer":
            return catalog_answers.generate(payload)
        if operation == "conversation_file_quotes":
            return file_quotes.generate(payload)
        if operation == "conversation_overview":
            return overview.generate(payload)
        settings = self._settings or Settings.from_environment()
        return retrieval_run(operation, payload, settings)
