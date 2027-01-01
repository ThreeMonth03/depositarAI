"""Process-local admission and completion ownership for model exchanges."""

import logging
import time
from collections import Counter, deque
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from heapq import heappop, heappush
from socket import SHUT_RDWR, SHUT_WR, socket
from threading import Condition, Lock

from depositarai.http_server.request_audit import log_diagnostic
from depositarai.serialization import strict_json
from depositarai.transport.http import (
    HTTPRequest,
    HTTPResponse,
    HTTPTransport,
    UrllibTransport,
)

from .backend_contract import (
    BackendBusy,
    BackendTimeout,
    CallDeadline,
    current_deadline,
)
from .model_calls import ModelCalls, current_calls, planning
from .model_service import CHAT_ROLES, has_own_model, server
from .service_address import RERANKERS, reranker_service
from .stages import ReplyOutcome

LOGGER = logging.getLogger(__name__)
# The caller still returns on its original deadline. This extra bounded read
# lets the fixed worker receive a terminal response even after a timeout.
DRAIN_SECONDS = 5
# Allow for prompt processing or a non-generating exchange. Chat requests
# add their full output allowance at one token per second.
UNCONFIRMED_OVERHEAD_SECONDS = 30
MIN_GENERATION_TOKENS_PER_SECOND = 1
MAX_FIXED_OUTPUT_TOKENS = 2048
READINESS_WAIT_SECONDS = 4
MAX_WAITERS = 8
model_network: ContextVar[str | None] = ContextVar(
    "model_network", default=None
)
readiness_call = ContextVar("readiness_call", default=False)
current_model_slots: ContextVar["ModelSlots | None"] = ContextVar(
    "current_model_slots", default=None
)
held_model: ContextVar[str | None] = ContextVar("held_model", default=None)


@contextmanager
def model_caller(network: str | None, calls: ModelCalls | None = None):
    network_token = model_network.set(network)
    token = current_calls.set(calls)
    try:
        yield
    finally:
        current_calls.reset(token)
        model_network.reset(network_token)


@dataclass(eq=False)
class Waiter:
    network: str | None
    priority: bool


@dataclass(eq=False)
class ModelLease:
    hold_seconds: float = 0
    unconfirmed: bool = False
    failed: bool = False


class ModelSlot:
    """Rotate source networks and alternate private and probe work."""

    def __init__(self, capacity: int):
        self.capacity = capacity
        self._changed = Condition()
        self._public = {}
        self._private = deque()
        self._priority = deque()
        self._last_network = None
        self._private_next = False
        self._priority_next = True
        self._active = 0
        self._held_until = []

    def _line(self, waiter: Waiter):
        if waiter.priority:
            return self._priority
        if waiter.network is None:
            return self._private
        return self._public.setdefault(waiter.network, deque())

    def _waiting(self):
        return len(self._private) + sum(map(len, self._public.values()))

    def _next_public(self):
        # Move a served network behind its peers. If a new network arrived
        # after that turn, let it go ahead of the most recently served one.
        keys = iter(self._public)
        first = next(keys, None)
        if first == self._last_network:
            return next(keys, first)
        return first

    def _next(self):
        if self._priority and (self._priority_next or not self._waiting()):
            return self._priority[0]
        if self._private and (self._private_next or not self._public):
            return self._private[0]
        network = self._next_public()
        if network is not None:
            return self._public[network][0]
        return None

    def _advance(self, waiter: Waiter, line: deque[Waiter]):
        self._active += 1
        self._priority_next = not waiter.priority
        if waiter.priority:
            return
        self._private_next = waiter.network is not None
        if waiter.network is not None:
            self._last_network = waiter.network
            del self._public[waiter.network]
            self._public[waiter.network] = line

    def _held(self, now: float):
        while self._held_until and self._held_until[0] <= now:
            heappop(self._held_until)
        return len(self._held_until)

    def on_hold(self):
        with self._changed:
            return self._held(time.monotonic()) == self.capacity

    def _acquire(self, waiter: Waiter, deadline: CallDeadline, expires: float):
        while True:
            now = time.monotonic()
            remaining = min(deadline.remaining(), expires - now)
            if remaining <= 0:
                raise BackendTimeout("model slot deadline exceeded")
            occupied = self._active + self._held(now)
            if occupied < self.capacity and self._next() is waiter:
                return
            if self._held_until:
                remaining = min(remaining, self._held_until[0] - now)
            self._changed.wait(remaining)

    def _wake_waiters(self):
        with self._changed:
            self._changed.notify_all()

    @contextmanager
    def claim(self, deadline: CallDeadline, expires: float):
        waiter = Waiter(model_network.get(), readiness_call.get())
        with deadline.on_cancel(self._wake_waiters), self._changed:
            if not waiter.priority and self._waiting() >= MAX_WAITERS:
                raise BackendBusy("model queue full")
            line = self._line(waiter)
            if waiter.priority and line:
                raise BackendBusy("model readiness already waiting")
            line.append(waiter)
            try:
                self._acquire(waiter, deadline, expires)
                self._advance(waiter, line)
            finally:
                line.remove(waiter)
                if (
                    not line
                    and waiter.network is not None
                    and not waiter.priority
                ):
                    del self._public[waiter.network]
                self._changed.notify_all()
        lease = ModelLease()
        try:
            yield lease
        finally:
            with self._changed:
                self._active -= 1
                if lease.hold_seconds:
                    # Transfer exactly one active slot to a timed hold.
                    heappush(
                        self._held_until, time.monotonic() + lease.hold_seconds
                    )
                self._changed.notify_all()


