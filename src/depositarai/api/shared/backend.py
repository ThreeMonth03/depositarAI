"""Bounded local calls keep synchronous adapters off the HTTP event loop.

Adapters run on a small dedicated thread pool inside the API process, so the
sealed catalog is verified once per process instead of once per request.
Every call still crosses a strict JSON boundary: adapters receive a fresh copy
of the request, callers receive a fresh copy of the result, and both sides keep
independent byte limits. Exception text never leaves the adapter.
"""

import asyncio
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context as _copy_context
from typing import Any, Protocol, TypeVar

from depositarai.catalog.policy import MAX_DOCUMENT_LINE_BYTES
from depositarai.serialization import strict_json

from .admission import Busy
from .backend_contract import (
    BackendBusy,
    BackendFailure,
    BackendTimeout,
    CallDeadline,
    before_deadline,
)
from .catalog_limits import MAX_RETRIEVED
from .stages import StageName, stage_status

# Requests and other replies are capped independently of HTTP input.
MAX_WORKER_BYTES = 4 * 1024 * 1024
# Each candidate can fill a catalog line, plus card data and JSON framing.
MAX_RETRIEVAL_REPLY_BYTES = MAX_RETRIEVED * (MAX_DOCUMENT_LINE_BYTES + 65536)
# Admission slots bound concurrent turns, retrieval and reranking; this pool
# also absorbs calls that outlived their deadline. Container PID limits count
# threads, so keep it small and fixed.
MAX_WORKER_THREADS = 8
RETRIEVAL_TIMEOUT_S = 25


@contextmanager
def observe_stage(name: StageName):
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


def _bounded(value: object, limit: int | None = None):
    if limit is None:
        limit = MAX_WORKER_BYTES
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    if len(encoded) > limit:
        raise BackendFailure("worker payload exceeds limit")
    return encoded


_T = TypeVar("_T")


class _WorkerContext(Protocol):
    def run(self, fn: Callable[..., _T], /, *args: object) -> _T: ...


def copy_context() -> _WorkerContext:
    return _copy_context()


class LocalBackend:
    operations = frozenset({"scope", "retrieve", "rerank", "ready"})
    _executor = ThreadPoolExecutor(
        max_workers=MAX_WORKER_THREADS, thread_name_prefix="api-adapter"
    )

    _readiness_executor = ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="api-readiness"
    )

    def __init__(
        self,
        *,
        turn_slots: int = 1,
        scope_slots: int | None = None,
        answer_slots: int | None = None,
    ):
        # Offline callers and adapter tests can use the raw worker. The API
        # factory provides its process-wide scheduling limits explicitly.
        if scope_slots is not None and answer_slots is not None:
            from .model_slots import ModelSlots

            self.model_slots = ModelSlots(
                turns=turn_slots,
                scope=scope_slots,
                answer=answer_slots,
            )

    def dispatch(self, operation: str, payload: dict[str, Any]):
        raise NotImplementedError

    def _exchange(self, operation: str, encoded: bytes):
        try:
            value = self.dispatch(operation, strict_json(encoded))
            limit = (
                MAX_RETRIEVAL_REPLY_BYTES
                if operation == "retrieve"
                else MAX_WORKER_BYTES
            )
            return strict_json(_bounded(value, limit))
        except BackendFailure:
            raise
        except Exception:  # noqa: BLE001
            # Adapter diagnostics may contain model text or credentials.
            raise BackendFailure("backend unavailable") from None

    async def call(self, operation: str, payload: dict, timeout: float):
        if operation not in self.operations:
            raise ValueError("unsupported worker operation")
        deadline = CallDeadline(timeout)
        deadline.remaining()
        try:
            encoded = _bounded(payload)
        except (TypeError, ValueError):
            raise BackendFailure("invalid backend request") from None
        from .model_slots import current_model_slots, readiness_call

        loop = asyncio.get_running_loop()
        context = copy_context()
        context.run(
            current_model_slots.set, getattr(self, "model_slots", None)
        )
        context.run(readiness_call.set, operation == "ready")
        executor = (
            self._readiness_executor
            if operation == "ready"
            else self._executor
        )
        future = loop.run_in_executor(
            executor,
            context.run,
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


async def call_before(
    backend: LocalBackend,
    operation: str,
    payload: dict[str, Any],
    timeout: float,
    *,
    now: float,
    deadline: float,
):
    """Give adapters a duration and keep the absolute end across dispatch."""
    with before_deadline(min(now + timeout, deadline)) as end:
        if end <= now:
            raise BackendTimeout("backend deadline exceeded")
        # Adding and subtracting the time of day would round a full timeout.
        left = end - now if end < now + timeout else timeout
        return await backend.call(operation, payload, left)
