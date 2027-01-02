"""Print each kind of request that this site sends to its answer model.

The prompt of the subject check has its test in test_scope_classifier.py.
A process reads DEPOSITAR_SITE once, so another site needs its own process.
"""

import asyncio
import json
import os
from contextlib import suppress
from typing import get_args
from unittest.mock import patch

from depositarai.api.conversation.agents import ask as agents
from depositarai.api.conversation.conversation_backend import MODEL_TASKS
from depositarai.api.conversation.overview import ask as overview
from depositarai.api.conversation.turn.ask import PlannerRequest
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared import model_transport
from depositarai.conditions import fact_question
from depositarai.operations.deployment.refresh import upload_groups
from tests.support.dataset_fixtures import IDS
from tests.support.model_requests import ADDRESS, OurModel, dispatch

# Each of these adds a text to the prompt. which_list has its own prompt, and
# follow_up only chooses the model.
NOTES = tuple(
    name
    for name, field in PlannerRequest.model_fields.items()
    if field.annotation is bool and name not in {"which_list", "follow_up"}
)
SECOND_TRIES = get_args(
    get_args(PlannerRequest.model_fields["second_try"].annotation)[0]
)
QUESTION = {
    "question": "water",
    "resources": [{}],
    "passages": [{"number": 1}],
}
SUMMARY = "conversation_overview"


def plan(**notes):
    request = PlannerRequest(message="water", reply_schema={}, **notes)
    return "conversation_plan", request.model_dump()


# The operation and an input, for each text that a request can have.
INPUTS = {
    "second opinion": (
        "conversation_second_opinion",
        {"message": "water", "search": None},
    ),
    "section about the site": (
        "conversation_site_section",
        {"message": "water"},
    ),
    "plan": plan(),
    "plan with every note": plan(**dict.fromkeys(NOTES, True)),
    **{f"plan again, {why}": plan(second_try=why) for why in SECOND_TRIES},
    "plan again, unchanged with limits": plan(
        second_try="unchanged", limits=True
    ),
    "which list": plan(which_list=True),
    "into Chinese": ("conversation_translate", {"topic": "coral reef"}),
    "lake into Chinese": (
        "conversation_translate",
        {"topic": "Sun Moon Lake levels"},
    ),
    "into English": ("conversation_translate", {"topic": "海溫"}),
    "lake into English": ("conversation_translate", {"topic": "日月潭水質"}),
    "catalog answer": ("conversation_catalog_answer", QUESTION),
    "file quotes": ("conversation_file_quotes", QUESTION),
    "choose an agent": (
        agents.CHOOSE,
        agents.choice_request(TurnRequest(query="water"), {}),
    ),
    "agent": (
        agents.STEP,
        {"prompt": agents.step_prompt("", {}), "payload": {}, "schema": {}},
    ),
}


def sent(operation, payload):
    model = OurModel("{}")
    with suppress(ValueError):  # The invented reply fits no task.
        dispatch(operation, payload, model)
    [(_, body)] = model.requests
    return body.decode()


def summary(language):
    model = OurModel("{}")
    request = overview.OverviewRequest(
        query="water",
        output_language=language,
        catalog_manifest_sha256="a" * 64,
        dataset_ids=IDS[:1],
    )
    records = overview.SummaryRecords(request, [{"title": "water"}])
    turn = overview.Summary(request, None, None)
    with (
        patch.dict(os.environ, SEARCH_API_ANSWER_ADDRESS=ADDRESS),
        patch.object(model_transport, "UrllibTransport", return_value=model),
    ):
        asyncio.run(overview.WriteDrafts().run(turn, records))
    [(_, body)] = model.requests
    return body.decode()


def requests():
    """Return the text of each request by a name for it."""
    assert MODEL_TASKS.keys() == {SUMMARY} | {op for op, _ in INPUTS.values()}
    items = fact_question.ITEMS
    return {
        **{name: sent(*given) for name, given in INPUTS.items()},
        "summary in Chinese": summary("zh-TW"),
        "summary in English": summary("en"),
        "find facts": str(fact_question.search(items)),
        "check facts": str(fact_question.check(items)),
        "upload groups": str(upload_groups._MEASURED),
    }


if __name__ == "__main__":
    print(json.dumps(requests()))
