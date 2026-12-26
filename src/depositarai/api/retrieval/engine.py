"""Coordinate retrieval, eligibility, ranking and the final page."""

import contextvars
from contextlib import nullcontext
from typing import TYPE_CHECKING

from depositarai.api.shared.admission import (
    PLAIN_SEARCH_SLOTS,
    PUBLIC_PLAIN_SLOTS,
    Busy,
    ScoreSession,
    Slots,
)
from depositarai.api.shared.backend import LocalBackend, observe_stage
from depositarai.api.shared.backend_contract import BackendFailure
from depositarai.api.shared.config import Settings
from depositarai.api.shared.session_cache import SessionCache
from depositarai.eligibility import EligibilityError

from .candidates import (
    SearchHints,
    confirm_eligible,
    eligibility_unavailable,
    filter_eligible,
    retrieve,
)
from .cards import render_cards
from .conditions import executable_conditions, verify_conditions
from .facets import FacetLabels
from .rerank import Reranker
from .search_run import RetrievalFailure, SearchRun

if TYPE_CHECKING:
    from .schemas import RetrievalRequest

# True while a plain search runs: CPU retrieval in its own slots, never the
# reranker. A context variable holds only for the task that set it.
_PLAIN = contextvars.ContextVar("plain_search", default=False)
_NO_HINTS = SearchHints()


class RetrievalEngine:
    def __init__(self, backend: LocalBackend | None, settings: Settings):
        self.backend, self.settings = backend, settings
        self.retrieval_slots = Slots(max(2, settings.turn_slots))
        # Injected adapters may still need a local group limit. Production
        # claims the shared runner at the actual HTTP exchange.
        rerank_slots = (
            None if getattr(backend, "model_slots", None) else Slots(1)
        )
        self.session_cache = SessionCache()
        self.reranker = Reranker(rerank_slots, self.session_cache)
        self.facets = FacetLabels(settings)
        # Separate, so plain searches never take an admitted turn's room.
        self.plain_slots = Slots(PLAIN_SEARCH_SLOTS)

    async def plain_search(self, request: "RetrievalRequest", request_id: str):
        """Search with only the CPU index and embedding services.

        It runs within its own slots, so it never takes an admitted turn's
        room, and never calls the reranker.

        :raises Busy: when no plain slot is free; nothing ran.
        """
        token = _PLAIN.set(True)
        try:
            slots = PUBLIC_PLAIN_SLOTS.get()
            async with slots.claim() if slots is not None else nullcontext():
                return await self.search(request, request_id)
        finally:
            _PLAIN.reset(token)

    async def search(
        self,
        request: "RetrievalRequest",
        request_id: str,
        session: ScoreSession | None = None,
        *,
        capture_replay: bool = False,
        request_deadline: float = float("inf"),
        hints: SearchHints = _NO_HINTS,
    ):
        """Retrieve, check and rank candidates for verified conditions.

        :raises Busy: when no retrieval slot is free; nothing ran.
        """
        run = SearchRun(
            self.backend,
            self.settings,
            request,
            request_id,
            request_deadline,
            capture_replay,
        )
        result = run.result
        plain = _PLAIN.get()
        slots = self.plain_slots if plain else self.retrieval_slots
        # With reranking enabled, keep at least the configured pool even
        # for a plain search so its counts cover the same fused window.
        pool_limit = request.top_k
        if self.settings.rerank_enabled:
            pool_limit = max(pool_limit, self.settings.rerank_candidates)
        rank = self.settings.rerank_enabled and not plain
        # A hit high in just one branch can fall below the pool in fusion.
        recall_limit = 2 * pool_limit if rank else pool_limit
        try:
            async with slots.claim():
                with observe_stage("retrieval"):
                    conditions = executable_conditions(
                        result["parsed_conditions"]
                    )
                    found = await retrieve(
                        run, conditions, recall_limit, hints
                    )
        except Busy:
            raise
        except (BackendFailure, ValueError, TypeError, KeyError) as error:
            # An unreadable withdrawal list never serves withdrawn datasets.
            warning = (
                RetrievalFailure.ELIGIBILITY
                if isinstance(error, EligibilityError)
                else RetrievalFailure.RETRIEVAL
            )
            result.update(status="unavailable", warnings=[warning])
            return run.finish()
        try:
            await verify_conditions(run, found)
            found, changed = filter_eligible(run, found)
        except EligibilityError:
            eligibility_unavailable(result)
            return run.finish()
        except (BackendFailure, ValueError, TypeError, KeyError):
            result.update(status="unavailable")
            result["warnings"].append(RetrievalFailure.CONDITIONS)
            return run.finish()
        if rank:
            # Score the filtered group afresh after losing a candidate.
            found = await self.reranker.rerank_candidates(
                run, found, None if changed else session
            )
        try:
            with observe_stage("eligibility"):
                confirm_eligible(run, found, changed)
        except EligibilityError:
            eligibility_unavailable(result)
            return run.finish()
        render_cards(run, found, pool_limit, hints, self.facets)
        return run.finish()
