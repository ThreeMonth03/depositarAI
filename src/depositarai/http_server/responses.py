"""Render Django JSON responses at the raw ASGI request boundary."""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Literal, TypedDict

from asgiref.typing import (
    ASGIReceiveCallable,
    ASGISendEvent,
    HTTPScope,
)
from django.http import HttpResponse, JsonResponse

from depositarai.http_server.settings import configure


# ASGI allows the sender to omit trailers and more_body. The asgiref
# event types require both, so describe the messages we actually send.
class _Start(TypedDict):
    type: Literal["http.response.start"]
    status: int
    headers: list[tuple[bytes, bytes]]


class _Body(TypedDict):
    type: Literal["http.response.body"]
    body: bytes


SendEvent = ASGISendEvent | _Start | _Body
Send = Callable[[SendEvent], Awaitable[None]]
FailureResponse = Callable[[HTTPScope], HttpResponse]


def json_response(
    data: dict[str, object],
    *,
    status: int = 200,
    headers: Mapping[str, str] | None = None,
):
    """Adapt a bounded JSON response for middleware before Django dispatch."""
    configure()
    return asgi_response(
        JsonResponse(
            data,
            status=status,
            headers=headers,
            json_dumps_params={"ensure_ascii": False, "allow_nan": False},
        )
    )


def retry_headers(status: int, retry_after: int = 2) -> dict[str, str]:
    return {"Retry-After": str(retry_after)} if status in (429, 503) else {}


def with_headers(send: Send, headers: Sequence[tuple[bytes, bytes]]):
    """Set these headers on the response instead of the application's own."""
    names = {name for name, _ in headers}

    async def send_with_headers(message: SendEvent):
        if message["type"] == "http.response.start":
            kept = [
                (name, value)
                for name, value in message.get("headers", [])
                if name.lower() not in names
            ]
            message = message.copy()
            message["headers"] = [*kept, *headers]
        await send(message)

    return send_with_headers


def asgi_response(response: HttpResponse):
    """Send an already rendered, non-streaming response at the boundary."""

    async def send_response(
        scope: Mapping[str, object], receive: ASGIReceiveCallable, send: Send
    ):
        del scope, receive
        await send(
            {
                "type": "http.response.start",
                "status": response.status_code,
                "headers": [
                    (name.lower().encode("ascii"), value.encode("latin-1"))
                    for name, value in response.items()
                ],
            }
        )
        await send({"type": "http.response.body", "body": response.content})

    return send_response
