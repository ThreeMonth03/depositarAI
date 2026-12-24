"""Check what the reader says about a CSV or PDF file."""

from __future__ import annotations

import re

EXTRACTOR_SCHEMA_VERSION = 1
MAX_INPUT_BYTES = 16 * 1024**2
MAX_REPORT_BYTES = 512 * 1024
MAX_TEXT_CHARS = 65536
MAX_COLUMNS = 256
MAX_COLUMN_CHARS = 512
MAX_COLUMN_TOTAL_CHARS = 8192
MAX_ROWS_OBSERVED = 10000
HEADER_POLICIES = frozenset({"first_record", "absent"})
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_MIME = re.compile(r"[a-z0-9][a-z0-9.+_-]*/[a-z0-9][a-z0-9.+_-]*\Z")
_REPORT_KEYS = frozenset(
    {
        "schema_version",
        "status",
        "detected_mime",
        "input_sha256",
        "columns",
        "text",
        "text_truncated",
        "rows_observed",
        "rows_complete",
        "may_require_ocr",
    }
)


class ExtractorError(ValueError):
    """A fixed diagnostic without resource bytes or Docker output."""


def _string(value, maximum):
    if type(value) is not str or len(value) > maximum or "\x00" in value:
        raise ExtractorError("document_extractor_report_invalid")
    try:
        value.encode("utf-8", "strict")
    except UnicodeError:
        raise ExtractorError("document_extractor_report_invalid") from None


def _validate_fields(value):
    """Check the closed report fields and their resource bounds."""
    error = "document_extractor_report_invalid"
    if type(value) is not dict or set(value) != _REPORT_KEYS:
        raise ExtractorError(error)
    if (
        type(value["schema_version"]) is not int
        or value["schema_version"] != EXTRACTOR_SCHEMA_VERSION
        or type(value["status"]) is not str
        or value["status"]
        not in {"ok", "empty_text", "unsupported_format", "parse_error"}
    ):
        raise ExtractorError(error)
    mime = value["detected_mime"]
    _string(mime, 128)
    if mime and _MIME.fullmatch(mime) is None:
        raise ExtractorError(error)
    if type(value["input_sha256"]) is not str or not _HEX.fullmatch(
        value["input_sha256"]
    ):
        raise ExtractorError(error)
    columns = value["columns"]
    if type(columns) is not list or len(columns) > MAX_COLUMNS:
        raise ExtractorError(error)
    for column in columns:
        _string(column, MAX_COLUMN_CHARS)
    if sum(map(len, columns)) > MAX_COLUMN_TOTAL_CHARS:
        raise ExtractorError(error)
    _string(value["text"], MAX_TEXT_CHARS)
    if (
        type(value["text_truncated"]) is not bool
        or type(value["may_require_ocr"]) is not bool
        or value["rows_complete"] is not False
    ):
        raise ExtractorError(error)
    rows = value["rows_observed"]
    if rows is not None and (
        type(rows) is not int or not 0 <= rows <= MAX_ROWS_OBSERVED
    ):
        raise ExtractorError(error)
    return mime, columns, rows


def _validate_content(value, status, mime, columns, rows):
    """Check status-dependent content, PDF fields and OCR semantics."""
    error = "document_extractor_report_invalid"
    if status in {"unsupported_format", "parse_error"}:
        if (
            columns
            or value["text"]
            or value["text_truncated"]
            or rows is not None
            or value["may_require_ocr"]
        ):
            raise ExtractorError(error)
    else:
        if mime not in {"text/csv", "text/plain", "application/pdf"}:
            raise ExtractorError(error)
        usable = bool(value["text"].strip() or any(c.strip() for c in columns))
        if (status == "ok") != usable:
            raise ExtractorError(error)
        if status == "empty_text" and columns:
            raise ExtractorError(error)
        if mime == "application/pdf" and (columns or rows is not None):
            raise ExtractorError(error)
    if value["may_require_ocr"] != (
        status == "empty_text" and mime == "application/pdf"
    ):
        raise ExtractorError(error)


def validate_report(value, *, expected_format=None, header_policy=None):
    """Validate the closed output contract, including empty-content
    semantics.
    """
    error = "document_extractor_report_invalid"
    if (
        expected_format is not None
        and (
            type(expected_format) is not str
            or expected_format not in {"CSV", "PDF"}
        )
    ) or (
        header_policy is not None
        and (
            type(header_policy) is not str
            or header_policy not in HEADER_POLICIES
        )
    ):
        raise ExtractorError(error)
    mime, columns, rows = _validate_fields(value)
    status = value["status"]
    _validate_content(value, status, mime, columns, rows)
    if header_policy == "absent" and columns:
        raise ExtractorError(error)
    if expected_format is not None and status in {"ok", "empty_text"}:
        allowed = (
            {"text/csv", "text/plain"}
            if expected_format == "CSV"
            else {"application/pdf"}
        )
        if mime not in allowed:
            raise ExtractorError(error)
    return {**value, "columns": list(columns)}
