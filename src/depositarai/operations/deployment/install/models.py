"""Ask each model service of the settings one question before the rest.

The question is invented. A good reply shows that the service takes the key,
knows the model and keeps to a JSON schema.
"""

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from depositarai.api.conversation.turn.ask import (
    generate,
    matches_schema,
    planner_request,
    read_reply,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.shared.model_service import ModelService
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.api.shared.setup_errors import SetupError
from depositarai.model_policy import PLANNER_MODEL, PLANNER_MODEL_DIGEST
from depositarai.ollama import AnswerModelClient
from depositarai.operations.deployment.release.commands import ReleaseError
from depositarai.operations.models import preparation
from depositarai.serialization import strict_json
from depositarai.transport.http import HTTPTransport

# Some services load the model only when somebody asks it.
SECONDS = 120
REPLIES = [{"colour": "green"}, {"colour": "red"}]
QUESTION = {
    "model": "",
    "messages": [{"role": "user", "content": "Which colour has grass?"}],
    "format": {
        "type": "object",
        "properties": {"colour": {"type": "string", "enum": ["green", "red"]}},
        "required": ["colour"],
    },
}


def local_answer(models: Mapping[str, Mapping[str, Any]]):
    """The chart starts the pinned answer on GPUs without a private scope."""
    if not models.get("answer"):
        return False
    answer = models["answer"]
    return (
        not answer["address"]
        and answer["device"] != "cpu"
        and models["scope"]["use"] == "answer"
    )


def prepare_answer(folder: Path):
    """Resume the verified download into the read-only mount of Ollama."""
    store = folder / "models/api"
    store.mkdir(mode=0o700, exist_ok=True)
    print(f"{PLANNER_MODEL} SHA-256 {PLANNER_MODEL_DIGEST}", flush=True)
    preparation.fetch(store, answer_only=True)


def services(roles: Mapping[str, Mapping[str, Any]], keys: Mapping[str, str]):
    """Give the planner the one call when several roles share a service."""
    asked: set[ModelService] = set()
    for role in ("answer", "scope", "summary"):
        model = roles.get(role, {})
        if model.get("api") != "openai":
            continue
        service = ModelService(
            model["address"].rstrip("/"),
            model["model"],
            model.get("effort", ""),
            keys.get(model.get("keySecret", ""), ""),
        )
        if service not in asked:
            asked.add(service)
            yield role, service


def check(
    roles: Mapping[str, Mapping[str, Any]],
    keys: Mapping[str, str],
    transport: HTTPTransport,
):
    """Ask each changed service once, through the search API's network."""
    for role, service in services(roles, keys):
        if role == "answer":
            host = urlsplit(service.address).hostname
            print(f"Each question of a visitor will go to {host}.")
        print(f"Asking the model of {role} a question.", flush=True)
        if fault := _fault(service, role, transport):
            if name := roles[role].get("keySecret"):
                fault += f" (Secret {name})"
            raise ValueError(f"the test of models.{role} failed: {fault}")


def _fault(service: ModelService, role: str, transport: HTTPTransport):
    """Return only fixed diagnoses, even when a service repeats the key."""
    try:
        if role == "answer":
            return _plan(service, transport)
        result = transport.send(
            service.request(QUESTION), timeout=SECONDS, max_bytes=1024**2
        )
        reply = strict_json(service.reply(QUESTION, result))
        if reply["done_reason"] != "stop":
            return "the model's reply is incomplete"
        if strict_json(reply["message"]["content"].encode()) in REPLIES:
            return ""
    except SetupError as error:
        return str(error)
    except ReleaseError:
        raise
    except TimeoutError:
        return "the service didn't answer in time"
    except OSError:
        return "the search API can't reach the service"
    except (ValueError, RecursionError):
        pass
    return "the reply doesn't follow the JSON schema"


def _plan(service: ModelService, transport: HTTPTransport):
    """Try a first search without conditions, titles or a previous subject."""
    query = "Find datasets about rain"
    state = SearchState()
    question = planner_request(query, state, (), {})
    client = ModelTransport(
        "answer",
        service=replace(service, require_wrapper=True),
        transport=transport,
    )
    result = generate(AnswerModelClient(client), question)
    if result["status"] != "ok":
        return "the model's reply is incomplete"
    text = result["visible_output"]
    if result["visible_characters"] != len(text) or not matches_schema(
        strict_json(text.encode()), question.reply_schema
    ):
        return "the reply doesn't follow the JSON schema"
    try:
        plan = read_reply(text, query, state, (), {})
    except ValueError:
        return "the reply gives no usable search"
    if plan.kind != "new_search" or not plan.topic or plan.foreign_topic:
        return "the reply gives no usable search"
    return ""
