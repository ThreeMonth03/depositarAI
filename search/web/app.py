"""Same-origin website API. Browser tokens are not GPU service credentials."""

import asyncio
import json
import re
from contextlib import asynccontextmanager, nullcontext
from hmac import compare_digest
from typing import Annotated, ClassVar, Literal
from urllib.parse import urlsplit

from django.http import JsonResponse
from django.urls import path
from pydantic import Field, TypeAdapter, ValidationError, field_validator
from rest_framework.exceptions import MethodNotAllowed
from rest_framework.response import Response

from search.api.conversation.condition_edits import (
    MAX_CONDITION_YEAR,
    MIN_CONDITION_YEAR,
    ConditionEditRequest,
    ConditionValue,
    RepeatCondition,
    SetCondition,
)
from search.api.conversation.file_edits import MAX_FORMAT_VALUES
from search.api.conversation.public_replies import OverviewLanguage
from search.api.conversation.wire_types import MapArea, TurnRequest
from search.api.shared.admission import (
    SEARCH_SLOTS,
    SEARCH_WAITING,
    Busy,
    FairQueue,
    Slots,
)
from search.api.shared.schemas import StrictModel
from search.http.abuse import (
    RequestAudit,
    SourcePseudonyms,
    adopt_authenticated_id,
    identify_source,
    mark_event,
)
from search.http.app_events import configured_events, observe_turn
from search.http.application import application
from search.http.body import bounded_body, replay_body
from search.http.responses import asgi_response, json_response
from search.http.views import APIView
from search.planning.clock import normalize_context
from search.planning.conditions import FORMATS
from search.planning.contract import checked_query
from search.planning.predicates import MAX_CATALOG_VALUES
from search.secrets import read_secret
from search.serialization import strict_json
from search.trace.contract import NOTICE_VERSION, CaptureChoice, WithdrawChoice
from search.trace.worker import TraceSink

from .identity import (
    QUOTA_REFUND,
    AccessIdentity,
    EdgeIdentity,
    private_edge_peer,
)
from .interactions import (
    BrowserInteraction,
    interaction_proofs,
    record_interaction,
)
from .origin import (
    NATIVE_PUBLIC_HEADER,
    NATIVE_PUBLIC_PREFIX,
    NATIVE_PUBLIC_ROOT,
    NATIVE_PUBLIC_VERSION,
    OPERATOR_PREFIX,
)
from .public_reply import browser_turn, filter_headers, public_reply
from .sessions import CommittedTurn, SessionError, Sessions
from .site_notice import public_notice
from .trace import SearchTrace, allowance_key, utc_now
from .turn import WebsiteResponse, admitted_overview, admitted_turn
from .upstream import Upstream, UpstreamError, WebSettings


class TurnSettings(StrictModel):
    top_k: int = Field(default=5, ge=1, le=20)
    timezone: str = Field(default="Asia/Taipei", max_length=64)
    version: int = Field(ge=0, le=20)


class UserTurn(TurnSettings):
    map_area: MapArea | None = None
    query: str = Field(min_length=1, max_length=512)
    search_anyway: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @field_validator("query")
    @classmethod
    def valid_query(cls, value):
        return checked_query(value)


class RemoveById(StrictModel):
    op: Literal["remove"]
    id: str = Field(max_length=64)


class UpdateById(StrictModel):
    op: Literal["update"]
    id: str = Field(max_length=64)
    value: ConditionValue


class AddCondition(SetCondition):
    op: Literal["add"]


class ChooseById(StrictModel):
    op: Literal["choose"]
    id: str = Field(pattern=r"^[0-9a-f]{64}$")


class UserConditionTurn(TurnSettings):
    edit: Annotated[
        RemoveById | UpdateById | AddCondition | ChooseById | RepeatCondition,
        Field(discriminator="op"),
    ]


def _user_turn(data):
    if not isinstance(data, dict) or "edit" not in data:
        return UserTurn.model_validate(data)
    try:
        return UserConditionTurn.model_validate(data)
    except ValidationError as error:
        invalid_id = any(
            entry["loc"]
            in {("edit", op, "id") for op in ("remove", "update", "choose")}
            for entry in error.errors()
        )
        code = (
            "invalid_condition_id" if invalid_id else "invalid_condition_edit"
        )
        raise SessionError(422, code) from None


