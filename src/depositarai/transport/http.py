"""Bounded HTTP primitives with no proxy, redirects or automatic retries.

Callers validate destinations, operation allowlists and response contracts.
Transport failures use fixed, sanitized diagnostic strings.
"""

from __future__ import annotations

import math
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from http.client import (
    HTTPConnection,
    HTTPMessage,
    HTTPSConnection,
    IncompleteRead,
)
from http.client import HTTPResponse as ClientResponse
from ipaddress import IPv4Address, IPv4Network, IPv6Address
from typing import IO, TYPE_CHECKING, Optional, Protocol, TypedDict
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from typing import Unpack

# Where a service answers, without a key. The chart accepts the same addresses.
ADDRESS = r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9_.~-]+)*/?"


def is_address(value: str) -> bool:
    """Check the numbers too, which no pattern can do in a readable way."""
    if not re.fullmatch(ADDRESS, value):
        return False
    try:
        parts = urlsplit(value)
        if re.fullmatch(r"[0-9.]+", parts.hostname or ""):
            IPv4Address(parts.hostname)
        port = parts.port
    except ValueError:
        return False
    return port != 0


_PRIVATE_NETWORKS = tuple(
    map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
)


def is_private_ipv4(address: IPv4Address | IPv6Address) -> bool:
    """Accept only the networks for private use, not a loopback address."""
    return any(address in network for network in _PRIVATE_NETWORKS)


_BodyReader = Optional[Callable[[int], bytes]]
_OnConnect = Callable[[socket.socket], None]


class _ConnectionOptions(TypedDict, total=False):
    port: int | None
    timeout: float | None
    source_address: tuple[str, int] | None
    blocksize: int


@dataclass(frozen=True)
class HTTPRequest:
    method: str
    url: str
    # A header can hold the key of a service, so no message shows them.
    headers: tuple[tuple[str, str], ...] = field(repr=False)
    body: Optional[bytes] = None
    event_stream_done: Callable[[bytes], bool] | None = field(
        default=None, repr=False, compare=False
    )


@dataclass(frozen=True)
class HTTPResponse:
    status: int
    headers: tuple[tuple[str, str], ...]
    body: bytes
    url: str

    def length_matches(self) -> bool:
        """Check a declared body length in bytes, including on early EOF."""
        lengths = [
            value
            for key, value in self.headers
            if key.lower() == "content-length"
        ]
        if not lengths:
            return True
        if len(lengths) != 1:
            return False
        length = lengths[0].strip(" \t")
        if not re.fullmatch("[0-9]+", length):
            return False
        return (length.lstrip("0") or "0") == str(len(self.body))


class ResponseLengthError(OSError):
    """The response body conflicts with its declared length."""


class ResponseTooLargeError(ResponseLengthError):
    """The response exceeded the caller's byte limit."""


def connection_advice(error: OSError, address: str, client: str):
    """Say in fixed words why a connection failed, and what to check.

    :param address: the setting or the host, because an error can quote a key
    :param client: what asks the service, and from which network
    """
    reason = error
    if isinstance(error, urllib.error.URLError):
        reason = error.reason
    if isinstance(reason, socket.gaierror):
        advice = f"DNS finds no host for {address}. Check the host name"
        return f"{advice} and the DNS server."
    if isinstance(reason, ssl.SSLError):
        advice = f"the TLS connection to {address} failed"
        return f"{advice}. Check the certificate of the service."
    if isinstance(reason, ConnectionRefusedError):
        advice = f"{address} refused the connection. Check the port"
        return f"{advice}, and whether the service runs."
    if isinstance(reason, TimeoutError):
        advice = f"{address} didn't answer in time. Check the firewall"
        return f"{advice}, and whether the service is busy."
    return f"{client} can't reach {address}. Check its network."


class HTTPTransport(Protocol):
    def send(
        self, request: HTTPRequest, *, timeout: float, max_bytes: int
    ) -> HTTPResponse: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> None:
        return None


class _BoundConnection(HTTPConnection):
    def __init__(
        self,
        *args: Unpack[tuple[str]],
        on_connect: _OnConnect,
        **kwargs: Unpack[_ConnectionOptions],
    ):
        super().__init__(*args, **kwargs)
        self._on_connect = on_connect

    def connect(self):
        super().connect()
        self._on_connect(self.sock)


class _BoundTLSConnection(_BoundConnection, HTTPSConnection):
    """Hand over the socket after the TLS handshake."""


class _BoundHTTP(urllib.request.HTTPHandler):
    def __init__(self, on_connect: _OnConnect):
        super().__init__()
        self._connection = partial(_BoundConnection, on_connect=on_connect)

    def http_open(self, req: urllib.request.Request):
        return self.do_open(self._connection, req)


class _BoundHTTPS(urllib.request.HTTPSHandler):
    def __init__(self, on_connect: _OnConnect):
        super().__init__()
        self._connection = partial(_BoundTLSConnection, on_connect=on_connect)

    def https_open(self, req: urllib.request.Request):
        return self.do_open(self._connection, req)


