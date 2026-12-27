"""Ask a server of the Model Context Protocol (MCP) over HTTP.

This is the revision 2026-07-28, in which each request stands alone. A server
can only answer: we follow no redirect, log in nowhere, and fetch no address
that it names.
"""

import json
import time
from codecs import BOM_UTF8
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field

from depositarai.serialization import strict_json
from depositarai.transport.http import (
    HTTPRequest,
    ResponseLengthError,
    UrllibTransport,
)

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


McpFailure = Literal["unreachable", "refused", "wrong_input", "failed"]


class McpError(Exception):
    """Says why a server gave no result, sometimes in the words of the server.

    So it is for the operator, and never for the log of the site.
    """

    def __init__(self, message: str, failure: McpFailure = "failed"):
        super().__init__(message)
        self.failure: McpFailure = failure


class _Error(BaseModel):
    code: int
    message: str = ""
    data: Any = None


class _Reply(BaseModel):
    id: Any = Field(default=None, exclude=True)
    result: dict[str, Any] | None = None
    error: _Error | None = None


@dataclass(frozen=True)
class Answer:
    status: int
    headers: dict[str, str]
    reply: _Reply

    @property
    def complete(self) -> bool:
        result = self.reply.result
        return (
            result is not None
            and result.get("resultType", "complete") == "complete"
        )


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
        call = method == "tools/call"
        if call and self.address not in KNOWN | mcp_2025.OLD:
            self._find_revision()
        if self.address in mcp_2025.OLD:
            old = mcp_2025.ask(self, CLIENT, method, params)
            if old is not None:
                return _result(old)
        answer = self._ask(method, params)
        if mcp_2025.is_needed(answer, method):
            KNOWN.discard(self.address)
            if not call:
                return _result(
                    mcp_2025.ask(self, CLIENT, method, params) or answer
                )
        return self._accept(answer)

    def _find_revision(self):
        """Ask for something harmless before the first call.

        A server can do the work of a call and still answer with an error. If
        we then sent the call again in the older way, it would do it twice.
        """
        answer = self._ask("server/discover", {})
        if mcp_2025.is_needed(answer, "server/discover"):
            _result(mcp_2025.ask(self, CLIENT, "ping", {}) or answer)
        else:
            self._accept(answer)

    def _accept(self, answer: Answer):
        result = _result(answer)
        KNOWN.add(self.address)
        return result

    def _ask(self, method: str, params: Mapping[str, Any]):
        headers = {"MCP-Protocol-Version": REVISION, "Mcp-Method": method}
        if "name" in params:
            headers["Mcp-Name"] = params["name"]
        return self.post(headers, method, {**params, "_meta": _META})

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
        stream = _EventStream(expected_id)
        try:
            response = UrllibTransport().send(
                HTTPRequest(
                    verb,
                    self.address,
                    tuple(headers.items()),
                    body,
                    event_stream_done=stream.done,
                ),
                timeout=remaining,
                max_bytes=self.max_bytes,
            )
        except TimeoutError:
            raise
        except ResponseLengthError:
            raise McpError(
                f"invalid length or more than {self.max_bytes // 1024} KB"
            ) from None
        except OSError:
            raise McpError(
                "no answer, or one with more than "
                f"{self.max_bytes // 1024} KB",
                "unreachable",
            ) from None
        reply = stream.reply or _find_reply(
            response.body, expected_id, refused=response.status >= 400
        )
        # JSON writes some characters of a key in another way.
        key = json.dumps(self.key)[1:-1]
        if key and key in json.dumps(reply.model_dump()):
            raise McpError("its reply contains the key, so nobody gets it")
        if response.status != 200 or reply.error:
            reply.result = None
        names = {name.lower(): value for name, value in response.headers}
        return Answer(response.status, names, reply)


class _EventStream:
    """Check each complete SSE event once, even across split line endings."""

    def __init__(self, expected_id: int | None):
        self.expected_id = expected_id
        self.reply: _Reply | None = None
        self.event = bytearray()
        self.line_start = 0
        self.after_cr = False
        self.first = True

    def done(self, part: bytes):
        for byte in part:
            skip = self.after_cr and byte == 10
            self.after_cr = byte == 13
            if skip:
                continue
            if byte not in (10, 13):
                self.event.append(byte)
                continue
            if self.line_start == len(self.event):
                reply = _find_reply(
                    bytes(self.event), self.expected_id, first=self.first
                )
                self.first = False
                if reply.result is not None or reply.error:
                    self.reply = reply
                    return True
                self.event.clear()
            else:
                self.event.append(10)
            self.line_start = len(self.event)
        return False


def _find_reply(
    body: bytes,
    expected_id: int | None,
    *,
    first: bool = True,
    refused: bool = False,
):
    """Return the reply. In a stream of events, others can stand before it."""
    if first:
        body = body.removeprefix(BOM_UTF8)
    lines = body.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    events = [
        b"\n".join(
            line.removeprefix(b"data:")
            for line in event.split(b"\n")
            if line.startswith(b"data:")
        )
        for event in lines.split(b"\n\n")
    ]
    unmatched = _Reply()
    for text in (body, *events):
        try:
            reply = _Reply.model_validate(strict_json(text))
        except (ValueError, RecursionError):
            continue
        numbered = type(reply.id) is int
        # The recorded 2025 server uses this sentinel for an HTTP refusal.
        server_error = refused and text is body and reply.id == "server-error"
        if reply.error and (
            expected_id is None or reply.id is None or server_error
        ):
            # A server that can't read a request refuses it without its
            # number, and a notice has none.
            reply.result = None
            return reply
        if (
            numbered
            and reply.id == expected_id
            and (reply.result is not None or reply.error)
        ):
            return reply
        if reply.error:
            # A foreign error carries no reason for this request and is
            # no evidence that the server needs an older protocol.
            unmatched = _Reply(id=reply.id)
    return unmatched


def _result(answer: Answer) -> dict[str, Any]:
    result = answer.reply.result
    if result is None:
        reason = _reason(answer)
        if answer.reply.error and answer.reply.error.code == -32602:
            raise McpError(reason, "wrong_input")
        if answer.reply.error and answer.reply.error.code == -32603:
            raise McpError(reason)
        if answer.status in {401, 403, 429} or answer.reply.error:
            raise McpError(reason, "refused")
        raise McpError(reason)
    if not answer.complete:
        raise McpError("it asks a question back, which nobody can answer")
    return result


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
