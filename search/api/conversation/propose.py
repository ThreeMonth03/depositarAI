"""Request, decode and retry model proposals."""

from pydantic import ValidationError

from ..shared.admission import Busy
from ..shared.backend import BackendFailure, observe_stage
from ..shared.dates import Interval
from ..shared.schemas import StrictModel
from ..shared.stages import (
    Action,
    current_trace,
    record_planning,
    stage_status,
)
from .planner_models import PlannerTurnPlan

# Unreadable worker output allows a retry before plain search.
UNREADABLE_PLANS = ("planner_incomplete", "planner_invalid_output")
# One planner generation; well under the turn deadline.
PLAN_TIMEOUT_S = 60
# Malformed extension edits ask the user instead of failing the turn.
EXTENSION_ERRORS = {
    "planner_invalid_extensions": "extension_not_stated",
    "planner_extension_limit": "unsupported_condition",
}


class PlannerUnavailable(Exception):
    """The initial planner call could not supply a proposal."""


async def first(call, payload):
    try:
        return await _call(call, payload, PLAN_TIMEOUT_S)
    except (BackendFailure, Busy, TimeoutError) as error:
        stage_status("Propose", "failed")
        raise PlannerUnavailable from error


def read(output, model: type[StrictModel] = PlannerTurnPlan):
    """Give malformed adapter replies the worker's bounded retry policy."""
    code = output.get("error") if isinstance(output, dict) else None
    if code in (*UNREADABLE_PLANS, *EXTENSION_ERRORS):
        return output
    try:
        if code == "planner_reversed_time":
            Interval.model_validate(output.get("time"))
        else:
            model.model_validate(output)
    except ValidationError:
        return {"error": "planner_invalid_output"}
    return output


async def retry(
    call, payload, timeout, first, *, timed="conversation_plan_retry"
):
    try:
        return await _call(
            call,
            payload,
            timeout,
            timed=timed,
        )
    except BackendFailure:
        return first
    except (Busy, TimeoutError):
        if first.get("error") in UNREADABLE_PLANS:
            return first
        raise


async def _call(call, payload, timeout, **kwargs):
    with observe_stage("Propose"):
        output = await call("conversation_plan", payload, timeout, **kwargs)
    if current_trace.get() is not None and type(output) is dict:
        action = output.get("action")
        if action == "needs_file_contents":
            action = Action.ASK_SHOWN_RECORD
        if isinstance(action, str) and action in {
            item.value for item in Action
        }:
            record_planning("Propose", action)
    return output