class ModelSlots:
    def __init__(
        self,
        *,
        turns: int = 1,
        scope: int = 1,
        answer: int = 1,
    ):
        self.drain_seconds = (
            DRAIN_SECONDS if max(turns, scope, answer) > 1 else 0
        )
        own = {"question": answer} if has_own_model("question") else {}
        # The first role of a server sets the size of its slot.
        self._slots = _one_per_server(
            answer=answer,
            **own,
            summary=answer,
            scope=scope,
            rerank=1,
            embedding=1,
        )
        # Each copy works alone, so the second has a slot of its own.
        self._second_reranker = ModelSlot(1)
        self._lock = Lock()
        self._running: dict[ModelLease, tuple[str, float, float]] = {}
        self._unconfirmed: Counter[str] = Counter()
        self._failed: Counter[str] = Counter()
        self._replies: Counter[tuple[str, ReplyOutcome]] = Counter()
        self._copies_failed: Counter[str] = Counter()

    def record_failed_copy(self, copy: str, kind: str):
        """Count a call that one of two copies of the reranker gave back."""
        with self._lock:
            self._copies_failed[copy] += 1
        log_diagnostic(LOGGER, "reranker_copy_failed", copy=copy, kind=kind)

    def record_reply(self, stage: str, outcome: ReplyOutcome):
        with self._lock:
            self._replies[stage, outcome] += 1

    def metrics(self):
        """Report the call nearest its deadline, or furthest past it."""
        with self._lock:
            now = time.monotonic()
            active = {}
            for role, started, expires in self._running.values():
                if role not in active or expires < active[role][1]:
                    active[role] = started, expires
            samples = [
                "# HELP depositar_model_call_elapsed_seconds Elapsed seconds "
                "for the active call nearest its deadline per role, or zero "
                "when idle.\n"
            ]
            for role in self._slots:
                started, expires = active.get(role, (now, now))
                label = f'{{role="{role}"}}'
                samples.extend(
                    (
                        f"depositar_model_call_elapsed_seconds{label} "
                        f"{now - started}\n",
                        # Remove after 2027-03-31: the alarm of an older
                        # monitoring reads this name.
                        f"depositar_model_age_seconds{label} "
                        f"{now - started}\n",
                        f"depositar_model_limit_seconds{label} "
                        f"{expires - started}\n",
                        f"depositar_model_unconfirmed_total{label} "
                        f"{self._unconfirmed[role]}\n",
                        f"depositar_model_failed_total{label} "
                        f"{self._failed[role]}\n",
                    )
                )
            samples.extend(
                (
                    "# HELP depositar_model_replies_total Answer model "
                    "replies by stage and outcome.\n",
                    "# TYPE depositar_model_replies_total counter\n",
                )
            )
            for (stage, outcome), count in self._replies.items():
                samples.append(
                    f'depositar_model_replies_total{{stage="{stage}",'
                    f'outcome="{outcome}"}} {count}\n'
                )
            samples.extend(
                f'depositar_reranker_copy_failed_total{{copy="{copy}"}} '
                f"{count}\n"
                for copy, count in self._copies_failed.items()
            )
        return "".join(samples)

    def separate_scope(self):
        """A shared service would let overflow compete with the answer."""
        scope = self._slots["scope"]
        return all(
            self._slots.get(role) is not scope
            for role in CHAT_ROLES
            if role != "scope"
        )

    def _reranker_slot(self, copy: str):
        if copy == RERANKERS[1]:
            return self._second_reranker
        return self._slots["rerank"]

    def reranker_on_hold(self, copy: str):
        return self._reranker_slot(copy).on_hold()

    def _slot(self, role: str):
        if role == "rerank":
            return self._reranker_slot(reranker_service.get())
        return self._slots[role]

    def exchange(
        self,
        role: str,
        request: HTTPRequest,
        *,
        timeout: float,
        max_bytes: int,
        deadline: CallDeadline,
        before: Callable[[], None] | None = None,
        after: Callable[[HTTPResponse], None] | None = None,
    ):
        if held_model.get() is not None:
            raise RuntimeError("nested model slot")
        slot = self._slot(role)
        arrived = time.monotonic()
        expires = min(deadline.expires, arrived + timeout)
        wait_until = (
            min(expires, arrived + READINESS_WAIT_SECONDS)
            if readiness_call.get()
            else expires
        )
        calls = current_calls.get()
        kind = "planner" if planning.get() else role
        if calls is not None and kind != "planner":
            calls.start(kind)
        started = None
        try:
            with slot.claim(deadline, wait_until) as lease:
                token = held_model.set(role)
                started = time.monotonic()
                with self._lock:
                    self._running[lease] = role, started, expires
                try:
                    if before:
                        before()
                    response = _exchange(
                        role,
                        lease,
                        request,
                        max_bytes,
                        deadline,
                        expires,
                        0 if _elsewhere(request) else self.drain_seconds,
                    )
                    if after:
                        after(response)
                    return response
                finally:
                    with self._lock:
                        del self._running[lease]
                        if lease.unconfirmed:
                            self._unconfirmed[role] += 1
                        if lease.failed:
                            self._failed[role] += 1
                    held_model.reset(token)
        finally:
            if calls is not None:
                ended = time.monotonic()
                calls.finish(
                    kind,
                    ((started if started is not None else ended) - arrived)
                    * 1000,
                    (ended - started) * 1000 if started is not None else None,
                )


