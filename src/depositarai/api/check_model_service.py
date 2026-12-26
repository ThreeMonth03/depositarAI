"""Ask a model service one question, from inside the cluster.

The installer runs this module in a Pod with the image of the search API. The
planner's request needs the packages of that image. The machine that installs
the site has none of them. Standard input is a JSON list with the role and the
settings of the service, and standard output is one JSON string.

The question is invented. A good reply shows that the service takes the key,
knows the model and keeps to a JSON schema.
"""

import sys
from dataclasses import replace

from depositarai.api.conversation.turn.ask import (
    generate,
    planner_request,
    read_reply,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.shared.json_schema import matches_schema
from depositarai.api.shared.model_service import ModelService
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.api.shared.setup_errors import SetupError
from depositarai.ollama import AnswerModelClient
from depositarai.serialization import compact_json, strict_json
from depositarai.transport.http import HTTPTransport, UrllibTransport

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


def fault(role: str, service: ModelService, transport: HTTPTransport):
    """Say what is wrong in fixed words, because a service may repeat the key.

    The text is empty for a good reply.
    """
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


def main():
    role, settings = strict_json(sys.stdin.buffer.read())
    found = fault(role, ModelService(**settings), UrllibTransport())
    sys.stdout.buffer.write(compact_json(found))


if __name__ == "__main__":
    main()
