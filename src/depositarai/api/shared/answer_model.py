"""Ask the answer model one question and read its reply as JSON."""

import json
from typing import Any

from depositarai.ollama import AnswerModelClient
from depositarai.serialization import strict_json

from .json_schema import OUTSIDE_SCHEMA, OVER_LIMITS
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
    *,
    checks_limits: bool = False,
    checks_schema: bool = False,
    **options: Any,
) -> Any:
    """Return the reply of the answer model. The caller must check it.

    Errors of the connection stay as they are.

    :param task: the operation that the time and the tokens count for.
    :param payload: the input of the task. The model gets it as JSON.
    :param schema: the JSON Schema that the reply should follow.
    :param checks_limits: the caller also takes a reply of a service with a
        wrong length, count or range, and drops or corrects that part.
    :param checks_schema: the caller also takes any other whole reply of a
        service, and checks it like that of our own model.
    :param options: what else :meth:`AnswerModelClient.generate` takes.
    :raises ReplyError: if the reply is cut off, not JSON or, from a service,
        outside the schema.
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
    reason = result.get("done_reason")
    outside = reason in {OUTSIDE_SCHEMA, OVER_LIMITS}
    checked = (checks_schema and outside) or (
        checks_limits and reason == OVER_LIMITS
    )
    if result["status"] != "ok" and not checked:
        fault = "breaks the schema" if outside else "is cut off"
        raise ReplyError(f"{task}: the reply {fault}")
    try:
        return strict_json(result["visible_output"].encode())
    except ValueError:
        # The original error holds text of the model.
        raise ReplyError(f"{task}: the reply is not JSON") from None
