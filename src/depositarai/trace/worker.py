"""Bound private trace IO behind finite, nonblocking in-memory admission."""

import logging
import threading
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from depositarai.http_server.request_audit import log_diagnostic
from depositarai.private_io import canonical

from .contract import UNAVAILABLE_TRACE, OverviewUpdate, validate_event
from .limits import MAXIMA, TraceLimits
from .store import TraceStore

LOGGER = logging.getLogger(__name__)


def _omit_replay(event: dict[str, Any]):
    search = event["output"]["search"]
    if search is None or search.get("rerank_replay") is None:
        return False
    search["rerank_replay"] = None
    if "reranker_replay" not in event["unavailable_trace"]:
        event["unavailable_trace"].append("reranker_replay")
    return True


def _omit_stages(event: dict[str, Any]):
    if event.get("stages") is None:
        return False
    event["stages"] = None
    missing = event["unavailable_trace"]
    for field_name in [*UNAVAILABLE_TRACE, "stage_observations"]:
        if field_name not in missing:
            missing.append(field_name)
    return True


@dataclass
class _Session:
    epoch: int = 0
    capture_status: str = "queued"
    deletion_status: str = "none"
    accepted: int = 0
    recorded: bool = False
    gaps: dict[int, str] = field(default_factory=dict)
    has_gaps: bool = False
    retry_at: float = 0.0
    expires: float = 0.0


