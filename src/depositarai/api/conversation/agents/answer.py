"""Let an agent of the operator answer a message, within fixed limits."""

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from typing import Any, Literal

from depositarai.api.conversation.context import PLAIN_RESERVE_S, TurnContext
from depositarai.api.conversation.wire.agent_settings import SEARCH
from depositarai.api.conversation.wire.turn_replies import (
    MAX_DISPLAYS,
    TurnResponse,
)
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.admission import Busy
from depositarai.api.shared.backend_contract import (
    BackendFailure,
    before_deadline,
)
from depositarai.extension import (
    MAX_REPLY_CHARS,
    Agent,
    List,
    Step,
    Table,
    Text,
    Turn,
)
from depositarai.http_server.request_audit import log_diagnostic
from depositarai.serialization import compact_json

from .ask import (
    CHOOSE,
    STEP,
    choice_request,
    fit_text,
    json_size,
    step_request,
    visitor_time,
)
from .load import Extensions, LoadedTool, include_inputs
from .remote_tool import RemoteTool
from .use_tool import RepeatedCallError, outcome, use_tool

LOGGER = logging.getLogger(__name__)
CHOOSE_S = 10
STEP_S = 30
CHECK_S = 5
# For all steps. But a message can take 70 seconds before: 30 in line, 30 for
# the judges and 10 for the choice. Then only 10 are left for the agent.
AGENT_S = 60
# Kept for the search if the agent fails: 30 for the plan, and 10 for a plain
# search without one.
SEARCH_S = 30 + PLAIN_RESERVE_S
MIN_RESULT_CHARS = 500
MAX_FAILURES = 2
# What each judge may say about a message for an agent.
_HARMLESS = {
    "scope_verdict": {"search", "out_of_scope"},
    "second_opinion": {"data", "nothing", "this_site"},
}


class NoAnswerError(Exception):
    """The agent has nothing that the page should show."""


async def answer(
    turn: TurnContext[TurnRequest],
    extensions: Extensions,
    is_edit: bool,
) -> TurnResponse | None:
    """Return the reply of an agent.

    None means that no agent takes the message, or that the agent failed. The
    site then goes on as if there were no agents.

    :param is_edit: whether the message only changes conditions.
    """
    if not extensions.agents or not _agents_may_answer(turn.verdicts):
        return None
    name = SEARCH
    try:
        name = await choose_agent(turn, extensions, is_edit)
        if name == SEARCH:
            return None
        now = time.monotonic()
        end = min(now + AGENT_S, turn.deadline - SEARCH_S)
        with before_deadline(end):
            async with asyncio.timeout(end - now):
                return await _run_agent(turn, extensions, name)
    except (BackendFailure, Busy, NoAnswerError, TimeoutError) as error:
        log_diagnostic(
            LOGGER,
            "conversation_agent_failed",
            turn.request_id,
            agent=name,
            kind=type(error).__name__,
        )
        extensions.explain(f"the agent {name}", error)
        return None


def _agents_may_answer(verdicts: Mapping[str, str]):
    """Whether the scope check and the second opinion find nothing wrong.

    The second opinion alone notices a person in distress, so every site has
    it. A search in spite of a refusal has none, so no agent takes it. The
    planner judges later, and only a message for the search.
    """
    return "second_opinion" in verdicts and all(
        verdict in _HARMLESS.get(judge, ())
        for judge, verdict in verdicts.items()
    )


async def choose_agent(
    turn: TurnContext[TurnRequest],
    extensions: Extensions,
    is_edit: bool = False,
) -> str:
    """Return the name of the agent that takes the message, or ``search``."""
    # A change of a condition in the panel never gets here.
    request = turn.request
    asked = request.agent
    if extensions.chooser == "visitor":
        return asked if asked in extensions.agents else SEARCH
    # With "model", a visitor can only ask for the search instead.
    if asked == SEARCH or is_edit or request.record_question:
        return SEARCH  # The message continues the search in force.
    question = choice_request(request, extensions.agents)
    reply = await turn.call(CHOOSE, question, CHOOSE_S)
    name = reply.get("agent") if type(reply) is dict else None
    return name if name in [*extensions.agents] else SEARCH


