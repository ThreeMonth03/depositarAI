"""Read public dataset metadata from CKAN."""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import socket
import ssl
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from concurrent.futures import Future
from threading import Thread

from search.catalog import metadata
from search.catalog.build import codec, policy
from search.operations.shared.bounded_http import AbortableConnection

ENDPOINT = "https://data.depositar.io/api/3/action/package_search"
MAX_PAGE_BYTES = 8 * 1024**2
PAGE_ROWS = 100
REQUEST_TIMEOUT_SECONDS = 30
REQUEST_INTERVAL_SECONDS = 0.5
MAX_DISPUTED_IDS = 10
PROFILE_SOURCE_FIELDS = (
    "id",
    "url",
    "format",
    "size",
    "last_modified",
    "hash",
    "metadata_modified",
)


class MetadataSourceError(ValueError):
    """Fixed operator diagnostics, never body-derived remote error messages."""

    def __init__(self, message, *, code="source_invalid", count_checks=None):
        super().__init__(message)
        self.code = code
        self.count_checks = count_checks


class Reconciliation:
    """Keep direct lookup decisions across attempts of one download."""

    def __init__(self):
        self.unconfirmed = set()
        self.confirmed = []


def operator_time():
    """Read a finite operator UTC timestamp, not a CKAN server timestamp."""
    value = time.time()
    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
        or value < 0
    ):
        raise MetadataSourceError(
            "invalid operator timestamp", code="clock_invalid"
        )
    return value


def canonical(value):
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def strict_json(raw):
    codec.check_json_nesting(raw)
    value = json.loads(
        raw.decode("utf-8", "strict"),
        object_pairs_hook=codec.unique_json_object,
        parse_constant=codec.reject_json_constant,
        parse_int=codec.parse_json_int,
        parse_float=codec.parse_json_float,
    )
    codec.reject_surrogates(value)
    return value


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise MetadataSourceError(
            "CKAN redirects are not accepted", code="source_http_status"
        )


def _response_body(response, deadline):
    """Read one bounded response before its owning context closes."""
    if response.status != 200:
        raise MetadataSourceError(
            "unexpected CKAN HTTP status", code="source_http_status"
        )
    if (
        response.headers.get_content_type() != "application/json"
        or response.headers.get("Content-Encoding", "identity") != "identity"
    ):
        raise MetadataSourceError(
            "unexpected CKAN response headers", code="source_http_headers"
        )
    declared = response.headers.get("Content-Length")
    if declared is not None and (
        not declared.isdecimal() or int(declared) > MAX_PAGE_BYTES
    ):
        raise MetadataSourceError(
            "CKAN page exceeds its byte limit", code="source_page_limit"
        )
    raw = bytearray()
    while True:
        if time.monotonic() >= deadline:
            raise MetadataSourceError(
                "refresh deadline exceeded", code="timeout"
            )
        chunk = response.read1(min(65536, MAX_PAGE_BYTES + 1 - len(raw)))
        if not chunk:
            break
        raw.extend(chunk)
        if len(raw) > MAX_PAGE_BYTES:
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


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise MetadataSourceError("refresh deadline exceeded", code="timeout")
    return remaining


class _PageConnection(AbortableConnection, http.client.HTTPConnection):
    def __init__(self, url, deadline):
        self.secure = url.scheme == "https"
        super().__init__(
            url.hostname, url.port or (443 if self.secure else 80)
        )
        self.deadline = deadline
        self._init_abortable()

    def _connect_tcp(self):
        _remaining(self.deadline)
        addresses = socket.getaddrinfo(
            self.host, self.port, type=socket.SOCK_STREAM
        )
        error = OSError("CKAN has no usable address")
        for family, kind, protocol, _, address in addresses:
            timeout = _remaining(self.deadline)
            channel = socket.socket(family, kind, protocol)
            try:
                channel.settimeout(timeout)
                self._publish_channel(channel)
                channel.connect(address)
                return channel
            except OSError as failure:
                channel.close()
                error = failure
        raise error

    def connect(self):
        raw = self._connect_tcp()
        raw.settimeout(_remaining(self.deadline))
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
                channel.settimeout(_remaining(self.deadline))
                channel.do_handshake()