class TraceSink:
    """Keep request-thread work bounded and never wait on filesystem locks."""

    def __init__(self, root: Path | None, limits: TraceLimits | None = None):
        self.root = root
        self.limits = limits or TraceLimits()
        self.store = (
            TraceStore(root, self.limits) if root is not None else None
        )
        self._condition = threading.Condition()
        self._queue = deque()
        self._bytes = 0
        self._sessions = {}
        self._deletes = set()
        self._inflight = None
        self._thread = None
        self._closed = False
        self._deadline = None
        self._inflight_size = 0
        self._healthy = root is not None
        self._next_prune = 0.0

    def start(self):
        store = self.store
        if store is None or self._thread is not None or self._closed:
            return
        self._thread = threading.Thread(
            target=self._run,
            args=(store,),
            name="private-search-trace",
            daemon=True,
        )
        self._thread.start()

    def _session(self, identifier: str):
        session = self._sessions.get(identifier)
        if session is None:
            if len(self._sessions) >= self.limits.max_sessions:
                return None
            session = _Session()
            self._sessions[identifier] = session
        session.expires = time.monotonic() + self.limits.ttl_seconds
        return session

    def reserve(self, identifier: str, expires: float):
        """Hold a writer slot for a new consenting session without disk IO."""
        with self._condition:
            if self._closed or not self._healthy:
                return "unavailable"
            session = self._session(identifier)
            if session is None:
                return "session_limit"
            session.capture_status = "ready"
            session.expires = expires
            return "ready"

    def extend_reservation(self, identifier: str, expires: float):
        """Keep the same slot without restarting capture or changing age."""
        with self._condition:
            session = self._sessions.get(identifier)
            if session is not None and session.deletion_status == "none":
                session.expires = max(session.expires, expires)

    def release_reservation(self, identifier: str):
        with self._condition:
            session = self._sessions.get(identifier)
            if session is not None and session.capture_status == "ready":
                del self._sessions[identifier]
                return True
            return False

    def enqueue(self, value: Mapping[str, Any]):
        """Freeze an allowlisted event and admit it without touching disk."""
        if self.root is None:
            return "disabled"
        try:
            event = validate_event(value)
            size = len(canonical(event))
            for omit in (_omit_replay, _omit_stages):
                if size > self.limits.max_event_bytes and omit(event):
                    size = len(canonical(event))
        except (ValueError, TypeError, RecursionError):
            return "unavailable"
        return self._enqueue(event, size)

    def enqueue_overview(self, value: Mapping[str, Any]):
        """Amend the original turn through the same queue and epoch fence."""
        if self.root is None:
            return "disabled"
        try:
            update = OverviewUpdate.model_validate(value).model_dump()
            size = len(canonical(update))
        except (ValueError, TypeError, RecursionError):
            return "unavailable"
        return self._enqueue(update, size)

    def _enqueue(self, event: Mapping[str, Any], size: int):
        with self._condition:
            session = self._session(event["shared_search_id"])
            if session is None:
                return "session_limit"
            status = self._admit(event, size, session)
            session.capture_status = status
            if status != "queued":
                self._gap(session, event["turn"], status)
            self._condition.notify()
            return status

    def _admit(self, event: Mapping[str, Any], size: int, session: _Session):
        if (
            session.deletion_status != "none"
            or event["epoch"] != session.epoch
        ):
            return "revoked"
        if self._closed or not self._healthy:
            return "unavailable"
        if size > self.limits.max_event_bytes:
            return "oversize"
        is_turn = "overview_update" not in event
        if event["turn"] > self.limits.max_turns or (
            is_turn and session.accepted >= self.limits.max_turns
        ):
            return "session_limit"
        if (
            len(self._queue) + bool(self._inflight) >= self.limits.queue_items
            or self._bytes + size > self.limits.queue_bytes
        ):
            return "queue_full"
        self._queue.append((event, size))
        self._bytes += size
        session.accepted += is_turn
        return "queued"

    def _gap(self, session: _Session, turn: int, status: str):
        if status == "revoked" or session.deletion_status != "none":
            return
        session.gaps[min(turn, MAXIMA["max_turns"])] = status
        session.has_gaps = True

    def note_gap(self, identifier: str, epoch: int, turn: int, code: str):
        """Retain finite payload-free gaps independently of the data queue."""
        from .files import is_gap_status, session_id, valid_turn

        session_id(identifier)
        if (
            type(epoch) is not int
            or epoch < 0
            or not valid_turn(turn)
            or not is_gap_status(code)
        ):
            return "unavailable"
        if self.root is None:
            return "disabled"
        with self._condition:
            session = self._session(identifier)
            if session is None:
                return "session_limit"
            if session.epoch != epoch or session.deletion_status != "none":
                return "revoked"
            session.capture_status = code
            if not self._closed:
                self._gap(session, turn, code)
                self._condition.notify()
            return code

    def revoke(self, identifier: str, epoch: int):
        """Fence publication immediately and schedule asynchronous cleanup."""
        from .files import session_id

        session_id(identifier)
        if type(epoch) is not int or epoch < 1:
            raise ValueError("trace_epoch_invalid")
        if self.root is None:
            return "complete"
        with self._condition:
            if self.release_reservation(identifier):
                return "complete"
            session = self._session(identifier)
            if session is None:
                return "unavailable"
            session.epoch = max(epoch, session.epoch)
            session.capture_status = "revoked"
            if session.deletion_status == "complete":
                return "complete"
            session.deletion_status = "pending"
            session.gaps.clear()
            self._deletes.add(identifier)
            retained = deque()
            for event, size in self._queue:
                if event["shared_search_id"] == identifier:
                    self._bytes -= size
                else:
                    retained.append((event, size))
            self._queue = retained
            self._condition.notify()
            return "pending"

    def status(self, identifier: str):
        with self._condition:
            session = self._sessions.get(identifier)
            if session is None:
                return {
                    "capture_status": "disabled"
                    if self.root is None
                    else "unavailable"
                    if not self._healthy
                    else "ready",
                    "deletion_status": "none",
                }
            return {
                "capture_status": session.capture_status,
                "deletion_status": session.deletion_status,
            }

    def close(self, timeout: float | None = None):
        budget = self.limits.shutdown_seconds if timeout is None else timeout
        budget = min(max(float(budget), 0), self.limits.shutdown_seconds)
        with self._condition:
            self._closed = True
            self._deadline = time.monotonic() + budget
            self._condition.notify()
        if self._thread is not None:
            self._thread.join(budget)

    def _allowed(self, identifier: str, epoch: int):
        with self._condition:
            session = self._sessions[identifier]
            return (
                session.epoch == epoch
                and session.deletion_status == "none"
                and (
                    self._deadline is None or time.monotonic() < self._deadline
                )
            )

    def _next_gap(self):
        # A later gap can outrun the queued first turn.
        starting = {
            event["shared_search_id"]
            for event, _ in self._queue
            if event["turn"] == 1
        }
        now = time.monotonic()
        for identifier, session in self._sessions.items():
            if not session.gaps or session.retry_at > now:
                continue
            if identifier in starting and 1 not in session.gaps:
                continue
            gaps, session.gaps = session.gaps, {}
            return identifier, gaps
        return None

    def _next(self):
        with self._condition:
            if (
                self._deadline is not None
                and time.monotonic() >= self._deadline
            ):
                return "stop", None
            if self._deletes:
                return "delete", self._deletes.pop()
            if gaps := self._next_gap():
                return "gaps", gaps
            if self._queue:
                event, size = self._queue.popleft()
                self._inflight_size = size
                self._inflight = event["shared_search_id"]
                return "event", event
            if self._closed:
                if any(session.gaps for session in self._sessions.values()):
                    return "stop", None
                return "seal", None
            self._condition.wait(0.1)
            return "idle", None

    def _run(self, store: TraceStore):
        while True:
            if time.monotonic() >= self._next_prune:
                self._maintenance(store)
            operation, value = self._next()
            if operation == "stop":
                return
            if operation == "seal":
                self._seal(store)
                with self._condition:
                    if not self._deletes:
                        return
                continue
            try:
                self._perform(store, operation, value)
                if operation != "idle":
                    self._healthy = True
            except (OSError, ValueError, TypeError, RecursionError) as error:
                self._failure(operation, value)
                self._report(operation, error)
            finally:
                with self._condition:
                    self._bytes -= self._inflight_size
                    self._inflight_size = 0
                    self._inflight = None

    def _report(self, step: str, error: Exception):
        """Log the first failure after a success, and each failed deletion."""
        if self._healthy or step == "delete":
            log_diagnostic(
                LOGGER,
                "shared_search_failed",
                schema_version=1,
                step=step,
                kind=type(error).__name__,
            )
        self._healthy = False

    def _perform(
        self,
        store: TraceStore,
        operation: str,
        value: Any,
    ):
        if operation == "delete":
            self._delete(store, value)
        elif operation == "gaps":
            self._gaps(store, *value)
        elif operation == "event":
            self._write(store, value)

    def _maintenance(self, store: TraceStore):
        try:
            store.prune()
            self._healthy = True
            self._reap()
        except (OSError, ValueError, TypeError, RecursionError) as error:
            self._report("prune", error)
        self._next_prune = time.monotonic() + 30

    def _write(self, store: TraceStore, event: Mapping[str, Any]):
        identifier = event["shared_search_id"]
        allowed = partial(self._allowed, identifier, event["epoch"])
        if not allowed():
            return
        write = (
            store.attach_overview
            if "overview_update" in event
            else store.append
        )
        status = write(event, allowed=allowed)
        with self._condition:
            session = self._sessions[identifier]
            if session.deletion_status == "none":
                if status == "captured":
                    session.recorded = True
                session.capture_status = status
                if status != "captured":
                    self._gap(session, event["turn"], status)
                elif (
                    not event.get("capture", {}).get("complete", True)
                    or session.has_gaps
                ):
                    session.has_gaps = True
                    session.capture_status = "incomplete"
                elif any(
                    queued["shared_search_id"] == identifier
                    for queued, _ in self._queue
                ):
                    session.capture_status = "queued"

    def _delete(self, store: TraceStore, identifier: str):
        store.delete(identifier)
        with self._condition:
            self._sessions[identifier].deletion_status = "complete"

    def _gaps(
        self, store: TraceStore, identifier: str, gaps: Mapping[int, str]
    ):
        for turn, status in sorted(gaps.items()):
            with self._condition:
                session = self._sessions[identifier]
                if session.deletion_status != "none":
                    return
            # An overview failure can refer back to turn one after deletion.
            store.gap(identifier, turn, status, first=not session.recorded)
            session.recorded = True

    def _failure(
        self,
        operation: str,
        value: Any,
    ):
        with self._condition:
            if operation == "delete":
                self._sessions[value].deletion_status = "unavailable"
            elif operation == "event":
                session = self._sessions[value["shared_search_id"]]
                if session.deletion_status == "none":
                    session.capture_status = "unavailable"
                    self._gap(session, value["turn"], "unavailable")
            elif operation == "gaps":
                session = self._sessions[value[0]]
                if session.deletion_status == "none":
                    session.capture_status = "unavailable"
                    now = time.monotonic()
                    # Another try would keep the slot of an expired record.
                    if session.expires >= now:
                        session.gaps.update(value[1])
                        session.retry_at = now + 1

    def _seal(self, store: TraceStore):
        with self._condition:
            identifiers = [
                (identifier, session.epoch)
                for identifier, session in self._sessions.items()
                if session.deletion_status == "none"
                and not session.has_gaps
                and session.capture_status == "captured"
            ]
        for identifier, epoch in identifiers:
            allowed = partial(self._allowed, identifier, epoch)
            if not allowed():
                continue
            try:
                with self._condition:
                    self._inflight = identifier
                store.seal(identifier, allowed=allowed)
            except (OSError, ValueError, TypeError, RecursionError) as error:
                self._report("seal", error)
                with self._condition:
                    if self._sessions[identifier].deletion_status == "none":
                        self._sessions[
                            identifier
                        ].capture_status = "unavailable"
            finally:
                with self._condition:
                    self._inflight = None

    def _reap(self):
        now = time.monotonic()
        with self._condition:
            pending = {event["shared_search_id"] for event, _ in self._queue}
            pending |= self._deletes
            for identifier, session in list(self._sessions.items()):
                if (
                    session.expires < now
                    and not session.gaps
                    and identifier not in pending
                    and identifier != self._inflight
                    and session.deletion_status != "pending"
                ):
                    del self._sessions[identifier]
