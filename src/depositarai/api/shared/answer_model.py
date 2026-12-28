"""Ask the answer model one question and read its reply as JSON."""

import json
from typing import Any

from depositarai.ollama import AnswerModelClient
from depositarai.serialization import strict_json

from .model_replies import measure_model_call
from .model_transport import ModelTransport
from .stages import ModelStage


class ReplyError(ValueError):
    """The model stopped too early, or its reply is not JSON."""


def closed_object(properties: dict[str, Any]) -> dict[str, Any]:
    """Return the schema of an object with exactly these fields.

    Some model services refuse a schema that leaves a field open.
    """
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


def ask(
    task: ModelStage,
    prompt: str,
    payload: dict[str, Any],
    schema: dict[str, Any],
    **options: Any,
) -> Any:
    """Return the reply of the answer model. The caller must check it.

    Errors of the connection stay as they are.

    :param task: the operation that the time and the tokens count for.
    :param payload: the input of the task. The model gets it as JSON.
    :param schema: the JSON Schema that the reply should follow.
    :param options: what else :meth:`AnswerModelClient.generate` takes.
    :raises ReplyError: if the reply is cut off or not JSON.
    """
    result = measure_model_call(
        task,
        AnswerModelClient(ModelTransport("answer", keep_alive=-1)).generate,
        prompt,
        json.dumps(payload, ensure_ascii=False),
        schema,
        think="low",
        **options,
    )
    if result["status"] != "ok":
        raise ReplyError(f"{task}: the reply is cut off")
    try:
        return strict_json(result["visible_output"].encode())
    except ValueError:
        # The original error holds text of the model.
        raise ReplyError(f"{task}: the reply is not JSON") from None
