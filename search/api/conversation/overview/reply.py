"""Admit summary requests and assemble worker and HTTP replies."""

import logging
import time

from ...shared.admission import Slots
from ...shared.backend import BackendFailure
from ..public_replies import OverviewResponse
from ..translation import needs_translation
from .evidence import require_eligible

# Keep request failures in the conversation engine log category.
_COORDINATION_LOGGER = logging.getLogger("search.api.conversation.engine")

# One planner generation with a short prompt; well under the turn deadline.
OVERVIEW_DEADLINE_S = 30


class OverviewEngine:
    """Run one bounded overview without holding a turn's admission slot."""

    def __init__(self, settings, backend, *, slots=None):
        self.settings, self.backend = settings, backend
        self.slots = slots if slots is not None else Slots(1)

    async def overview(self, request, request_id):
        async with self.slots.claim():
            start = time.monotonic()
            try:
                value = await self.backend.call(
                    "conversation_overview",
                    _worker_payload(request),
                    OVERVIEW_DEADLINE_S,
                )
                reply = OverviewResponse(
                    status=value["status"],
                    sentences=value["sentences"],
                    revision=self.settings.revision,
                    timing_ms={
                        **value.get("timing_ms", {}),
                        "overview_model": value["model_ms"],
                        "total": round((time.monotonic() - start) * 1000, 3),
                    },
                )
                if reply.sentences:
                    require_eligible(request.dataset_ids, self.settings)
            except (BackendFailure, KeyError, TypeError, ValueError) as error:
                # Model output and adapter diagnostics stay private.
                _COORDINATION_LOGGER.warning(
                    "overview_failed request_id=%s kind=%s",
                    request_id,
                    type(error).__name__,
                )
                return OverviewResponse(
                    status="unavailable",
                    sentences=[],
                    revision=self.settings.revision,
                    timing_ms={
                        "total": round((time.monotonic() - start) * 1000, 3)
                    },
                )
            else:
                return reply


def _worker_payload(request):
    payload = request.model_dump(exclude={"locale", "submitted_query"})
    if request.output_language is None:
        if request.locale == "en" or needs_translation(
            request.submitted_query or request.query
        ):
            payload["output_language"] = "en"
        elif request.locale is not None:
            payload["output_language"] = request.locale
    return payload


def worker_reply(status, timing, sentences=(), model_ms=0.0):
    return {
        "status": status,
        "timing_ms": timing,
        "sentences": list(sentences),
        "model_ms": round(model_ms, 3),
    }