def _condition_edit(edit, ids):
    if isinstance(edit, (AddCondition, RepeatCondition)):
        return edit.model_dump()
    group = next((kind for kind, key in ids.items() if key == edit.id), None)
    if (
        group is None
        or isinstance(edit, UpdateById)
        and edit.value.group != group
    ):
        raise SessionError(422, "invalid_condition_id")
    if isinstance(edit, RemoveById):
        return {"op": "remove", "group": group}
    return edit.model_dump(exclude={"id"})


def _condition_choice(edit, session, sessions):
    choice = sessions.condition_choice_ids(session).get(edit.id)
    if choice is None:
        raise SessionError(422, "invalid_condition_id")
    return {"op": "choose", "choice": choice}


def _upstream_turn(payload, session, sessions, context):
    fields = {
        "state": session.state,
        "context": context,
        "top_k": payload.top_k,
    }
    if isinstance(payload, UserTurn):
        if payload.search_anyway is not None and not compare_digest(
            payload.search_anyway,
            sessions.search_anyway_token(session, payload.query),
        ):
            raise SessionError(422, "invalid_search_anyway")
        return TurnRequest(
            query=payload.query,
            map_area=payload.map_area,
            scope_override=payload.search_anyway is not None,
            pending=session.pending,
            previous_search=session.retrieval_text
            if session.has_previous_results
            else None,
            previous_dataset_ids=list(session.previous_dataset_ids),
            relevant_dataset_ids=session.overview.dataset_ids
            if session.can_overview(session.version)
            else [],
            focused_dataset_id=session.focused_dataset_id,
            record_question=session.record_question,
            **fields,
        )
    edit = (
        _condition_choice(payload.edit, session, sessions)
        if isinstance(payload.edit, ChooseById)
        else _condition_edit(payload.edit, sessions.condition_ids(session))
    )
    try:
        return ConditionEditRequest.model_validate(
            {"edit": edit, "retrieval_text": session.retrieval_text, **fields}
        )
    except ValidationError:
        raise SessionError(422, "invalid_condition_edit") from None


def _condition_tools(session, sessions):
    return {
        "ids": sessions.condition_ids(session),
        "choices": [
            {"id": key, "label": choice.label()}
            for key, choice in sessions.condition_choice_ids(session).items()
        ],
        "formats": list(FORMATS),
        "max_formats": MAX_FORMAT_VALUES,
        "max_catalog_values": MAX_CATALOG_VALUES,
        "min_year": MIN_CONDITION_YEAR,
        "max_year": MAX_CONDITION_YEAR,
    }


def _turn_metadata(response, session, sessions, revision, *, operator):
    response[BFF_REVISION] = revision
    if session.state.has_search:
        tools = _condition_tools(session, sessions)
        if operator:
            response[CONDITION_TOOLS] = json.dumps(
                tools, separators=(",", ":")
            )
        else:
            response.data["condition_tools"] = tools
    return response


class UserOverview(StrictModel):
    version: int = Field(ge=1, le=20)
    locale: OverviewLanguage | None = None


# The API's waiting line is the only queue. This cap only keeps open turn
# requests well below the API server's 16 connections; with room for every
# admitted turn, excess requests still reach the API and get its wait hint.
# The same cap also fits four in-flight turns, four waiters and a plain turn.
UPSTREAM_TURNS = 2 * (SEARCH_SLOTS + SEARCH_WAITING)
TURN_ATTEMPT = re.compile(r"(v2:)?(0|[1-9]|1[0-9]):([0-9a-f]{32})")
MAX_LOOKUP_ATTEMPTS = 4
BFF_REVISION = "X-BFF-Revision"
CONDITION_TOOLS = "X-Search-Condition-Tools"
_WEB_ROUTES = {
    "/api/access": "session",
    "/trace-policy.json": "static",
    "/api/session": "session",
    "/api/turn": "turn",
    "/api/overview": "overview",
    "/api/interactions": "interaction",
    "/healthz": "health",
}
_ROUTE_CLASSES = {
    **_WEB_ROUTES,
    **{
        NATIVE_PUBLIC_PREFIX + path: route
        for path, route in _WEB_ROUTES.items()
    },
    **{
        OPERATOR_PREFIX + path: _WEB_ROUTES[path]
        for path in ("/api/session", "/api/turn", "/api/overview")
    },
    NATIVE_PUBLIC_PREFIX + "/auth": "static",
}
_PROBLEM_EVENTS = {
    "session_capacity": "quota",
    "turn_limit": "quota",
    "session_store_unavailable": "redis_health",
}


