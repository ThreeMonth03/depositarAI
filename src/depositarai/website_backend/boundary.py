"""Decide which requests reach the website's views, and as whose."""

from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from asgiref.typing import ASGIReceiveCallable, HTTPScope, Scope
from django.http import JsonResponse
from rest_framework.response import Response

from depositarai.http_server.app_events import AppEventSink
from depositarai.http_server.body import (
    BodyError,
    json_body,
    replay_body,
    request_headers,
)
from depositarai.http_server.request_audit import (
    RequestAudit,
    SourcePseudonyms,
    adopt_authenticated_id,
    identify_source,
    mark_event,
    mark_refusal,
    route_label,
)
from depositarai.http_server.responses import (
    Send,
    asgi_response,
    json_response,
    retry_headers,
    with_headers,
)

from .identity import (
    EdgeIdentity,
    private_edge_peer,
)
from .origin import (
    DATASET_FOLDER,
    NATIVE_PUBLIC_HEADER,
    NATIVE_PUBLIC_PREFIX,
    NATIVE_PUBLIC_ROOT,
    NATIVE_PUBLIC_VERSION,
    OPERATOR_PREFIX,
)
from .public_models import ErrorCode
from .public_reply import public_reply
from .sessions import (
    SessionError,
)
from .settings import WebSettings
from .upstream import UpstreamError

MAX_BODY_BYTES = 4096
_OPERATOR_ROUTES = {"/api/session", "/api/turn", "/api/overview"}
_PROBLEM_EVENTS = {
    "session_capacity": "session_capacity",
    "turn_limit": "quota",
    "session_store_unavailable": "redis_health",
}


