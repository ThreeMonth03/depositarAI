"""Let an agent use a tool, and turn the result into data for its model."""

import asyncio
import json
import logging
import time
from bisect import bisect_right
from collections.abc import Callable
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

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

from .ask import json_size
from .catalog_search import CatalogSearch
from .foreign_code import ThreadsBusyError, ThreadTimeoutError
from .load import Extensions
from .remote_tool import RemoteTool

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


def as_data(result: Any, size: int):
    """Return a result as JSON data, or its start if it is long.

    :raises TypeError: for a result that JSON can't hold.
    :raises UnicodeEncodeError: for a text with a broken character.
    """
    is_table = isinstance(result, Table)
    is_list = isinstance(result, List)
    if isinstance(result, BaseModel):
        display = isinstance(result, Text | Table | List)
        result = result.model_dump(
            mode="json", exclude={"kind"} if display else None
        )
    text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    # Python can hold a broken character, but no request can.
    text.encode()
    if len(text) <= size:
        return json.loads(text)
    if is_table:
        return _first_rows(result, size)
    if is_list:
        return _list_preview(result, size)
    if (
        isinstance(result, dict)
        and "cut" not in result
        and (cut := _short_fields(result, size))
    ):
        return cut
    preview = {"start": "", "note": "the rest is too long"}
    return {**preview, "start": _start(text, size - json_size(preview))}


def _start(text: str, left: int):
    lengths = range(1, len(text) + 1)
    count = bisect_right(lengths, left, key=lambda n: json_size(text[:n]) - 2)
    return text[:count]


def _short_fields(data: dict[str, Any], size: int):
    """Cut only the longest field, because another can name the next page."""
    longest = max(data, key=lambda name: json_size(data[name]))
    value = data[longest]
    if isinstance(value, list):

        def first(count: int):
            note = f"{longest}: the first {count} of {len(value)}"
            return {**data, longest: value[:count], "cut": note}

        # The search takes a few looks, even at a list of 200,000 items.
        count = bisect_right(
            range(1, len(value)), size, key=lambda n: json_size(first(n))
        )
        if count:
            return first(count)
    cut = {**data, longest: "", "cut": f"{longest}: only its start"}
    if (left := size - json_size(cut)) < 1:
        return None
    text = (
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False)
    )
    return {**cut, longest: _start(text, left)}


def _list_preview(data: dict[str, Any], size: int):
    """Keep the numbering even when the titles alone need shortening."""
    items = dict(enumerate(data["items"], 1))
    notes = {str(n): item["note"] for n, item in items.items() if item["note"]}
    longest = max(len(item["text"]) for item in items.values())

    def titles(width: int):
        return {
            str(n): item["text"]
            if len(item["text"]) <= width
            else item["text"][: width - 1] + "…"
            for n, item in items.items()
        }

    full = titles(longest)

    complete = _numbered_list(full, notes, len(notes))
    if json_size(complete) <= size:
        return complete

    def shortened(width: int):
        preview = _numbered_list(titles(width), {}, len(notes))
        left_out = f", {preview['note']}" if notes else ""
        return {**preview, "note": f"titles shortened{left_out}"}

    if json_size(_numbered_list(full, {}, len(notes))) > size:
        width = bisect_right(
            range(1, longest + 1), size, key=lambda n: json_size(shortened(n))
        )
        if width:
            return shortened(width)
        # At 250 characters, 20 numbered ellipses leave room only for
        # a short note. A zero width would keep all but the last letter.
        note = "all text cut" if notes else "titles cut"
        preview = {"titles": titles(1), "note": note}
        if json_size(preview) > size:
            # Even one character can take two places in JSON.
            preview["titles"] = {str(n): "…" for n in items}
        return preview

    descriptions = {}
    for number, note in notes.items():
        candidate = {**descriptions, number: note}
        if json_size(_numbered_list(full, candidate, len(notes))) <= size:
            descriptions = candidate
    return _numbered_list(full, descriptions, len(notes))


def _numbered_list(
    titles: dict[str, str], descriptions: dict[str, str], total: int
):
    preview: dict[str, Any] = {"titles": titles}
    if descriptions:
        preview["descriptions"] = descriptions
    missing = total - len(descriptions)
    if missing:
        noun = "description" if missing == 1 else "descriptions"
        preview["note"] = f"{missing} {noun} omitted"
    return preview


def _first_rows(table: dict[str, Any], size: int):
    """Keep the whole rows that fit, and say how many there are."""
    rows = table["rows"]
    for count in range(len(rows) - 1, -1, -1):
        note = f"the first {count} of {len(rows)} rows"
        cut = {**table, "rows": rows[:count], "note": note}
        if json_size(cut) <= size:
            return cut
    return {"rows": [], "note": f"the first 0 of {len(rows)} rows"}