def problem(status, code, retry_after=2):
    mark_event(_PROBLEM_EVENTS.get(code))
    return WebsiteResponse(
        public_reply("error", {"error": {"code": code}}),
        status=status,
        headers={"Cache-Control": "no-store", "Retry-After": str(retry_after)},
    )


def _headers(raw):
    headers = {}
    duplicate = False
    for name, value in raw:
        if name in headers and name in {
            b"origin",
            b"host",
            b"authorization",
            b"content-length",
            b"content-type",
            b"x-search-turn",
        }:
            duplicate = True
        headers[name] = value.decode("latin-1")
    return headers, duplicate


def _post_status(headers):
    length = headers.get(b"content-length", "")
    if (
        headers.get(b"content-type", "").split(";", 1)[0] != "application/json"
        or b"content-encoding" in headers
    ):
        return 415, "json_required"
    if not length.isascii() or not length.isdecimal() or len(length) > 5:
        return 411, "length_required"
    if int(length) > 4096:
        return 413, "body_limit"
    return None


def _empty_status(headers):
    length = headers.get(b"content-length", "")
    if b"content-length" in headers and (
        not length.isascii()
        or not length.isdecimal()
        or len(length) > 5
        or int(length) != 0
    ):
        return 400, "invalid_request"
    return None


def _boundary_problem(status, code):
    return JsonResponse(
        public_reply("error", {"error": {"code": code}}),
        status=status,
        headers={"Cache-Control": "no-store", "Retry-After": "2"},
    )


def _boundary_error(status, code):
    return asgi_response(_boundary_problem(status, code))


def _internal_error(scope):
    del scope
    return _boundary_problem(503, "unavailable")


