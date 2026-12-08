"""Emit only allowlisted request metadata for abuse investigation."""

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
import hmac
import json
import logging
import re
import secrets
import time


REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID = b"x-request-id"
_EVENTS = frozenset(
    {
        "challenge",
        "rate_limit",
        "quota",
        "queue",
        "busy",
        "degraded",
        "redis_health",
        "cancel",
    }
)
_LOGGER = logging.getLogger("depositar.abuse")
_KEY_LIFETIME_SECONDS = 24 * 60 * 60


def _request_id(headers):
    candidates = [
        value for key, value in headers if key.lower() == _REQUEST_ID
    ]
    if len(candidates) == 1 and re.fullmatch(rb"[0-9a-f]{32}", candidates[0]):
        return candidates[0].decode("ascii")
    return secrets.token_hex(16)


class SourcePseudonyms:
    """Use one short-lived HMAC key in the BFF's event loop."""

    def __init__(self):
        self._key = None
        self._expires = 0
        self._timer = None

    def clear(self) -> None:
        self._key = None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def digest(self, network: str) -> str:
        loop = asyncio.get_running_loop()
        now = loop.time()
        if self._key is None or now >= self._expires:
            self.clear()
            self._key = secrets.token_bytes(32)
            self._expires = now + _KEY_LIFETIME_SECONDS
            self._timer = loop.call_at(self._expires, self.clear)
        return hmac.digest(self._key, network.encode("ascii"), "sha256")[
            :16
        ].hex()


@dataclass
class _Request:
    id: str
    route: str
    start: float = field(default_factory=time.monotonic)
    events: set[str] = field(default_factory=set)
    status: int | None = None
    source: str | None = None
    complete: bool = False

    async def send(self, send, message):
        kind = message["type"]
        if kind == "http.response.start":
            headers = [
                (key, value)
                for key, value in message.get("headers", [])
                if key.lower() != _REQUEST_ID
            ]
            message = {
                **message,
                "headers": headers + [(_REQUEST_ID, self.id.encode())],
            }
        try:
            await send(message)
        except OSError:
            self.events.add("cancel")
            raise
        if kind == "http.response.start" and "cancel" not in self.events:
            self.status = message["status"]
        elif kind == "http.response.body":
            self.complete = not message.get("more_body", False)

    def log(self):
        if self.status == 429 and "quota" not in self.events:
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
            _LOGGER.info(json.dumps(record, separators=(",", ":")))


_current = ContextVar("abuse_request", default=None)


def mark_event(event: str | None) -> None:
    """Record a classified outcome for this request, once per category."""
    request = _current.get()
    if request is not None and event in _EVENTS:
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


class RequestAudit:
    """Carry one correlation ID and record the outcome at the ASGI boundary."""

    def __init__(self, app, routes: dict[str, str]):
        self.app, self.routes = app, routes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = _Request(
            _request_id(scope["headers"]),
            self.routes.get(scope["path"], "other"),
        )
        scope.setdefault("state", {})["request_id"] = request.id
        token = _current.set(request)
        try:
            await self._observe(request, scope, receive, send)
        finally:
            _current.reset(token)
            request.log()

    async def _observe(self, request, scope, receive, send):
        async def observe_receive():
            message = await receive()
            if (
                isinstance(message, dict)
                and message.get("type") == "http.disconnect"
                and not request.complete
            ):
                request.events.add("cancel")
            return message

        try:
            await self.app(scope, observe_receive, partial(request.send, send))
        except asyncio.CancelledError:
            if not request.complete:
                request.events.add("cancel")
            raise
        except Exception:
            if request.status is None and "cancel" not in request.events:
                request.status = 500
            raise
