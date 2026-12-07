"""Bounded local calls keep synchronous adapters off the HTTP event loop.

Adapters run on a small dedicated thread pool inside the API process, so the
sealed catalog is verified once per process instead of once per request.
Every call still crosses a strict JSON boundary: adapters receive a fresh copy
of the request, callers receive a fresh copy of the result, and both sides keep
the same byte limit. Exception text never leaves the adapter.
"""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from socket import SHUT_RDWR
from threading import Event, Lock
import time

from search.serialization import strict_json

from .admission import Busy
from .stages import stage_status


# Up to twenty bounded metadata records; still capped independently of HTTP
# input.
MAX_WORKER_BYTES = 4 * 1024 * 1024
# Admission slots bound concurrent turns, retrieval and reranking; this pool
# also absorbs calls that outlived their deadline. Container PID limits count
# threads, so keep it small and fixed.
MAX_WORKER_THREADS = 8
RETRIEVAL_TIMEOUT_S = 25
current_deadline = ContextVar("backend_deadline", default=None)
rerank_deadline = ContextVar("rerank_deadline", default=None)


class BackendFailure(RuntimeError):
    pass


class BackendTimeout(BackendFailure):
    pass


class BackendBusy(BackendFailure):
    """A shared service was occupied and refused before doing any work."""


@contextmanager
def observe_stage(name):
    stage_status(name, "unmeasured")
    try:
        yield
    except (BackendTimeout, TimeoutError, Busy, BackendBusy):
        raise
    except Exception:
        stage_status(name, "failed")
        raise
    else:
        stage_status(name, "executed")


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

    def bind_socket(self, connection):
        """Make cancellation interrupt the adapter's HTTP exchange."""
        with self._socket_lock:
            self.remaining()
            self._socket = connection

    def cancel(self):
        with self._socket_lock:
            self.stopped.set()
            connection, self._socket = self._socket, None
        if connection is not None:
            try:
                connection.shutdown(SHUT_RDWR)
            except OSError:
                pass  # The exchange may already have closed its socket.


def _bounded(value):
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    if len(encoded) > MAX_WORKER_BYTES:
        raise BackendFailure("worker payload exceeds limit")
    return encoded


class LocalBackend:
    operations = frozenset({"scope", "retrieve", "rerank", "ready"})
    _executor = ThreadPoolExecutor(
        max_workers=MAX_WORKER_THREADS, thread_name_prefix="api-adapter"
    )

    def dispatch(self, operation, payload):
        from search.api.worker import run
        from search.api.shared.config import Settings

        return run(operation, payload, Settings.from_environment())

    def _exchange(self, operation, encoded):
        try:
            value = self.dispatch(operation, strict_json(encoded))
            return strict_json(_bounded(value))
        except BackendFailure:
            raise
        except Exception:
            # Adapter diagnostics may contain model text or credentials.
            raise BackendFailure("backend unavailable") from None

    async def call(self, operation: str, payload: dict, timeout: float):
        if operation not in self.operations:
            raise ValueError("unsupported worker operation")
        expires = rerank_deadline.get() if operation == "rerank" else None
        deadline = CallDeadline(timeout, expires=expires)
        try:
            encoded = _bounded(payload)
        except (TypeError, ValueError):
            raise BackendFailure("invalid backend request") from None
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(
            self._executor,
            copy_context().run,
            deadline.run,
            self._exchange,
            operation,
            encoded,
        )
        try:
            return await asyncio.wait_for(
                future, timeout=deadline.seconds_left()
            )
        except asyncio.TimeoutError:
            # The thread finishes on its own bounded transport deadlines;
            # its late result is discarded.
            raise BackendTimeout("backend deadline exceeded") from None
        finally:
            deadline.cancel()
