"""Hold what one conversation turn needs from its arrival to its reply."""

import logging
import time
from collections.abc import Sequence
from dataclasses import KW_ONLY, dataclass, field
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.shared.admission import (
    TURN_DEADLINE_S as TURN_DEADLINE_S,
)
from depositarai.api.shared.admission import Busy, ScoreCacheSessionKey
from depositarai.api.shared.backend import call_before
from depositarai.api.shared.backend_contract import parent_deadline
from depositarai.extension import MAX_REPLY_CHARS, List, Table, Text
from depositarai.http_server.request_audit import log_diagnostic

if TYPE_CHECKING:
    from .agents.load import Extensions
from .changes import condition_changes
from .wire.agent_settings import AgentTitle
from .wire.condition_edits import ConditionEditRequest
from .wire.turn_plan import CommittedPlan
from .wire.turn_replies import (
    AgentAnswer,
    SitePart,
    TurnResponse,
    TurnStatus,
)
from .wire.types import InterfaceLocale, TurnRequest

LOGGER = logging.getLogger(__name__)

Request = TurnRequest | ConditionEditRequest

# Keep time for a plain search if planning fails.
PLAIN_RESERVE_S = 10

_Request = TypeVar(
    "_Request",
    bound=Request,
    default=Request,
    covariant=True,
)


@dataclass
class TurnContext(Generic[_Request]):
    settings: Any
    backend: Any
    retrieval: RetrievalEngine
    _request: _Request
    request_id: str
    session: ScoreCacheSessionKey | None = None
    capture_replay: bool = False
    _: KW_ONLY
    arrived: float
    network: str | None = None
    count_pages: bool = field(init=False)
    # The deadline can expire after counting, during the catalog read.
    count_fallback: TurnResponse | None = None
    extensions: "Extensions | None" = None
    # Set again when a slot is free, so the total excludes the wait.
    started: float
    timing: dict[str, float] = field(default_factory=dict)
    # Only names from the checked flow and its declarations reach the log.
    step: str = "queue"
    failure: str = ""
    # The operation within that step.
    stage: str = "scope"
    # The cards that "Load more" leaves in their places.
    shown_ids: Sequence[str] = ()
    crowded: bool = False
    scope_started: bool = False
    # A step of a site can keep something here for a later one. Nothing else
    # reads it, and it ends with the message.
    step_data: dict[str, Any] = field(default_factory=dict)
    # Who judged the message and how, for the event log.
    verdicts: dict[str, str] = field(default_factory=dict)
    # Where the search stopped, and why it had no plan.
    failure_codes: dict[str, str] = field(default_factory=dict)
    # The section that answers the message, if it asks about the site itself.
    about_site: SitePart | None = None
    let_through: bool | None = None

    # A failed search still reports the plan.
    plan: CommittedPlan | None = None
    latest_first: bool = False
    # Action and omitted conditions, until the final eligibility check.
    pending_commit: tuple[str, Sequence[str]] | None = field(
        default=None, init=False
    )
    # Keep the page language even when a step replaces the message.
    locale: InterfaceLocale | None = field(init=False)

    def __post_init__(self):
        self.locale = self._request.locale
        self.count_pages = (
            isinstance(self._request, TurnRequest)
            and self._request._count_pages
        )

    @property
    def private(self) -> bool:
        """Keep the words private until the answer model clears them."""
        if self.crowded:
            return True
        if isinstance(self.request, ConditionEditRequest):
            return False
        if self.settings.literal_search:
            return True
        if self.request.scope_override:
            return (
                not self.request.judged
                or self.verdicts.get("second_opinion") == "distress"
            )
        return self.verdicts.get("second_opinion") not in {
            "nothing",
            "data",
            "forbidden",
            "this_site",
        }

    @property
    def request(self) -> _Request:
        """Return the incoming request until use_message replaces it."""
        return self._request

    def use_message(self: "TurnContext[TurnRequest]", request: TurnRequest):
        """Let all later steps see the message that a step has changed.

        ReadMessage and LiteralTopic do this with the one that they get.
        """
        # A rewrite changes the message, never the language of the page.
        if request.locale != self.locale:
            request = request.model_copy(update={"locale": self.locale})
        self._request = request

    @property
    def deadline(self) -> float:
        return min(self.arrived + TURN_DEADLINE_S, parent_deadline.get())

    @property
    def clock(self) -> dict[str, str] | None:
        context = self.request.context
        return context.model_dump() if context else None

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        """Call the backend and time the call under its operation."""
        self.stage = operation
        if self.crowded:
            # A site piece using the turn's services cannot spend a second
            # call or use the answer model outside the turn queue.
            if operation != "scope" or self.scope_started:
                raise Busy()
            self.scope_started = True
        started = time.monotonic()
        try:
            return await call_before(
                self.backend,
                operation,
                payload,
                timeout,
                now=started,
                deadline=self.deadline,
            )
        finally:
            before = self.timing.get(operation, 0)
            self.timing[operation] = before + _elapsed_ms(started)

    def log_failure(self, event: str, **codes: str | None):
        """Write a warning, and keep its codes for the turn's own line.

        The monitoring keeps that line and not the warning. Text of an
        exception can contain the question or model output.
        """
        log_diagnostic(LOGGER, event, self.request_id, **codes)
        for name in ("stage", "cause"):
            if code := codes.get(name):
                self.failure_codes[name] = code

    def answer(
        self,
        text: str,
        *,
        agent: str,
        zh: str,
        en: str,
        displays: Sequence[Text | Table | List] = (),
    ) -> TurnResponse:
        """Show an agent reply in the transcript and keep the current search.

        Use a lowercase agent name, a title in each language (1–60
        characters) and text of 1–2,000 characters. Invalid arguments
        raise ValueError before a reply is made.
        """
        if not isinstance(zh, str) or not zh.strip():
            raise ValueError("zh must be a Chinese title")
        if not isinstance(en, str) or not en.strip():
            raise ValueError("en must be an English title")
        return self.agent_answer(
            text,
            agent=agent,
            title=AgentTitle(zh=zh, en=en),
            displays=displays,
        )

    def agent_answer(
        self,
        text: str,
        *,
        agent: str,
        title: AgentTitle,
        displays: Sequence[Text | Table | List],
    ) -> TurnResponse:
        """Use the title already checked with the agent settings."""
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text) > MAX_REPLY_CHARS
        ):
            raise ValueError(
                f"text must have 1–{MAX_REPLY_CHARS:,} characters"
            )
        answer = AgentAnswer(agent=agent, title=title, displays=list(displays))
        return self.response("ok", text, reason="agent_answer", answer=answer)

    def response(
        self,
        status: TurnStatus,
        message: str,
        **fields: Any,
    ) -> TurnResponse:
        """Build a reply that keeps the committed state by default.

        For a line beside agent replies use followup_notice. Use result_note
        below the summary and notices under About these results.
        """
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
        reply._log_codes = self.verdicts | self.failure_codes
        reply._let_through = self.let_through
        return reply


def _elapsed_ms(started: float):
    return round((time.monotonic() - started) * 1000, 3)
