"""Ask a server of the Model Context Protocol (MCP) over HTTP.

This is the revision 2026-07-28, in which each request stands alone. A server
can only answer: we follow no redirect, log in nowhere, and fetch no address
that it names.
"""

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field, StrictInt

from depositarai.serialization import strict_json
from depositarai.transport.http import HTTPRequest, UrllibTransport

from . import mcp_2025

REVISION = "2026-07-28"
# The addresses that have given a result in this revision.
KNOWN: set[str] = set()
CLIENT = {"name": "depositarAI", "version": "1"}
_META = {
    "io.modelcontextprotocol/protocolVersion": REVISION,
    "io.modelcontextprotocol/clientInfo": CLIENT,
    "io.modelcontextprotocol/clientCapabilities": {},
}


class McpError(Exception):
    """Says why a server gave no result, sometimes in the words of the server.

    So it is for the operator, and never for the log of the site.
    """


class _Error(BaseModel):
    code: int
    message: str = ""
    data: Any = None


class _Reply(BaseModel):
    id: StrictInt | None = Field(default=None, exclude=True)
    result: dict[str, Any] | None = None
    error: _Error | None = None


@dataclass(frozen=True)
class Answer:
    status: int
    headers: dict[str, str]
    reply: _Reply


@dataclass(frozen=True)
class Server:
    address: str
    key: str = field(repr=False)
    # When all requests together have to be done, on time.monotonic().
    deadline: float
    max_bytes: int = 256 * 1024

    def ask(self, method: str, **params: Any) -> dict[str, Any]:
        """Return the result of a method.

        :raises McpError: if there is none.
        :raises TimeoutError: at the deadline.
        """
        call, old = method == "tools/call", None
        if call and self.address not in KNOWN | mcp_2025.OLD:
            self._find_revision()
        if self.address in mcp_2025.OLD:
            old = mcp_2025.ask(self, CLIENT, method, params)
        answer = old or self._ask(method, params)
        if mcp_2025.is_needed(answer, method) and not old:
            KNOWN.discard(self.address)
            if not call:
                answer = mcp_2025.ask(self, CLIENT, method, params) or answer
        result = answer.reply.result
        if result is None:
            raise McpError(_reason(answer))
        if result.get("resultType", "complete") != "complete":
            raise McpError("it asks a question back, which nobody can answer")
        return result

    def _find_revision(self):
        """Ask for something harmless before the first call.

        A server can do the work of a call and still answer with an error. If
        we then sent the call again in the older way, it would do it twice.
        """
        answer = self._ask("server/discover", {})
        if mcp_2025.is_needed(answer, "server/discover"):
            mcp_2025.ask(self, CLIENT, "ping", {})

    def _ask(self, method: str, params: Mapping[str, Any]):
        headers = {"MCP-Protocol-Version": REVISION, "Mcp-Method": method}
        if "name" in params:
            headers["Mcp-Name"] = params["name"]
        answer = self.post(headers, method, {**params, "_meta": _META})
        if answer.reply.result is not None:
            KNOWN.add(self.address)
        return answer

    def post(
        self,
        headers: Mapping[str, str],
        method: str,
        params: Mapping[str, Any] | None = None,
        number: int = 1,
    ) -> Answer:
        """Send a message. One without params is a notice."""
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message |= {"id": number, "params": params}
        body = json.dumps(message, allow_nan=False).encode()
        expected = number if params is not None else None
        return self.send("POST", headers, body, expected_id=expected)

    def send(
        self,
        verb: str,
        headers: Mapping[str, str],
        body: bytes | None = None,
        *,
        expected_id: int | None = None,
    ) -> Answer:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            **headers,
        }
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("MCP deadline exceeded")
        try:
            response = UrllibTransport().send(
                HTTPRequest(verb, self.address, tuple(headers.items()), body),
                timeout=remaining,
                max_bytes=self.max_bytes,
            )
        except TimeoutError:
            raise
        except OSError:
            raise McpError(
                f"no answer, or one with more than {self.max_bytes // 1024} KB"
            ) from None
        reply = _find_reply(response.body, expected_id)
        # JSON writes some characters of a key in another way.
        key = json.dumps(self.key)[1:-1]
        if key and key in json.dumps(reply.model_dump()):
            raise McpError("its reply contains the key, so nobody gets it")
        if response.status != 200:
            reply.result = None
        names = {name.lower(): value for name, value in response.headers}
        return Answer(response.status, names, reply)


def _find_reply(body: bytes, expected_id: int | None):
    """Return the reply. In a stream of events, others can stand before it."""
    lines = body.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    events = [
        b"\n".join(
            line.removeprefix(b"data:")
            for line in event.split(b"\n")
            if line.startswith(b"data:")
        )
        for event in lines.split(b"\n\n")
    ]
    for text in (body, *events):
        try:
            reply = _Reply.model_validate(strict_json(text))
        except (ValueError, RecursionError):
            continue
        if expected_id is None:
            # A notice can be refused, but never receives a result.
            if reply.error:
                reply.result = None
                return reply
        elif reply.id == expected_id and (
            reply.result is not None or reply.error
        ):
            return reply
    return _Reply()


def _reason(answer: Answer):
    error, status = answer.reply.error, answer.status
    if error:
        return f"it says: {error.code} {error.message!r}"
    if status in {401, 403}:
        return f"it refuses the key, or wants one (HTTP {status})"
    if 300 <= status < 400:
        return (
            f"it sends us to another address (HTTP {status}). Often there is "
            "one / too much or too few at the end"
        )
    return f"it is no MCP server, or it fails (HTTP {status})"
