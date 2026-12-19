"""Backend failures and deadlines shared by callers and adapters."""

import time
from contextlib import contextmanager
from contextvars import ContextVar
from socket import SHUT_RDWR
from threading import Event, Lock

# The shared request-policy projection reads this as a plain assignment.
current_deadline = ContextVar(
    "backend_deadline",
    default=None,
)  # type: ContextVar[CallDeadline | None]
rerank_deadline = ContextVar("rerank_deadline", default=None)


class BackendFailure(RuntimeError):
    pass


class BackendTimeout(BackendFailure):
    pass


class BackendBusy(BackendFailure):
    """A shared service was occupied and refused before doing any work."""


@contextmanager
def before_rerank_deadline(expires):
    """Carry the ranking deadline into an adapter call and its retries."""
    token = rerank_deadline.set(expires)
    try:
        yield
    finally:
        rerank_deadline.reset(token)


class CallDeadline:
    """Carry one backend call's deadline and cancellation across threads."""

    def __init__(self, timeout, *, expires=None):
        self.expires = (
            time.monotonic() + timeout if expires is None else expires
        )
        self.stopped = Event()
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

    def run(self, operation, *args):
        token = current_deadline.set(self)
        try:
            self.remaining()
            return operation(*args)
        finally:
            current_deadline.reset(token)

    def bind_socket(self, connection, *, shutdown=SHUT_RDWR):
        """Signal cancellation on the socket; a caller may keep reading."""
        with self._socket_lock:
            self.remaining()
            self._socket = (connection, shutdown)

    @contextmanager
    def on_cancel(self, notify):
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
            self.stopped.set()
            socket, self._socket = self._socket, None
            hooks = tuple(self._cancel_hooks)
        for notify in hooks:
            notify()
        if socket is not None:
            connection, shutdown = socket
            try:
                connection.shutdown(shutdown)
            except OSError:
                pass  # The exchange may already have closed its socket.
