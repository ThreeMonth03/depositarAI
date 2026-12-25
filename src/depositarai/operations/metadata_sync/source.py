"""Read public dataset metadata from CKAN."""

from __future__ import annotations

import hashlib
import http.client
import math
import socket
import ssl
import time
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future
from threading import Thread

from depositarai.catalog import metadata
from depositarai.catalog.build import policy
from depositarai.catalog.build.codec import strict_json
from depositarai.catalog.choices import CHOICES
from depositarai.ckan_ids import CKAN_UUID
from depositarai.operations.shared.bounded_http import AbortableConnection
from depositarai.serialization import compact_json as canonical
from depositarai.site import SITE

ENDPOINT = SITE.address + "/api/3/action/package_search"
MAX_PAGE_BYTES = 8 * 1024**2
PAGE_ROWS = 500
REQUEST_TIMEOUT_SECONDS = 60
FILE_TIMEOUT_SECONDS = 25
# The Crawl-delay in the robots.txt of the site.
REQUEST_INTERVAL_SECONDS = 10
USER_AGENT = "depositar-public-metadata-sync/1"
MAX_DISPUTED_IDS = 10
OVERSIZED = "oversized"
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

    def __init__(
        self,
        message,
        *,
        code="source_invalid",
        count_checks=None,
        identifier=None,
        http_status=None,
    ):
        super().__init__(message)
        self.code = code
        self.count_checks = count_checks
        self.identifier = identifier
        self.http_status = http_status


class Reconciliation:
    """Keep direct lookup decisions across attempts of one download."""

    def __init__(self):
        self.unconfirmed = set()
        self.confirmed = []


def is_timestamp(value):
    """A time is a finite number of seconds since 1970."""
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def operator_time():
    """Read a finite operator UTC timestamp, not a CKAN server timestamp."""
    value = time.time()
    if not is_timestamp(value):
        raise MetadataSourceError(
            "invalid operator timestamp", code="clock_invalid"
        )
    return value


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise MetadataSourceError(
            "CKAN redirects are not accepted", code="source_http_status"
        )


def _response_body(response, deadline, kind, limit):
    """Read one bounded response before its owning context closes."""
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
    raw = bytearray()
    while True:
        _remaining(deadline)
        chunk = response.read1(min(65536, limit + 1 - len(raw)))
        if not chunk:
            _remaining(deadline)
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
        return self._connect_first(
            addresses, lambda: _remaining(self.deadline)
        )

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


