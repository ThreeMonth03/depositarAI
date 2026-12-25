"""Hold what one conversation turn needs from its arrival to its reply."""

import time
from collections.abc import Sequence
from dataclasses import KW_ONLY, dataclass, field
from typing import Any, Generic, Literal, TypeVar

from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.shared.admission import ScoreSession

from .changes import condition_changes
from .turn.roles import KINDS
from .wire.condition_edits import ConditionEditRequest
from .wire.turn_plan import CommittedPlan
from .wire.turn_replies import TurnResponse
from .wire.types import TurnRequest

# From arrival, including any wait for a slot; below the website's deadline.
TURN_DEADLINE_S = 120


_Request = TypeVar(
    "_Request",
    bound=TurnRequest | ConditionEditRequest,
    default=TurnRequest | ConditionEditRequest,
    covariant=True,
)


@dataclass
class TurnContext(Generic[_Request]):
    settings: Any
    backend: Any
    retrieval: RetrievalEngine
    _request: _Request
    request_id: str
    session: ScoreSession | None = None
    capture_replay: bool = False
    _: KW_ONLY
    arrived: float
    # Set again when a slot is free, so the total excludes the wait.
    started: float
    timing: dict[str, float] = field(default_factory=dict)
    # Names the step that failed, for the log.
    stage: str = "scope"
    exact_ids: Sequence[str] = ()
    # The cards that "Load more" leaves in their places.
    shown_ids: Sequence[str] = ()
    # What the scope step lets this message become.
    kinds: Sequence[str] = KINDS
    # Who judged the message and how, for the event log.
    verdicts: dict[str, str] = field(default_factory=dict)
    # The logs and the optional search records may keep the words of a message
    # only after the planner model has judged that its writer needs no help.
    private: bool = True
    # A failure after the commit still reports the plan.
    plan: CommittedPlan | None = None
    latest_first: bool = False

    @property
    def request(self) -> _Request:
        return self._request

    @property
    def deadline(self) -> float:
        return self.arrived + TURN_DEADLINE_S

    @property
    def clock(self) -> dict[str, str] | None:
        context = self.request.context
        return context.model_dump() if context else None

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        """Call the backend and time the call under its operation."""
        self.stage = operation
        started = time.monotonic()
        try:
            return await self.backend.call(operation, payload, timeout)
        finally:
            before = self.timing.get(operation, 0)
            self.timing[operation] = before + _elapsed_ms(started)

    def response(
        self,
        status: Literal[
            "ok",
            "rejected",
            "clarification_required",
            "unavailable",
            "degraded",
        ],
        message: str,
        **fields: Any,
    ) -> TurnResponse:
        """Build a reply that keeps the committed state by default."""
        self.timing["total"] = _elapsed_ms(self.started)
        before = self.request.state
        fields = {"state": before, "plan": self.plan, **fields}
        others = fields.get("reason") in {"distress", "agent_answer"}
        if isinstance(self.request, TurnRequest) and not others:
            # An edit in the condition row needs no words about it, a person
            # in distress needs other ones, and an agent changes none.
            fields["changes"] = condition_changes(before, fields["state"])
        reply = TurnResponse(
            status=status,
            message=message,
            timing_ms=self.timing,
            revision=self.settings.revision,
            log_without_question=self.private,
            **fields,
        )
        reply._verdicts = self.verdicts
        return reply


def _elapsed_ms(started: float):
    return round((time.monotonic() - started) * 1000, 3)
