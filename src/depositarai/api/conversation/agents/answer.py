"""Let an agent of the operator answer a message, within fixed limits."""

import asyncio
import logging
import time
from typing import cast

from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.translation import needs_translation
from depositarai.api.conversation.wire.agent_settings import SEARCH
from depositarai.api.conversation.wire.turn_replies import (
    AgentAnswer,
    TurnResponse,
)
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.admission import Busy
from depositarai.api.shared.backend_contract import BackendFailure
from depositarai.extension import Text, Turn

from .ask import CHOOSE, STEP, choice_request, step_request, visitor_time
from .load import Extensions
from .use_tool import use_tool

LOGGER = logging.getLogger(__name__)
CHOOSE_S = 10
STEP_S = 30
CHECK_S = 5
# For all steps. But a message can take a minute before: 30 seconds in line, 20
# for the judges and 10 for the choice. Then only 20 are left for the agent.
AGENT_S = 60
# Kept for the search if the agent fails: 30 for the plan, and 10 for a plain
# search without one.
SEARCH_S = 40
# All results of a message together, so that they fit into the context.
MAX_RESULTS_CHARS = 8000
MAX_REPLY_CHARS = 2000
MAX_DISPLAYS = 4
# What each judge may say about a message for an agent.
_HARMLESS = {
    "scope_verdict": {"search", "out_of_scope"},
    "second_opinion": {"data", "nothing"},
}


class NoAnswerError(Exception):
    """The agent has nothing that the page should show."""


async def answer(
    turn: TurnContext, extensions: Extensions, is_edit: bool
) -> TurnResponse | None:
    """Return the reply of an agent.

    None means that no agent takes the message, or that the agent failed. The
    site then goes on as if there were no agents.

    :param is_edit: whether the message only changes conditions.
    """
    if not extensions.agents or not _is_harmless(turn):
        return None
    name = SEARCH
    try:
        name = await chosen(turn, extensions, is_edit)
        if name == SEARCH:
            return None
        left = turn.deadline - time.monotonic() - SEARCH_S
        async with asyncio.timeout(min(AGENT_S, left)):
            return await _answered(turn, extensions, name)
    except (BackendFailure, Busy, NoAnswerError, TimeoutError) as error:
        LOGGER.warning(
            "conversation_agent_failed request_id=%s agent=%s kind=%s",
            turn.request_id,
            name,
            type(error).__name__,
        )
        extensions.explain(f"the agent {name}", error)
        return None


def _is_harmless(turn):
    """Whether the scope check and the second opinion find nothing wrong.

    The second opinion alone notices a person in distress, so every site has
    it. A search in spite of a refusal has none, so no agent takes it. The
    planner judges later, and only a message for the search.
    """
    verdicts = turn.verdicts
    return "second_opinion" in verdicts and all(
        verdict in _HARMLESS.get(judge, ())
        for judge, verdict in verdicts.items()
    )


async def chosen(
    turn: TurnContext, extensions: Extensions, is_edit: bool = False
) -> str:
    """Return the name of the agent that takes the message, or ``search``."""
    # A change of a condition in the panel never gets here.
    request = cast(TurnRequest, turn.request)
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


async def _answered(turn, extensions, name):
    agent = extensions.agents[name]
    steps, displays = [], []
    size = MAX_RESULTS_CHARS // agent.settings.steps
    tools = [(tool, extensions.tools[tool]) for tool in agent.settings.tools]
    # The last form offers no tool, so the model has to answer.
    for offered in [*[tools] * agent.settings.steps, []]:
        done = [_for_model(step) for step in steps]
        request = step_request(turn.request, agent, offered, done)
        reply = await turn.call(STEP, request, STEP_S)
        if type(reply) is not dict:
            break
        if "answer" in reply:
            text = await _checked(turn, agent, reply["answer"], steps)
            return turn.response(
                "ok",
                text,
                reason="agent_answer",
                answer=AgentAnswer(
                    agent=name,
                    title=agent.settings.title,
                    displays=displays[-MAX_DISPLAYS:],
                ),
            )
        used, given = reply.get("tool"), reply.get("input")
        if type(given) is not dict or used not in [
            tool for tool, _ in offered
        ]:
            raise NoAnswerError(_wrong_step(agent.settings, reply))
        step, shown = await use_tool(turn, extensions, used, given, size)
        steps.append(step)
        displays += [shown] if shown else []
    raise NoAnswerError("the reply of the model is no JSON object")


def _for_model(step):
    outcome = {"error": step.error} if step.error else {"result": step.result}
    return {"tool": step.tool, "input": step.input, **outcome}


def _wrong_step(settings, reply):
    if type(reply.get("input")) is not dict or "tool" not in reply:
        return "the model gave neither an answer nor a tool with its input"
    if reply["tool"] in settings.tools:
        return f"it may use only {settings.steps} tools for one message"
    names = ", ".join(settings.tools) or "no tool"
    return f"the model asked for {reply['tool']}, but the agent has {names}"


async def _checked(turn, agent, reply, steps):
    """Let the agent judge the reply of its model."""
    if type(reply) is not str:
        raise NoAnswerError("the answer of the model is no text")
    message, previous = turn.request.query, turn.request.previous_answer
    seen = Turn(
        message=message,
        language="en" if needs_translation(message) else "zh",
        reply=reply,
        steps=steps,
        previous=previous.message if previous else "",
        now=visitor_time(turn.request) or "",
    )
    try:
        return await agent.threads.run(
            _shown, agent.code, seen, seconds=CHECK_S
        )
    except Exception as error:
        # The code of an operator can raise anything.
        raise NoAnswerError("the method answer") from error


def _shown(code, seen):
    """Return the answer by the same rules as a text from a tool."""
    text = code.answer(seen)
    if isinstance(text, str):
        text = text.strip()[:MAX_REPLY_CHARS]
    return Text(text=text).text
