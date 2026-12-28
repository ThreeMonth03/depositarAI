"""Read one ordered CKAN scan and account for every skipped record."""

from __future__ import annotations

import http.client
import math
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from depositarai.catalog import metadata
from depositarai.catalog.build import policy
from depositarai.ckan_ids import CKAN_UUID
from depositarai.serialization import compact_json

from .ckan import public_record
from .errors import MetadataSourceError

PAGE_ROWS = 500
OVERSIZED = "oversized"

PageFetch = Callable[..., dict[str, Any]]


def _page_items(
    page: Mapping[str, Any], rows: int, losses: dict[str, set[str]] | None
):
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
    return count, [public_record(item, losses) for item in items]


class _Pages:
    """Read pages, and smaller ones where a full page would be too large."""

    def __init__(
        self, fetch: PageFetch, rows: int, losses: dict[str, set[str]] | None
    ):
        self.fetch, self.rows = fetch, rows
        self.losses = losses
        # So many of the next records don't fit into one page together.
        self.crowded = 0

    def read(self, cursor: str | None, deadline: float):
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
                count, items = _page_items(page, 1, None)
                # The short reply can leave these two fields out, because the
                # request asks for public records. If it has them, they count.
                public = {"private": False, "state": "active"}
                return count, [{**public, **item} for item in items], True
            count, items = _page_items(page, rows, self.losses)
            self.crowded = max(0, self.crowded - len(items))
            return count, items, False


def _record_id(item: Any):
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


def _refusal(item: Mapping[str, Any], identifier: str):
    """Say why the catalog can't take a record, without its contents."""
    try:
        metadata.normalize_package(item, {}, shape_codes=())
    except policy.BundleError as error:
        return str(error).replace(identifier, "<id>")
    return None


def _append_page(
    records: list[dict[str, Any]],
    items: Sequence[dict[str, Any]],
    seen: set[str],
    skipped: dict[str, str],
    previous_id: str,
    expanded: int,
    *,
    only_id: bool,
):
    if len(seen) + len(items) > policy.MAX_ROWS:
        raise MetadataSourceError(
            "CKAN snapshot exceeds its row limit",
            code="source_snapshot_limit",
        )
    for item in items:
        line_bytes = len(compact_json(item)) + 1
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


def _skip_report(skipped: Mapping[str, str], scanned: int):
    """Count the skipped records, and list the first ones."""
    report: dict[str, Any] = {"scanned_count": scanned}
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


def forget(checks: Sequence[Mapping[str, Any]] | None, identifier: str | None):
    """Take the ID of a record that isn't public out of the checks."""
    for check in checks or ():
        for name in ("oversized_record_ids", "refused_record_ids"):
            if identifier in check.get(name, ()):
                check[name].remove(identifier)


def _scan(
    pages: _Pages,
    deadline: float,
    seen: set[str],
    skipped: dict[str, str],
):
    """Read all pages, and return the records and the range of the count."""
    records: list[dict[str, Any]] = []
    cursor, expanded = "", 0
    min_total, max_total = math.inf, 0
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


def collect(
    fetch: PageFetch,
    deadline: float,
    *,
    rows: int = PAGE_ROWS,
    skipped: dict[str, str] | None = None,
    losses: dict[str, set[str]] | None = None,
):
    if type(rows) is not int or not 1 <= rows <= PAGE_ROWS:
        raise MetadataSourceError("page size exceeds its cap")
    if skipped is None:
        skipped = {}
    seen: set[str] = set()
    try:
        pages = _Pages(fetch, rows, losses)
        records, lowest, highest = _scan(pages, deadline, seen, skipped)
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