_BODY_PROBLEMS: dict[int, ErrorCode] = {
    400: "invalid_request",
    408: "request_timeout",
    411: "length_required",
    413: "body_limit",
    415: "json_required",
}
_RESPONSE_HEADERS = (
    (b"cache-control", b"no-store"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (
        b"content-security-policy",
        b"default-src 'self'; script-src 'self'; "
        b"style-src 'self' 'unsafe-inline'; img-src 'self'; "
        b"connect-src 'self'; object-src 'none'; base-uri 'none'; "
        b"frame-ancestors 'none'; form-action 'self'",
    ),
    (b"permissions-policy", b"geolocation=(), camera=(), microphone=()"),
)


def _problem_headers(status: int, code: ErrorCode, retry_after: int = 2):
    headers = {
        "Cache-Control": "no-store",
        **retry_headers(status, retry_after),
    }
    if code == "session_required":
        headers["WWW-Authenticate"] = "Bearer"
    elif code == "authentication_required":
        headers["WWW-Authenticate"] = "Depositar"
    return headers


class WebsiteResponse(Response):
    """Carry a JSON object that the website can enrich before rendering."""

    data: dict[str, Any]
    charged = False

    def __init__(
        self,
        data: dict[str, object],
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ):
        super().__init__(data, status=status, headers=headers)


def problem(status: int, code: ErrorCode, retry_after: int = 2):
    mark_event(_PROBLEM_EVENTS.get(code))
    return WebsiteResponse(
        public_reply("error", {"error": {"code": code}}),
        status=status,
        headers=_problem_headers(status, code, retry_after),
    )


def upstream_problem(error: UpstreamError):
    """Only a 429 lets the browser retry as an unadmitted request."""
    if error.status == 429:
        return problem(429, "busy", error.retry_after)
    if error.status == 422:
        return problem(422, "invalid_condition_edit")
    return problem(error.status, "upstream_unavailable")


def _boundary_problem(status: int, code: ErrorCode):
    return JsonResponse(
        public_reply("error", {"error": {"code": code}}),
        status=status,
        headers=_problem_headers(status, code),
    )


def _boundary_error(status: int, code: ErrorCode):
    return asgi_response(_boundary_problem(status, code))


def internal_error(scope: HTTPScope):
    del scope
    return _boundary_problem(503, "unavailable")


class WebBoundary:
    def __init__(
        self,
        app: Callable[..., Awaitable[None]],
        settings: WebSettings,
        identity: EdgeIdentity,
        *,
        routes: dict[str, str],
        events: AppEventSink | None = None,
    ):
        origin = settings.origin
        self.app, self.origin, self.identity = app, origin, identity
        self.public_origin = settings.public_origin
        self.private_identity = (
            identity if self.public_origin is None else EdgeIdentity()
        )
        self.operator_available = not self.private_identity.required
        self.key_file = settings.key_file
        self.settings = settings
        self.pseudonyms = SourcePseudonyms()
        self.routes = routes
        classes = {**routes, NATIVE_PUBLIC_PREFIX + "/auth": "static"}
        for path, label in routes.items():
            classes[NATIVE_PUBLIC_PREFIX + path] = label
            if path in _OPERATOR_ROUTES:
                classes[OPERATOR_PREFIX + path] = label
        self.audit = RequestAudit(
            self._dispatch,
            classes,
            internal_error,
            events.refused_turn if events is not None else None,
        )

    async def __call__(
        self, scope: Scope, receive: ASGIReceiveCallable, send: Send
    ):
        await self.audit(scope, receive, send)

    def _adopt_ingress_id(self, scope: HTTPScope):
        # Uvicorn disables proxy headers. The native mTLS listener is the
        # only public gateway on the private website network, and APISIX
        # replaces the edge credential before that listener forwards it.
        if not self.identity.required or not private_edge_peer(
            scope.get("client")
        ):
            return
        try:
            self.identity.check_key(scope["headers"])
        except SessionError:
            return
        adopt_authenticated_id(scope)

    def _admit(
        self,
        scope: HTTPScope,
        headers: Mapping[bytes, str],
        duplicate: bool,
        origin: str | None,
        identity: EdgeIdentity,
    ):
        path = scope["path"]
        if path != "/trace-policy.json" and not path.startswith("/api/"):
            return None
        if duplicate or scope.get("query_string"):
            return 400, "invalid_request"
        if path == "/trace-policy.json":
            if headers.get(b"origin") not in {None, origin}:
                return 403, "origin_denied"
            scope.setdefault("state", {})["public_entry"] = identity.required
            return None
        # Same-origin browser GET requests may omit Origin. Only these
        # read-only endpoints accept its absence.
        access_check = scope["method"] == "GET" and path in {
            "/api/access",
            "/api/session",
        }
        if headers.get(b"origin") != origin and not (
            access_check and b"origin" not in headers
        ):
            return 403, "origin_denied"
        try:
            access = identity.authenticate(scope["headers"])
        except SessionError as error:
            return error.status, error.code
        identify_source(self.pseudonyms, access.network)
        state = scope.setdefault("state", {})
        state["access"] = access
        state["summary_on_request"] = self.settings.summary_on_request()
        state["public_entry"] = identity.required
        state["owner"] = access.principal.owner
        state["edge_identity"] = identity
        return None

    async def _public(
        self,
        scope: HTTPScope,
        receive: ASGIReceiveCallable,
        send: Send,
        headers: Mapping[bytes, str],
        duplicate: bool,
    ):
        if self.public_origin is None or not scope["path"].startswith(
            NATIVE_PUBLIC_PREFIX + "/"
        ):
            response = _boundary_error(409, "public_entry_contract_changed")
        elif duplicate or (
            scope.get("query_string")
            # The page of a dataset takes its language from the link.
            and not scope["path"].startswith(
                NATIVE_PUBLIC_PREFIX + DATASET_FOLDER
            )
        ):
            response = _boundary_error(400, "invalid_request")
        elif headers.get(b"host") != urlsplit(self.public_origin).netloc:
            response = _boundary_error(421, "host_denied")
        else:
            path = scope["path"].removeprefix(NATIVE_PUBLIC_PREFIX)
            return await self._public_authenticated(
                {**scope, "path": path}, receive, send, headers
            )
        await response(scope, receive, send)
        return None

    async def _public_authenticated(
        self,
        scope: HTTPScope,
        receive: ASGIReceiveCallable,
        send: Send,
        headers: Mapping[bytes, str],
    ):
        authorization_probe = (
            scope["path"] == "/auth" and scope["method"] == "GET"
        )
        if authorization_probe:
            mark_event("challenge")
        if not scope["path"].startswith("/api/"):
            try:
                self.identity.check_key(scope["headers"])
            except SessionError as error:
                return await _boundary_error(error.status, error.code)(
                    scope, receive, send
                )
        if authorization_probe:
            return await json_response(
                public_reply("health", {"status": "ok"}),
                headers={
                    NATIVE_PUBLIC_HEADER: NATIVE_PUBLIC_VERSION,
                    "Cache-Control": "no-store",
                },
            )(scope, receive, send)
        rejection = self._admit(
            scope, headers, False, self.public_origin, self.identity
        )
        if rejection is not None:
            return await _boundary_error(*rejection)(scope, receive, send)
        return await self._serve(scope, receive, send, headers)

    async def _dispatch(
        self,
        scope: Scope,
        receive: ASGIReceiveCallable,
        send: Callable[..., Awaitable[None]],
    ):
        if scope["type"] != "http":
            try:
                return await self.app(scope, receive, send)
            finally:
                if scope["type"] == "lifespan":
                    self.pseudonyms.clear()
        headers, duplicate = request_headers(scope["headers"])
        if scope["path"].startswith(NATIVE_PUBLIC_ROOT):
            if self.public_origin is not None:
                self._adopt_ingress_id(scope)
            return await self._public(scope, receive, send, headers, duplicate)
        if self.public_origin is None:
            self._adopt_ingress_id(scope)
        operator_scope = self._operator_scope(scope)
        rejection = self._admit(
            operator_scope,
            headers,
            duplicate,
            self.origin,
            self.private_identity,
        )
        if rejection is not None:
            return await _boundary_error(*rejection)(
                operator_scope, receive, send
            )
        return await self._serve(operator_scope, receive, send, headers)

    def _operator_scope(self, scope: HTTPScope) -> HTTPScope:
        # This direct container route is outside either ingress's proxy paths.
        path = scope["path"].removeprefix(OPERATOR_PREFIX)
        if (
            self.operator_available
            and path != scope["path"]
            and path in _OPERATOR_ROUTES
        ):
            return {
                **scope,
                "path": path,
                "state": {**scope.get("state", {}), "operator": True},
            }
        return scope

    async def _serve(
        self,
        scope: HTTPScope,
        receive: ASGIReceiveCallable,
        send: Send,
        headers: Mapping[bytes, str],
    ):
        async def reject(status: int, code: ErrorCode):
            await _boundary_error(status, code)(scope, receive, send)

        scope.setdefault("state", {})["key_file"] = self.key_file
        limit = MAX_BODY_BYTES if scope["method"] in {"POST", "PATCH"} else 0
        try:
            body = await json_body(receive, headers, limit=limit)
        except BodyError as error:
            mark_refusal(error.reason)
            return await reject(error.status, _BODY_PROBLEMS[error.status])
        if route_label(self.routes, scope["path"]) is None:
            return await reject(404, "not_found")
        # The catalog view pins its own JSON-LD to the bytes of this reply.
        fixed = _RESPONSE_HEADERS
        if scope["path"] == "/catalog":
            fixed = tuple(
                h for h in fixed if h[0] != b"content-security-policy"
            )
        await self.app(
            scope,
            replay_body(body, receive),
            with_headers(send, fixed),
        )
        return None
