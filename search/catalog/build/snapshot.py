"""Read one bounded private JSONL snapshot without network access."""

from __future__ import annotations

import gzip
import json
import os
from typing import (
    Any,
    BinaryIO,
    Dict,
    List,
    Tuple,
)

from . import codec, policy, storage


def _check_line_admission(
    line: bytes, line_number: int, expanded: int
) -> None:
    """Apply the size limits and the blank-line rule to one raw line."""

    if len(line) > policy.MAX_LINE_BYTES:
        raise policy.BundleError(
            "source line %d exceeds the line-size limit" % line_number
        )
    if expanded > policy.MAX_EXPANDED_BYTES:
        raise policy.BundleError("source exceeds the expanded-size limit")
    if not line.strip():
        raise policy.BundleError("blank JSON Lines records are not allowed")


def _decode_record(line: bytes, line_number: int) -> Dict[str, Any]:
    """Decode one admitted line into a strict JSON object."""

    codec.check_json_nesting(line)
    try:
        text = line.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise policy.BundleError(
            "source line %d is not strict UTF-8" % line_number
        ) from exc
    try:
        value = json.loads(
            text,
            parse_constant=codec.reject_json_constant,
            parse_int=codec.parse_json_int,
            parse_float=codec.parse_json_float,
            object_pairs_hook=codec.unique_json_object,
        )
    except policy.BundleError:
        raise
    except (json.JSONDecodeError, RecursionError) as exc:
        raise policy.BundleError(
            "source line %d is not strict JSON" % line_number
        ) from exc
    if not isinstance(value, dict):
        raise policy.BundleError(
            "source line %d must contain a JSON object" % line_number
        )
    codec.reject_surrogates(value)
    return value


def _read_records(stream: BinaryIO | gzip.GzipFile) -> list[dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    expanded = 0
    line_number = 0
    while True:
        line = stream.readline(policy.MAX_LINE_BYTES + 1)
        if not line:
            return records
        line_number += 1
        expanded += len(line)
        _check_line_admission(line, line_number, expanded)
        records.append(_decode_record(line, line_number))
        if len(records) > policy.MAX_ROWS:
            raise policy.BundleError("source exceeds the row limit")


def _source_stat_key(value: os.stat_result) -> Tuple[int, ...]:
    return (
        value.st_dev,
        value.st_ino,
        value.st_size,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


def load_source(path: str) -> List[Dict[str, Any]]:
    descriptor, initial = storage._safe_source_fd(path)
    raw = os.fdopen(descriptor, "rb", closefd=True)
    stream: BinaryIO | gzip.GzipFile
    if path.casefold().endswith(".gz"):
        stream = gzip.GzipFile(fileobj=raw, mode="rb")
    else:
        stream = raw

    try:
        records = _read_records(stream)
        if stream is not raw:
            stream.close()
        final = os.fstat(raw.fileno())
        if _source_stat_key(initial) != _source_stat_key(final):
            raise policy.BundleError("source changed while it was read")
    except (gzip.BadGzipFile, EOFError, OSError) as exc:
        raise policy.BundleError("source gzip stream is invalid") from exc
    finally:
        if not raw.closed:
            raw.close()
    if not records:
        raise policy.BundleError("source must contain at least one dataset")
    return records
