"""Say in words why a sync failed, for each code."""

from __future__ import annotations

import urllib.error
from typing import Any

from depositarai.catalog.build import policy

from . import storage
from .download import Download, MetadataDownloadError
from .errors import MetadataSourceError
from .evidence import ObservationError

FAILURE_DESCRIPTIONS = {
    "source_catalog_too_large": (
        f"Set site.filter to select at most {policy.MAX_ROWS} datasets."
    ),
    "timeout": "Metadata download timed out or the sync budget expired.",
    "source_incomplete": "The source page was incomplete or oversized.",
    "source_page_missing": "An empty source page reported remaining datasets.",
    "source_count_changed": "The dataset count changed during download.",
    "source_content_changed": "Metadata differed between complete scans.",
    "source_http_5xx": "The metadata source returned a server error.",
    "source_connection_failed": "The metadata source connection failed.",
    "source_http_status": "The source returned an unexpected HTTP status.",
    "source_http_headers": "Source response headers failed validation.",
    "source_page_limit": "The source page failed its byte limit check.",
    "source_tls_certificate": "Source TLS certificate verification failed.",
    "source_json_invalid": "The source response failed strict JSON decoding.",
    "source_action_failed": "The source action did not report success.",
    "source_page_invalid": "The source result was not a page object.",
    "source_record_invalid": (
        "Check for a missing ID, a non-public record or too many refusals. "
        "See the refusal counts and check site.types and site.fields."
    ),
    "source_id_order": "Source dataset IDs repeated or were out of order.",
    "source_snapshot_limit": "The source snapshot exceeded a dataset limit.",
    "source_invalid": "The source response failed validation.",
    "clock_invalid": "The operator clock returned an invalid timestamp.",
    "clock_reversed": "The operator clock moved backward during observation.",
    "clock_future": "Retained source evidence has a future timestamp.",
    "evidence_invalid": "Source observation evidence failed validation.",
    "io_failure": "Metadata sync could not complete an I/O operation.",
    "sync_invalid": "Metadata sync inputs or local records failed validation.",
    "unexpected_failure": "Metadata sync failed unexpectedly.",
}


def _failure_details(error: Exception):
    if isinstance(error, (MetadataSourceError, ObservationError)):
        code = error.code
        if type(code) is not str or code not in FAILURE_DESCRIPTIONS:
            code = "source_invalid"
        label = (
            "MetadataSourceError"
            if isinstance(error, MetadataSourceError)
            else "ObservationError"
        )
        return code, label
    if isinstance(error, TimeoutError) or (
        isinstance(error, urllib.error.URLError)
        and isinstance(error.reason, TimeoutError)
    ):
        return "timeout", "TimeoutError"
    if isinstance(error, OSError):
        return "io_failure", "OSError"
    if isinstance(error, ValueError):
        label = (
            "SyncError"
            if isinstance(error, storage.SyncError)
            else "ValueError"
        )
        return "sync_invalid", label
    return "unexpected_failure", "Exception"


def failure_diagnostic(error: Exception):
    """Return closed fields for a sync failure, without exception text."""
    code, _ = _failure_details(error)
    fields: dict[str, Any] = {
        "error_code": code,
        "error_description": FAILURE_DESCRIPTIONS[code],
    }
    download = getattr(error, "_metadata_download", None)
    if type(download) is Download:
        return {**fields, **download.receipt_fields()}
    if type(error) is MetadataSourceError:
        fields.update(retry_count=0, retry_reasons=[])
    checks = getattr(error, "count_checks", None)
    if checks is not None:
        fields["source_count_checks"] = checks
    return fields


def known_failure_diagnostic(error: Exception):
    if type(error) in (
        MetadataSourceError,
        MetadataDownloadError,
        ObservationError,
    ):
        return failure_diagnostic(error)
    return {}


def record_failure(run_fd: int, error: Exception, download: Download):
    vars(error)["_metadata_download"] = download
    code, error_type = _failure_details(error)
    storage.write_record(
        run_fd,
        "failure.json",
        {
            "schema_version": 2,
            "status": "quarantined",
            "error_type": error_type,
            "failure_code": code,
            "error_description": FAILURE_DESCRIPTIONS[code],
            **download.receipt_fields(),
            "promotion_allowed": False,
            "live_index_modified": False,
        },
    )