class WebBoundary:
    def __init__(self, app, settings, identity):
        origin = settings.origin
        native_public_origin = settings.native_public_origin
        self.app, self.origin, self.identity = app, origin, identity
        self.public_origin = native_public_origin
        self.public_only = settings.access_mode == "public"
        self.private_identity = (
            identity if native_public_origin is None else EdgeIdentity()
        )
        self.operator_available = (
            settings.access_mode == "private"
            and not self.private_identity.required
        )
        self.key_file = settings.key_file
        self.pseudonyms = SourcePseudonyms()
        self.audit = RequestAudit(
            self._dispatch, _ROUTE_CLASSES, _internal_error
        )

    async def __call__(self, scope, receive, send):
        await self.audit(scope, receive, send)

    def _adopt_ingress_id(self, scope):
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

    def _admit(self, scope, headers, duplicate, origin, identity):
        if scope["path"] == "/trace-policy.json":
            if duplicate or scope.get("query_string"):
                return 400, "invalid_request"
            if headers.get(b"origin") not in {None, origin}:
                return 403, "origin_denied"
            scope.setdefault("state", {})["public_entry"] = (
                self.public_only or identity.required
            )
        elif scope["path"].startswith("/api/"):
            if duplicate or scope.get("query_string"):
                return 400, "invalid_request"
            # Same-origin browser GET requests may omit Origin. Only these
            # read-only endpoints accept its absence.
            access_check = scope["method"] == "GET" and scope["path"] in {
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
            state["public_entry"] = self.public_only or identity.required
            state["owner"] = access.principal.owner
            state["edge_identity"] = identity
        return None

    async def _public(self, scope, receive, send, headers, duplicate):
        if self.public_origin is None or not scope["path"].startswith(
            NATIVE_PUBLIC_PREFIX + "/"
        ):
            response = _boundary_error(426, "public_entry_contract_changed")
        elif duplicate or scope.get("query_string"):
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

    async def _public_authenticated(self, scope, receive, send, headers):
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

    async def _dispatch(self, scope, receive, send):
        if scope["type"] != "http":
            try:
                return await self.app(scope, receive, send)
            finally:
                if scope["type"] == "lifespan":
                    self.pseudonyms.clear()
        headers, duplicate = _headers(scope["headers"])
        if scope["path"].startswith(NATIVE_PUBLIC_ROOT):
            if self.public_origin is not None:
                self._adopt_ingress_id(scope)
            return await self._public(scope, receive, send, headers, duplicate)
        if self.public_origin is None:
            self._adopt_ingress_id(scope)
        scope = self._operator_scope(scope)
        rejection = self._admit(
            scope, headers, duplicate, self.origin, self.private_identity
        )
        if rejection is not None:
            return await _boundary_error(*rejection)(scope, receive, send)
        return await self._serve(scope, receive, send, headers)

    def _operator_scope(self, scope):
        # This direct container route is outside either ingress's proxy paths.
        path = scope["path"].removeprefix(OPERATOR_PREFIX)
        if (
            self.operator_available
            and path != scope["path"]
            and path in {"/api/session", "/api/turn", "/api/overview"}
        ):
            return {
                **scope,
                "path": path,
                "state": {**scope.get("state", {}), "operator": True},
            }
        return scope

    async def _serve(self, scope, receive, send, headers):
        async def reject(status, code):
            await _boundary_error(status, code)(scope, receive, send)

        scope.setdefault("state", {})["key_file"] = self.key_file
        has_body = scope["method"] in {"POST", "PATCH"}
        length = headers.get(b"content-length", "")
        rejection = (
            _post_status(headers) if has_body else _empty_status(headers)
        )
        if rejection is not None:
            return await reject(*rejection)

        try:
            body = await bounded_body(
                receive, limit=4096 if has_body else 0, timeout=5
            )
            if has_body:
                if len(body) != int(length):
                    raise ValueError("length mismatch")
                strict_json(body)
        except (ValueError, UnicodeError, RecursionError, TimeoutError):
            return await reject(400, "invalid_request")
        if scope["path"] not in _WEB_ROUTES:
            return await reject(404, "not_found")
        await self._forward(scope, receive, send, body)
        return None

    async def _forward(self, scope, receive, send, body):
        async def secure_send(message):
            if message["type"] == "http.response.start":
                message["headers"] += [
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (
                        b"content-security-policy",
                        (
                            b"default-src 'self'; script-src 'self'; "
                            b"style-src 'self' 'unsafe-inline'; img-src "
                            b"'self'; connect-src 'self'; object-src 'none'; "
                            b"base-uri 'none'; frame-ancestors 'none'; "
                            b"form-action 'self'"
                        ),
                    ),
                    (
                        b"permissions-policy",
                        b"geolocation=(), camera=(), microphone=()",
                    ),
                ]
            await send(message)

        await self.app(scope, replay_body(body, receive), secure_send)


class WebsiteView(APIView):
    public_reply: ClassVar[dict[str, str]] = {}

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(
            request, response, *args, **kwargs
        )
        state = request.scope["state"]
        if state.get("operator"):
            if (
                isinstance(response, Response)
                and response.data is not None
                and "result" in response.data
            ):
                result = response.data["result"].copy()
                result.pop("notice_details", None)
                response.data = {**response.data, "result": result}
            return response
        if isinstance(response, Response) and response.data is not None:
            shape = self._response_shape(request, response)
            if shape == "turn":
                response.data = browser_turn(response.data, state["key_file"])
            else:
                response.data = public_reply(shape, response.data)
        filter_headers(response.headers)
        return response

    def _response_shape(self, request, response):
        if response.status_code >= 400:
            return "error"
        shape = self.public_reply.get(request.method)
        if shape == "sessionStatus" and "result" in response.data:
            return "turn"
        if shape == "sessionStatus" and "version" in response.data:
            return "committed"
        return shape

    def handle_exception(self, error):
        if isinstance(error, SessionError):
            return problem(error.status, error.code)
        if isinstance(error, ValidationError):
            return problem(422, "invalid_request")
        if isinstance(error, MethodNotAllowed):
            return problem(405, "method_not_allowed")
        raise error


def _token(request):
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer ") or len(auth) != 50:
        raise SessionError(401, "session_required")
    return auth[7:]


def _attempt(header):
    match = TURN_ATTEMPT.fullmatch(header)
    if match is None:
        raise SessionError(422, "invalid_request")
    return int(match[2]), match[3], bool(match[1])


def _lookup_attempts(header):
    parts = header.split(",", MAX_LOOKUP_ATTEMPTS)
    if len(parts) > MAX_LOOKUP_ATTEMPTS:
        raise SessionError(422, "invalid_request")
    version, first, protected = _attempt(parts[0])
    if len(parts) == 1:
        return version, (first,)
    candidates = [_attempt(part) for part in parts[1:]]
    if protected or any(
        other != version or fenced for other, _, fenced in candidates
    ):
        raise SessionError(422, "invalid_request")
    return version, (first, *(attempt for _, attempt, _ in candidates))


def _record_turn(
    response,
    session,
    sessions,
    attempt,
    revision,
    payload,
    catalog_record_id,
    *,
    operator,
):
    if response.status_code != 200:
        return
    result = response.data["result"]
    if (
        isinstance(payload, UserTurn)
        and payload.version == 0
        and result["status"] == "rejected"
        and result["reason"] == "off_topic"
    ):
        result["search_anyway"] = sessions.search_anyway_token(
            session, payload.query
        )
    _turn_metadata(response, session, sessions, revision, operator=operator)
    response.data["interaction"] = interaction_proofs(session, result)
    session.last_attempt = attempt[1] if attempt is not None else None
    session.last_turn = (
        CommittedTurn(
            revision=revision,
            result=result,
            context_used=response.data["context_used"],
            catalog_record_id=catalog_record_id,
        )
        if attempt is not None
        else None
    )


def _event_result(event, response):
    if event is None:
        return
    event.http_status = response.status_code
    if response.status_code == 200:
        event.turn_version = response.data["version"]
    elif event.status != "unavailable":
        event.status = "error"
        event.reason = response.data["error"]["code"]


def _admission_keys(request, session, sessions):
    # Both backends use the ordinary store's keying for verified requests.
    state = request.scope["state"]
    return {
        "client": sessions.client_key(session, owner=state["owner"]),
        "network": sessions.network_key(state["access"].network),
    }


async def _turn(
    payload,
    request,
    upstream,
    sessions,
    admission,
    slots,
    trace,
    revision,
    event,
):
    header = request.headers.get("X-Search-Turn")
    attempt = _attempt(header) if header is not None else None
    if attempt is not None and attempt[0] != payload.version:
        return problem(422, "invalid_request")
    context = {"reference_time": utc_now(), "timezone": payload.timezone}
    try:
        normalize_context(context)
    except ValueError:
        return problem(422, "invalid_timezone")
    network = request.scope["state"]["access"].network
    try:
        async with slots.claim(public=network is not None):
            async with sessions.turn(
                _token(request),
                payload.version,
                request.scope["state"]["owner"],
                attempt=attempt[1] if attempt is not None else None,
                protect_attempt=attempt is not None and attempt[2],
            ) as session:
                if event is not None:
                    event.session_id = sessions.event_session_id(session)
                turn = _upstream_turn(payload, session, sessions, context)
                if event is not None:
                    event.scope_override = getattr(
                        turn, "scope_override", False
                    )
                response, catalog_record_id = await admitted_turn(
                    turn,
                    session,
                    upstream,
                    trace,
                    context,
                    problem,
                    score_session=sessions.score_session(session),
                    event=event,
                    **_admission_keys(request, session, admission),
                )
                _record_turn(
                    response,
                    session,
                    sessions,
                    attempt,
                    revision,
                    payload,
                    catalog_record_id,
                    operator=request.scope["state"].get("operator", False),
                )
            return response
    except Busy:
        return problem(429, "busy")


async def _observe_website_turn(
    request, upstream, sessions, admission, slots, trace, revision, events
):
    payload = _user_turn(request.data)
    with observe_turn(
        events,
        request.scope["state"]["request_id"],
        request.data.get("query"),
        require_session=True,
    ) as event:
        try:
            response = await _turn(
                payload,
                request,
                upstream,
                sessions,
                admission,
                slots,
                trace,
                revision,
                event,
            )
        except SessionError as error:
            response = problem(error.status, error.code)
        _event_result(event, response)
        return response


def _lifecycle(stores, sink, limits, events):
    @asynccontextmanager
    async def lifespan(_app):
        async def reap():
            while True:
                await asyncio.sleep(30)
                for sessions in stores:
                    sessions.reap()

        try:
            sink.start()
        except Exception:  # noqa: BLE001
            # An optional trace sink failure must allow app startup.
            pass
        task = asyncio.create_task(reap())
        try:
            with events.running() if events is not None else nullcontext():
                yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            for sessions in stores:
                await sessions.close()
            try:
                sink.close(limits.shutdown_seconds)
            except Exception:  # noqa: BLE001
                # Trace cleanup must allow the remaining shutdown steps.
                pass

    return lifespan


async def _can_replay(reply, upstream):
    try:
        ids = reply.dataset_ids()
        return not ids or await upstream.eligible(ids)
    except (KeyError, TypeError, ValueError, UpstreamError):
        return False


async def _session_status(request, sessions, trace, upstream):
    token, owner = _token(request), request.scope["state"]["owner"]
    header = request.headers.get("X-Search-Turn")
    if header is None:
        session = await sessions.read(token, owner)
        return Response({"trace": trace.status(session)})
    version, attempts = _lookup_attempts(header)
    session, status, reply = await sessions.reconcile(
        token, owner, version, attempts
    )
    if status == "not_admitted":
        return Response(
            status=204, headers={"X-Search-Turn-Status": "not_admitted"}
        )
    if status == "failed":
        return Response({"status": status, "trace": trace.status(session)})
    if reply is None or not await _can_replay(reply, upstream):
        return Response({"status": "committed", "version": session.version})
    response = Response(
        {
            "version": session.version,
            "result": reply.result,
            "context_used": reply.context_used,
            "trace": trace.status(session),
            "interaction": interaction_proofs(session, reply.result),
        }
    )
    return _turn_metadata(
        response,
        session,
        sessions,
        reply.revision,
        operator=request.scope["state"].get("operator", False),
    )


async def _reset_session(request, sessions, trace):
    token, owner = _token(request), request.scope["state"]["owner"]
    value = await sessions.clear(token, owner, trace.withdraw)
    return Response({"status": "cleared", "trace": value})


def _access_version(request):
    # The public ingress removes browser-supplied X-Depositar headers.
    if request.headers.get("Accept") == "application/json; depositar-access=3":
        return "3"
    return request.headers.get("X-Depositar-Access-Version")


async def _capture_session(sessions, captured, access: AccessIdentity, trace):
    network, owner = access.network, access.principal.owner
    if network is None or trace.unavailable_reason(sessions, public=True):
        return None, "unavailable"
    try:
        token, session = await captured.open(
            owner, network=network, capture=True, consented_at=utc_now()
        )
    except SessionError as error:
        return None, (
            "session_limit"
            if error.code == "session_capacity"
            else "unavailable"
        )
    except Exception:  # noqa: BLE001
        # Any capture-session failure returns a fixed unavailable status.
        return None, "unavailable"

    admitted = False
    try:
        limit = trace.reserve(session)
        if limit is not None:
            return None, limit
        admitted = await sessions.claim_trace_slot(network)
        if not admitted:
            return None, "visitor_limit"
        return (token, session), None
    except SessionError as error:
        if error.code == "session_store_unavailable":
            raise
        mark_event("redis_health")
        return None, "unavailable"
    finally:
        if not admitted:
            # The provisional token was never returned and has no turns.
            trace.release_reservation(session)
            captured.delete(token, owner)


def _session_open_error(request, error, trace, capture_limit):
    response = problem(error.status, error.code)
    if capture_limit is not None:
        response.data["trace"] = trace.status(start_limit=capture_limit)
    if error.code == "session_capacity":
        # Nothing was created: the entrance can refund its creation quota.
        proof = _refund_proof(request)
        if proof is not None:
            response[QUOTA_REFUND] = proof
    return response


def _capture_problem(choice, settings, *, public):
    if not choice.capture:
        return None
    if not public and settings.trace_root is None:
        return problem(503, "capture_unavailable")
    if choice.notice_version != NOTICE_VERSION:
        return problem(422, "invalid_request")
    return None


def _session_view(sessions, captured, backend, trace, settings, upstream):
    class SessionView(WebsiteView):
        http_method_names: ClassVar[list[str]] = [
            "get",
            "post",
            "patch",
            "delete",
        ]
        public_reply: ClassVar[dict[str, str]] = {
            "GET": "sessionStatus",
            "POST": "session",
            "PATCH": "sessionStatus",
            "DELETE": "sessionStatus",
        }

        async def get(self, request):
            return await _session_status(
                request, backend(request), trace, upstream
            )

        async def post(self, request):
            choice = CaptureChoice.model_validate(request.data)
            public = request.scope["state"]["public_entry"]
            capture_error = _capture_problem(choice, settings, public=public)
            if capture_error is not None:
                return capture_error
            access = request.scope["state"]["access"]
            store = captured if choice.capture else sessions
            capture_limit = None
            try:
                if choice.capture and public:
                    opened, capture_limit = await _capture_session(
                        sessions, captured, access, trace
                    )
                    if opened is None:
                        store = sessions
                        opened = await sessions.open(
                            access.principal.owner, network=access.network
                        )
                else:
                    opened = await store.open(
                        access.principal.owner,
                        network=access.network,
                        capture=choice.capture,
                        consented_at=utc_now(),
                    )
            except SessionError as error:
                return _session_open_error(
                    request, error, trace, capture_limit
                )
            token, session = opened
            reply = {
                "token": token,
                "version": 0,
                "expires_in": store.ttl,
                "max_turns": store.max_turns,
                "trace": trace.status(session, start_limit=capture_limit),
            }
            if request.scope["state"].get("operator"):
                reply["revision"] = settings.revision
            return Response(reply)

        async def patch(self, request):
            WithdrawChoice.model_validate(request.data)
            session = await backend(request).read(
                _token(request), request.scope["state"]["owner"]
            )
            return Response({"trace": trace.withdraw(session)})

        async def delete(self, request):
            return await _reset_session(request, backend(request), trace)

    return SessionView


def _refund_proof(request):
    scope = request.scope
    return scope["state"]["edge_identity"].refund_proof(scope["headers"])


# Overviews wait briefly in a fair line with one place per owner and per
# source network, so one network cannot keep the only overview running. The
# wait and the overview call together stay within the proxies' timeouts.
OVERVIEW_WAITING = 4
OVERVIEW_WAIT_SECONDS = 15


def _session_store(settings):
    host = settings.session_redis_host
    password = settings.session_redis_password_file
    if host is None and password is None:
        return Sessions()
    if not host or password is None or settings.access_mode != "private":
        raise ValueError("invalid private session store configuration")
    from .redis_sessions import RedisSessions

    return RedisSessions(
        host,
        read_secret(password),
        trace_allowance_key=allowance_key(settings.notice_root),
    )


def _trace_policy_view(sessions, trace):
    class TracePolicyView(WebsiteView):
        http_method_names: ClassVar[list[str]] = ["get"]
        public_reply: ClassVar[dict[str, str]] = {"GET": "tracePolicy"}

        async def get(self, request):
            return Response(
                trace.policy(
                    sessions,
                    replay_consent=True,
                    public=request.scope["state"]["public_entry"],
                )
            )

    return TracePolicyView


def _capture_store(settings, sessions):
    # Trace withdrawal fences an in-process writer. Ordinary sessions keep
    # their configured backend and its admission rules.
    if settings.trace_root is not None and (
        settings.session_redis_host is not None
        or sessions.has_persistent_trace_allowances
    ):
        return Sessions(capacity=settings.trace_limits.max_sessions)
    return sessions


def create_app(settings=None, upstream=None, sessions=None, trace_sink=None):
    settings = settings or WebSettings.from_environment()
    identity = EdgeIdentity(settings.edge_secret_file)
    upstream = upstream or Upstream(settings)
    sessions = sessions or _session_store(settings)
    captured = _capture_store(settings, sessions)
    stores = (sessions,) if captured is sessions else (captured, sessions)

    def backend(request):
        if captured is not sessions and _token(request) in captured.items:
            return captured
        return sessions

    slots = Slots(UPSTREAM_TURNS, private_reserve=1)
    # Overviews share the API answer runner and stay one per session turn.
    overview_line = FairQueue(
        1,
        waiting=OVERVIEW_WAITING,
        private_reserve=1,
        wait_seconds=OVERVIEW_WAIT_SECONDS,
        observe=mark_event,
    )
    sink = trace_sink or TraceSink(settings.trace_root, settings.trace_limits)
    trace = SearchTrace(settings, sink)
    events = configured_events("bff")
    interaction_request = TypeAdapter(BrowserInteraction)

    class HealthView(WebsiteView):
        http_method_names: ClassVar[list[str]] = ["get"]
        public_reply: ClassVar[dict[str, str]] = {"GET": "health"}

        async def get(self, request):
            await sessions.check()
            return Response({"status": "ok"})

    class AccessView(WebsiteView):
        http_method_names: ClassVar[list[str]] = ["get"]
        public_reply: ClassVar[dict[str, str]] = {"GET": "access"}

        async def get(self, request):
            version = _access_version(request)
            access = request.scope["state"]["access"]
            notice = await asyncio.to_thread(
                public_notice,
                settings.notice_root,
                projected_root=settings.projected_notice_root,
            )
            return Response(
                {
                    **access.payload(legacy=version not in {"2", "3"}),
                    **({"site_notice": notice} if notice is not None else {}),
                    "trace_policy": trace.policy(
                        sessions,
                        replay_consent=version == "3",
                        public=request.scope["state"]["public_entry"],
                    ),
                }
            )

    class OverviewView(WebsiteView):
        http_method_names: ClassVar[list[str]] = ["post"]
        public_reply: ClassVar[dict[str, str]] = {"POST": "overview"}

        async def post(self, request):
            payload = UserOverview.model_validate(request.data)
            store = backend(request)
            async with store.overview(
                _token(request),
                request.scope["state"]["owner"],
                payload.version,
            ) as session:
                return await admitted_overview(
                    session,
                    payload.version,
                    upstream,
                    overview_line,
                    problem,
                    trace=trace,
                    locale=payload.locale,
                    **_admission_keys(request, session, sessions),
                )

    class TurnView(WebsiteView):
        http_method_names: ClassVar[list[str]] = ["post"]
        public_reply: ClassVar[dict[str, str]] = {"POST": "turn"}

        async def post(self, request):
            response = await _observe_website_turn(
                request,
                upstream,
                backend(request),
                sessions,
                slots,
                trace,
                settings.revision,
                events,
            )
            # The API never admitted a busy turn, so the entrance may
            # release the quota it counted for this request.
            if response.data.get("error") == {"code": "busy"}:
                proof = _refund_proof(request)
                if proof is not None:
                    response[QUOTA_REFUND] = proof
            return response

    class InteractionView(WebsiteView):
        http_method_names: ClassVar[list[str]] = ["post"]

        async def post(self, request):
            payload = interaction_request.validate_python(request.data)
            store = backend(request)
            state = request.scope["state"]
            await record_interaction(
                events,
                store,
                _token(request),
                state["owner"],
                payload,
                state["request_id"],
            )
            return Response(status=204)

    return WebBoundary(
        application(
            [
                path("healthz", HealthView.as_view()),
                path("api/access", AccessView.as_view()),
                path(
                    "trace-policy.json",
                    _trace_policy_view(sessions, trace).as_view(),
                ),
                path(
                    "api/session",
                    _session_view(
                        sessions,
                        captured,
                        backend,
                        trace,
                        settings,
                        upstream,
                    ).as_view(),
                ),
                path("api/turn", TurnView.as_view()),
                path("api/overview", OverviewView.as_view()),
                path("api/interactions", InteractionView.as_view()),
            ],
            lifespan=_lifecycle(stores, sink, settings.trace_limits, events),
            failure_response=_internal_error,
        ),
        settings,
        identity,
    )