def _set_read_timeout(reader: ClientResponse | IO[bytes], remaining: float):
    fp = getattr(reader, "fp", None)
    raw = getattr(fp, "raw", None)
    connection = getattr(raw, "_sock", None)
    if connection is None or not callable(
        getattr(connection, "settimeout", None)
    ):
        raise OSError("cannot enforce Ollama transport deadline")
    connection.settimeout(max(0.001, remaining))


def _remaining(deadline: float):
    remaining = deadline - time.monotonic()
    if not math.isfinite(remaining) or remaining <= 0:
        raise TimeoutError("Ollama transport deadline expired")
    return remaining


class UrllibTransport:
    """Bounded proxy-free HTTP; callers own origin and operation policy."""

    def __init__(
        self,
        *,
        on_connect: _OnConnect | None = None,
        context: ssl.SSLContext | None = None,
    ) -> None:
        if on_connect is not None and context is not None:
            raise ValueError("Use either on_connect or context.")
        handlers = (
            [_BoundHTTP(on_connect), _BoundHTTPS(on_connect)]
            if on_connect is not None
            else [urllib.request.HTTPSHandler(context=context)]
        )
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect(), *handlers
        )

    def _open(self, raw_request: urllib.request.Request, timeout: float):
        try:
            return self._opener.open(raw_request, timeout=timeout)
        except urllib.error.HTTPError as error:
            return error
        # Every connection failure becomes one fixed error.
        except Exception as error:  # noqa: BLE001
            reason = (
                error.reason
                if isinstance(error, urllib.error.URLError)
                else error
            )
            if isinstance(reason, (TimeoutError, socket.timeout)):
                raise TimeoutError(
                    "Ollama transport deadline expired"
                ) from None
            # Callers need the kind, for example that the server hung up. A
            # certificate error is a ValueError too, so it loses its class.
            if isinstance(reason, ssl.SSLError):
                raise ssl.SSLError(None, "Ollama transport failed") from None
            kinds = (ConnectionRefusedError, ConnectionError, socket.gaierror)
            kind = next((k for k in kinds if isinstance(reason, k)), OSError)
            raise kind("Ollama transport failed") from None

    @staticmethod
    def _read_bounded_body(
        response: ClientResponse | urllib.error.HTTPError,
        *,
        deadline: float,
        max_bytes: int,
        done: Callable[[bytes], bool] | None = None,
    ) -> tuple[bytes, bool]:
        """Read one body under its absolute deadline and byte cap."""
        # HTTPError wraps HTTPResponse; only its body reader is one level
        # deeper. Keep error metadata and closure on the outer response.
        read_response = (
            response.fp
            if isinstance(response, urllib.error.HTTPError)
            else response
        )
        parts: list[bytes] = []
        body_size = 0
        while body_size <= max_bytes:
            remaining = _remaining(deadline)
            # Python 3.13 clears ``HTTPResponse.fp`` immediately when a
            # small Content-Length-delimited body is consumed by read1().
            # That is a normal EOF, not a loss of deadline enforcement.
            is_closed = getattr(read_response, "isclosed", None)
            if callable(is_closed) and is_closed():
                break
            _set_read_timeout(read_response, remaining)
            read1 = getattr(read_response, "read1", None)  # type: _BodyReader
            if not callable(read1):
                raise OSError("cannot enforce bounded Ollama body reads")
            part = read1(min(64 * 1024, max_bytes + 1 - body_size))
            if not part:
                # An EOF read can finish after its socket timeout budget.
                _remaining(deadline)
                break
            parts.append(part)
            body_size += len(part)
            if done and body_size <= max_bytes and done(part):
                _remaining(deadline)
                return b"".join(parts), True
        body = b"".join(parts)
        if len(body) > max_bytes:
            raise ResponseTooLargeError("Ollama response exceeded its cap")
        return body, False

    def send(
        self, request: HTTPRequest, *, timeout: float, max_bytes: int
    ) -> HTTPResponse:
        if not math.isfinite(timeout) or timeout <= 0 or max_bytes <= 0:
            raise OSError("invalid transport bound")
        raw_request = urllib.request.Request(
            request.url,
            data=request.body,
            headers=dict(request.headers),
            method=request.method,
        )
        deadline = time.monotonic() + timeout
        response = self._open(raw_request, timeout)
        try:
            done = request.event_stream_done
            if done:
                content_type = response.headers.get("Content-Type", "")
                if (
                    content_type.partition(";")[0].strip().lower()
                    != "text/event-stream"
                ):
                    done = None
            body, completed_event = self._read_bounded_body(
                response, deadline=deadline, max_bytes=max_bytes, done=done
            )
            reply = HTTPResponse(
                status=int(response.code),
                headers=tuple(
                    (str(name), str(value))
                    for name, value in response.headers.items()
                ),
                body=body,
                url=str(response.geturl()),
            )
            if (
                not completed_event
                and request.method != "HEAD"
                and reply.status not in {204, 304}
                and not reply.length_matches()
            ):
                raise ResponseLengthError("inconsistent response length")
        except IncompleteRead:
            raise ResponseLengthError("inconsistent response length") from None
        except socket.timeout:
            raise TimeoutError("Ollama transport deadline expired") from None
        else:
            return reply
        finally:
            try:  # noqa: SIM105
                response.close()
            except Exception:  # noqa: BLE001
                # A failure to close the response must not hide its result.
                pass
