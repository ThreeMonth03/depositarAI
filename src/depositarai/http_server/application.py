"""Isolate Django application routes and lifetimes."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Mapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from threading import Lock
from types import ModuleType
from typing import Protocol, TypedDict

from asgiref.sync import markcoroutinefunction
from asgiref.typing import (
    ASGIReceiveCallable,
    ASGIReceiveEvent,
    HTTPScope,
    LifespanShutdownFailedEvent,
    LifespanStartupFailedEvent,
    Scope,
)
from django.core.asgi import get_asgi_application
from django.core.handlers.asgi import ASGIRequest
from django.http import HttpResponseBase
from django.urls import URLPattern, URLResolver

from depositarai.http_server.request_audit import log_unhandled
from depositarai.http_server.responses import FailureResponse, Send
from depositarai.http_server.settings import configure

# Both servers share one Django handler. Each create_app builds its own
# URL table, and ApplicationMiddleware selects it for each request.
urlpatterns = ()
_handler_lock = Lock()
_handler = None

Patterns = Iterable[URLPattern | URLResolver]
Lifespan = Callable[["Application"], AbstractAsyncContextManager[object]]
# create_task needs a coroutine, not an arbitrary awaitable.
Receive = Callable[[], Coroutine[object, object, ASGIReceiveEvent]]


_ApplicationScope = TypedDict(
    "_ApplicationScope", {"depositar.application": "Application"}
)


class _RoutedRequest(Protocol):
    scope: _ApplicationScope
    urlconf: ModuleType
    encoding: str


class ApplicationMiddleware:
    """Select the calling application's URLconf without changing settings."""

    async_capable = True
    sync_capable = False

    def __init__(
        self,
        get_response: Callable[[_RoutedRequest], Awaitable[HttpResponseBase]],
    ):
        self.get_response = get_response
        markcoroutinefunction(self)

    async def __call__(self, request: _RoutedRequest):
        selected = request.scope["depositar.application"]
        request.urlconf = selected.urlconf
        # The existing JSON contracts require UTF-8, independent of an
        # untrusted
        # Content-Type charset parameter.
        request.encoding = "utf-8"
        return await self.get_response(request)

    def process_exception(self, request: ASGIRequest, exception: Exception):
        """Handle view and render errors before Django converts them."""
        scope = request.scope
        failure_response = scope["depositar.application"].failure_response
        if failure_response is None:
            return None
        log_unhandled(exception)
        return failure_response(scope)


class _Routes(ModuleType):
    """Identity-hashed URLconf for one Django application."""

    def __init__(self, patterns: Patterns):
        super().__init__("depositar_routes")
        self.urlpatterns = tuple(patterns)


class Application:
    def __init__(
        self,
        patterns: Patterns,
        *,
        lifespan: Lifespan | None = None,
        failure_response: FailureResponse | None = None,
    ):
        global _handler
        configure()
        with _handler_lock:
            if _handler is None:
                _handler = get_asgi_application()
        self.handler = _handler
        self.lifespan = lifespan
        self.failure_response = failure_response
        # Module objects are valid, identity-hashed Django URLconfs. Keeping
        # one
        # per factory avoids replacing another application's routes.
        self.urlconf = _Routes(patterns)

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] == "lifespan":
            return await self._lifespan(receive, send)
        if scope["type"] != "http":
            raise ValueError("Unsupported ASGI scope")
        await self._http(scope, receive, send)
        return None

    async def _http(self, scope: HTTPScope, receive: Receive, send: Send):
        scoped = {**scope, "depositar.application": self}
        disconnected = False
        pending_receive = None

        async def receive_until_disconnect():
            nonlocal pending_receive
            if disconnected:
                return {"type": "http.disconnect"}
            pending_receive = asyncio.create_task(receive())
            try:
                return await pending_receive
            except asyncio.CancelledError:
                if disconnected:
                    return {"type": "http.disconnect"}
                raise
            finally:
                pending_receive = None

        task = asyncio.create_task(
            self.handler(scoped, receive_until_disconnect, send)
        )
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            # Django joins its view task on http.disconnect. Shield its handler
            # so server-side cancellation follows that same cleanup path.
            disconnected = True
            if pending_receive is not None:
                pending_receive.cancel()
            await _join_cancelled(task)
            raise

    async def _lifespan(self, receive: ASGIReceiveCallable, send: Send):
        if (await receive())["type"] != "lifespan.startup":
            raise ValueError("Expected ASGI lifespan startup")
        failure: LifespanStartupFailedEvent | LifespanShutdownFailedEvent = {
            "type": "lifespan.startup.failed",
            "message": "Application lifecycle failed.",
        }
        try:
            async with AsyncExitStack() as stack:
                if self.lifespan is not None:
                    await stack.enter_async_context(self.lifespan(self))
                await send({"type": "lifespan.startup.complete"})
                failure = {
                    "type": "lifespan.shutdown.failed",
                    "message": "Application lifecycle failed.",
                }
                if (await receive())["type"] != "lifespan.shutdown":
                    raise ValueError("Expected ASGI lifespan shutdown")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            # The ASGI lifespan reports all startup and shutdown failures.
            await send(failure)
            raise RuntimeError("Application lifecycle failed.") from None
        await send({"type": "lifespan.shutdown.complete"})


async def _join_cancelled(task: asyncio.Task[None]) -> None:
    """Wait for the handler even if the caller cancels again."""
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
    # Retrieve any failure before propagating the caller's cancellation.
    if not task.cancelled():
        task.exception()


def route_classes(routes: Mapping[URLPattern | URLResolver, str]):
    """Key audit classes by the absolute paths of literal Django routes."""
    return {f"/{route.pattern}": label for route, label in routes.items()}


def application(
    patterns: Patterns,
    *,
    lifespan: Lifespan | None = None,
    failure_response: FailureResponse | None = None,
):
    """Create a Django ASGI application with private routes and lifetime."""
    return Application(
        patterns, lifespan=lifespan, failure_response=failure_response
    )


# DRF resolves default classes during import. Configure the shared framework
# before importing views; Django app setup and handler creation stay lazy.
configure()
