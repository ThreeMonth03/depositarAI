"""Backend failures and deadlines shared by callers and adapters."""

import time
from collections.abc import Callable
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from socket import SHUT_RDWR, socket
from threading import Event, Lock
from typing import Any

current_deadline: ContextVar["CallDeadline | None"] = ContextVar(
    "backend_deadline", default=None
)
parent_deadline: ContextVar[float] = ContextVar(
    "parent_deadline", default=float("inf")
)


# Log events record this class name.
class BackendFailure(RuntimeError):  # noqa: N818
    pass


class BackendTimeout(BackendFailure):
    pass


class BackendBusy(BackendFailure):
    """A shared service was occupied and refused before doing any work."""


@contextmanager
def before_deadline(expires: float):
    """Keep the earliest monotonic end across nested calls and retries."""
    end = min(parent_deadline.get(), expires)
    token = parent_deadline.set(end)
    try:
        yield end
    finally:
        parent_deadline.reset(token)


class CallDeadline:
    """Carry one backend call's deadline and cancellation across threads."""

    def __init__(self, timeout: float, *, expires: float | None = None):
        end = time.monotonic() + timeout if expires is None else expires
        self.expires = min(end, parent_deadline.get())
        self.stopped = Event()
        self.cancelled_at = float("inf")
        self._socket_lock = Lock()
        self._socket = None
        self._cancel_hooks = set()

    def seconds_left(self):
        return self.expires - time.monotonic()

    def remaining(self):
        remaining = self.seconds_left()
        if self.stopped.is_set() or remaining <= 0:
            raise BackendTimeout("backend deadline exceeded")
        return remaining

    def run(self, operation: Callable[..., Any], *args: object):
        token = current_deadline.set(self)
        try:
            self.remaining()
            return operation(*args)
        finally:
            current_deadline.reset(token)

    def bind_socket(self, connection: socket, *, shutdown: int = SHUT_RDWR):
        """Signal cancellation on the socket; a caller may keep reading."""
        with self._socket_lock:
            self.remaining()
            self._socket = (connection, shutdown)

    @contextmanager
    def on_cancel(self, notify: Callable[[], None]):
        with self._socket_lock:
            self.remaining()
            self._cancel_hooks.add(notify)
        try:
            yield
        finally:
            with self._socket_lock:
                self._cancel_hooks.discard(notify)

    def cancel(self):
        with self._socket_lock:
            self.cancelled_at = min(self.cancelled_at, time.monotonic())
            self.stopped.set()
            socket, self._socket = self._socket, None
            hooks = tuple(self._cancel_hooks)
        for notify in hooks:
            notify()
        if socket is not None:
            connection, shutdown = socket
            # The exchange may already have closed its socket.
            with suppress(OSError):
                connection.shutdown(shutdown)
