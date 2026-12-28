"""Check and bound a raw request before Django buffers its body."""

import asyncio
import re
from collections.abc import Iterable, Mapping

from asgiref.typing import ASGIReceiveCallable, ASGIReceiveEvent

from depositarai.serialization import strict_json

TURN_HEADER = "X-Search-Turn"

# With two values, nobody could tell which one counts.
_SINGLE_HEADERS = frozenset(
    {
        b"authorization",
        b"content-length",
        b"content-type",
        b"host",
        b"origin",
        b"x-depositar-remaining-ms",
        TURN_HEADER.lower().encode("ascii"),
    }
)
_LENGTH = re.compile(r"0|[1-9][0-9]{0,7}")


# With 503, the time of the turn was over before the body was there.
_REASONS = {413: "body_limit", 503: "turn_deadline"}


class BodyError(ValueError):
    """A refused request body, with its HTTP status and reason for the log."""

    def __init__(self, status: int):
        super().__init__("Invalid request body")
        self.status = status
        self.reason = _REASONS.get(status, "invalid_body")


def request_headers(raw: Iterable[tuple[bytes, bytes]]):
    """Return headers by name and whether a name is ambiguous.

    ASGI servers send names in lower case, so any other name is refused too.
    """
    headers = {}
    ambiguous = False
    for name, value in raw:
        if name != name.lower() or (
            name in headers and name in _SINGLE_HEADERS
        ):
            ambiguous = True
        headers[name] = value.decode("latin-1")
    return headers, ambiguous


def _refused_status(headers: Mapping[bytes, str], limit: int):
    if not limit:
        length = headers.get(b"content-length", "0")
        return (
            400 if b"transfer-encoding" in headers or length != "0" else None
        )
    media_type = headers.get(b"content-type", "").split(";", 1)[0].lower()
    if media_type != "application/json" or b"content-encoding" in headers:
        return 415
    length = headers.get(b"content-length", "")
    if not _LENGTH.fullmatch(length):
        return 411
    return 413 if int(length) > limit else None


async def json_body(
    receive: ASGIReceiveCallable, headers: Mapping[bytes, str], *, limit: int
):
    """Read a JSON body of at most `limit` bytes. Zero allows no body.

    Raise BodyError for the first rule that the headers or bytes break.
    """
    if status := _refused_status(headers, limit):
        raise BodyError(status)
    try:
        body = await bounded_body(receive, limit=limit)
        if limit:
            if len(body) != int(headers[b"content-length"]):
                raise ValueError("Request body has another length")
            strict_json(body)
    except TimeoutError:
        raise BodyError(408) from None
    except (ValueError, RecursionError):
        raise BodyError(400) from None
    return body


def replay_body(
    body: bytes, receive: ASGIReceiveCallable
) -> ASGIReceiveCallable:
    """Replay validated bytes once, then forward original receive events."""
    consumed = False

    async def replay() -> ASGIReceiveEvent:
        nonlocal consumed
        if not consumed:
            consumed = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replay


def _body_chunk(message: ASGIReceiveEvent) -> tuple[bytes, bool]:
    if not isinstance(message, dict) or message.get("type") != "http.request":
        raise ValueError("Invalid request body stream")
    chunk = message.get("body", b"")
    more_body = message.get("more_body", False)
    if not isinstance(chunk, bytes) or not isinstance(more_body, bool):
        raise ValueError("Invalid request body stream")
    return chunk, more_body


async def bounded_body(
    receive: ASGIReceiveCallable, *, limit: int, timeout: float = 5
) -> bytes:
    """Read one body within an actual byte limit and an overall deadline.

    Raise ValueError for excess bytes, disconnects or invalid ASGI messages.
    TimeoutError and caller cancellation propagate after receive cleanup.
    """

    async def collect():
        body = bytearray()
        while True:
            chunk, more_body = _body_chunk(await receive())
            if len(body) + len(chunk) > limit:
                raise ValueError("Request body exceeds limit")
            body.extend(chunk)
            if not more_body:
                return bytes(body)

    return await asyncio.wait_for(collect(), timeout=timeout)