def _one_per_server(**sizes: int):
    """Give each server one slot, also if several roles use it.

    Otherwise their requests would wait inside the server, where our order
    of turns counts for nothing.
    """
    servers = {}
    return {
        role: servers.setdefault(server(role) or role, ModelSlot(size))
        for role, size in sizes.items()
    }


def _elsewhere(request: HTTPRequest):
    """Whether a service in the OpenAI format works on this request.

    A slot protects our own GPU. What such a service still computes after we
    hang up can't occupy one.
    """
    return request.url.endswith("/chat/completions")


def _server_failed(role: str, response: HTTPResponse):
    if response.status < 500 or role != "rerank":
        return response.status >= 500
    return strict_json(response.body) != {"error": "busy"}


def _terminal(role: str, request: HTTPRequest, response: HTTPResponse):
    if response.url != request.url:
        return False
    if not response.length_matches():
        return False
    try:
        value = strict_json(response.body)
    except (ValueError, RecursionError):
        return False
    if type(value) is not dict:
        return False
    if response.status != 200:
        # The ranker emits its JSON errors after relinquishing the batch.
        # Ollama sends its own only before or after it computes. A proxy in
        # front of it can have others while Ollama still works.
        return "error" in value and (
            role == "rerank" or response.status in {400, 404, 500, 503}
        )
    if role in CHAT_ROLES:
        return value.get("done") is True
    return True  # Buffered embedding and rerank responses are terminal.


