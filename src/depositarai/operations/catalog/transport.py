"""Bounded operator HTTPS to a catalog OpenSearch peer.

The host orchestrator must bind the IP and CA to sealed Docker/catalog evidence
before constructing this client. This component does not discover Docker peers,
grant deployment authority, accept a caller URL, or expose administrator
output.
TLS still verifies the fixed OpenSearch hostname; connecting to its IP does not
disable certificate verification. There are no redirects, proxies or retries.
Payloads must come from the sealed projection/access builders, never an HTTP
caller. The endpoint allowlist alone is not a query DSL or bulk-body sandbox.
"""

from __future__ import annotations

import base64
import errno
import http.client
import ipaddress
import math
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable
from contextlib import closing, contextmanager
from typing import Any, cast

from depositarai import private_io
from depositarai.catalog.index_name import (
    DIRECT_INDEX,
    DIRECT_INDEX_ID,
    QUERY_USER,
)
from depositarai.operations.shared import bounded_json
from depositarai.operations.shared.bounded_http import AbortableConnection
from depositarai.serialization import strict_json

HOST = "opensearch-search"
PORT = 9200
MAX_CA_BYTES = 64 * 1024
MAX_REQUEST_BYTES = 4 * 1024**2
MAX_RESPONSE_BYTES = 32 * 1024**2
MAX_JSON_DEPTH = bounded_json.MAX_DEPTH
REQUEST_SECONDS = 20
TOTAL_SECONDS = 600
OFF_INDEX = "/depositar-authorization-probe/_search"
SECURITY = "/_plugins/_security/api/"
QUERY_USERS = f"{QUERY_USER}_{DIRECT_INDEX_ID}"
# Remove after 2027-03-31: an older installation made a user with a fixed name.
OLD_USER_PATHS = tuple(
    f"{SECURITY}{kind}/{QUERY_USER}"
    for kind in ("rolesmapping", "internalusers", "roles")
)


class TransportError(ValueError):
    """Fixed codes only; never include a URL, credential or response body."""

    def __init__(self, code: str, *, transport: str = "other"):
        super().__init__(code)
        self.transport = transport


FAILURE_KINDS = frozenset(
    {"timeout", "refused", "reset", "too_large", "other"}
)
_SOCKET_FAILURES = {
    errno.ETIMEDOUT: "timeout",
    errno.ECONNREFUSED: "refused",
    errno.ECONNRESET: "reset",
    errno.ECONNABORTED: "reset",
    errno.EPIPE: "reset",
}


def failure_kind(error: Exception):
    """Classify a failure without reading its message or arguments."""
    if type(error) is TransportError:
        kind = error.transport
        if type(kind) is str and kind in FAILURE_KINDS:
            return kind
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, ConnectionRefusedError):
        return "refused"
    if isinstance(
        error,
        (
            ConnectionResetError,
            ConnectionAbortedError,
            BrokenPipeError,
            http.client.RemoteDisconnected,
            http.client.IncompleteRead,
            ssl.SSLEOFError,
        ),
    ):
        return "reset"
    if isinstance(error, OSError) and type(error.errno) is int:
        return _SOCKET_FAILURES.get(error.errno, "other")
    return "other"


def _response_depth(value: Any):
    """Bound nesting explicitly; decoder recursion limits vary by Python
    version."""
    try:
        if bounded_json.decoded_depth(value) > MAX_JSON_DEPTH:
            raise TransportError("catalog_transport_response_invalid")
    except bounded_json.BoundsError:
        raise TransportError("catalog_transport_response_invalid") from None


def _peer(value: str):
    if type(value) is not str:
        raise TransportError("catalog_transport_peer_invalid")
    try:
        address = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        raise TransportError("catalog_transport_peer_invalid") from None
    private_ranges = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    if str(address) != value or not any(
        address in ipaddress.IPv4Network(network) for network in private_ranges
    ):
        raise TransportError("catalog_transport_peer_invalid")
    return value


def _query_security_resource(path: str):
    return (
        re.fullmatch(
            re.escape(SECURITY)
            + r"(?:roles|internalusers|rolesmapping)/"
            + QUERY_USERS,
            path,
        )
        is not None
    )


def _operation(
    method: str,
    path: str,
    shadow_index: str | None = None,
    retired_index: str | None = None,
):
    if type(method) is not str or type(path) is not str or len(path) > 256:
        raise TransportError("catalog_transport_operation_invalid")
    if shadow_index is not None:
        suffix = r"(?:/_(?:mapping|mget|search|bulk|refresh|block/write))?"
        if not re.fullmatch("/" + re.escape(shadow_index) + suffix, path):
            raise TransportError("catalog_transport_operation_invalid")
        if method == "PUT" and path == f"/{shadow_index}/_block/write":
            return
    allowed = (
        method == "GET"
        and (
            re.fullmatch(
                "/" + DIRECT_INDEX + "(?:/_mapping|/_stats/store)?", path
            )
            or _query_security_resource(path)
            or path == SECURITY + "internalusers"
        )
        or method == "POST"
        and (
            re.fullmatch(
                "/" + DIRECT_INDEX + "/_(?:search|bulk|refresh|analyze|mget)",
                path,
            )
            or path == OFF_INDEX
        )
        or method == "PUT"
        and (
            re.fullmatch(
                "/"
                + DIRECT_INDEX
                + "(?:/_mapping|/_doc/authorization-probe)?",
                path,
            )
            or _query_security_resource(path)
        )
        or method == "DELETE"
        and (
            _query_security_resource(path)
            or path in OLD_USER_PATHS
            or path == f"/{retired_index}"
            and retired_index is not None
        )
    )
    if not allowed:
        raise TransportError("catalog_transport_operation_invalid")


