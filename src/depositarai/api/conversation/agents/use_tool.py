"""Let an agent use a tool, and turn the result into data for its model."""

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Any, TypeVar

from pydantic import ValidationError

from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.wire.agent_settings import field_faults
from depositarai.api.shared.backend_contract import parent_deadline
from depositarai.api.shared.mcp import McpError
from depositarai.extension import (
    Failure,
    Form,
    List,
    Step,
    Table,
    Text,
    Tool,
    ToolError,
)
from depositarai.http_server.request_audit import log_diagnostic
from depositarai.serialization import compact_json

from .catalog_search import CatalogSearch
from .foreign_code import ThreadsBusyError, ThreadTimeoutError
from .load import Extensions
from .remote_tool import RemoteTool
from .result_preview import as_data

LOGGER = logging.getLogger(__name__)

_Input = TypeVar("_Input", bound=Form)


def outcome(step: Step):
    """Give the model and the operator the same result or failure."""
    if step.error:
        return {"error": step.error, "failure": step.failure}
    return {"result": step.result}


class RepeatedCallError(Exception):
    """The tool has already had the same input for this message."""


class _WrongInputError(ToolError):
    """The form failed before the tool could run."""


async def use_tool(
    turn: TurnContext,
    extensions: Extensions,
    name: str,
    given: dict[str, Any],
    size: int,
    seen: set[bytes] | None = None,
):
    """Return the step, and what the page shows of it.

    :param size: how many characters of the result the model reads.
    :param seen: the calls so far. A tool that starts adds its own.
    :raises RepeatedCallError: if the tool has had the same input.
    """
    tool = extensions.tools[name]
    result, shown, error = None, None, ""
    failure: Failure = ""
    started = time.monotonic()
    try:
        if isinstance(tool.code, CatalogSearch):
            async with asyncio.timeout(tool.seconds):
                request = _input(tool.code.Input.model_validate, given)
                found = await tool.code.search(
                    request, turn, deadline=started + tool.seconds - 1
                )
            result = as_data(found, size)
        else:
            end = min(parent_deadline.get(), started + tool.seconds)
            found, result = await tool.threads.run(
                _run_tool,
                tool.code,
                given,
                size,
                end,
                name,
                seen,
                seconds=tool.seconds,
            )
        if isinstance(found, Text | Table | List):
            shown = found
    except RepeatedCallError:
        raise
    except ToolError as raised:
        failure = (
            "wrong_input"
            if isinstance(raised, _WrongInputError)
            else "no_result"
        )
        error = str(raised)[:500] or "the tool has no result"
    except Exception as raised:  # noqa: BLE001
        # The code of an operator can raise anything.
        failure, error = _what_happened(raised)
        log_diagnostic(
            LOGGER,
            "conversation_tool_failed",
            turn.request_id,
            tool=name,
            kind=type(raised).__name__,
        )
        extensions.explain(f"the tool {name} failed", raised)
    if failure:
        _end_cancelled_call()
    spent = (time.monotonic() - started) * 1000
    before = turn.timing.get("conversation_tools", 0)
    turn.timing["conversation_tools"] = round(before + spent, 3)
    step = Step(
        tool=name, input=given, result=result, error=error, failure=failure
    )
    return step, shown


def _what_happened(raised: Exception) -> tuple[Failure, str]:
    """Tell the model why the tool has no result.

    Neither the model nor the log gets a text of the error, because it can
    hold a message or a key.
    """
    if isinstance(raised, ThreadsBusyError):
        text = "all threads of this tool are busy. The call did not start."
        return "busy", text
    if isinstance(raised, ThreadTimeoutError):
        return "timeout", "the tool took too long and may still be running"
    if isinstance(raised, TimeoutError):
        return "timeout", "the tool took too long"
    failure = raised.failure if isinstance(raised, McpError) else "failed"
    return failure, "the tool failed"


def _end_cancelled_call():
    """End the turn also if the cleanup of a cancelled call has failed."""
    if (task := asyncio.current_task()) and task.cancelling():
        raise asyncio.CancelledError from None


def _add_call(name: str, request: Form, seen: set[bytes] | None):
    """Compare what the tool gets, so that a default is the same as its value.

    :raises RepeatedCallError: if the tool has had the same input.
    """
    try:
        given = request.model_dump(mode="json", by_alias=True, warnings=False)
        key = compact_json({"tool": name, "input": given})
    except Exception:  # noqa: BLE001
        # A field of the operator can be no JSON. The agent has already
        # compared what the model wrote.
        return
    if seen is not None:
        if key in seen:
            raise RepeatedCallError
        seen.add(key)


def _run_tool(
    code: Tool,
    given: dict[str, Any],
    size: int,
    end: float,
    name: str,
    seen: set[bytes] | None,
):
    """Run all code of the operator, in a thread that nobody else needs.

    The fields of a form can have checks of the operator, and a huge result
    takes time, too.
    """
    validate = (
        code.validate_input
        if isinstance(code, RemoteTool)
        else code.Input.model_validate
    )
    request = _input(validate, given)
    _add_call(name, request, seen)
    try:
        if isinstance(code, RemoteTool):
            found = code.run(request, deadline=end)
        else:
            found = code.run(request)
    except ToolError as error:
        words = str(error)
        # The next request has these words, too.
        words.encode()
        raise ToolError(words) from None
    for kind in (Text, Table, List):
        if isinstance(found, kind):
            # A tool can add rows after the checks of its table.
            fields = found.model_dump(
                include={*kind.model_fields}, warnings=False
            )
            found = kind.model_validate(fields)
    return found, as_data(found, size)


def _input(
    validate: Callable[[dict[str, Any]], _Input], given: dict[str, Any]
) -> _Input:
    try:
        return validate(given)
    except ValidationError as error:
        # Let the model correct several fields in one use. A long list
        # of errors in one field can otherwise fill the whole message.
        first = {}
        for field, line in field_faults(error):
            first.setdefault(field, line)
            if len(first) == 5:
                break
        details = "\n".join(first.values())
        raise _WrongInputError(f"wrong input: {details}") from None
