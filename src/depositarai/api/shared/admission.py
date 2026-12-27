"""Bound concurrent requests; let a few clients wait their turn fairly."""

from __future__ import annotations

import asyncio
import math
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Callable

from depositarai.limits import LIMITS

SEARCH_CAPACITY = 1
# Turns that may wait for a slot, at most one per client.
SEARCH_WAITING = 4
SEARCH_PRIVATE_RESERVE = 1
# The whole time of a turn or a summary in this API, in seconds. The website
# waits a little longer.
TURN_DEADLINE_S = 120
OVERVIEW_DEADLINE_S = 30
# Longest wait before a turn starts. It counts against the turn's own total
# deadline, so the website and proxy deadlines need no extra room.
SEARCH_WAIT_SECONDS = 30
# Reserve space before a short subject check and hold it through retrieval.
PLAIN_SEARCH_CAPACITY = 2
PLAIN_WAIT_SECONDS = 2
# A missing client key: trusted direct callers, such as release probes, share
# one place in the queue instead of taking one each.
DIRECT_CLIENT = ""
# Admission keys the website sends the API with each turn. Both are opaque
# HMACs: of the session or owner, and of the source network the public
# entrance reports under the same network header name.
CLIENT_HEADER = "X-Depositar-Client"
REMAINING_MS_HEADER = "X-Depositar-Remaining-Ms"
NETWORK_HEADER = "X-Depositar-Client-Network"
SESSION_HEADER = "X-Depositar-Session"
SESSION_EXPIRY_HEADER = "X-Depositar-Session-Expiry"
SESSION_TTL_SECONDS = LIMITS["searchMinutes"] * 60
# Bounds of the Retry-After hint, in seconds.
RETRY_AFTER_SECONDS = (2, 30)

# A request header with value "1" opts into the private body extension.
RERANK_REPLAY_HEADER = "X-Search-Rerank-Replay-V3"
RERANK_REPLAY_FIELD = "rerank_replay"
MAX_REPLAY_BYTES = 8 * 1024


@dataclass(frozen=True)
class ScoreCacheSessionKey:
    """A conversation generation's opaque key and Unix expiry in ms."""

    key: str
    expires_at_ms: int
    event_session_id: str | None = None

    def seconds_left(self) -> float:
        return self.expires_at_ms / 1000 - time.time()


CHARGED_HEADER = "X-Depositar-Turn-Charged"


# Log events record this class name.
class Busy(RuntimeError):  # noqa: N818
    """The request cannot claim capacity within the admission bounds."""

    def __init__(self, message: str = "service busy", retry_after: int = 2):
        super().__init__(message)
        self.retry_after = retry_after
        self.charged = False


class ConcurrencyLimit:
    """Limit concurrent claims without a queue on one event loop."""

    def __init__(self, capacity: int, *, private_reserve: int = 0):
        self.capacity, self.used = capacity, 0
        self.public_capacity = capacity - private_reserve
        self.public_used = 0

    @asynccontextmanager
    async def claim(self, *, public: bool = False):
        if self.used >= self.capacity or (
            public and self.public_used >= self.public_capacity
        ):
            raise Busy("service busy")
        self.used += 1
        self.public_used += public
        try:
            yield
        finally:
            self.used -= 1
            self.public_used -= public


_Waiter = tuple[float, asyncio.Future[bool]]


