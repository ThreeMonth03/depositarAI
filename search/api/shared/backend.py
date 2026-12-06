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

from search.serialization import strict_json


# Up to twenty bounded metadata records; still capped independently of HTTP
# input.
MAX_WORKER_BYTES = 4 * 1024 * 1024
# Admission slots bound concurrent turns, retrieval and reranking; this pool
# also absorbs calls that outlived their deadline. Container PID limits count
# threads, so keep it small and fixed.
MAX_WORKER_THREADS = 8


class BackendFailure(RuntimeError):
    pass


class BackendTimeout(BackendFailure):
    pass


class BackendBusy(BackendFailure):
    """A shared service was occupied and refused before doing any work."""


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
        try:
            encoded = _bounded(payload)
        except (TypeError, ValueError):
            raise BackendFailure("invalid backend request") from None
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(
            self._executor, self._exchange, operation, encoded
        )
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            # The thread finishes on its own bounded transport deadlines;
            # its late result is discarded.
            raise BackendTimeout("backend deadline exceeded") from None