def _unconfirmed_hold_seconds(role: str, body: bytes | None):
    if role not in CHAT_ROLES:
        return UNCONFIRMED_OVERHEAD_SECONDS
    try:
        tokens = strict_json(body or b"")["options"]["num_predict"]
    except (KeyError, TypeError, ValueError, RecursionError):
        tokens = MAX_FIXED_OUTPUT_TOKENS
    if type(tokens) is not int or not 0 < tokens <= MAX_FIXED_OUTPUT_TOKENS:
        tokens = MAX_FIXED_OUTPUT_TOKENS
    return (
        UNCONFIRMED_OVERHEAD_SECONDS
        + tokens / MIN_GENERATION_TOKENS_PER_SECOND
    )


def _unconfirmed(
    lease: ModelLease,
    role: str,
    body: bytes | None,
    cancelled_early: bool,
    drain_seconds: float,
):
    if drain_seconds:
        lease.hold_seconds = _unconfirmed_hold_seconds(role, body)
    if cancelled_early:
        return
    lease.unconfirmed = True
    log_diagnostic(
        LOGGER,
        "model_completion_unconfirmed",
        role=role,
        hold_seconds=lease.hold_seconds,
    )


def _time_left(expires: float):
    left = expires - time.monotonic()
    if left <= 0:
        raise BackendTimeout("model exchange deadline exceeded")
    return left


def _exchange(
    role: str,
    lease: ModelLease,
    request: HTTPRequest,
    max_bytes: int,
    deadline: CallDeadline,
    expires: float,
    drain_seconds: float,
):
    committed = confirmed = False

    def connected(socket: socket):
        nonlocal committed
        deadline.remaining()
        _time_left(expires)
        # The ranker detects a half-close and replies after it leaves its
        # current batch. Ollama needs the full connection for a final reply.
        if not drain_seconds:
            deadline.bind_socket(socket, shutdown=SHUT_RDWR)
        elif role == "rerank":
            deadline.bind_socket(socket, shutdown=SHUT_WR)
        committed = True

    timeout = _time_left(expires)
    try:
        response = UrllibTransport(on_connect=connected).send(
            request, timeout=timeout + drain_seconds, max_bytes=max_bytes
        )
        confirmed = _elsewhere(request) or _terminal(role, request, response)
        if confirmed and deadline.cancelled_at >= expires:
            late = time.monotonic() >= expires
            lease.failed = late or _server_failed(role, response)
        _time_left(expires)
        deadline.remaining()
    except TimeoutError:
        raise BackendTimeout("model exchange deadline exceeded") from None
    except ConnectionError:
        if role in CHAT_ROLES:
            # Ollama hung up, so it no longer works on this request. After
            # another error, such as a reply that is too long, it still can.
            drain_seconds = 0
        raise
    finally:
        early = deadline.cancelled_at < expires
        # Without a connection, nothing can still run and hold the slot.
        lease.failed |= not (committed or early)
        if committed and not confirmed:
            _unconfirmed(lease, role, request.body, early, drain_seconds)
    return response


def send_model(
    role: str,
    transport: HTTPTransport,
    request: HTTPRequest,
    *,
    timeout: float,
    max_bytes: int,
    before: Callable[[], None] | None = None,
    after: Callable[[HTTPResponse], None] | None = None,
):
    """Send a request when a slot is free.

    :param before: called after the wait. It can still stop the request.
        Without slots nothing waits, so the check before this call counts.
    :param after: called with the reply before the next call gets the slot.
    """
    slots = current_model_slots.get()
    deadline = current_deadline.get()
    if slots is None or deadline is None:
        response = transport.send(
            request, timeout=timeout, max_bytes=max_bytes
        )
        if after:
            after(response)
        return response
    return slots.exchange(
        role,
        request,
        timeout=timeout,
        max_bytes=max_bytes,
        deadline=deadline,
        before=before,
        after=after,
    )
