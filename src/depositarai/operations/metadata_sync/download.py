"""Retry whole scan pairs within the download budget."""

from __future__ import annotations

import random
import time
import urllib.error
from http.client import HTTPException, IncompleteRead
from ssl import SSLCertVerificationError
from typing import Any

from . import scan, scan_pair
from .errors import MetadataSourceError
from .transport import REQUEST_INTERVAL_SECONDS

CONSISTENCY_RETRY_DELAYS = ((120, 150), (240, 270))
MAX_RETRIES = len(CONSISTENCY_RETRY_DELAYS)
# About 155 seconds of answers, as measured, plus 17 pauses of ten.
FULL_SCAN_PAIR_SECONDS = 325
# Room for three pairs, their short waits and some direct lookups.
DOWNLOAD_BUDGET_SECONDS = 1080
RETRY_DOWNLOAD_BUDGET_SECONDS = DOWNLOAD_BUDGET_SECONDS + sum(
    upper for _, upper in CONSISTENCY_RETRY_DELAYS
)
LOCAL_BUILD_BUDGET_SECONDS = 95
CONSISTENCY_RETRY_CODES = frozenset(
    {"source_count_changed", "source_content_changed"}
)
RETRYABLE_CODES = CONSISTENCY_RETRY_CODES | frozenset(
    {
        "timeout",
        "source_page_missing",
        "source_http_5xx",
        "source_connection_failed",
    }
)


class MetadataDownloadError(MetadataSourceError):
    def __init__(self, code: str, download: Download):
        super().__init__(
            "metadata download failed",
            code=code,
            count_checks=download.count_checks,
        )
        self._metadata_download = download


def _download_error_code(error: Exception):
    if isinstance(error, MetadataSourceError):
        return error.code
    if isinstance(error, urllib.error.HTTPError):
        error.close()
        if 500 <= error.code <= 599:
            return "source_http_5xx"
        return "source_http_status"
    reason = (
        error.reason if isinstance(error, urllib.error.URLError) else error
    )
    if isinstance(reason, SSLCertVerificationError):
        return "source_tls_certificate"
    if isinstance(reason, TimeoutError):
        return "timeout"
    if isinstance(error, (OSError, IncompleteRead)):
        return "source_connection_failed"
    return "source_invalid"


class Download:
    """Acquire both scans from the beginning on each attempt."""

    def __init__(
        self,
        deadline: float,
        *,
        retry: bool,
        reconciliation: scan_pair.Reconciliation | None = None,
    ):
        self.deadline = deadline
        self.retry = retry
        self.retry_reasons: list[dict[str, Any]] = []
        self.count_checks: list[dict[str, Any]] | None = None
        self.http_status: int | None = None
        self.reconciliation = reconciliation or scan_pair.Reconciliation()

    def acquire(self, fetch: scan.PageFetch | None):
        while True:
            started = time.monotonic()
            self.http_status = None
            try:
                found = scan_pair.observed_download(
                    self.deadline, fetch, reconciliation=self.reconciliation
                )
                records, interval, self.count_checks = found
            except (ValueError, OSError, HTTPException) as error:
                checks = getattr(error, "count_checks", None)
                if checks is not None:
                    self.count_checks = checks
                self.http_status = getattr(error, "http_status", None)
                identifier = getattr(error, "identifier", None)
                scan.forget(self.count_checks, identifier)
                if not self.retry:
                    raise
                elapsed = time.monotonic() - started
                code = _download_error_code(error)
                if not self._wait_to_retry(code):
                    raise MetadataDownloadError(code, self) from None
                self.retry_reasons.append(
                    {
                        "attempt": len(self.retry_reasons) + 1,
                        "error_code": code,
                        "elapsed_seconds": round(elapsed, 3),
                    }
                )
            else:
                return records, interval

    def receipt_fields(self):
        fields = {
            "retry_count": len(self.retry_reasons),
            "retry_reasons": self.retry_reasons,
            "source_count_checks": self.count_checks,
            "http_status": self.http_status,
        }
        return {k: v for k, v in fields.items() if v is not None}

    def _wait_to_retry(self, code: str):
        retries = len(self.retry_reasons)
        if code not in RETRYABLE_CODES or retries >= MAX_RETRIES:
            return False
        if code in CONSISTENCY_RETRY_CODES:
            delay = random.uniform(*CONSISTENCY_RETRY_DELAYS[retries])
            reserve = FULL_SCAN_PAIR_SECONDS
        else:
            maximum = 2**retries
            delay = random.uniform(maximum / 2, maximum)
            delay += REQUEST_INTERVAL_SECONDS
            reserve = 0
        if time.monotonic() + delay + reserve >= self.deadline:
            return False
        time.sleep(delay)
        return time.monotonic() + reserve < self.deadline
