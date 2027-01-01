"""Ask a model service samples of a search, from inside the cluster.

The installer runs this module in a Pod with the image of the search API. The
questions need the packages of that image. The machine that installs the site
has none of them. Standard input is a JSON list with the roles and the settings
of the service, and standard output is one JSON string.

The questions are invented. Good replies show that the service takes the key,
knows the model and keeps to these forms. A search has others, too.
"""

import json
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import replace
from typing import Any

from depositarai.api.conversation import (
    catalog_answers,
    file_quotes,
    second_opinion,
    translation,
)
from depositarai.api.conversation.overview import ask as overview
from depositarai.api.conversation.turn.ask import (
    Before,
    generate,
    planner_request,
)
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.reply import read_reply
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.shared.json_schema import OUTSIDE_SCHEMA, OVER_LIMITS
from depositarai.api.shared.model_service import WRONG_FORM, ModelService
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.api.shared.setup_errors import SetupError
from depositarai.catalog.presentation import PublicKey
from depositarai.model_policy import QUESTION_MODEL, QUESTION_MODEL_DIGEST
from depositarai.ollama import AnswerModelClient
from depositarai.scope_classifier import scope_messages, scope_schema
from depositarai.serialization import compact_json, strict_json
from depositarai.transport.http import (
    HTTPTransport,
    UrllibTransport,
    connection_advice,
)

Ask = Callable[[AnswerModelClient], dict[str, Any]]
TITLE, TEXT = "Rain in Taipei", "Hourly, at 20 stations."
PASSAGES = {
    "question": "How many stations measured the rain?",
    "passages": [{"number": 1, "text": TEXT}],
}
FILES = {
    "question": "Which file has the rain of 2020?",
    "resources": [{"number": 1, "name": "Rain 2020", "format": "CSV"}],
}
# A quota per minute can be too small for all questions together.
MAX_PAUSE_SECONDS = 60


def _first_search(client: AnswerModelClient):
    """Try a first search without conditions, titles or a previous subject."""
    query, state = "Find datasets about rain", SearchState()
    result = generate(client, planner_request(query, state, (), {}))
    if result["status"] != "ok":
        return result
    with suppress(ValueError):
        plan = read_reply(result["visible_output"], query, state, (), {})
        if plan.kind == "new_search" and plan.topic and not plan.foreign_topic:
            return result
    raise SetupError("the reply gives no usable search")


def _follow_up(client: AnswerModelClient):
    """Ask for a reply with a field for each part that a search can have."""
    query = "Only CSV files, and I don't mind the year"
    year = {"start": "2020", "end": "2020"}
    state = SearchState.model_validate({"topic": "rain", "time": year})
    before = Before(searches=[SearchState(topic="birds")])
    mentions = read_mentions(query)
    return generate(
        client,
        planner_request(query, state, mentions, {1: TITLE}, before=before),
    )


def _subject_check(client: AnswerModelClient):
    keys = [PublicKey("rain-2020", "slug", "")]
    rules, message = scope_messages("Find rain-2020", public_keys=keys)
    return client.generate(
        rules["content"], message["content"], scope_schema(keys)
    )


def _step(prompt: str, given: Mapping[str, Any], schema: Mapping[str, Any]):
    query = json.dumps(given, ensure_ascii=False)
    return lambda client: client.generate(prompt, query, schema)


_PURPOSE = {
    "the purpose of a message": _step(
        second_opinion.PROMPT,
        {"message": "Find datasets about rain", "search": None},
        second_opinion.Opinion.model_json_schema(),
    )
}
# Samples of the steps of a search that ask each role.
QUESTIONS: dict[str, dict[str, Ask]] = {
    "question": {
        "a search": _first_search,
        "a follow-up": _follow_up,
    },
    "answer": {
        **_PURPOSE,
        "a translation": _step(
            translation.ENGLISH_PROMPT,
            {"topic": "雨量"},
            translation.ENGLISH_SCHEMA,
        ),
        "a quote": _step(
            file_quotes.PROMPT, PASSAGES, file_quotes.reply_schema(PASSAGES)
        ),
        "the choice of a file": _step(
            catalog_answers.PROMPT, FILES, catalog_answers.reply_schema(FILES)
        ),
    },
    # When the site is full, this model alone judges a message.
    "scope": {"the subject check": _subject_check, **_PURPOSE},
    "summary": {
        "a summary": lambda client: client.generate(
            overview.prompt(english=True),
            overview.model_input(
                "rain", [{"title": TITLE, "description": TEXT}]
            ),
            overview.schema(1),
        )
    },
}


def fault(
    roles: Sequence[str], service: ModelService, transport: HTTPTransport
):
    """Say what is wrong in fixed words, because a service may repeat the key.

    The text is empty for good replies.

    :param roles: the role in the settings, and any other that the model has.
    """
    address = f"models.{roles[0]}.address"
    chosen = [asks for role, asks in QUESTIONS.items() if role in roles]
    for name, ask in (pair for asks in chosen for pair in asks.items()):
        found = _fault(ask, service, transport, address)
        left, _ = service.pause()
        if found and 0 < left <= MAX_PAUSE_SECONDS:
            time.sleep(left)
            found = _fault(ask, service, transport, address)
        if "the form of the request" in found and not service.temperature:
            free = replace(service, temperature="none")
            second = _fault(ask, free, transport, address)
            if second != found:  # Some services refuse only our 0.
                found += (
                    f". Without a temperature, {second or 'it answered'}. "
                    f"Try `temperature: none` under models.{roles[0]}"
                )
        if found:
            return f"asked for {name}, {found}"
    return ""


def _fault(
    ask: Ask, service: ModelService, transport: HTTPTransport, address: str
):
    service = replace(service, require_wrapper=True)
    client = ModelTransport("answer", service=service, transport=transport)
    # Of our own models, install asks only this one at an address.
    pin = (QUESTION_MODEL, QUESTION_MODEL_DIGEST) if client.pinned else ()
    try:
        result = ask(AnswerModelClient(client, *pin))
    except SetupError as error:
        return str(error)
    except OSError as error:
        return connection_advice(error, address, "the search API")
    except (ValueError, RecursionError):
        missing = f"the service doesn't have our {QUESTION_MODEL}"
        return missing if client.pinned else WRONG_FORM
    if result["status"] == "ok":
        return ""
    return {
        OUTSIDE_SCHEMA: WRONG_FORM,
        OVER_LIMITS: WRONG_FORM,
        "length": "the reply was cut off. The thinking of the model counts "
        "too",
    }.get(result["done_reason"], "the model's reply is incomplete")


def main():
    roles, settings = strict_json(sys.stdin.buffer.read())
    found = fault(roles, ModelService(**settings), UrllibTransport())
    sys.stdout.buffer.write(compact_json(found))


if __name__ == "__main__":
    main()
