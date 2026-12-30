"""Tell the page what became of a search or of one turn.

A page that lost the connection, or was loaded again, asks for both.
"""

import json
import re
from collections.abc import Mapping
from typing import NamedTuple

from rest_framework.request import Request
from rest_framework.response import Response

from depositarai.api.conversation.wire.condition_edits import (
    MAX_CONDITION_YEAR,
    MIN_CONDITION_YEAR,
)
from depositarai.conditions.predicates import MAX_GROUP_VALUES
from depositarai.conditions.query import FORMATS
from depositarai.http_server.body import TURN_HEADER
from depositarai.trace.contract import WithdrawChoice

from .boundary import WebsiteResponse
from .interactions import interaction_proofs
from .public_reply import TURN_STATUS_HEADER
from .sessions import ExtendChoice, SavedReply, Session, SessionError, Sessions
from .trace import SearchTrace
from .upstream import Upstream, UpstreamError

TURN_ATTEMPT = re.compile(r"(v2:)?(0|[1-9][0-9]{0,2}):([0-9a-f]{32})")
MAX_LOOKUP_ATTEMPTS = 4
# The website server commit. The search API reports its own revision.
WEBSITE_REVISION_HEADER = "X-BFF-Revision"
CONDITION_EDITOR = "X-Search-Condition-Editor"


def _condition_editor(session: Session, sessions: Sessions):
    return {
        "ids": sessions.condition_ids(session),
        "formats": list(FORMATS),
        "max_formats": MAX_GROUP_VALUES,
        "max_catalog_values": MAX_GROUP_VALUES,
        "min_year": MIN_CONDITION_YEAR,
        "max_year": MAX_CONDITION_YEAR,
    }


def add_turn_metadata(
    response: WebsiteResponse,
    session: Session,
    sessions: Sessions,
    revision: str,
    *,
    operator: bool,
):
    response[WEBSITE_REVISION_HEADER] = revision
    if session.history:
        response.data["search_versions"] = [
            saved.version for saved in session.history
        ]
    if session.state.has_search:
        tools = _condition_editor(session, sessions)
        if operator:
            response[CONDITION_EDITOR] = json.dumps(
                tools, separators=(",", ":")
            )
        else:
            response.data["condition_editor"] = tools
    return response


def session_token(request: Request):
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer ") or len(auth) != 50:
        raise SessionError(401, "session_required")
    return auth[7:]


class TurnAttempt(NamedTuple):
    version: int
    identifier: str
    protected: bool  # The server never runs it a second time.


def read_attempt(header: str):
    match = TURN_ATTEMPT.fullmatch(header)
    if match is None:
        raise SessionError(422, "invalid_request")
    return TurnAttempt(int(match[2]), match[3], bool(match[1]))


def _lookup_attempts(header: str):
    parts = header.split(",", MAX_LOOKUP_ATTEMPTS)
    if len(parts) > MAX_LOOKUP_ATTEMPTS:
        raise SessionError(422, "invalid_request")
    attempts = [read_attempt(part) for part in parts]
    version = attempts[0].version
    if len(attempts) > 1 and any(
        attempt.protected or attempt.version != version for attempt in attempts
    ):
        raise SessionError(422, "invalid_request")
    return version, tuple(attempt.identifier for attempt in attempts)


def needs_same_catalog(result: Mapping[str, object]):
    """Whether a saved reply is true only for the catalog that it is from.

    A count page can include matches beyond the visible cards. An agent can
    have searched the catalog, and its reply doesn't say so.
    """
    search = result.get("search")
    return (
        result.get("catalog_count") is True
        or result.get("reason") == "agent_answer"
        or (
            isinstance(search, dict)
            and search.get("ranking") == "catalog-selection"
            and bool(result.get("followup_notice"))
        )
    )


async def _can_replay(reply: SavedReply, upstream: Upstream):
    try:
        if needs_same_catalog(reply.result):
            if reply.count_snapshot is None:
                return False
            if (snapshot := await upstream.catalog_snapshot()) is None:
                raise UpstreamError
            return reply.count_snapshot == snapshot
        ids = reply.dataset_ids()
        return not ids or await upstream.eligible(ids)
    except UpstreamError:
        # The reply is still here, but nobody can check it now. The page asks
        # again while the site is busy, and gives up a reply that is gone.
        raise SessionError(429, "busy") from None
    except (KeyError, TypeError, ValueError):
        return False


