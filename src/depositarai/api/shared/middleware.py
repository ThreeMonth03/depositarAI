"""Authenticate before parsing; cap body bytes and never echo invalid input."""

import asyncio
import hmac
import re
import time
from collections.abc import Awaitable, Mapping
from pathlib import Path
from typing import Any, Callable

from asgiref.typing import ASGIReceiveCallable, HTTPScope, Scope
from django.http import JsonResponse

from depositarai.http_server.app_events import AppEventSink
from depositarai.http_server.body import (
    BodyError,
    json_body,
    replay_body,
    request_headers,
)
from depositarai.http_server.request_audit import (
    REQUEST_ID_HEADER,
    RequestAudit,
    adopt_authenticated_id,
    mark_refusal,
)
from depositarai.http_server.responses import Send, json_response, with_headers
from depositarai.secrets import read_secret

from .admission import REMAINING_MS_HEADER
from .backend_contract import before_deadline

ERRORS = {
    400: ("invalid_request", "Invalid request."),
    401: ("unauthorized", "A valid service API key is required."),
    404: ("not_found", "Endpoint not found."),
    405: ("method_not_allowed", "Method not allowed."),
    408: ("request_timeout", "Request body deadline exceeded."),
    411: ("length_required", "Content-Length is required."),
    413: ("request_too_large", "Request body exceeds the allowed size."),
    415: (
        "unsupported_media_type",
        "Use application/json without compression.",
    ),
    422: (
        "invalid_request",
        "Request fields do not match the search contract.",
    ),
    429: ("busy", "Service busy. Retry later."),
    500: ("internal_error", "Search could not be completed."),
    503: ("unavailable", "Search is temporarily unavailable."),
}

_RESPONSE_HEADERS = (
    (b"cache-control", b"no-store"),
    (b"x-content-type-options", b"nosniff"),
)


def error_details(status: int, request_id: str, retry_after: int = 2):
    code, message = ERRORS.get(status, ERRORS[500])
    headers = {REQUEST_ID_HEADER: request_id, "Cache-Control": "no-store"}
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    if status in (429, 503):
        headers["Retry-After"] = str(retry_after)
    return (
        {
            "error": {"code": code, "message": message},
            "request_id": request_id,
        },
        headers,
    )


def internal_error(scope: Mapping[str, Any]):
    data, headers = error_details(500, scope["state"]["request_id"])
    headers["X-Content-Type-Options"] = "nosniff"
    return JsonResponse(data, status=500, headers=headers)


class BoundaryMiddleware:
    def __init__(
        self,
        app: Callable[..., Awaitable[None]],
        key_file: Path,
        max_body_bytes: int = 8192,
        *,
        routes: dict[str, str],
        events: AppEventSink | None = None,
    ):
        self.app, self.key_file = app, key_file
        self.max_body_bytes = max_body_bytes
        self.audit = RequestAudit(
            self._dispatch,
            routes,
            internal_error,
            events.refused_turn if events is not None else None,
        )

    async def __call__(
        self, scope: Scope, receive: ASGIReceiveCallable, send: Send
    ):
        await self.audit(scope, receive, send)

    def _authenticate(self, scope: HTTPScope, headers: Mapping[bytes, str]):
        if scope["path"] in ("/healthz", "/metrics"):
            return None
        try:
            key = read_secret(self.key_file)
        except (OSError, ValueError, UnicodeError):
            return 503
        supplied = headers.get(b"authorization", "")
        if not hmac.compare_digest(
            supplied.encode(), ("Bearer " + key).encode()
        ):
            return 401
        adopt_authenticated_id(scope)
        return None

    async def _dispatch(
        self,
        scope: Scope,
        receive: ASGIReceiveCallable,
        send: Callable[..., Awaitable[None]],
    ):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers, ambiguous = request_headers(scope["headers"])

        async def reject(status: int):
            state = scope.get("state", {})
            data, headers = error_details(status, state["request_id"])
            await json_response(data, status=status, headers=headers)(
                scope, receive, send
            )

        if ambiguous or scope.get("query_string"):
            return await reject(400)
        status = self._authenticate(scope, headers)
        if status is not None:
            return await reject(status)
        remaining = headers.get(REMAINING_MS_HEADER.lower().encode())
        end = float("inf")
        if remaining is not None and scope["path"] in {
            "/v1/turn",
            "/v1/overview",
        }:
            if not re.fullmatch("[0-9]{1,9}", remaining):
                return await reject(400)
            if int(remaining) == 0:
                return await reject(503)
            end = time.monotonic() + int(remaining) / 1000
        limit = self.max_body_bytes if scope["method"] == "POST" else 0
        try:
            body = await _read_body(receive, headers, limit, end)
        except BodyError as error:
            mark_refusal(
                "body_limit" if error.status == 413 else "invalid_body"
            )
            return await reject(error.status)
        with before_deadline(end):
            await self.app(
                scope,
                replay_body(body, receive),
                with_headers(send, _RESPONSE_HEADERS),
            )
        return None


async def _read_body(
    receive: ASGIReceiveCallable,
    headers: Mapping[bytes, str],
    limit: int,
    end: float,
):
    try:
        async with asyncio.timeout(end - time.monotonic()):
            body = await json_body(receive, headers, limit=limit)
    except TimeoutError:
        raise BodyError(503) from None
    if time.monotonic() >= end:
        raise BodyError(503)
    return body