def _request_body(connection, request, deadline):
    connection.request(
        "GET", request.selector, headers=dict(request.header_items())
    )
    with connection.getresponse() as response:
        if 500 <= response.status <= 599:
            raise MetadataSourceError(
                "CKAN returned a server error", code="source_http_5xx"
            )
        return _response_body(response, deadline)


def _read_page(request, deadline):
    connection = _PageConnection(
        urllib.parse.urlsplit(request.full_url), deadline
    )
    result = Future()

    def read():
        try:
            try:
                body = _request_body(connection, request, deadline)
            finally:
                connection.finish()
        except Exception as error:
            result.set_exception(error)
        else:
            result.set_result(body)

    # A socket timeout alone cannot bound DNS or a drip of header bytes.
    # Abort the published socket at the deadline. A resolver that returns
    # after expiry cannot open a socket because _connect_tcp checks again.
    thread = Thread(target=read, daemon=True)
    try:
        thread.start()
        raw = result.result(timeout=_remaining(deadline))
        _remaining(deadline)
        return raw
    except (OSError, http.client.HTTPException) as error:
        if isinstance(error, TimeoutError):
            raise MetadataSourceError(
                "refresh deadline exceeded", code="timeout"
            ) from None
        _remaining(deadline)
        raise
    finally:
        if not result.done():
            connection.abort()


def _page_request(after_id, rows):
    params = {
        "include_private": "false",
        "sort": "id asc",
        "rows": rows,
    }
    if after_id is not None:
        # The previous page's validated CKAN UUID is a Solr range literal.
        params["fq"] = f"id:{{{after_id} TO *]"
    return _action_request(ENDPOINT, params)


def _action_request(endpoint, params):
    query = urllib.parse.urlencode(params)
    return urllib.request.Request(
        endpoint + "?" + query,
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "Connection": "close",
            "User-Agent": "depositar-public-metadata-sync/1",
        },
    )


def fetch_page(after_id, rows, deadline):
    return _fetch_result(_page_request(after_id, rows), deadline)


def _fetch_package(identifier, deadline):
    endpoint = ENDPOINT.rsplit("/", 1)[0] + "/package_show"
    return _fetch_result(
        _action_request(endpoint, {"id": identifier}), deadline
    )


def _fetch_result(request, deadline):
    remaining = _remaining(deadline)
    request_deadline = deadline - max(0, remaining - REQUEST_TIMEOUT_SECONDS)
    try:
        raw = _read_page(request, request_deadline)
    except ssl.SSLCertVerificationError:
        raise MetadataSourceError(
            "CKAN certificate verification failed",
            code="source_tls_certificate",
        ) from None
    return _decode_page(raw)


def _decode_page(raw):
    try:
        payload = strict_json(bytes(raw))
    except ValueError:
        raise MetadataSourceError(
            "invalid CKAN JSON", code="source_json_invalid"
        ) from None
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise MetadataSourceError(
            "CKAN action failed", code="source_action_failed"
        )
    result = payload.get("result")
    if not isinstance(result, dict):
        raise MetadataSourceError(
            "CKAN returned an invalid page", code="source_page_invalid"
        )
    return result


def _paced_fetches():
    next_request = -math.inf

    def fetch(request, *args, deadline):
        nonlocal next_request
        wait = next_request - time.monotonic()
        if next_request >= deadline:
            raise MetadataSourceError(
                "refresh deadline exceeded", code="timeout"
            )
        if wait > 0:
            time.sleep(wait)
        try:
            return request(*args, deadline)
        finally:
            next_request = time.monotonic() + REQUEST_INTERVAL_SECONDS

    return (
        lambda after_id, rows, deadline: fetch(
            fetch_page, after_id, rows, deadline=deadline
        ),
        lambda identifier, deadline: fetch(
            _fetch_package, identifier, deadline=deadline
        ),
    )