async def _eligible_offers(reply: SavedReply, upstream: Upstream):
    search = reply.result.get("search")
    if not isinstance(search, dict) or not search.get("filter_suggestions"):
        return reply
    offers = []
    for offer in search["filter_suggestions"]:
        if (example := offer.get("example")) is not None:
            # Older saved examples have no ID. A slug cannot prove eligibility.
            if not (identifier := example.get("dataset_id")):
                continue
            try:
                if not await upstream.eligible([identifier]):
                    continue
            except UpstreamError:
                continue
        offers.append(offer)
    result = {
        **reply.result,
        "search": {**search, "filter_suggestions": offers},
    }
    return reply.model_copy(update={"result": result})


async def change_session(
    request: Request, sessions: Sessions, trace: SearchTrace
):
    if not isinstance(request.data, dict) or "extensions" not in request.data:
        WithdrawChoice.model_validate(request.data)
        session = await sessions.read(
            session_token(request), request.scope["state"]["owner"]
        )
        return Response({"trace": trace.withdraw(session)})
    choice = ExtendChoice.model_validate(request.data)
    session = await sessions.extend(
        session_token(request),
        request.scope["state"]["owner"],
        choice.extensions,
    )
    trace.extend_reservation(session)
    return Response(
        {
            "extension": {
                "extensions": session.extensions,
                "expires_in": session.remaining_seconds(sessions.clock()),
            },
        }
    )


def _resume(session: Session, sessions: Sessions):
    return {
        "extensions": session.extensions,
        "version": session.version,
        "expires_in": session.remaining_seconds(sessions.clock()),
        "max_turns": sessions.max_turns,
        "searches": [
            {"version": saved.version, "state": saved.state.model_dump()}
            for saved in session.history
        ],
    }


async def session_status(
    request: Request,
    sessions: Sessions,
    trace: SearchTrace,
    upstream: Upstream,
):
    token, owner = session_token(request), request.scope["state"]["owner"]
    header = request.headers.get(TURN_HEADER)
    if header is None:
        session = await sessions.read(token, owner)
        data = {"trace": trace.status(session)}
        if session.version:
            data["resume"] = _resume(session, sessions)
        return Response(data)
    version, attempts = _lookup_attempts(header)
    session, status, reply = await sessions.reconcile(
        token, owner, version, attempts
    )
    if status == "not_admitted":
        return Response(
            status=204, headers={TURN_STATUS_HEADER: "not_admitted"}
        )
    if status == "unknown":
        # The question arrived, but its help reply was read before.
        return Response(status=204)
    if status == "failed":
        return Response({"status": status, "trace": trace.status(session)})
    if status == "committed" and reply is not None:
        replayable = await _can_replay(reply, upstream)
        checked = (
            await _eligible_offers(reply, upstream) if replayable else None
        )
        # During the check the session can end, advance, or lose its reply.
        # Recheck across Redis workers. A lost or ineligible reply leaves
        # only the committed status and version.
        session, _, current = await sessions.reconcile(
            token, owner, version, attempts
        )
        reply = checked if current == reply else None
    if reply is None:
        return Response({"status": "committed", "version": session.version})
    response = WebsiteResponse(
        {
            "version": session.version,
            "result": reply.result,
            "context_used": reply.context_used,
            "trace": trace.status(session),
        }
    )
    if status == "help":
        response.data["result"]["state"] = session.state.model_dump()
    else:
        response.data["interaction"] = interaction_proofs(
            session, reply.result
        )
    return add_turn_metadata(
        response,
        session,
        sessions,
        reply.revision,
        operator=request.scope["state"].get("operator", False),
    )


def admission_keys(request: Request, session: Session, sessions: Sessions):
    # Both backends use the ordinary store's keying for verified requests.
    state = request.scope["state"]
    return {
        "client": sessions.client_key(session, owner=state["owner"]),
        "network": sessions.network_key(state["access"].network),
    }
