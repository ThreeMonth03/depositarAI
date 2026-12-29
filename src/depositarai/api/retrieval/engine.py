"""Coordinate retrieval, eligibility, ranking and the final page."""

import contextvars
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from typing import TYPE_CHECKING

from depositarai.api.shared.admission import (
    PLAIN_SEARCH_CAPACITY,
    PLAIN_WAIT_SECONDS,
    Busy,
    ConcurrencyLimit,
    FairQueue,
    ScoreCacheSessionKey,
)
from depositarai.api.shared.backend import LocalBackend, observe_stage
from depositarai.api.shared.backend_contract import BackendFailure
from depositarai.api.shared.config import Settings
from depositarai.api.shared.session_cache import SessionCache
from depositarai.eligibility import EligibilityError
from depositarai.reranker.contract import DEVICE

from .candidates import (
    SearchHints,
    confirm_eligible,
    eligibility_unavailable,
    filter_eligible,
    request_candidates,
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


def _recall_limit(pool_limit: int, *, rank: bool):
    if not rank:
        # One more candidate tells whether there are more.
        return pool_limit + 1
    # A hit high in just one branch can fall below the pool in fusion. On the
    # CPU, the reranker has no time for more.
    return pool_limit * (1 if DEVICE == "cpu" else 2)


class RetrievalEngine:
    def __init__(self, backend: LocalBackend | None, settings: Settings):
        self.backend, self.settings = backend, settings
        self.retrieval_slots = ConcurrencyLimit(max(2, settings.turn_slots))
        # Injected adapters may still need a local group limit. Production
        # claims the shared runner at the actual HTTP exchange.
        self.session_cache = SessionCache()
        if model_slots := getattr(backend, "model_slots", None):
            self.reranker = Reranker(
                None,
                self.session_cache,
                settings.reranker_copies,
                model_slots.record_failed_copy,
                model_slots.reranker_on_hold,
            )
        else:
            self.reranker = Reranker(ConcurrencyLimit(1), self.session_cache)
        self.facets = FacetLabels(settings)
        # Separate, so plain searches never take an admitted turn's room.
        self.plain_slots = ConcurrencyLimit(PLAIN_SEARCH_CAPACITY)
        # Keep one slot free of public traffic. A waiter holds no CPU slot.
        self.public_plain = FairQueue(
            PLAIN_SEARCH_CAPACITY - 1,
            waiting=1,
            wait_seconds=PLAIN_WAIT_SECONDS,
        )

    @asynccontextmanager
    async def plain_capacity(
        self,
        network: str | None = None,
        *,
        wait: bool = False,
        wait_seconds: float = float("inf"),
    ):
        """Reserve both limits before doing any work on a plain search."""
        async with AsyncExitStack() as stack:
            if network is not None:
                # The network is the client key, so it cannot hold both places.
                try:
                    await stack.enter_async_context(
                        self.public_plain.claim(
                            network, wait=wait, wait_seconds=wait_seconds
                        )
                    )
                except Busy:
                    # Keep the fixed retry hint of the old public limit.
                    raise Busy() from None
            async with self.plain_slots.claim():
                yield

    async def plain_search(
        self,
        request: "RetrievalRequest",
        request_id: str,
        *,
        admitted: bool = False,
        network: str | None = None,
        request_deadline: float = float("inf"),
    ):
        """Search with only the CPU index and embedding services.

        It runs within its own slots, so it never takes an admitted turn's
        room, and never calls the reranker.

        :raises Busy: when no plain slot is free; nothing ran.
        """
        token = _PLAIN.set(True)
        try:
            capacity = (
                nullcontext() if admitted else self.plain_capacity(network)
            )
            async with capacity:
                return await self.search(
                    request, request_id, request_deadline=request_deadline
                )
        finally:
            _PLAIN.reset(token)

    async def search(
        self,
        request: "RetrievalRequest",
        request_id: str,
        session: ScoreCacheSessionKey | None = None,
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
        # With reranking enabled, keep at least the configured pool even
        # for a plain search so its counts cover the same fused window.
        pool_limit = request.top_k
        if self.settings.rerank_enabled:
            pool_limit = max(pool_limit, self.settings.rerank_candidates)
        rank = self.settings.rerank_enabled and not plain
        recall_limit = _recall_limit(pool_limit, rank=rank)
        try:
            capacity = nullcontext() if plain else self.retrieval_slots.claim()
            async with capacity:
                with observe_stage("retrieval"):
                    conditions = executable_conditions(
                        result["parsed_conditions"]
                    )
                    found = await request_candidates(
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
            await verify_conditions(run, found, self.facets.bundle, hints)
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
                run,
                found,
                None if changed else session,
                hints.message_words,
            )
        try:
            with observe_stage("eligibility"):
                confirm_eligible(run, found, changed)
        except EligibilityError:
            eligibility_unavailable(result)
            return run.finish()
        render_cards(run, found, pool_limit, hints, self.facets)
        return run.finish()