def _credential_operation(username: str, method: str, path: str):
    probe = (
        method == "GET"
        and path == SECURITY + "internalusers"
        or method == "POST"
        and path == OFF_INDEX
        or method == "PUT"
        and re.fullmatch(
            "/" + DIRECT_INDEX + "/_doc/authorization-probe", path
        )
    )
    if re.fullmatch(QUERY_USERS, username):
        if not (
            probe
            or method == "POST"
            and re.fullmatch("/" + DIRECT_INDEX + "/_search", path)
            or method in {"GET", "PUT"}
            and re.fullmatch("/" + DIRECT_INDEX + "/_mapping", path)
        ):
            raise TransportError(
                "catalog_transport_credentials_operation_invalid"
            )
    elif probe:
        raise TransportError("catalog_transport_credentials_operation_invalid")


class _PinnedHTTPSConnection(AbortableConnection, http.client.HTTPSConnection):
    def __init__(self, peer: str, *, context: ssl.SSLContext, timeout: float):
        super().__init__(HOST, PORT, context=context, timeout=timeout)
        self._peer = peer
        self._tls_context = context
        self._init_abortable()

    def connect(self):
        # Use the fixed TLS hostname independently of the selected peer.
        raw = socket.create_connection((self._peer, PORT), self.timeout)
        try:
            self._publish_channel(raw)
            channel = self._tls_context.wrap_socket(
                raw, server_hostname=HOST, do_handshake_on_connect=False
            )
            self._publish_channel(channel)
            channel.do_handshake()
        except BaseException:
            raw.close()
            raise


