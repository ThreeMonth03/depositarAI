"""Bounded, anonymous public metadata download; never fetch dataset
resources.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
import urllib.parse
import urllib.request

from search.catalog.build import codec, normalize, policy


ENDPOINT = "https://data.depositar.io/api/3/action/package_search"
MAX_PAGE_BYTES = 8 * 1024**2
PAGE_ROWS = 100
DEADLINE_SECONDS = 600
REQUEST_INTERVAL_SECONDS = 0.5


class MetadataSourceError(ValueError):
    """Fixed operator diagnostics, never body-derived remote error messages."""

    def __init__(self, message, *, code="source_invalid", count_checks=None):
        super().__init__(message)
        self.code = code
        self.count_checks = count_checks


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
        raise MetadataSourceError("CKAN redirects are not accepted")


def _response_body(response, deadline):
    """Read one bounded response before its owning context closes."""
    if (
        response.status != 200
        or response.headers.get_content_type() != "application/json"
        or response.headers.get("Content-Encoding", "identity") != "identity"
    ):
        raise MetadataSourceError("unexpected CKAN response headers")
    declared = response.headers.get("Content-Length")
    if declared is not None and (
        not declared.isdecimal() or int(declared) > MAX_PAGE_BYTES
    ):
        raise MetadataSourceError("CKAN page exceeds its byte limit")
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
            raise MetadataSourceError("CKAN page exceeds its byte limit")
    if declared is not None and int(declared) != len(raw):
        raise MetadataSourceError(
            "CKAN response body is truncated", code="source_incomplete"
        )
    return raw


def fetch_page(after_id, rows, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise MetadataSourceError("refresh deadline exceeded", code="timeout")
    params = {
        "include_private": "false",
        "sort": "id asc",
        "rows": rows,
    }
    if after_id is not None:
        # The previous page's validated CKAN UUID is a Solr range literal.
        params["fq"] = f"id:{{{after_id} TO *]"
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(
        ENDPOINT + "?" + query,
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "User-Agent": "depositar-public-metadata-sync/1",
        },
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), NoRedirect()
    )
    with opener.open(request, timeout=min(30, remaining)) as response:
        raw = _response_body(response, deadline)
    payload = strict_json(bytes(raw))
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise MetadataSourceError("CKAN action failed")
    result = payload.get("result")
    if not isinstance(result, dict):
        raise MetadataSourceError("CKAN returned an invalid page")
    return result


def _paced_fetch():
    next_request = -math.inf

    def fetch(after_id, rows, deadline):
        nonlocal next_request
        wait = next_request - time.monotonic()
        if next_request >= deadline:
            raise MetadataSourceError(
                "refresh deadline exceeded", code="timeout"
            )
        if wait > 0:
            time.sleep(wait)
        try:
            return fetch_page(after_id, rows, deadline)
        finally:
            next_request = time.monotonic() + REQUEST_INTERVAL_SECONDS

    return fetch


def _page_items(page, rows):
    """Validate one page before adding its records to the scan."""
    if not isinstance(page, dict):
        raise MetadataSourceError("CKAN returned an invalid page")
    count, items = page.get("count"), page.get("results")
    if (
        type(count) is not int
        or not 0 <= count <= policy.MAX_ROWS
        or not isinstance(items, list)
        or len(items) > rows
    ):
        raise MetadataSourceError(
            "incomplete or oversized CKAN page", code="source_incomplete"
        )
    return count, items


def _append_page(records, items, seen, previous_id, expanded):
    if len(records) + len(items) > policy.MAX_ROWS:
        raise MetadataSourceError("CKAN snapshot exceeds its row limit")
    for item in items:
        if not isinstance(item, dict):
            raise MetadataSourceError("invalid CKAN record")
        identifier, _, _ = normalize.normalize_package(item, {})
        raw_id = item["id"]
        if raw_id <= previous_id or identifier in seen:
            raise MetadataSourceError(
                "CKAN IDs are repeated or not in stable order"
            )
        line_bytes = len(canonical(item)) + 1
        expanded += line_bytes
        if (
            line_bytes > policy.MAX_LINE_BYTES
            or expanded > policy.MAX_EXPANDED_BYTES
        ):
            raise MetadataSourceError("CKAN snapshot exceeds its byte limit")
        seen.add(identifier)
        records.append(item)
        previous_id = raw_id
    return previous_id, expanded


def collect(fetch, deadline, *, rows=PAGE_ROWS):
    if type(rows) is not int or not 1 <= rows <= PAGE_ROWS:
        raise MetadataSourceError("page size exceeds its cap")
    records, seen, cursor, expanded = [], set(), "", 0
    min_total, max_total = math.inf, 0
    while True:
        if time.monotonic() >= deadline:
            raise MetadataSourceError(
                "refresh deadline exceeded", code="timeout"
            )
        count, items = _page_items(fetch(cursor or None, rows, deadline), rows)
        # CKAN counts only matches after this page's exclusive lower bound.
        total = len(records) + count
        min_total, max_total = min(min_total, total), max(max_total, total)
        if not items:
            break
        cursor, expanded = _append_page(records, items, seen, cursor, expanded)
    scanned = len(records)
    if not scanned:
        raise MetadataSourceError(
            "CKAN returned an empty snapshot", code="source_incomplete"
        )
    return records, {
        "scanned_count": scanned,
        "min_delta": min_total - scanned,
        "max_delta": max_total - scanned,
        "tolerance": max(5, scanned // 200),
    }


def _check_count(checks):
    check = checks[-1]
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


def stable_download(deadline, fetch=None):
    if fetch is None:
        fetch = _paced_fetch()
    first, first_check = collect(fetch, deadline)
    checks = [first_check]
    _check_count(checks)
    first_digest = records_digest(first)
    second, second_check = collect(fetch, deadline)
    checks.append(second_check)
    _check_count(checks)
    if len(first) != len(second):
        raise MetadataSourceError(
            "CKAN count changed between complete scans",
            code="source_count_changed",
            count_checks=checks,
        )
    # Strict ID order and the full-record digest verify both membership and
    # metadata, including changes that leave the dataset count unchanged.
    if first_digest != records_digest(second):
        raise MetadataSourceError(
            "CKAN metadata changed between complete scans",
            code="source_content_changed",
            count_checks=checks,
        )
    if time.monotonic() >= deadline:
        raise MetadataSourceError("refresh deadline exceeded", code="timeout")
    return first, checks


def observed_download(deadline, fetch=None):
    """Return verified records, observation interval and count checks."""
    started = operator_time()
    records, checks = stable_download(deadline, fetch)
    completed = operator_time()
    if completed < started:
        raise MetadataSourceError(
            "operator observation clock reversed", code="clock_reversed"
        )
    if time.monotonic() >= deadline:
        raise MetadataSourceError("refresh deadline exceeded", code="timeout")
    return records, (started, completed), checks
