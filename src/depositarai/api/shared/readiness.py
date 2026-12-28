"""Shared bounded backend readiness, separate from process liveness/warmup."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable

from depositarai.api.shared.admission import FairQueue
from depositarai.api.shared.backend import BackendFailure, BackendTimeout
from depositarai.catalog import policy

from .backend import LocalBackend

CACHE_SECONDS = 30
BACKEND_SECONDS = 25
# Longest wait for a running turn before reporting busy. With the backend
# deadline it stays inside a 30-second readiness request.
WAIT_SECONDS = 4


class BackendReadiness:
    """Cache successful query/model identity probes, not GPU residency claims.

    The worker validates the sealed bundle, index query credentials/results and
    model digests; native mode also probes its filtered index and embedding.
    Actual GPU isolation/residency and full HTTP acceptance remain deployment
    checks. Optional reranker failure is reported, not silently marked healthy.

    An uncached check has a priority request slot. Simultaneous callers
    share the probe and its deadline. Cache hits reuse the verified value.
    """

    def __init__(
        self,
        backend: LocalBackend,
        *,
        slots: FairQueue | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.backend, self.clock = backend, clock
        self.slots = slots if slots is not None else FairQueue()
        self._checked, self._value = None, None
        self._flight = None
        self._waiters = 0

    def _cached(self, tick: float):
        if not math.isfinite(tick):
            raise BackendFailure("readiness clock invalid")
        if (
            self._checked is not None
            and 0 <= tick - self._checked < CACHE_SECONDS
            and self._value is not None
        ):
            return dict(self._value)
        return None

    async def check(self):
        cached = self._cached(self.clock())
        if cached is not None:
            return cached
        flight = self._flight
        if flight is None or flight.done() or flight.cancelling():
            flight = self._flight = asyncio.create_task(self._probe())
        self._waiters += 1
        try:
            return dict(await asyncio.shield(flight))
        finally:
            self._waiters -= 1
            if self._waiters == 0 and not flight.done():
                flight.cancel()
                await asyncio.gather(flight, return_exceptions=True)

    async def _probe(self):
        async with self.slots.priority(WAIT_SECONDS):
            tick = self.clock()
            try:
                value = await asyncio.wait_for(
                    self.backend.call("ready", {}, BACKEND_SECONDS),
                    timeout=BACKEND_SECONDS,
                )
            except asyncio.TimeoutError:
                raise BackendTimeout("readiness deadline exceeded") from None
            if (
                type(value) is not dict
                or not {"ready", "documents"} <= set(value)
                or set(value) - {"ready", "documents", "reranker_ready"}
                or value["ready"] is not True
                or type(value["documents"]) is not int
                or value["documents"] < 1
                or "reranker_ready" in value
                and type(value["reranker_ready"]) is not bool
            ):
                raise BackendFailure("invalid readiness result")
            if value["documents"] > policy.MAX_DOCUMENTS:
                raise BackendFailure(
                    f"Catalog limit: {policy.MAX_DOCUMENTS} datasets, "
                    f"found {value['documents']}"
                )
            checked = self.clock()
            if (
                not math.isfinite(checked)
                or checked < tick
                or checked - tick >= BACKEND_SECONDS
            ):
                raise BackendFailure("readiness deadline exceeded")
            self._checked, self._value = checked, dict(value)
            return dict(value)