class OpenSearchClient:
    def __init__(
        self,
        peer: str,
        ca_pem: bytes,
        admin_password: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        budget_seconds: float = TOTAL_SECONDS,
        deadline: float | None = None,
        shadow_index: str | None = None,
        retired_index: str | None = None,
    ):
        self._shadow_index = shadow_index
        self._retired_index = retired_index
        if shadow_index is not None and not re.fullmatch(
            DIRECT_INDEX, shadow_index
        ):
            raise TransportError("catalog_transport_peer_invalid")
        if retired_index is not None and not re.fullmatch(
            DIRECT_INDEX, retired_index
        ):
            raise TransportError("catalog_transport_operation_invalid")
        self._peer = _peer(peer)
        if (
            type(ca_pem) is not bytes
            or not 1 <= len(ca_pem) <= MAX_CA_BYTES
            or type(admin_password) is not str
            or re.fullmatch(r"[0-9a-f]{64}", admin_password) is None
            or type(budget_seconds) not in {int, float}
            or not math.isfinite(budget_seconds)
            or not 0 < budget_seconds <= TOTAL_SECONDS
            or deadline is not None
            and (
                type(deadline) not in {int, float}
                or not math.isfinite(deadline)
            )
        ):
            raise TransportError("catalog_transport_configuration_invalid")
        try:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_verify_locations(cadata=ca_pem.decode("ascii"))
        except (ValueError, UnicodeError, ssl.SSLError):
            raise TransportError("catalog_transport_ca_invalid") from None
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        self._context = context
        self._admin_password = admin_password
        self._clock = clock
        self._started = clock()
        if not math.isfinite(self._started):
            raise TransportError("catalog_transport_clock_invalid")
        self._last_tick = self._started
        self._deadline = self._started + budget_seconds
        if deadline is not None:
            self._deadline = min(self._deadline, deadline)
            self._remaining()

    def _remaining(self):
        tick = self._clock()
        if (
            not math.isfinite(tick)
            or tick < self._last_tick
            or tick >= self._deadline
        ):
            raise TransportError(
                "catalog_transport_deadline_exceeded", transport="timeout"
            )
        self._last_tick = tick
        return min(REQUEST_SECONDS, self._deadline - tick)

    def _prepare_request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | str | None,
        username: str | None,
        password: str | None,
        ndjson: bool,
    ):
        """Validate an operation and return encoded body and auth bytes."""
        _operation(method, path, self._shadow_index, self._retired_index)
        if (username is None) != (password is None):
            raise TransportError("catalog_transport_credentials_invalid")
        if username is None:
            username, password = "admin", self._admin_password
        elif (
            re.fullmatch(QUERY_USERS, username) is None
            or type(password) is not str
            or re.fullmatch(r"[0-9a-f]{64}", password) is None
        ):
            raise TransportError("catalog_transport_credentials_invalid")
        _credential_operation(username, method, path)
        if type(ndjson) is not bool or ndjson != path.endswith("/_bulk"):
            raise TransportError("catalog_transport_payload_invalid")
        try:
            if ndjson:
                if type(payload) is not str or not payload.endswith("\n"):
                    raise TransportError("catalog_transport_payload_invalid")
                body = payload.encode("utf-8")
            else:
                if payload is not None and type(payload) is not dict:
                    raise TransportError("catalog_transport_payload_invalid")
                body = (
                    None if payload is None else private_io.canonical(payload)
                )
        except (
            ValueError,
            TypeError,
            OverflowError,
            UnicodeError,
            RecursionError,
        ):
            raise TransportError("catalog_transport_payload_invalid") from None
        if (
            body is not None
            and len(body) > MAX_REQUEST_BYTES
            or method in {"GET", "DELETE"}
            and body is not None
        ):
            raise TransportError("catalog_transport_payload_invalid")
        auth = base64.b64encode((username + ":" + password).encode("ascii"))
        return body, auth

    def _read_response(
        self,
        response: http.client.HTTPResponse,
        channel: socket.socket,
        expired: threading.Event,
    ):
        """Bound framing and bytes while the caller owns the connection."""
        if (
            type(response.status) is not int
            or not 200 <= response.status <= 599
            or 300 <= response.status <= 399
            or response.getheader("Content-Encoding", "identity") != "identity"
        ):
            raise TransportError("catalog_transport_response_invalid")
        declared = response.getheader("Content-Length")
        if declared is not None and not declared.isdecimal():
            raise TransportError("catalog_transport_response_invalid")
        if declared is not None and int(declared) > MAX_RESPONSE_BYTES:
            raise TransportError(
                "catalog_transport_response_invalid", transport="too_large"
            )
        data = bytearray()
        while not response.isclosed():
            channel.settimeout(self._remaining())
            chunk = response.read1(
                min(65536, MAX_RESPONSE_BYTES + 1 - len(data))
            )
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > MAX_RESPONSE_BYTES:
                raise TransportError(
                    "catalog_transport_response_invalid", transport="too_large"
                )
        self._remaining()
        if expired.is_set():
            raise TransportError(
                "catalog_transport_deadline_exceeded", transport="timeout"
            )
        if declared is not None and len(data) != int(declared):
            raise TransportError(
                "catalog_transport_response_invalid", transport="reset"
            )
        return data

    def _response_value(
        self,
        response: http.client.HTTPResponse,
        data: bytearray,
        expired: threading.Event,
    ):
        if not 200 <= response.status <= 299:
            # Denial/absence probes only require status. Never return an
            # administrator error body, even if it happens to be JSON.
            return response.status, None
        if (
            response.getheader("Content-Type", "").split(";", 1)[0].strip()
            != "application/json"
        ):
            raise TransportError("catalog_transport_response_invalid")
        raw = bytes(data)
        bounded_json.predecode(raw)
        value = strict_json(raw)
        if type(value) is not dict:
            raise TransportError("catalog_transport_response_invalid")
        _response_depth(value)
        self._remaining()
        if expired.is_set():
            raise TransportError(
                "catalog_transport_deadline_exceeded", transport="timeout"
            )
        return response.status, value

    @contextmanager
    def _connection(self):
        remaining = self._remaining()
        connection = _PinnedHTTPSConnection(
            self._peer, context=self._context, timeout=remaining
        )
        expired = threading.Event()

        def expire():
            expired.set()
            connection.abort()

        # An absolute watchdog bounds TLS and HTTP, including slow-drip reads,
        # by the earlier of the per-operation cap and the remaining budget.
        timer = threading.Timer(remaining, expire)
        timer.daemon = True
        timer.start()
        try:
            yield connection, expired
        except (
            OSError,
            ValueError,
            TypeError,
            OverflowError,
            RecursionError,
            http.client.HTTPException,
        ) as error:
            kind = "timeout" if expired.is_set() else failure_kind(error)
            raise TransportError(
                "catalog_transport_request_failed", transport=kind
            ) from None
        finally:
            timer.cancel()
            timer.join(timeout=1)
            connection.finish()

    def peer_certificates(self):
        """Return the presented DER chain after the verified handshake."""
        with self._connection() as (connection, expired):
            connection.connect()
            channel = cast(ssl.SSLSocket, connection.sock)
            # The verified chain can also include locally trusted roots.
            chain = channel.get_unverified_chain()
            self._remaining()
            if not chain or expired.is_set():
                raise TransportError("catalog_transport_chain_unavailable")
            return chain

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | str | None = None,
        *,
        username: str | None = None,
        password: str | None = None,
        ndjson: bool = False,
    ):
        body, auth = self._prepare_request(
            method, path, payload, username, password, ndjson
        )
        with self._connection() as (connection, expired):
            connection.request(
                method,
                path,
                body=body,
                headers={
                    "Authorization": "Basic " + auth.decode("ascii"),
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                    "Content-Type": "application/x-ndjson"
                    if ndjson
                    else "application/json",
                },
            )
            channel = connection.sock
            channel.settimeout(self._remaining())
            with closing(connection.getresponse()) as response:
                data = self._read_response(response, channel, expired)
                return self._response_value(response, data, expired)
