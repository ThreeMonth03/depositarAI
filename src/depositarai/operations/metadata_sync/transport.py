"""Bound anonymous HTTP requests, including DNS, TLS and response reads."""

from __future__ import annotations

import http.client
import math
import socket
import ssl
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from concurrent.futures import Future
from email.message import Message
from threading import Thread
from typing import IO, Any, TypeVar

from depositarai.operations.shared.bounded_http import AbortableConnection

from .errors import MetadataSourceError

_Result = TypeVar("_Result")

MAX_PAGE_BYTES = 8 * 1024**2
FILE_TIMEOUT_SECONDS = 25
# A larger file gets more time, so 5.4 Mbit/s are enough for every file.
FILE_BYTES_IN_TIME = 16 * 1024**2
# The delay for depositar. Other sites must allow this rate too.
REQUEST_INTERVAL_SECONDS = 10
USER_AGENT = "depositar-public-metadata-sync/1"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ):
        raise MetadataSourceError(
            "CKAN redirects are not accepted", code="source_http_status"
        )


def response_body(
    response: http.client.HTTPResponse,
    deadline: float,
    kind: str | None,
    limit: int,
    raw: bytearray,
):
    """Read one bounded response before its owning context closes.

    :param raw: Gets the bytes as they arrive, also if this fails later.
    """
    if response.status != 200:
        raise MetadataSourceError(
            "unexpected CKAN HTTP status",
            code="source_http_status",
            http_status=response.status,
        )
    if (
        kind not in (None, response.headers.get_content_type())
        or response.headers.get("Content-Encoding", "identity") != "identity"
    ):
        raise MetadataSourceError(
            "unexpected CKAN response headers", code="source_http_headers"
        )
    declared = response.headers.get("Content-Length")
    if declared is not None and (
        not declared.isdecimal() or int(declared) > limit
    ):
        raise MetadataSourceError(
            "CKAN page exceeds its byte limit", code="source_page_limit"
        )
    while True:
        remaining_time(deadline)
        chunk = response.read1(min(65536, limit + 1 - len(raw)))
        if not chunk:
            remaining_time(deadline)
            break
        raw.extend(chunk)
        if len(raw) > limit:
            raise MetadataSourceError(
                "CKAN page exceeds its byte limit", code="source_page_limit"
            )
    if declared is not None and int(declared) != len(raw):
        code = (
            "source_connection_failed"
            if len(raw) < int(declared)
            else "source_http_headers"
        )
        raise MetadataSourceError(
            "CKAN response length did not match its declaration", code=code
        )
    return raw


def remaining_time(deadline: float):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise MetadataSourceError("refresh deadline exceeded", code="timeout")
    return remaining


class _PageConnection(AbortableConnection, http.client.HTTPConnection):
    def __init__(self, url: urllib.parse.SplitResult, deadline: float):
        self.secure = url.scheme == "https"
        host = url.hostname
        port = url.port or (443 if self.secure else 80)
        if host is None:
            raise TypeError(
                "expected string or bytes-like object, got 'NoneType'"
            )
        super().__init__(host, port)
        self.deadline = deadline
        self._init_abortable()

    def _connect_tcp(self):
        remaining_time(self.deadline)
        addresses = socket.getaddrinfo(
            self.host, self.port, type=socket.SOCK_STREAM
        )
        return self._connect_first(
            addresses, lambda: remaining_time(self.deadline)
        )

    def connect(self):
        raw = self._connect_tcp()
        raw.settimeout(remaining_time(self.deadline))
        if self.secure:
            with raw:
                context = ssl.create_default_context()
                context.minimum_version = ssl.TLSVersion.TLSv1_2
                channel = context.wrap_socket(
                    raw,
                    server_hostname=self.host,
                    do_handshake_on_connect=False,
                )
                self._publish_channel(channel)
                channel.settimeout(remaining_time(self.deadline))
                channel.do_handshake()