async def _run_agent(
    turn: TurnContext[TurnRequest], extensions: Extensions, name: str
):
    agent = extensions.agents[name]
    steps, displays = [], []
    space = agent.results_chars
    remaining = agent.settings.steps
    seen = set()
    failures: Counter[str] = Counter()
    allowed = {key: extensions.tools[key] for key in agent.settings.tools}
    text = None
    while text is None:
        tools = {
            key: tool
            for key, tool in allowed.items()
            if failures[key] < MAX_FAILURES
        }
        done = [_for_model(step) for step in steps]
        request = step_request(turn.request, agent, tools, done, remaining)
        for key in failures:
            if key not in tools:
                request["prompt"] += f"{key} is unavailable for this turn.\n"
        include_inputs(request, steps)
        reply = await turn.call(STEP, request, STEP_S)
        language = request["payload"]["language"]
        if type(reply) is dict and reply.keys() == {"answer"}:
            text = await _run_answer_check(
                turn, extensions, name, reply["answer"], steps, language
            )
            continue
        batch = _batch(reply, allowed, tools, remaining, seen)
        # Leave room for later calls even if this batch fills its share.
        share = min(MIN_RESULT_CHARS, space // remaining)
        reserved = share * (remaining - len(batch))
        results, space = await _run_batch(
            turn, extensions, batch, space, reserved, failures, seen
        )
        steps.extend(step for step, _ in results)
        displays.extend(shown for _, shown in results if shown)
        if (
            type(agent.code).after_tools is not Agent.after_tools
            and len(results) == len(reply["uses"])
            and not any(step.failure for step, _ in results)
        ):
            text = await _run_answer_check(
                turn, extensions, name, "", steps, language, after_tools=True
            )
        # A reply with only repeats makes no progress. Ask for the answer.
        remaining = remaining - len(results) if results else 0
    return turn.agent_answer(
        text,
        agent=name,
        title=agent.settings.title,
        displays=displays[-MAX_DISPLAYS:],
    )


@contextmanager
def _log_if_cancelled(
    turn: TurnContext[TurnRequest], results: Sequence[tuple[Step, object]]
):
    """Name the tools that finished. A cancelled batch gives no results."""
    try:
        yield
    except asyncio.CancelledError:
        completed = [
            {"tool": step.tool, "outcome": step.failure or "ok"}
            for step, _ in results
            if step.failure not in {"withdrawn", "busy"}
        ]
        log_diagnostic(
            LOGGER,
            "conversation_agent_batch_interrupted",
            turn.request_id,
            completed=completed,
        )
        raise


async def _run_batch(
    turn: TurnContext[TurnRequest],
    extensions: Extensions,
    batch: Mapping[bytes, dict[str, Any]],
    space: int,
    reserved: int,
    failures: Counter[str],
    seen: set[bytes],
):
    """Share the available space again after each tool returns."""
    results: list[tuple[Step, Text | Table | List | None]] = []
    with _log_if_cancelled(turn, results):
        for index, (key, use) in enumerate(batch.items()):
            name = use["tool"]
            unavailable = f"{name} is unavailable for this turn."
            if failures[name] >= MAX_FAILURES:
                skipped = Step(
                    tool=name,
                    input=use["input"],
                    failure="withdrawn",
                    error=unavailable,
                )
                results.append((skipped, None))
                space -= json_size(unavailable)
                continue
            size = (space - reserved) // (len(batch) - index)
            try:
                step, shown = await use_tool(
                    turn, extensions, use["tool"], use["input"], size, seen
                )
            except RepeatedCallError:
                continue
            if step.failure != "busy":
                seen.add(key)
            step = _count_failure(step, failures, unavailable, size)
            data = step.error or step.result
            space -= json_size(data)
            results.append((step, shown))
    return results, space


def _count_failure(
    step: Step, failures: Counter[str], unavailable: str, size: int
):
    """Tell the model when a tool has failed too often, and fit the error."""
    error = step.error
    if error and step.failure != "no_result":
        failures[step.tool] += 1
        if failures[step.tool] == MAX_FAILURES:
            error = f"{error}\n{unavailable}"
    return replace(step, error=fit_text(error, size)) if error else step


def _for_model(step: Step):
    return {"tool": step.tool, "input": None, **outcome(step)}


def _batch(
    reply: object,
    allowed: Mapping[str, LoadedTool],
    tools: Mapping[str, LoadedTool],
    remaining: int,
    seen: set[bytes],
):
    """Check the whole reply before running its first tool."""
    wrong = "expected an answer or a nonempty list of uses"
    if type(reply) is not dict or reply.keys() != {"uses"}:
        raise NoAnswerError(wrong)
    uses = reply["uses"]
    if type(uses) is not list or not uses:
        raise NoAnswerError(wrong)
    if not remaining:
        raise NoAnswerError("no use of a tool is left for this message")
    batch = {}
    # A service doesn't enforce the limit. The next step offers no more uses.
    for use in uses[:remaining]:
        _check_use(use, allowed)
        if use["tool"] not in tools:
            continue
        try:
            key = _call_key(use, tools[use["tool"]])
        except (TypeError, ValueError, RecursionError):
            raise NoAnswerError("the input must be JSON data") from None
        if key not in seen:
            batch.setdefault(key, use)
    return batch


def _call_key(use: dict[str, Any], tool: LoadedTool):
    """Identify the call before dispatch, even if the reply never arrives."""
    code = tool.code
    if isinstance(code, RemoteTool) and (
        call := code.call_identity(use["input"])
    ):
        try:
            return compact_json(call)
        except ValueError:
            pass
    return compact_json(use)


def _check_use(use: object, tools: Mapping[str, LoadedTool]):
    if type(use) is not dict or use.keys() != {"tool", "input"}:
        raise NoAnswerError("each use needs a tool and its input")
    name = use["tool"]
    if type(name) is not str or name not in tools:
        names = ", ".join(tools) or "no tool"
        raise NoAnswerError(f"the agent has {names}")
    if type(use["input"]) is not dict:
        raise NoAnswerError("the input of a tool must be an object")


async def _run_answer_check(
    turn: TurnContext[TurnRequest],
    extensions: Extensions,
    name: str,
    reply: object,
    steps: Sequence[Step],
    language: Literal["zh", "en"],
    *,
    after_tools: bool = False,
):
    """Check the reply, or let the agent propose one after a batch."""
    if type(reply) is not str:
        raise NoAnswerError("the answer of the model is no text")
    message, previous = turn.request.query, turn.request.previous_answer
    seen = Turn(
        message=message,
        language=language,
        reply=reply,
        steps=steps,
        previous=previous.message if previous else "",
        now=visitor_time(turn.request) or "",
    )
    agent = extensions.agents[name]
    deadline = time.monotonic() + CHECK_S
    if after_tools:
        try:
            # A hook that changes or keeps the steps must not alter ours.
            proposed = await agent.threads.run(
                agent.code.after_tools, deepcopy(seen), seconds=CHECK_S
            )
            if proposed is None:
                return None
            if type(proposed) is not str:
                raise ValueError("after_tools must return text or None")
        except Exception as error:  # noqa: BLE001
            # The code of an operator can raise anything.
            log_diagnostic(
                LOGGER,
                "conversation_agent_failed",
                turn.request_id,
                agent=name,
                method="after_tools",
                kind=type(error).__name__,
            )
            extensions.explain("the method after_tools", error)
            return None
        seen = replace(seen, reply=proposed)
    left = deadline - time.monotonic()
    if left <= 0:
        raise NoAnswerError("no time left for the method answer")
    try:
        return await agent.threads.run(_shown, agent.code, seen, seconds=left)
    except Exception as error:
        # The code of an operator can raise anything.
        raise NoAnswerError("the method answer") from error


def _shown(code: Agent, seen: Turn):
    """Return the answer by the same rules as a text from a tool."""
    text = code.answer(seen)
    if isinstance(text, str):
        text = text.strip()[:MAX_REPLY_CHARS]
    return Text(text=text).text
