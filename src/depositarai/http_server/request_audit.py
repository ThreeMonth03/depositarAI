"""Emit only allowlisted request metadata for abuse investigation."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import secrets
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from contextvars import Context, ContextVar
from dataclasses import dataclass, field
from functools import partial
from queue import Full, Queue, ShutDown
from threading import Thread
from typing import TYPE_CHECKING

from depositarai.limits import LIMITS

if TYPE_CHECKING:
    from asgiref.typing import (
        ASGI3Application,
        ASGIReceiveCallable,
        HTTPScope,
        Scope,
    )

    from .responses import FailureResponse, Send, SendEvent

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID = b"x-request-id"
_OBSERVE_TURN = b"x-depositar-observe-turn"
_TURN_SIGNAL = b"x-depositar-turn-signal"
_RATE_LIMIT_SCOPES = {
    "rate_limit_visitor": "visitor",
    "rate_limit_network": "network",
}
_EVENTS = frozenset(
    {
        "challenge",
        "rate_limit",
        "quota",
        "session_capacity",
        "queue",
        "busy",
        "degraded",
        # A request could not reach the session store.
        "redis_health",
        "cancel",
        "upstream_503",
    }
)
_LOGGER = logging.getLogger("depositar.abuse")
_KEY_LIFETIME_SECONDS = LIMITS["sourceKeyHours"] * 60 * 60
_LOG_QUEUE_CAPACITY = 256


class AuditLogHandler(logging.Handler):
    """Deliver bounded audit records on a process-local writer thread."""

    def __init__(self):
        super().__init__()
        self.queue = Queue(maxsize=_LOG_QUEUE_CAPACITY)
        self.stream = sys.stderr
        self.dropped = 0
        self.write_failures = 0
        self._writer = Thread(
            target=self._write, name="depositar-abuse-log", daemon=True
        )
        self._writer.start()

    def emit(self, record: logging.LogRecord):
        try:
            self.queue.put_nowait(record)
        except (Full, ShutDown):
            self.dropped += 1

    def _write(self):
        while True:
            try:
                record = self.queue.get()
            except ShutDown:
                return
            try:
                stream = self.stream
                stream.write(self.format(record) + "\n")
                stream.flush()
            except Exception:  # noqa: BLE001
                # Logging's default error handler also writes to stderr.
                self.write_failures += 1
            finally:
                self.queue.task_done()

    def close(self):
        self.queue.shutdown()
        # Drain on a healthy shutdown, with a bound if stderr stalls.
        self._writer.join(timeout=0.2)
        super().close()


def _forwarded_id(headers: Iterable[tuple[bytes, bytes]]):
    candidates = [
        value for key, value in headers if key.lower() == _REQUEST_ID
    ]
    if len(candidates) == 1 and re.fullmatch(rb"[0-9a-f]{32}", candidates[0]):
        return candidates[0].decode("ascii")
    return None


class SourcePseudonyms:
    """Use one short-lived HMAC key per website server event loop."""

    def __init__(self):
        self._key = None
        self._expires = 0
        self._timer = None

    def clear(self) -> None:
        self._key = None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def digest(self, value: str | bytes) -> str:
        loop = asyncio.get_running_loop()
        now = loop.time()
        if self._key is None or now >= self._expires:
            self.clear()
            self._key = secrets.token_bytes(32)
            self._expires = now + _KEY_LIFETIME_SECONDS
            self._timer = loop.call_at(
                self._expires, self.clear, context=Context()
            )
        data = value.encode("ascii") if isinstance(value, str) else value
        return hmac.digest(self._key, data, "sha256")[:16].hex()


@dataclass
class _Request:
    id: str
    route: str
    start: float = field(default_factory=time.monotonic)
    events: set[str] = field(default_factory=set)
    status: int | None = None
    source: str | None = None
    complete: bool = False
    observe_turn: bool = False
    turn_signal: str | None = None
    admission_scope: str | None = None
    refusal: str | None = None

    async def send(self, send: Send, message: SendEvent):
        if message["type"] == "http.response.start":
            headers = [
                (key, value)
                for key, value in message.get("headers", [])
                if key.lower() not in {_REQUEST_ID, _TURN_SIGNAL}
            ]
            headers.append((_REQUEST_ID, self.id.encode("ascii")))
            if message["status"] == 200 and self.turn_signal:
                headers.append(
                    (_TURN_SIGNAL, self.turn_signal.encode("ascii"))
                )
            message = message.copy()
            message["headers"] = headers
        try:
            await send(message)
        except OSError:
            self.events.add("cancel")
            raise
        if (
            message["type"] == "http.response.start"
            and "cancel" not in self.events
        ):
            self.status = message["status"]
        elif message["type"] == "http.response.body":
            self.complete = not message.get("more_body", False)

    def log(self):
        if self.status == 429 and not self.events & {
            "quota",
            "session_capacity",
        }:
            self.events.add("busy")
        fields = {
            "route": self.route,
            "status": self.status,
            "duration_ms": round((time.monotonic() - self.start) * 1000, 3),
            "request_id": self.id,
        }
        for event in (*sorted(self.events), "request"):
            record = {"event": event, **fields}
            if self.source is not None and event != "request":
                record["source"] = self.source
            if event == "rate_limit" and self.admission_scope:
                record["admission_scope"] = self.admission_scope
            _write(_LOGGER, logging.INFO, record)

    def log_failure(self, error: Exception):
        diagnostic = {
            "exception": type(error).__name__,
            "request_id": self.id,
            "route": self.route,
        }
        _write(_LOGGER, logging.WARNING, diagnostic)


def _write(logger: logging.Logger, level: int, record: dict):
    logger.log(level, json.dumps(record, separators=(",", ":")))


def log_diagnostic(
    logger: logging.Logger,
    event: str,
    request_id: str | None = None,
    **fields: object,
):
    """Write a warning with fixed diagnostic fields, never exception text."""
    if request_id is None:
        request_id = correlation_headers().get(REQUEST_ID_HEADER)
    record = {"event": event, "request_id": request_id, **fields}
    _write(logger, logging.WARNING, record)


_current: ContextVar[_Request | None] = ContextVar(
    "abuse_request", default=None
)


def adopt_authenticated_id(scope: HTTPScope) -> None:
    """Reuse a validated ID after authenticating the forwarding hop."""
    request = _current.get()
    incoming = _forwarded_id(scope["headers"])
    if incoming is not None and request is not None:
        request.id = incoming
        request.observe_turn = [
            value for key, value in scope["headers"] if key == _OBSERVE_TURN
        ] == [b"1"]
        scope.setdefault("state", {})["request_id"] = incoming


def mark_turn_signal(question: str | None, *, unsafe: bool):
    """Expose a minimal outcome to the authenticated edge for this turn."""
    request = _current.get()
    if request is None or not request.observe_turn:
        return
    if unsafe:
        request.turn_signal = "unsafe"
    elif question and (normalized := " ".join(question.casefold().split())):
        # Rotate with the process-local audit key; it is never written out.
        request.turn_signal = _turn_pseudonyms.digest(normalized.encode())


_turn_pseudonyms = SourcePseudonyms()


def log_unhandled(error: Exception) -> None:
    """Record safe diagnostics for a failure caught within a request."""
    request = _current.get()
    if request is not None:
        request.log_failure(error)


async def join_cleanup(
    task: asyncio.Task[object],
    cancellation: asyncio.CancelledError | None = None,
) -> None:
    """Join request cleanup, auditing failures that cancellation supersedes."""
    while not task.done():
        try:
            # Waiting neither cancels the child nor raises its failure.
            await asyncio.wait({task})
        except asyncio.CancelledError as error:
            cancellation = cancellation or error
    if cancellation is None:
        task.result()
        return
    failure = None if task.cancelled() else task.exception()
    if isinstance(failure, Exception):
        log_unhandled(failure)
    raise cancellation


def mark_refusal(reason: str) -> None:
    """Remember a fixed reason for a turn refused before observation."""
    request = _current.get()
    if request is not None and request.route == "turn":
        request.refusal = reason


def mark_event(event: str | None) -> None:
    """Record a classified outcome for this request, once per category."""
    request = _current.get()
    if request is None:
        return
    if event is not None and event in _RATE_LIMIT_SCOPES:
        request.admission_scope = _RATE_LIMIT_SCOPES[event]
        event = "rate_limit"
    if event is not None and event in _EVENTS:
        request.events.add(event)


def identify_source(pseudonyms: SourcePseudonyms, network: str | None) -> None:
    """Associate an authenticated ingress network with exceptional events."""
    request = _current.get()
    if request is not None and network is not None:
        request.source = pseudonyms.digest(network)


def correlation_headers() -> dict[str, str]:
    """Propagate only the validated or generated ID from this request."""
    request = _current.get()
    return {REQUEST_ID_HEADER: request.id} if request is not None else {}


def route_label(routes: Mapping[str, str], path: str) -> str | None:
    """Return the label of a route, also for a path below one with a slash."""
    folders = (r for r in routes if r.endswith("/") and path.startswith(r))
    route = path if path in routes else next(folders, None)
    return routes[route] if route is not None else None


class RequestAudit:
    """Carry one correlation ID and record the outcome at the ASGI boundary."""

    def __init__(
        self,
        app: ASGI3Application,
        routes: dict[str, str],
        failure_response: FailureResponse,
        on_refusal: Callable[[str, int, str], None] | None = None,
    ):
        self.app, self.routes = app, routes
        self.failure_response = failure_response
        self.on_refusal = on_refusal

    async def __call__(
        self, scope: Scope, receive: ASGIReceiveCallable, send: Send
    ):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = _Request(
            secrets.token_hex(16),
            route_label(self.routes, scope["path"]) or "other",
        )
        scope.setdefault("state", {})["request_id"] = request.id
        token = _current.set(request)
        try:
            await self._observe(request, scope, receive, send)
        finally:
            _current.reset(token)
            request.log()
            if (
                self.on_refusal is not None
                and request.refusal is not None
                and request.status is not None
            ):
                self.on_refusal(request.id, request.status, request.refusal)

    async def _observe(
        self,
        request: _Request,
        scope: HTTPScope,
        receive: ASGIReceiveCallable,
        send: Send,
    ):
        async def observe_receive():
            message = await receive()
            if (
                isinstance(message, dict)
                and message.get("type") == "http.disconnect"
                and not request.complete
            ):
                request.events.add("cancel")
            return message

        send = partial(request.send, send)
        try:
            await self.app(scope, observe_receive, send)
        except asyncio.CancelledError:
            if not request.complete:
                request.events.add("cancel")
            raise
        except Exception as error:  # noqa: BLE001
            # The ASGI boundary recovers and audits application failures.
            if "cancel" not in request.events:
                await self._recover(request, scope, receive, send, error)

    async def _recover(
        self,
        request: _Request,
        scope: HTTPScope,
        receive: ASGIReceiveCallable,
        send: Send,
        error: Exception,
    ):
        request.log_failure(error)
        try:
            if request.status is None:
                # Retrieval workers also use diagnostics without Django.
                from .responses import asgi_response

                await asgi_response(self.failure_response(scope))(
                    scope, receive, send
                )
            elif not request.complete:
                # An already started response cannot be replaced.
                await send({"type": "http.response.body", "body": b""})
        except Exception:  # noqa: BLE001
            # A failed ASGI recovery is recorded as a cancelled request.
            request.events.add("cancel")
