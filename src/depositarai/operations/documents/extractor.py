"""Validate the CSV and PDF reader reports."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from depositarai.catalog.resources import MAX_CSV_COLUMNS, validate_csv_read

EXTRACTOR_SCHEMA_VERSION = 1
# Main.java and Service.java have the same limit.
MAX_INPUT_BYTES = 64 * 1024**2
MAX_REPORT_BYTES = 512 * 1024
MAX_TEXT_CHARS = 65536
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
    """A fixed diagnostic without file contents."""


def _string(value: str, maximum: int):
    if type(value) is not str or len(value) > maximum or "\x00" in value:
        raise ExtractorError("document_extractor_report_invalid")
    try:
        value.encode("utf-8", "strict")
    except UnicodeError:
        raise ExtractorError("document_extractor_report_invalid") from None


def _validate_fields(value: Mapping[str, Any]):
    """Check the closed report fields and their resource bounds."""
    error = "document_extractor_report_invalid"
    if type(value) is not dict or set(value) not in (
        _REPORT_KEYS,
        _REPORT_KEYS | {"csv_read"},
        _REPORT_KEYS | {"page_count", "pages_with_text"},
        _REPORT_KEYS | {"password_required"},
        _REPORT_KEYS | {"time_cut"},
    ):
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
    if type(columns) is not list or len(columns) > MAX_CSV_COLUMNS:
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


def _validate_content(
    value: Mapping[str, Any],
    status: str,
    mime: str,
    columns: list[str],
    rows: int | None,
):
    """Check status-dependent content, PDF fields and OCR semantics."""
    error = "document_extractor_report_invalid"
    if status in {"unsupported_format", "parse_error"}:
        if columns or value["text"] or value["text_truncated"]:
            raise ExtractorError(error)
        if (
            rows is not None
            or value["may_require_ocr"]
            or "page_count" in value
        ):
            raise ExtractorError(error)
        return

    if mime not in {"text/csv", "text/plain", "application/pdf"}:
        raise ExtractorError(error)
    usable = bool(value["text"].strip() or any(c.strip() for c in columns))
    if (status == "ok") != usable:
        raise ExtractorError(error)
    if status == "empty_text" and columns:
        raise ExtractorError(error)
    if mime == "application/pdf" and (columns or rows is not None):
        raise ExtractorError(error)
    _validate_coverage(value, status, mime)


def _validate_coverage(value: Mapping[str, Any], status: str, mime: str):
    if "time_cut" in value and (
        value["time_cut"] is not True
        or mime != "application/pdf"
        or status != "ok"
        or not value["text_truncated"]
    ):
        raise ExtractorError("document_extractor_report_invalid")
    if "page_count" not in value:
        if value["may_require_ocr"] != (
            status == "empty_text" and mime == "application/pdf"
        ):
            raise ExtractorError("document_extractor_report_invalid")
        return
    pages, with_text = value["page_count"], value["pages_with_text"]
    if (
        mime != "application/pdf"
        or status not in {"ok", "empty_text"}
        or value["text_truncated"]
        or type(pages) is not int
        or type(with_text) is not int
        or not 0 <= with_text <= pages <= 2**31 - 1
        or (status == "ok") != (with_text > 0)
        or value["may_require_ocr"] != (with_text < pages or not pages)
    ):
        raise ExtractorError("document_extractor_report_invalid")


def _csv_read(value: Mapping[str, Any], columns: list[str]):
    error = "document_extractor_report_invalid"
    facts = value["csv_read"]
    if (
        type(facts) is not dict
        or facts.get("input_sha256") != value["input_sha256"]
    ):
        raise ExtractorError(error)
    settings = dict(facts)
    del settings["input_sha256"]
    try:
        settings = validate_csv_read(settings)
    except ValueError:
        raise ExtractorError(error) from None
    if (
        not columns
        or len(columns) != settings["column_count"]
        or settings["certain"]
        and (
            (value["rows_observed"] or 0) < 2
            or any(not name.strip() for name in columns)
            or len(set(columns)) != len(columns)
        )
    ):
        raise ExtractorError(error)
    return {**settings, "input_sha256": value["input_sha256"]}


def validate_report(
    value: Mapping[str, Any],
    *,
    expected_format: str | None = None,
    header_policy: str | None = None,
):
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
    if "password_required" in value:
        _validate_password_error(value, expected_format)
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
    result = {**value, "columns": list(columns)}
    if "csv_read" in value:
        result["csv_read"] = _csv_read(value, columns)
    return result


def _validate_password_error(value: Mapping[str, Any], expected: str | None):
    if (
        value["password_required"] is not True
        or value["status"] != "parse_error"
        or value["detected_mime"] != "application/pdf"
        or expected == "CSV"
    ):
        raise ExtractorError("document_extractor_report_invalid")
