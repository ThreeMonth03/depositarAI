"""Ask an MCP server that knows only the revisions up to 2025-11-25.

They begin with a handshake, and the server can then count on a session. The
revision 2026-07-28 has neither. So this file, and the lines in mcp.py that
name it, can go as soon as no operator needs such a server any more.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .mcp import Answer, Server


REVISION = "2025-11-25"
_UNSUPPORTED = -32022
_NO_SUCH_METHOD = -32601
# With one of these, a newer server says that our request was wrong.
_NEWER = {-32020, -32021}
# Their addresses. Each request of 2026 could leave a session behind there.
OLD: set[str] = set()


def is_needed(answer: Answer, method: str):
    """Say whether a request of 2026 has met an older server."""
    status, error = answer.status, answer.reply.error
    if error and error.code == _NO_SUCH_METHOD:
        # Every newer server knows this method.
        return method == "server/discover"
    if not 400 <= status < 500 or status in {401, 403, 429}:
        return False
    if error and error.code == _UNSUPPORTED and isinstance(error.data, dict):
        known = error.data.get("supported") or []
        return any(str(revision) <= REVISION for revision in known)
    return not error or error.code not in _NEWER


def ask(
    server: Server,
    client: Mapping[str, str],
    method: str,
    params: Mapping[str, Any],
):
    """Return the answer, or nothing if this is no such server either.

    Each call has a session of its own. So no visitor gets what the server
    keeps for another one, and the server can't have forgotten it.
    """
    hello = {
        "protocolVersion": REVISION,
        "capabilities": {},
        "clientInfo": client,
    }
    # No number may come twice in a session, and the call has the 1.
    answer = server.post({}, "initialize", hello, 0)
    if answer.reply.result is None:
        OLD.discard(server.address)
        # A successful HTTP exchange without a matching handshake cannot
        # authorize a call in either revision.
        if answer.status == 200:
            return answer
        return None
    OLD.add(server.address)
    revision = answer.reply.result.get("protocolVersion", REVISION)
    headers = {"MCP-Protocol-Version": str(revision)}
    if session := answer.headers.get("mcp-session-id"):
        headers["Mcp-Session-Id"] = session
    try:
        notice = server.post(headers, "notifications/initialized")
        if not 200 <= notice.status < 300 or notice.reply.error:
            notice.reply.result = None
            return notice
        return server.post(headers, method, params)
    finally:
        if session:
            # Some servers would keep it for ever.
            with suppress(Exception):
                server.send("DELETE", headers)