def _request_body(
    connection: http.client.HTTPConnection,
    request: urllib.request.Request,
    deadline: float,
    kind: str | None = "application/json",
    limit: int | None = None,
    received: bytearray | None = None,
):
    connection.request(
        request.get_method(),
        request.selector,
        body=request.data,
        headers=dict(request.header_items()),
    )
    with connection.getresponse() as response:
        if 500 <= response.status <= 599:
            raise MetadataSourceError(
                "CKAN returned a server error",
                code="source_http_5xx",
                http_status=response.status,
            )
        limit = MAX_PAGE_BYTES if limit is None else limit
        raw = bytearray() if received is None else received
        response_body(response, deadline, kind, limit, raw)
        lengths = {"content-length", "transfer-encoding"}
        named = lengths.intersection(map(str.lower, response.headers))
        if kind is None and not raw and not named:
            # An empty file looks the same as a connection that broke off.
            raise MetadataSourceError(
                "file has no length and no contents",
                code="source_length_missing",
            )
        return raw


def read_page(
    request: urllib.request.Request,
    deadline: float,
    *,
    kind: str | None = "application/json",
    limit: int | None = None,
    received: bytearray | None = None,
):
    connection = _PageConnection(
        urllib.parse.urlsplit(request.full_url), deadline
    )
    result: Future[bytearray] = Future()

    def read():
        try:
            try:
                body = _request_body(
                    connection, request, deadline, kind, limit, received
                )
            finally:
                connection.finish()
        except Exception as error:  # noqa: BLE001
            # The caller waits for this result and must see every failure.
            result.set_exception(error)
        else:
            result.set_result(body)

    # A socket timeout alone cannot bound DNS or a drip of header bytes.
    # Abort the published socket at the deadline. A resolver that returns
    # after expiry cannot open a socket because _connect_tcp checks again.
    thread = Thread(target=read, daemon=True)
    try:
        thread.start()
        raw = result.result(timeout=remaining_time(deadline))
        remaining_time(deadline)
    except (OSError, http.client.HTTPException) as error:
        if isinstance(error, TimeoutError):
            raise MetadataSourceError(
                "refresh deadline exceeded", code="timeout"
            ) from None
        remaining_time(deadline)
        raise
    else:
        return raw
    finally:
        if not result.done():
            connection.abort()


def request_for(url: str, accept: str, body: bytes | None = None):
    return urllib.request.Request(
        url,
        body,
        headers={
            "Accept": accept,
            "Accept-Encoding": "identity",
            "Connection": "close",
            "User-Agent": USER_AGENT,
        },
    )


def fetch_bytes(
    url: str,
    deadline: float,
    *,
    limit: int,
    body: bytes | None = None,
    received: bytearray | None = None,
):
    """Return an answer of any type, or give up exactly at the deadline."""
    request = request_for(url, "*/*", body)
    return bytes(
        read_page(request, deadline, kind=None, limit=limit, received=received)
    )


def file_seconds(size: int):
    """Return how long the download of a file of this size may take."""
    return FILE_TIMEOUT_SECONDS * max(1, size / FILE_BYTES_IN_TIME)


def fetch_file(
    url: str,
    deadline: float,
    *,
    limit: int,
    size: int = 0,
    received: bytearray | None = None,
):
    """Return the bytes of one file from the site.

    :param size: The size that the site names. It only sets the time.
    :param received: Gets the bytes as they arrive, also if this fails later.
    """
    deadline = min(deadline, time.monotonic() + file_seconds(size))
    # CKAN can give a Unicode path with some parts already escaped.
    target = urllib.parse.quote(url, safe=":/%:@!$&'()*+,;=")
    return fetch_bytes(target, deadline, limit=limit, received=received)


class Pace:
    """Leave a pause between the end of a request and the next start."""

    def __init__(self, seconds: float = REQUEST_INTERVAL_SECONDS):
        self.seconds = seconds
        self.next_request = -math.inf

    def wait_from_now(self):
        self.next_request = time.monotonic() + self.seconds

    def fetch(
        self,
        request: Callable[..., _Result],
        *args: Any,
        deadline: float,
        **options: Any,
    ) -> _Result:
        wait = self.next_request - time.monotonic()
        if self.next_request >= deadline:
            raise MetadataSourceError(
                "refresh deadline exceeded", code="timeout"
            )
        if wait > 0:
            time.sleep(wait)
        try:
            return request(*args, deadline, **options)
        finally:
            self.wait_from_now()