def _page_items(page, rows):
    """Validate one page before adding its records to the scan."""
    if not isinstance(page, dict):
        raise MetadataSourceError(
            "CKAN returned an invalid page", code="source_page_invalid"
        )
    count, items = page.get("count"), page.get("results")
    if (
        type(count) is not int
        or not 0 <= count <= policy.MAX_ROWS
        or not isinstance(items, list)
        or len(items) > min(count, rows)
    ):
        raise MetadataSourceError(
            "incomplete or oversized CKAN page", code="source_incomplete"
        )
    return count, items


def _record_id(item, *, oversized):
    if not isinstance(item, dict):
        raise MetadataSourceError(
            "invalid CKAN record", code="source_record_invalid"
        )
    try:
        if oversized:
            identifier, _, _ = metadata.package_identity(item, {})
        else:
            identifier, _, _ = metadata.normalize_package(
                item, {}, shape_codes=()
            )
    except policy.BundleError:
        raise MetadataSourceError(
            "invalid CKAN record", code="source_record_invalid"
        ) from None
    return identifier


def _append_page(records, items, seen, oversized_ids, previous_id, expanded):
    if len(seen) + len(items) > policy.MAX_ROWS:
        raise MetadataSourceError(
            "CKAN snapshot exceeds its row limit",
            code="source_snapshot_limit",
        )
    for item in items:
        line_bytes = len(canonical(item)) + 1
        oversized = line_bytes > policy.MAX_LINE_BYTES
        identifier = _record_id(item, oversized=oversized)
        raw_id = item["id"]
        if raw_id <= previous_id or identifier in seen:
            raise MetadataSourceError(
                "CKAN IDs are repeated or not in stable order",
                code="source_id_order",
            )
        expanded += line_bytes
        if expanded > policy.MAX_EXPANDED_BYTES:
            raise MetadataSourceError(
                "CKAN snapshot exceeds its byte limit",
                code="source_snapshot_limit",
            )
        seen.add(identifier)
        previous_id = raw_id
        if oversized:
            oversized_ids.add(identifier)
        else:
            records.append(item)
    return previous_id, expanded


