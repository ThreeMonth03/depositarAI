"""Authenticate before parsing; cap body bytes and never echo invalid input."""

import hmac

from django.http import JsonResponse

from search.http.abuse import (
    REQUEST_ID_HEADER,
    RequestAudit,
    adopt_authenticated_id,
)
from search.http.body import bounded_body, replay_body
from search.http.responses import json_response
from search.secrets import read_secret
from search.serialization import strict_json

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

ROUTE_CLASSES = {
    "/healthz": "health",
    "/metrics": "health",
    "/readyz": "health",
    "/v1/version": "health",
    "/v1/turn": "turn",
    "/v1/overview": "overview",
    "/v1/session-scores": "session",
}


def error_details(status, request_id, retry_after=2):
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


def _headers(raw):
    headers = {}
    duplicate = False
    for key, value in raw:
        name = key.decode("latin-1").lower()
        if name in headers and name in {
            "authorization",
            "content-length",
            "content-type",
        }:
            duplicate = True
        headers[name] = value.decode("latin-1")
    return headers, duplicate


def _post_status(headers, maximum):
    if (
        headers.get("content-type", "").split(";", 1)[0].lower()
        != "application/json"
        or "content-encoding" in headers
    ):
        return 415
    length = headers.get("content-length", "")
    if not length.isascii() or not length.isdecimal() or len(length) > 8:
        return 411
    if int(length) > maximum:
        return 413
    return None


def _empty_status(headers):
    length = headers.get("content-length")
    if (
        "transfer-encoding" in headers
        or length is not None
        and (
            not length.isascii()
            or not length.isdecimal()
            or len(length) > 8
            or int(length) != 0
        )
    ):
        return 400
    return None


def internal_error(scope):
    data, headers = error_details(500, scope["state"]["request_id"])
    headers["X-Content-Type-Options"] = "nosniff"
    return JsonResponse(data, status=500, headers=headers)


class BoundaryMiddleware:
    def __init__(self, app, key_file, max_body_bytes=8192):
        self.app, self.key_file = app, key_file
        self.max_body_bytes = max_body_bytes
        self.audit = RequestAudit(
            self._dispatch, ROUTE_CLASSES, internal_error
        )

    async def __call__(self, scope, receive, send):
        await self.audit(scope, receive, send)

    def _authenticate(self, scope, headers):
        if scope["path"] in ("/healthz", "/metrics"):
            return None
        try:
            key = read_secret(self.key_file)
        except (OSError, ValueError, UnicodeError):
            return 503
        supplied = headers.get("authorization", "")
        if not hmac.compare_digest(
            supplied.encode(), ("Bearer " + key).encode()
        ):
            return 401
        adopt_authenticated_id(scope)
        return None

    async def _dispatch(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers, duplicate = _headers(scope["headers"])

        async def reject(status):
            data, headers = error_details(status, scope["state"]["request_id"])
            await json_response(data, status=status, headers=headers)(
                scope, receive, send
            )

        if duplicate or scope.get("query_string"):
            return await reject(400)
        status = self._authenticate(scope, headers)
        if status is not None:
            return await reject(status)
        post = scope["method"] == "POST"
        length = headers.get("content-length", "")
        status = (
            _post_status(headers, self.max_body_bytes)
            if post
            else _empty_status(headers)
        )
        if status is not None:
            return await reject(status)
        try:
            body = await bounded_body(
                receive, limit=self.max_body_bytes if post else 0
            )
            if post:
                if len(body) != int(length):
                    raise ValueError("wrong body length")
                strict_json(body)
        except TimeoutError:
            return await reject(408)
        except (ValueError, UnicodeError, RecursionError):
            return await reject(400)
        await self._forward(scope, receive, send, body)
        return None

    async def _forward(self, scope, receive, send, body):
        async def send_headers(message):
            if message["type"] == "http.response.start":
                message["headers"] = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower()
                    not in {
                        b"cache-control",
                        b"x-content-type-options",
                    }
                ] + [
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                ]
            await send(message)

        await self.app(scope, replay_body(body, receive), send_headers)
