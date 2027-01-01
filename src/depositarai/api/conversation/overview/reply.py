"""Admit summary requests and assemble worker and HTTP replies."""

import logging
import time

from pydantic import Field

from depositarai.api.conversation.translation import needs_translation
from depositarai.api.conversation.wire.public_replies import (
    OverviewContent,
    OverviewRequest,
    OverviewResponse,
    sentence_counts,
)
from depositarai.api.shared.admission import (
    OVERVIEW_DEADLINE_S as OVERVIEW_DEADLINE_S,
)
from depositarai.api.shared.admission import Busy, ConcurrencyLimit, FairQueue
from depositarai.api.shared.backend import (
    BackendFailure,
    LocalBackend,
    call_before,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.model_service import server
from depositarai.api.shared.schemas import OMITTED
from depositarai.http_server.request_audit import log_diagnostic

from .evidence import require_eligible

# Keep request failures in the conversation engine log category.
LOGGER = logging.getLogger(__name__)


class OverviewEngine:
    """Run one bounded overview without holding a turn's admission slot."""

    def __init__(
        self,
        settings: Settings,
        backend: LocalBackend,
        *,
        slots: ConcurrencyLimit | None = None,
        turns: FairQueue | None = None,
    ):
        self.settings, self.backend = settings, backend
        self.slots = slots if slots is not None else ConcurrencyLimit(1)
        # Without its own service the summary uses the answer model.
        summary = server("summary")
        others = map(server, ("answer", "scope", "question"))
        shared = not summary or summary in others
        self.turns = (
            turns
            if shared and settings.turn_slots == settings.answer_slots == 1
            else None
        )

    async def overview(self, request: OverviewRequest, request_id: str):
        if self.settings.literal_search:
            return OverviewResponse(
                status="none",
                sentences=[],
                revision=self.settings.revision,
                timing_ms={},
            )
        # A turn can own the slot before its first model call. Decline
        # before starting work so the website can keep the summary request.
        if self.turns is not None and self.turns.has_searches:
            raise Busy("search in progress", self.turns.retry_after())
        async with self.slots.claim():
            start = time.monotonic()
            counts = None
            try:
                payload = _worker_payload(request)
                value = await call_before(
                    self.backend,
                    "conversation_overview",
                    payload,
                    OVERVIEW_DEADLINE_S,
                    now=start,
                    deadline=start + OVERVIEW_DEADLINE_S,
                )
                worker = SummaryReply.model_validate(value)
                reply = OverviewResponse(
                    status=worker.status,
                    sentences=worker.sentences,
                    output_language=(
                        payload.get("output_language", "zh-TW")
                        if worker.sentences
                        else None
                    ),
                    revision=self.settings.revision,
                    timing_ms={
                        **worker.timing_ms,
                        **(
                            {"overview_model": worker.model_ms}
                            if worker.model_ms is not None
                            else {}
                        ),
                        "total": round((time.monotonic() - start) * 1000, 3),
                    },
                )
                if any(
                    sentence.sources[-1] > len(request.dataset_ids)
                    for sentence in reply.sentences
                ):
                    raise ValueError("overview source outside the request")
                counts = sentence_counts(worker.sentence_counts)
                if reply.sentences:
                    require_eligible(request.dataset_ids, self.settings)
            except (BackendFailure, KeyError, TypeError, ValueError) as error:
                # Model output and adapter diagnostics stay private.
                log_diagnostic(
                    LOGGER,
                    "overview_failed",
                    request_id,
                    kind=type(error).__name__,
                )
                reply = OverviewResponse(
                    status="unavailable",
                    sentences=[],
                    revision=self.settings.revision,
                    timing_ms={
                        "total": round((time.monotonic() - start) * 1000, 3)
                    },
                )
            reply._sentence_counts = counts
            return reply


def _worker_payload(request: OverviewRequest):
    payload = request.model_dump(exclude={"locale"})
    if request.output_language is None:
        if request.locale == "en" or needs_translation(
            request.submitted_query or request.query
        ):
            payload["output_language"] = "en"
        elif request.locale is not None:
            payload["output_language"] = request.locale
    return payload


class SummaryReply(OverviewContent):
    """Return checked sentences to OverviewEngine.

    Only sentences reach the page. Unknown fields raise a validation error.
    """

    timing_ms: dict[str, float] = Field(default_factory=dict)
    model_ms: float | None = None
    sentence_counts: dict[str, int] | None = OMITTED