def _request_body(
    connection, request, deadline, kind="application/json", limit=None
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
        return _response_body(
            response, deadline, kind, limit or MAX_PAGE_BYTES
        )


def _read_page(request, deadline, **expected):
    connection = _PageConnection(
        urllib.parse.urlsplit(request.full_url), deadline
    )
    result = Future()

    def read():
        try:
            try:
                body = _request_body(connection, request, deadline, **expected)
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
        raw = result.result(timeout=_remaining(deadline))
        _remaining(deadline)
    except (OSError, http.client.HTTPException) as error:
        if isinstance(error, TimeoutError):
            raise MetadataSourceError(
                "refresh deadline exceeded", code="timeout"
            ) from None
        _remaining(deadline)
        raise
    else:
        return raw
    finally:
        if not result.done():
            connection.abort()


def _page_request(after_id, rows, *, only_id=False):
    params = {
        "include_private": "false",
        "sort": "id asc",
        "rows": rows,
    }
    # The previous page's validated CKAN UUID is a Solr range literal.
    after = after_id and f"id:{{{after_id} TO *]"
    if conditions := [part for part in (SITE.filter, after) if part]:
        params["fq"] = " AND ".join(conditions)
    if only_id:
        params["fl"] = "id"
    return _action_request(ENDPOINT, params)


def _action_request(endpoint, params):
    query = urllib.parse.urlencode(params)
    return _request(endpoint + "?" + query, "application/json")


def _request(url, accept, body=None):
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


def fetch_bytes(url, deadline, *, limit, body=None):
    """Return an answer of any type, or give up exactly at the deadline."""
    request = _request(url, "*/*", body)
    return bytes(_read_page(request, deadline, kind=None, limit=limit))


def fetch_file(url, deadline, *, limit):
    """Return the bytes of one file from the site."""
    deadline = min(deadline, time.monotonic() + FILE_TIMEOUT_SECONDS)
    # CKAN can give a Unicode path with some parts already escaped.
    target = urllib.parse.quote(url, safe=":/%:@!$&'()*+,;=")
    return fetch_bytes(target, deadline, limit=limit)


def fetch_page(after_id, rows, deadline, **options):
    return _fetch_result(_page_request(after_id, rows, **options), deadline)


def _public_record(record):
    # Mapped fields such as resources.language must see the same files
    # as the catalog, including during admission and reconciliation.
    if isinstance(record, dict):
        record = metadata.public_package(record)
    return SITE.translate(record)


def _fetch_package(identifier, deadline):
    endpoint = ENDPOINT.rsplit("/", 1)[0] + "/package_show"
    request = _action_request(endpoint, {"id": identifier})
    return _public_record(_fetch_result(request, deadline))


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


class Pace:
    """Leave a pause between the end of a request and the next start."""

    def __init__(self, seconds=REQUEST_INTERVAL_SECONDS):
        self.seconds = seconds
        self.next_request = -math.inf

    def wait_from_now(self):
        self.next_request = time.monotonic() + self.seconds

    def fetch(self, request, *args, deadline, **options):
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


def _paced_fetches():
    fetch = Pace().fetch
    return (
        lambda after_id, rows, deadline, **options: fetch(
            fetch_page, after_id, rows, deadline=deadline, **options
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
    if type(count) is int and count > policy.MAX_ROWS:
        raise MetadataSourceError(
            f"CKAN returned {count} datasets. Set site.filter to select "
            f"at most {policy.MAX_ROWS}.",
            code="source_catalog_too_large",
        )
    if (
        type(count) is not int
        or count < 0
        or not isinstance(items, list)
        or len(items) > min(count, rows)
    ):
        raise MetadataSourceError(
            "incomplete or oversized CKAN page", code="source_incomplete"
        )
    return count, [_public_record(item) for item in items]


class _Pages:
    """Read pages, and smaller ones where a full page would be too large."""

    def __init__(self, fetch, rows):
        self.fetch, self.rows = fetch, rows
        # So many of the next records don't fit into one page together.
        self.crowded = 0

    def read(self, cursor, deadline):
        """Return the count, the records, and whether they are only an ID.

        A record that is too large even alone comes back as its ID.
        """
        while True:
            rows = (self.crowded + 1) // 2 or self.rows
            try:
                page = self.fetch(cursor, rows, deadline)
            except MetadataSourceError as error:
                if error.code != "source_page_limit":
                    raise
                if rows > 1:
                    self.crowded = rows
                    continue
                self.crowded = 0
                page = self.fetch(cursor, 1, deadline, only_id=True)
                count, items = _page_items(page, 1)
                # The request already leaves out records that aren't public.
                public = {"private": False, "state": "active"}
                return count, [{**item, **public} for item in items], True
            count, items = _page_items(page, rows)
            self.crowded = max(0, self.crowded - len(items))
            return count, items, False


def _record_id(item):
    """Give the ID of a public record. Any other stops the download."""
    record = item if isinstance(item, dict) else {}
    identifier = str(record.get("id")).lower()
    # CKAN shows an anonymous reader only public records. Another one means
    # that something is wrong at the source.
    if (
        not CKAN_UUID.fullmatch(identifier)
        or record.get("private") is not False
        or record.get("state") != "active"
    ):
        raise MetadataSourceError(
            "invalid CKAN record",
            code="source_record_invalid",
            identifier=identifier,
        )
    return identifier


def _refusal(item, identifier):
    """Say why the catalog can't take a record, without its contents."""
    try:
        metadata.normalize_package(item, {}, shape_codes=())
    except policy.BundleError as error:
        return str(error).replace(identifier, "<id>")
    return None


def _append_page(
    records, items, seen, skipped, previous_id, expanded, *, only_id=False
):
    if len(seen) + len(items) > policy.MAX_ROWS:
        raise MetadataSourceError(
            "CKAN snapshot exceeds its row limit",
            code="source_snapshot_limit",
        )
    for item in items:
        line_bytes = len(canonical(item)) + 1
        identifier = _record_id(item)
        oversized = only_id or line_bytes > policy.MAX_LINE_BYTES
        reason = OVERSIZED if oversized else _refusal(item, identifier)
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
        if reason:
            skipped[identifier] = reason
        else:
            records.append(item)
    return previous_id, expanded


def _skip_report(skipped, scanned):
    """Count the skipped records, and list the first ones."""
    report = {"scanned_count": scanned}
    oversized = sorted(k for k, why in skipped.items() if why == OVERSIZED)
    if oversized:
        report["oversized_records"] = len(oversized)
        report["oversized_record_ids"] = oversized[:20]
    refused = sorted(skipped.keys() - oversized)
    if refused:
        report["refused_records"] = len(refused)
        report["refused_record_ids"] = refused[:20]
        report["refused_reasons"] = dict(Counter(map(skipped.get, refused)))
    return report


def forget(checks, identifier):
    """Take the ID of a record that isn't public out of the checks."""
    for check in checks or ():
        for name in ("oversized_record_ids", "refused_record_ids"):
            if identifier in check.get(name, ()):
                check[name].remove(identifier)


def _scan(fetch, deadline, rows, seen, skipped):
    """Read all pages, and return the records and the range of the count."""
    records, cursor, expanded = [], "", 0
    min_total, max_total = math.inf, 0
    pages = _Pages(fetch, rows)
    while True:
        if time.monotonic() >= deadline:
            raise MetadataSourceError(
                "refresh deadline exceeded", code="timeout"
            )
        count, items, only_id = pages.read(cursor or None, deadline)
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
            records, items, seen, skipped, cursor, expanded, only_id=only_id
        )
    if len(skipped) > max(5, len(seen) // 50):
        raise MetadataSourceError(
            "Too many invalid CKAN records. Check site.types, site.fields "
            "and the refusal counts.",
            code="source_record_invalid",
        )
    if not records:
        raise MetadataSourceError(
            "CKAN returned an empty snapshot", code="source_incomplete"
        )
    return records, min_total, max_total


def collect(fetch, deadline, *, rows=PAGE_ROWS, skipped=None):
    if type(rows) is not int or not 1 <= rows <= PAGE_ROWS:
        raise MetadataSourceError("page size exceeds its cap")
    if skipped is None:
        skipped = {}
    seen: set[str] = set()
    try:
        records, lowest, highest = _scan(fetch, deadline, rows, seen, skipped)
    except (ValueError, OSError, http.client.HTTPException) as error:
        if skipped:
            vars(error)["count_checks"] = [_skip_report(skipped, len(seen))]
        raise
    scanned = len(seen)
    return records, {
        **_skip_report(skipped, scanned),
        "min_delta": lowest - scanned,
        "max_delta": highest - scanned,
        "tolerance": max(5, scanned // 200),
    }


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
    # Prose cleanup alone loses both unusable labels and flags like isopen.
    choices = tuple(
        (choice.declared_labels(item), choice.declared_groups(item))
        for choice in CHOICES
    )
    return canonical(corpus), resources, choices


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

        # A direct lookup can't tell whether a record passes the filter.
        show = None if SITE.filter else fetch_one

    first_skipped, second_skipped = {}, {}
    first, first_check = collect(fetch, deadline, skipped=first_skipped)
    checks = [first_check]
    first_digest = records_digest(first)
    try:
        second, second_check = collect(fetch, deadline, skipped=second_skipped)
    except (ValueError, OSError, http.client.HTTPException) as error:
        failed = getattr(error, "count_checks", None) or []
        vars(error)["count_checks"] = checks + failed
        raise
    checks.append(second_check)
    if first_skipped != second_skipped:
        raise MetadataSourceError(
            "CKAN skipped records changed between scans",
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