class FairQueue:
    """Run ``capacity`` claims and keep a bounded line of waiting clients.

    Each client key has at most one claim waiting or running, so arrival
    order alternates between clients and one client cannot fill the line or
    keep the slot. A network key, when given, holds at most one waiting
    place for all its clients, so the line also alternates between source
    networks: many identities from one network still wait in one place.
    A priority claim (readiness) gets the next slot, alternating with
    waiting clients under sustained contention.
    With a private reserve, public traffic can fill only the unreserved
    waiting places. When both queues have waiters, start with the oldest
    public claim and alternate between queues in each queue's arrival order.
    A waiter that times out or is cancelled leaves the line at once. The
    state is owned by one event loop and is process-local.
    """

    def __init__(
        self,
        capacity: int = SEARCH_CAPACITY,
        *,
        waiting: int = SEARCH_WAITING,
        private_reserve: int = 0,
        wait_seconds: float = SEARCH_WAIT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        observe: Callable[[str], None] | None = None,
    ):
        self.capacity, self.waiting = capacity, waiting
        self.wait_seconds, self.clock = wait_seconds, clock
        self.observe = observe
        self.used = 0
        # At most a handful of entries each, so plain lists suffice.
        self._line, self._private, self._first = [], [], []
        self.private_reserve = private_reserve
        self._private_next = False
        self._priority_next = True
        self._clients = set()
        # Each network key's one waiting turn; a handed-off turn is done.
        self._networks = {}
        self._average = None

    @property
    def has_searches(self) -> bool:
        """Whether a search is running or waiting, including behind a probe."""
        return bool(self._clients)

    def retry_after(self):
        """Estimate whole seconds until a place frees: one average claim."""
        low, high = RETRY_AFTER_SECONDS
        if self._average is None:
            return low
        return min(high, max(low, math.ceil(self._average)))

    @asynccontextmanager
    async def claim(
        self,
        client: str | None = None,
        network: str | None = None,
        *,
        wait: bool = True,
        wait_seconds: float = math.inf,
    ):
        """Wait in line for a slot; raise ``Busy`` beyond the bounds.

        :param client: opaque client key; None for a direct caller.
        :param network: opaque source-network key; None keeps fairness
            between clients only.
        :param wait: False refuses a claim that would have to wait.
        """
        key = DIRECT_CLIENT if client is None else client
        if key in self._clients:
            raise self._throttled("visitor", "client already admitted")
        waiter = self._networks.get(network)
        if waiter is not None and not waiter.done():
            raise self._throttled("network", "network already waiting")
        if not wait and self.used >= self.capacity:
            raise Busy()
        line = self._waiting_line(network)
        self._clients.add(key)
        try:
            seconds = min(self.wait_seconds, wait_seconds)
            if wait_seconds <= 0:
                raise Busy("waited too long", self.retry_after())
            await self._acquire(line, seconds, network)
            started = self.clock()
            try:
                yield
            finally:
                self._observe(self.clock() - started)
                self._release()
        finally:
            self._clients.discard(key)

    def cancel_waiters(self):
        """Cancel pending claims on shutdown."""
        for line in (self._line, self._private, self._first):
            for _, turn in line:
                turn.cancel()

    def _waiting_line(self, network: str | None):
        private = self.private_reserve and network is None
        if self.used >= self.capacity:
            if len(self._line) + len(self._private) >= self.waiting:
                raise Busy("waiting line full", self.retry_after())
            if not private and len(self._line) >= (
                self.waiting - self.private_reserve
            ):
                raise Busy("waiting line full", self.retry_after())
        return self._private if private else self._line

    def _throttled(self, scope: str, message: str):
        if self.observe is not None:
            self.observe(f"rate_limit_{scope}")
        return Busy(message, self.retry_after())

    @asynccontextmanager
    async def priority(self, seconds: float):
        """Claim the next free slot ahead of clients, waiting ``seconds``."""
        if self.used >= self.capacity and self._first:
            raise Busy("priority claim pending")
        await self._acquire(self._first, seconds)
        try:
            yield
        finally:
            self._release()

    async def _acquire(
        self,
        line: list[_Waiter],
        seconds: float,
        network: str | None = None,
    ):
        # Waiters exist only while every slot is used, so a free slot means
        # nobody is ahead of this claim.
        if self.used < self.capacity:
            self.used += 1
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        turn: asyncio.Future[bool] = loop.create_future()
        waiter = (deadline, turn)
        line.append(waiter)
        if network is not None:
            self._networks[network] = turn
        try:
            if self.observe is not None:
                self.observe("queue")
            async with asyncio.timeout_at(deadline):
                granted = await turn
        except BaseException as error:
            self._abandon(line, waiter)
            if isinstance(error, TimeoutError):
                raise Busy("waited too long", self.retry_after()) from None
            raise
        finally:
            if network is not None and self._networks.get(network) is turn:
                del self._networks[network]

        if granted:
            if loop.time() < deadline:
                return
            self._release()
        raise Busy("waited too long", self.retry_after())

    def _abandon(self, line: list[_Waiter], waiter: _Waiter):
        _, turn = waiter
        if waiter in line:
            line.remove(waiter)
        elif turn.done() and not turn.cancelled() and turn.result():
            # A cancellation can arrive after the slot was transferred.
            self._release()

    def _release(self):
        self.used -= 1
        if self._priority_next and self._handoff(self._first):
            self._priority_next = False
            return
        if self._handoff_regular():
            self._priority_next = True
        elif self._handoff(self._first):
            self._priority_next = False

    def _handoff_regular(self):
        if self._private_next and self._handoff(self._private):
            self._private_next = False
            return True
        if self._handoff(self._line):
            self._private_next = any(
                not turn.done() for _, turn in self._private
            )
            return True
        self._private_next = False
        return self._handoff(self._private)

    def _handoff(self, line: list[_Waiter]):
        while line:
            deadline, turn = line.pop(0)
            if turn.done():
                continue
            if turn.get_loop().time() >= deadline:
                turn.set_result(False)
                continue
            # Transfer the slot before a new arrival can claim it.
            turn.set_result(True)
            self.used += 1
            return True
        return False

    def _observe(self, seconds: float):
        seconds = max(0.0, seconds)
        self._average = (
            seconds
            if self._average is None
            else 0.7 * self._average + 0.3 * seconds
        )
