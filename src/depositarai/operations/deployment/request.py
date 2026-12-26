"""Project one request from supplied JSON logs without printing its words."""

import argparse
import json
import re
import sys

from depositarai.serialization import strict_json

_ID = re.compile("[0-9a-f]{32}")
_FIELDS = (
    "event",
    "job",
    "route",
    "status",
    "http_status",
    "stage",
    "reason",
    "cause",
    "kind",
    "step",
    "fallback",
)
_CODE = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_ -]{0,63}")


def _summary(row: dict):
    # Never copy a whole record. Search events may have raw text and
    # access records may contain an address or a browser fingerprint.
    result = {}
    for field in _FIELDS:
        value = row.get(field)
        if (
            isinstance(value, str)
            and _CODE.fullmatch(value)
            or type(value) is int
            and 100 <= value <= 599
        ):
            result[field] = value
    upstream = row.get("upstream_request_id")
    if isinstance(upstream, str) and _ID.fullmatch(upstream):
        result["upstream_request_id"] = upstream
    duration = row.get("duration_ms")
    if (
        isinstance(duration, (float, int))
        and not isinstance(duration, bool)
        and 0 <= duration <= 10**9
    ):
        result["duration_ms"] = duration
    if row.get("source") in ("api", "bff"):
        result["source"] = row["source"]
    return result


def _read(prefix: str):
    found = None
    events = []
    for line in sys.stdin.buffer:
        try:
            row = strict_json(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(row, dict):
            continue
        key = row.get("request_id")
        if not isinstance(key, str) or not _ID.fullmatch(key):
            continue
        if not key.startswith(prefix):
            continue
        if found is not None and found != key:
            return {"status": "ambiguous"}
        found = key
        events.append(_summary(row))
    if found is None:
        return {"status": "unknown"}
    return {"request_id": found, "events": events}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("id", metavar="ID")
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{12}(?:[0-9a-f]{20})?", args.id):
        parser.error("expected 12 or 32 lowercase hexadecimal digits")
    report = _read(args.id)
    print(json.dumps(report))
    return 0 if "events" in report else 2
