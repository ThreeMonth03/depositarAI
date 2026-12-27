"""Time one search and keep its working fields out of the reply."""

import time
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from depositarai.api.shared.admission import TURN_DEADLINE_S
from depositarai.api.shared.backend import LocalBackend, call_before
from depositarai.api.shared.backend_contract import (
    BackendFailure,
    parent_deadline,
)
from depositarai.api.shared.config import Settings

from .replay import publish_replay, start_capture
from .results import RANKING

if TYPE_CHECKING:
    from .schemas import RetrievalRequest


class RetrievalFailure(StrEnum):
    """The warnings that end a search, even if earlier steps recovered."""

    ELIGIBILITY = "eligibility_unavailable"
    RETRIEVAL = "retrieval_unavailable"
    CONDITIONS = "condition_filter_unavailable"


class SearchRun:
    def __init__(
        self,
        backend: LocalBackend | None,
        settings: Settings,
        request: "RetrievalRequest",
        request_id: str,
        request_deadline: float,
        capture_replay: bool,
    ):
        self.backend = backend
        self.settings = settings
        self.request = request
        self.facet_rows: dict[str, str | None] = {}
        self.start = time.monotonic()
        self.deadline = min(
            self.start + TURN_DEADLINE_S,
            request_deadline,
            parent_deadline.get(),
        )
        self.result: dict[str, Any] = {
            "api_version": "1",
            "request_id": request_id,
            "revision": self.settings.revision,
            "catalog_manifest_sha256": self.settings.manifest_sha256,
            "mode": "ai",
            "status": "ok",
            "decision": "search",
            "cards": [],
            "ranking": RANKING,
            "rerank_status": "not_run"
            if self.settings.rerank_enabled
            else "disabled",
            "candidate_count": 0,
            "warnings": [],
            "timing_ms": {},
            "context_used": None,
            "parsed_conditions": request.conditions.model_dump(),
            "applied_conditions": None,
            "filter_scope": "none",
            "condition_counts": {
                "match": 0,
                "unknown": 0,
                "outside": 0,
                "not_checked": 0,
            },
            "relevant_count": None,
            "rerank_scores": None,
            "_rerank_capture": start_capture() if capture_replay else None,
        }

    async def call(self, stage: str, payload: dict[str, Any], timeout: float):
        clock = time.monotonic()
        try:
            # The offline agent tool runner has no backend.
            if self.backend is None:
                raise BackendFailure("No retrieval backend is available.")
            return await call_before(
                self.backend,
                stage,
                payload,
                timeout,
                now=clock,
                deadline=self.deadline,
            )
        finally:
            self.result["timing_ms"][stage] = round(
                (time.monotonic() - clock) * 1000, 3
            )

    def finish(self):
        self.result.pop("_condition_states", None)
        self.result.pop("_condition_parts", None)
        self.result.pop("_relevant", None)
        self.result.pop("_scores", None)
        publish_replay(self.result, self.settings)
        self.result["timing_ms"]["total"] = round(
            (time.monotonic() - self.start) * 1000, 3
        )
        return self.result
