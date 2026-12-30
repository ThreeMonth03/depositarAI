"""Verify two full scans and resolve bounded membership differences."""

from __future__ import annotations

import hashlib
import http.client
import math
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from depositarai.catalog import metadata
from depositarai.catalog.build import policy
from depositarai.catalog.choices import CHOICES
from depositarai.catalog.presentation import (
    declared_identifiers,
    display_row,
    presentation_digest,
)
from depositarai.serialization import compact_json
from depositarai.site import SITE

from . import ckan, scan
from .errors import MetadataSourceError
from .transport import Pace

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


class Reconciliation:
    """Keep direct lookup decisions across attempts of one download.

    Afterwards, it also says what the accepted scans lost, by dataset ID.
    """

    def __init__(self):
        self.unconfirmed: set[str] = set()
        self.confirmed: list[str] = []
        self.losses: dict[str, set[str]] = {}
        # Public records that the catalog can't take. The report names only
        # the first ones.
        self.skipped: frozenset[str] = frozenset()


def is_timestamp(value: Any):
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


def paced_fetches(deadline: float):
    pace = Pace()

    def page(
        after_id: str | None, rows: int, deadline: float, **options: bool
    ):
        return pace.fetch(
            ckan.fetch_page, after_id, rows, deadline=deadline, **options
        )

    def package(identifier: str):
        return pace.fetch(ckan.fetch_package, identifier, deadline=deadline)

    # A direct lookup cannot tell whether a record passes the filter.
    return page, None if SITE.filter else package


def records_digest(records: Sequence[Mapping[str, Any]]):
    digest = hashlib.sha256()
    for item in records:
        digest.update(compact_json(item) + b"\n")
    return digest.hexdigest()


def stored_record(item: Mapping[str, Any]):
    _, _, corpus = metadata.normalize_package(item, {}, shape_codes=())
    # Profile reuse also consults source fields before text normalization.
    resources = sorted(
        compact_json([resource.get(field) for field in PROFILE_SOURCE_FIELDS])
        for resource in item.get("resources") or ()
    )
    # Prose cleanup alone loses both unusable labels and flags like isopen.
    choices = tuple(
        (choice.declared_labels(item), choice.declared_groups(item))
        for choice in CHOICES
    )
    identifiers = tuple(declared_identifiers(item))
    presentation = presentation_digest(
        display_row(corpus, item, identifiers), identifiers, ()
    )
    return compact_json(corpus), resources, choices, presentation


def _confirm_record(
    identifier: str,
    scanned: Mapping[str, Any],
    show: Callable[[str], dict[str, Any]],
    refused: MetadataSourceError,
    unconfirmed: set[str],
):
    unconfirmed.add(identifier)
    try:
        # Normalization enforces active, public dataset admission and identity.
        confirmed = stored_record(show(identifier))
    except (ValueError, OSError, http.client.HTTPException):
        raise refused from None
    if confirmed != stored_record(scanned):
        raise MetadataSourceError(
            "CKAN dataset details differ from the scan",
            code="source_content_changed",
            count_checks=refused.count_checks,
        )
    unconfirmed.discard(identifier)


def _compare_scans(
    first: list[dict[str, Any]],
    first_digest: str,
    second: list[dict[str, Any]],
    checks: list[dict[str, Any]],
    show: Callable[[str], dict[str, Any]] | None,
    unconfirmed: set[str],
):
    if len(first) == len(second) and first_digest == records_digest(second):
        return first, []

    left, right = (
        {row["id"].casefold(): row for row in rows} for rows in (first, second)
    )
    if any(
        compact_json(left[key]) != compact_json(right[key])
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
        or sum(len(compact_json(row)) + 1 for row in records)
        > policy.MAX_EXPANDED_BYTES
    ):
        raise refused
    return records, disputed


def stable_download(
    deadline: float,
    fetch: scan.PageFetch | None = None,
    *,
    reconciliation: Reconciliation | None = None,
):
    if reconciliation is None:
        reconciliation = Reconciliation()
    show: Callable[[str], dict[str, Any]] | None = None
    if fetch is None:
        fetch, show = paced_fetches(deadline)

    first_skipped, second_skipped = {}, {}
    losses: dict[str, set[str]] = {}
    first, first_check = scan.collect(
        fetch, deadline, skipped=first_skipped, losses=losses
    )
    checks = [first_check]
    first_digest = records_digest(first)
    try:
        second, second_check = scan.collect(
            fetch, deadline, skipped=second_skipped, losses=losses
        )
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
    for check in checks:
        if max(-check["min_delta"], check["max_delta"]) > check["tolerance"]:
            raise MetadataSourceError(
                "CKAN count differs from the scan beyond tolerance",
                code="source_count_changed",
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
    # Only admitted rows in this pair can contribute to the report.
    reconciliation.losses = {
        row["id"]: losses[row["id"]] for row in records if row["id"] in losses
    }
    reconciliation.skipped = frozenset(second_skipped)
    return records, checks


def observed_download(
    deadline: float,
    fetch: scan.PageFetch | None = None,
    *,
    reconciliation: Reconciliation | None = None,
):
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