def collect(fetch, deadline, *, rows=PAGE_ROWS, oversized_ids=None):
    if type(rows) is not int or not 1 <= rows <= PAGE_ROWS:
        raise MetadataSourceError("page size exceeds its cap")
    if oversized_ids is None:
        oversized_ids = set()
    records, seen, cursor, expanded = [], set(), "", 0
    min_total, max_total = math.inf, 0
    while True:
        if time.monotonic() >= deadline:
            raise MetadataSourceError(
                "refresh deadline exceeded", code="timeout"
            )
        count, items = _page_items(fetch(cursor or None, rows, deadline), rows)
        # CKAN counts only matches after this page's exclusive lower bound.
        total = len(seen) + count
        min_total, max_total = min(min_total, total), max(max_total, total)
        if not items:
            if count:
                raise MetadataSourceError(
                    "CKAN reported remaining datasets on an empty page",
                    code="source_page_missing",
                )
            break
        cursor, expanded = _append_page(
            records, items, seen, oversized_ids, cursor, expanded
        )
    scanned = len(seen)
    if not records:
        raise MetadataSourceError(
            "CKAN returned an empty snapshot", code="source_incomplete"
        )
    check = {
        "scanned_count": scanned,
        "min_delta": min_total - scanned,
        "max_delta": max_total - scanned,
        "tolerance": max(5, scanned // 200),
    }
    if oversized_ids:
        check["oversized_records"] = len(oversized_ids)
        check["oversized_record_ids"] = sorted(oversized_ids)[:20]
    return records, check


def _check_count(check, checks):
    if max(-check["min_delta"], check["max_delta"]) > check["tolerance"]:
        raise MetadataSourceError(
            "CKAN count differs from the scan beyond tolerance",
            code="source_count_changed",
            count_checks=checks,
        )


def records_digest(records):
    digest = hashlib.sha256()
    for item in records:
        digest.update(canonical(item) + b"\n")
    return digest.hexdigest()


def _stored_record(item):
    _, _, corpus = metadata.normalize_package(item, {}, shape_codes=())
    # Profile reuse also consults source fields before text normalization.
    resources = sorted(
        canonical([resource.get(field) for field in PROFILE_SOURCE_FIELDS])
        for resource in item.get("resources") or ()
    )
    return canonical(corpus), resources


def _confirm_record(identifier, scanned, show, refused, unconfirmed):
    unconfirmed.add(identifier)
    try:
        # Normalization enforces active, public dataset admission and identity.
        confirmed = _stored_record(show(identifier))
    except (ValueError, OSError, http.client.HTTPException):
        raise refused from None
    if confirmed != _stored_record(scanned):
        raise MetadataSourceError(
            "CKAN dataset details differ from the scan",
            code="source_content_changed",
            count_checks=refused.count_checks,
        )
    unconfirmed.discard(identifier)


def _compare_scans(first, first_digest, second, checks, show, unconfirmed):
    for check in checks:
        _check_count(check, checks)
    if len(first) == len(second) and first_digest == records_digest(second):
        return first, []

    left, right = (
        {row["id"].casefold(): row for row in rows} for rows in (first, second)
    )
    if any(
        canonical(left[key]) != canonical(right[key])
        for key in left.keys() & right.keys()
    ):
        raise MetadataSourceError(
            "CKAN metadata changed between complete scans",
            code="source_content_changed",
            count_checks=checks,
        )
    disputed = sorted(left.keys() ^ right.keys())
    union = left | right
    refused = MetadataSourceError(
        "CKAN membership could not be confirmed",
        code="source_count_changed"
        if len(left) != len(right)
        else "source_content_changed",
        count_checks=checks,
    )
    if show is None or not 1 <= len(disputed) <= MAX_DISPUTED_IDS:
        raise refused
    for key in disputed:
        _confirm_record(key, union[key], show, refused, unconfirmed)
    records = sorted(union.values(), key=lambda row: row["id"])
    if (
        len(records) > policy.MAX_ROWS
        or sum(len(canonical(row)) + 1 for row in records)
        > policy.MAX_EXPANDED_BYTES
    ):
        raise refused
    return records, disputed


def stable_download(deadline, fetch=None, *, reconciliation=None):
    if reconciliation is None:
        reconciliation = Reconciliation()
    show: Callable[[str], object] | None = None
    if fetch is None:
        fetch, fetch_package = _paced_fetches()

        def fetch_one(identifier):
            return fetch_package(identifier, deadline)

        show = fetch_one

    first_oversized, second_oversized = set(), set()
    first, first_check = collect(
        fetch, deadline, oversized_ids=first_oversized
    )
    checks = [first_check]
    first_digest = records_digest(first)
    try:
        second, second_check = collect(
            fetch, deadline, oversized_ids=second_oversized
        )
    except (ValueError, OSError, http.client.HTTPException) as error:
        vars(error)["count_checks"] = checks
        raise
    checks.append(second_check)
    if first_oversized != second_oversized:
        raise MetadataSourceError(
            "CKAN oversized record membership changed between scans",
            code="source_content_changed",
            count_checks=checks,
        )
    records, disputed = _compare_scans(
        first, first_digest, second, checks, show, reconciliation.unconfirmed
    )
    if reconciliation.unconfirmed and any(
        row["id"].casefold() in reconciliation.unconfirmed for row in records
    ):
        raise MetadataSourceError(
            "CKAN scan contains a record that failed direct verification",
            code="source_content_changed",
            count_checks=checks,
        )
    if time.monotonic() >= deadline:
        raise MetadataSourceError(
            "refresh deadline exceeded", code="timeout", count_checks=checks
        )
    if disputed:
        checks[-1]["reconciled_ids"] = len(disputed)
    reconciliation.confirmed = disputed
    return records, checks


def observed_download(deadline, fetch=None, *, reconciliation=None):
    """Return verified records, observation interval and count checks."""
    started = operator_time()
    records, checks = stable_download(
        deadline, fetch, reconciliation=reconciliation
    )
    completed = operator_time()
    if completed < started:
        raise MetadataSourceError(
            "operator observation clock reversed",
            code="clock_reversed",
            count_checks=checks,
        )
    if time.monotonic() >= deadline:
        raise MetadataSourceError(
            "refresh deadline exceeded", code="timeout", count_checks=checks
        )
    return records, (started, completed), checks
